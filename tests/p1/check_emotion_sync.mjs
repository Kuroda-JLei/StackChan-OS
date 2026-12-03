// P2 契约检查：设备侧情绪变化（idle→sleepy 等）是否被前端同步，且不抛 JS 异常。
//
// 复现方式：打开页面后不产任何指令，模拟器/固件在 30s 空闲后进入 sleepy，
// 设备 state 会带 emotion。期望：
//   1) 页面 appState.expression 跟随设备 emotion（而不是一直停在 neutral）；
//   2) 整个等待期间页面无 JS 异常。
//
// 用法：
//   node tests/p1/check_emotion_sync.mjs \
//     --url "http://127.0.0.1:8080/?test=1&ws=ws://127.0.0.1:8765/ws" \
//     --state http://127.0.0.1:8765/state [--timeout 45]
import { launchChrome, openPage, evalJs, sleepMs } from './cdp.js';

function parseArgs(argv) {
  const out = { url: null, state: null, timeout: 45, port: 9420 };
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--url') out.url = argv[++i];
    else if (a === '--state') out.state = argv[++i];
    else if (a === '--timeout') out.timeout = Number(argv[++i]);
    else if (a === '--port') out.port = Number(argv[++i]);
  }
  return out;
}

async function readDeviceEmotion(stateUrl) {
  if (!stateUrl) return null;
  try {
    const res = await fetch(stateUrl);
    const data = await res.json();
    return data?.emotion ?? null;
  } catch {
    return null;
  }
}

async function main() {
  const args = parseArgs(process.argv);
  if (!args.url) {
    console.log('用法: node tests/p1/check_emotion_sync.mjs --url <页面地址> --state <后台/state> [--timeout 45]');
    process.exit(2);
  }
  const chrome = await launchChrome({ port: args.port, headless: true });
  const { cdp } = await openPage(chrome.port, args.url, { width: 1440, height: 900 });
  const errors = [];
  cdp.on('Runtime.exceptionThrown', (p) => {
    const d = p.exceptionDetails?.exception?.description || p.exceptionDetails?.text || '';
    if (d) errors.push(d.split('\n')[0]);
  });
  let failed = 0;
  try {
    await sleepMs(2500); // 等页面握手完成、拿到第一帧 state

    // 轮询设备是否已由 idle 转入 sleepy（默认 30s 空闲阈值，给足余量）
    const deadline = Date.now() + args.timeout * 1000;
    let deviceEmotion = null;
    while (Date.now() < deadline) {
      deviceEmotion = await readDeviceEmotion(args.state);
      if (deviceEmotion === 'sleepy') break;
      await sleepMs(500);
    }
    // 给前端一帧时间处理下发的 state 广播
    await sleepMs(1200);

    const appExpression = await evalJs(cdp, `window.__stackchanTest?.getState?.().expression ?? null`);
    const synced = deviceEmotion === 'sleepy' && appExpression === deviceEmotion;
    console.log(`[${synced ? 'PASS' : 'FAIL'}] 设备情绪同步: device=${deviceEmotion} ui=${appExpression}`);
    if (!synced) failed++;

    const noErr = errors.length === 0;
    console.log(`[${noErr ? 'PASS' : 'FAIL'}] 页面无 JS 异常: ${noErr ? '无' : errors[0]}`);
    if (!noErr) failed++;

    console.log(JSON.stringify({ total: 2, failed }));
  } finally {
    cdp.close();
    await chrome.close();
  }
  process.exit(failed ? 1 : 0);
}

main().catch((e) => {
  console.error('[FAIL] 运行器异常:', e.message);
  process.exit(2);
});
