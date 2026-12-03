// 端到端用户旅程回归：完整模拟一个真实用户从打开页面到断网恢复的全流程。
// 顺序（桌面 / iPhone 390x844 各跑一遍）：
//   1. 打开页面 → 在线状态 + 电量
//   2. 拖动摇杆画圆 / 慢调 / 急停（体感与方向）
//   3. 一键归中
//   4. 切换 5 套灯色 + 拖亮度滑杆
//   5. 点快捷表情 → 320x240 镜像变化
//   6. 打开【后台监控】抽屉核对事件流
//   7. 注入摸头 / 摇晃 → 网页同步反应
//   8. 断网锁摇杆 → 恢复重连 → 继续操作
//   9. 全程无 JS 报错 / 无卡顿 / 无内存泄漏
//
// 设备侧事件（摸头/摇晃/电量）通过模拟器控制口注入：--sim-ws ws://127.0.0.1:8799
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

async function waitFor(cdp, expression, timeout = 8000, interval = 120) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    if (await evalJs(cdp, expression).catch(() => false)) return true;
    await sleepMs(interval);
  }
  return false;
}

async function rectOf(cdp, selector) {
  return evalJs(cdp, `(() => {
    const el = document.querySelector(${q(selector)});
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height };
  })()`);
}

function makeClicker(cdp, mobile) {
  if (!mobile) {
    return async (selector) => {
      const r = await rectOf(cdp, selector);
      if (!r) throw new Error(`找不到元素 ${selector}`);
      await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: r.x, y: r.y });
      await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: r.x, y: r.y, button: 'left', clickCount: 1 });
      await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: r.x, y: r.y, button: 'left', clickCount: 1 });
      await sleepMs(140);
    };
  }
  return async (selector) => {
    const r = await rectOf(cdp, selector);
    if (!r) throw new Error(`找不到元素 ${selector}`);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: r.x, y: r.y, id: 1 }] });
    await sleepMs(60);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await sleepMs(140);
  };
}

async function padInfo(cdp) {
  return evalJs(cdp, `(() => {
    const el = document.querySelector('#joystick, [data-testid="joystick"]');
    if (!el) return null;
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

async function dragCircle(cdp, mobile, { radiusFrac = 0.6, points = 24, durationMs = 1000 } = {}) {
  const pad = await padInfo(cdp);
  if (!pad) throw new Error('找不到摇杆');
  const before = await evalJs(cdp, `window.__stackchanTest?.commands?.length ?? 0`);
  const r = pad.radius * radiusFrac;
  await ptrCmd(cdp, mobile, 'start', pad.cx + r, pad.cy);
  for (let i = 1; i <= points; i++) {
    const a = (i / points) * Math.PI * 2;
    await ptrCmd(cdp, mobile, 'move', pad.cx + Math.cos(a) * r, pad.cy + Math.sin(a) * r);
    await sleepMs(durationMs / points);
  }
  await ptrCmd(cdp, mobile, 'end', pad.cx, pad.cy);
  await sleepMs(200);
  return evalJs(cdp, `window.__stackchanTest?.commands?.slice(${before}) ?? []`);
}

async function dragLinear(cdp, mobile, dxFrac, dyFrac, { durationMs = 800, steps = 20 } = {}) {
  const pad = await padInfo(cdp);
  if (!pad) throw new Error('找不到摇杆');
  const before = await evalJs(cdp, `window.__stackchanTest?.commands?.length ?? 0`);
  const tx = pad.cx + pad.radius * dxFrac;
  const ty = pad.cy + pad.radius * dyFrac;
  await ptrCmd(cdp, mobile, 'start', pad.cx, pad.cy);
  for (let i = 1; i <= steps; i++) {
    const x = pad.cx + ((tx - pad.cx) * i) / steps;
    const y = pad.cy + ((ty - pad.cy) * i) / steps;
    await ptrCmd(cdp, mobile, 'move', x, y);
    await sleepMs(durationMs / steps);
  }
  await ptrCmd(cdp, mobile, 'end', tx, ty);
  await sleepMs(200);
  return evalJs(cdp, `window.__stackchanTest?.commands?.slice(${before}) ?? []`);
}

async function abruptStop(cdp, mobile) {
  const pad = await padInfo(cdp);
  if (!pad) throw new Error('找不到摇杆');
  const before = await evalJs(cdp, `window.__stackchanTest?.commands?.length ?? 0`);
  const tx = pad.cx + pad.radius * 0.7;
  await ptrCmd(cdp, mobile, 'start', pad.cx, pad.cy);
  let pending = [];
  for (let i = 1; i <= 40; i++) {
    pending.push(ptrCmd(cdp, mobile, 'move', pad.cx + ((tx - pad.cx) * i) / 40, pad.cy));
    if (i % 20 === 0) { await Promise.all(pending); pending = []; await sleepMs(20); }
  }
  await Promise.all(pending);
  await ptrCmd(cdp, mobile, 'end', tx, pad.cy); // 立即急停
  await sleepMs(220);
  return evalJs(cdp, `window.__stackchanTest?.commands?.slice(${before}) ?? []`);
}

async function mirrorChecksum(cdp) {
  return evalJs(cdp, `(() => {
    const c = document.querySelector('[data-testid="screen-mirror"]');
    if (!c) return null;
    const ctx = c.getContext('2d');
    const d = ctx.getImageData(0, 0, c.width, c.height).data;
    let sum = 0;
    for (let i = 0; i < d.length; i += 97) sum = (sum + d[i]) % 2147483647;
    return sum;
  })()`);
}

async function eventRows(cdp) {
  return evalJs(cdp, `(() => Array.from(document.querySelectorAll('#eventList .event-row')).slice(0, 12).map((li) => ({
    badge: li.querySelector('.event-badge')?.textContent || '',
    msg: li.querySelector('.event-msg')?.textContent || '',
  })))()`);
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
  const args = { url: null, port: 9430, mobile: false, simWs: null, state: null };
  for (let i = 2; i < process.argv.length; i++) {
    const a = process.argv[i];
    if (a === '--url') args.url = process.argv[++i];
    else if (a === '--port') args.port = Number(process.argv[++i]);
    else if (a === '--mobile') args.mobile = true;
    else if (a === '--sim-ws') args.simWs = process.argv[++i];
    else if (a === '--state') args.state = process.argv[++i];
  }
  if (!args.url) {
    console.log('用法: node tests/p1/user_journey.js --url <页面地址> --sim-ws <模拟器ws> [--state <后台state>] [--mobile]');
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
        width: IPHONE_13.width, height: IPHONE_13.height, deviceScaleFactor: IPHONE_13.dpr, mobile: true,
      });
      await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
      await sleepMs(400);
    }
    await cdp.send('Performance.enable');
    const click = makeClicker(cdp, args.mobile);
    const heapStart = await heapUsed(cdp);

    // ---- 1. 打开页面 → 在线 + 电量 ----
    const online = await waitFor(cdp, `document.querySelector('[data-testid="conn-status"]')?.dataset.state === 'online'`, 12000);
    record('打开页面即在线', online, online ? '状态胶囊 online' : '12s 内未连上后端');
    const batteryTxt = await evalJs(cdp, `document.getElementById('headerBattery')?.textContent || ''`);
    const batteryNum = parseInt(batteryTxt, 10);
    record('顶部电量可见且合法', Number.isFinite(batteryNum) && batteryNum >= 0 && batteryNum <= 100, `电量 ${batteryTxt}`);

    // ---- 2. 摇杆画圆 / 慢调 / 急停 ----
    const circle = await dragCircle(cdp, args.mobile);
    const yaws = circle.map((c) => c.yaw);
    const pitches = circle.map((c) => c.pitch);
    const circleOk = circle.length >= 8
      && Math.max(...yaws) > 10 && Math.min(...yaws) < -10
      && Math.max(...pitches) > 50 && Math.min(...pitches) < 40;
    record('摇杆画圆 (四向可达)', circleOk,
      `${circle.length} 帧 · yaw ${Math.min(...yaws).toFixed(0)}..${Math.max(...yaws).toFixed(0)} · pitch ${Math.min(...pitches).toFixed(0)}..${Math.max(...pitches).toFixed(0)}`);

    const slow = await dragLinear(cdp, args.mobile, 0.5, 0, { durationMs: 800, steps: 20 });
    const slowOk = slow.length >= 5 && slow.at(-1).yaw > 5;
    record('摇杆慢调平滑下发', slowOk, `${slow.length} 帧 · 末帧 yaw=${slow.at(-1)?.yaw?.toFixed(1)}`);

    const abrupt = await abruptStop(cdp, args.mobile);
    const abruptLast = abrupt.at(-1);
    const abruptOk = Boolean(abruptLast) && Number.isFinite(abruptLast.yaw) && Number.isFinite(abruptLast.pitch)
      && Math.abs(abruptLast.yaw) <= 128 && abruptLast.pitch >= 3 && abruptLast.pitch <= 87;
    record('摇杆急停不越界', abruptOk, abruptLast ? `末帧 yaw=${abruptLast.yaw.toFixed(1)} pitch=${abruptLast.pitch.toFixed(1)}` : '无指令');

    // ---- 3. 一键归中 ----
    await click('[data-testid="center-btn"]');
    const centered = await waitFor(cdp, `(() => {
      const y = document.getElementById('hudYaw')?.textContent || '';
      const p = document.getElementById('hudPitch')?.textContent || '';
      return /\\+?0\\.0/.test(y) && /45\\.0/.test(p);
    })()`, 3000);
    record('一键归中 (0°, 45°)', centered, centered ? 'HUD 已回中位' : 'HUD 未回到 0/45');

    // ---- 4. 5 套灯色 + 亮度 ----
    const presets = await evalJs(cdp, `Array.from(document.querySelectorAll('.rgb-dot-btn')).map((b) => ({ id: b.dataset.preset, title: b.title }))`);
    let rgbOk = Array.isArray(presets) && presets.length === 5;
    if (rgbOk) {
      for (const p of presets) {
        await click(`[data-testid="rgb-preset-${p.id}"]`);
        const ok = await evalJs(cdp, `(() => {
          const b = document.querySelector(${q(`[data-testid="rgb-preset-${p.id}"]`)});
          return Boolean(b?.classList.contains('is-active') && b?.getAttribute('aria-pressed') === 'true');
        })()`);
        if (!ok) { rgbOk = false; break; }
      }
    }
    record('5 套灯色均可切换', rgbOk, rgbOk ? presets.map((p) => p.title).join(' / ') : `仅找到 ${presets?.length ?? 0} 个或选中态异常`);

    await evalJs(cdp, `(() => {
      const s = document.querySelector('[data-testid="rgb-brightness"]');
      if (!s) return false;
      s.value = '30';
      s.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`);
    await sleepMs(250);
    const sliderVal = await evalJs(cdp, `document.getElementById('brightnessVal')?.textContent || ''`);
    record('亮度滑杆拖到 30%', sliderVal.includes('30'), `读数 ${sliderVal}`);

    // ---- 5. 快捷表情 → 镜像变化 ----
    const actions = await evalJs(cdp, `Array.from(document.querySelectorAll('.action-icon-btn')).map((b) => ({ id: b.dataset.action, title: b.title }))`);
    const mirrorBefore = await mirrorChecksum(cdp);
    let exprOk = Array.isArray(actions) && actions.length === 5;
    if (exprOk) {
      await click(`[data-testid="action-${actions[1].id}"]`);
      await sleepMs(500);
      exprOk = await evalJs(cdp, `document.querySelector(${q(`[data-testid="action-${actions[1].id}"]`)})?.getAttribute('aria-pressed') === 'true'`);
    }
    const mirrorAfter = await mirrorChecksum(cdp);
    record('快捷表情激活且镜像变化', exprOk && mirrorBefore !== null && mirrorAfter !== null && mirrorBefore !== mirrorAfter,
      `镜像 ${mirrorBefore} -> ${mirrorAfter}`);

    // ---- 6. 后台监控抽屉 + 事件流 ----
    await click('[data-testid="monitor-drawer-btn"]');
    const drawerOpen = await waitFor(cdp, `document.querySelector('[data-testid="monitor-drawer"]')?.getAttribute('aria-hidden') === 'false'`, 2500);
    await sleepMs(500);
    const rowsBefore = await evalJs(cdp, `document.getElementById('eventList')?.children.length ?? 0`);
    record('后台监控抽屉可打开', drawerOpen && rowsBefore > 0, `抽屉=${drawerOpen ? '开' : '关'} · 事件行 ${rowsBefore}`);

    // ---- 7. 摸头 / 摇晃 → 网页同步 ----
    if (args.simWs) {
      try {
        simWs = await openSimWs(args.simWs);
      } catch (e) {
        record('模拟器控制口连接', false, e.message);
      }
    }
    if (simWs) {
      const beforeCount = await evalJs(cdp, `window.__stackchanTest?.getState?.().eventCount ?? 0`);
      await inject(simWs, { type: 'sim_inject', action: 'touch', gesture: 'Press' });
      const touchSeen = await waitFor(cdp, `(() => {
        const n = window.__stackchanTest?.getState?.().eventCount ?? 0;
        return n > ${beforeCount} && Array.from(document.querySelectorAll('#eventList .event-badge')).some((b) => b.textContent.includes('触控'));
      })()`, 4000);
      const rowsAfterTouch = await eventRows(cdp);
      const anyTouch = rowsAfterTouch.some((r) => r.badge.includes('触控'));
      record('摸头事件同步到网页 (触控)', touchSeen && anyTouch,
        anyTouch ? `事件 ${beforeCount} -> ${await evalJs(cdp, `window.__stackchanTest?.getState?.().eventCount ?? 0`)}，触控徽标已出现`
          : `触控徽标未出现，当前徽标：${[...new Set(rowsAfterTouch.map((r) => r.badge))].join('/')}`);

      const beforeShake = await evalJs(cdp, `window.__stackchanTest?.getState?.().eventCount ?? 0`);
      await inject(simWs, { type: 'sim_inject', action: 'shake' });
      // 设备侧链路校验：注入经控制口生效有 100~400ms 可见延迟，而 dizzy 是 4.5s
      // 暂态。单点读取必然在延迟与回落窗口之间赌博——改为短轮询（2s 上限，远小于
      // 暂态窗口），命中即通过，保证断言确定性。
      if (args.state) {
        let devEmotion = null;
        const dl = Date.now() + 2000;
        while (Date.now() < dl) {
          const dev = await (await fetch(args.state)).json().catch(() => ({}));
          devEmotion = dev.emotion ?? null;
          if (devEmotion === 'dizzy') break;
          await sleepMs(80);
        }
        record('设备侧情绪已随摇晃变化', devEmotion === 'dizzy', `设备 emotion=${devEmotion}`);
      }
      const imuSeen = await waitFor(cdp, `(() => {
        const n = window.__stackchanTest?.getState?.().eventCount ?? 0;
        return n > ${beforeShake} && Array.from(document.querySelectorAll('#eventList .event-badge')).some((b) => b.textContent.includes('IMU'));
      })()`, 4000);
      const rowsAfterShake = await eventRows(cdp);
      const anyImu = rowsAfterShake.some((r) => r.badge.includes('IMU'));
      record('摇晃事件同步到网页 (IMU)', imuSeen && anyImu,
        anyImu ? `IMU 徽标已出现` : `IMU 徽标未出现，当前徽标：${[...new Set(rowsAfterShake.map((r) => r.badge))].join('/')}`);
    } else {
      record('摸头/摇晃注入链路', false, '未提供 --sim-ws，跳过设备事件注入');
    }

    // 关闭抽屉，进入断网测试
    await click('#drawerCloseBtn').catch(() => {});
    await waitFor(cdp, `document.querySelector('[data-testid="monitor-drawer"]')?.getAttribute('aria-hidden') === 'true'`, 2000);

    // ---- 8. 断网锁摇杆 → 恢复重连 → 继续操作 ----
    await cdp.send('Network.enable');
    await cdp.send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0 });
    const locked = await waitFor(cdp, `(() => {
      const st = document.querySelector('[data-testid="conn-status"]')?.dataset.state || '';
      const joy = document.querySelector('#joystick, [data-testid="joystick"]');
      const dis = joy ? (joy.dataset.disabled === 'true' || joy.getAttribute('aria-disabled') === 'true') : false;
      return st === 'offline' && dis;
    })()`, 6000);
    record('断网 6s 内显示离线并锁摇杆', locked, locked ? 'offline + 摇杆锁定' : '未进入离线锁定');

    await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    const reonline = await waitFor(cdp, `document.querySelector('[data-testid="conn-status"]')?.dataset.state === 'online'`, 12000);
    record('恢复网络后自动重连', reonline, reonline ? '已回到 online' : '12s 内未恢复在线');

    if (reonline) {
      const beforeCmd = await evalJs(cdp, `window.__stackchanTest?.commands?.length ?? 0`);
      const resumed = await dragLinear(cdp, args.mobile, 0.4, 0, { durationMs: 400, steps: 10 });
      const afterCmd = await evalJs(cdp, `window.__stackchanTest?.commands?.length ?? 0`);
      record('重连后可继续操作摇杆', resumed.length > 0 && afterCmd > beforeCmd, `指令 ${beforeCmd} -> ${afterCmd}`);
    } else {
      record('重连后可继续操作摇杆', false, '未重连，无法继续');
    }

    // ---- 9. 全程无错 / 无卡顿 / 无泄漏 ----
    record('全程无 JS 异常', pageErrors.length === 0, pageErrors.length ? pageErrors.join(' | ') : '无');
    const fps = await measureFps(cdp);
    record('交互后帧率 >= 30fps', fps >= 30, `rAF ${fps.toFixed(1)}fps`);
    const heapEnd = await heapUsed(cdp);
    const heapDeltaMb = (heapEnd - heapStart) / (1024 * 1024);
    record('无内存泄漏 (堆增长 < 25MB)', heapDeltaMb < 25, `JS 堆 ${(heapStart / 1048576).toFixed(1)}MB -> ${(heapEnd / 1048576).toFixed(1)}MB (Δ${heapDeltaMb.toFixed(1)}MB)`);
    const domNodes = await evalJs(cdp, `document.getElementsByTagName('*').length`);
    record('DOM 节点数量可控 (< 5000)', domNodes < 5000, `${domNodes} 个节点`);
  } catch (err) {
    record('运行器', false, `异常: ${err.message}`);
  } finally {
    try { simWs?.close(); } catch { /* ignore */ }
    try {
      cdp?.close();
      await chrome.close();
    } catch { /* ignore */ }
  }

  const failed = rows.filter((r) => !r.ok).length;
  console.log(JSON.stringify({ total: rows.length, failed }));
  process.exit(failed > 0 ? 1 : 0);
}

main().catch((e) => {
  console.error('[FAIL] 运行器异常:', e.message);
  process.exit(1);
});