// 端到端用户旅程回归：完整模拟一个真实用户从打开页面到断网恢复的全流程。
// 顺序（桌面 / iPhone 390x844 各跑一遍）：
//   1. 打开页面 → 设备在线（页面侧 + 后端 /state 侧）
//   2. 聊天 → 操控（摇杆出现）
//   3. 摇杆画圆 / 慢调 / 急停（只认 manualCount 真的涨了的采样）
//   4. 设备侧：摇杆目标角真的到了设备
//   5. 摇杆 Home 键回正
//   6. 设备事件：摇晃（设备侧 dizzy）/ 摸头（设备侧 happy）
//   7. 灯光抽屉：关闭 / 跟随情绪（+ 设备侧 rgb_mode）
//   8. 动作抽屉：点头（+ 设备侧 motion）/ 巡视
//   9. 表情库：选惊讶（+ 设备侧 emotion）/ 滑块（+ 设备侧 pose_active）/ 返回操控
//  10. 声音抽屉：关 / 开回复语音、主音量 30%（+ 设备侧 volume）
//  11. 断网：只做本地预览、一帧不下发 → 恢复重连 → 可继续下发
//  12. 聊天发送
//  13. 全程无 JS 报错 / 无卡顿 / 无内存泄漏
//
// 2026-12-07 重写（对齐当前 web/）：旧版整篇读的是已删除的页面契约——
//   window.__stackchanTest、conn-status、center-btn、monitor-drawer / eventList / event-row、
//   rgb-preset-* / rgb-dot-btn / rgb-brightness、screen-mirror、headerBattery、
//   hudYaw / hudPitch、action-*、brightnessVal——没有一个还在 web/ 里，旧版必然整篇 FAIL。
//   后台监控抽屉与事件流已被产品瘦身删除，设备事件改由后端 /state 断言。
//   摇杆给的是绝对位姿，且 pose 在 observer / 离线 / 回复中也会被本地预览改写，
//   所以「下发帧」一律只认 manualCount 真的涨了的采样。
//
// 设备侧事件通过模拟器控制口注入：--sim-ws ws://127.0.0.1:8799
// 用法：
//   node tests/p1/user_journey.js --url "<页面地址>" --sim-ws ws://127.0.0.1:8799 [--state http://127.0.0.1:8765/state] [--mobile]
import { launchChrome, openPage, evalJs, sleepMs, IPHONE_13 } from './cdp.js';

const q = (s) => JSON.stringify(s);
const rows = [];
let pageErrors = [];

function record(name, ok, detail) {
  rows.push({ name, ok, detail });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}: ${detail}`);
}

function skip(name, why) {
  console.log(`[SKIP] ${name}: ${why}`);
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
    // iPhone 视口只有 844 高，灯光/动作/声音抽屉与表情库入口都在首屏之下：不滚过去，触摸点落在视口外，点击静默失效（2026-12-07 实证：移动端整段级联失败）。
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
const manualCountOf = async (cdp) => (await chatState(cdp))?.manualCount ?? 0;

async function deviceState(stateUrl) {
  if (!stateUrl) return null;
  try {
    const r = await fetch(stateUrl, { cache: 'no-store' });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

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

function recordDevice(name, res, describe) {
  if (!res.state) {
    record(name, false, '读不到后端 /state（设备链路可能已断）');
    return;
  }
  record(name, res.ok, describe(res.state));
}

async function padInfo(cdp) {
  return evalJs(cdp, `(() => {
    const el = document.querySelector('#joystick, [data-testid="joystick"]');
    if (!el) return null;
    el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    const r = el.getBoundingClientRect();
    return { cx: r.x + r.width / 2, cy: r.y + r.height / 2, radius: r.width / 2 };
  })()`);
}

function ptrCmd(cdp, mobile, type, x, y) {
  if (mobile) {
    if (type === 'start') return cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y, id: 1 }] });
    if (type === 'move') return cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y, id: 1 }] });
    return cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  }
  if (type === 'start') return cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
  if (type === 'move') return cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y, button: 'left' });
  return cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
}

// 只把 manualCount 真的涨了的采样算成「下发帧」。
function makeSampler(cdp) {
  let lastCount = null;
  const sent = [];
  return {
    sent,
    async start() { lastCount = await manualCountOf(cdp); },
    async sample() {
      const st = await chatState(cdp);
      if (!st) return;
      const c = st.manualCount ?? 0;
      if (lastCount === null) { lastCount = c; return; }
      if (c > lastCount) {
        lastCount = c;
        sent.push({ yaw: st.pose?.yaw, pitch: st.pose?.pitch });
      }
    },
  };
}

async function dragCircle(cdp, mobile, { radiusFrac = 0.6, points = 24, durationMs = 1000 } = {}) {
  const pad = await padInfo(cdp);
  if (!pad) throw new Error('找不到摇杆');
  const s = makeSampler(cdp);
  await s.start();
  const r = pad.radius * radiusFrac;
  await ptrCmd(cdp, mobile, 'start', pad.cx + r, pad.cy);
  for (let i = 1; i <= points; i++) {
    const a = (i / points) * Math.PI * 2;
    await ptrCmd(cdp, mobile, 'move', pad.cx + Math.cos(a) * r, pad.cy + Math.sin(a) * r);
    await sleepMs(durationMs / points);
    await s.sample();
  }
  await ptrCmd(cdp, mobile, 'end', pad.cx, pad.cy);
  await sleepMs(220);
  await s.sample();
  return s.sent;
}

async function dragLinear(cdp, mobile, dxFrac, dyFrac, { durationMs = 800, steps = 20 } = {}) {
  const pad = await padInfo(cdp);
  if (!pad) throw new Error('找不到摇杆');
  const s = makeSampler(cdp);
  await s.start();
  const tx = pad.cx + pad.radius * dxFrac;
  const ty = pad.cy + pad.radius * dyFrac;
  await ptrCmd(cdp, mobile, 'start', pad.cx, pad.cy);
  for (let i = 1; i <= steps; i++) {
    await ptrCmd(cdp, mobile, 'move', pad.cx + ((tx - pad.cx) * i) / steps, pad.cy + ((ty - pad.cy) * i) / steps);
    await sleepMs(durationMs / steps);
    await s.sample();
  }
  await ptrCmd(cdp, mobile, 'end', tx, ty);
  await sleepMs(220);
  await s.sample();
  return s.sent;
}

async function abruptStop(cdp, mobile) {
  const pad = await padInfo(cdp);
  if (!pad) throw new Error('找不到摇杆');
  const s = makeSampler(cdp);
  await s.start();
  const tx = pad.cx + pad.radius * 0.7;
  await ptrCmd(cdp, mobile, 'start', pad.cx, pad.cy);
  let pending = [];
  for (let i = 1; i <= 40; i++) {
    pending.push(ptrCmd(cdp, mobile, 'move', pad.cx + ((tx - pad.cx) * i) / 40, pad.cy));
    if (i % 20 === 0) {
      await Promise.all(pending);
      pending = [];
      await sleepMs(20);
      await s.sample();
    }
  }
  await Promise.all(pending);
  await ptrCmd(cdp, mobile, 'end', tx, pad.cy); // 立即急停
  await sleepMs(220);
  await s.sample();
  return s.sent;
}

function openSimWs(url) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
    ws.addEventListener('open', () => resolve(ws), { once: true });
    ws.addEventListener('error', () => reject(new Error('模拟器控制口连接失败')), { once: true });
  });
}

async function inject(ws, obj) {
  ws.send(JSON.stringify(obj));
  await sleepMs(120);
}

async function heapUsed(cdp) {
  const { metrics } = await cdp.send('Performance.getMetrics');
  const m = metrics.find((x) => x.name === 'JSHeapUsedSize');
  return m ? m.value : 0;
}

async function measureFps(cdp) {
  return evalJs(cdp, `new Promise((resolve) => {
    let frames = 0;
    const t0 = performance.now();
    const tick = () => {
      frames++;
      const dt = performance.now() - t0;
      if (dt < 2000) requestAnimationFrame(tick);
      else resolve(frames / (dt / 1000));
    };
    requestAnimationFrame(tick);
  })`);
}

async function main() {
  const args = { url: null, port: 9333, mobile: false, simWs: null, state: null };
  for (let i = 2; i < process.argv.length; i++) {
    const a = process.argv[i];
    if (a === '--url') args.url = process.argv[++i];
    else if (a === '--port') args.port = Number(process.argv[++i]);
    else if (a === '--mobile') args.mobile = true;
    else if (a === '--sim-ws') args.simWs = process.argv[++i];
    else if (a === '--state') args.state = process.argv[++i];
  }
  if (!args.url) {
    console.log('用法: node tests/p1/user_journey.js --url <页面地址> [--sim-ws ws://...] [--state http://.../state] [--mobile] [--port <CDP 端口>]');
    process.exit(2);
  }

  const chrome = await launchChrome({ port: args.port, headless: true });
  let cdp;
  let simWs = null;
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
    await cdp.send('Performance.enable');
    const heapStart = await heapUsed(cdp);

    // ---- 1. 打开页面 → 设备在线 ----
    const hookReady = await waitFor(cdp, 'Boolean(window.__stackchanChat)', 8000);
    const online = await waitFor(cdp, 'window.__stackchanChat.getState().deviceConnected === true', 12000);
    record('打开页面即连上设备', hookReady && online, online ? 'getState().deviceConnected' : '12s 内未连上后端/设备');
    if (args.state) {
      // /state 是设备状态快照，没有 device_connected 字段（那个在 /healthz）；能读到 emotion 即链路通。
      const dev = await waitDevice(args.state, (s) => typeof s.emotion === 'string', 4000);
      recordDevice('设备侧：后端 /state 可读且有设备状态', dev, (s) => `emotion=${s.emotion} target_yaw=${s.target_yaw}`);
    }

    // ---- 2. 聊天 → 操控 ----
    await click('#viewLink');
    const toControl = await waitFor(cdp,
      `window.__stackchanChat.getState().view === 'control' && document.getElementById('joystick').getBoundingClientRect().width > 0`, 3000);
    record('进入操控视图（摇杆出现）', toControl, toControl ? 'view=control 且摇杆可见' : '未进入操控视图');

    // ---- 3. 摇杆画圆 / 慢调 / 急停 ----
    const circle = await dragCircle(cdp, args.mobile);
    const yaws = circle.map((c) => c.yaw);
    const pitches = circle.map((c) => c.pitch);
    const circleOk = circle.length >= 8
      && Math.max(...yaws) > 10 && Math.min(...yaws) < -10
      && Math.max(...pitches) > 50 && Math.min(...pitches) < 40;
    record('摇杆画圆（四向可达且真的下发）', circleOk,
      circle.length
        ? `下发 ${circle.length} 帧 · yaw ${Math.min(...yaws).toFixed(0)}..${Math.max(...yaws).toFixed(0)} · pitch ${Math.min(...pitches).toFixed(0)}..${Math.max(...pitches).toFixed(0)}`
        : '一帧都没下发');

    const slow = await dragLinear(cdp, args.mobile, 0.5, 0, { durationMs: 800, steps: 20 });
    const slowLast = slow.at(-1);
    record('摇杆慢调平滑下发', slow.length >= 5 && Boolean(slowLast) && slowLast.yaw > 5,
      slowLast ? `下发 ${slow.length} 帧 · 末帧 yaw=${slowLast.yaw.toFixed(1)}` : '无下发');

    const abrupt = await abruptStop(cdp, args.mobile);
    const abruptLast = abrupt.at(-1);
    const abruptOk = Boolean(abruptLast) && Number.isFinite(abruptLast.yaw) && Number.isFinite(abruptLast.pitch)
      && Math.abs(abruptLast.yaw) <= 128 && abruptLast.pitch >= 3 && abruptLast.pitch <= 65;
    record('摇杆急停不越界', abruptOk,
      abruptLast ? `下发 ${abrupt.length} 帧 · 末帧 yaw=${abruptLast.yaw.toFixed(1)} pitch=${abruptLast.pitch.toFixed(1)}` : '无下发');
    // 急停是一次 40 个批量触摸的突发；不等 Chrome 的触摸序列彻底释放就点下一个控件，
    // 那次轻点会被丢掉（2026-12-07 实证：iPhone 旅程偶发「抽屉没展开」）。
    await sleepMs(500);

    // ---- 4. 设备侧：摇杆目标角真的到了设备 ----
    // 用急停那一帧比：它才是设备此刻的目标角（慢调的目标角已经被急停覆盖）。
    if (args.state && abruptLast) {
      const wantYaw = abruptLast.yaw;
      recordDevice('设备侧：摇杆目标角真的到了设备',
        await waitDevice(args.state, (s) => Math.abs(s.target_yaw - wantYaw) <= 3),
        (s) => `state.target_yaw=${s.target_yaw} · 页面指令 ${wantYaw.toFixed(1)}`);
    }

    // ---- 5. Home 键回正 ----
    await evalJs(cdp, `document.getElementById('joystick').dispatchEvent(new KeyboardEvent('keydown',{key:'Home',bubbles:true,cancelable:true}))`);
    const centered = await waitFor(cdp,
      `(() => { const p = window.__stackchanChat.getState().pose; return Math.abs(p.yaw) < 2 && Math.abs(p.pitch - 45) < 2; })()`, 3000);
    record('摇杆 Home 键回正 (0°, 45°)', centered, centered ? '位姿已回中' : '未回中');

    // ---- 6. 设备事件：摇晃 / 摸头 ----
    if (args.simWs && args.state) {
      try {
        simWs = await openSimWs(args.simWs);
      } catch (e) {
        record('模拟器控制口连接', false, e.message);
      }
      if (simWs) {
        // 先摸头把表情钉到 happy，再摇晃看成 dizzy，最后再摸头回 happy——三次都是真迁移。
        // 直接先摇晃的话，设备若本来就停在 dizzy，断言会变成假绿。
        await inject(simWs, { type: 'sim_inject', action: 'touch', gesture: 'Press' });
        recordDevice('设备侧：摸头后表情转 happy',
          await waitDevice(args.state, (s) => s.emotion === 'happy', 4000),
          (s) => `state.emotion=${s.emotion}`);
        await inject(simWs, { type: 'sim_inject', action: 'shake' });
        recordDevice('设备侧：摇晃后表情转 dizzy',
          await waitDevice(args.state, (s) => s.emotion === 'dizzy', 3000),
          (s) => `state.emotion=${s.emotion}`);
        await inject(simWs, { type: 'sim_inject', action: 'touch', gesture: 'Press' });
        recordDevice('设备侧：再摸头表情回 happy',
          await waitDevice(args.state, (s) => s.emotion === 'happy', 4000),
          (s) => `state.emotion=${s.emotion}`);
      }
    } else {
      skip('设备事件注入（摇晃 / 摸头）', '未提供 --sim-ws 或 --state');
    }

    // ---- 7. 灯光抽屉 ----
    const ledOpen = await openDrawer(cdp, click, 'details.drawer');
    await click('#ledOffBtn');
    const offOk = await waitFor(cdp,
      `document.getElementById('ledOffBtn').classList.contains('is-active') && (document.getElementById('ledName')?.textContent || '').includes('已关闭')`, 2000);
    record('灯光抽屉：关闭灯光', ledOpen && offOk, offOk ? '按钮高亮且名称同步为已关闭' : '未同步');
    if (args.state) {
      recordDevice('设备侧：关闭灯光真的到了设备',
        await waitDevice(args.state, (s) => s.rgb_mode === 'off'),
        (s) => `state.rgb_mode=${s.rgb_mode} rgb_preset=${s.rgb_preset}`);
    }
    await click('#ledFollowBtn');
    const followOk = await waitFor(cdp,
      `document.getElementById('ledFollowBtn').classList.contains('is-active') && (document.getElementById('ledName')?.textContent || '').includes('跟随情绪')`, 2000);
    record('灯光抽屉：跟随情绪', followOk, followOk ? '按钮高亮且名称同步为跟随情绪' : '未同步');

    // ---- 8. 动作抽屉 ----
    const actOpen = await openDrawer(cdp, click, 'details:has(#openExprBtn)');
    await click('[data-preset="nod"]');
    const nodActive = await evalJs(cdp, `document.querySelector('[data-preset="nod"]')?.classList.contains('is-active') === true`);
    const nodLabel = await evalJs(cdp, `document.getElementById('actionLabel')?.textContent || ''`);
    record('动作抽屉：点头', actOpen && nodActive && nodLabel === '点头', `高亮=${nodActive} · 标签=${nodLabel}`);
    if (args.state) {
      recordDevice('设备侧：点头动作真的到了设备',
        await waitDevice(args.state, (s) => s.motion === 'gesture'),
        (s) => `state.motion=${s.motion}`);
      // 手势播完自回 idle（固件 motion.cpp:230；模拟器已对齐）。前端只发一帧 motion、不发 stop，
      // 播放中点下一个动作必被 E_BAD_STATE 拒收——等它退出 gesture 再点，巡视才真的到设备。
      recordDevice('设备侧：点头播完已退出 gesture',
        await waitDevice(args.state, (s) => s.motion !== 'gesture', 5000),
        (s) => 'state.motion=' + s.motion);
    }
    await click('[data-preset="scan"]');
    const scanLabel = await waitFor(cdp, `(document.getElementById('actionLabel')?.textContent || '') === '巡视'`, 2000);
    record('动作抽屉：巡视', scanLabel, scanLabel ? '标签同步为巡视' : '标签未同步');
    if (args.state) {
      recordDevice('设备侧：巡视动作真的到了设备',
        await waitDevice(args.state, (s) => s.motion === 'gesture'),
        (s) => 'state.motion=' + s.motion);
    }
    // PRESETS.scan 会在 950ms 后再发一帧 emotion=neutral（chat.js 的表情时间线）。不等它落定
    // 就去点表情库，那一帧会把刚选的表情盖掉——2026-12-07 实证：iPhone 旅程 3 次里 2 次偶发失败。
    await sleepMs(1300);

    // ---- 9. 表情库 ----
    await click('#openExprBtn');
    const exprView = await waitFor(cdp,
      `window.__stackchanChat.getState().view === 'expressions' && document.getElementById('exprPanel').getBoundingClientRect().height > 0`, 3000);
    record('表情库入口可打开', exprView, exprView ? 'view=expressions 且面板可见' : '未打开');
    await click('#exprPresets [data-expr="surprised"]');
    const surprisedOk = await evalJs(cdp, `document.querySelector('#exprPresets [data-expr="surprised"]')?.classList.contains('is-active') === true`);
    record('表情库：选惊讶', surprisedOk, surprisedOk ? '预设高亮' : '未高亮');
    if (args.state) {
      recordDevice('设备侧：表情库选中的表情真的到了设备',
        await waitDevice(args.state, (s) => s.emotion === 'surprised'),
        (s) => `state.emotion=${s.emotion}`);
    }
    await evalJs(cdp, `(() => {
      const s = document.getElementById('slRx');
      if (!s) return false;
      s.value = '17';
      s.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`);
    if (args.state) {
      recordDevice('设备侧：表情库滑块真的覆盖了真机屏姿态',
        await waitDevice(args.state, (s) => s.pose_active === true),
        (s) => `state.pose_active=${s.pose_active}`);
    }
    await click('#viewLink');
    const backFromExpr = await waitFor(cdp, `window.__stackchanChat.getState().view === 'control'`, 3000);
    record('表情库 → 返回操控', backFromExpr, backFromExpr ? '已回到操控' : '未回到操控');

    // ---- 10. 声音抽屉 ----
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
      recordDevice('设备侧：主音量真的写到了设备',
        await waitDevice(args.state, (s) => s.volume === 30),
        (s) => `state.volume=${s.volume}`);
    }

    // ---- 11. 断网 → 恢复 ----
    await cdp.send('Network.enable');
    await cdp.send('Network.emulateNetworkConditions', {
      offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0,
    });
    const wentOffline = await waitFor(cdp, `window.__stackchanChat.getState().deviceConnected === false`, 6000);
    const countBefore = await manualCountOf(cdp);
    await dragLinear(cdp, args.mobile, -0.95, 0, { durationMs: 200, steps: 6 });
    const poseLeft = (await chatState(cdp))?.pose ?? null;
    await dragLinear(cdp, args.mobile, 0.95, 0, { durationMs: 200, steps: 6 });
    const poseRight = (await chatState(cdp))?.pose ?? null;
    const countAfter = await manualCountOf(cdp);
    const sentWhileOffline = countAfter - countBefore;
    // 摇杆给的是绝对位姿，所以比左右两次落点的绝对差，而不是「拖拽前后」。
    const previewed = Boolean(poseLeft && poseRight && Math.abs(poseRight.yaw - poseLeft.yaw) > 60);
    record('断网：摇杆只做本地预览、一帧不下发', wentOffline && sentWhileOffline === 0 && previewed,
      `离线=${wentOffline} · 下发 ${sentWhileOffline} 帧 · 预览 ${poseLeft ? poseLeft.yaw.toFixed(0) : '?'}° → ${poseRight ? poseRight.yaw.toFixed(0) : '?'}°`);

    await cdp.send('Network.emulateNetworkConditions', {
      offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1,
    });
    const backOnline = await waitFor(cdp, `window.__stackchanChat.getState().deviceConnected === true`, 12000);
    let resumed = [];
    if (backOnline) resumed = await dragLinear(cdp, args.mobile, 0.4, 0, { durationMs: 400, steps: 10 });
    record('恢复网络后自动重连且可继续下发', backOnline && resumed.length > 0,
      `重连=${backOnline} · 恢复后下发 ${resumed.length} 帧`);

    // ---- 12. 聊天发送 ----
    await click('#viewLink');
    const toChat = await waitFor(cdp, `window.__stackchanChat.getState().view === 'chat'`, 3000);
    const msgBefore = await evalJs(cdp, `document.querySelectorAll('#messages .message').length`);
    await evalJs(cdp, `(() => {
      const e = document.getElementById('messageInput');
      e.value = '用户旅程自检';
      e.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    const sendEnabled = await evalJs(cdp, `document.getElementById('sendBtn')?.disabled === false`);
    await click('#sendBtn');
    const sent = await waitFor(cdp, `document.querySelectorAll('#messages .message').length >= ${msgBefore + 1}`, 3000);
    record('聊天发送：消息进入对话', toChat && sendEnabled && sent,
      `消息 ${msgBefore} -> ${await evalJs(cdp, `document.querySelectorAll('#messages .message').length`)}`);

    // ---- 13. 全程无错 / 无卡顿 / 无泄漏 ----
    record('全程无 JS 异常', pageErrors.length === 0, pageErrors.length ? pageErrors.join(' | ') : '无');
    const fps = await measureFps(cdp);
    record('交互后帧率 >= 30fps', fps >= 30, `rAF ${fps.toFixed(1)}fps`);
    const heapEnd = await heapUsed(cdp);
    const heapDeltaMb = (heapEnd - heapStart) / (1024 * 1024);
    record('无内存泄漏 (堆增长 < 25MB)', heapDeltaMb < 25,
      `JS 堆 ${(heapStart / 1048576).toFixed(1)}MB -> ${(heapEnd / 1048576).toFixed(1)}MB (Δ${heapDeltaMb.toFixed(1)}MB)`);
    const domNodes = await evalJs(cdp, `document.getElementsByTagName('*').length`);
    record('DOM 节点数量可控 (< 5000)', domNodes < 5000, `${domNodes} 个节点`);
  } catch (err) {
    record('运行器', false, `异常: ${err.message}`);
  } finally {
    try { simWs?.close(); } catch { /* ignore */ }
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
