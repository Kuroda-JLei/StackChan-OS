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
    this._events = new AbortController();
    const options = { signal: this._events.signal };
    pad.addEventListener('pointerdown', (event) => {
      if (this.locked || this._pointer !== null || event.button !== 0) return;
      event.preventDefault();
      this._pointer = event.pointerId;
      this.isDragging = true;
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
    const bounds = getSafeBounds(this.limits);
    const center = (bounds.yaw[0] + bounds.yaw[1]) / 2;
    const x = (yaw - center) / Math.max(1, (bounds.yaw[1] - bounds.yaw[0]) / 2);
    const y = (45 - pitch) / Math.max(1, Math.min(45 - bounds.pitch[0], bounds.pitch[1] - 45));
    this._draw(x, y, true);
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
