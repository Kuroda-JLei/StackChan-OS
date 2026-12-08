// P1 验收一键跑：3D 帧率、iPhone 触控防滚动、断网不下发、极限急反向。
// 用法：node tests/p1/run_p1.js --url http://127.0.0.1:8080
import { launchChrome, openPage } from './cdp.js';
import { checkFps, checkIPhoneFps, checkOfflineNoSend, checkReverseBounds, checkTouchScroll } from './p1_checks.js';

function parseArgs(argv) {
  const out = { url: null, port: 9333, headless: true, chrome: undefined, limits: { yaw: [-128, 128], pitch: [3, 65] } };
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--url') out.url = argv[++i];
    else if (a === '--port') out.port = Number(argv[++i]);
    else if (a === '--chrome') out.chrome = argv[++i];
    else if (a === '--headed') out.headless = false;
    else if (a === '--yaw') { const [lo, hi] = argv[++i].split(','); out.limits.yaw = [Number(lo), Number(hi)]; }
    else if (a === '--pitch') { const [lo, hi] = argv[++i].split(','); out.limits.pitch = [Number(lo), Number(hi)]; }
    else if (a === '--help' || a === '-h') out.help = true;
  }
  return out;
}

// 页面默认进聊天视图，摇杆按设计锁住（chat.js 的 canMove / canPreview 都要求 view === 'control'），
// 直接跑会得到三条假红。地址里既没写 view 也没写 console 时补上 view=control。
function withControlView(raw) {
  try {
    const u = new URL(raw);
    if (!u.searchParams.has('view') && !u.searchParams.has('console')) u.searchParams.set('view', 'control');
    return u.toString();
  } catch {
    return raw;
  }
}

async function closePage(port, targetId) {
  await fetch(`http://127.0.0.1:${port}/json/close/${targetId}`).catch(() => {});
}

let ACTIVE_LIMITS = { yaw: [-128, 128], pitch: [3, 65] };

const CHECKS = [
  ['3D 渲染 ≥30fps（桌面）', (cdp) => checkFps(cdp)],
  ['3D 渲染 ≥30fps（iPhone）', (cdp) => checkIPhoneFps(cdp)],
  ['iPhone 触控不滚动', (cdp) => checkTouchScroll(cdp)],
  ['断网期间只做本地预览、一帧不下发', (cdp) => checkOfflineNoSend(cdp)],
  ['摇晃极限急反向不越界', (cdp) => checkReverseBounds(cdp, ACTIVE_LIMITS)],
];

async function main() {
  const args = parseArgs(process.argv);
  if (args.help || !args.url) {
    console.log('用法: node tests/p1/run_p1.js --url <页面地址> [--port 9333] [--headed] [--chrome 路径]');
    process.exit(args.help ? 0 : 2);
  }

  ACTIVE_LIMITS = args.limits;
  const pageUrl = withControlView(args.url);
  const chrome = await launchChrome({ port: args.port, headless: args.headless, chromePath: args.chrome });
  const rows = [];
  let failed = 0;
  let notReady = 0;
  try {
    for (const [name, fn] of CHECKS) {
      let res;
      const page = await openPage(chrome.port, pageUrl);
      try {
        res = await fn(page.cdp);
      } catch (err) {
        res = { status: 'FAIL', detail: `异常: ${err.message}` };
      } finally {
        page.cdp.close();
        await closePage(chrome.port, page.targetId);
      }
      if (res.status === 'FAIL') failed++;
      if (res.status === 'NOT_READY') notReady++;
      const tag = { PASS: 'PASS', FAIL: 'FAIL', NOT_READY: 'SKIP' }[res.status];
      console.log(`[${tag}] ${name}: ${res.detail}`);
      rows.push({ name, ...res });
    }
  } finally {
    await chrome.close();
  }

  const summary = { total: rows.length, failed, notReady };
  console.log(JSON.stringify(summary));
  process.exit(failed > 0 ? 1 : notReady > 0 ? 2 : 0);
}

main().catch((e) => {
  console.error('[FAIL] 运行器异常:', e.message);
  process.exit(1);
});
