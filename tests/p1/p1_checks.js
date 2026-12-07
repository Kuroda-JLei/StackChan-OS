// P1 网页验收检查项。页面需要暴露一个测试钩子，契约见 README.md。
import { evalJs, IPHONE_13, sleepMs } from './cdp.js';

export const SELECTORS = {
  joystick: '#joystick, [data-testid="joystick"]',
  status: '[data-testid="conn-status"]',
  canvas: 'canvas',
};

const q = (sel) => JSON.stringify(sel);

export async function checkFps(cdp) {
  const hasHook = await evalJs(cdp, 'Boolean(window.__stackchanTest)');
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
  const hookFps = hasHook ? await evalJs(cdp, 'window.__stackchanTest.fps ?? null') : null;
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
  // （摇杆已上移到 y≈346~492），表现为“拖拽没产生任何指令”的假失败。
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
  const rect = await evalJs(
    cdp,
    `(() => {
      const el = document.querySelector(${q(SELECTORS.joystick)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height };
    })()`,
  );
  if (!rect) return { status: 'NOT_READY', detail: '找不到摇杆元素 #joystick' };

  const before = await evalJs(
    cdp,
    `(window.__stackchanTest?.commands?.length ?? 0)`,
  );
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

  const after = await evalJs(cdp, `(window.__stackchanTest?.commands?.length ?? 0)`);
  const scrollY = await evalJs(cdp, 'window.scrollY');
  const scale = await evalJs(cdp, 'window.visualViewport ? window.visualViewport.scale : 1');

  const moved = after > before;
  const ok = scrollY === 0 && duringScroll === 0 && scale === 1 && moved;
  const why = [];
  if (scrollY !== 0 || duringScroll !== 0) why.push(`页面被拖动了 scrollY=${scrollY}/${duringScroll}`);
  if (scale !== 1) why.push(`页面被缩放了 scale=${scale}`);
  if (!moved) why.push('拖拽没产生任何指令，摇杆没接住触摸事件');
  return {
    status: ok ? 'PASS' : 'FAIL',
    detail: ok ? `触摸拖动 ${steps} 次，未滚动未缩放，指令 +${after - before}` : why.join('；'),
  };
}

export async function checkOfflineLock(cdp) {
  const statusEl = await evalJs(cdp, `Boolean(document.querySelector(${q(SELECTORS.status)}))`);
  if (!statusEl) return { status: 'NOT_READY', detail: '找不到连接状态元素 [data-testid="conn-status"]' };

  await cdp.send('Network.enable');
  await cdp.send('Network.emulateNetworkConditions', {
    offline: true,
    latency: 0,
    downloadThroughput: 0,
    uploadThroughput: 0,
  });
  await sleepMs(1000);
  const state = await evalJs(
    cdp,
    `(() => {
      const el = document.querySelector(${q(SELECTORS.status)});
      const joy = document.querySelector(${q(SELECTORS.joystick)});
      return {
        state: el.dataset.state || el.textContent.trim(),
        locked: joy ? (joy.dataset.disabled === 'true' || joy.getAttribute('aria-disabled') === 'true' || joy.hasAttribute('disabled')) : null,
      };
    })()`,
  );
  await cdp.send('Network.emulateNetworkConditions', {
    offline: false,
    latency: 0,
    downloadThroughput: -1,
    uploadThroughput: -1,
  });
  const offlineShown = String(state.state).toLowerCase().includes('offline');
  const ok = offlineShown && state.locked === true;
  return {
    status: ok ? 'PASS' : 'FAIL',
    detail: ok
      ? '断网 1s 内显示 offline 且摇杆已锁'
      : `断网后状态=${state.state} 摇杆锁定=${state.locked}`,
  };
}

export async function checkReverseBounds(cdp, limits = { yaw: [-128, 128], pitch: [3, 73] }) {
  await emulateIPhone(cdp);
  const rect = await evalJs(
    cdp,
    `(() => {
      const el = document.querySelector(${q(SELECTORS.joystick)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height };
    })()`,
  );
  if (!rect) return { status: 'NOT_READY', detail: '找不到摇杆元素 #joystick' };
  if (!(await evalJs(cdp, 'Array.isArray(window.__stackchanTest?.commands)'))) {
    return { status: 'NOT_READY', detail: '页面没有暴露 window.__stackchanTest.commands，无法核对下发指令' };
  }

  const before = await evalJs(cdp, 'window.__stackchanTest.commands.length');
  const y = rect.y;
  const left = rect.x - rect.w / 2 + 2;
  const right = rect.x + rect.w / 2 - 2;
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: left, y, id: 2 }] });
  for (let i = 1; i <= 8; i++) {
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchMove',
      touchPoints: [{ x: left + ((right - left) * i) / 8, y, id: 2 }],
    });
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await sleepMs(300);

  const cmds = await evalJs(cdp, `window.__stackchanTest.commands.slice(${before})`);
  if (!cmds.length) return { status: 'FAIL', detail: '极限拖动没有产生指令' };

  const bad = [];
  for (const c of cmds) {
    if (!Number.isFinite(c.yaw) || !Number.isFinite(c.pitch)) bad.push(`非法数值 ${JSON.stringify(c)}`);
    else if (c.yaw < limits.yaw[0] || c.yaw > limits.yaw[1]) bad.push(`yaw ${c.yaw} 越界`);
    else if (c.pitch < limits.pitch[0] || c.pitch > limits.pitch[1]) bad.push(`pitch ${c.pitch} 越界`);
  }
  const ok = bad.length === 0;
  return {
    status: ok ? 'PASS' : 'FAIL',
    detail: ok
      ? `${cmds.length} 条指令全部在限位内，急反向无越界`
      : bad.slice(0, 3).join('；'),
  };
}
