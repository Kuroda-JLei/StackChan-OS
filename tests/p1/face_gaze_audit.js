// 表情灵动层验收：裸屏 DOM + 眼神层（扫视/停顿/眨眼耦合）+ 规则时长分级。
// 与 screen_audit.js（硬指标红线）互补：这里管"灵动"与"什么时候用什么表情"。
// 用法：node tests/p1/face_gaze_audit.js --url http://127.0.0.1:8094/screen.html [--file-url file:///.../web/screen.html] [--port 9431]
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChrome, openPage, evalJs, sleepMs } from './cdp.js';

const q = (s) => JSON.stringify(s);
const rows = [];

function record(name, ok, detail) {
  rows.push({ name, ok, detail });
  console.log('[' + (ok ? 'PASS' : 'FAIL') + '] ' + name + ': ' + detail);
}

function near(actual, expected, tol) {
  return Number.isFinite(actual) && Math.abs(actual - expected) <= tol;
}

/* ---------- 页面内探针（函数序列化后执行，避免模板转义） ---------- */

function domProbe() {
  const one = (s) => document.querySelector(s);
  const canvas = one('#screenCanvas');
  const rect = one('#screen') ? one('#screen').getBoundingClientRect() : null;
  return {
    shell: Boolean(one('#deviceShell')),
    shellPad: one('#deviceShell') ? parseFloat(getComputedStyle(one('#deviceShell')).paddingTop) || 0 : 0,
    shellBg: one('#deviceShell') ? getComputedStyle(one('#deviceShell')).backgroundColor : '',
    screenBg: one('#screen') ? getComputedStyle(one('#screen')).backgroundColor : '',
    lens: Boolean(one('#camLens')),
    preview: Boolean(one('#previewWrap')),
    bar: Boolean(one('#previewBar')),
    trig: document.querySelectorAll('.trig-btn').length,
    zoom: Boolean(one('#zoomBtn')),
    text: document.body.innerText.trim(),
    visibleButtons: [...document.querySelectorAll('button')].filter((b) => b.offsetParent !== null).length,
    canvas: canvas ? [canvas.width, canvas.height] : null,
    screenRect: rect ? [Math.round(rect.width), Math.round(rect.height)] : null,
    emotions: [...document.querySelectorAll('#emotions button')].map((b) => b.dataset.emotion),
    hook: Boolean(window.__stackchanScreen),
    bg: getComputedStyle(document.body).backgroundColor,
  };
}

async function rendererProbe() {
  const mod = await import(window.__probeModUrl);
  const { StackChanFace } = mod;
  const STEP = 1000 / 60;
  const canvas = document.createElement('canvas');
  let t = 0;
  const mk = (random) => new StackChanFace(canvas, { now: () => t, random: random || (() => 0.5) });
  const step = (face, n) => { for (let i = 0; i < (n || 1); i++) { t += STEP; face.render(t); } };
  const ink = () => {
    const d = canvas.getContext('2d').getImageData(0, 0, 320, 240).data;
    let n = 0;
    for (let i = 0; i < d.length; i += 4) if (d[i] > 120) n++;
    return n;
  };
  const out = {
    exports: {
      GAZE: mod.GAZE || null,
      BLINK_FAST: mod.BLINK_FAST,
      BLINK_SLOW: mod.BLINK_SLOW,
      blinkDurFor: typeof mod.blinkDurFor,
      EMOTIONS: mod.EMOTIONS || null,
    },
  };

  // 1) 扫视到位：目标跳 5px，测 90% 位移用时
  {
    const face = mk();
    face.gaze.next = 1e12;
    face.blinkAt = 1e12;
    face.gaze.x = 0; face.gaze.y = 0; face.gaze.tx = 5; face.gaze.ty = 0;
    let ms = null;
    for (let i = 1; i <= 40 && ms === null; i++) {
      step(face);
      if (Math.abs(face.gaze.x) >= 4.5) ms = i * STEP;
    }
    out.saccade = { ms: ms, endX: face.gaze.x };
  }

  // 2) 停顿占比 / 停顿区间 / 连环扫视 / 幅度上限（40s 伪随机）
  {
    let seed = 20261205;
    const rnd = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
    const face = mk(rnd);
    face.blinkAt = 1e12;
    face.gaze.next = t + 1000;
    let still = 0, frames = 0, maxX = 0, maxY = 0;
    const changes = [];
    let ptx = face.gaze.tx, pty = face.gaze.ty;
    for (let i = 0; i < 60 * 40; i++) {
      const px = face.gaze.x, py = face.gaze.y;
      step(face);
      frames++;
      if (Math.hypot(face.gaze.x - px, face.gaze.y - py) < 0.02) still++;
      maxX = Math.max(maxX, Math.abs(face.gaze.tx));
      maxY = Math.max(maxY, Math.abs(face.gaze.ty));
      if (face.gaze.tx !== ptx || face.gaze.ty !== pty) { changes.push(t); ptx = face.gaze.tx; pty = face.gaze.ty; }
    }
    const gaps = changes.slice(1).map((v, i) => v - changes[i]);
    const chains = gaps.filter((g) => g < 400);
    const holds = gaps.filter((g) => g >= 400);
    out.hold = {
      stillPct: still / frames,
      saccades: changes.length,
      chainCount: chains.length,
      chainGaps: chains,
      minHold: holds.length ? Math.min.apply(null, holds) : null,
      maxHold: holds.length ? Math.max.apply(null, holds) : null,
      maxX: maxX,
      maxY: maxY,
    };
  }

  // 3) 眨眼耦合：情绪切换起眨、开心/困倦慢眨、惊讶不眨
  {
    const face = mk();
    face.gaze.next = 1e12;
    face.blinkAt = 1e12;
    const b = {};
    const same = face.blinkStart;
    face.setEmotion('neutral');
    b.sameEmotionNoBlink = face.blinkStart === same;
    face.setEmotion('happy');
    b.happyStarts = face.blinkStart === t;
    b.happyDur = face.blinkDur;
    t += 1000;
    face.setEmotion('surprised');
    b.surprisedNoBlink = face.blinkStart === -Infinity;
    face.blinkAt = t + 50;
    let blinks = 0;
    let last = face.blinkStart;
    for (let i = 0; i < 60 * 20; i++) { step(face); if (face.blinkStart !== last) { blinks++; last = face.blinkStart; } }
    b.surprisedAutoBlinks = blinks;
    face.blinkNow();
    // P2 定稿：显式「立即眨眼」恒为干净 180ms 快眨，惊讶也照眨（用户显式点击）。
    b.surprisedBlinkNowBlinks = face.blinkStart !== -Infinity && face.blinkDur === 180;
    t += 1000;
    face.setEmotion('sleepy');
    b.sleepyDur = face.blinkDur;
    t += 1000;
    face.setEmotion('neutral');
    b.neutralDur = face.blinkDur;
    out.blink = b;
  }

  // 4) 快慢眨的真实像素差：同一时刻，300ms 慢眨仍闭眼，180ms 快眨已睁开
  {
    const slow = mk();
    slow.setEmotion('neutral');
    slow.gaze.next = 1e12; slow.blinkAt = 1e12;
    step(slow, 90);
    const open = ink();
    slow.startBlink(t, 300);
    t += 150; slow.render(t);
    const slowMid = ink();
    t += 400; slow.render(t);
    const slowAfter = ink();
    const fast = mk();
    fast.setEmotion('neutral');
    fast.gaze.next = 1e12; fast.blinkAt = 1e12;
    step(fast, 90);
    fast.startBlink(t, 180);
    t += 150; fast.render(t);
    const fastMid = ink();
    out.blinkPixels = { open: open, slowMid: slowMid, slowAfter: slowAfter, fastMid: fastMid };
  }

  // 5) 眼跳带眨眼 + 400ms 守卫 + 小跳变不眨
  {
    const face = mk();
    face.gaze.next = 1e12;
    face.blinkAt = 1e12;
    const j = {};
    face.gaze.tx = 5; face.gaze.ty = 0;
    step(face);
    j.jumpBlinks = face.blinkStart === t;
    const first = face.blinkStart;
    face.gaze.tx = -5; face.gaze.ty = 0;
    step(face);
    j.guardHolds = face.blinkStart === first;
    t += 500;
    face.gaze.tx = 4; face.gaze.ty = 0;
    step(face);
    j.afterGuardBlinks = face.blinkStart === t;
    t += 500;
    const before = face.blinkStart;
    face.gaze.tx = face.gaze.tx + 1;
    step(face);
    j.smallJumpNoBlink = face.blinkStart === before;
    out.jump = j;
  }

  // 6) 既有 API 兼容（web/js/chat.js 共用同一渲染器）
  {
    const face = mk();
    const need = ['setCustomPose', 'setEyeSpan', 'blinkNow', 'getPose', 'setInkColor', 'setEmotion',
      'setSpeakingLevel', 'react', 'render', 'lookAt', 'startBlink', 'blinkOnChange'];
    const argOf = (m) => (m === 'setCustomPose' ? [12, 13, 26, 0, 0, 0, 0]
      : m === 'setEyeSpan' ? 64
        : m === 'setInkColor' ? '#f5f7fa'
          : m === 'setEmotion' ? 'happy'
            : m === 'setSpeakingLevel' ? 0.5
              : m === 'react' ? 'sad'
                : m === 'lookAt' ? 2
                  : undefined);
    out.api = {
      missing: need.filter((m) => typeof face[m] !== 'function'),
      chainable: ['setCustomPose', 'setEyeSpan', 'setInkColor', 'setEmotion', 'setSpeakingLevel', 'react', 'blinkNow', 'lookAt']
        .every((m) => face[m](argOf(m)) === face),
      poseLen: face.getPose().length,
    };
  }
  return out;
}

async function holdProbe() {
  const S = window.__stackchanScreen;
  const face = window.stackchanFace;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const measure = async (trigger, expectMs) => {
    S.reset();
    await sleep(320);
    const t0 = performance.now();
    trigger();
    let gazeAt = null, shapeAt = null, expiryAt = null, emo = null;
    while (performance.now() - t0 < expectMs + 1200) {
      const el = performance.now() - t0;
      if (gazeAt === null && (face.gaze.tx !== 0 || face.gaze.ty !== 0)) gazeAt = el;
      if (shapeAt === null && face.emotion !== 'neutral') { shapeAt = el; emo = face.emotion; }
      if (shapeAt !== null && S.state.transientUntil === 0) { expiryAt = el; break; }
      await sleep(6);
    }
    return { gazeAt: gazeAt, shapeAt: shapeAt, expiryAt: expiryAt, emo: emo };
  };
  const cases = {
    tap: [() => S.handleHardwareEvent({ name: 'touch', gesture: 'Press' }), 1400],
    strokeFwd: [() => S.handleHardwareEvent({ name: 'touch', gesture: 'SwipeForward' }), 2200],
    strokeBack: [() => S.handleHardwareEvent({ name: 'touch', gesture: 'SwipeBackward' }), 2200],
    shake: [() => S.handleHardwareEvent({ name: 'imu', event: 'shake' }), 3000],
    lowBattery: [() => S.handleHardwareEvent({ name: 'power', state: 'battery_low' }), 6000],
    aiReply: [() => S.handleAvatarSync({ phase: 'reply', emotion: 'happy' }), 4500],
    aiReplyDur: [() => S.handleAvatarSync({ phase: 'reply', emotion: 'sad', duration: 2000 }), 2000],
  };
  const keys = window.__probeCases || Object.keys(cases);
  const out = { hold: S.HOLD, pure: S.pure, cases: {} };
  for (const k of keys) out.cases[k] = await measure(cases[k][0], cases[k][1]);
  return out;
}

async function gestureProbe() {
  const S = window.__stackchanScreen;
  const face = window.stackchanFace;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const t0 = performance.now();
  let shapeAt = null, expiryAt = null, emo = null;
  while (performance.now() - t0 < 4000) {
    const el = performance.now() - t0;
    if (shapeAt === null && face.emotion !== 'neutral') { shapeAt = el; emo = face.emotion; }
    if (shapeAt !== null && S.state.transientUntil === 0) { expiryAt = el; break; }
    await sleep(6);
  }
  return { shapeAt: shapeAt, expiryAt: expiryAt, emo: emo };
}

function pureProbe() {
  const S = window.__stackchanScreen;
  const canvas = document.getElementById('screenCanvas');
  const rect = document.getElementById('screen').getBoundingClientRect();
  const before = window.stackchanFace.emotion;
  window.stackchanFace.setEmotion('happy');
  return {
    pure: S ? S.pure : null,
    wsConnected: S ? S.state.wsConnected : null,
    canvas: [canvas.width, canvas.height],
    rect: [Math.round(rect.left), Math.round(rect.top), Math.round(rect.width), Math.round(rect.height)],
    text: document.body.innerText.trim(),
    before: before,
    after: window.stackchanFace.emotion,
  };
}

/* ---------- file:// 兜底：经典脚本由 ES 模块机械生成，必须逐字节同步 ---------- */
function classicFromModule(src) {
  const body = src.replace(/^export (const|function|class) /gm, '$1 ');
  return body
    + '\nglobalThis.StackChanPet = { WIDTH, HEIGHT, EMOTIONS, POSES, GAZE, BLINK_FAST, BLINK_SLOW, blinkDurFor, normalizeEmotion, StackChanFace };\n';
}

function fileProbe() {
  const canvas = document.getElementById('screenCanvas');
  const d = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
  let ink = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i] > 120) ink++;
  return {
    face: Boolean(window.stackchanFace),
    emotion: window.stackchanFace ? window.stackchanFace.emotion : null,
    ink: ink,
    canvas: [canvas.width, canvas.height],
    shell: Boolean(document.getElementById('deviceShell')),
    text: document.body.innerText.trim(),
  };
}

/* ---------- 真实指针事件（屏幕手势） ---------- */

async function mouseTap(cdp, x, y) {
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
}

async function mouseDrag(cdp, x0, y0, x1, y1, steps = 6) {
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: x0, y: y0 });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: x0, y: y0, button: 'left', clickCount: 1 });
  for (let i = 1; i <= steps; i++) {
    await cdp.send('Input.dispatchMouseEvent', {
      type: 'mouseMoved',
      x: x0 + ((x1 - x0) * i) / steps,
      y: y0 + ((y1 - y0) * i) / steps,
      button: 'left',
      buttons: 1,
    });
  }
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: x1, y: y1, button: 'left', clickCount: 1 });
}

/* ---------- 主流程 ---------- */

async function main() {
  const args = { url: null, port: 9431, fileUrl: null };
  for (let i = 2; i < process.argv.length; i++) {
    if (process.argv[i] === '--url') args.url = process.argv[++i];
    else if (process.argv[i] === '--file-url') args.fileUrl = process.argv[++i];
    else if (process.argv[i] === '--port') args.port = Number(process.argv[++i]);
  }
  if (!args.url) {
    console.log('用法: node tests/p1/face_gaze_audit.js --url <screen.html 地址> [--port 9431]');
    process.exit(2);
  }
  const base = args.url.split('?')[0];
  const chrome = await launchChrome({ port: args.port, headless: true });
  const problems = [];
  let cdp;
  let cdpPure;
  let cdpFile;
  try {
    const page = await openPage(chrome.port, base + '?ws=off', { width: 1024, height: 768 });
    cdp = page.cdp;
    cdp.on('Runtime.consoleAPICalled', (p) => {
      if (p.type === 'warning' || p.type === 'error') {
        problems.push('console.' + p.type + ': ' + (p.args || []).map((a) => a.value ?? a.description ?? '').join(' '));
      }
    });
    cdp.on('Runtime.exceptionThrown', (p) => {
      problems.push('exception: ' + ((p.exceptionDetails && (p.exceptionDetails.exception?.description || p.exceptionDetails.text)) || 'unknown'));
    });
    const reloaded = cdp.once('Page.loadEventFired');
    await cdp.send('Page.reload', { ignoreCache: true });
    await reloaded;
    await sleepMs(600);

    // 0. classic 兜底必须与 ES 模块同步
    const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
    const modSrc = readFileSync(path.join(root, 'web', 'js', 'pet_renderer.js'), 'utf8').replace(/\r\n/g, '\n');
    let classicOk = false;
    let classicDetail = '';
    try {
      const classicSrc = readFileSync(path.join(root, 'web', 'js', 'pet_renderer.classic.js'), 'utf8').replace(/\r\n/g, '\n');
      classicOk = classicSrc === classicFromModule(modSrc);
      classicDetail = classicOk ? '与模块一致' : '与模块不一致，需重新生成';
    } catch {
      classicDetail = '缺少 web/js/pet_renderer.classic.js';
    }
    record('classic 兜底与 ES 模块同步', classicOk, classicDetail);

    // A. 裸屏 DOM
    const dom = await evalJs(cdp, '(' + domProbe.toString() + ')()');
    record('屏外只留外框（无镜头孔/状态条/触发按钮/放大按钮）',
      !dom.lens && !dom.preview && !dom.bar && dom.trig === 0 && !dom.zoom,
      'camLens=' + dom.lens + ' previewWrap=' + dom.preview
        + ' previewBar=' + dom.bar + ' trig-btn=' + dom.trig + ' zoomBtn=' + dom.zoom);
    record('屏幕有外框（框底色与屏底色不同、有内边距）',
      dom.shell && dom.shellPad > 0 && dom.shellBg !== '' && dom.shellBg !== dom.screenBg,
      'deviceShell=' + dom.shell + ' padding=' + dom.shellPad + 'px 框底色=' + dom.shellBg
        + ' 屏底色=' + dom.screenBg);
    record('屏上无任何文字', dom.text === '', 'body.innerText=' + JSON.stringify(dom.text));
    record('无可见按钮', dom.visibleButtons === 0, '可见按钮 ' + dom.visibleButtons + ' 个');
    record('画布与屏幕区 320x240',
      Boolean(dom.canvas) && dom.canvas[0] === 320 && dom.canvas[1] === 240
        && Boolean(dom.screenRect) && dom.screenRect[0] === 320 && dom.screenRect[1] === 240,
      'canvas=' + JSON.stringify(dom.canvas) + ' #screen=' + JSON.stringify(dom.screenRect));
    record('规则引擎测试钩子', dom.hook, 'window.__stackchanScreen ' + (dom.hook ? '已暴露' : '缺失'));
    record('屏内底色 #090a0d', dom.screenBg === 'rgb(9, 10, 13)', dom.screenBg);

    // B. 眼神层
    const modUrl = new URL('./js/pet_renderer.js?probe=' + Date.now(), base).href;
    await evalJs(cdp, 'window.__probeModUrl = ' + q(modUrl) + '; 0');
    const rp = await evalJs(cdp, '(' + rendererProbe.toString() + ')()');
    const g = rp.exports.GAZE || {};
    // SDD §五-8：screen.html 的隐藏情绪按钮必须与 pet_renderer.js 的 EMOTIONS 单一真源一致。
    // 原来写死个数（8），表情库按老板裁决扩到 14 后就误红；而且个数对、名字被改的真漂移它也拦不住。
    const modEmo = (rp.exports.EMOTIONS || []).map((e) => e.id);
    const domSorted = [...dom.emotions].sort().join(",");
    const modSorted = [...modEmo].sort().join(",");
    record('隐藏情绪按钮与 renderer EMOTIONS 同源',
      modEmo.length > 0 && domSorted === modSorted,
      'screen.html=' + dom.emotions.join('/') + ' | renderer=' + modEmo.join('/'));
    record('眼神层常量（速度/幅度/停顿/连环/眨眼守卫）',
      g.speed === 35 && g.rangeX === 10 && g.rangeY === 6 && g.holdMin === 800 && g.holdVar === 1800
        && g.chain === 0.2 && g.chainDelay === 180 && g.blinkJump === 3 && g.blinkGuard === 400,
      JSON.stringify(g));
    record('眨眼时长常量 180/300', rp.exports.BLINK_FAST === 180 && rp.exports.BLINK_SLOW === 300
      && rp.exports.blinkDurFor === 'function',
      'BLINK_FAST=' + rp.exports.BLINK_FAST + ' BLINK_SLOW=' + rp.exports.BLINK_SLOW
        + ' blinkDurFor=' + rp.exports.blinkDurFor);
    record('扫视 90% 位移 <=120ms', rp.saccade.ms !== null && rp.saccade.ms <= 120,
      '到位 ' + (rp.saccade.ms === null ? '未到位' : Math.round(rp.saccade.ms) + 'ms') + '，终点 x=' + rp.saccade.endX.toFixed(2));
    const h = rp.hold;
    record('停顿占比 >=60%', h.stillPct >= 0.6, '静止帧 ' + (h.stillPct * 100).toFixed(1) + '%，扫视 ' + h.saccades + ' 次');
    record('停顿时长 0.8~2.6s', h.minHold !== null && h.minHold >= 780 && h.maxHold <= 2620,
      '停顿 ' + Math.round(h.minHold) + '~' + Math.round(h.maxHold) + 'ms');
    record('连环扫视（180ms 间隔）', h.chainCount >= 1 && h.chainGaps.every((v) => v >= 150 && v <= 260),
      '连环 ' + h.chainCount + ' 次，间隔 ' + h.chainGaps.map((v) => Math.round(v)).join('/') + 'ms');
    record('扫视幅度 <= ±5px / ±3px', h.maxX <= 5.01 && h.maxX >= 2 && h.maxY <= 3.01,
      '最大 |tx|=' + h.maxX.toFixed(2) + ' |ty|=' + h.maxY.toFixed(2));
    const b = rp.blink;
    record('情绪切换起眨（同情绪不眨）', b.sameEmotionNoBlink && b.happyStarts,
      '同情绪不眨=' + b.sameEmotionNoBlink + '，切 happy 起眨=' + b.happyStarts);
    record('开心/困倦慢眨 300ms、普通 180ms', b.happyDur === 300 && b.sleepyDur === 300 && b.neutralDur === 180,
      'happy=' + b.happyDur + ' sleepy=' + b.sleepyDur + ' neutral=' + b.neutralDur);
    record('惊讶不眨（切换/自动不眨；显式 blinkNow 照眨 180ms）',
      b.surprisedNoBlink && b.surprisedAutoBlinks === 0 && b.surprisedBlinkNowBlinks,
      '切换不眨=' + b.surprisedNoBlink + '，20s 自动眨眼=' + b.surprisedAutoBlinks
        + '，blinkNow 照眨=' + b.surprisedBlinkNowBlinks);
    const px = rp.blinkPixels;
    record('快慢眨像素可区分', px.slowMid < px.open * 0.5 && px.fastMid > px.open * 0.6 && px.slowAfter > px.open * 0.9,
      '睁眼 ' + px.open + ' / 慢眨中 ' + px.slowMid + ' / 慢眨后 ' + px.slowAfter + ' / 快眨同刻 ' + px.fastMid);
    const j = rp.jump;
    record('眼跳带眨眼 + 400ms 守卫 + 小跳变不眨',
      j.jumpBlinks && j.guardHolds && j.afterGuardBlinks && j.smallJumpNoBlink,
      '大跳变起眨=' + j.jumpBlinks + '，守卫内不叠眨=' + j.guardHolds
        + '，守卫后起眨=' + j.afterGuardBlinks + '，小跳变不眨=' + j.smallJumpNoBlink);
    record('渲染器 API 兼容（chat.js 共用）',
      rp.api.missing.length === 0 && rp.api.chainable && rp.api.poseLen === 7,
      '缺失 ' + JSON.stringify(rp.api.missing) + '，链式=' + rp.api.chainable + '，pose 长度 ' + rp.api.poseLen);

    // C. 规则时长分级（硬件事件 / AI 情绪）
    const expectA = { tap: 1400, strokeFwd: 2200, strokeBack: 2200, shake: 3000 };
    const expectB = { lowBattery: 6000, aiReply: 4500, aiReplyDur: 2000 };
    const runHold = async (keys) => {
      await evalJs(cdp, 'window.__probeCases = ' + q(keys) + '; 0');
      return evalJs(cdp, '(' + holdProbe.toString() + ')()');
    };
    const hpA = await runHold(Object.keys(expectA));
    const hpB = await runHold(Object.keys(expectB));
    const hp = { hold: hpA.hold, cases: Object.assign({}, hpA.cases, hpB.cases) };
    const expectAll = Object.assign({}, expectA, expectB);
    for (const k of Object.keys(expectAll)) {
      const c = hp.cases[k];
      record('规则时长 ' + k + ' ≈ ' + expectAll[k] + 'ms',
        Boolean(c) && near(c.expiryAt, expectAll[k], 150),
        c ? '回落 ' + (c.expiryAt === null ? '未回落' : Math.round(c.expiryAt) + 'ms') + '，情绪 ' + c.emo : '无数据');
    }
    record('HOLD 常量分级',
      Boolean(hp.hold) && hp.hold.tap === 1400 && hp.hold.stroke === 2200 && hp.hold.shake === 3000
        && hp.hold.lowBattery === 6000 && hp.hold.aiReply === 4500 && hp.hold.aiThink === 15000,
      JSON.stringify(hp.hold));
    const tap = hp.cases.tap;
    record('先看再变：眼睛先扫、形状延后约 80ms',
      Boolean(tap) && tap.gazeAt !== null && tap.gazeAt <= 50 && tap.shapeAt >= 55 && tap.shapeAt <= 200,
      tap ? '视线 ' + (tap.gazeAt === null ? '未动' : Math.round(tap.gazeAt) + 'ms')
        + '，形状 ' + (tap.shapeAt === null ? '未变' : Math.round(tap.shapeAt) + 'ms') : '无数据');

    // D. 屏幕手势（真实指针事件）
    const origin = await evalJs(cdp, "(() => { const r = document.getElementById('screen').getBoundingClientRect(); return { x: r.left, y: r.top }; })()");
    const watch = async () => {
      await evalJs(cdp, 'window.__probe = (' + gestureProbe.toString() + ')(); 0', { awaitPromise: false });
    };
    await evalJs(cdp, 'window.__stackchanScreen.reset(); 0');
    await sleepMs(320);
    await watch();
    await mouseTap(cdp, origin.x + 160, origin.y + 40);
    const tapG = await evalJs(cdp, 'window.__probe');
    record('屏上轻点额头 → happy ≈1.4s', tapG.emo === 'happy' && near(tapG.expiryAt, 1400, 150),
      '情绪 ' + tapG.emo + '，回落 ' + (tapG.expiryAt === null ? '未回落' : Math.round(tapG.expiryAt) + 'ms'));
    await evalJs(cdp, 'window.__stackchanScreen.reset(); 0');
    await sleepMs(320);
    await watch();
    await mouseDrag(cdp, origin.x + 110, origin.y + 120, origin.x + 230, origin.y + 120);
    const dragG = await evalJs(cdp, 'window.__probe');
    record('屏上横滑 → 抚摸 ≈2.2s', dragG.emo === 'surprised' && near(dragG.expiryAt, 2200, 150),
      '情绪 ' + dragG.emo + '，回落 ' + (dragG.expiryAt === null ? '未回落' : Math.round(dragG.expiryAt) + 'ms'));

    // E. ?pure=1 兼容
    const purePage = await openPage(chrome.port, base + '?pure=1', { width: 320, height: 240 });
    cdpPure = purePage.cdp;
    await sleepMs(500);
    const pp = await evalJs(cdpPure, '(' + pureProbe.toString() + ')()');
    await sleepMs(700);
    const still = await evalJs(cdpPure, 'window.stackchanFace.emotion');
    record('?pure=1 裸屏 1:1',
      pp.canvas[0] === 320 && pp.canvas[1] === 240 && pp.rect[0] === 0 && pp.rect[1] === 0
        && pp.rect[2] === 320 && pp.rect[3] === 240,
      'canvas=' + JSON.stringify(pp.canvas) + ' #screen=' + JSON.stringify(pp.rect));
    record('?pure=1 不连 WS、不覆盖直接设的情绪',
      pp.pure === true && pp.wsConnected === false && pp.after === 'happy' && still === 'happy',
      'pure=' + pp.pure + ' wsConnected=' + pp.wsConnected + ' emotion=' + pp.after + '→' + still);
    record('?pure=1 屏上无文字', pp.text === '', 'body.innerText=' + JSON.stringify(pp.text));

    // F. file:// 直接打开（双击 web/screen.html）也要出表情
    if (args.fileUrl) {
      const filePage = await openPage(chrome.port, 'about:blank', { width: 1024, height: 768 });
      cdpFile = filePage.cdp;
      const fileProblems = [];
      cdpFile.on('Runtime.consoleAPICalled', (p) => {
        if (p.type === 'warning' || p.type === 'error') {
          fileProblems.push('console.' + p.type + ': ' + (p.args || []).map((a) => a.value ?? a.description ?? '').join(' '));
        }
      });
      cdpFile.on('Runtime.exceptionThrown', (p) => {
        fileProblems.push('exception: ' + ((p.exceptionDetails && (p.exceptionDetails.exception?.description || p.exceptionDetails.text)) || 'unknown'));
      });
      await cdpFile.send('Log.enable');
      cdpFile.on('Log.entryAdded', (p) => fileProblems.push('log.' + p.entry.level + ': ' + p.entry.text));
      const fileLoaded = cdpFile.once('Page.loadEventFired');
      await cdpFile.send('Page.navigate', { url: args.fileUrl });
      await fileLoaded;
      await sleepMs(1000);
      const fr = await evalJs(cdpFile, '(' + fileProbe.toString() + ')()');
      record('file:// 直接打开也出表情',
        fr.face && fr.ink > 500 && fr.canvas[0] === 320 && fr.canvas[1] === 240 && fr.text === '',
        'stackchanFace=' + fr.face + ' 墨迹像素=' + fr.ink + ' canvas=' + JSON.stringify(fr.canvas)
          + ' 情绪=' + fr.emotion + ' innerText=' + JSON.stringify(fr.text));
      record('file:// 控制台无警告/错误', fileProblems.length === 0,
        fileProblems.length ? fileProblems.slice(0, 4).join(' | ') : '0 条');
    }

    record('控制台无警告/错误', problems.length === 0, problems.length ? problems.slice(0, 5).join(' | ') : '0 条');
  } catch (err) {
    record('运行器', false, '异常: ' + err.message);
  } finally {
    try { cdpFile?.close(); cdpPure?.close(); cdp?.close(); await chrome.close(); } catch { /* ignore */ }
  }

  const failed = rows.filter((r) => !r.ok).length;
  console.log(JSON.stringify({ total: rows.length, failed }));
  process.exit(failed > 0 ? 1 : 0);
}

main().catch((e) => {
  console.error('[FAIL] 运行器异常:', e.message);
  process.exit(1);
});
