// P1 极限姿态与抽屉截图：真实触摸把摇杆推到行程边缘，等姿态到位后截图。
// 用法：node tests/p1/capture_poses.js --url http://127.0.0.1:8080/?test=1 [--out artifacts/shots]
// 产出：pose-yaw-left / pose-yaw-center / pose-yaw-right / pose-pitch-up / pose-pitch-down / drawer-open
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { launchChrome, openPage, evalJs, sleepMs } from './cdp.js';

const q = (s) => JSON.stringify(s);

async function readAngle(cdp) {
  return evalJs(cdp, `(() => {
    const y = document.getElementById('hudYaw')?.textContent || '';
    const p = document.getElementById('hudPitch')?.textContent || '';
    const ny = (y.match(/-?\\d+(?:\\.\\d+)?/) || [NaN])[0];
    const np = (p.match(/-?\\d+(?:\\.\\d+)?/) || [NaN])[0];
    return { yaw: Number(ny), pitch: Number(np), text: y + ' ' + p };
  })()`);
}

async function waitPose(cdp, yaw, pitch, tol = 3, timeout = 4000) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeout) {
    last = await readAngle(cdp).catch(() => null);
    if (last && Math.abs(last.yaw - yaw) <= tol && Math.abs(last.pitch - pitch) <= tol) return last;
    await sleepMs(120);
  }
  return last;
}

async function padRect(cdp) {
  return evalJs(cdp, `(() => {
    const el = document.querySelector('#joystick, [data-testid="joystick"]');
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { cx: r.x + r.width / 2, cy: r.y + r.height / 2, radius: r.width / 2 };
  })()`);
}

async function holdPose(cdp, nx, ny) {
  const pad = await padRect(cdp);
  if (!pad) throw new Error('找不到摇杆');
  const tx = pad.cx + pad.radius * 0.96 * nx;
  const ty = pad.cy + pad.radius * 0.96 * ny;
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: pad.cx, y: pad.cy, id: 1 }] });
  await cdp.send('Input.dispatchTouchEvent', {
    type: 'touchMove',
    touchPoints: [{ x: (pad.cx + tx) / 2, y: (pad.cy + ty) / 2, id: 1 }],
  });
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: tx, y: ty, id: 1 }] });
  return async () => {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await sleepMs(200);
  };
}

async function shoot(cdp, file) {
  const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' });
  await writeFile(file, Buffer.from(data, 'base64'));
}

async function clickAt(cdp, selector) {
  const r = await evalJs(cdp, `(() => {
    const el = document.querySelector(${q(selector)});
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
  })()`);
  if (!r) throw new Error(`找不到元素 ${selector}`);
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: r.x, y: r.y });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: r.x, y: r.y, button: 'left', clickCount: 1 });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: r.x, y: r.y, button: 'left', clickCount: 1 });
  await sleepMs(200);
}

async function main() {
  const args = { url: null, out: 'artifacts/shots', port: 9333 };
  for (let i = 2; i < process.argv.length; i++) {
    const a = process.argv[i];
    if (a === '--url') args.url = process.argv[++i];
    else if (a === '--out') args.out = process.argv[++i];
    else if (a === '--port') args.port = Number(process.argv[++i]);
  }
  if (!args.url) {
    console.log('用法: node tests/p1/capture_poses.js --url <页面地址> [--out 目录]');
    process.exit(2);
  }
  const dir = path.resolve(args.out);
  await mkdir(dir, { recursive: true });

  const chrome = await launchChrome({ port: args.port, headless: true });
  const shots = [];
  let cdp;
  try {
    const page = await openPage(chrome.port, args.url, { width: 1440, height: 900 });
    cdp = page.cdp;
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });

    const online = await (async () => {
      const t0 = Date.now();
      while (Date.now() - t0 < 10000) {
        if (await evalJs(cdp, `document.querySelector('[data-testid="conn-status"]')?.dataset.state === 'online'`).catch(() => false)) return true;
        await sleepMs(150);
      }
      return false;
    })();
    if (!online) throw new Error('页面 10s 内未连上后端');
    await sleepMs(600);

    const poses = [
      { name: 'pose-yaw-left', nx: -1, ny: 0, yaw: -123, pitch: 45 },
      { name: 'pose-yaw-right', nx: 1, ny: 0, yaw: 123, pitch: 45 },
      { name: 'pose-pitch-up', nx: 0, ny: -1, yaw: 0, pitch: 82 },
      { name: 'pose-pitch-down', nx: 0, ny: 1, yaw: 0, pitch: 8 },
    ];
    for (const pose of poses) {
      const release = await holdPose(cdp, pose.nx, pose.ny);
      const angle = await waitPose(cdp, pose.yaw, pose.pitch);
      const file = path.resolve(dir, `${pose.name}.png`);
      await shoot(cdp, file);
      shots.push({ name: pose.name, file, angle });
      console.log(`[SHOT] ${file}  readout: ${angle?.text ?? 'n/a'}`);
      await release();
      await sleepMs(300);
    }

    // 归中位（点归中按钮，不用摇杆）
    await clickAt(cdp, '[data-testid="center-btn"]');
    const centerAngle = await waitPose(cdp, 0, 45);
    const centerFile = path.resolve(dir, 'pose-yaw-center.png');
    await shoot(cdp, centerFile);
    shots.push({ name: 'pose-yaw-center', file: centerFile, angle: centerAngle });
    console.log(`[SHOT] ${centerFile}  readout: ${centerAngle?.text ?? 'n/a'}`);

    // 后台监控抽屉
    await clickAt(cdp, '[data-testid="monitor-drawer-btn"]');
    const opened = await (async () => {
      const t0 = Date.now();
      while (Date.now() - t0 < 2000) {
        if (await evalJs(cdp, `document.querySelector('[data-testid="monitor-drawer"]')?.getAttribute('aria-hidden') === 'false'`).catch(() => false)) return true;
        await sleepMs(100);
      }
      return false;
    })();
    if (!opened) throw new Error('后台监控抽屉未打开');
    await sleepMs(500);
    const drawerFile = path.resolve(dir, 'drawer-open.png');
    await shoot(cdp, drawerFile);
    shots.push({ name: 'drawer-open', file: drawerFile });
    console.log(`[SHOT] ${drawerFile}  drawer: open`);

    console.log(JSON.stringify({ count: shots.length, dir }));
  } finally {
    try {
      cdp?.close();
      await chrome.close();
    } catch {
      /* ignore */
    }
  }
}

main().catch((e) => {
  console.error('[FAIL] 截图失败:', e.message);
  process.exit(1);
});
