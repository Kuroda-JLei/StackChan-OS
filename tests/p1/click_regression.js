// P1 全量点击回归：真 Chrome 发真实鼠标/触摸事件，逐项点击 UI 并断言状态。
// 用法：node tests/p1/click_regression.js --url "http://127.0.0.1:<web>/index.html?test=1&ws=ws://127.0.0.1:<backend>/ws" [--mobile] [--port 9333]
// 覆盖：连接对话框、导航视图切换、三个抽屉（灯光 / 动作与表情 / 声音）、表情库入口、
//       摇杆方向与突发节流、Home 回正、聊天发送、页面 JS 异常。
//
// 2026-12-07 重写（对齐当前 web/）：
//   - 删除：5 个氛围灯预设、亮度滑杆、5 个表情动作按钮、后台监控抽屉、事件流与清空事件、
//           屏幕镜像 canvas、一键归中按钮、HUD 读数、WS 地址回填——这些元素在 web/ 已不存在。
//   - 页面不再暴露 window.__stackchanTest，状态一律改读 window.__stackchanChat.getState()。
import { launchChrome, openPage, evalJs, sleepMs, IPHONE_13 } from './cdp.js';

const q = (s) => JSON.stringify(s);
const rows = [];
let pageErrors = [];

function record(name, ok, detail) {
  rows.push({ name, ok, detail });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}: ${detail}`);
}

async function waitFor(cdp, expression, timeout = 8000, interval = 120) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    if (await evalJs(cdp, expression).catch(() => false)) return true;
    await sleepMs(interval);
  }
  return false;
}

async function rectOf(cdp, selector) {
  return evalJs(cdp, `new Promise((resolve) => {
    const el = document.querySelector(${q(selector)});
    if (!el) { resolve(null); return; }
    const read = () => {
      const r = el.getBoundingClientRect();
      const cx = r.x + r.width / 2;
      const cy = r.y + r.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      return {
        x: cx, y: cy, w: r.width, h: r.height,
        hitOk: Boolean(hit && (hit === el || el.contains(hit))),
        hit: hit ? hit.tagName + (hit.id ? '#' + hit.id : '') : null,
      };
    };
    // iPhone 视口只有 844 高，灯光/动作/声音抽屉与表情库入口都在首屏之下：不滚过去，触摸点落在视口外，点击静默失效（2026-12-07 实证：移动端 14/31 项因此级联失败）。
    // 而且 <details> 刚点开时内容还在展开、文档高度在变，一次滚动够不到，
    // 所以滚到中间后轮询到真的命中为止（最多 ~0.9s）。
    const blocks = ['center', 'start', 'end'];
    let tries = 0;
    const tick = () => {
      const info = read();
      if (info.hitOk || tries >= 25) { resolve(info); return; }
      tries += 1;
      // 每 3 次重滚一次并轮换对齐：<details> 展开动画期间布局在变，每次都用同一种对齐
      // 可能一直卡在同一个被遮挡的位置。
      if (tries % 3 === 0) el.scrollIntoView({ block: blocks[(tries / 3) % 3], inline: 'nearest' });
      setTimeout(tick, 80);
    };
    el.scrollIntoView({ block: 'center', inline: 'nearest' });
    setTimeout(tick, 120); // 先让展开动画落定，再开始判定命中
  })`);
}

function makeClicker(cdp, mobile) {
  if (!mobile) {
    return async (selector) => {
      const r = await rectOf(cdp, selector);
      if (!r) throw new Error(`找不到元素 ${selector}`);
      if (!r.hitOk) throw new Error(`元素不在视口内或被遮挡 ${selector}（命中 ${r.hit}）`);
      await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: r.x, y: r.y });
      await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: r.x, y: r.y, button: 'left', clickCount: 1 });
      await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: r.x, y: r.y, button: 'left', clickCount: 1 });
      await sleepMs(140);
    };
  }
  return async (selector) => {
    const r = await rectOf(cdp, selector);
    if (!r) throw new Error(`找不到元素 ${selector}`);
    if (!r.hitOk) throw new Error(`元素不在视口内或被遮挡 ${selector}（命中 ${r.hit}）`);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: r.x, y: r.y, id: 1 }] });
    await sleepMs(60);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await sleepMs(140);
  };
}

// 抽屉展开：轻点偶尔会被丢掉（前面刚跑完一批量触摸突发时），没展开就再点一次，
// 最多 3 次。返回最终是否展开——调用方据此决定要不要继续点抽屉里的控件。
async function openDrawer(cdp, click, detailsSelector, timeout = 2000) {
  const isOpen = () => evalJs(cdp, `document.querySelector(${q(detailsSelector)})?.open === true`);
  if (await isOpen()) return true;
  for (let attempt = 0; attempt < 3; attempt++) {
    await click(`${detailsSelector} > summary`);
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if (await isOpen()) return true;
      await sleepMs(120);
    }
  }
  return false;
}
const chatState = (cdp) => evalJs(cdp, 'window.__stackchanChat?.getState?.() ?? null');
const poseOf = async (cdp) => (await chatState(cdp))?.pose ?? null;
const manualCountOf = async (cdp) => (await chatState(cdp))?.manualCount ?? 0;

// 2026-12-07 设备侧断言：页面本地预览不算「遥控真的进行了」。
// 之前所有断言都只看 manualCount / 本地 pose / 抽屉高亮，恰好只覆盖降级路径，
// 表情库页的 face_pose 曾因此整条链路死亡而审计全绿（猎手A 普查）。
const deviceState = async (stateUrl) => {
  if (!stateUrl) return null;
  try {
    const r = await fetch(stateUrl, { cache: 'no-store' });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
};

async function waitDevice(stateUrl, predicate, timeout = 4000, interval = 150) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeout) {
    last = await deviceState(stateUrl);
    if (last && predicate(last)) return { ok: true, state: last };
    await sleepMs(interval);
  }
  return { ok: false, state: last };
}

function recordDevice(rows, name, res, describe) {
  if (!res.state) {
    rows.push({ name, ok: false, detail: '读不到后端 /state（设备链路可能已断）' });
    console.log(`[FAIL] ${name}: 读不到后端 /state`);
    return;
  }
  const ok = res.ok;
  rows.push({ name, ok, detail: describe(res.state) });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}: ${describe(res.state)}`);
}

async function dragPath(cdp, dxFrac, dyFrac, mobile, { durationMs = 520, steps = 26, burst = false } = {}) {
  const pad = await evalJs(cdp, `(() => {
    const el = document.querySelector('#joystick, [data-testid="joystick"]');
    if (!el) return null;
    el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    const r = el.getBoundingClientRect();
    return { cx: r.x + r.width / 2, cy: r.y + r.height / 2, radius: r.width / 2 };
  })()`);
  if (!pad) throw new Error('找不到摇杆');
  const tx = pad.cx + pad.radius * dxFrac;
  const ty = pad.cy + pad.radius * dyFrac;
  const before = await manualCountOf(cdp);
  const samples = [];
  const t0 = Date.now();
  if (mobile) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: pad.cx, y: pad.cy, id: 1 }] });
  } else {
    await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: pad.cx, y: pad.cy, button: 'left', clickCount: 1 });
  }
  if (burst) {
    // 高频投喂：不逐个等待 CDP 往返，逼近真手指 100+Hz 的采样率，用来验证下发被节流。
    let pending = [];
    for (let i = 1; i <= steps; i++) {
      const x = pad.cx + ((tx - pad.cx) * i) / steps;
      const y = pad.cy + ((ty - pad.cy) * i) / steps;
      pending.push(mobile
        ? cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y, id: 1 }] })
        : cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y, button: 'left' }));
      if (i % 30 === 0) {
        await Promise.all(pending);
        pending = [];
        await sleepMs(30);
      }
    }
    await Promise.all(pending);
    await sleepMs(150);
  } else {
    for (let i = 1; i <= steps; i++) {
      const x = pad.cx + ((tx - pad.cx) * i) / steps;
      const y = pad.cy + ((ty - pad.cy) * i) / steps;
      if (mobile) {
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y, id: 1 }] });
      } else {
        await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y, button: 'left' });
      }
      await sleepMs(durationMs / steps);
      samples.push(await poseOf(cdp));
    }
  }
  if (mobile) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  } else {
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: tx, y: ty, button: 'left', clickCount: 1 });
  }
  await sleepMs(180);
  const elapsedMs = Date.now() - t0;
  const after = await manualCountOf(cdp);
  return { samples, sent: after - before, steps, elapsedMs, last: await poseOf(cdp) };
}

async function main() {
  const args = { url: null, port: 9333, mobile: false, state: null };
  for (let i = 2; i < process.argv.length; i++) {
    const a = process.argv[i];
    if (a === '--url') args.url = process.argv[++i];
    else if (a === '--port') args.port = Number(process.argv[++i]);
    else if (a === '--mobile') args.mobile = true;
    else if (a === '--state') args.state = process.argv[++i];
  }
  if (!args.url) {
    console.log('用法: node tests/p1/click_regression.js --url <页面地址> [--state <后端 /state 地址>] [--mobile] [--port <CDP 端口>]');
    process.exit(2);
  }

  const chrome = await launchChrome({ port: args.port, headless: true });
  let cdp;
  try {
    const view = args.mobile ? { width: IPHONE_13.width, height: IPHONE_13.height } : { width: 1440, height: 900 };
    const page = await openPage(chrome.port, args.url, view);
    cdp = page.cdp;
    cdp.on('Runtime.exceptionThrown', (p) => {
      const d = p.exceptionDetails?.exception?.description || p.exceptionDetails?.text || '页面异常';
      pageErrors.push(d.split('\n')[0]);
    });
    if (args.mobile) {
      await cdp.send('Emulation.setDeviceMetricsOverride', {
        width: IPHONE_13.width,
        height: IPHONE_13.height,
        deviceScaleFactor: IPHONE_13.dpr,
        mobile: true,
      });
      await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
      await sleepMs(400);
    }
    const click = makeClicker(cdp, args.mobile);
    await waitFor(cdp, 'Boolean(window.__stackchanChat)', 8000);
    const connected = await waitFor(cdp, 'window.__stackchanChat.getState().deviceConnected', 12000);
    record('页面就绪且设备在线', connected, connected ? 'getState().deviceConnected' : '12s 内未连上后端/设备');

    // 1. 连接对话框
    await click('#connectionBtn');
    const dialogOpen = await waitFor(cdp, `document.getElementById('connectionDialog')?.open === true`, 3000);
    const detail = await evalJs(cdp, `document.getElementById('connectionDetail')?.textContent || ''`);
    record('连接对话框可打开且有状态文案', dialogOpen && detail.length > 0,
      `open=${dialogOpen} · ${detail.slice(0, 36)}`);
    await click('#closeDialog');
    const dialogClosed = await waitFor(cdp, `document.getElementById('connectionDialog')?.open === false`, 3000);
    record('连接对话框可关闭', dialogClosed, dialogClosed ? '已关闭' : '仍打开');

    // 2. 导航视图切换（聊天 → 操控 → 视觉 → 操控）
    await click('#viewLink');
    const toControl = await waitFor(cdp,
      `window.__stackchanChat.getState().view === 'control' && document.getElementById('joystick').getBoundingClientRect().width > 0`, 3000);
    record('聊天 → 操控（摇杆出现）', toControl, toControl ? 'view=control 且摇杆可见' : '未进入操控视图');
    await click('#visionLink');
    const toVision = await waitFor(cdp,
      `window.__stackchanChat.getState().view === 'vision' && document.getElementById('fwVisionPanel').getBoundingClientRect().height > 0 && !document.getElementById('joystick').getBoundingClientRect().width`, 3000);
    record('操控 → 视觉（视觉面板出现、摇杆隐藏）', toVision, toVision ? 'view=vision' : '未进入视觉视图');
    await click('#viewLink');
    const backControl = await waitFor(cdp,
      `window.__stackchanChat.getState().view === 'control' && document.getElementById('joystick').getBoundingClientRect().width > 0`, 3000);
    record('视觉 → 操控', backControl, backControl ? '已回到操控' : '未回到操控');

    // 3. 灯光抽屉（第一个 details.drawer）
    const ledOpen = await openDrawer(cdp, click, 'details.drawer');
    await click('#ledOffBtn');
    const offOk = await waitFor(cdp,
      `document.getElementById('ledOffBtn').classList.contains('is-active') && (document.getElementById('ledName')?.textContent || '').includes('已关闭')`, 2000);
    record('灯光抽屉：关闭灯光', ledOpen && offOk, offOk ? '按钮高亮且名称同步为已关闭' : '未同步');
    if (args.state) {
      recordDevice(rows, '设备侧：关闭灯光真的到了设备',
        await waitDevice(args.state, (s) => s.rgb_mode === 'off'),
        (s) => `state.rgb_mode=${s.rgb_mode} rgb_preset=${s.rgb_preset}`);
    }
    await click('#ledFollowBtn');
    const followOk = await waitFor(cdp,
      `document.getElementById('ledFollowBtn').classList.contains('is-active') && (document.getElementById('ledName')?.textContent || '').includes('跟随情绪')`, 2000);
    record('灯光抽屉：跟随情绪', followOk, followOk ? '按钮高亮且名称同步为跟随情绪' : '未同步');
    if (args.state) {
      recordDevice(rows, '设备侧：跟随情绪真的到了设备',
        await waitDevice(args.state, (s) => s.rgb_mode === 'follow'),
        (s) => `state.rgb_mode=${s.rgb_mode}`);
    }

    // 4. 动作与表情抽屉
    const actOpen = await openDrawer(cdp, click, 'details:has(#openExprBtn)');
    await click('[data-preset="nod"]');
    const nodActive = await evalJs(cdp, `document.querySelector('[data-preset="nod"]')?.classList.contains('is-active') === true`);
    const nodLabel = await evalJs(cdp, `document.getElementById('actionLabel')?.textContent || ''`);
    record('动作抽屉：点头', actOpen && nodActive && nodLabel === '点头', `高亮=${nodActive} · 标签=${nodLabel}`);
    if (args.state) {
      recordDevice(rows, '设备侧：点头动作真的到了设备',
        await waitDevice(args.state, (s) => s.motion === 'gesture'),
        (s) => `state.motion=${s.motion}`);
      // 手势播完自回 idle（固件 motion.cpp:230；模拟器已对齐）。前端只发一帧 motion、不发 stop，
      // 播放中点下一个动作必被 E_BAD_STATE 拒收——等它退出 gesture 再点，巡视才真的到设备。
      recordDevice(rows, '设备侧：点头播完已退出 gesture',
        await waitDevice(args.state, (s) => s.motion !== 'gesture', 5000),
        (s) => 'state.motion=' + s.motion);
    }
    await click('[data-preset="scan"]');
    const scanLabel = await waitFor(cdp, `(document.getElementById('actionLabel')?.textContent || '') === '巡视'`, 2000);
    record('动作抽屉：巡视', scanLabel, scanLabel ? '标签同步为巡视' : '标签未同步');
    if (args.state) {
      recordDevice(rows, '设备侧：巡视动作真的到了设备',
        await waitDevice(args.state, (s) => s.motion === 'gesture'),
        (s) => 'state.motion=' + s.motion);
    }
    // PRESETS.scan 会在 950ms 后再发一帧 emotion=neutral（chat.js 的表情时间线）。不等它落定
    // 就去点表情库，那一帧会把刚选的表情盖掉——2026-12-07 实证：iPhone 旅程 3 次里 2 次偶发失败。
    await sleepMs(1300);

    // 5. 表情库入口
    await click('#openExprBtn');
    const exprView = await waitFor(cdp,
      `window.__stackchanChat.getState().view === 'expressions' && document.getElementById('exprPanel').getBoundingClientRect().height > 0`, 3000);
    record('表情库入口可打开', exprView, exprView ? 'view=expressions 且面板可见' : '未打开');
    await click('#exprPresets [data-expr="happy"]');
    const happyOk = await evalJs(cdp, `document.querySelector('#exprPresets [data-expr="happy"]')?.classList.contains('is-active') === true`);
    record('表情库：选开心', happyOk, happyOk ? '预设高亮' : '未高亮');
    if (args.state) {
      recordDevice(rows, '设备侧：表情库选中的表情真的到了设备',
        await waitDevice(args.state, (s) => s.emotion === 'happy'),
        (s) => `state.emotion=${s.emotion}`);
    }
    const blinkBefore = await evalJs(cdp, `window.__stackchanChat.face.blinkStart`);
    await click('#exprBlinkBtn');
    const blinkAfter = await evalJs(cdp, `window.__stackchanChat.face.blinkStart`);
    record('表情库：立即眨眼', Number(blinkAfter) > Number(blinkBefore), `blinkStart ${blinkBefore} -> ${blinkAfter}`);
    // 2026-12-07 回归：face_pose 曾因 view==='expressions' 与 canMove() 内的 view==='control'
    // 互斥而恒假，表情库页整条「滑块 → 真机屏」链路死亡，而审计只看本地预览所以全绿。
    await evalJs(cdp, `(() => {
      const s = document.getElementById('slRx');
      if (!s) return false;
      s.value = '17';
      s.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`);
    if (args.state) {
      recordDevice(rows, '设备侧：表情库滑块真的覆盖了真机屏姿态',
        await waitDevice(args.state, (s) => s.pose_active === true),
        (s) => `state.pose_active=${s.pose_active}`);
    }
    await click('#viewLink');
    const backFromExpr = await waitFor(cdp, `window.__stackchanChat.getState().view === 'control'`, 3000);
    record('表情库 → 返回操控', backFromExpr, backFromExpr ? '已回到操控' : '未回到操控');

    // 6. 声音抽屉（开关 + 单一主音量）
    const voiceOpen = await openDrawer(cdp, click, '#voiceDrawer');
    await click('#voiceEnabled');
    const muted = await waitFor(cdp,
      `(document.getElementById('voiceEnabledVal')?.textContent || '') === '关' && document.getElementById('voiceEnabled').checked === false`, 2000);
    record('声音抽屉：关闭回复语音', voiceOpen && muted, muted ? '开关关闭且读数同步为关' : '未同步');
    await click('#voiceEnabled');
    const unmuted = await waitFor(cdp, `(document.getElementById('voiceEnabledVal')?.textContent || '') === '开'`, 2000);
    record('声音抽屉：重新开启回复语音', unmuted, unmuted ? '读数同步为开' : '未同步');
    const volOk = await evalJs(cdp, `(() => {
      const s = document.getElementById('voiceVolume');
      if (!s) return false;
      s.value = '30';
      s.dispatchEvent(new Event('input', { bubbles: true }));
      return (document.getElementById('voiceVolumeVal')?.textContent || '') === '30%';
    })()`);
    record('声音抽屉：主音量拖到 30%', volOk, volOk ? '读数同步为 30%' : '读数未同步');
    if (args.state) {
      recordDevice(rows, '设备侧：主音量真的写到了设备',
        await waitDevice(args.state, (s) => s.volume === 30),
        (s) => `state.volume=${s.volume}`);
    }

    // 7. 摇杆：方向 / 突发节流 / Home 回正
    const right = await dragPath(cdp, 0.65, 0, args.mobile);
    record('摇杆右推方向 (yaw>0)', Boolean(right.last) && right.last.yaw > 5 && Math.abs(right.last.pitch - 45) <= 8,
      right.last ? `末帧 yaw=${right.last.yaw.toFixed(1)} pitch=${right.last.pitch.toFixed(1)} · 下发 ${right.sent} 帧` : '无位姿');
    if (args.state && right.last) {
      const wantYaw = right.last.yaw;
      recordDevice(rows, '设备侧：摇杆右推的目标角真的到了设备',
        await waitDevice(args.state, (s) => Math.abs(s.target_yaw - wantYaw) <= 3),
        (s) => `state.target_yaw=${s.target_yaw} · 页面指令 ${wantYaw.toFixed(1)}`);
    }
    const up = await dragPath(cdp, 0, -0.65, args.mobile);
    record('摇杆上推方向 (pitch>45)', Boolean(up.last) && up.last.pitch > 50 && Math.abs(up.last.yaw) <= 8,
      up.last ? `末帧 yaw=${up.last.yaw.toFixed(1)} pitch=${up.last.pitch.toFixed(1)} · 下发 ${up.sent} 帧` : '无位姿');
    const left = await dragPath(cdp, -0.65, 0, args.mobile);
    record('摇杆左推方向 (yaw<0)', Boolean(left.last) && left.last.yaw < -5,
      left.last ? `末帧 yaw=${left.last.yaw.toFixed(1)} · 下发 ${left.sent} 帧` : '无位姿');

    // 突发高频输入：下发帧率必须被节流（不是直通），按实际耗时折算 Hz。
    const burst = await dragPath(cdp, 0.55, 0, args.mobile, { burst: true, steps: 120 });
    const hz = burst.elapsedMs > 0 ? (burst.sent / burst.elapsedMs) * 1000 : 0;
    const capOk = burst.sent >= 3 && hz <= 60;
    record('摇杆突发输入被节流（≤60Hz）', capOk,
      `${burst.sent} 帧 / ${burst.steps} 次输入 / ${burst.elapsedMs}ms ≈ ${hz.toFixed(1)}Hz`);

    await evalJs(cdp, `document.getElementById('joystick').dispatchEvent(new KeyboardEvent('keydown',{key:'Home',bubbles:true,cancelable:true}))`);
    const centered = await waitFor(cdp,
      `(() => { const p = window.__stackchanChat.getState().pose; return Math.abs(p.yaw) < 2 && Math.abs(p.pitch - 45) < 2; })()`, 3000);
    record('摇杆 Home 键回正 (0°, 45°)', centered, centered ? '位姿已回中' : '未回中');

    // 8. 聊天发送
    await click('#viewLink');
    const toChat = await waitFor(cdp, `window.__stackchanChat.getState().view === 'chat'`, 3000);
    const before = await evalJs(cdp, `document.querySelectorAll('#messages .message').length`);
    await evalJs(cdp, `(() => {
      const e = document.getElementById('messageInput');
      e.value = '点击回归自检';
      e.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    const sendEnabled = await evalJs(cdp, `document.getElementById('sendBtn')?.disabled === false`);
    await click('#sendBtn');
    const sent = await waitFor(cdp, `document.querySelectorAll('#messages .message').length >= ${before + 1}`, 3000);
    record('聊天发送：消息进入对话', toChat && sendEnabled && sent,
      `消息 ${before} -> ${await evalJs(cdp, `document.querySelectorAll('#messages .message').length`)}`);

    // 9. 页面 JS 异常
    record('页面无 JS 异常', pageErrors.length === 0, pageErrors.length ? pageErrors.join(' | ') : '无');
  } catch (err) {
    record('运行器', false, `异常: ${err.message}`);
  } finally {
    try {
      cdp?.close();
      await chrome.close();
    } catch {
      /* ignore */
    }
  }

  const failed = rows.filter((r) => !r.ok).length;
  console.log(JSON.stringify({ total: rows.length, failed }));
  process.exit(failed > 0 ? 1 : 0);
}

main().catch((e) => {
  console.error('[FAIL] 运行器异常:', e.message);
  process.exit(1);
});