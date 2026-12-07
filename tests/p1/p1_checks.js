// P1 网页验收检查项。页面契约见 tests/README.md「P1 页面契约」。
// 2026-12-07：页面早已不再暴露 window.__stackchanTest（chat.js 只暴露 window.__stackchanChat），
// 原来按它写的门禁要么恒假、要么直接 NOT_READY 放绿。这里改读真实存在的字段：
//   window.__stackchanChat.getState()      -> { manualCount, pose:{yaw,pitch}, deviceConnected, view, role }
//   window.__stackchanChat.getRobotState() -> { fps, webgl, ... }
// manualCount 只在真发出 cmd 帧时 +1（chat.js 的 makeFrame 只在 canMove() && ws OPEN 时调用），
// 离线 / 观察者 / 回复中一帧都不发——用它当「下发帧数」比旧的 commands.length 更严格。
import { evalJs, IPHONE_13, sleepMs } from './cdp.js';

export const SELECTORS = {
  joystick: '#joystick, [data-testid="joystick"]',
  canvas: 'canvas',
};

const q = (sel) => JSON.stringify(sel);

const chatState = (cdp) => evalJs(cdp, 'window.__stackchanChat?.getState?.() ?? null');
const robotState = (cdp) => evalJs(cdp, 'window.__stackchanChat?.getRobotState?.() ?? null');
const manualCountOf = async (cdp) => (await chatState(cdp))?.manualCount ?? 0;

const joystickRect = (cdp) => evalJs(cdp, `(() => {
    const el = document.querySelector(${q(SELECTORS.joystick)});
    if (!el) return null;
    el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    const r = el.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height };
  })()`);

export async function checkFps(cdp) {
  const hasCanvas = await evalJs(cdp, `Boolean(document.querySelector(${q(SELECTORS.canvas)}))`);
  if (!hasCanvas) return { status: 'NOT_READY', detail: '页面上没有 canvas，3D 还没做出来' };

  const measured = await evalJs(
    cdp,
    `new Promise((resolve) => {
      let frames = 0;
      const t0 = performance.now();
      const tick = () => {
        frames++;
        const dt = performance.now() - t0;
        if (dt < 3000) requestAnimationFrame(tick);
        else resolve({ fps: frames / (dt / 1000), frames, ms: dt });
      };
      requestAnimationFrame(tick);
    })`,
  );
  const robot = await robotState(cdp);
  const hookFps = Number.isFinite(robot?.fps) ? robot.fps : null;
  const fps = Math.min(measured.fps, hookFps ?? Infinity);
  const ok = fps >= 30;
  return {
    status: ok ? 'PASS' : 'FAIL',
    detail: `rAF 实测 ${measured.fps.toFixed(1)}fps，页面自报 ${hookFps ?? 'n/a'}，门槛 30fps`,
  };
}

export async function emulateIPhone(cdp) {
  await cdp.send('Emulation.setDeviceMetricsOverride', {
    width: IPHONE_13.width,
    height: IPHONE_13.height,
    deviceScaleFactor: IPHONE_13.dpr,
    mobile: true,
  });
  await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
  // 等布局落定再读坐标。setDeviceMetricsOverride 之后立刻 getBoundingClientRect
  // 可能仍是桌面布局（摇杆 y≈550），按它算的触摸点会落在 iPhone 布局的摇杆之外
  // （摇杆已上移到 y≈346~492），表现为「拖拽没产生任何指令」的假失败。
  await sleepMs(300);
}

export async function checkIPhoneFps(cdp) {
  await emulateIPhone(cdp);
  if (!(await evalJs(cdp, `Boolean(document.querySelector(${q(SELECTORS.canvas)}))`))) {
    return { status: 'NOT_READY', detail: '页面上没有 canvas，3D 还没做出来' };
  }
  await sleepMs(2000); // 预热：模型编译/贴图上传会把首帧拉到 10fps 左右，不能拿首秒下结论
  const measured = await evalJs(
    cdp,
    `new Promise((resolve) => {
      let frames = 0;
      const t0 = performance.now();
      const tick = () => {
        frames++;
        const dt = performance.now() - t0;
        if (dt < 3000) requestAnimationFrame(tick);
        else resolve({ fps: frames / (dt / 1000) });
      };
      requestAnimationFrame(tick);
    })`,
  );
  const ok = measured.fps >= 30;
  return {
    status: ok ? 'PASS' : 'FAIL',
    detail: `iPhone 390x844@3x 预热后 rAF ${measured.fps.toFixed(1)}fps，门槛 30fps`,
  };
}

export async function checkTouchScroll(cdp) {
  await emulateIPhone(cdp);
  const rect = await joystickRect(cdp);
  if (!rect) return { status: 'NOT_READY', detail: '找不到摇杆元素 #joystick' };

  const before = await manualCountOf(cdp);
  const y = rect.y;
  const steps = 12;
  await cdp.send('Input.dispatchTouchEvent', {
    type: 'touchStart',
    touchPoints: [{ x: rect.x - rect.w / 3, y, id: 1 }],
  });
  for (let i = 1; i <= steps; i++) {
    const x = rect.x - rect.w / 3 + (rect.w / 3) * 2 * (i / steps);
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchMove',
      touchPoints: [{ x, y, id: 1 }],
    });
  }
  // 拖动过程中必须还能滚动？不，是必须不滚动：中途取一次 scrollY
  const duringScroll = await evalJs(cdp, 'window.scrollY');
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await sleepMs(300);

  const after = await manualCountOf(cdp);
  const scrollY = await evalJs(cdp, 'window.scrollY');
  const scale = await evalJs(cdp, 'window.visualViewport ? window.visualViewport.scale : 1');

  const moved = after > before;
  const ok = scrollY === 0 && duringScroll === 0 && scale === 1 && moved;
  const why = [];
  if (scrollY !== 0 || duringScroll !== 0) why.push(`页面被拖动了 scrollY=${scrollY}/${duringScroll}`);
  if (scale !== 1) why.push(`页面被缩放了 scale=${scale}`);
  if (!moved) why.push('拖拽没产生任何下发帧，摇杆没接住触摸事件');
  return {
    status: ok ? 'PASS' : 'FAIL',
    detail: ok ? `触摸拖动 ${steps} 次，未滚动未缩放，下发 +${after - before} 帧` : why.join('；'),
  };
}

// 断网：产品早已不再锁摇杆（chat.js 的 canPreview() 只看 view 与页面可见性，断网时摇杆
// 照常本地预览）。真正要守的是「断网时一帧都不许下发」——拖拽只改本地 3D，manualCount
// 必须纹丝不动；恢复网络后要能自动回到 deviceConnected=true。
export async function checkOfflineNoSend(cdp) {
  const first = await chatState(cdp);
  if (!first) return { status: 'NOT_READY', detail: '页面没有暴露 window.__stackchanChat.getState()' };
  await emulateIPhone(cdp);
  const rect = await joystickRect(cdp);
  if (!rect) return { status: 'NOT_READY', detail: '找不到摇杆元素 #joystick' };

  await cdp.send('Network.enable');
  await cdp.send('Network.emulateNetworkConditions', {
    offline: true,
    latency: 0,
    downloadThroughput: 0,
    uploadThroughput: 0,
  });
  let wentOffline = false;
  const t0 = Date.now();
  while (Date.now() - t0 < 6000) {
    const st = await chatState(cdp);
    if (st && st.deviceConnected === false) { wentOffline = true; break; }
    await sleepMs(150);
  }

  const countBefore = await manualCountOf(cdp);
  const y = rect.y;
  const left = rect.x - rect.w / 2 + 2;
  const right = rect.x + rect.w / 2 - 2;
  const dragTo = async (x) => {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y, id: 3 }] });
    for (let i = 1; i <= 6; i++) {
      await cdp.send('Input.dispatchTouchEvent', {
        type: 'touchMove',
        touchPoints: [{ x: x + (i % 2 === 0 ? 1 : -1), y, id: 3 }],
      });
      await sleepMs(20);
    }
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await sleepMs(250);
    return (await chatState(cdp))?.pose ?? null;
  };
  const poseLeft = await dragTo(left);
  const poseRight = await dragTo(right);
  const countAfter = await manualCountOf(cdp);

  await cdp.send('Network.emulateNetworkConditions', {
    offline: false,
    latency: 0,
    downloadThroughput: -1,
    uploadThroughput: -1,
  });
  let backOnline = false;
  const t1 = Date.now();
  while (Date.now() - t1 < 10000) {
    const st = await chatState(cdp);
    if (st && st.deviceConnected === true) { backOnline = true; break; }
    await sleepMs(200);
  }

  const sentWhileOffline = countAfter - countBefore;
  // 摇杆给的是绝对位姿（由指针位置决定），不能拿「拖拽前后」比：设备 state 回读会先把 pose
  // 写成上一次的设备位姿，撞巧与拖拽落点相等就会误判成「没有预览」。改为左、右各拖一次比绝对差。
  const previewed = Boolean(poseLeft && poseRight && Math.abs(poseRight.yaw - poseLeft.yaw) > 60);
  const why = [];
  if (!wentOffline) why.push('断网 6s 内页面未进入 deviceConnected=false');
  if (sentWhileOffline !== 0) why.push(`断网期间仍下发了 ${sentWhileOffline} 帧`);
  if (!previewed) why.push('断网期间拖拽没有产生本地预览（摇杆被锁了，与产品口径不符）');
  if (!backOnline) why.push('恢复网络 10s 内未回到 deviceConnected=true');
  const ok = why.length === 0;
  return {
    status: ok ? 'PASS' : 'FAIL',
    detail: ok
      ? `断网期间左右各拖一次：本地预览生效（yaw ${poseLeft.yaw.toFixed(0)}° → ${poseRight.yaw.toFixed(0)}°）、下发 0 帧；恢复后自动重连`
      : why.join('；'),
  };
}

export async function checkReverseBounds(cdp, limits = { yaw: [-128, 128], pitch: [3, 73] }) {
  await emulateIPhone(cdp);
  const rect = await joystickRect(cdp);
  if (!rect) return { status: 'NOT_READY', detail: '找不到摇杆元素 #joystick' };
  const st0 = await chatState(cdp);
  if (!st0) return { status: 'NOT_READY', detail: '页面没有暴露 window.__stackchanChat.getState()' };

  // 只把 manualCount 真的涨了的采样算成「下发帧」：pose 在 observer / 离线 / 回复中也会被
  // 本地预览改写，单看 pose 会把没发出去的帧也算进去。
  let lastCount = st0.manualCount ?? 0;
  const sent = [];
  const sample = async () => {
    const st = await chatState(cdp);
    if (!st) return;
    const c = st.manualCount ?? 0;
    if (c > lastCount) {
      lastCount = c;
      sent.push({ yaw: st.pose?.yaw, pitch: st.pose?.pitch });
    }
  };

  const y = rect.y;
  const left = rect.x - rect.w / 2 + 2;
  const right = rect.x + rect.w / 2 - 2;
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: left, y, id: 2 }] });
  for (let i = 1; i <= 8; i++) {
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchMove',
      touchPoints: [{ x: left + ((right - left) * i) / 8, y, id: 2 }],
    });
    await sleepMs(30);
    await sample();
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await sleepMs(300);
  await sample();

  if (!sent.length) return { status: 'FAIL', detail: '极限拖动没有产生任何下发帧' };

  const bad = [];
  for (const c of sent) {
    if (!Number.isFinite(c.yaw) || !Number.isFinite(c.pitch)) bad.push(`非法数值 ${JSON.stringify(c)}`);
    else if (c.yaw < limits.yaw[0] || c.yaw > limits.yaw[1]) bad.push(`yaw ${c.yaw} 越界`);
    else if (c.pitch < limits.pitch[0] || c.pitch > limits.pitch[1]) bad.push(`pitch ${c.pitch} 越界`);
  }
  const ok = bad.length === 0;
  return {
    status: ok ? 'PASS' : 'FAIL',
    detail: ok
      ? `急反向 ${sent.length} 帧全部在限位内（yaw ${limits.yaw[0]}..${limits.yaw[1]} / pitch ${limits.pitch[0]}..${limits.pitch[1]}）`
      : bad.slice(0, 3).join('；'),
  };
}
