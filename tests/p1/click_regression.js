// P1 全量点击回归：真 Chrome 发真实鼠标/触摸事件，逐项点击 UI 并断言状态。
// 用法：node tests/p1/click_regression.js --url http://127.0.0.1:8080/?test=1 [--mobile]
// 覆盖：连接状态、5 个氛围灯预设、亮度滑杆、5 个表情动作、归中、摇杆拖拽、
//       后台监控抽屉开/关、屏幕镜像 canvas、清空事件、页面 JS 异常。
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

async function dragPath(cdp, dxFrac, dyFrac, mobile, { durationMs = 520, steps = 26, burst = false } = {}) {
  const pad = await evalJs(cdp, `(() => {
    const el = document.querySelector('#joystick, [data-testid="joystick"]');
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { cx: r.x + r.width / 2, cy: r.y + r.height / 2, radius: r.width / 2 };
  })()`);
  if (!pad) throw new Error('找不到摇杆');
  const tx = pad.cx + pad.radius * dxFrac;
  const ty = pad.cy + pad.radius * dyFrac;
  const before = await evalJs(cdp, `window.__stackchanTest?.commands?.length ?? 0`);

  if (mobile) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: pad.cx, y: pad.cy, id: 1 }] });
  } else {
    await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: pad.cx, y: pad.cy, button: 'left', clickCount: 1 });
  }
  if (burst) {
    // 高频投喂：不逐个等待 CDP 往返，逼近真手指 100+Hz 的采样率，用来验证 40Hz 上限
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
    }
  }
  if (mobile) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  } else {
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: tx, y: ty, button: 'left', clickCount: 1 });
  }
  await sleepMs(180);
  const cmds = await evalJs(cdp, `window.__stackchanTest?.commands?.slice(${before}) ?? []`);
  return { cmds, steps };
}

async function main() {
  const args = { url: null, port: 9333, mobile: false };
  for (let i = 2; i < process.argv.length; i++) {
    const a = process.argv[i];
    if (a === '--url') args.url = process.argv[++i];
    else if (a === '--port') args.port = Number(process.argv[++i]);
    else if (a === '--mobile') args.mobile = true;
  }
  if (!args.url) {
    console.log('用法: node tests/p1/click_regression.js --url <页面地址> [--mobile]');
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

    // 1. 连接状态
    const online = await waitFor(
      cdp,
      `document.querySelector('[data-testid="conn-status"]')?.dataset.state === 'online'`,
      10000,
    );
    record('连接状态 online', online, online ? '状态胶囊显示在线' : '10s 内未连上后端');

    // 2. 5 个氛围灯预设
    const presets = await evalJs(cdp, `Array.from(document.querySelectorAll('.rgb-dot-btn')).map(b => ({ id: b.dataset.preset, title: b.title }))`);
    if (!Array.isArray(presets) || presets.length !== 5) {
      record('氛围灯预设 5 个', false, `找到 ${presets?.length ?? 0} 个`);
    } else {
      record('氛围灯预设 5 个', true, presets.map((p) => p.title).join(' / '));
      for (const p of presets) {
        await click(`[data-testid="rgb-preset-${p.id}"]`);
        const ok = await evalJs(cdp, `(() => {
          const btn = document.querySelector(${q(`[data-testid="rgb-preset-${p.id}"]`)});
          const name = document.getElementById('rgbActiveName')?.textContent || '';
          return Boolean(btn?.classList.contains('is-active') && btn?.getAttribute('aria-pressed') === 'true' && name === ${q(p.title)});
        })()`);
        record(`氛围灯 ${p.title}`, ok, ok ? '已选中且名称同步' : '选中态或名称未同步');
      }
    }

    // 3. 亮度滑杆
    const sliderOk = await evalJs(cdp, `(() => {
      const s = document.querySelector('[data-testid="rgb-brightness"]');
      if (!s) return false;
      s.value = '30';
      s.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`);
    await sleepMs(250);
    const sliderVal = await evalJs(cdp, `document.getElementById('brightnessVal')?.textContent || ''`);
    record('亮度滑杆 30%', sliderOk && sliderVal.includes('30'), `读数 ${sliderVal}`);

    // 4. 5 个表情动作
    const actions = await evalJs(cdp, `Array.from(document.querySelectorAll('.action-icon-btn')).map(b => ({ id: b.dataset.action, title: b.title }))`);
    if (!Array.isArray(actions) || actions.length !== 5) {
      record('表情动作 5 个', false, `找到 ${actions?.length ?? 0} 个`);
    } else {
      record('表情动作 5 个', true, actions.map((a) => a.title).join(' / '));
      const eventsBefore = await evalJs(cdp, `document.getElementById('eventList')?.children.length ?? 0`);
      for (const a of actions) {
        if (a.id !== actions[0].id) await sleepMs(350); // 动作按钮有 220ms 去抖
        await click(`[data-testid="action-${a.id}"]`);
        const ok = await evalJs(cdp, `document.querySelector(${q(`[data-testid="action-${a.id}"]`)})?.getAttribute('aria-pressed') === 'true'`);
        record(`表情动作 ${a.title}`, ok, ok ? '已激活' : 'aria-pressed 未置 true');
      }
      const eventsAfter = await evalJs(cdp, `document.getElementById('eventList')?.children.length ?? 0`);
      record('动作写入事件流', eventsAfter > eventsBefore, `事件 ${eventsBefore} -> ${eventsAfter}`);
    }

    // 5. 归中
    await click('[data-testid="center-btn"]');
    const centered = await waitFor(
      cdp,
      `(() => {
        const y = document.getElementById('hudYaw')?.textContent || '';
        const p = document.getElementById('hudPitch')?.textContent || '';
        return /\\+?0\\.0/.test(y) && /45\\.0/.test(p);
      })()`,
      3000,
    );
    record('一键归中 (0°, 45°)', centered, centered ? 'HUD 已回中位' : 'HUD 未回到 0/45');

    // 6. 摇杆：方向 / 阻尼(40Hz 节流) / 体感
    const right = await dragPath(cdp, 0.65, 0, args.mobile);
    const rLast = right.cmds.at(-1);
    record('摇杆右推方向 (yaw>0)', Boolean(rLast) && rLast.yaw > 5 && Math.abs(rLast.pitch - 45) <= 8,
      rLast ? `末帧 yaw=${rLast.yaw.toFixed(1)} pitch=${rLast.pitch.toFixed(1)}` : '无指令');

    const up = await dragPath(cdp, 0, -0.65, args.mobile);
    const uLast = up.cmds.at(-1);
    record('摇杆上推方向 (pitch>45)', Boolean(uLast) && uLast.pitch > 50 && Math.abs(uLast.yaw) <= 8,
      uLast ? `末帧 yaw=${uLast.yaw.toFixed(1)} pitch=${uLast.pitch.toFixed(1)}` : '无指令');

    const left = await dragPath(cdp, -0.65, 0, args.mobile);
    const lLast = left.cmds.at(-1);
    record('摇杆左推方向 (yaw<0)', Boolean(lLast) && lLast.yaw < -5,
      lLast ? `末帧 yaw=${lLast.yaw.toFixed(1)}` : '无指令');

    // 40Hz 固定节流：突发高频输入下，实际下发帧率必须被压在 40Hz 附近（而不是直通）
    const burstDrag = await dragPath(cdp, 0.55, 0, args.mobile, { burst: true, steps: 120 });
    const bt = burstDrag.cmds;
    const spanMs = bt.length > 1 ? (bt.at(-1).t - bt[0].t) : 0;
    const hz = spanMs > 0 ? ((bt.length - 1) / spanMs) * 1000 : 0;
    const capOk = bt.length >= 3 && bt.length <= burstDrag.steps * 0.3 && hz > 8 && hz <= 55;
    record('摇杆 40Hz 阻尼节流', capOk,
      `${bt.length} 帧 / ${burstDrag.steps} 次突发输入（下行压缩 ${(100 - (bt.length / burstDrag.steps) * 100).toFixed(0)}%，实测 ${hz.toFixed(1)} Hz）`);

    // 7. 后台监控抽屉
    await click('[data-testid="monitor-drawer-btn"]');
    const drawerOpen = await waitFor(
      cdp,
      `document.querySelector('[data-testid="monitor-drawer"]')?.getAttribute('aria-hidden') === 'false'`,
      2000,
    );
    record('打开后台监控抽屉', drawerOpen, drawerOpen ? '抽屉已滑出' : '未打开');
    await sleepMs(600); // 等滑入动画结束，否则点击坐标仍在屏幕外

    const mirrorOk = await evalJs(cdp, `(() => {
      const c = document.querySelector('[data-testid="screen-mirror"]');
      return Boolean(c && c.width === 320 && c.height === 240);
    })()`);
    record('抽屉屏幕镜像 320x240', mirrorOk, mirrorOk ? 'canvas 尺寸正确' : 'canvas 缺失或尺寸错误');

    const wsVal = await evalJs(cdp, `document.getElementById('wsUrlInput')?.value || ''`);
    record('抽屉 WS 地址回填', wsVal.startsWith('ws'), `值 ${wsVal}`);

    const eventsBeforeClear = await evalJs(cdp, `window.__stackchanTest?.getState?.().eventCount ?? -1`);
    // 事件流段在抽屉第 4 段，可能落在可视区下方；先滚到可视区再点，否则 CDP 点击
    // 落在视口外不触发（曾表现为「清空 24 -> 24」的假失败）。
    await evalJs(cdp, `document.getElementById('clearEventsBtn')?.scrollIntoView({block:'center', inline:'nearest'})`);
    await sleepMs(200);
    await click('#clearEventsBtn');
    await sleepMs(250);
    let eventsAfterClear = await evalJs(cdp, `window.__stackchanTest?.getState?.().eventCount ?? -1`);
    // 高负载（多 chrome/node 并发抢占）下首击可能因滚动动画未完成而落空：
    // 计数未下降则重滚重试点一次。断言不放宽，仍要求事件数真实减少。
    if (eventsBeforeClear >= 0 && eventsAfterClear >= eventsBeforeClear) {
      await evalJs(cdp, `document.getElementById('clearEventsBtn')?.scrollIntoView({block:'center', inline:'nearest'})`);
      await sleepMs(300);
      await click('#clearEventsBtn');
      await sleepMs(250);
      eventsAfterClear = await evalJs(cdp, `window.__stackchanTest?.getState?.().eventCount ?? -1`);
    }
    const cleared = eventsBeforeClear >= 0 && eventsAfterClear < eventsBeforeClear;
    record('清空事件流', cleared, `事件 ${eventsBeforeClear} -> ${eventsAfterClear}`);

    await click('#drawerCloseBtn');
    const drawerClosed = await waitFor(
      cdp,
      `document.querySelector('[data-testid="monitor-drawer"]')?.getAttribute('aria-hidden') === 'true'`,
      2000,
    );
    record('关闭后台监控抽屉', drawerClosed, drawerClosed ? '抽屉已收回' : '未关闭');

    // 8. 页面 JS 异常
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
