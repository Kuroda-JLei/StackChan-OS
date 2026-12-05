import { StackChanFace, POSES } from './pet_renderer.js?v=20261205';
import { Robot3DStage } from './robot_3d.js';
import { VirtualJoystick } from './joystick.js';
import { CENTER_POSE, DEFAULT_LIMITS, clampSafePose } from './protocol.js';

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const face = new StackChanFace($('petCanvas'));
const POKE_EMOTIONS = ['happy', 'surprised', 'dizzy', 'thinking'];
let pokeIndex = 0;
const robot = new Robot3DStage($('robotCanvas'), {
  screenCanvas: $('petCanvas'),
  onPoke: () => {
    const emotion = POKE_EMOTIONS[pokeIndex++ % POKE_EMOTIONS.length];
    face.react(emotion, 1800);
  },
});

// Subtle periodic curious micro-expression in idle chat view
setInterval(() => {
  if (view === 'chat' && !pending && !document.hidden) {
    const idleMoods = ['happy', 'thinking', 'surprised'];
    face.react(idleMoods[Math.floor(Math.random() * idleMoods.length)], 1500);
  }
}, 7500);
const input = $('messageInput');
let ws;
let generation = 0;
let reconnectTimer = 0;
let pingTimer = 0;
let healthTimer = 0;
let pending = null;
let health = null;
let role = null;
let ready = false;
let lastState = 0;
let stopped = false;
let historySize = 0;
let frame = 0;
let speakingUntil = 0;
let healthBusy = false;
let deviceLimits = DEFAULT_LIMITS;
let limits = deviceLimits;
let pose = { ...CENTER_POSE };
let manualCount = 0;
// W6: 用户刚操作过摇杆的 1 秒窗口内，设备 state 回读不覆盖本地 pose 与模型。
let lastManualAt = 0;
const MANUAL_HOLD_MS = 1000;
let noticeTimer = 0;
let presetTimers = [];
let controlLedColor = '#f8fafc';
const voiceName = 'zh-CN-XiaoxiaoNeural';
const voiceLabel = '晓晓';
let voiceVolume = Number(localStorage.getItem('stackchan-voice-vol') ?? 0.8);
// R11：回复语音总开关（默认开）。关 = 不播放、也不发起 /voice/tts 合成（yinpin 不新增）。
let voiceEnabled = localStorage.getItem('stackchan-voice-enabled') !== '0';
let activeAudio = null;
let watchdog = 0;
let view = params.get('view') === 'control' || params.has('console')
  ? 'control'
  : params.get('view') === 'vision' ? 'vision'
  : params.get('view') === 'expressions' ? 'expressions' : 'chat';
let activeExpr = 'neutral';
let fwTrackingOn = false;
let deviceCaps = [];
let deviceFrameTimer = 0;
let deviceFrameFailures = 0;
let deviceFrameHalted = false;
let deviceFrameInflight = false;
let deviceFrameShown = false;
let chatScroll = 0;
let url = params.get('ws') || sessionStorage.getItem('stackchan-chat-url')
  || `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.hostname || '127.0.0.1'}:8765/ws`;
const joystick = new VirtualJoystick($('joystick'), $('joystickKnob'), { onPreview: previewManual, onCommand: sendManual });
joystick.setLocked(false);

function updatePoseReadout(yaw, pitch) {
  if ($('yawValue')) $('yawValue').textContent = `${Math.round(yaw)}°`;
  if ($('pitchValue')) $('pitchValue').textContent = `${Math.round(pitch)}°`;
}

function serviceUrl() {
  const target = new URL(url);
  target.protocol = target.protocol === 'wss:' ? 'https:' : 'http:';
  target.pathname = '/healthz';
  target.search = '';
  target.hash = '';
  return target.href;
}

// T1: backend REST endpoints derive from the chat ws url (same host/port).
function backendUrl(path) {
  const target = new URL(url);
  target.protocol = target.protocol === 'wss:' ? 'https:' : 'http:';
  target.pathname = path;
  target.search = '';
  target.hash = '';
  return target.href;
}

function deviceReady() {
  return Boolean(ready && health?.device_connected && Date.now() - lastState < 900);
}

function canMove() {
  return view === 'control' && deviceReady() && role === 'controller' && !pending && !document.hidden;
}

// The joystick should feel alive even before a device is connected: dragging
// previews the pose locally, and commands only go out once a controller link
// exists.
function canPreview() {
  return view === 'control' && !document.hidden;
}

function showView(next, push = false) {
  if (view === 'chat' && next !== 'chat') chatScroll = scrollY;
  if (view === 'vision' && next !== 'vision') stopVisionCamera();
  view = next;
  $('chatApp').classList.toggle('control-mode', view === 'control');
  $('chatApp').classList.toggle('vision-mode', view === 'vision');
  $('chatApp').classList.toggle('expr-mode', view === 'expressions');
  $('newChat').hidden = view !== 'chat';
  const destination = new URL(location.href);
  destination.searchParams.delete('console');
  if (view === 'control' || view === 'vision' || view === 'expressions') destination.searchParams.set('view', view);
  else destination.searchParams.delete('view');
  if (push) history.pushState({ view }, '', destination);
  const controlLink = new URL(destination);
  if (view === 'control') controlLink.searchParams.delete('view');
  else controlLink.searchParams.set('view', 'control');
  $('viewLink').href = controlLink.href;
  $('viewLink').textContent = view === 'control' ? '返回聊天'
    : view === 'expressions' ? '返回操控' : '操控';
  if ($('visionLink')) {
    const visionLink = new URL(destination);
    if (view === 'vision') visionLink.searchParams.delete('view');
    else visionLink.searchParams.set('view', 'vision');
    $('visionLink').href = visionLink.href;
    $('visionLink').textContent = view === 'vision' ? '返回聊天' : '视觉';
  }
  document.title = view === 'control' ? 'StackChan · 操控'
    : view === 'expressions' ? 'StackChan · 表情库'
    : view === 'vision' ? 'StackChan · 视觉' : 'StackChan · 在这里，陪你';
  robot.setIdleEnabled(view === 'chat');
  if (view === 'control' || view === 'vision' || view === 'expressions') {
    robot.setLedColor(view === 'control' ? controlLedColor : '#f8fafc');
    robot.resetOrbit();
    pose = { ...CENTER_POSE };
    robot.setPose(CENTER_POSE.yaw, CENTER_POSE.pitch);
    joystick.recenter(CENTER_POSE.yaw, CENTER_POSE.pitch);
    if (view === 'expressions') syncExprSliders(activeExpr);
    if (view === 'control' && canMove() && ws?.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'cmd', id: `manual-${++manualCount}`, ...CENTER_POSE }));
    }
  } else {
    robot.setLedColor('#f8fafc');
  }
  syncConnection();
  window.scrollTo(0, view === 'chat' ? chatScroll : 0);
}

function showNotice(text) {
  clearTimeout(noticeTimer);
  $('controlNotice').textContent = text;
  noticeTimer = setTimeout(() => { $('controlNotice').textContent = ''; }, 2800);
}

function previewManual(target) {
  if (!canPreview()) return;
  const safe = clampSafePose(target.yaw, target.pitch, limits);
  pose = { ...safe };
  lastManualAt = performance.now();
  robot.setPose(safe.yaw, safe.pitch);
  updatePoseReadout(safe.yaw, safe.pitch);
}

function sendManual(target, { syncKnob = false, recenter = false } = {}) {
  if (!canPreview()) {
    if (pending) showNotice('正在完成回复，请稍等。');
    else if (role === 'observer') showNotice('当前设备由另一个窗口控制。');
    return;
  }
  const safe = clampSafePose(target.yaw, target.pitch, limits);
  pose = { ...safe };
  lastManualAt = performance.now();
  robot.setPose(safe.yaw, safe.pitch);
  updatePoseReadout(safe.yaw, safe.pitch);
  // W6: 显式回正才把旋钮交回设备同步；其余情况旋钮继续跟着用户指令走。
  if (recenter) joystick.recenter(safe.yaw, safe.pitch);
  else if (syncKnob) joystick.syncFromUser(safe.yaw, safe.pitch);
  if (canMove() && ws?.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'cmd', id: `manual-${++manualCount}`, ...safe }));
  }
}

function syncConnection() {
  const connected = deviceReady();
  const simulated = connected && health?.device_kind === 'simulator';
  joystick.setLocked(!canPreview());
  $('connectionDetail').textContent = !ready
    ? '本地服务尚未连接。启动服务后会自动重连，不会自动启用模拟模式。'
    : !health?.chat_ready ? '已连接服务，但聊天接口不可用。请更新并重启后端。'
      : !connected ? '聊天服务已连接；机器人尚未连接。可以聊天，暂时不能执行动作。'
        : simulated ? '当前连的是模拟器，不是真机。动作回报仅用于开发验证。'
          : role === 'observer' ? '机器人已连接，但由其他窗口控制。关闭另一个控制页可获得控制权。'
            : '机器人已连接。你可以直接说「向左转头」「点点头」或「回正」。';
  const statusPill = $('statusPill');
  const statusText = $('statusText');
  if (statusPill && statusText) {
    if (!ready) {
      statusPill.dataset.state = 'offline';
      statusText.textContent = '未连接';
    } else if (!connected) {
      statusPill.dataset.state = 'chat';
      statusText.textContent = '仅聊天';
    } else if (simulated) {
      statusPill.dataset.state = 'sim';
      statusText.textContent = '模拟器';
    } else if (role === 'observer') {
      statusPill.dataset.state = 'observer';
      statusText.textContent = '观察中';
    } else {
      statusPill.dataset.state = 'online';
      statusText.textContent = '已连接';
    }
  }
  $('sendBtn').disabled = !input.value.trim() || Boolean(pending);
  syncDeviceFrames();
}

async function pollHealth(token) {
  if (healthBusy || stopped) return;
  healthBusy = true;
  try {
    const response = await fetch(serviceUrl(), { signal: AbortSignal.timeout(2200), cache: 'no-store' });
    if (!response.ok) throw new Error('Service unavailable');
    const result = await response.json();
    if (generation !== token) return;
    health = result;
    deviceFrameHalted = false;
  } catch {
    if (generation === token) health = null;
  } finally {
    healthBusy = false;
    if (generation === token) syncConnection();
  }
}

function assistantMessage() {
  const article = document.createElement('article');
  article.className = 'message assistant';
  const heading = document.createElement('div');
  heading.className = 'assistant-heading';
  heading.textContent = 'StackChan';
  const content = document.createElement('div');
  content.className = 'message-content';
  article.append(heading, content);
  $('messages').appendChild(article);
  return { article, content };
}

function scrollToLatest() {
  if (view !== 'chat') return;
  requestAnimationFrame(() => window.scrollTo({
    top: document.documentElement.scrollHeight,
    behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'
  }));
}

function finishReply(result) {
  if (!pending || result.id !== pending.id) return;
  clearTimeout(pending.timeout);
  const { article, content } = pending;
  content.textContent = result.text;
  if (result.action) {
    const receipt = document.createElement('div');
    const status = result.action_status;
    receipt.className = `action-receipt${status !== 'confirmed' && status !== 'offline' ? ' failed' : ''}`;
    receipt.textContent = `${result.action_label || '设备动作'} · ${status === 'confirmed'
      ? health?.device_kind === 'simulator' ? '模拟器回报到位' : '设备回报到位'
      : status === 'offline' ? '屏幕演示' : status === 'observer' ? '尚无控制权' : '未收到到位确认'}`;
    article.appendChild(receipt);
  }
  if (result.source === 'fallback') {
    // Keep replies clean without extra status footnotes
  }
  $('composerStatus').textContent = '';
  pending = null;
  face.setEmotion(result.emotion || 'neutral');
  if (typeof result.rgb === 'number') {
    const rgbPalette = ['#1e293b', '#93c5fd', '#fcd34d', '#6ee7b7', '#fb7156', '#f8fafc'];
    robot.setLedColor(rgbPalette[result.rgb] || '#f8fafc');
  }
  if (result.action === 'nod' || result.action === 'shake' || result.action === 'greet') {
    robot.playPreset(result.action);
  } else if (result.action === 'dance' || result.action === 'sing') {
    robot.playPreset('greet');
  }
  if (result.type !== 'chat_error') {
    face.react('speaking', 1400);
    speakingUntil = performance.now() + 1400;
    if (voiceEnabled && voiceVolume > 0 && result.text) {
      playReplyTts(result.text, result.emotion || 'neutral');
    }
  }
  syncConnection();
  scrollToLatest();
}

function failPending(text) {
  if (pending) finishReply({ type: 'chat_error', id: pending.id, text });
}

function connect(nextUrl = url) {
  let target;
  try {
    target = new URL(nextUrl);
    if (!['ws:', 'wss:'].includes(target.protocol) || target.username || target.password) throw new Error('Invalid address');
  } catch {
    $('connectionDetail').textContent = '请输入有效的 ws:// 或 wss:// 服务地址，不要包含账号和密码。';
    return false;
  }
  generation++;
  const token = generation;
  clearTimeout(reconnectTimer);
  clearInterval(pingTimer);
  clearInterval(healthTimer);
  if (ws) { ws.onclose = null; ws.close(); }
  failPending('连接已切换。这条消息没有自动重发，请重新发送。');
  ready = false;
  role = null;
  deviceCaps = [];
  health = null;
  lastState = 0;
  url = target.href;
  sessionStorage.setItem('stackchan-chat-url', url);
  $('wsInput').value = url;
  syncConnection();
  try { ws = new WebSocket(url); } catch {
    $('connectionDetail').textContent = '无法连接这个地址。请检查本地服务与浏览器安全限制。';
    return false;
  }
  const socket = ws;
  socket.onopen = () => {
    if (generation !== token) return;
    socket.send(JSON.stringify({ type: 'state_req' }));
    pingTimer = setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'ping', t: performance.now() / 1000 }));
    }, 500);
    pollHealth(token);
    healthTimer = setInterval(() => pollHealth(token), 2000);
  };
  socket.onmessage = (event) => {
    if (generation !== token) return;
    let message;
    try { message = JSON.parse(event.data); } catch { return; }
    if (!message || typeof message !== 'object') return;
    if (message.type === 'hello') {
      ready = true;
      role = message.role;
      deviceCaps = Array.isArray(message.caps) ? message.caps : [];
      deviceFrameHalted = false;
      deviceFrameFailures = 0;
      deviceLimits = { ...DEFAULT_LIMITS, ...message.limits };
      limits = deviceLimits;
      joystick.setLimits(limits);
      syncConnection();
      if (view === 'control' && canPreview()) {
        pose = { ...CENTER_POSE };
        robot.setPose(CENTER_POSE.yaw, CENTER_POSE.pitch);
        joystick.recenter(CENTER_POSE.yaw, CENTER_POSE.pitch);
        if (role === 'controller' && ws?.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'cmd', id: `manual-${++manualCount}`, ...CENTER_POSE }));
        }
      }
    } else if (message.type === 'state') {
      if (!Number.isFinite(message.yaw) || !Number.isFinite(message.pitch)) return;
      lastState = Date.now();
      limits = message.battery < 15 ? {
        ...deviceLimits,
        yaw: [Math.max(-45, deviceLimits.yaw?.[0] ?? -128), Math.min(45, deviceLimits.yaw?.[1] ?? 128)],
        pitch: [Math.max(20, deviceLimits.pitch?.[0] ?? 3), Math.min(70, deviceLimits.pitch?.[1] ?? 87)],
      } : deviceLimits;
      joystick.setLimits(limits);
      // W6: 摇杆自己会让路（用户持有或 1 秒窗口内不回写）；模型与 pose 在窗口内
      // 继续跟随用户指令的 target，不被设备回读反复拽动。
      joystick.syncFromDevice(message.yaw, message.pitch);
      // 按住不动期间（isDragging）同样不让回读覆盖：模型继续跟随指令 target。
      if (!joystick.isDragging && performance.now() - lastManualAt >= MANUAL_HOLD_MS) {
        pose = { yaw: message.yaw, pitch: message.pitch };
        robot.setPose(pose.yaw, pose.pitch);
        updatePoseReadout(pose.yaw, pose.pitch);
      }
      fwTrackingOn = message.motion === 'face';
      syncFwTrackBtn();
      if (Number.isFinite(message.volume)) syncDeviceVolume(Math.round(message.volume));   // T3 设备音量回显
      // R1b：表情跟随全视图生效，只排除 expressions（表情库是手动调参区，周期帧会抢滑杆）。
      if (view !== 'expressions' && !pending && message.emotion) face.setEmotion(message.emotion);
      syncConnection();
    } else if (message.type === 'chat_status' && pending?.id === message.id) {
      $('composerStatus').textContent = message.phase === 'moving' ? '正在等待设备回报' : '正在想怎么回答你';
      face.setEmotion('thinking');
    } else if (message.type === 'chat_result' || message.type === 'chat_error') {
      finishReply(message);
    } else if (message.type === 'error' && String(message.id).startsWith('manual-')) {
      showNotice('设备暂时不能完成这个动作。');
    }
  };
  socket.onclose = () => {
    if (generation !== token) return;
    ready = false;
    health = null;
    clearInterval(pingTimer);
    clearInterval(healthTimer);
    failPending('连接断开了，这条消息可能没有完成。重新连接后，请确认设备状态再试一次。');
    $('composerStatus').textContent = '';
    face.setEmotion('neutral');
    syncConnection();
    if (!stopped) reconnectTimer = setTimeout(() => connect(url), 2500);
  };
  return true;
}

function sendMessage(text) {
  if (view !== 'chat' || pending || !text.trim()) return;
  const message = text.trim();
  $('chatApp').classList.add('has-messages');
  const user = document.createElement('article');
  user.className = 'message user';
  const content = document.createElement('div');
  content.className = 'message-content';
  content.textContent = message;
  user.appendChild(content);
  $('messages').appendChild(user);
  const assistant = assistantMessage();
  const id = crypto.randomUUID();
  pending = { ...assistant, id, timeout: 0 };
  historySize++;
  input.value = '';
  resizeInput();
  if (!ready || ws?.readyState !== WebSocket.OPEN) {
    finishReply({ type: 'chat_error', id, text: '我还没连上本地服务。点右上角的连接入口，连接后就能和我聊天了。' });
    return;
  }
  if (!health?.chat_ready) {
    finishReply({ type: 'chat_error', id, text: '聊天服务还没就绪，请检查连接或重启更新后的后端。' });
    return;
  }
  const typing = document.createElement('div');
  typing.className = 'typing';
  typing.setAttribute('aria-label', '正在回复');
  for (let i = 0; i < 3; i++) typing.appendChild(document.createElement('i'));
  assistant.content.appendChild(typing);
  face.setEmotion('thinking');
  ws.send(JSON.stringify({ type: 'chat', id, text: message }));
  pending.timeout = setTimeout(() => {
    if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'chat_reset' }));
    failPending('这次等得有点久，还没能确认结果。请检查连接，再试一次。');
  }, 35000);
  syncConnection();
  scrollToLatest();
}

function resizeInput() {
  input.style.height = 'auto';
  input.style.height = `${Math.min(160, Math.max(42, input.scrollHeight))}px`;
  syncConnection();
}

$('chatForm').addEventListener('submit', (event) => { event.preventDefault(); sendMessage(input.value); });
input.addEventListener('input', resizeInput);
input.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    sendMessage(input.value);
  }
});
$('viewLink').addEventListener('click', (event) => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  showView(view === 'control' ? 'chat' : 'control', true);
});
$('visionLink')?.addEventListener('click', (event) => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  showView(view === 'vision' ? 'chat' : 'vision', true);
});
window.addEventListener('popstate', () => {
  const v = new URLSearchParams(location.search).get('view');
  showView(v === 'control' ? 'control' : v === 'vision' ? 'vision' : v === 'expressions' ? 'expressions' : 'chat');
});

function syncExprSliders(name) {
  const p = POSES[name] || POSES.neutral;
  const pairs = [['slRx', 'valRx', p[0]], ['slRy', 'valRy', p[1]], ['slSpan', 'valSpan', face.eyeSpan || 64],
    ['slMouthW', 'valMouthW', p[2]], ['slCurve', 'valCurve', p[3]], ['slOpen', 'valOpen', p[4]]];
  for (const [sl, val, v] of pairs) {
    if ($(sl)) $(sl).value = v;
    if ($(val)) $(val).textContent = String(v);
  }
}

function applyExprSliders() {
  const rx = Number($('slRx')?.value ?? 12);
  const ry = Number($('slRy')?.value ?? 13);
  const span = Number($('slSpan')?.value ?? 64);
  const mouthW = Number($('slMouthW')?.value ?? 26);
  const curve = Number($('slCurve')?.value ?? 2.5);
  const open = Number($('slOpen')?.value ?? 0);
  const base = POSES[activeExpr] || POSES.neutral;
  if ($('valRx')) $('valRx').textContent = String(rx);
  if ($('valRy')) $('valRy').textContent = String(ry);
  if ($('valSpan')) $('valSpan').textContent = String(span);
  if ($('valMouthW')) $('valMouthW').textContent = String(mouthW);
  if ($('valCurve')) $('valCurve').textContent = String(curve);
  if ($('valOpen')) $('valOpen').textContent = String(open);
  face.setEyeSpan(span).setCustomPose([rx, ry, mouthW, curve, open, base[5], base[6]]);
}

for (const btn of document.querySelectorAll('#exprPresets .action-chip')) {
  btn.addEventListener('click', () => {
    activeExpr = btn.dataset.expr || 'neutral';
    face.setEyeSpan(64).setEmotion(activeExpr);
    syncExprSliders(activeExpr);
    for (const item of document.querySelectorAll('#exprPresets .action-chip')) {
      item.classList.toggle('is-active', item === btn);
    }
  });
}

for (const id of ['slRx', 'slRy', 'slSpan', 'slMouthW', 'slCurve', 'slOpen']) {
  $(id)?.addEventListener('input', applyExprSliders);
}

$('openExprBtn')?.addEventListener('click', () => showView('expressions', true));
$('exprBlinkBtn')?.addEventListener('click', () => face.blinkNow());
$('exprResetBtn')?.addEventListener('click', () => {
  face.setEyeSpan(64).setEmotion(activeExpr);
  syncExprSliders(activeExpr);
});
$('exprCopyBtn')?.addEventListener('click', async () => {
  const data = { emotion: activeExpr, eyeSpan: face.eyeSpan || 64, pose: face.getPose().map((n) => Math.round(n * 100) / 100) };
  try {
    await navigator.clipboard.writeText(JSON.stringify(data));
    $('exprCopyBtn').textContent = '已复制';
    setTimeout(() => { if ($('exprCopyBtn')) $('exprCopyBtn').textContent = '复制参数'; }, 1500);
  } catch { /* ignore clipboard errors */ }
});

function deviceCameraAvailable() {
  return health?.device_kind === 'hardware' && deviceCaps.includes('camera');
}

function syncFwTrackBtn() {
  const btn = $('fwTrackBtn');
  if (!btn) return;
  btn.textContent = fwTrackingOn ? '关闭固件手部跟踪' : '开启固件手部跟踪';
  btn.setAttribute('aria-pressed', String(fwTrackingOn));
  btn.classList.toggle('is-primary', !fwTrackingOn);
}

function deviceFrameUrl() {
  const target = new URL(url);
  target.protocol = target.protocol === 'wss:' ? 'https:' : 'http:';
  target.pathname = '/camera/frame';
  target.search = `source=device&_ts=${Date.now()}`;
  target.hash = '';
  return target.href;
}

function pollDeviceFrame() {
  if (deviceFrameInflight) return;
  const imgEl = $('fwCamImg');
  if (!imgEl || view !== 'vision' || !deviceCameraAvailable()) return;
  deviceFrameInflight = true;
  const probe = new Image();
  const done = (ok) => {
    deviceFrameInflight = false;
    if (view !== 'vision' || !deviceCameraAvailable()) return;
    if (!ok) {
      deviceFrameFailures++;
      if ($('fwCamStatus')) $('fwCamStatus').textContent = '等待固件上传摄像头画面（需 Wi-Fi TCP 链路）';
      if (deviceFrameFailures >= 6) {
        deviceFrameHalted = true;
        clearInterval(deviceFrameTimer);
        deviceFrameTimer = 0;
      }
      return;
    }
    deviceFrameFailures = 0;
    imgEl.src = probe.src;
    imgEl.hidden = false;
    deviceFrameShown = true;
    if ($('fwCamEmpty')) $('fwCamEmpty').hidden = true;
  };
  probe.onload = () => done(true);
  probe.onerror = () => done(false);
  probe.src = deviceFrameUrl();
}

function clearDeviceFrame() {
  if (!deviceFrameShown) return;
  deviceFrameShown = false;
  const imgEl = $('fwCamImg');
  if (!imgEl) return;
  imgEl.hidden = true;
  imgEl.removeAttribute('src');
}

function syncDeviceFrames() {
  const active = view === 'vision' && deviceCameraAvailable() && !deviceFrameHalted;
  if (active && !deviceFrameTimer) {
    deviceFrameTimer = setInterval(pollDeviceFrame, 600);
    pollDeviceFrame();
  } else if (!active && deviceFrameTimer) {
    clearInterval(deviceFrameTimer);
    deviceFrameTimer = 0;
  }
  if (!active) clearDeviceFrame();
  if (view === 'vision' && !deviceFrameShown && $('fwCamStatus')) {
    $('fwCamStatus').textContent = !deviceReady()
      ? '固件摄像头未连接'
      : !deviceCaps.includes('camera')
        ? '当前设备不支持摄像头'
        : '等待固件上传摄像头画面（需 Wi-Fi TCP 链路）';
    if ($('fwCamEmpty')) $('fwCamEmpty').hidden = false;
  }
}

$('fwTrackBtn')?.addEventListener('click', async () => {
  const btn = $('fwTrackBtn');
  if (!btn) return;
  const next = !fwTrackingOn;
  btn.disabled = true;
  try {
    const resp = await fetch(backendUrl('/face'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ on: next }),
      signal: AbortSignal.timeout(3000),
    });
    if (resp.ok) {
      fwTrackingOn = next;
      syncFwTrackBtn();
    } else if ($('fwCamStatus')) {
      $('fwCamStatus').textContent = '设备未就绪，无法切换固件手部跟踪';
    }
  } catch {
    if ($('fwCamStatus')) $('fwCamStatus').textContent = '切换固件手部跟踪失败';
  } finally {
    btn.disabled = false;
  }
});

function clearPresets() {
  for (const timer of presetTimers) clearTimeout(timer);
  presetTimers = [];
}

const PRESETS = {
  nod: [
    [0, { yaw: 0, pitch: 22 }, 'happy'],
    [250, { yaw: 0, pitch: 60 }],
    [500, { yaw: 0, pitch: 24 }],
    [760, CENTER_POSE],
  ],
  shake: [
    [0, { yaw: -34, pitch: 45 }, 'thinking'],
    [260, { yaw: 34, pitch: 45 }],
    [520, { yaw: -24, pitch: 45 }],
    [780, CENTER_POSE],
  ],
  greet: [
    [0, { yaw: -18, pitch: 60 }, 'happy'],
    [300, { yaw: 18, pitch: 60 }],
    [660, CENTER_POSE],
  ],
  scan: [
    [0, { yaw: -52, pitch: 48 }, 'thinking'],
    [450, { yaw: 52, pitch: 48 }],
    [950, CENTER_POSE, 'neutral'],
  ],
};

function setControlEmotion(emotion, label) {
  face.setEmotion(emotion);
  if ($('actionLabel') && label) $('actionLabel').textContent = label;
  for (const btn of document.querySelectorAll('.action-chip[data-emotion]')) {
    btn.classList.toggle('is-active', btn.dataset.emotion === emotion);
  }
  if (canMove() && ws?.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'emotion', name: emotion }));
  }
}

// W6 P1：灯色除本地预览外，按 PROTOCOL 发 rgb 帧（preset 0..5）。
const LED_PRESETS = [
  { preset: 1, name: '静谧冰蓝', color: '#8EC5FC' },
  { preset: 2, name: '暖阳琥珀', color: '#F6B97A' },
  { preset: 3, name: '柔光薄荷绿', color: '#8EE0C2' },
  { preset: 4, name: '微醺落日粉', color: '#F4A9B8' },
  { preset: 5, name: '深夜月光微白', color: '#E8EEF5' },
];

// 网页色板是 6 个自定义色值，固件只有 5 个预设：按色差取最近的一个下发。
function nearestLedPreset(hex) {
  const match = /^#?([0-9a-f]{6})$/i.exec(hex || '');
  if (!match) return null;
  const value = parseInt(match[1], 16);
  const rgb = [(value >> 16) & 255, (value >> 8) & 255, value & 255];
  let best = null;
  let bestDistance = Infinity;
  for (const item of LED_PRESETS) {
    const target = parseInt(item.color.slice(1), 16);
    const channels = [(target >> 16) & 255, (target >> 8) & 255, target & 255];
    const distance = channels.reduce((sum, channel, index) => sum + (channel - rgb[index]) ** 2, 0);
    if (distance < bestDistance) {
      bestDistance = distance;
      best = item;
    }
  }
  return best;
}

for (const btn of document.querySelectorAll('.led-swatch')) {
  btn.addEventListener('click', () => {
    const color = btn.dataset.color || '#f8fafc';
    const name = btn.dataset.name || '月光白';
    controlLedColor = color;
    if (view === 'control') robot.setLedColor(color);
    if ($('ledPreview')) $('ledPreview').style.background = color;
    if ($('ledName')) $('ledName').textContent = name;
    for (const item of document.querySelectorAll('.led-swatch')) {
      item.classList.toggle('is-active', item === btn);
    }
    const led = nearestLedPreset(color);
    if (led && canMove() && ws?.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'rgb', preset: led.preset }));
    }
  });
}

for (const btn of document.querySelectorAll('.action-chip[data-preset]')) {
  btn.addEventListener('click', () => {
    clearPresets();
    const preset = btn.dataset.preset;
    if ($('actionLabel')) $('actionLabel').textContent = btn.textContent;
    for (const item of document.querySelectorAll('.action-chip[data-preset]')) {
      item.classList.toggle('is-active', item === btn);
    }
    presetTimers.push(setTimeout(() => btn.classList.remove('is-active'), 950));
    robot.playPreset(preset);
    const steps = PRESETS[preset];
    if (steps) {
      for (const [delay, target, emo] of steps) {
        if (emo) {
          presetTimers.push(setTimeout(() => {
            face.setEmotion(emo);
            if (canMove() && ws?.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ type: 'emotion', name: emo }));
            }
          }, delay));
        }
        if (canMove() && ws?.readyState === WebSocket.OPEN) {
          presetTimers.push(setTimeout(() => {
            ws.send(JSON.stringify({ type: 'cmd', id: `manual-${++manualCount}`, ...clampSafePose(target.yaw, target.pitch, limits) }));
          }, delay));
        }
      }
    }
  });
}

for (const btn of document.querySelectorAll('.action-chip[data-emotion]')) {
  btn.addEventListener('click', () => {
    setControlEmotion(btn.dataset.emotion || 'neutral', btn.textContent);
  });
}

function ttsUrl(text, emotion = 'neutral') {
  const target = new URL(url);
  target.protocol = target.protocol === 'wss:' ? 'https:' : 'http:';
  target.pathname = '/voice/tts';
  target.search = new URLSearchParams({ text, emotion, voice: voiceName }).toString();
  target.hash = '';
  return target.href;
}

// R10 v1：回复按句拆分连播。整段一次性合成是“文字早出、音频久等”的根因；
// 拆句后首句合成完成即开播，后续句边播边取（play 时预取下一句）。
// v2 后端 chat_sentence 流式帧按顾问批复另立（先改 tests/PROTOCOL.md 契约）。
function splitReplyText(text) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return [];
  const raw = clean.match(/[^。？！；!?;…]+[。？！；!?;…]+|[^。？！；!?;…]+$/g) || [clean];
  const chunks = [];
  for (let seg of raw) {
    seg = seg.trim();
    if (!seg) continue;
    while (seg.length > 280) {  // voice_api 上限 300 字，留边距硬切
      chunks.push(seg.slice(0, 280));
      seg = seg.slice(280);
    }
    if (!seg) continue;
    if (chunks.length && (seg.length < 4 || chunks[chunks.length - 1].length < 4)) {
      const merged = chunks[chunks.length - 1] + seg;  // 碎片并入前句，避免单字句
      if (merged.length <= 280) { chunks[chunks.length - 1] = merged; continue; }
    }
    chunks.push(seg);
  }
  return chunks.slice(0, 12);  // 上限保护
}

let replySpeechGen = 0;

function stopReplySpeech() {
  replySpeechGen += 1;
  if (activeAudio) { activeAudio.pause(); activeAudio = null; }
}

function playReplyTts(text, emotion = 'neutral') {
  if (!text || !voiceEnabled || voiceVolume <= 0) return;
  const chunks = splitReplyText(text);
  if (!chunks.length) return;
  stopReplySpeech();
  const gen = replySpeechGen;
  let idx = 0;
  const playNext = () => {
    if (gen !== replySpeechGen || idx >= chunks.length) return;
    const audio = new Audio(ttsUrl(chunks[idx], emotion));
    idx += 1;
    audio.preload = 'auto';
    audio.volume = Math.max(0, Math.min(1, voiceVolume));
    activeAudio = audio;
    audio.addEventListener('play', () => {
      speakingUntil = performance.now() + 4500;
      face.react('speaking', 4500);
      if (idx < chunks.length) {  // 边播边取下一句（同 URL 走浏览器缓存）
        const warm = new Audio(ttsUrl(chunks[idx], emotion));
        warm.preload = 'auto';
      }
    });
    let advanced = false;  // error 事件与 play().catch() 会双触发，一次性推进防跳句叠播
    const advance = () => { if (advanced) return; advanced = true; playNext(); };
    audio.addEventListener('ended', () => {
      speakingUntil = 0;
      if (activeAudio === audio) activeAudio = null;
      advance();
    });
    audio.addEventListener('error', advance);
    audio.play().catch(advance);
  };
  playNext();
}

function syncVoiceUi() {
  const pct = Math.round(voiceVolume * 100);
  if ($('voiceDrawerMeta')) $('voiceDrawerMeta').textContent = voiceEnabled ? `${voiceLabel} · ${pct}%` : `${voiceLabel} · 已静音`;
  if ($('voiceVolume')) $('voiceVolume').value = String(pct);
  if ($('voiceVolumeVal')) $('voiceVolumeVal').textContent = `${pct}%`;
  if ($('voiceEnabled')) $('voiceEnabled').checked = voiceEnabled;
  if ($('voiceEnabledVal')) $('voiceEnabledVal').textContent = voiceEnabled ? '开' : '关';
  if ($('voiceTestBtn')) $('voiceTestBtn').disabled = !voiceEnabled;
}

$('voiceVolume')?.addEventListener('input', (e) => {
  voiceVolume = Number(e.target.value) / 100;
  localStorage.setItem('stackchan-voice-vol', String(voiceVolume));
  if (activeAudio) activeAudio.volume = Math.max(0, Math.min(1, voiceVolume));
  syncVoiceUi();
});

$('voiceEnabled')?.addEventListener('change', (e) => {
  voiceEnabled = !!e.target.checked;
  localStorage.setItem('stackchan-voice-enabled', voiceEnabled ? '1' : '0');
  if (!voiceEnabled) { stopReplySpeech(); speakingUntil = 0; }
  syncVoiceUi();
});

// T3：设备音量（PROTOCOL volume 帧，0..100 绝对值，state.volume 回显）。
// 拖动按 120ms 合并下发，固件侧再做 NVS 防抖；回显不拽正在拖动的滑杆。
let deviceVolume = 80;
let deviceVolFlushAt = 0;
let deviceVolTimer = null;

function sendDeviceVolume(v) {
  if (canMove() && ws?.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'volume', value: v }));
  }
}

function syncDeviceVolume(v) {
  deviceVolume = v;
  if (document.activeElement === $('deviceVolume')) return;
  if ($('deviceVolume')) $('deviceVolume').value = String(v);
  if ($('deviceVolumeVal')) $('deviceVolumeVal').textContent = `${v}%`;
}

$('deviceVolume')?.addEventListener('input', (e) => {
  const v = Math.max(0, Math.min(100, Math.round(Number(e.target.value))));
  deviceVolume = v;
  if ($('deviceVolumeVal')) $('deviceVolumeVal').textContent = `${v}%`;
  const now = performance.now();
  if (now >= deviceVolFlushAt) {
    deviceVolFlushAt = now + 120;
    sendDeviceVolume(v);
  } else if (!deviceVolTimer) {
    deviceVolTimer = setTimeout(() => {
      deviceVolTimer = null;
      deviceVolFlushAt = performance.now() + 120;
      sendDeviceVolume(deviceVolume);
    }, deviceVolFlushAt - now);
  }
});

$('voiceTestBtn')?.addEventListener('click', () => {
  playReplyTts('你好呀，我是 StackChan，现在声音听起来怎么样？', 'happy');
});

syncVoiceUi();

$('joystick').addEventListener('pointerdown', () => {
  if (pending) showNotice('正在完成回复，请稍等。');
}, { capture: true });
// W6: 松手也算一次操作——1 秒窗口从松手那一刻重新起算，避免刚松手模型就被回读拽走。
for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) {
  $('joystick').addEventListener(name, () => { lastManualAt = performance.now(); }, { capture: true });
}
$('joystick').addEventListener('keydown', (event) => {
  const directions = { ArrowLeft: [-4, 0], ArrowRight: [4, 0], ArrowUp: [0, 3], ArrowDown: [0, -3] };
  if (event.key === 'Home') { event.preventDefault(); sendManual(CENTER_POSE, { recenter: true }); }
  else if (directions[event.key]) {
    event.preventDefault();
    const [yaw, pitch] = directions[event.key];
    sendManual({ yaw: pose.yaw + yaw, pitch: pose.pitch + pitch }, { syncKnob: true });
  }
});
$('connectionBtn').addEventListener('click', () => {
  $('connectionDialog').showModal();
  refreshDeviceScan();
});
$('closeDialog').addEventListener('click', () => $('connectionDialog').close());
$('connectionDialog').addEventListener('click', (event) => {
  if (event.target === $('connectionDialog')) {
    const rect = event.target.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) event.target.close();
  }
});
$('connectForm').addEventListener('submit', (event) => {
  event.preventDefault();
  if (connect($('wsInput').value.trim())) $('connectionDialog').close();
});

// ---- T1: device link status / auto discovery / Wi-Fi provisioning ----
let lastDeviceScan = null;

function renderDeviceScan(data) {
  lastDeviceScan = data && data.ok ? data : null;
  const current = lastDeviceScan?.current;
  const auto = Boolean(lastDeviceScan?.auto);
  const status = $('linkStatus');
  if (current?.connected) {
    status.dataset.state = 'online';
    $('linkStatusText').textContent = `已连接 · ${current.label}`;
  } else {
    status.dataset.state = 'searching';
    $('linkStatusText').textContent = auto ? '自动搜寻中…' : '未连接';
  }
  if ($('autoLinkToggle')) $('autoLinkToggle').checked = auto;
  const list = $('deviceList');
  list.replaceChildren();
  const candidates = lastDeviceScan?.candidates || [];
  if (!candidates.length) {
    const empty = document.createElement('li');
    empty.className = 'device-empty';
    empty.textContent = lastDeviceScan ? '没有发现设备。' : '本地服务不可用，无法扫描。';
    list.appendChild(empty);
    return;
  }
  for (const c of candidates) {
    const li = document.createElement('li');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'device-item';
    btn.textContent = c.label;
    if (current?.id === c.id) {
      btn.classList.add('is-current');
      btn.textContent += current.connected ? ' · 当前' : ' · 上次';
    }
    btn.addEventListener('click', () => connectDeviceLink(c.id));
    li.appendChild(btn);
    list.appendChild(li);
  }
}

async function refreshDeviceScan() {
  try {
    const resp = await fetch(backendUrl('/device/scan'), { signal: AbortSignal.timeout(4500), cache: 'no-store' });
    if (!resp.ok) throw new Error(String(resp.status));
    renderDeviceScan(await resp.json());
  } catch {
    renderDeviceScan(null);
  }
}

const DEVICE_ERR = {
  E_NOT_READY: '设备链路离线',
  E_INVALID_TYPE: '参数类型错误',
  E_OUT_OF_RANGE: '参数超出范围',
};

async function postDevice(path, body) {
  const resp = await fetch(backendUrl(path), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(6000),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || data.ok === false) {
    const raw = data.error || data.code || `HTTP ${resp.status}`;
    throw new Error(DEVICE_ERR[raw] || raw);
  }
  return data;
}

async function connectDeviceLink(link) {
  try {
    const data = await postDevice('/device/connect', { link });
    $('connectionDetail').textContent = `已切换到 ${data.current?.label || link}。`;
  } catch (err) {
    $('connectionDetail').textContent = `切换失败：${err.message || err}`;
  }
  refreshDeviceScan();
}

$('refreshDevices')?.addEventListener('click', refreshDeviceScan);

$('autoLinkToggle')?.addEventListener('change', async (event) => {
  const on = event.target.checked;
  try {
    if (on) {
      await postDevice('/device/connect', { mode: 'auto' });
      $('connectionDetail').textContent = '自动识别已开启。';
    } else {
      const current = lastDeviceScan?.current?.id;
      if (!current) throw new Error('当前没有可固定的链路');
      await postDevice('/device/connect', { link: current });
      $('connectionDetail').textContent = '自动识别已关闭，固定在当前链路。';
    }
  } catch (err) {
    event.target.checked = !on;
    $('connectionDetail').textContent = `设置失败：${err.message || err}`;
  }
  refreshDeviceScan();
});

$('wifiWrite')?.addEventListener('click', async () => {
  const ssid = $('wifiSsid').value;
  const password = $('wifiPass').value;
  const sLen = new TextEncoder().encode(ssid).length;
  const pLen = new TextEncoder().encode(password).length;
  if (sLen < 1 || sLen > 32) {
    $('connectionDetail').textContent = '热点名称需 1–32 字节。';
    return;
  }
  if (pLen !== 0 && (pLen < 8 || pLen > 64)) {
    $('connectionDetail').textContent = '密码需留空（开放网络）或 8–64 字节。';
    return;
  }
  try {
    await postDevice('/device/wifi', { ssid, password });
    $('wifiPass').value = '';
    $('connectionDetail').textContent = '已写入，拔掉烧录线即可无线连接。';
  } catch (err) {
    $('connectionDetail').textContent = `写入失败：${err.message || err}`;
  }
});
$('newChat').addEventListener('click', () => {
  if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'chat_reset' }));
  if (pending) clearTimeout(pending.timeout);
  pending = null;
  $('messages').replaceChildren();
  $('chatApp').classList.remove('has-messages');
  $('composerStatus').textContent = '';
  historySize = 0;
  face.setEmotion('neutral').react('neutral', 0);
  speakingUntil = 0;
  syncConnection();
  input.focus();
});

function animate(now) {
  face.setSpeakingLevel(now < speakingUntil ? .2 + Math.abs(Math.sin(now / 82)) * .65 : 0);
  face.render(now);
  frame = requestAnimationFrame(animate);
}
document.addEventListener('visibilitychange', () => {
  cancelAnimationFrame(frame);
  syncConnection();
  if (!document.hidden) frame = requestAnimationFrame(animate);
});
window.addEventListener('pagehide', () => {
  stopped = true;
  clearTimeout(reconnectTimer);
  clearInterval(pingTimer);
  clearInterval(healthTimer);
  clearInterval(deviceFrameTimer);
  clearTimeout(pending?.timeout);
  clearTimeout(noticeTimer);
  clearInterval(watchdog);
  cancelAnimationFrame(frame);
  joystick.destroy();
  robot.destroy();
  ws?.close();
});
window.__stackchanChat = {
  face,
  getRobotState: () => robot.getDebugState(),
  getState: () => ({
    ready, role, deviceConnected: deviceReady(),
    simulator: health?.device_kind === 'simulator', pending: Boolean(pending), historySize,
    manualCount, controlsLocked: !canPreview(), pose: { ...pose }, view
  }),
};
showView(view);
connect();
watchdog = setInterval(syncConnection, 200);
frame = requestAnimationFrame(animate);
