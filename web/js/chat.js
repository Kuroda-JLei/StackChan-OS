import { StackChanFace, POSES } from './pet_renderer.js?v=20261206';
import { Robot3DStage } from './robot_3d.js?v=20261206';
import { VirtualJoystick } from './joystick.js';
import { CENTER_POSE, DEFAULT_LIMITS, clampSafePose } from './protocol.js';

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const face = new StackChanFace($('petCanvas'));
face.setStrokeScale(1.7); // #petCanvas 仅作 3D 贴图（display:none）：3D 屏最小仅 ~120px 宽，细笔画整体加粗防降采样吞没
const POKE_EMOTIONS = ['happy', 'surprised', 'dizzy', 'thinking'];
let pokeIndex = 0;
const robot = new Robot3DStage($('robotCanvas'), {
  screenCanvas: $('petCanvas'),
  onPoke: () => {
    const emotion = POKE_EMOTIONS[pokeIndex++ % POKE_EMOTIONS.length];
    face.react(emotion, 1800);
  },
  // P4d 滚轮凑近：害羞脸红+开心/好奇交替（1.6s 心跳续期），拉远恢复
  onProximity: (near) => {
    if (near) {
      face.react(Math.random() < 0.5 ? 'happy' : 'surprised', 2400);
      face.setBlush(0.75);
      face.setHearts(true);
    } else {
      face.setBlush(0);
      face.setHearts(false);
    }
  },
  // P4d 拖拽视角：眼神追镜头（1.5s 窗口内设备 state 的 gaze 回报让位）
  onGaze: (x, y) => {
    dragGazeUntil = performance.now() + 1500;
    face.setGazeBias(x, y);
  },
  onDragStart: () => {
    face.react(Math.random() < 0.5 ? 'surprised' : 'thinking', 900);
  },
});

// Subtle periodic curious micro-expression in idle chat view
setInterval(() => {
  if (view === 'chat' && !pending && !exprLocked && !document.hidden) {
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
let motionCount = 0;
// 接管只发一次：observer 拖摇杆是 40Hz 的帧流，每帧都发 controller_takeover 会被后端
// 逐帧拒绝并回 hello（前端又跑 syncConnection + recenter），整个拖拽过程提示闪烁、
// cmd 全部被 E_NOT_CONTROLLER 拒收（独立复验 2026-12-07 中-3）。等 hello 把 role 刷成
// controller 后，下一帧自然走 canMove() 正常下发。
let takeoverPending = false;
// W6: 用户刚操作过摇杆的 1 秒窗口内，设备 state 回读不覆盖本地 pose 与模型。
let lastManualAt = 0;
const MANUAL_HOLD_MS = 1500;   // 与 joystick.holdMs 对齐：旋钮与 3D 同一时刻交回设备同步
let noticeTimer = 0;
let presetTimers = [];
const voiceName = 'zh-CN-XiaoxiaoNeural';
const voiceLabel = '晓晓';
let voiceVolume = Number(localStorage.getItem('stackchan-voice-vol') ?? 0.8);
// R11：回复语音总开关（默认开）。关 = 不播放、也不发起 /voice/tts 合成（yinpin 不新增）。
let voiceEnabled = localStorage.getItem('stackchan-voice-enabled') !== '0';
let activeAudio = null;
let fillerTimer = 0;      // 首包等待 >280ms 时先播一句语气垫词，消灭死寂
let fillerAudio = null;
let watchdog = 0;
let view = params.get('view') === 'control' || params.has('console')
  ? 'control'
  : params.get('view') === 'vision' ? 'vision'
  : params.get('view') === 'expressions' ? 'expressions' : 'chat';
let activeExpr = 'neutral';
// W8 表情手动锁：用户在操控页/表情库显式选表情后锁定，后台 7.5s 微表情定时器与
// 设备 state 周期帧都不得抢回；「恢复预设」或聊天回复才解除。
let exprLocked = false;
let facePoseSyncTimer = 0;   // P3：face_pose 滑块同步防抖
let dragGazeUntil = 0;   // P4d：拖拽 3D 视角期间设备 state 的 gaze 回报让位窗口
let deviceEmotion = 'neutral';   // 最近一次 state 帧回报的设备表情
let fwTrackingOn = false;
let deviceCaps = [];
let deviceFrameTimer = 0;
let deviceFrameFailures = 0;
let deviceFrameInflight = false;
let deviceFrameShown = false;
let deviceLinkKind = '';     // P5：当前设备链路（serial/tcp），来自 /camera/state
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

// 2026-12-07（猎手A 普查）：表情库页/聊天页也要能把表情、灯效、音量同步到真机。
// canMove() 里的 view === 'control' 只适用于摇杆与动作预设；用它门禁 face_pose /
// emotion / rgb / volume 会让表情库页整条链路恒假（view==='expressions' 时永远发不出帧）。
function deviceSendBlockReason() {
  if (pending) return '正在完成回复，这次没有下发。';
  if (!deviceReady()) return '设备没连上，这里只做本地预览。';
  if (role !== 'controller') return '设备由另一个窗口控制，这次没有下发。';
  if (ws?.readyState !== WebSocket.OPEN) return '聊天服务还没连上，这次没有下发。';
  return '';
}

function canSendToDevice() {
  return deviceSendBlockReason() === '';
}

// The joystick should feel alive even before a device is connected: dragging
// previews the pose locally, and commands only go out once a controller link
// exists.
function canPreview() {
  return view === 'control' && !document.hidden;
}

function showView(next, push = false) {
  if (view === 'chat' && next !== 'chat') chatScroll = scrollY;
  // 离开/进入视觉页的摄像头轮询由结尾 syncConnection() -> syncDeviceFrames() 统一驱动。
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
    robot.setLedColor('#f8fafc');
    robot.resetOrbit();
    // W7: 切视图不再强制回中——旋钮/模型跟随设备当前姿态（state 流持续刷新），
    // 回正只由用户显式触发（Home 键/「回正」指令），避免一进操控页舵机被猛拽。
    robot.setPose(pose.yaw, pose.pitch);
    joystick.recenter(pose.yaw, pose.pitch);
    if (view === 'expressions') { syncExprSliders(activeExpr); syncExprModeHint(); }
  } else {
    robot.setLedColor('#f8fafc');
  }
  syncConnection();
  window.scrollTo(0, view === 'chat' ? chatScroll : 0);
}

function showNotice(text) {
  clearTimeout(noticeTimer);
  $('controlNotice').textContent = text;
  // 操控页的提示条嵌在操控面板里，聊天/表情库/视觉页看不到（2026-12-07 普查：表情库页的
  // face_pose 被门禁挡掉、observer 被拒收时页面零提示）。非操控页改用 body 下的浮动提示条。
  const floating = $('floatingNotice');
  if (floating) {
    floating.textContent = view === 'control' ? '' : text;
    floating.classList.toggle('is-shown', view !== 'control' && Boolean(text));
  }
  noticeTimer = setTimeout(() => {
    $('controlNotice').textContent = '';
    if (floating) { floating.textContent = ''; floating.classList.remove('is-shown'); }
  }, 2800);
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
  // W9b: 显式回正通知固件解除手动保持态；普通定位保持「指哪停哪」。
  // 计数只在真发帧时涨：离线/观察者/回复中一帧都不发，manualCount 必须保持不变。
  const makeFrame = () => {
    const frame = { type: 'cmd', id: `manual-${++manualCount}`, ...safe };
    if (recenter) frame.center = true;
    return frame;
  };
  if (canMove() && ws?.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(makeFrame()));
    return;
  }
  // 静默降级必须出声（2026-12-07 实测）：observer / 设备离线 / 回复中原来只改本地 3D，
  // 一帧都不发、页面零提示，用户会误判成硬件坏了。
  if (!pending && role === 'observer' && deviceReady() && ws?.readyState === WebSocket.OPEN) {
    // 契约 §4：先接管再发；另一个窗口正在拖摇杆时后端会拒绝并回 observer。
    // 接管与 cmd 不再成对灌：接管被拒时 cmd 必然被 E_NOT_CONTROLLER 拒收，而提示会
    // 说成「设备暂时不能完成这个动作」——真实原因是另一个窗口正在控制。
    if (!takeoverPending) {
      takeoverPending = true;
      ws.send(JSON.stringify({ type: 'controller_takeover' }));
    }
    showNotice('正在接管控制权；接管成功后摇杆才会下发。');
    return;
  }
  showNotice(pending ? '正在完成回复，这次没有下发。'
    : !deviceReady() ? '设备没连上，这里只做本地预览。'
      : '当前设备由另一个窗口控制，这次没有下发。');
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
  // 角色/连接状态只走 connectionDetail：index.html 没有 statusPill / statusText，
  // 原来那段是恒假的死代码（2026-12-07 普查清掉）。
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

function startReplyEarly(message) {
  if (!pending || pending.id !== message.id || pending.early) return;
  stopFiller();
  pending.early = true;
  pending.spokenText = message.text;
  const { content } = pending;
  content.textContent = message.text;
  $('composerStatus').textContent = '';
  // 抢跑帧可能还没带 emotion（模型没按键序吐）：保持当前表情，别把脸打回 neutral。
  const emotion = message.emotion || face.emotion || 'neutral';
  face.setEmotion(emotion);
  speakingUntil = performance.now() + estimateSpeechMs(message.text);
  if (voiceEnabled && voiceVolume > 0) playReplyTts(message.text, emotion);
  scrollToLatest();
}

function finishReply(result) {
  if (!pending || result.id !== pending.id) return;
  stopFiller();
  clearTimeout(pending.timeout);
  const { article, content } = pending;
  const alreadySpoken = pending.early === true;   // replying 帧已经开过口，别播第二遍
  const spokenText = pending.spokenText || '';   // pending 稍后会置空，先取出来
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
  $('composerStatus').textContent = '';
  if (result.source === 'fallback') {
    // 兜底必须可见：否则用户只看到重复的车轱辘话，分不清这句是模型说的还是超时顶上的。
    const note = '大模型这次没接上，先用本地话术顶一下。';
    $('composerStatus').textContent = note;
    setTimeout(() => { if ($('composerStatus').textContent === note) $('composerStatus').textContent = ''; }, 4000);
  }
  pending = null;
  exprLocked = false;   // 聊天回复是新一轮显式情绪事件，解除手动锁（同 touch/imu 语义）
  syncExprModeHint();
  face.setEmotion(result.emotion || 'neutral');
  if (typeof result.rgb === 'number') {
    const rgbPalette = ['#1e293b', '#93c5fd', '#fcd34d', '#6ee7b7', '#fb7156', '#f8fafc'];
    robot.setLedColor(rgbPalette[result.rgb] || '#f8fafc');
  }
  // 3D 演绎：设备在线时姿态由 20Hz state 流跟随（真机/模拟器同一条轨迹），本地不再叠加
  // 预览——否则 scan 这类动作会变成「设备摆一次 + 本地再摆一次」，幅度翻倍、与真机不同步。
  // 只有设备没连上（offline）才按注册表同一份步表在 3D 上做屏幕演示。
  const steps = Array.isArray(result.action_steps) && result.action_steps.length
    ? result.action_steps : (result.action ? [result.action] : []);
  if (result.action_status === 'offline' && steps.length) {
    // 注册表可能还在路上（刚连上就发问）：等它到了再排程——否则时长全是 0，多步会挤在同一
    // tick 里互相覆盖，只看得到最后一个动作；取不到就明说，不让回执白写「屏幕演示」。
    loadActionRegistry().then((registry) => {
      if (!registry) {
        const note = '动作表没取到，屏幕演示跳过。';
        $('composerStatus').textContent = note;
        setTimeout(() => { if ($('composerStatus').textContent === note) $('composerStatus').textContent = ''; }, 4000);
        return;
      }
      clearPresets();
      let delay = 0;
      for (const step of steps) {
        const run = () => replayActionOnStage(step);
        if (delay === 0) run();
        else presetTimers.push(setTimeout(run, delay));
        delay += replayDuration(step);
      }
    });
  }
  if (result.type !== 'chat_error' && alreadySpoken) {
    // SDD 4-1 阶段 A：首句已抢跑开过口，这里只补播剩余部分，排在当前音频之后不打断。
    queueReplyTts(remainderOf(result.text, spokenText), result.emotion || 'neutral');
  } else if (result.type !== 'chat_error') {
    // 口型：语音开启时由 playReplyTts 逐句刷新；语音关闭时按字数估算（见 estimateSpeechMs）。
    // 网页保留回复情绪 + 口型包络，不再切到独立的 speaking 脸（渲染器支持任意情绪叠加开合）。
    speakingUntil = performance.now() + estimateSpeechMs(result.text);
    if (voiceEnabled && voiceVolume > 0 && result.text) {
      playReplyTts(result.text, result.emotion || 'neutral');
    }
  }
  syncConnection();
  scrollToLatest();
}

// 设备主动冒泡（摸头/摇晃/拿起）：后端广播 chat_result{proactive:true, id:'sensor-N'}，
// 没有对应的 pending 回合，finishReply 会直接丢弃——这里独立渲染成一条助手消息。
function renderProactive(result) {
  if (!result || typeof result.text !== 'string' || !result.text) return;
  $('chatApp').classList.add('has-messages');
  const { content } = assistantMessage();
  content.textContent = result.text;
  historySize++;
  const emotion = result.emotion || 'neutral';
  face.setEmotion(emotion);
  speakingUntil = performance.now() + estimateSpeechMs(result.text);
  if (voiceEnabled && voiceVolume > 0) playReplyTts(result.text, emotion);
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
    loadActionRegistry();   // 回复里的屏幕演示要用步表，连接一建立就先取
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
      takeoverPending = false;   // 角色已刷新：接管成功或被拒，下一轮都允许再试
      deviceCaps = Array.isArray(message.caps) ? message.caps : [];
      deviceFrameFailures = 0;
      deviceLimits = { ...DEFAULT_LIMITS, ...message.limits };
      limits = deviceLimits;
      joystick.setLimits(limits);
      syncConnection();
      if (view === 'control' && canPreview()) {
        // W7: hello 不再强制回中下发；旋钮交回设备同步，姿态跟随 20Hz state 流。
        robot.setPose(pose.yaw, pose.pitch);
        joystick.recenter(pose.yaw, pose.pitch);
      }
    } else if (message.type === 'state') {
      if (!Number.isFinite(message.yaw) || !Number.isFinite(message.pitch)) return;
      lastState = Date.now();
      limits = message.battery < 15 ? {
        ...deviceLimits,
        yaw: [Math.max(-45, deviceLimits.yaw?.[0] ?? -128), Math.min(45, deviceLimits.yaw?.[1] ?? 128)],
        pitch: [Math.max(20, deviceLimits.pitch?.[0] ?? 3), Math.min(65, deviceLimits.pitch?.[1] ?? 65)],
      } : deviceLimits;
      // 运行时行程优先：真机 hello 承诺 3..68，实际机械下沿约 44、上沿 63。
      // 摇杆若按承诺值映射，下半程 41° 是永远到不了的空行程，手感上就是「拖了不动」。
      const lo = Number.isFinite(message.pitch_lo) ? message.pitch_lo : null;
      const hi = Number.isFinite(message.pitch_hi) ? message.pitch_hi : null;
      if (lo !== null && hi !== null && lo < hi) {
        limits = { ...limits, pitch: [Math.max(limits.pitch[0], lo), Math.min(limits.pitch[1], hi)] };
      }
      joystick.setLimits(limits);
      // W6: 摇杆自己会让路（用户持有或 1 秒窗口内不回写）；模型与 pose 在窗口内
      // 继续跟随用户指令的 target，不被设备回读反复拽动。
      joystick.syncFromDevice(message.yaw, message.pitch);
      // P4c：屏幕眼神跟随头向（与固件 gaze_x/gaze_y 同映射）。
      // P4d：拖拽 3D 视角的 1.5s 窗口内由 onGaze 驱动，设备回报让位。
      if (performance.now() >= dragGazeUntil) {
        face.setGazeBias(
          Math.max(-1, Math.min(1, message.yaw / 60)),
          Math.max(-1, Math.min(1, (45 - message.pitch) / 42)),
        );
      }
      // 按住不动期间（isDragging）同样不让回读覆盖：模型继续跟随指令 target。
      if (!joystick.isDragging && performance.now() - lastManualAt >= MANUAL_HOLD_MS) {
        pose = { yaw: message.yaw, pitch: message.pitch };
        robot.setPose(pose.yaw, pose.pitch);
        updatePoseReadout(pose.yaw, pose.pitch);
      }
      fwTrackingOn = message.motion === 'face';
      syncFwTrackBtn();
      syncDeviceStrip(message);
      settleMotionChips(message.motion);
      if (Number.isFinite(message.volume)) syncDeviceVolume(Math.round(message.volume));   // T3 设备音量回显
      if (message.rgb_mode) syncLedUi(message.rgb_mode, message.rgb_preset);               // W8 灯效三态回显
      // R1b：表情跟随全视图生效，只排除 expressions（表情库是手动调参区，周期帧会抢滑杆）。
      // W8：用户手动锁定表情后（操控页/表情库选择），state 帧不再抢回。
      if (message.emotion) deviceEmotion = message.emotion;
      // 说话期间网页保留回复情绪 + 口型包络（真机屏才用 speaking 脸），说完再交回设备表情同步。
      if (!exprLocked && view !== 'expressions' && !pending && message.emotion && performance.now() >= speakingUntil) face.setEmotion(message.emotion);
      syncConnection();
    } else if (message.type === 'chat_status' && pending?.id === message.id) {
      if (message.phase === 'replying' && typeof message.text === 'string' && message.text) {
        startReplyEarly(message);   // SDD §五-4：先出口再动，文字与语音不等舵机走完
        return;
      }
      $('composerStatus').textContent = message.phase === 'moving' ? '正在等待设备回报' : '正在想怎么回答你';
      if (message.phase === 'thinking') face.setEmotion('thinking');   // moving 阶段不该把脸打回 thinking
    } else if (message.type === 'chat_result' || message.type === 'chat_error') {
      if (message.proactive === true && (!pending || pending.id !== message.id)) {
        renderProactive(message);   // 设备主动冒泡（摸头/摇晃/拿起）：没有 pending 回合，独立渲染
        return;
      }
      finishReply(message);
    } else if (message.type === 'zero_cal_ack') {
      showNotice(message.state === 'factory' ? '已恢复出厂舵机零点。' : '舵机零点已保存：以此刻为正前方平视。');
    } else if (message.type === 'error') {
      // 失败回执一律要说人话（PROTOCOL.md「不得静默忽略」）。带 id 的按发起帧归因，无 id 的
      // （设备侧对 motion/emotion/rgb/face_pose 的拒收）按错误码归因。2026-12-07 普查：原来
      // 无 id 分支固定说「需要主控权限才能校准舵机零点」，把「动作被另一个窗口抢走」说成了
      // 「校零失败」——而网页根本没有 zero_cal 发送点。
      const id = String(message.id ?? '');
      if (id.startsWith('motion-chip-')) failMotionChip(id);
      const text = message.code === 'E_NOT_CONTROLLER' ? '设备由另一个窗口控制，这次没有下发。'
        : message.code === 'E_BAD_STATE' ? '设备还在播上一个动作，等它做完再试。'
          : message.code === 'E_UNKNOWN_TYPE' ? '设备不认这个指令，固件版本可能不匹配。'
            : message.code === 'E_NOT_READY' ? '设备链路还没就绪，这次没有下发。'
              : message.code === 'E_TAKEOVER_DENIED' ? '设备正被另一个窗口使用，这一轮只在网页上演出。'
                : '设备暂时不能完成这个动作。';
      if (id.startsWith('manual-') || id.startsWith('motion-')) showNotice(text);
      // 设备没连上时的无 id E_NOT_READY 不提示：后端对每 0.5s 的 ping 也会回，
      // 提示会被它盖掉真正的原因（SDD §二-1-3）。
      else if (!message.id && deviceReady()) showNotice(text);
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
  // 契约 §4：多开窗口时后开的页面永久是 observer，表情帧与动作帧都发不出去。
  // 发言即接管；另一个窗口正在拖摇杆时后端会拒绝并回真实角色。
  if (role !== 'controller') ws.send(JSON.stringify({ type: 'controller_takeover' }));
  if (speechChainActive) reportFeedback('barge_in');   // 她还在播报你就开口 = 一次打断
  ws.send(JSON.stringify({ type: 'chat', id, text: message }));
  // 复杂问题首包常要 1~3s：280ms 还没出字就先来一句「唔…」/「让我看看…」。
  stopFiller();
  if (voiceEnabled && voiceVolume > 0) fillerTimer = setTimeout(playFiller, 280);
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

function syncExprModeHint() {
  const hint = $('exprModeHint');
  if (hint) hint.textContent = exprLocked ? '手动锁定中' : '跟随设备';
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
  // P3：滑块调试结果同步真机屏（face_pose 姿态覆盖，250ms 防抖；emotion 事件会清除覆盖）
  clearTimeout(facePoseSyncTimer);
  facePoseSyncTimer = setTimeout(() => {
    if (view !== 'expressions') return;
    const blocked = deviceSendBlockReason();
    if (blocked) { showNotice(`真机屏没有同步：${blocked}`); return; }
    const p = face.getPose();
    ws.send(JSON.stringify({ type: 'face_pose', params: p.map((n) => Math.round(n * 100) / 100) }));
  }, 250);
}

for (const btn of document.querySelectorAll('#exprPresets .action-chip')) {
  btn.addEventListener('click', () => {
    activeExpr = btn.dataset.expr || 'neutral';
    exprLocked = true;
    face.setEyeSpan(64).setEmotion(activeExpr);
    syncExprSliders(activeExpr);
    syncExprModeHint();
    for (const item of document.querySelectorAll('#exprPresets .action-chip')) {
      item.classList.toggle('is-active', item === btn);
    }
    // W8：选中的表情同步真机屏幕（hold_ms:0 持久锁定，不被超时冲回）
    const blocked = deviceSendBlockReason();
    if (blocked) showNotice(`真机屏没有同步：${blocked}`);
    else ws.send(JSON.stringify({ type: 'emotion', name: activeExpr, hold_ms: 0 }));
  });
}

for (const id of ['slRx', 'slRy', 'slSpan', 'slMouthW', 'slCurve', 'slOpen']) {
  $(id)?.addEventListener('input', applyExprSliders);
}

$('openExprBtn')?.addEventListener('click', () => showView('expressions', true));
$('exprBlinkBtn')?.addEventListener('click', () => face.blinkNow());
$('exprResetBtn')?.addEventListener('click', () => {
  // 恢复默认：清手动锁 + 参数回预设 + 表情回设备当前联动态，并拉一次 state 对齐
  exprLocked = false;
  clearTimeout(facePoseSyncTimer);
  activeExpr = deviceEmotion in POSES ? deviceEmotion : 'neutral';
  face.setEyeSpan(64).setEmotion(activeExpr);
  syncExprSliders(activeExpr);
  syncExprModeHint();
  for (const item of document.querySelectorAll('#exprPresets .action-chip')) {
    item.classList.toggle('is-active', item.dataset.expr === activeExpr);
  }
  const blocked = deviceSendBlockReason();
  if (blocked) showNotice(`真机屏的姿态覆盖没清掉：${blocked}`);
  if (ws?.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'face_pose' }));   // 清除真机屏姿态覆盖
    ws.send(JSON.stringify({ type: 'state_req' }));
  }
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

const DEVICE_FRAME_BACKOFF = [600, 1200, 2400, 5000];   // SDD-03 退避阶梯（上限 5s）

// 链路相关的等待文案：tcp 等首帧；serial 明确说「不推视频」并指路配网。
function deviceFrameGuidance() {
  return deviceLinkKind === 'serial'
    ? '当前是 USB 串口链路，固件不推视频：点「一键配网切无线」改用 Wi-Fi'
    : '等待固件上传摄像头画面（需 Wi-Fi TCP 链路）';
}

// SDD §9：「跟踪中」徽标只跟新鲜 device 帧走；有跟踪但链路是串口时露出配网入口。
function syncFwTrackBadge(fresh) {
  const badge = $('fwTrackBadge');
  if (badge) badge.hidden = !(fwTrackingOn && fresh);
  const hint = $('fwWifiHint');
  if (hint) hint.hidden = !(fwTrackingOn && !fresh && deviceLinkKind === 'serial');
}

function nextDeviceFrameDelay() {
  return DEVICE_FRAME_BACKOFF[Math.min(deviceFrameFailures, DEVICE_FRAME_BACKOFF.length - 1)];
}

// SDD §9 防刷屏：先查 /camera/state，fresh=false 时只退避、绝不请求 /camera/frame
// （旧实现每 600ms 直取帧，404 刷屏）。url 是 ws://，fetch 必须换算成 http(s)。
async function pollDeviceFrame() {
  // 注意：请求飞行期间不动 deviceFrameTimer（它保存已触发的 id），否则 200ms 的
  // watchdog 会以为没有排期而叠加第二条定时器。
  if (deviceFrameInflight) return;
  if (view !== 'vision' || !deviceCameraAvailable()) {
    deviceFrameTimer = 0;
    return;
  }
  deviceFrameInflight = true;
  try {
    let state = null;
    try {
      const resp = await fetch(backendUrl('/camera/state'), {
        cache: 'no-store',
        signal: AbortSignal.timeout(2000),
      });
      if (resp.ok) state = await resp.json();
    } catch { state = null; }
    if (view !== 'vision' || !deviceCameraAvailable()) return;
    if (state?.link?.kind) deviceLinkKind = state.link.kind;
    const fresh = Boolean(state?.sources?.device?.fresh);
    if (!fresh) {
      deviceFrameFailures += 1;
      if ($('fwCamStatus') && !deviceFrameShown) $('fwCamStatus').textContent = deviceFrameGuidance();
      syncFwTrackBadge(false);
      return;
    }
    const imgEl = $('fwCamImg');
    await new Promise((resolve) => {
      const probe = new Image();
      probe.onload = () => {
        deviceFrameFailures = 0;
        if (imgEl) {
          imgEl.src = probe.src;
          imgEl.hidden = false;
        }
        deviceFrameShown = true;
        if ($('fwCamEmpty')) $('fwCamEmpty').hidden = true;
        syncFwTrackBadge(true);
        resolve();
      };
      probe.onerror = () => {
        deviceFrameFailures += 1;
        if ($('fwCamStatus')) $('fwCamStatus').textContent = deviceFrameGuidance();
        resolve();
      };
      probe.src = deviceFrameUrl();
    });
  } finally {
    deviceFrameInflight = false;
    if (view === 'vision' && deviceCameraAvailable()) {
      deviceFrameTimer = setTimeout(pollDeviceFrame, nextDeviceFrameDelay());
    } else {
      deviceFrameTimer = 0;
    }
  }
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
  const active = view === 'vision' && deviceCameraAvailable();
  if (active && !deviceFrameTimer) {
    // 自动节奏由 pollDeviceFrame 的退避链自己续（setTimeout，不是固定 setInterval）
    deviceFrameTimer = setTimeout(pollDeviceFrame, 600);
  } else if (!active && deviceFrameTimer) {
    clearTimeout(deviceFrameTimer);
    deviceFrameTimer = 0;
  }
  if (!active) {
    clearDeviceFrame();
    syncFwTrackBadge(false);
  }
  if (view === 'vision' && !deviceFrameShown && $('fwCamStatus')) {
    $('fwCamStatus').textContent = !deviceReady()
      ? '固件摄像头未连接'
      : !deviceCaps.includes('camera')
        ? '当前设备不支持摄像头'
        : deviceFrameGuidance();
    if ($('fwCamEmpty')) $('fwCamEmpty').hidden = false;
  }
}

// SDD §9 联动：开关落地后查一次 /camera/state，决定「跟踪中」徽标与链路引导。
async function syncFwTrackState() {
  let state = null;
  try {
    const resp = await fetch(backendUrl('/camera/state'), {
      cache: 'no-store',
      signal: AbortSignal.timeout(2000),
    });
    if (resp.ok) state = await resp.json();
  } catch { state = null; }
  if (state?.link?.kind) deviceLinkKind = state.link.kind;
  const fresh = Boolean(state?.sources?.device?.fresh);
  syncFwTrackBadge(fresh);
  if (!fresh && $('fwCamStatus')) $('fwCamStatus').textContent = deviceFrameGuidance();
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
      await syncFwTrackState();
    } else if ($('fwCamStatus')) {
      $('fwCamStatus').textContent = '设备未就绪，无法切换固件手部跟踪';
    }
  } catch {
    if ($('fwCamStatus')) $('fwCamStatus').textContent = '切换固件手部跟踪失败';
  } finally {
    btn.disabled = false;
  }
});

// 串口链路不推视频：复用既有「无线配网」面板（details#wifiPanel），不新造配网流程。
$('fwWifiHint')?.addEventListener('click', () => {
  const dialog = $('connectionDialog');
  if (dialog && !dialog.open) dialog.showModal();
  const panel = $('wifiPanel');
  if (panel) panel.open = true;
  refreshDeviceScan();
});

let actionRegistry = null;
let actionRegistryLoading = null;

/** N75：动作注册表（protocol/actions.v1.json 唯一真源）——连接建立即预取，面板与回复演示共用。 */
function loadActionRegistry() {
  if (actionRegistry) return Promise.resolve(actionRegistry);
  if (!actionRegistryLoading) {
    actionRegistryLoading = (async () => {
      try {
        const res = await fetch(backendUrl('/actions'));   // url 是 ws://，backendUrl 换算成 http(s)
        if (res.ok) actionRegistry = (await res.json()).registry || null;
      } catch {
        actionRegistry = null;
      } finally {
        actionRegistryLoading = null;   // 失败不留死锁，下次调用可重试
      }
      return actionRegistry;
    })();
  }
  return actionRegistryLoading;
}

/** N75：预设名 -> 注册表 canonical 动作名（前端不存第二份映射表）。 */
async function presetCommand(preset) {
  const registry = await loadActionRegistry();
  return registry?.naming_map?.frontend_presets?.[preset] || null;
}

/** 注册表动作时长（ms）：gesture / look / nudge 都带 duration_ms + settle_ms。 */
function replayDuration(action) {
  const def = actionRegistry?.actions?.find((a) => a.name === String(action).split(':')[0]);
  return (def?.duration_ms || 0) + (def?.settle_ms || 0);
}

/** 无设备反馈时的 3D 屏幕演示：按注册表回放同一份步表 / 方向目标 / 微调偏移（与固件同源）。
 *  返回动作时长（ms），供多步动作串行排程。 */
function replayActionOnStage(action) {
  const registry = actionRegistry;
  if (!registry || !action) return 0;
  const [name, arg, degree] = String(action).split(':');
  const dir = registry.directions?.[arg];
  if (name === 'look' || name === 'nudge') {
    if (!dir) return 0;
    const step = registry.degrees?.[degree] ?? 20;
    const yaw = name === 'look' ? (dir.yaw ?? pose.yaw) : pose.yaw + (dir.nudge?.[0] ?? 0) * step;
    const pitch = name === 'look' ? (dir.pitch ?? pose.pitch) : pose.pitch + (dir.nudge?.[1] ?? 0) * step;
    const safe = clampSafePose(yaw, pitch, limits);
    pose = { ...safe };
    robot.setPose(safe.yaw, safe.pitch);
    updatePoseReadout(safe.yaw, safe.pitch);
    return replayDuration(action);
  }
  const def = registry.actions?.find((a) => a.name === name);
  const absolute = def?.space === 'absolute';
  if (!def?.steps?.length || !robot.playSteps(def.steps, { absolute })) return 0;
  if (absolute) {
    // 固件 absolute 动作结束后停在末帧：本地 pose 同步跟到末步，后续 look/nudge 的「保持当前轴」才对。
    const last = def.steps[def.steps.length - 1];
    const safe = clampSafePose(last[0], last[1], limits);
    pose = { ...safe };
    updatePoseReadout(safe.yaw, safe.pitch);
  }
  return replayDuration(action);
}

function clearPresets() {
  for (const timer of presetTimers) clearTimeout(timer);
  presetTimers = [];
}

// 预设只保留「表情时间线」（[延迟 ms, 表情名]）：舵机关键帧在注册表 actions.v1.json，
// 由固件 motion 原语执行，网页不再存第二份逐帧位姿表（N75 四通路同源）。
const PRESETS = {
  nod: [[0, 'happy']],
  shake: [[0, 'thinking']],
  greet: [[0, 'happy']],
  scan: [[0, 'thinking'], [950, 'neutral']],
};

// W6 P1：灯色除本地预览外，按 PROTOCOL 发 rgb 帧（preset 0..5）。
const LED_PRESETS = [
  { preset: 1, name: '静谧冰蓝', color: '#8EC5FC' },
  { preset: 2, name: '暖阳琥珀', color: '#F6B97A' },
  { preset: 3, name: '柔光薄荷绿', color: '#8EE0C2' },
  { preset: 4, name: '微醺落日粉', color: '#F4A9B8' },
  { preset: 5, name: '深夜月光微白', color: '#E8EEF5' },
];

// 灯效三态（PROTOCOL 2026-12-06）：跟随情绪 / 常亮(色板) / 关闭。
// 设备 state 回报 rgb_mode + rgb_preset 后同步抽屉 UI，三态互不抢。
function syncLedModeChips(mode) {
  $('ledFollowBtn')?.classList.toggle('is-active', mode === 'follow');
  $('ledOffBtn')?.classList.toggle('is-active', mode === 'off');
}

function syncLedUi(mode, preset) {
  if (mode !== 'follow' && mode !== 'manual' && mode !== 'off') return;
  syncLedModeChips(mode);
  const item = LED_PRESETS.find((p) => p.preset === preset);
  if (mode === 'follow') {
    if ($('ledName')) $('ledName').textContent = item ? `跟随情绪 · ${item.name}` : '跟随情绪';
    if ($('ledPreview')) $('ledPreview').style.background = item?.color || '#f8fafc';
  } else if (mode === 'off') {
    if ($('ledName')) $('ledName').textContent = '已关闭';
    if ($('ledPreview')) $('ledPreview').style.background = '#1e293b';
  } else if (item) {
    if ($('ledName')) $('ledName').textContent = item.name;
    if ($('ledPreview')) $('ledPreview').style.background = item.color;
  }
}

$('ledFollowBtn')?.addEventListener('click', () => {
  syncLedModeChips('follow');
  if ($('ledName')) $('ledName').textContent = '跟随情绪';
  const blocked = deviceSendBlockReason();
  if (blocked) showNotice(`真机灯没变：${blocked}`);
  else ws.send(JSON.stringify({ type: 'rgb', mode: 'follow' }));
});

$('ledOffBtn')?.addEventListener('click', () => {
  syncLedModeChips('off');
  if ($('ledName')) $('ledName').textContent = '已关闭';
  if ($('ledPreview')) $('ledPreview').style.background = '#1e293b';
  const blocked = deviceSendBlockReason();
  if (blocked) showNotice(`真机灯没变：${blocked}`);
  else ws.send(JSON.stringify({ type: 'rgb', preset: 0 }));
});

// 聊天页 3 个动作入口（SDD B2/B3）：点击 → pending → state.motion 变化或错误帧后恢复。
// 不用动作 ack：固件 motion 成功路径仍回 state 帧，前端以 motion 字段变化为准。
const pendingMotionChips = new Map();

function settleMotionChips(motion) {
  if (!motion || motion === 'idle' || motion === 'face') return;
  for (const [id, btn] of pendingMotionChips) {
    btn.removeAttribute('aria-busy');
    pendingMotionChips.delete(id);
  }
}

function failMotionChip(id) {
  const btn = pendingMotionChips.get(id);
  if (!btn) return;
  pendingMotionChips.delete(id);
  btn.removeAttribute('aria-busy');
  btn.classList.add('is-failed');
  setTimeout(() => btn.classList.remove('is-failed'), 1800);
}

function syncDeviceStrip(state) {
  const el = $('deviceStrip');
  if (!el) return;
  if (!ready) { el.textContent = ''; el.classList.remove('is-safe'); return; }
  const bits = [];
  if (!deviceReady()) {
    bits.push('设备未连接');
  } else {
    bits.push(state?.mode === 'safe' ? '安全模式（离线门禁）' : '在线');
    if (state?.shrunk) bits.push('限位收缩');
    if (Number.isFinite(state?.battery)) bits.push(`${Math.round(state.battery)}%${state?.charging ? ' 充电中' : ''}`);
    const m = state?.motion;
    if (m && m !== 'idle') bits.push({ gesture: '正在做动作', face: '头部跟随中', dance: '跳舞中', teach: '示教中', play: '回放中' }[m] || m);
  }
  el.textContent = bits.join(' · ');
  el.classList.toggle('is-safe', state?.mode === 'safe');
}

for (const btn of document.querySelectorAll('#chatActionChips .action-chip[data-motion]')) {
  btn.addEventListener('click', () => {
    const cmd = btn.dataset.motion;
    if (!canSendToDevice()) {
      showNotice(deviceSendBlockReason() || '设备没连上，这次只在网页上演示。');
      if (!deviceReady()) replayActionOnStage(cmd);
      return;
    }
    const id = `motion-chip-${++motionCount}`;
    pendingMotionChips.set(id, btn);
    btn.setAttribute('aria-busy', 'true');
    btn.classList.remove('is-failed');
    ws.send(JSON.stringify({ type: 'motion', cmd, id }));
    setTimeout(() => {
      if (!pendingMotionChips.has(id)) return;
      failMotionChip(id);
      showNotice('设备没有回报这个动作，可能还在忙上一个。');
    }, 2500);
  });
}

$('chatActionMore')?.addEventListener('click', () => showView('control', true));

for (const btn of document.querySelectorAll('.action-chip[data-preset]')) {
  btn.addEventListener('click', async () => {
    clearPresets();
    const preset = btn.dataset.preset;
    if ($('actionLabel')) $('actionLabel').textContent = btn.textContent;
    for (const item of document.querySelectorAll('.action-chip[data-preset]')) {
      item.classList.toggle('is-active', item === btn);
    }
    presetTimers.push(setTimeout(() => btn.classList.remove('is-active'), 950));
    const steps = PRESETS[preset] || [];
    // 表情层仍是展示动画（3D 预览 + 设备表情帧），与舵机动作表无关。
    for (const [delay, emo] of steps) {
      presetTimers.push(setTimeout(() => {
        face.setEmotion(emo);
        const blocked = deviceSendBlockReason();
        if (blocked) showNotice(`真机表情没变：${blocked}`);
        else ws.send(JSON.stringify({ type: 'emotion', name: emo }));
      }, delay));
    }
    // N75：舵机动作走注册表别名（单帧 motion 原语，固件侧关键帧为唯一真源），
    // 前端不再维护第二份逐帧位姿表；注册表不可用则不发指令（宁可不发，不发错名）。
    const cmd = await presetCommand(preset);
    if (cmd && canSendToDevice()) {
      // 设备在线：3D 跟随 20Hz state 流走真机轨迹，不再叠加本地预览。
      // 带 id：设备忙态回 E_BAD_STATE 时才能定向回到这次点击（否则只落无 id 帧，前端分不清
      // 是哪个动作被拒，2026-12-07 普查）。
      ws.send(JSON.stringify({ type: 'motion', cmd, id: `motion-${++motionCount}` }));
      return;
    }
    // 下发不了：必须说清原因（SDD-2026-12-07 §二-1-3），并按同一份步表做屏幕演示。
    if (!cmd) {
      showNotice('动作表没取到，这次没有下发。');
      return;
    }
    // 只有设备没连上才做屏幕演示：observer / 回复中时设备仍在推 state，叠加本地步表会变成双份动作。
    showNotice(deviceSendBlockReason() || '这次没有下发。');
    if (!deviceReady()) replayActionOnStage(cmd);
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

/** 真机屏联动帧（emotion）只在设备在线且本页是主控时下发：链路没连时后端会回无 id 的
 *  E_NOT_READY，页面会弹出给舵机校准用的「舵机总线无响应」误导提示。 */
function canSendEmotion() {
  return !exprLocked && view !== 'expressions' && deviceReady() && role === 'controller'
    && ws?.readyState === WebSocket.OPEN;
}

/** 语音关闭时的口型时长：按阅读速度约 5 字/秒估算，夹在 1.8–4.5s（SDD-2026-12-07 §二-5-2）。 */
function estimateSpeechMs(text) {
  const chars = String(text || '').replace(/\s+/g, '').length;
  return Math.round(Math.min(4500, Math.max(1800, chars * 200)));
}

let replySpeechGen = 0;
let speechChainActive = false;   // 链在跑（含句间空档）；activeAudio 句间会为 null，不能用它判空闲
let speechTail = null;           // {text, emotion}：等链播完再播的剩余部分，只留最新一条

function stopFiller() {
  clearTimeout(fillerTimer);
  fillerTimer = 0;
  if (fillerAudio) { fillerAudio.pause(); fillerAudio = null; }
}

/** 首包迟到时先播一句已预热的语气垫词；失败静默，绝不影响正文。 */
async function playFiller() {
  fillerTimer = 0;
  if (!pending || fillerAudio || speechChainActive) return;
  try {
    // 必须走后端主机：相对路径会落到静态网页服务上 404，垫词永远哑火。
    const res = await fetch(backendUrl('/voice/filler'), { cache: 'no-store' });
    if (!res.ok || !pending || speechChainActive) return;
    const url = URL.createObjectURL(await res.blob());
    const audio = new Audio(url);
    fillerAudio = audio;
    audio.volume = Math.max(0, Math.min(1, voiceVolume));
    const done = () => {
      URL.revokeObjectURL(url);
      if (fillerAudio === audio) fillerAudio = null;
    };
    audio.addEventListener('ended', done);
    audio.addEventListener('error', done);
    audio.play().catch(done);
  } catch { /* 垫词是加分项，等正文即可 */ }
}

function stopReplySpeech() {
  replySpeechGen += 1;
  speechChainActive = false;
  speechTail = null;
  if (activeAudio) { activeAudio.pause(); activeAudio = null; }
}

/** 相处学习埋点：只上报「关掉语音 / 打断播报」，后端据此给上一句打分；失败静默。 */
function reportFeedback(kind) {
  try {
    if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'feedback', kind }));
  } catch { /* 埋点是加分项，绝不打断交互 */ }
}

/** 已抢跑播过的前缀之外还剩什么；前缀对不上（后端归一化等）时整段重播，宁可重复也不漏内容。 */
function remainderOf(full, spoken) {
  const text = String(full || '');
  const head = String(spoken || '');
  if (!head) return text;
  return text.startsWith(head) ? text.slice(head.length).trim() : text;
}

function playReplyTts(text, emotion = 'neutral') {
  if (!text || !voiceEnabled || voiceVolume <= 0) return;
  let chunks = splitReplyText(text);
  if (!chunks.length) return;
  stopReplySpeech();
  const gen = replySpeechGen;
  speechChainActive = true;
  let emo = emotion;
  let idx = 0;
  const playNext = () => {
    if (gen !== replySpeechGen) return;
    if (idx >= chunks.length) {
      const tail = speechTail;      // 链尾排空排队内容（首句抢跑后的剩余部分）
      speechTail = null;
      if (!tail) { speechChainActive = false; return; }
      const tailChunks = splitReplyText(tail.text);
      if (!tailChunks.length) { speechChainActive = false; return; }
      chunks = tailChunks;
      emo = tail.emotion;
      idx = 0;
    }
    const audio = new Audio(ttsUrl(chunks[idx], emo));
    idx += 1;
    audio.preload = 'auto';
    audio.volume = Math.max(0, Math.min(1, voiceVolume));
    activeAudio = audio;
    audio.addEventListener('play', () => {
      if (gen !== replySpeechGen) return;   // FE-2：链已被停（新对话/关语音），旧音频不得再发情绪帧
      speakingUntil = performance.now() + 4500;
      // P3 情绪矩阵：TTS 播报期间真机屏联动 speaking（真机屏没有口型同步）；手动锁表情/调试页时不抢占。
      if (canSendEmotion()) {
        ws.send(JSON.stringify({ type: 'emotion', name: 'speaking', hold_ms: 4500 }));
      }
      if (idx < chunks.length) {  // 边播边取下一句（同 URL 走浏览器缓存）
        const warm = new Audio(ttsUrl(chunks[idx], emo));
        warm.preload = 'auto';
      }
    });
    let advanced = false;  // error 事件与 play().catch() 会双触发，一次性推进防跳句叠播
    const advance = () => { if (advanced) return; advanced = true; playNext(); };
    audio.addEventListener('ended', () => {
      if (gen !== replySpeechGen) return;   // FE-2：同上——停链后旧音频的 ended 不得再发 emotion
      const last = idx >= chunks.length && !speechTail;   // 还有排队内容时不算末句
      speakingUntil = last ? 0 : performance.now() + 500;   // 句间留 0.5s 口型，末句结束即停
      if (last && canSendEmotion()) {
        // 末句结束把真机屏从 speaking 拉回回复情绪——否则 hold_ms 会把回复表情压住最多 4.5s。
        ws.send(JSON.stringify({ type: 'emotion', name: emo }));
      }
      if (activeAudio === audio) activeAudio = null;
      advance();
    });
    audio.addEventListener('error', advance);
    audio.play().catch(advance);
  };
  playNext();
}

/** 排在当前语音链之后播（不打断首句）；链空闲时直接播。同一时刻只保留最新一条。 */
function queueReplyTts(text, emotion = 'neutral') {
  if (!text || !voiceEnabled || voiceVolume <= 0) return;
  if (!speechChainActive) { playReplyTts(text, emotion); return; }
  speechTail = { text, emotion };
}

function syncVoiceUi() {
  const pct = Math.round(voiceVolume * 100);
  if ($('voiceDrawerMeta')) $('voiceDrawerMeta').textContent = voiceEnabled ? `${voiceLabel} · ${pct}%` : `${voiceLabel} · 已静音`;
  if ($('voiceVolume')) $('voiceVolume').value = String(pct);
  if ($('voiceVolumeVal')) $('voiceVolumeVal').textContent = `${pct}%`;
  if ($('voiceEnabled')) $('voiceEnabled').checked = voiceEnabled;
  if ($('voiceEnabledVal')) $('voiceEnabledVal').textContent = voiceEnabled ? '开' : '关';
  const vt = $('voiceToggleBtn');
  if (vt) {
    vt.classList.toggle('is-muted', !voiceEnabled);
    vt.setAttribute('aria-label', voiceEnabled ? '静音回复语音' : '开启回复语音');
    vt.title = voiceEnabled ? `回复语音：开（${pct}%）` : '回复语音：已静音';
  }
}

// W8：聊天输入框旁的网页语音开关——只控制浏览器 TTS 播报（voiceEnabled），
// 与操控页抽屉里的设备硬件音量（PROTOCOL volume/config.mute）彻底分离。
$('voiceToggleBtn')?.addEventListener('click', () => {
  voiceEnabled = !voiceEnabled;
  localStorage.setItem('stackchan-voice-enabled', voiceEnabled ? '1' : '0');
  if (!voiceEnabled) { stopReplySpeech(); speakingUntil = 0; reportFeedback('mute'); }
  syncVoiceUi();
});

$('voiceVolume')?.addEventListener('input', (e) => {
  voiceVolume = Number(e.target.value) / 100;
  localStorage.setItem('stackchan-voice-vol', String(voiceVolume));
  if (activeAudio) activeAudio.volume = Math.max(0, Math.min(1, voiceVolume));
  // SDD §二-4-2：一条主音量同时管网页播报与机身喇叭，不再拆两条滑杆。
  queueDeviceVolume(Math.round(voiceVolume * 100));
  syncVoiceUi();
});

$('voiceEnabled')?.addEventListener('change', (e) => {
  voiceEnabled = !!e.target.checked;
  localStorage.setItem('stackchan-voice-enabled', voiceEnabled ? '1' : '0');
  if (!voiceEnabled) { stopReplySpeech(); speakingUntil = 0; reportFeedback('mute'); }
  syncVoiceUi();
});

// T3：机身音量（PROTOCOL volume 帧，0..100 绝对值，state.volume 回显）。
// SDD §二-4-2：操控页只留一条主音量，网页播报与机身喇叭同调。
let deviceVolume = 80;
let deviceVolFlushAt = 0;
let deviceVolTimer = null;

function sendDeviceVolume(v) {
  const blocked = deviceSendBlockReason();
  if (!blocked) {
    ws.send(JSON.stringify({ type: 'volume', value: v }));
    return;
  }
  // 这条滑杆同时管网页播报音量（已生效）与机身喇叭（没发出去）：不能静默。
  showNotice(`网页音量已改，机身喇叭没改：${blocked}`);
}

function syncDeviceVolume(v) {
  deviceVolume = v;   // 设备回显只更新内部值；主音量滑杆是唯一入口，不被回显拽走
}

// 拖动按 120ms 合并下发，固件侧再做 NVS 防抖。
function queueDeviceVolume(v) {
  const value = Math.max(0, Math.min(100, Math.round(Number(v) || 0)));
  deviceVolume = value;
  const now = performance.now();
  if (now >= deviceVolFlushAt) {
    deviceVolFlushAt = now + 120;
    sendDeviceVolume(value);
  } else if (!deviceVolTimer) {
    deviceVolTimer = setTimeout(() => {
      deviceVolTimer = null;
      deviceVolFlushAt = performance.now() + 120;
      sendDeviceVolume(deviceVolume);
    }, deviceVolFlushAt - now);
  }
}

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
  stopReplySpeech();   // FE-2：先掐掉上一轮回复的语音链，否则它会继续播，并在 ended 里再发一帧旧情绪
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
  clearTimeout(deviceFrameTimer);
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
