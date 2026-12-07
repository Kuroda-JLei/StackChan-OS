import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { launchChrome, openPage, evalJs, sleepMs } from './cdp.js';
import { getSafeBounds, clampSafePose } from '../../web/js/protocol.js';

const base = process.argv[2] || 'http://127.0.0.1:8094';
const backend = process.argv[3] || 'http://127.0.0.1:18865';
const endpoint = backend.replace(/^http/, 'ws') + '/ws';
const browser = await launchChrome({ port: 19431, headless: true });
const pages = [];
const errors = [];
let checks = 0;
function check(condition, label) {
  assert.ok(condition, label);
  console.log(`PASS ${label}`);
  checks++;
}
async function wait(cdp, expression, timeout = 12000) {
  const until = Date.now() + timeout;
  while (Date.now() < until) {
    if (await evalJs(cdp, expression)) return;
    await sleepMs(80);
  }
  throw new Error(`Timed out: ${expression}; ${JSON.stringify(await evalJs(cdp, 'window.__stackchanChat?.getState()'))}`);
}
async function page(width, height, connected = true, control = false) {
  const url = `${base}/index.html?test=1${control ? '&view=control' : ''}&ws=${encodeURIComponent(connected ? endpoint : 'ws://127.0.0.1:19999/ws')}`;
  const { cdp } = await openPage(browser.port, url, { width, height });
  pages.push(cdp);
  if (width <= 600) {
    await cdp.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: true });
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 2 });
  }
  cdp.on('Runtime.exceptionThrown', (event) => errors.push(event.exceptionDetails.text));
  await wait(cdp, 'Boolean(window.__stackchanChat)');
  if (connected) await wait(cdp, 'window.__stackchanChat.getState().deviceConnected');
  await wait(cdp, `window.__stackchanChat.getRobotState().source === 'official-glb'`);
  await sleepMs(400);
  return cdp;
}
async function save(name, data) {
  await writeFile(fileURLToPath(new URL(`../../artifacts/shots/${name}.png`, import.meta.url)), Buffer.from(data, 'base64'));
}
async function shot(cdp, name) {
  const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' });
  await save(name, data);
}
async function click(cdp, selector) {
  const point = await evalJs(cdp, `(() => {const r=document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()`);
  await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', ...point, button: 'left', clickCount: 1 });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', ...point, button: 'left', clickCount: 1 });
}
// 现行 UI 没有归中按钮：回正 = 摇杆元素上的 Home 键（chat.js keydown 监听）。
async function homeKey(cdp) {
  await evalJs(cdp, `document.getElementById('joystick').dispatchEvent(new KeyboardEvent('keydown',{key:'Home',bubbles:true,cancelable:true}))`);
}
async function message(cdp, text) {
  await evalJs(cdp, `(() => {const e=document.getElementById('messageInput');e.value=${JSON.stringify(text)};e.dispatchEvent(new Event('input',{bubbles:true}));e.focus()})()`);
  await click(cdp, '#sendBtn');
  await wait(cdp, '!window.__stackchanChat.getState().pending');
}
async function navigateAway(cdp) {
  await cdp.send('Page.navigate', { url: 'about:blank' });
  await sleepMs(250);
}

try {
  assert.deepEqual(getSafeBounds().yaw, [-123, 123]);
  assert.deepEqual(clampSafePose(999, -999), { yaw: 123, pitch: 8 });
  assert.deepEqual(getSafeBounds({yaw: ['a', 1], pitch: [0, Infinity], safe_margin: -5}).pitch, [8, 68]);
  check(true, 'Motion bounds retain physical limits, safety margins, and invalid-input protection');
  const desktop = await page(1440, 1000);
  check(await evalJs(desktop, '(()=>{const m=getComputedStyle(document.documentElement).backgroundColor.match(/\\d+/g).map(Number);return m.every(v=>v>200) && document.documentElement.scrollWidth===innerWidth})()'), 'Bright desktop layout without horizontal overflow');
  check(await evalJs(desktop, '!document.getElementById("joystick").getBoundingClientRect().width && !document.querySelector(".monitor-drawer") && !document.getElementById("connectionLabel")'), 'Chat home hides all joystick controls, status badges, and monitoring');
  check(await evalJs(desktop, '[".view-link",".welcome-copy","textarea"].every(s=>parseFloat(getComputedStyle(document.querySelector(s)).fontSize)>=14) && document.querySelector(".composer").getBoundingClientRect().bottom<=innerHeight'), 'Readable 14–17px text and visible composer');
  const model = await evalJs(desktop, 'window.__stackchanChat.getRobotState()');
  check(model.webgl && model.source === 'official-glb' && model.headAssembly === '_00_stackchan450_1001', 'Official model uses its complete head assembly, not detached mesh fragments');
  check(Object.values(model.ndcBounds).every((n) => Math.abs(n) < 1), 'Robot fits in the preview without clipping');
  check(await evalJs(desktop, `(() => {const g=document.querySelector('.greeting').getBoundingClientRect(),c=document.querySelector('.composer').getBoundingClientRect();return c.top-g.bottom>=20 && c.bottom<=innerHeight && parseFloat(getComputedStyle(document.querySelector('h1')).fontSize)>=30})()`), 'Welcome and composer stay separated with the composer fully visible');
  const asset = await evalJs(desktop, `(async()=>{const b=await(await fetch('./assets/stack_chan_model.glb')).arrayBuffer();const d=new DataView(b);const g=JSON.parse(new TextDecoder().decode(new Uint8Array(b,20,d.getUint32(12,true))));const positions=g.meshes.flatMap(m=>m.primitives.map(p=>g.accessors[p.attributes.POSITION]));return {vertices:positions.reduce((s,a)=>s+a.count,0),float:positions.every(a=>a.componentType===5126),quantized:g.extensionsUsed?.includes('KHR_mesh_quantization')||false}})()`);
  check(asset.vertices >= 88000 && asset.float && !asset.quantized, 'Original reference model retains full-precision geometry rather than the reduced mesh');
  await shot(desktop, 'chat-desktop');
  await click(desktop, '#connectionBtn');
  check(await evalJs(desktop, 'document.getElementById("connectionDialog").open && document.getElementById("connectionDetail").textContent.includes("模拟器")'), 'Connection dialog truthfully identifies the simulator');
  await click(desktop, '#closeDialog');

  await click(desktop, '#viewLink');
  check(await evalJs(desktop, 'location.search.includes("view=control") && document.getElementById("joystick").getBoundingClientRect().width>0 && !document.querySelector(".composer-dock").getBoundingClientRect().height'), 'Dedicated control route shows model and joystick, hides all chat UI');
  await wait(desktop, '!window.__stackchanChat.getState().controlsLocked');
  const health = await (await fetch(`${backend}/healthz`)).json();
  check(health.clients === 1, 'Chat and control routes share one device socket');
  await homeKey(desktop);
  await wait(desktop, 'Math.abs(window.__stackchanChat.getState().pose.yaw)<2 && Math.abs(window.__stackchanChat.getState().pose.pitch-45)<2');
  const rect = await evalJs(desktop, '(() => {const r=document.getElementById("joystick").getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2,dx:r.width*.22}})()');
  await desktop.send('Input.dispatchMouseEvent', {type:'mousePressed',x:rect.x,y:rect.y,button:'left',clickCount:1});
  await desktop.send('Input.dispatchMouseEvent', {type:'mouseMoved',x:rect.x+rect.dx,y:rect.y,button:'left',buttons:1});
  await sleepMs(200);
  await desktop.send('Input.dispatchMouseEvent', {type:'mouseReleased',x:rect.x+rect.dx,y:rect.y,button:'left',clickCount:1});
  await wait(desktop, 'window.__stackchanChat.getState().pose.yaw>40');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().manualCount>0'), 'Real pointer dragging sends safe commands and device telemetry follows');
  await homeKey(desktop);
  await wait(desktop, 'Math.abs(window.__stackchanChat.getState().pose.yaw)<2');
  await sleepMs(400);
  check(await evalJs(desktop, `(() => {const b=window.__stackchanChat.getRobotState().ndcBounds,r=document.getElementById('robotCanvas').getBoundingClientRect();return (b.maxY-b.minY)*r.height/2>=300 && document.getElementById('joystick').getBoundingClientRect().width>=160})()`), 'Desktop model and joystick have substantial, usable proportions');
  await shot(desktop, 'control-desktop');
  await click(desktop, '#viewLink');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().view === "chat" && !document.getElementById("joystick").getBoundingClientRect().width'), 'Returning to chat hides the joystick again');

  // W7 顶部导航回归：视觉/操控/表情库 任意视图互跳必须立即响应且链接文案同步
  await click(desktop, '#visionLink');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().view === "vision" && location.search.includes("view=vision") && document.getElementById("fwVisionPanel").getBoundingClientRect().height>0 && !document.getElementById("joystick").getBoundingClientRect().width'), 'Vision route shows the vision panel and hides joystick/chat composer');
  check(await evalJs(desktop, 'document.getElementById("visionLink").textContent === "返回聊天" && document.getElementById("viewLink").textContent === "操控"'), 'Vision route relabels both nav links');
  await click(desktop, '#viewLink');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().view === "control" && document.getElementById("joystick").getBoundingClientRect().width>0'), 'Cross-nav vision -> control responds immediately');
  await click(desktop, '#visionLink');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().view === "vision" && !document.getElementById("joystick").getBoundingClientRect().width'), 'Cross-nav control -> vision responds immediately');
  await click(desktop, '#viewLink');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().view === "control" && document.getElementById("openExprBtn").getBoundingClientRect().width>0'), 'Back in control the expression-library entry is reachable');
  // 表情库入口在「动作与表情」抽屉里：先展开抽屉（模拟真实用户路径），再点入口按钮。
  await click(desktop, 'details:has(#openExprBtn) > summary');
  await sleepMs(200);
  await click(desktop, '#openExprBtn');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().view === "expressions" && document.getElementById("exprPanel").getBoundingClientRect().height>0 && document.getElementById("viewLink").textContent === "返回操控"'), 'Expression library opens with nav relabelled to back-to-control');
  await click(desktop, '#viewLink');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().view === "control" && document.getElementById("joystick").getBoundingClientRect().width>0'), 'Back-to-control from expression library works');
  await click(desktop, '#viewLink');
  check(await evalJs(desktop, 'window.__stackchanChat.getState().view === "chat"'), 'Nav chain returns to chat cleanly');

  await message(desktop, '向左转头');
  const left = await (await fetch(`${backend}/state`)).json();
  check(Math.abs(left.yaw + 30) < 2, 'Natural-language turn reaches backend and device telemetry');
  check(await evalJs(desktop, 'document.querySelector(".action-receipt").textContent.includes("模拟器回报到位")'), 'Action completion is confirmed by telemetry and labelled as simulated');
  await message(desktop, '点点头');
  const nod = await (await fetch(`${backend}/state`)).json();
  check(Math.abs(nod.pitch - 45) < 2, 'Nod sequence ends at neutral pitch');
  await shot(desktop, 'chat-conversation');
  await evalJs(desktop, 'document.getElementById("messageInput").value="还没发送的草稿"');
  await click(desktop, '#viewLink');
  await click(desktop, '#viewLink');
  check(await evalJs(desktop, 'document.querySelectorAll(".message").length === 4 && document.getElementById("messageInput").value === "还没发送的草稿"'), 'Route changes preserve messages and unsent draft');
  await message(desktop, '向左转头 <img src=x onerror=window.__xss=1>');
  check(await evalJs(desktop, '!window.__xss && document.querySelectorAll(".message img").length===0'), 'Messages remain plain text, not executable markup');
  await click(desktop, '#newChat');
  check(await evalJs(desktop, 'document.querySelectorAll(".message").length===0 && !window.__stackchanChat.getState().pending'), 'New chat resets messages and pending work');
  await evalJs(desktop, `document.getElementById('messageInput').value='中文输入';document.getElementById('messageInput').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',isComposing:true,bubbles:true,cancelable:true}))`);
  check(await evalJs(desktop, 'document.querySelectorAll(".message").length===0'), 'IME composition does not accidentally submit a message');

  const angles = await evalJs(desktop, `(async()=>{
    const {Robot3DStage}=await import('./js/robot_3d.js');
    const {Vector3}=await import('./vendor/three.module.js');
    const source=document.getElementById('petCanvas');
    const canvas=document.createElement('canvas');canvas.style='position:fixed;inset:0;width:400px;height:330px;z-index:20';document.body.appendChild(canvas);
    const stage=new Robot3DStage(canvas,{screenCanvas:source});
    const until=performance.now()+10000;while(stage.modelSource==='loading'&&performance.now()<until)await new Promise(r=>setTimeout(r,50));
    if(stage.modelSource!=='official-glb')throw new Error('QA model failed to load');
    stage.idleEnabled=false;
    const sheet=document.createElement('canvas');sheet.width=1200;sheet.height=1440;const g=sheet.getContext('2d');g.fillStyle='#fff';g.fillRect(0,0,1200,1440);
    const poses=[[0,45],[-60,45],[60,45],[0,68],[0,8],[-107.8,62.7],[-123,8],[123,8],[-123,68],[123,68],[-123,45],[123,45]],bounds=[];
    const shell=stage.headAssembly.getObjectByName('_00_stackchan450_1_1');const glass=stage.headAssembly.getObjectByName('_00_stackchan450_1_8');
    const bearing=stage.headAssembly.getObjectByName('_00_stackchan450_1_15');
    bearing.geometry.computeBoundingBox();
    const display=stage.headAssembly.getObjectByName('face-display'),supportMeshes=[];
    for(const part of [stage.modelRoot.getObjectByName('_00_stackchan450_2'),stage.foundation])part.traverse(n=>{if(n.isMesh)supportMeshes.push(n)});
    let reference=null,rigid=true,shaftFixed=true,servoAligned=true,displayClear=true;
    for(let i=0;i<poses.length;i++){
      stage.setPose(...poses[i]);await new Promise(r=>setTimeout(r,650));stage.scene.updateMatrixWorld(true);stage.renderer.render(stage.scene,stage.camera);
      const dp=poses[i][1]-45,expectedPitchRad=-dp*(dp>=0?.72:.55)*Math.PI/180;
      servoAligned=servoAligned&&Math.abs(stage.currentPitchRad-expectedPitchRad)<.01;
      for(const mesh of supportMeshes){
        const transform=display.matrixWorld.clone().invert().multiply(mesh.matrixWorld),p=mesh.geometry.attributes.position,v=new Vector3();
        for(let j=0;j<p.count;j++){v.fromBufferAttribute(p,j).applyMatrix4(transform);if(Math.abs(v.x)<21.1&&Math.abs(v.y)<15.8&&v.z>.05)displayClear=false;}
      }
      const bearingCenter=stage.yawAxis.worldToLocal(bearing.geometry.boundingBox.getCenter(new Vector3()).applyMatrix4(bearing.matrixWorld));
      shaftFixed=shaftFixed&&Math.abs(bearingCenter.y-stage._hinge.y)<1e-5&&Math.abs(bearingCenter.z-stage._hinge.z)<1e-5;
      const relative=shell.matrixWorld.clone().invert().multiply(glass.matrixWorld).elements;
      if(reference)rigid=rigid&&relative.every((x,j)=>Math.abs(x-reference[j])<1e-5);else reference=[...relative];
      const x=i%3*400,y=Math.floor(i/3)*360;g.drawImage(canvas,x,y,400,330);g.fillStyle='#666';g.font='14px sans-serif';g.fillText('Yaw '+poses[i][0]+' / Pitch '+poses[i][1],x+20,y+348);
      bounds.push(stage.getDebugState().ndcBounds);
    }
    for(const azimuth of [-.85,.85])for(const elevation of [.15,.95]){
      stage.orbitAzimuth=stage.targetOrbitAzimuth=azimuth;stage.orbitElevation=stage.targetOrbitElevation=elevation;stage._updateCamera();
      for(const [yaw,pitch]of poses){stage.setPose(yaw,pitch);stage.currentYawRad=stage.targetYawRad;stage.currentPitchRad=stage.targetPitchRad;stage.yawAxis.rotation.y=stage.currentYawRad;stage.pitchAxis.rotation.x=stage.currentPitchRad;bounds.push(stage.getDebugState().ndcBounds);}
    }
    stage.destroy();canvas.remove();return {rigid,shaftFixed,servoAligned,displayClear,bounds,data:sheet.toDataURL('image/png').split(',')[1]};
  })()`);
  await save('model-angles', angles.data);
  check(angles.rigid, 'Shell and screen remain rigidly joined at every tested angle');
  check(angles.shaftFixed, 'Pitch rotation stays centered on the reference model bearing instead of the motor housing');
  check(angles.servoAligned, 'Pitch follows the reference servo convention without an extra 45-degree offset');
  check(angles.displayClear, 'Neck and foundation never protrude through the face display across the tested poses');
  check(angles.bounds.every((box) => Object.values(box).every((n) => Math.abs(n)<1)), 'All 60 mechanical-limit and camera-orbit combinations stay inside frame');
  await navigateAway(desktop);

  const mobile = await page(390, 844);
  check(await evalJs(mobile, 'document.documentElement.scrollWidth===innerWidth && document.querySelector(".composer").getBoundingClientRect().bottom<=innerHeight && !document.getElementById("joystick").getBoundingClientRect().width'), '390×844 mobile chat is uncluttered and keeps the input visible');
  await shot(mobile, 'chat-mobile');
  await click(mobile, '#viewLink');
  check(await evalJs(mobile, 'document.documentElement.scrollWidth===innerWidth && document.getElementById("joystick").getBoundingClientRect().bottom<=innerHeight'), 'Mobile control route fits without overflow');
  await shot(mobile, 'control-mobile');
  await wait(mobile, '!window.__stackchanChat.getState().controlsLocked');
  const touch = await evalJs(mobile, '(() => {const pad=document.getElementById("joystick");window.touchAudit=[];for(const type of ["pointerdown","pointermove","pointerup","pointercancel","lostpointercapture"])pad.addEventListener(type,e=>window.touchAudit.push({type,id:e.pointerId,button:e.button,x:e.clientX,y:e.clientY,time:performance.now(),locked:pad.getAttribute("aria-disabled"),active:pad.classList.contains("is-active")}));const r=pad.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()');
  await mobile.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ ...touch, id: 1 }] });
  await mobile.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: touch.x + 38, y: touch.y, id: 1 }] });
  await sleepMs(100);
  await mobile.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  try { await wait(mobile, 'window.__stackchanChat.getState().pose.yaw>30'); }
  catch (error) { error.message += `; touch=${JSON.stringify(await evalJs(mobile, 'window.touchAudit'))}`; throw error; }
  check(await evalJs(mobile, 'window.__stackchanChat.getState().manualCount>0'), 'Mobile touch dragging operates the same safe control path');
  await homeKey(mobile);
  await wait(mobile, 'Math.abs(window.__stackchanChat.getState().pose.yaw)<2');
  await click(mobile, '#viewLink');
  await message(mobile, '回正');
  check(await evalJs(mobile, 'document.querySelector(".action-receipt").textContent.includes("回报到位")'), 'Mobile chat and manual control both work on the same connection');
  await navigateAway(mobile);

  const offline = await page(390, 844, false);
  await message(offline, '向左转头');
  check(await evalJs(offline, 'document.querySelector(".assistant .message-content").textContent.includes("还没连上") && !document.querySelector(".action-receipt")'), 'Disconnected service does not fabricate replies or completed actions');
  await click(offline, '#viewLink');
  check(await evalJs(offline, 'document.getElementById("joystick").getBoundingClientRect().bottom<=innerHeight && !document.querySelector(".composer-dock").getBoundingClientRect().height'), 'Entering mobile controls after a conversation cannot inherit the compact chat header height');
  await homeKey(offline);
  check(await evalJs(offline, 'window.__stackchanChat.getState().manualCount===0 && !window.__stackchanChat.getState().controlsLocked'), 'Disconnected joystick allows local preview without sending commands');
  const face = await evalJs(offline, `(()=>{const c=document.getElementById('petCanvas'),p=c.getContext('2d').getImageData(0,0,320,240).data;let bright=0;for(let i=0;i<p.length;i+=4)if(p[i]>180&&p[i+1]>180&&p[i+2]>180)bright++;return {w:c.width,h:c.height,bright}})()`);
  check(face.w===320 && face.h===240 && face.bright>100 && face.bright<1536, 'Simple small-dot expression stays crisp at native 320×240');
  await offline.send('Emulation.setDeviceMetricsOverride', { width: 320, height: 568, deviceScaleFactor: 1, mobile: true });
  check(await evalJs(offline, 'document.documentElement.scrollWidth===innerWidth && document.getElementById("joystick").getBoundingClientRect().bottom<=innerHeight'), '320×568 control page keeps the complete joystick visible');
  await shot(offline, 'control-mobile-short');
  await offline.send('Emulation.setDeviceMetricsOverride',{width:320,height:740,deviceScaleFactor:1,mobile:false});
  await click(offline, '#viewLink');
  check(await evalJs(offline, 'document.documentElement.scrollWidth===innerWidth && document.querySelector(".composer").getBoundingClientRect().bottom<=innerHeight'), '320px narrow chat remains readable without overflow');
  check(errors.length===0, `No uncaught browser exceptions (${errors.length})`);
  console.log(`${checks} browser checks passed`);
  console.log(JSON.stringify({ total: checks, failed: 0 }));
} finally {
  for (const cdp of pages) cdp.close();
  await browser.close();
}
