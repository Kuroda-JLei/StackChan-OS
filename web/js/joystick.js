/**
 * StackChan-OS Low-Latency Virtual Joystick
 *
 * - Native 60fps tactile thumb response via GPU transform3d
 * - Independent fixed-cadence 40Hz (25ms) command throttle timer (30-50Hz contract)
 * - touch-action: none + passive:false preventDefault() for zero iPhone Safari scroll/zoom
 * - Real-device angle reverse sync when not actively dragging
 * - Instant disconnect lock (data-disabled="true", aria-disabled="true")
 */

import { CENTER_POSE, DEFAULT_LIMITS, clamp, clampSafePose, getSafeBounds } from './protocol.js';

export class VirtualJoystick {
  constructor(padEl, knobEl, {
    cadenceHz = 40,
    onCommand = () => {},
    onVisualPose = () => {},
    onDragStateChange = () => {},
  } = {}) {
    this.padEl = padEl;
    this.knobEl = knobEl;
    this.cadenceMs = Math.round(1000 / clamp(cadenceHz, 30, 50)); // 40Hz -> 25ms
    this.onCommand = onCommand;
    this.onVisualPose = onVisualPose;
    this.onDragStateChange = onDragStateChange;

    this.limits = { ...DEFAULT_LIMITS };
    this.locked = false;
    this.isDragging = false;

    this._activeTouchId = null;
    this._activePointerId = null;
    this._nx = 0;
    this._ny = 0;
    this._latestPose = { ...CENTER_POSE };
    this._dirty = false;
    this._lastEmitAt = 0;
    this._emitTimer = null;

    this._bindEvents();
    this._renderThumb(0, 0, true);
  }

  setLimits(limits) {
    if (limits) {
      this.limits = limits;
    }
  }

  setLocked(locked, reason = '') {
    this.locked = Boolean(locked);
    this.padEl.dataset.disabled = this.locked ? 'true' : 'false';
    this.padEl.setAttribute('aria-disabled', this.locked ? 'true' : 'false');
    this.padEl.classList.toggle('is-locked', this.locked);
    if (reason) {
      this.padEl.dataset.lockReason = reason;
    } else {
      delete this.padEl.dataset.lockReason;
    }

    if (this.locked && this.isDragging) {
      this._endDrag(false);
    }
  }

  /**
   * Reverse-sync joystick thumb from incoming real-device telemetry angles
   * when the user is NOT actively dragging.
   */
  syncFromDevice(yaw, pitch) {
    if (this.isDragging) return;
    const bounds = getSafeBounds(this.limits);
    const yawSpan = Math.max(1, (bounds.yaw[1] - bounds.yaw[0]) / 2);
    const yawCenter = (bounds.yaw[0] + bounds.yaw[1]) / 2;
    const pitchSpan = Math.max(1, (bounds.pitch[1] - bounds.pitch[0]) / 2);
    const pitchCenter = CENTER_POSE.pitch;

    let nx = clamp((Number(yaw) - yawCenter) / yawSpan, -1, 1);
    let ny = clamp(-(Number(pitch) - pitchCenter) / pitchSpan, -1, 1);

    const dist = Math.hypot(nx, ny);
    if (dist > 1) {
      nx /= dist;
      ny /= dist;
    }

    this._nx = nx;
    this._ny = ny;
    this._renderThumb(nx, ny, true);
  }

  _poseFromNormalized(nx, ny) {
    const bounds = getSafeBounds(this.limits);
    const yawSpan = (bounds.yaw[1] - bounds.yaw[0]) / 2;
    const yawCenter = (bounds.yaw[0] + bounds.yaw[1]) / 2;
    const pitchSpan = Math.min(CENTER_POSE.pitch - bounds.pitch[0], bounds.pitch[1] - CENTER_POSE.pitch);

    const rawYaw = yawCenter + nx * yawSpan;
    const rawPitch = CENTER_POSE.pitch - ny * pitchSpan;
    return clampSafePose(rawYaw, rawPitch, this.limits);
  }

  _updateFromClientPoint(clientX, clientY) {
    const rect = this.padEl.getBoundingClientRect();
    const radius = Math.max(1, rect.width / 2);
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;

    let nx = (clientX - cx) / radius;
    let ny = (clientY - cy) / radius;
    const dist = Math.hypot(nx, ny);
    if (dist > 1) {
      nx /= dist;
      ny /= dist;
    }

    this._nx = nx;
    this._ny = ny;
    this._renderThumb(nx, ny, false);

    const pose = this._poseFromNormalized(nx, ny);
    this._latestPose = pose;
    this._dirty = true;
    this.onVisualPose(pose);
  }

  _renderThumb(nx, ny, smooth = false) {
    const padSize = this.padEl.clientWidth || 168;
    const knobSize = this.knobEl.clientWidth || 56;
    const maxOffset = Math.max(12, (padSize - knobSize) / 2 - 6);
    const tx = nx * maxOffset;
    const ty = ny * maxOffset;

    this.knobEl.classList.toggle('is-smooth', smooth);
    this.knobEl.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0)`;

    // Subtle directional tilt feedback on the track ring via CSS custom properties
    this.padEl.style.setProperty('--joy-x', nx.toFixed(3));
    this.padEl.style.setProperty('--joy-y', ny.toFixed(3));
  }

  _startDrag(clientX, clientY) {
    if (this.locked) return;
    this.isDragging = true;
    this.padEl.classList.add('is-active');
    this.onDragStateChange(true);

    this._updateFromClientPoint(clientX, clientY);
    this._flushCommand(false);

    if (this._emitTimer === null) {
      this._emitTimer = window.setInterval(() => {
        if (this.locked || !this.isDragging) return;
        this._flushCommand(false);
      }, this.cadenceMs);
    }
  }

  _endDrag(flushFinal = true) {
    if (flushFinal && !this.locked && this._dirty) {
      this._flushCommand(true);
    }
    this.isDragging = false;
    this._activeTouchId = null;
    this._activePointerId = null;
    this.padEl.classList.remove('is-active');
    if (this._emitTimer !== null) {
      window.clearInterval(this._emitTimer);
      this._emitTimer = null;
    }
    this.onDragStateChange(false);
  }

  _flushCommand(force = false) {
    if (this.locked || !this._dirty) return;
    const now = performance.now();
    if (!force && now - this._lastEmitAt < this.cadenceMs - 2) return;
    this._dirty = false;
    this._lastEmitAt = now;
    this.onCommand(this._latestPose);
  }

  _bindEvents() {
    // 1. Touch events (mobile Safari & Chrome CDP touch emulation)
    this.padEl.addEventListener(
      'touchstart',
      (e) => {
        e.preventDefault();
        if (this.locked) return;
        if (this._activeTouchId !== null) return;
        const touch = e.changedTouches[0];
        if (!touch) return;
        this._activeTouchId = touch.identifier;
        this._startDrag(touch.clientX, touch.clientY);
      },
      { passive: false },
    );

    this.padEl.addEventListener(
      'touchmove',
      (e) => {
        e.preventDefault();
        if (this.locked || !this.isDragging || this._activeTouchId === null) return;
        for (const touch of e.changedTouches) {
          if (touch.identifier === this._activeTouchId) {
            this._updateFromClientPoint(touch.clientX, touch.clientY);
            break;
          }
        }
      },
      { passive: false },
    );

    const onTouchEnd = (e) => {
      e.preventDefault();
      if (this._activeTouchId === null) return;
      for (const touch of e.changedTouches) {
        if (touch.identifier === this._activeTouchId) {
          this._endDrag(true);
          break;
        }
      }
    };
    this.padEl.addEventListener('touchend', onTouchEnd, { passive: false });
    this.padEl.addEventListener('touchcancel', onTouchEnd, { passive: false });

    // 2. Pointer events (Desktop Mouse / Trackpad / Pen — ignore touch to prevent duplicate handling)
    this.padEl.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'touch') return;
      if (e.button !== 0 || this.locked) return;
      e.preventDefault();
      this._activePointerId = e.pointerId;
      try {
        this.padEl.setPointerCapture?.(e.pointerId);
      } catch {
        // Synthetic pointer events have no browser-registered active pointer ID
      }
      this._startDrag(e.clientX, e.clientY);
    });

    this.padEl.addEventListener('pointermove', (e) => {
      if (e.pointerType === 'touch') return;
      if (!this.isDragging || e.pointerId !== this._activePointerId) return;
      e.preventDefault();
      this._updateFromClientPoint(e.clientX, e.clientY);
    });

    const onPointerEnd = (e) => {
      if (e.pointerType === 'touch') return;
      if (e.pointerId !== this._activePointerId) return;
      this._endDrag(true);
    };
    this.padEl.addEventListener('pointerup', onPointerEnd);
    this.padEl.addEventListener('pointercancel', onPointerEnd);
  }

  destroy() {
    if (this._emitTimer !== null) {
      window.clearInterval(this._emitTimer);
      this._emitTimer = null;
    }
  }
}
