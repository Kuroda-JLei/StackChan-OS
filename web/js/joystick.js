import { CENTER_POSE, DEFAULT_LIMITS, clamp, clampSafePose, getSafeBounds } from './protocol.js';

export class VirtualJoystick {
  constructor(pad, knob, { cadenceHz = 40, onPreview = () => { }, onCommand = () => { } } = {}) {
    this.padEl = pad;
    this.knobEl = knob;
    this.onPreview = onPreview;
    this.onCommand = onCommand;
    this.cadenceMs = 1000 / clamp(cadenceHz, 30, 50);
    this.limits = DEFAULT_LIMITS;
    this.locked = true;
    this.isDragging = false;
    this._pointer = null;
    this._timer = 0;
    this._dirty = false;
    this._box = null;
    this._travel = 0;
    this._pose = { ...CENTER_POSE };
    // 方向键等用户指令期间旋钮归用户所有（syncFromUser 置位）；松手或显式
    // 回正即交回设备同步。拖拽进行中由 isDragging 单独严格锁定。
    this._userOwned = false;
    this._holdUntil = 0;
    this.holdMs = 1500;   // 松手后设备在途时的保护窗口（SDD-2026-12-07 §二-2：≥1500ms）
    this._events = new AbortController();
    const options = { signal: this._events.signal };
    pad.addEventListener('pointerdown', (event) => {
      if (this.locked || this._pointer !== null || event.button !== 0) return;
      event.preventDefault();
      this._pointer = event.pointerId;
      this.isDragging = true;
      this._userOwned = true;
      this._touch();
      this._measure();
      pad.setPointerCapture(event.pointerId);
      pad.classList.add('is-active');
      this._update(event);
      this._flush();
      this._timer = setInterval(() => this._flush(), this.cadenceMs);
    }, options);
    pad.addEventListener('pointermove', (event) => {
      if (event.pointerId !== this._pointer || this.locked) return;
      event.preventDefault();
      this._touch();
      this._update(event);
    }, options);
    pad.addEventListener('pointerup', (event) => {
      if (event.pointerId === this._pointer) this._finish(true);
    }, options);
    for (const name of ['pointercancel', 'lostpointercapture']) {
      pad.addEventListener(name, (event) => {
        if (event.pointerId === this._pointer) this._finish(false);
      }, options);
    }
  }

  setLimits(limits) { this.limits = limits || DEFAULT_LIMITS; }

  setLocked(locked) {
    this.locked = Boolean(locked);
    this.padEl.classList.toggle('is-locked', this.locked);
    this.padEl.setAttribute('aria-disabled', String(this.locked));
    if (this.locked) this._finish(false);
  }

  syncFromDevice(yaw, pitch) {
    if (this.isDragging) return;
    // 用户指令仍持有旋钮（方向键微调后的 1 秒窗口）时，设备回读不得把旋钮拽回去。
    if (this._userOwned || performance.now() < this._holdUntil) return;
    this._drawPose(yaw, pitch, true);
  }

  // W6: 用户指令驱动的定位（方向键微调等）——旋钮继续归用户所有。
  syncFromUser(yaw, pitch) {
    this._userOwned = true;
    this._touch();
    this._drawPose(yaw, pitch, true);
  }

  // 显式回正（Home / 切视图 / 重连）——交回控制权，之后重新跟随设备。
  recenter(yaw, pitch) {
    this._userOwned = false;
    this._holdUntil = 0;
    this._drawPose(yaw, pitch, true);
  }

  _touch() {
    this._holdUntil = performance.now() + this.holdMs;
  }

  _drawPose(yaw, pitch, smooth) {
    const bounds = getSafeBounds(this.limits);
    const center = (bounds.yaw[0] + bounds.yaw[1]) / 2;
    const x = (yaw - center) / Math.max(1, (bounds.yaw[1] - bounds.yaw[0]) / 2);
    const y = (45 - pitch) / Math.max(1, Math.min(45 - bounds.pitch[0], bounds.pitch[1] - 45));
    this._draw(x, y, smooth);
  }

  _measure() {
    this._box = this.padEl.getBoundingClientRect();
    const padSize = this._box.width || this.padEl.clientWidth || 280;
    const knobSize = this.knobEl.offsetWidth || 78;
    this._travel = Math.max(1, (padSize - knobSize) / 2 - 26);
  }

  _update(event) {
    const box = this._box || this.padEl.getBoundingClientRect();
    const x = (event.clientX - box.x - box.width / 2) / (box.width / 2);
    const y = (event.clientY - box.y - box.height / 2) / (box.height / 2);
    const length = Math.max(1, Math.hypot(x, y));
    const nx = x / length, ny = y / length;
    this._draw(nx, ny, false);
    const bounds = getSafeBounds(this.limits);
    const center = (bounds.yaw[0] + bounds.yaw[1]) / 2;
    const pitchSpan = Math.min(45 - bounds.pitch[0], bounds.pitch[1] - 45);
    this._pose = clampSafePose(center + nx * (bounds.yaw[1] - bounds.yaw[0]) / 2,
      45 - ny * pitchSpan, this.limits);
    this._dirty = true;
    this.onPreview(this._pose);
  }

  _draw(x, y, smooth) {
    const length = Math.max(1, Math.hypot(x, y));
    const travel = this.isDragging && this._travel
      ? this._travel
      : Math.max(1, ((this.padEl.clientWidth || 280) - (this.knobEl.offsetWidth || 78)) / 2 - 26);
    this.knobEl.classList.toggle('is-smooth', smooth);
    this.knobEl.style.transform = `translate3d(${x / length * travel}px,${y / length * travel}px,0)`;
  }

  _flush() {
    if (!this._dirty || this.locked) return;
    this._dirty = false;
    this.onCommand(this._pose);
  }

  _finish(flush) {
    if (flush) this._flush();
    else this._dirty = false;
    const pointer = this._pointer;
    this._pointer = null;
    this._box = null;
    this.isDragging = false;
    // 真实松手（末帧已下发）：保留 holdMs 保护窗口——舵机还在途中时，state 回读不得把
    // 旋钮拽回；窗口过后再交回设备同步。取消/失焦/锁定（flush=false）没有末帧指令，立即交回。
    this._userOwned = false;
    this._holdUntil = flush ? performance.now() + this.holdMs : 0;
    clearInterval(this._timer);
    this._timer = 0;
    this.padEl.classList.remove('is-active');
    if (pointer !== null && this.padEl.hasPointerCapture(pointer)) this.padEl.releasePointerCapture(pointer);
  }

  destroy() {
    this._events.abort();
    this._finish(false);
  }
}
