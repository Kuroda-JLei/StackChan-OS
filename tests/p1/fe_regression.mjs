// FE-1/FE-2 回归（2026-12-08 台账）：
//   FE-1 空闲 30s 困倦不被 20Hz 固件状态流顶回 neutral；固件情绪真变化时一帧内切换。
//   FE-2 #newChat 立即停掉上一轮语音链，且旧音频的 ended 不得再发情绪帧。
// 用法：node tests/p1/fe_regression.mjs --web http://127.0.0.1:18123 --backend http://127.0.0.1:18865 [--port 19432]
// 依赖 tests/dev_up.py 起好的隔离实例；全程不碰 8765 / 8094。
import { writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { launchChrome, newPage, CDP, evalJs, sleepMs } from './cdp.js';

const args = { web: 'http://127.0.0.1:18123', backend: 'http://127.0.0.1:18865', port: 19432 };
for (let i = 2; i < process.argv.length; i++) {
  if (process.argv[i] === '--web') args.web = process.argv[++i];
  else if (process.argv[i] === '--backend') args.backend = process.argv[++i];
  else if (process.argv[i] === '--port') args.port = Number(process.argv[++i]);
}
const wsUrl = args.backend.replace(/^http/, 'ws') + '/ws';
const rows = [];

function record(name, ok, detail) {
  rows.push({ name, ok, detail });
  console.log('[' + (ok ? 'PASS' : 'FAIL') + '] ' + name + ': ' + detail);
}

async function openWithInit(port, url, initSource, opts) {
  const width = (opts && opts.width) || 1280;
  const height = (opts && opts.height) || 800;
  const target = await newPage(port, 'about:blank');
  const cdp = await CDP.connect(target.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false });
  const errors = [];
  cdp.on('Runtime.exceptionThrown', (e) => errors.push((e.exceptionDetails && e.exceptionDetails.text) || 'exception'));
  cdp.on('Runtime.consoleAPICalled', (e) => {
    if (e.type !== 'error') return;
    errors.push((e.args || []).map((a) => (a.value !== undefined ? a.value : (a.description || ''))).join(' '));
  });
  if (initSource) await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: initSource });
  const loaded = cdp.once('Page.loadEventFired');
  await cdp.send('Page.navigate', { url });
  await loaded;
  return { cdp, targetId: target.id, errors };
}

async function waitFor(cdp, expression, timeout) {
  const until = Date.now() + (timeout || 12000);
  while (Date.now() < until) {
    if (await evalJs(cdp, expression)) return true;
    await sleepMs(60);
  }
  throw new Error('等待超时: ' + expression);
}

async function shot(cdp, name) {
  const res = await cdp.send('Page.captureScreenshot', { format: 'png' });
  const file = fileURLToPath(new URL('../../artifacts/shots/' + name + '.png', import.meta.url));
  await writeFile(file, Buffer.from(res.data, 'base64'));
  return file;
}

async function click(cdp, selector) {
  const expr = '(() => { const r = document.querySelector(' + JSON.stringify(selector)
    + ').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()';
  const point = await evalJs(cdp, expr);
  await cdp.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: point.x, y: point.y, button: 'left', clickCount: 1 });
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: point.x, y: point.y, button: 'left', clickCount: 1 });
}

// 页面脚本之前注入：记录出站 WS 帧，并把 Audio 换成不联网的假实现（可控 play/ended/pause）。
const INIT = [
  '(() => {',
  '  const sent = [];',
  '  window.__sentFrames = sent;',
  '  const origSend = WebSocket.prototype.send;',
  '  WebSocket.prototype.send = function (data) {',
  '    try { sent.push({ t: performance.now(), raw: String(data) }); } catch (e) { /* ignore */ }',
  '    return origSend.call(this, data);',
  '  };',
  '  const audios = [];',
  '  window.__fakeAudios = audios;',
  '  class FakeAudio {',
  '    constructor(src) { this.src = src; this.preload = "auto"; this.volume = 1; this.paused = false; this.played = false; this._ls = {}; audios.push(this); }',
  '    addEventListener(type, fn) { (this._ls[type] = this._ls[type] || []).push(fn); }',
  '    removeEventListener(type, fn) { this._ls[type] = (this._ls[type] || []).filter((f) => f !== fn); }',
  '    dispatchEvent(ev) { (this._ls[ev.type] || []).forEach((f) => f(ev)); return true; }',
  '    play() { this.played = true; const self = this; setTimeout(() => self.dispatchEvent({ type: "play" }), 0); return Promise.resolve(); }',
  '    pause() { this.paused = true; }',
  '  }',
  '  window.Audio = FakeAudio;',
  '})();',
].join('\n');

const chrome = await launchChrome({ port: args.port, headless: true });
let screen = null;
let chat = null;
try {
  // ---------- FE-1：机身屏 ----------
  const screenUrl = args.web + '/screen.html?ws=' + encodeURIComponent(wsUrl);
  screen = await openWithInit(chrome.port, screenUrl, null, { width: 1024, height: 768 });
  await waitFor(screen.cdp, 'Boolean(window.__stackchanScreen)');
  await waitFor(screen.cdp, 'window.__stackchanScreen.state.wsConnected === true && window.__stackchanScreen.state.lastDeviceEmotion !== null');
  const devEmo = await evalJs(screen.cdp, 'window.__stackchanScreen.state.lastDeviceEmotion');
  record('设备状态流已接入', devEmo === 'neutral', 'lastDeviceEmotion=' + devEmo);

  // 不真等 30s：把空闲计时拨回 31s 前，让困倦规则按真实条件触发。
  await evalJs(screen.cdp, '(() => { window.__stackchanScreen.state.lastActiveAt = performance.now() - 31000; })()');
  await sleepMs(300);
  const idleEmo = await evalJs(screen.cdp, 'window.stackchanFace.emotion');
  record('空闲 30s 进入困倦', idleEmo === 'sleepy', 'emotion=' + idleEmo);
  await shot(screen.cdp, 'fe1-idle-sleepy');

  const samples = await evalJs(screen.cdp, 'new Promise((resolve) => { const out = []; const t0 = performance.now();'
    + ' const tick = () => { out.push(window.stackchanFace.emotion);'
    + ' if (performance.now() - t0 < 1500) requestAnimationFrame(tick); else resolve(out); }; requestAnimationFrame(tick); })');
  const off = samples.filter((e) => e !== 'sleepy').length;
  record('困倦不被 20Hz 状态流顶回 neutral', off === 0, '采样 ' + samples.length + ' 帧，非 sleepy ' + off + ' 帧');

  // 固件情绪真变化：页内另开一条控制端连接下发 emotion，量「下发 → 屏切换」耗时。
  const switchMs = await evalJs(screen.cdp, 'new Promise((resolve, reject) => {'
    + ' const c = new WebSocket(' + JSON.stringify(wsUrl) + '); let t0 = 0;'
    + ' const tick = () => {'
    + '   if (window.stackchanFace.emotion === "happy") { c.close(); resolve(performance.now() - t0); return; }'
    + '   if (performance.now() - t0 > 3000) { c.close(); reject(new Error("3s 内屏幕没切到 happy")); return; }'
    + '   requestAnimationFrame(tick);'
    + ' };'
    + ' c.addEventListener("open", () => { t0 = performance.now(); c.send(JSON.stringify({ type: "emotion", name: "happy", hold_ms: 3000 })); requestAnimationFrame(tick); });'
    + ' c.addEventListener("error", () => reject(new Error("控制端连接失败")));'
    + '})');
  record('固件情绪变化一帧内切换', switchMs <= 300, '下发到屏切换 ' + Math.round(switchMs) + 'ms（阈值 300ms）');
  await shot(screen.cdp, 'fe1-device-emotion-change');
  await sleepMs(300);

  // ---------- FE-2：聊天页 ----------
  const chatUrl = args.web + '/index.html?test=1&ws=' + encodeURIComponent(wsUrl);
  chat = await openWithInit(chrome.port, chatUrl, INIT, { width: 1280, height: 800 });
  await waitFor(chat.cdp, 'Boolean(window.__stackchanChat)');
  await waitFor(chat.cdp, 'window.__stackchanChat.getState().deviceConnected');
  await waitFor(chat.cdp, "window.__stackchanChat.getState().role === 'controller'");
  await evalJs(chat.cdp, '(() => { const e = document.getElementById("messageInput"); e.value = "团子你好，随便聊两句";'
    + ' e.dispatchEvent(new Event("input", { bubbles: true })); e.focus(); })()');
  await click(chat.cdp, '#sendBtn');
  await waitFor(chat.cdp, '!window.__stackchanChat.getState().pending', 40000);
  await waitFor(chat.cdp, 'window.__fakeAudios.some((a) => a.played)', 8000);
  await sleepMs(300);
  const playing = await evalJs(chat.cdp, '({ total: window.__fakeAudios.length, played: window.__fakeAudios.filter((a) => a.played).length,'
    + ' speaking: window.__sentFrames.filter((f) => f.raw.indexOf("speaking") >= 0).length })');
  record('语音链起播并下发 speaking 情绪', playing.speaking > 0,
    '音频实例 ' + playing.total + '，已播 ' + playing.played + '，speaking 帧 ' + playing.speaking);

  const before = await evalJs(chat.cdp, '({ n: window.__sentFrames.length, audios: window.__fakeAudios.length })');
  await click(chat.cdp, '#newChat');
  await sleepMs(150);
  const paused = await evalJs(chat.cdp, 'window.__fakeAudios.filter((a) => a.paused).length');
  record('#newChat 立即停播', paused > 0, '被 pause 的音频实例 ' + paused);
  // 关键回归：停链后旧音频的 ended 回调不得再往设备发情绪帧。
  await evalJs(chat.cdp, '(() => { const a = window.__fakeAudios.filter((x) => x.played).pop(); if (a) a.dispatchEvent({ type: "ended" }); })()');
  await sleepMs(800);
  const after = await evalJs(chat.cdp, '({ frames: window.__sentFrames.slice(' + before.n + ').map((f) => f.raw), audios: window.__fakeAudios.length })');
  const stale = after.frames.filter((r) => r.indexOf('"emotion"') >= 0);
  record('#newChat 后旧语音链不再发情绪帧', stale.length === 0,
    '点击后新增帧 ' + after.frames.length + '，其中 emotion ' + stale.length + (stale.length ? '：' + stale.join(' | ') : ''));
  record('#newChat 后语音链不再起新音频', after.audios === before.audios, '点击前 ' + before.audios + '，点击后 ' + after.audios);
  await shot(chat.cdp, 'fe2-newchat');

  record('screen.html 控制台 0 报错', screen.errors.length === 0, screen.errors.length ? screen.errors.join(' | ') : '0 条');
  record('index.html 控制台 0 报错', chat.errors.length === 0, chat.errors.length ? chat.errors.join(' | ') : '0 条');
} catch (err) {
  record('运行器', false, '异常: ' + err.message);
} finally {
  try { if (screen) screen.cdp.close(); } catch (e) { /* ignore */ }
  try { if (chat) chat.cdp.close(); } catch (e) { /* ignore */ }
  await chrome.close();
}

const failed = rows.filter((r) => !r.ok).length;
console.log(JSON.stringify({ total: rows.length, failed }));
process.exit(failed > 0 ? 1 : 0);
