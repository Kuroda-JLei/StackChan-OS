// P1 视觉留档：桌面端 + iPhone 390x844 + 320x240 屏幕预览，存 PNG 供人工审核。
// 用法：node tests/p1/capture.js --url http://127.0.0.1:8080/ [--out artifacts/shots]
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { launchChrome, openPage, evalJs, sleepMs } from './cdp.js';

const VIEWS = [
  { name: 'desktop', width: 1440, height: 900, dpr: 1, mobile: false, settle: 2500 },
  { name: 'iphone-390x844', width: 390, height: 844, dpr: 3, mobile: true, settle: 2500 },
  {
    name: 'screen-320x240',
    width: 320,
    height: 240,
    dpr: 1,
    mobile: false,
    settle: 2000,
    straight: true,
  },
];

function parseArgs(argv) {
  const out = { url: null, out: 'artifacts/shots', port: 9333, screenUrl: null, chrome: undefined };
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--url') out.url = argv[++i];
    else if (a === '--out') out.out = argv[++i];
    else if (a === '--screen-url') out.screenUrl = argv[++i];
    else if (a === '--port') out.port = Number(argv[++i]);
    else if (a === '--chrome') out.chrome = argv[++i];
  }
  return out;
}

async function shoot(chrome, url, view, dir) {
  // 独立机身屏页面用 pure=1：去掉页面外的表情按钮/返回链接，画布 1:1 铺满 320x240
  const target = view.straight ? `${url}${url.includes('?') ? '&' : '?'}pure=1` : url;
  const page = await openPage(chrome.port, target, { width: view.width, height: view.height });
  try {
    if (view.mobile) {
      await page.cdp.send('Emulation.setDeviceMetricsOverride', {
        width: view.width,
        height: view.height,
        deviceScaleFactor: view.dpr,
        mobile: true,
      });
      await page.cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    }
    if (view.straight) {
      // 独立机身屏页面：强制 320x240 视口，不截整页，保证 1:1 像素基准
      await page.cdp.send('Emulation.setDeviceMetricsOverride', {
        width: view.width,
        height: view.height,
        deviceScaleFactor: 1,
        mobile: false,
      });
    }
    if (view.straight) {
      await sleepMs(view.settle);
    } else {
      // 主页面：等到真正连上后端再截，避免截到骨架屏/加载中
      const deadline = Date.now() + 12000;
      while (Date.now() < deadline) {
        const st = await evalJs(
          page.cdp,
          `document.querySelector('[data-testid="conn-status"]')?.dataset.state || ''`,
        ).catch(() => '');
        if (st === 'online') break;
        await sleepMs(200);
      }
      await sleepMs(600); // 等 3D 首帧
      // 留档统一归中到标准姿态 (0°, 45°)
      const centered = await evalJs(
        page.cdp,
        `(() => { const b = document.querySelector('[data-testid="center-btn"]'); if (!b) return false; b.click(); return true; })()`,
      ).catch(() => false);
      if (centered) {
        const d2 = Date.now() + 3000;
        while (Date.now() < d2) {
          const hud = await evalJs(page.cdp, `document.getElementById('hudYaw')?.textContent || ''`).catch(() => '');
          if (/\+?0\.0/.test(hud)) break;
          await sleepMs(150);
        }
        await sleepMs(300);
      }
    }
    let clip;
    if (view.selector) {
      // 只截机身屏幕本体，保证是 1:1 的 320x240 像素基准，不要整页
      clip = await evalJs(
        page.cdp,
        `(() => {
          const el = document.querySelector(${JSON.stringify(view.selector)});
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { x: r.x, y: r.y, width: Math.round(r.width), height: Math.round(r.height), scale: 1 };
        })()`,
      );
    }
    const { data } = await page.cdp.send(
      'Page.captureScreenshot',
      clip ? { format: 'png', clip } : { format: 'png' },
    );
    const file = path.resolve(dir, `${view.name}.png`);
    await writeFile(file, Buffer.from(data, 'base64'));
    const info = await evalJs(
      page.cdp,
      `({ title: document.title, fps: window.__stackchanChat?.getRobotState?.()?.fps ?? null,
          state: document.querySelector('[data-testid="conn-status"]')?.dataset.state ?? null,
          w: innerWidth, h: innerHeight })`,
    ).catch(() => ({}));
    return { file, ...info };
  } finally {
    page.cdp.close();
    await fetch(`http://127.0.0.1:${chrome.port}/json/close/${page.targetId}`).catch(() => {});
  }
}

async function main() {
  const args = parseArgs(process.argv);
  if (!args.url) {
    console.log('用法: node tests/p1/capture.js --url <页面地址> [--out 目录] [--screen-url 地址]');
    process.exit(2);
  }
  const dir = path.resolve(args.out);
  await mkdir(dir, { recursive: true });
  const chrome = await launchChrome({ port: args.port, headless: true, chromePath: args.chrome });
  const shots = [];
  try {
    for (const view of VIEWS) {
      const url = view.name.startsWith('screen') && args.screenUrl ? args.screenUrl : args.url;
      const shot = await shoot(chrome, url, view, dir);
      shots.push(shot);
      console.log(`[SHOT] ${shot.file}  ${shot.w}x${shot.h} state=${shot.state} fps=${shot.fps}`);
    }
  } finally {
    await chrome.close();
  }
  console.log(JSON.stringify({ count: shots.length, dir }));
}

main().catch((e) => {
  console.error('[FAIL] 截图失败:', e.message);
  process.exit(1);
});
