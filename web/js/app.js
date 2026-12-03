/**
 * StackChan-OS Minimal Consumer Console Controller
 *
 * Keeps the main viewport pure & calm while housing engineering monitoring
 * (1:1 Screen Mirror, Brightness Slider, Telemetry, WS Settings, Event Stream)
 * inside the slide-over 【后台监控】 drawer.
 */

import {
  ACTION_CAPSULES,
  CENTER_POSE,
  RGB_PRESETS,
  StackChanClient,
} from './protocol.js';
import { VirtualJoystick } from './joystick.js';
import { Robot3DStage } from './robot_3d.js';
import { StackChanScreenRenderer } from './screen_renderer.js';

const MAX_EVENTS = 100;
const CATEGORY_META = {
  touch: { label: '触控', cls: 'cat-touch' },
  imu: { label: 'IMU', cls: 'cat-imu' },
  servo: { label: '舵机', cls: 'cat-servo' },
  ai: { label: 'AI 响应', cls: 'cat-ai' },
  power: { label: '电源', cls: 'cat-power' },
};

// ---- Test Contract Hook (tests/README.md §P1 页面契约) ----
const testHook = {
  commands: [],
  fps: 60,
  getState: null,
};
window.__stackchanTest = testHook;

// ---- DOM References ----
const els = {
  connStatus: document.querySelector('[data-testid="conn-status"]'),
  connLabel: document.getElementById('connLabel'),
  connMeta: document.getElementById('connMeta'),
  batteryBadge: document.getElementById('headerBattery'),

  drawerOpenBtn: document.getElementById('drawerOpenBtn'),
  drawerCloseBtn: document.getElementById('drawerCloseBtn'),
  drawerBackdrop: document.getElementById('drawerBackdrop'),
  monitorDrawer: document.getElementById('monitorDrawer'),

  wsUrlInput: document.getElementById('wsUrlInput'),
  wsConnectBtn: document.getElementById('wsConnectBtn'),

  robotCanvas: document.getElementById('robot3dCanvas'),
  stageModePill: document.getElementById('stageModePill'),
  hudYaw: document.getElementById('hudYaw'),
  hudPitch: document.getElementById('hudPitch'),
  hudRole: document.getElementById('hudRole'),

  joystickPad: document.getElementById('joystick'),
  joystickKnob: document.getElementById('joystickKnob'),
  joystickLockBanner: document.getElementById('joystickLockBanner'),
  readoutYaw: document.getElementById('readoutYaw'),
  readoutPitch: document.getElementById('readoutPitch'),
  readoutRtt: document.getElementById('readoutRtt'),
  centerBtn: document.getElementById('centerBtn'),

  actionGrid: document.getElementById('actionGrid'),
  rgbPresetGrid: document.getElementById('rgbPresetGrid'),
  rgbPreviewDot: document.getElementById('rgbPreviewDot'),
  rgbActiveName: document.getElementById('rgbActiveName'),
  brightnessSlider: document.getElementById('brightnessSlider'),
  brightnessVal: document.getElementById('brightnessVal'),

  mirrorCanvas: document.getElementById('screenMirrorCanvas'),
  mirrorSourcePill: document.getElementById('mirrorSourcePill'),
  eventFilters: document.getElementById('eventFilters'),
  eventList: document.getElementById('eventList'),
  eventCount: document.getElementById('eventCount'),
  clearEventsBtn: document.getElementById('clearEventsBtn'),
};

// ---- Shared Application State ----
const appState = {
  yaw: CENTER_POSE.yaw,
  pitch: CENTER_POSE.pitch,
  battery: 87,
  charging: false,
  mode: 'online',
  online: true,
  expression: 'neutral',
  activeActionId: null,
  rgbPreset: RGB_PRESETS[0],
  brightness: 72,
  eventFilter: 'all',
  events: [],
  drawerOpen: false,
};

// ---- 1. Shared 320x240 Screen Renderer (syncs 3D Head OLED + Drawer Screen Mirror) ----
const screenRenderer = new StackChanScreenRenderer(els.mirrorCanvas);
screenRenderer.setState({
  expression: appState.expression,
  battery: appState.battery,
  online: true,
  yaw: appState.yaw,
  pitch: appState.pitch,
  accentHex: appState.rgbPreset.hex,
});

// ---- 2. Flagship GLB 3D Robot Stage ----
const robot3d = new Robot3DStage(els.robotCanvas, {
  screenCanvas: els.mirrorCanvas,
  modelUrl: './assets/stack_chan_model.glb',
  onFps(fps) {
    testHook.fps = Number(fps.toFixed(1));
  },
});

function screenTick(now) {
  screenRenderer.render(now);
  if (els.mirrorSourcePill) {
    const isRaster = screenRenderer.hasActiveExternalImage(now);
    els.mirrorSourcePill.textContent = isRaster ? '硬件帧流 1:1' : '矢量 1:1';
  }
  requestAnimationFrame(screenTick);
}
requestAnimationFrame(screenTick);

// ---- 3. Low-Latency Virtual Joystick (40Hz fixed cadence) ----
const joystick = new VirtualJoystick(els.joystickPad, els.joystickKnob, {
  cadenceHz: 40,
  onVisualPose(pose) {
    updateAngleReadouts(pose.yaw, pose.pitch);
    robot3d.setPose(pose.yaw, pose.pitch);
    screenRenderer.setState({ yaw: pose.yaw, pitch: pose.pitch });
  },
  onCommand(pose) {
    cancelActionSequence();
    const sent = client.sendServoCmd(pose.yaw, pose.pitch);
    if (sent) {
      testHook.commands.push({ t: sent.t, yaw: sent.yaw, pitch: sent.pitch });
      if (testHook.commands.length > 500) {
        testHook.commands.splice(0, testHook.commands.length - 500);
      }
    }
  },
});

// ---- 4. Protocol Client ----
const client = new StackChanClient({
  onConnectionChange(conn) {
    const isOffline = conn.status === 'offline';
    appState.online = !isOffline;

    els.connStatus.dataset.state = isOffline ? 'offline' : 'online';
    els.connStatus.dataset.transport = conn.transport;
    els.connStatus.classList.toggle('is-offline', isOffline);

    if (isOffline) {
      els.connLabel.textContent = '离线';
      els.connMeta.textContent = conn.lockReason || '连接已断开';
      els.readoutRtt.textContent = '—';
    } else if (conn.transport === 'sim') {
      els.connLabel.textContent = '在线';
      els.connMeta.textContent = '本地 3D 模拟';
      els.readoutRtt.textContent = '4 ms';
    } else {
      const rttStr = conn.rttMs !== null ? `${Math.round(conn.rttMs)} ms` : '—';
      els.connLabel.textContent = '在线';
      els.connMeta.textContent = `${rttStr} · ${conn.role === 'controller' ? '主控' : '观察者'}`;
      els.readoutRtt.textContent = rttStr;
    }

    els.hudRole.textContent = isOffline
      ? '已锁定'
      : conn.transport === 'sim'
        ? '本地模拟'
        : conn.role === 'controller'
          ? '主控'
          : '观察者';

    els.stageModePill.textContent = isOffline ? '离线保护' : appState.mode === 'safe' ? '安全保持' : '实时联动';
    els.stageModePill.classList.toggle('is-warn', isOffline || appState.mode === 'safe');

    joystick.setLimits(conn.limits);
    joystick.setLocked(conn.locked || isOffline, conn.lockReason);
    if (els.joystickLockBanner) {
      els.joystickLockBanner.hidden = !(conn.locked || isOffline);
      els.joystickLockBanner.textContent = isOffline ? '已断开 · 锁定' : (conn.lockReason || '已锁定');
    }

    screenRenderer.setState({
      online: !isOffline,
      mode: isOffline ? 'offline' : appState.mode,
    });
  },

  onState(state) {
    const yaw = Number(state.yaw);
    const pitch = Number(state.pitch);
    if (Number.isFinite(yaw) && Number.isFinite(pitch)) {
      appState.yaw = yaw;
      appState.pitch = pitch;

      if (!joystick.isDragging) {
        joystick.syncFromDevice(yaw, pitch);
        robot3d.setPose(yaw, pitch);
        updateAngleReadouts(yaw, pitch);
      }
      screenRenderer.setState({ yaw, pitch });
    }

    if (Number.isFinite(Number(state.battery))) {
      appState.battery = Math.max(0, Math.min(100, Math.round(Number(state.battery))));
      els.batteryBadge.textContent = `${appState.battery}%`;
      screenRenderer.setState({ battery: appState.battery, charging: Boolean(state.charging) });
    }

    if (state.mode) {
      const prevMode = appState.mode;
      appState.mode = state.mode;
      if (prevMode !== state.mode) {
        pushEvent({
          id: `mode-${Date.now()}`,
          category: 'servo',
          summary: state.mode === 'safe' ? '设备进入安全保持态 (mode=safe)' : '设备恢复在线控制 (mode=online)',
          timestamp: new Date(),
        });
      }
      els.stageModePill.textContent = !appState.online ? '离线保护' : state.mode === 'safe' ? '安全保持' : '实时联动';
      els.stageModePill.classList.toggle('is-warn', !appState.online || state.mode === 'safe');
      screenRenderer.setState({ mode: appState.online ? state.mode : 'offline' });
    }

    // 设备状态是唯一事实源（PROTOCOL §P2）：state.emotion 驱动表情，state.rgb_preset
    // 驱动灯效（触摸/摇晃/表情联动/省电熄灯都已在固件侧算好）。边沿触发：只在设备侧
    // 数值跳变时同步 UI，避免 20Hz 重复状态流把本地交互态（动作表情等）反复盖回去。
    if (typeof state.emotion === 'string' && state.emotion) {
      syncEmotionFromDevice(state.emotion);
    }
    if (Number.isInteger(state.rgb_preset)) {
      syncRgbFromDevice(state.rgb_preset);
    }
  },

  onScreenFrame(frame) {
    if (frame.type === 'screen_frame') {
      if (frame.blob) {
        loadBlobIntoMirror(frame.blob);
      } else if (frame.data && typeof frame.data === 'string') {
        const mime = frame.format === 'png' ? 'image/png' : frame.format === 'webp' ? 'image/webp' : 'image/jpeg';
        const img = new Image();
        img.onload = () => screenRenderer.setExternalImage(img);
        img.src = frame.data.startsWith('data:') ? frame.data : `data:${mime};base64,${frame.data}`;
      }
    } else if (frame.type === 'screen') {
      screenRenderer.setState({
        expression: frame.expression ?? appState.expression,
        battery: frame.battery ?? appState.battery,
        charging: frame.charging ?? appState.charging,
        online: frame.online ?? appState.online,
      });
    }
  },

  onEvent(evt) {
    pushEvent(evt);
    if (evt.category === 'touch') {
      triggerTransientExpression('touch', 2200);
    } else if (evt.category === 'ai' && !appState.activeActionId) {
      triggerTransientExpression('ai', 2800);
    }
  },
});

function loadBlobIntoMirror(blob) {
  const url = URL.createObjectURL(blob);
  const img = new Image();
  img.onload = () => {
    screenRenderer.setExternalImage(img);
    URL.revokeObjectURL(url);
  };
  img.onerror = () => URL.revokeObjectURL(url);
  img.src = url;
}

// ---- Angle Readouts ----
function updateAngleReadouts(yaw, pitch) {
  const yNum = `${yaw >= 0 ? '+' : ''}${yaw.toFixed(1)}°`;
  const pNum = `${pitch.toFixed(1)}°`;
  els.hudYaw.textContent = `Yaw ${yNum}`;
  els.hudPitch.textContent = `Pitch ${pNum}`;
  els.readoutYaw.textContent = yNum;
  els.readoutPitch.textContent = pNum;
}

// ---- Center / Reset Pose (0°, 45°) ----
els.centerBtn.addEventListener('click', () => {
  cancelActionSequence();
  setActiveAction(null);
  const sent = client.sendCenter();
  if (sent) {
    testHook.commands.push({ t: sent.t, yaw: sent.yaw, pitch: sent.pitch });
    updateAngleReadouts(CENTER_POSE.yaw, CENTER_POSE.pitch);
    robot3d.setPose(CENTER_POSE.yaw, CENTER_POSE.pitch);
    joystick.syncFromDevice(CENTER_POSE.yaw, CENTER_POSE.pitch);
  }
});

// ---- 5 Pure Ambient Light Dots + Brightness Slider ----
let rgbThrottleTimer = null;
let pendingRgbEmit = false;

function applyRgbVisual(preset, brightness) {
  appState.rgbPreset = preset;
  appState.brightness = brightness;

  robot3d.setRgb(preset.rgb, brightness);
  screenRenderer.setState({ accentHex: preset.hex });

  els.rgbActiveName.textContent = preset.name;
  els.brightnessVal.textContent = `${Math.round(brightness)}%`;
  els.brightnessSlider.value = String(Math.round(brightness));
  els.brightnessSlider.style.setProperty('--slider-pct', `${Math.round(brightness)}%`);
  els.brightnessSlider.style.setProperty('--slider-tint', preset.hex);
  els.rgbPreviewDot.style.background = preset.hex;
  els.rgbPreviewDot.style.opacity = String(0.25 + (brightness / 100) * 0.75);

  els.rgbPresetGrid.querySelectorAll('.rgb-dot-btn').forEach((btn) => {
    const active = btn.dataset.preset === preset.id;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
}

function scheduleRgbEmit() {
  pendingRgbEmit = true;
  if (rgbThrottleTimer !== null) return;
  client.sendRgb(appState.rgbPreset, appState.brightness);
  pendingRgbEmit = false;
  rgbThrottleTimer = window.setTimeout(() => {
    rgbThrottleTimer = null;
    if (pendingRgbEmit) {
      pendingRgbEmit = false;
      client.sendRgb(appState.rgbPreset, appState.brightness);
    }
  }, 120);
}

RGB_PRESETS.forEach((preset) => {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'rgb-dot-btn';
  btn.dataset.preset = preset.id;
  btn.dataset.testid = `rgb-preset-${preset.id}`;
  btn.style.setProperty('--swatch', preset.hex);
  btn.title = preset.name;
  btn.setAttribute('aria-label', `氛围灯：${preset.name}`);
  btn.addEventListener('click', () => {
    applyRgbVisual(preset, appState.brightness);
    scheduleRgbEmit();
  });
  els.rgbPresetGrid.appendChild(btn);
});

els.brightnessSlider.addEventListener('input', () => {
  const val = Number(els.brightnessSlider.value);
  applyRgbVisual(appState.rgbPreset, val);
  scheduleRgbEmit();
});

applyRgbVisual(RGB_PRESETS[0], appState.brightness);

// ---- Device state is the single source of truth (PROTOCOL §P2) ----
// 固件/模拟器在 state 帧里带着 emotion 与 rgb_preset（联动、省电熄灯、夜间月光都已在
// 设备侧算好）。这里只做边沿同步：值跳变才更新 UI，20Hz 重复帧不重画。
// 注意：必须在模块作用域定义，options 回调里的 this 是 StackChanClient 实例。
let lastDeviceEmotion = null;
let lastDeviceRgbPreset = null;

function syncEmotionFromDevice(emotion) {
  if (emotion === lastDeviceEmotion) return;
  lastDeviceEmotion = emotion;
  applyDeviceEmotionFace();
}

// 动作播放中由本地动作表情占屏（动作的 fwEmotion 就是它对应的设备情绪），不打断；
// 动作结束时用最近一次设备情绪接回，避免界面停在动作表情上。
function applyDeviceEmotionFace() {
  if (appState.activeActionId || !lastDeviceEmotion) return;
  appState.expression = lastDeviceEmotion;
  screenRenderer.setState({ expression: lastDeviceEmotion });
}

function syncRgbFromDevice(preset) {
  if (preset === lastDeviceRgbPreset) return;
  const wasOff = lastDeviceRgbPreset === 0;
  lastDeviceRgbPreset = preset;
  // preset 0 = 设备熄灯（省电/休眠）：只灭灯光效果，不覆盖用户选定的颜色与亮度值。
  if (preset === 0) {
    robot3d.setRgb(appState.rgbPreset.rgb, 0);
    els.rgbPreviewDot.style.opacity = '0.25';
    return;
  }
  const target = RGB_PRESETS.find((p) => p.preset === preset);
  if (!target) return;
  // 颜色跳变要切换；从熄灯状态恢复时即使颜色相同也要把光效点亮回来。
  if (wasOff || target.id !== appState.rgbPreset.id) applyRgbVisual(target, appState.brightness);
}

// ---- 5 Custom Minimal Expression Icons ----
const ACTION_ICONS = {
  greet: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M18 11V6a2 2 0 0 0-4 0v4"/><path d="M14 10V4a2 2 0 0 0-4 0v6"/><path d="M10 10.5V6a2 2 0 0 0-4 0v8"/><path d="M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2a8 8 0 0 1-6.2-3l-2.3-2.9a2 2 0 0 1 2.9-2.7L6 15"/></svg>',
  cute: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l2.1 5.1L19.5 10l-4.5 3.3 1.5 5.4L12 15.6l-4.5 3.1 1.5-5.4L4.5 10l5.4-1.9L12 3z"/></svg>',
  think: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="11" r="7"/><path d="M9.5 11h.01M12 11h.01M14.5 11h.01"/><path d="M8.5 20l1.8-2"/></svg>',
  nap: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20.5 13.2A8.5 8.5 0 1 1 10.8 3.5a6.8 6.8 0 0 0 9.7 9.7z"/></svg>',
  dance: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l11-2v12.5"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="15.5" r="2.5"/></svg>',
};

let actionTimers = [];
let transientExprTimer = null;
let lastActionClickAt = 0;

function cancelActionSequence() {
  for (const id of actionTimers) window.clearTimeout(id);
  actionTimers = [];
}

function setActiveAction(actionId) {
  appState.activeActionId = actionId;
  const actionObj = ACTION_CAPSULES.find((a) => a.id === actionId) || null;
  appState.expression = actionObj ? actionObj.expression : 'neutral';
  screenRenderer.setState({ expression: appState.expression });
  // 动作结束时，若设备情绪已在播放期间更新过，接回设备状态。
  if (!actionObj) applyDeviceEmotionFace();

  els.actionGrid.querySelectorAll('.action-icon-btn').forEach((btn) => {
    const active = btn.dataset.action === actionId;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
}

function triggerTransientExpression(expr, durationMs = 2400) {
  window.clearTimeout(transientExprTimer);
  screenRenderer.setState({ expression: expr });
  transientExprTimer = window.setTimeout(() => {
    screenRenderer.setState({ expression: appState.expression });
  }, durationMs);
}

function triggerAction(actionObj) {
  const now = performance.now();
  if (now - lastActionClickAt < 220) return;
  lastActionClickAt = now;

  cancelActionSequence();

  if (appState.activeActionId === actionObj.id) {
    setActiveAction(null);
    const sent = client.sendCenter();
    if (sent) testHook.commands.push({ t: sent.t, yaw: sent.yaw, pitch: sent.pitch });
    return;
  }

  setActiveAction(actionObj.id);
  client.sendAction(actionObj);

  let delay = 0;
  for (const step of actionObj.poseSequence) {
    const tid = window.setTimeout(() => {
      if (joystick.isDragging || joystick.locked) return;
      const sent = client.sendServoCmd(step.yaw, step.pitch);
      if (sent) {
        testHook.commands.push({ t: sent.t, yaw: sent.yaw, pitch: sent.pitch });
      }
    }, delay);
    actionTimers.push(tid);
    delay += step.holdMs;
  }
}

ACTION_CAPSULES.forEach((action) => {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'action-icon-btn';
  btn.dataset.action = action.id;
  btn.dataset.testid = `action-${action.id}`;
  btn.title = action.name;
  btn.setAttribute('aria-label', action.name);
  btn.setAttribute('aria-pressed', 'false');
  btn.innerHTML = ACTION_ICONS[action.id] || '';
  btn.addEventListener('click', () => triggerAction(action));
  els.actionGrid.appendChild(btn);
});

// ---- Slide-Over Background Monitor Drawer ----
function setDrawerOpen(open) {
  appState.drawerOpen = Boolean(open);
  els.monitorDrawer.classList.toggle('is-open', appState.drawerOpen);
  els.monitorDrawer.setAttribute('aria-hidden', appState.drawerOpen ? 'false' : 'true');
  els.drawerOpenBtn.setAttribute('aria-expanded', appState.drawerOpen ? 'true' : 'false');

  if (appState.drawerOpen) {
    els.drawerBackdrop.hidden = false;
    requestAnimationFrame(() => els.drawerBackdrop.classList.add('is-open'));
    els.wsUrlInput.value = client.wsUrl;
  } else {
    els.drawerBackdrop.classList.remove('is-open');
    window.setTimeout(() => {
      if (!appState.drawerOpen) els.drawerBackdrop.hidden = true;
    }, 220);
  }
}

els.drawerOpenBtn.addEventListener('click', () => setDrawerOpen(!appState.drawerOpen));
els.drawerCloseBtn.addEventListener('click', () => setDrawerOpen(false));
els.drawerBackdrop.addEventListener('click', () => setDrawerOpen(false));
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && appState.drawerOpen) setDrawerOpen(false);
});

els.wsUrlInput.value = client.wsUrl;
els.wsConnectBtn.addEventListener('click', () => {
  const url = els.wsUrlInput.value.trim();
  if (url) client.reconnect(url);
});
els.wsUrlInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') els.wsConnectBtn.click();
});

// ---- Bounded Real-Time Event Stream ----
function formatTime(date) {
  const hh = String(date.getHours()).padStart(2, '0');
  const mm = String(date.getMinutes()).padStart(2, '0');
  const ss = String(date.getSeconds()).padStart(2, '0');
  return `${hh}:${mm}:${ss}`;
}

function pushEvent(evt) {
  appState.events.unshift(evt);
  if (appState.events.length > MAX_EVENTS) {
    appState.events.length = MAX_EVENTS;
  }
  renderEvents();
}

function renderEvents() {
  const filtered =
    appState.eventFilter === 'all'
      ? appState.events
      : appState.events.filter((e) => e.category === appState.eventFilter);

  els.eventCount.textContent = `${filtered.length}`;

  if (filtered.length === 0) {
    els.eventList.innerHTML = '<li class="event-empty">暂无该类别实时事件</li>';
    return;
  }

  const frag = document.createDocumentFragment();
  for (const evt of filtered.slice(0, 60)) {
    const meta = CATEGORY_META[evt.category] || CATEGORY_META.ai;
    const li = document.createElement('li');
    li.className = 'event-row';
    li.innerHTML = `
      <span class="event-badge ${meta.cls}">${meta.label}</span>
      <span class="event-msg"></span>
      <time class="event-time">${formatTime(evt.timestamp instanceof Date ? evt.timestamp : new Date())}</time>
    `;
    li.querySelector('.event-msg').textContent = evt.summary;
    frag.appendChild(li);
  }
  els.eventList.replaceChildren(frag);
}

els.eventFilters.querySelectorAll('.seg-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    appState.eventFilter = btn.dataset.filter || 'all';
    els.eventFilters.querySelectorAll('.seg-btn').forEach((b) => {
      b.classList.toggle('is-active', b === btn);
    });
    renderEvents();
  });
});

els.clearEventsBtn.addEventListener('click', () => {
  appState.events.length = 0;
  renderEvents();
});

// ---- Debug & Test Snapshot ----
testHook.getState = () => ({
  status: client.status,
  transport: client.transport,
  locked: joystick.locked,
  yaw: appState.yaw,
  pitch: appState.pitch,
  battery: appState.battery,
  expression: appState.expression,
  rgbPreset: appState.rgbPreset.id,
  brightness: appState.brightness,
  drawerOpen: appState.drawerOpen,
  eventCount: appState.events.length,
  robot3d: robot3d.getDebugState(),
});

// ---- Boot ----
updateAngleReadouts(CENTER_POSE.yaw, CENTER_POSE.pitch);
client.start();
