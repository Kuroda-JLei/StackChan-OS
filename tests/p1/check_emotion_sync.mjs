// P2 契约检查：设备侧 emotion 是否被前端同步，且不抛 JS 异常。
//
// 2026-12-07 老板裁决「不要睡眠功能」：固件与模拟器都不再空闲转 sleepy，本脚本原先
// 「等 30s 空闲后设备转 sleepy」的前提已不成立。改为核对同步链路本身：
//   1) 页面表情（window.__stackchanChat.face.emotion）跟随设备 state.emotion；
//   2) 整个等待期间页面无 JS 异常。
// 原先读的 window.__stackchanTest 早已不存在（chat.js 只暴露 __stackchanChat）。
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

    // 等后端 /state 可读（握手完成），不再等已删除的 idle→sleepy
    const deadline = Date.now() + args.timeout * 1000;
    let deviceEmotion = null;
    while (Date.now() < deadline) {
      deviceEmotion = await readDeviceEmotion(args.state);
      if (deviceEmotion) break;
      await sleepMs(500);
    }
    // 给前端一帧时间处理下发的 state 广播
    await sleepMs(1200);

    const appExpression = await evalJs(cdp, `window.__stackchanChat?.face?.emotion ?? null`);
    const synced = Boolean(deviceEmotion) && appExpression === deviceEmotion;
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
