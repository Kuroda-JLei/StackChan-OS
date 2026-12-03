/**
 * StackChan-OS Protocol Client & Constants
 * Strictly aligned with tests/PROTOCOL.md (v0.1 core + forward-compatible v0.2 extensions).
 *
 * Coordinate convention (PROTOCOL.md §硬性行为 0-1):
 * - Yaw:   logical zero = 0°, mechanical range [-128°, +128°], executable safe inset 5° -> [-123°, +123°]
 * - Pitch: center = 45°, mechanical range [3°, 87°], executable safe inset 5° -> [8°, 82°]
 * - Center pose: (yaw: 0°, pitch: 45°)
 */

export const DEFAULT_LIMITS = Object.freeze({
  yaw: [-128, 128],
  pitch: [3, 87],
  safe_margin: 5,
});

export const CENTER_POSE = Object.freeze({
  yaw: 0,
  pitch: 45,
});

export const RGB_PRESETS = Object.freeze([
  {
    id: 'ice-blue',
    preset: 1,
    name: '静谧冰蓝',
    en: 'Serene Ice Blue',
    hex: '#8EC5FC',
    rgb: [142, 197, 252],
  },
  {
    id: 'warm-amber',
    preset: 2,
    name: '暖阳琥珀',
    en: 'Warm Amber',
    hex: '#F6B97A',
    rgb: [246, 185, 122],
  },
  {
    id: 'soft-mint',
    preset: 3,
    name: '柔光薄荷绿',
    en: 'Soft Mint',
    hex: '#8EE0C2',
    rgb: [142, 224, 194],
  },
  {
    id: 'sunset-blush',
    preset: 4,
    name: '微醺落日粉',
    en: 'Sunset Blush',
    hex: '#F4A9B8',
    rgb: [244, 169, 184],
  },
  {
    id: 'moonlight-white',
    preset: 5,
    name: '深夜月光微白',
    en: 'Moonlight White',
    hex: '#E8EEF5',
    rgb: [232, 238, 245],
  },
]);

export const ACTION_CAPSULES = Object.freeze([
  {
    id: 'greet',
    name: '打招呼',
    en: 'Greet',
    expression: 'greet',
    // 设备侧 emotion 联动（PROTOCOL §P2 emotion 枚举）：挥手时固件情绪=happy，灯效联动暖阳琥珀
    fwEmotion: 'happy',
    poseSequence: [
      { yaw: -16, pitch: 52, holdMs: 280 },
      { yaw: 16, pitch: 54, holdMs: 280 },
      { yaw: 0, pitch: 48, holdMs: 420 },
    ],
  },
  {
    id: 'cute',
    name: '卖萌',
    en: 'Cute',
    expression: 'cute',
    fwEmotion: 'happy',
    poseSequence: [
      { yaw: -12, pitch: 58, holdMs: 360 },
      { yaw: 10, pitch: 56, holdMs: 360 },
    ],
  },
  {
    id: 'think',
    name: '思考',
    en: 'Think',
    expression: 'think',
    fwEmotion: 'neutral',
    poseSequence: [
      { yaw: 24, pitch: 62, holdMs: 650 },
    ],
  },
  {
    id: 'nap',
    name: '打盹',
    en: 'Nap',
    expression: 'nap',
    fwEmotion: 'sleepy',
    poseSequence: [
      { yaw: 0, pitch: 18, holdMs: 800 },
    ],
  },
  {
    id: 'dance',
    name: '跳舞',
    en: 'Dance',
    expression: 'dance',
    fwEmotion: 'happy',
    poseSequence: [
      { yaw: -28, pitch: 56, holdMs: 260 },
      { yaw: 28, pitch: 40, holdMs: 260 },
      { yaw: -22, pitch: 54, holdMs: 260 },
      { yaw: 22, pitch: 46, holdMs: 260 },
      { yaw: 0, pitch: 45, holdMs: 320 },
    ],
  },
]);

export function clamp(value, min, max) {
  if (!Number.isFinite(value)) return min;
  return Math.min(Math.max(value, min), max);
}

export function round2(value) {
  return Math.round(value * 100) / 100;
}

export function getSafeBounds(limits = DEFAULT_LIMITS) {
  const margin = Number.isFinite(limits?.safe_margin) ? limits.safe_margin : DEFAULT_LIMITS.safe_margin;
  const yawRaw = Array.isArray(limits?.yaw) && limits.yaw.length === 2 ? limits.yaw : DEFAULT_LIMITS.yaw;
  const pitchRaw = Array.isArray(limits?.pitch) && limits.pitch.length === 2 ? limits.pitch : DEFAULT_LIMITS.pitch;
  return {
    yaw: [yawRaw[0] + margin, yawRaw[1] - margin],
    pitch: [pitchRaw[0] + margin, pitchRaw[1] - margin],
    mechanicalYaw: [yawRaw[0], yawRaw[1]],
    mechanicalPitch: [pitchRaw[0], pitchRaw[1]],
    safeMargin: margin,
  };
}

export function clampSafePose(yaw, pitch, limits = DEFAULT_LIMITS) {
  const bounds = getSafeBounds(limits);
  const safeYaw = round2(clamp(Number(yaw), bounds.yaw[0], bounds.yaw[1]));
  const safePitch = round2(clamp(Number(pitch), bounds.pitch[0], bounds.pitch[1]));
  return { yaw: safeYaw, pitch: safePitch };
}

// PROTOCOL §P2 事件帧 -> 界面类别 + 可读摘要。事件只带 name 与载荷，类别必须由
// name 推导，不能让前端猜（否则徽标全部错成 AI 响应）。
const TOUCH_GESTURE_LABEL = {
  Press: '摸头',
  Release: '松手',
  SwipeForward: '向前抚过',
  SwipeBackward: '向后抚过',
};

const POWER_STATE_LABEL = {
  dim: '空闲降背光',
  sleep: '空闲休眠（卸力熄灯）',
  wake: '已唤醒',
  battery_low: '低电量（<15%）',
  night_on: '进入深度夜间',
  night_off: '退出深度夜间',
};

export function describeDeviceEvent(msg) {
  switch (msg.name) {
    case 'touch':
      return { category: 'touch', summary: `头部触控 · ${TOUCH_GESTURE_LABEL[msg.gesture] || msg.gesture || '轻触'}` };
    case 'imu':
      return { category: 'imu', summary: '机身摇晃 (IMU)' };
    case 'power':
      return { category: 'power', summary: `电源/省电 · ${POWER_STATE_LABEL[msg.state] || msg.state || '状态变化'}` };
    default:
      return { category: 'ai', summary: msg.summary || msg.text || '设备事件' };
  }
}

export function resolveDefaultWsUrl() {
  const params = new URLSearchParams(window.location.search);
  const queryWs = params.get('ws');
  if (queryWs) {
    return { url: queryWs, explicit: true, strictWs: true };
  }
  const strictWs = params.get('strictWs') === '1' || params.get('strict') === '1';
  const isHttps = window.location.protocol === 'https:';
  const proto = isHttps ? 'wss:' : 'ws:';
  const host = window.location.hostname || '127.0.0.1';
  const port = window.location.port;

  if (port === '8765' && (window.location.protocol === 'http:' || isHttps)) {
    return { url: `${proto}//${window.location.host}/ws`, explicit: false, strictWs };
  }
  return { url: `${proto}//${host}:8765/ws`, explicit: false, strictWs };
}

/**
 * Local kinematic simulator mirroring tests/simulator/stackchan_sim.py
 * Used only when no live backend WS is reachable and strictWs is not forced.
 */
class LocalKinematicsSim {
  constructor() {
    this.yaw = CENTER_POSE.yaw;
    this.pitch = CENTER_POSE.pitch;
    this.targetYaw = CENTER_POSE.yaw;
    this.targetPitch = CENTER_POSE.pitch;
    this.battery = 87;
    this.charging = false;
    this.mode = 'online';
    this.maxSpeed = 240; // deg/s matching stackchan_sim.py
    this.lastStepAt = performance.now();
  }

  setTarget(yaw, pitch, limits) {
    const safe = clampSafePose(yaw, pitch, limits);
    this.targetYaw = safe.yaw;
    this.targetPitch = safe.pitch;
    this.mode = 'online';
  }

  step(nowMs) {
    const dt = Math.min(Math.max((nowMs - this.lastStepAt) / 1000, 0), 0.05);
    this.lastStepAt = nowMs;
    const maxDelta = this.maxSpeed * dt;
    this.yaw = this.#move(this.yaw, this.targetYaw, maxDelta);
    this.pitch = this.#move(this.pitch, this.targetPitch, maxDelta);
    return {
      type: 'state',
      t: nowMs / 1000,
      yaw: round2(this.yaw),
      pitch: round2(this.pitch),
      target_yaw: round2(this.targetYaw),
      target_pitch: round2(this.targetPitch),
      battery: this.battery,
      charging: this.charging,
      mode: this.mode,
      controller: 'local-sim',
      fw: 'sim-local',
    };
  }

  #move(cur, target, maxDelta) {
    const diff = target - cur;
    if (Math.abs(diff) <= maxDelta) return target;
    return cur + Math.sign(diff) * maxDelta;
  }
}

export class StackChanClient {
  constructor({
    onConnectionChange = () => {},
    onState = () => {},
    onScreenFrame = () => {},
    onEvent = () => {},
  } = {}) {
    this.onConnectionChange = onConnectionChange;
    this.onState = onState;
    this.onScreenFrame = onScreenFrame;
    this.onEvent = onEvent;

    const resolved = resolveDefaultWsUrl();
    this.wsUrl = resolved.url;
    this.explicitWs = resolved.explicit;
    this.strictWs = resolved.strictWs;

    this.ws = null;
    this.limits = { ...DEFAULT_LIMITS };
    this.cmdMaxHz = 50;
    this.heartbeatTimeoutSec = 3.5;

    // Client-side disconnect lock threshold: <= 1s (900ms)
    this.clientDisconnectLockMs = 900;
    this.pingIntervalMs = 400;

    this.status = 'connecting'; // 'online' | 'offline' | 'connecting'
    this.transport = 'ws'; // 'ws' | 'sim'
    this.role = 'controller';
    this.fw = '0.1.0';
    this.rttMs = null;
    this.locked = false;
    this.lockReason = '';

    this.hasConnectedLive = false;
    this.lastRxAt = 0;
    this.pendingPings = new Map();
    this.cmdSeq = 0;
    this.unsupportedExtNotified = new Set();

    this.sim = new LocalKinematicsSim();
    this.lastServoLogAt = 0;
    this.lastLoggedPose = { yaw: CENTER_POSE.yaw, pitch: CENTER_POSE.pitch };

    // Device-level firmware caps from hello.caps; extensions (rgb/emotion/night)
    // are only sent when the firmware advertises them. Empty before handshake.
    this.caps = new Set();

    this._pingTimer = null;
    this._watchdogTimer = null;
    this._reconnectTimer = null;
    this._simTimer = null;
    this._reconnectDelayMs = 600;
    this._destroyed = false;

    this._onBrowserOnline = () => this.#handleNetworkChange();
    this._onBrowserOffline = () => this.#handleNetworkChange();
  }

  start() {
    window.addEventListener('online', this._onBrowserOnline);
    window.addEventListener('offline', this._onBrowserOffline);

    // Watchdog runs every 100ms for guaranteed <= 1s disconnect lock
    this._watchdogTimer = window.setInterval(() => this.#watchdogTick(), 100);
    this._pingTimer = window.setInterval(() => this.#sendPing(), this.pingIntervalMs);

    if (navigator.onLine === false) {
      this.#setOfflineState('网络已断开');
      return;
    }

    this.#connectWs();
  }

  destroy() {
    this._destroyed = true;
    window.removeEventListener('online', this._onBrowserOnline);
    window.removeEventListener('offline', this._onBrowserOffline);
    window.clearInterval(this._watchdogTimer);
    window.clearInterval(this._pingTimer);
    window.clearInterval(this._simTimer);
    window.clearTimeout(this._reconnectTimer);
    if (this.ws) {
      try {
        this.ws.close();
      } catch {
        // ignore
      }
      this.ws = null;
    }
  }

  reconnect(newWsUrl) {
    if (newWsUrl && typeof newWsUrl === 'string') {
      this.wsUrl = newWsUrl.trim();
      this.explicitWs = true;
    }
    this.#stopSimLoop();
    this._reconnectDelayMs = 600;
    if (this.ws) {
      try {
        this.ws.close();
      } catch {
        // ignore
      }
      this.ws = null;
    }
    if (navigator.onLine === false) {
      this.#setOfflineState('网络已断开');
      return;
    }
    this.#connectWs();
  }

  sendServoCmd(yaw, pitch) {
    if (this.locked || this.status === 'offline' || navigator.onLine === false) {
      return null;
    }
    const safe = clampSafePose(yaw, pitch, this.limits);
    if (!Number.isFinite(safe.yaw) || !Number.isFinite(safe.pitch)) {
      return null;
    }

    const id = ++this.cmdSeq;
    const cmd = {
      type: 'cmd',
      id,
      yaw: safe.yaw,
      pitch: safe.pitch,
    };

    if (this.transport === 'ws' && this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(cmd));
    } else if (this.transport === 'sim' || this.status === 'connecting') {
      // Allow immediate responsive control during initial WS handshake before live link settles
      this.sim.setTarget(safe.yaw, safe.pitch, this.limits);
    } else {
      return null;
    }

    // Concise servo milestone log (throttled to avoid spamming the feed)
    const now = performance.now();
    const movedEnough =
      Math.abs(safe.yaw - this.lastLoggedPose.yaw) >= 10 ||
      Math.abs(safe.pitch - this.lastLoggedPose.pitch) >= 6;
    if (movedEnough && now - this.lastServoLogAt >= 600) {
      this.lastServoLogAt = now;
      this.lastLoggedPose = { yaw: safe.yaw, pitch: safe.pitch };
      this.#emitEvent('servo', `目标角度 Yaw ${safe.yaw >= 0 ? '+' : ''}${safe.yaw.toFixed(1)}° · Pitch ${safe.pitch.toFixed(1)}°`, safe);
    }

    return { t: now, yaw: safe.yaw, pitch: safe.pitch, id };
  }

  sendCenter() {
    const res = this.sendServoCmd(CENTER_POSE.yaw, CENTER_POSE.pitch);
    if (res) {
      this.#emitEvent('servo', '一键归中 (Yaw 0.0° · Pitch 45.0°)', CENTER_POSE);
    }
    return res;
  }

  sendRgb(presetObj, brightness) {
    const safeBrightness = Math.round(clamp(Number(brightness), 0, 100));
    // PROTOCOL §P2：rgb 指令统一用整数 preset（0..5）；亮度仅前端 3D 视觉，
    // 固件灯环亮度由省电/夜间策略自管。
    const payload = { type: 'rgb', preset: presetObj.preset };
    if (this.transport === 'ws' && this.ws && this.ws.readyState === WebSocket.OPEN && !this.locked) {
      this.ws.send(JSON.stringify(payload));
    }
    this.#emitEvent('servo', `氛围灯切换 · ${presetObj.name} (${safeBrightness}%)`, { ...payload, brightness: safeBrightness });
  }

  sendAction(actionObj) {
    // 快捷动作 = 位姿序列（app.js 本地逐帧 cmd 播放）+ 一次契约 emotion 指令，
    // 让固件情绪/灯效联动跟动作一致（PROTOCOL §P2 emotion ∈ 六色表）。
    // 不再自造 'action' 线协议类型：固件只认契约里的类型。
    if (actionObj.fwEmotion
        && this.transport === 'ws' && this.ws && this.ws.readyState === WebSocket.OPEN
        && !this.locked && this.caps.has('emotion')) {
      this.ws.send(JSON.stringify({ type: 'emotion', name: actionObj.fwEmotion }));
    }
    this.#emitEvent('ai', `执行快捷动作 · ${actionObj.name}`, { action: actionObj.id, emotion: actionObj.fwEmotion });
  }

  requestState() {
    if (this.transport === 'ws' && this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: 'state_req' }));
    }
  }

  #connectWs() {
    if (this._destroyed || navigator.onLine === false) return;
    window.clearTimeout(this._reconnectTimer);

    let ws;
    try {
      ws = new WebSocket(this.wsUrl);
      ws.binaryType = 'arraybuffer';
    } catch {
      this.#handleWsConnectFailure();
      return;
    }

    this.ws = ws;
    let opened = false;

    // Fast initial probe timeout so standalone preview settles almost instantly
    const openTimeout = window.setTimeout(() => {
      if (!opened && ws.readyState !== WebSocket.OPEN) {
        try {
          ws.close();
        } catch {
          // ignore
        }
      }
    }, 350);

    ws.addEventListener('open', () => {
      opened = true;
      window.clearTimeout(openTimeout);
      if (this._destroyed || this.ws !== ws) return;

      this.#stopSimLoop();
      this.hasConnectedLive = true;
      this.transport = 'ws';
      this.lastRxAt = performance.now();
      this._reconnectDelayMs = 600;
      this.status = 'online';
      this.locked = false;
      this.lockReason = '';
      this.#notifyConnection();

      // Immediately request state and start RTT measurement
      this.requestState();
      this.#sendPing();
      this.#emitEvent('servo', `已连接设备总线 (${this.wsUrl})`);
    });

    ws.addEventListener('message', (ev) => {
      if (this._destroyed || this.ws !== ws) return;
      this.lastRxAt = performance.now();

      if (ev.data instanceof ArrayBuffer) {
        this.#handleBinaryFrame(ev.data);
        return;
      }
      if (typeof ev.data !== 'string') return;

      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (!msg || typeof msg !== 'object') return;
      this.#handleJsonMessage(msg);
    });

    ws.addEventListener('close', () => {
      window.clearTimeout(openTimeout);
      if (this._destroyed || this.ws !== ws) return;
      this.ws = null;

      if (!opened && !this.hasConnectedLive && !this.strictWs && navigator.onLine !== false) {
        this.#startSimFallback();
        return;
      }

      this.#setOfflineState('连接已断开，正在重连');
      this.#scheduleReconnect();
    });

    ws.addEventListener('error', () => {
      // Close event always follows; handled there.
    });
  }

  #handleWsConnectFailure() {
    if (!this.hasConnectedLive && !this.strictWs && navigator.onLine !== false) {
      this.#startSimFallback();
    } else {
      this.#setOfflineState('无法建立连接');
      this.#scheduleReconnect();
    }
  }

  #startSimFallback() {
    this.transport = 'sim';
    this.role = 'controller';
    this.fw = 'sim-local';
    this.rttMs = 4;
    this.status = 'online';
    this.locked = false;
    this.lockReason = '';
    this.#notifyConnection();

    this.#emitEvent('servo', '未检测到本地串口桥，已启用本地 3D 运动学预览');
    this.#emitEvent('imu', '姿态平稳 · Roll 0.2° Pitch 0.4°');
    this.#emitEvent('ai', 'StackChan-OS 就绪，等待唤醒或指令');

    this.#stopSimLoop();
    this.sim.lastStepAt = performance.now();
    // 20Hz state push matching PROTOCOL.md §下行 state
    this._simTimer = window.setInterval(() => {
      if (this.status !== 'online' || this.transport !== 'sim') return;
      const snapshot = this.sim.step(performance.now());
      this.onState(snapshot);
    }, 50);
  }

  #stopSimLoop() {
    if (this._simTimer !== null) {
      window.clearInterval(this._simTimer);
      this._simTimer = null;
    }
  }

  #scheduleReconnect() {
    if (this._destroyed || navigator.onLine === false) return;
    window.clearTimeout(this._reconnectTimer);
    const delay = this._reconnectDelayMs;
    this._reconnectDelayMs = Math.min(this._reconnectDelayMs * 1.4, 2000);
    this._reconnectTimer = window.setTimeout(() => this.#connectWs(), delay);
  }

  #sendPing() {
    if (this.transport !== 'ws' || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    const tSec = Math.round(performance.now() * 1000) / 1e6;
    this.pendingPings.set(tSec, performance.now());
    if (this.pendingPings.size > 16) {
      const oldestKey = this.pendingPings.keys().next().value;
      this.pendingPings.delete(oldestKey);
    }
    this.ws.send(JSON.stringify({ type: 'ping', t: tSec }));
  }

  #watchdogTick() {
    if (this._destroyed) return;

    // 1. Browser network offline -> immediate lock (<= 100ms)
    if (navigator.onLine === false) {
      if (this.status !== 'offline' || !this.locked) {
        this.#setOfflineState('网络已离线');
      }
      return;
    }

    // 2. Live WS heartbeat/rx timeout -> lock within <= 1s (900ms)
    if (this.transport === 'ws' && this.ws && this.ws.readyState === WebSocket.OPEN) {
      const elapsed = performance.now() - this.lastRxAt;
      if (elapsed > this.clientDisconnectLockMs) {
        if (this.status !== 'offline' || !this.locked) {
          this.#setOfflineState('心跳超时 (>0.9s)');
        }
      }
    }
  }

  #handleNetworkChange() {
    if (navigator.onLine === false) {
      if (this.ws) {
        try {
          this.ws.close();
        } catch {
          // ignore
        }
      }
      this.#setOfflineState('网络已离线');
      return;
    }

    // Back online
    if (this.transport === 'sim' && !this.hasConnectedLive && !this.strictWs) {
      this.status = 'online';
      this.locked = false;
      this.lockReason = '';
      this.#notifyConnection();
      this.#emitEvent('servo', '网络已恢复，控制已解锁');
    } else {
      this.#connectWs();
    }
  }

  #setOfflineState(reason) {
    this.status = 'offline';
    this.locked = true;
    this.lockReason = reason || '连接断开';
    this.rttMs = null;
    this.#notifyConnection();
  }

  #handleJsonMessage(msg) {
    // Recover from transient heartbeat lock as soon as valid packet arrives
    if (this.transport === 'ws' && this.status === 'offline' && navigator.onLine !== false) {
      this.status = 'online';
      this.locked = this.role === 'observer';
      this.lockReason = this.role === 'observer' ? '观察者模式（只读）' : '';
      this.#notifyConnection();
    }

    switch (msg.type) {
      case 'hello': {
        this.fw = msg.fw || this.fw;
        this.role = msg.role || 'controller';
        if (msg.limits) {
          this.limits = {
            yaw: Array.isArray(msg.limits.yaw) ? msg.limits.yaw : DEFAULT_LIMITS.yaw,
            pitch: Array.isArray(msg.limits.pitch) ? msg.limits.pitch : DEFAULT_LIMITS.pitch,
            safe_margin: Number.isFinite(msg.limits.safe_margin) ? msg.limits.safe_margin : DEFAULT_LIMITS.safe_margin,
          };
        }
        if (Number.isFinite(msg.cmd_max_hz)) this.cmdMaxHz = msg.cmd_max_hz;
        if (Number.isFinite(msg.heartbeat_timeout)) this.heartbeatTimeoutSec = msg.heartbeat_timeout;
        this.caps = new Set(Array.isArray(msg.caps) ? msg.caps : []);
        this.status = 'online';
        this.locked = this.role === 'observer';
        this.lockReason = this.role === 'observer' ? '当前为观察者模式' : '';
        this.#notifyConnection();
        this.#emitEvent('servo', `握手完成 · FW ${this.fw} · ${this.role === 'controller' ? '主控权' : '观察者'}`);
        break;
      }

      case 'state': {
        this.onState(msg);
        break;
      }

      case 'pong': {
        if (msg.t !== undefined && this.pendingPings.has(msg.t)) {
          const sentAt = this.pendingPings.get(msg.t);
          this.pendingPings.delete(msg.t);
          const rtt = Math.max(0.5, performance.now() - sentAt);
          this.rttMs = this.rttMs === null ? rtt : this.rttMs * 0.65 + rtt * 0.35;
          this.#notifyConnection();
        }
        break;
      }

      case 'queued': {
        break;
      }

      case 'screen_frame':
      case 'screen': {
        this.onScreenFrame(msg);
        break;
      }

      case 'event':
      case 'telemetry': {
        // PROTOCOL §P2 事件帧：{"type":"event","name":"touch|imu|power", ...payload}。
        // 按 name 映射类别并生成可读摘要；无 name 时才退回通用 AI 类目。
        const { category, summary } = describeDeviceEvent(msg);
        this.#emitEvent(category, summary, msg);
        break;
      }

      case 'ai_response': {
        this.#emitEvent('ai', msg.text || msg.summary || 'AI 已响应', msg);
        break;
      }

      case 'touch': {
        this.#emitEvent('touch', msg.summary || `头部触控 (${msg.gesture || 'tap'})`, msg);
        break;
      }

      case 'imu': {
        const summary = msg.summary || `IMU 姿态 · Roll ${Number(msg.roll || 0).toFixed(1)}° Pitch ${Number(msg.pitch || 0).toFixed(1)}°`;
        this.#emitEvent('imu', summary, msg);
        break;
      }

      case 'error': {
        const code = msg.code || 'E_UNKNOWN';
        if (code === 'E_UNKNOWN_TYPE') {
          if (!this.unsupportedExtNotified.has(code)) {
            this.unsupportedExtNotified.add(code);
            this.#emitEvent('servo', '当前固件为 v0.1 协议，扩展指令仅本地视觉同步');
          }
          return;
        }
        if (code === 'E_NOT_CONTROLLER') {
          this.role = 'observer';
          this.locked = true;
          this.lockReason = '当前为观察者模式';
          this.#notifyConnection();
        }
        this.#emitEvent('servo', `设备返回错误 · ${code}${msg.axis ? ` (${msg.axis})` : ''}`, msg);
        break;
      }

      default:
        break;
    }
  }

  #handleBinaryFrame(arrayBuffer) {
    const blob = new Blob([arrayBuffer], { type: 'image/jpeg' });
    this.onScreenFrame({ type: 'screen_frame', format: 'blob', blob, width: 320, height: 240 });
  }

  #notifyConnection() {
    this.onConnectionChange({
      status: this.status,
      transport: this.transport,
      role: this.role,
      locked: this.locked,
      lockReason: this.lockReason,
      rttMs: this.rttMs,
      wsUrl: this.wsUrl,
      fw: this.fw,
      limits: this.limits,
    });
  }

  #emitEvent(category, summary, data = null) {
    this.onEvent({
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      category,
      summary,
      data,
      timestamp: new Date(),
    });
  }
}
