/**
 * StackChan-OS 320x240 Robot Screen UI & Vector Dynamic Expressions Engine
 *
 * Shared across:
 *   1. Standalone 320x240 preview page (web/screen.html)
 *   2. Console 1:1 Screen Mirror canvas
 *   3. Three.js 3D Robot Head OLED CanvasTexture
 *
 * Design language: Apple Watch / Dieter Rams OLED micro-UI restraint —
 * deep obsidian glass (#060709), crisp tabular micro status bar, luminous
 * pure warm-white (#F6F8FC) procedural vector expressions as the undisputed hero.
 */

export const SCREEN_WIDTH = 320;
export const SCREEN_HEIGHT = 240;

export const EXPRESSIONS = Object.freeze([
  { id: 'neutral', label: '待机', en: 'Idle' },
  { id: 'greet', label: '打招呼', en: 'Greet' },
  { id: 'cute', label: '卖萌', en: 'Cute' },
  { id: 'shy', label: '害羞', en: 'Shy' },
  { id: 'think', label: '思考', en: 'Think' },
  { id: 'surprised', label: '惊讶', en: 'Surprised' },
  { id: 'nap', label: '困倦', en: 'Nap' },
  { id: 'dance', label: '跳舞', en: 'Dance' },
  { id: 'ai', label: 'AI 响应', en: 'AI' },
  { id: 'touch', label: '触控惊喜', en: 'Touch' },
  { id: 'offline', label: '离线待命', en: 'Offline' },
]);

const EXPR_ALIASES = {
  idle: 'neutral',
  happy: 'greet',
  wave: 'greet',
  hello: 'greet',
  kawaii: 'cute',
  blush: 'shy',
  embarrassed: 'shy',
  bashful: 'shy',
  thinking: 'think',
  sleep: 'nap',
  sleepy: 'nap',
  music: 'dance',
  listening: 'ai',
  speaking: 'ai',
  dizzy: 'surprised',
  safe: 'offline',
};

export function normalizeExpression(expr) {
  if (!expr || typeof expr !== 'string') return 'neutral';
  const key = expr.trim().toLowerCase();
  const mapped = EXPR_ALIASES[key] || key;
  return EXPRESSIONS.some((e) => e.id === mapped) ? mapped : 'neutral';
}

function lerp(a, b, t) {
  return a + (b - a) * t;
}

function clamp(v, lo, hi) {
  return Math.min(Math.max(v, lo), hi);
}

function drawRoundedRect(ctx, x, y, w, h, r) {
  const radius = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + w, y, x + w, y + h, radius);
  ctx.arcTo(x + w, y + h, x, y + h, radius);
  ctx.arcTo(x, y + h, x, y, radius);
  ctx.arcTo(x, y, x + w, y, radius);
  ctx.closePath();
}

export class StackChanScreenRenderer {
  constructor(canvas) {
    this.canvas = canvas || document.createElement('canvas');
    this.canvas.width = SCREEN_WIDTH;
    this.canvas.height = SCREEN_HEIGHT;
    this.ctx = this.canvas.getContext('2d', { alpha: false });

    this.state = {
      expression: 'neutral',
      battery: 87,
      charging: false,
      online: true,
      mode: 'online', // 'online' | 'safe' | 'offline'
      yaw: 0,
      pitch: 45,
      accentHex: '#8EC5FC',
    };

    // Animated spring values
    this._gazeX = 0;
    this._gazeY = 0;
    this._blink = 0;
    this._nextBlinkAt = performance.now() + 2600;
    this._blinkStartAt = 0;
    this._isBlinking = false;
    this._exprChangedAt = performance.now();
    this._externalImage = null;
    this._externalImageAt = 0;
    this._externalTimeoutMs = 3000;
  }

  setState(patch = {}) {
    if (patch.expression !== undefined) {
      const nextExpr = normalizeExpression(patch.expression);
      if (nextExpr !== this.state.expression) {
        this.state.expression = nextExpr;
        this._exprChangedAt = performance.now();
      }
    }
    if (patch.battery !== undefined && Number.isFinite(Number(patch.battery))) {
      this.state.battery = clamp(Math.round(Number(patch.battery)), 0, 100);
    }
    if (patch.charging !== undefined) {
      this.state.charging = Boolean(patch.charging);
    }
    if (patch.online !== undefined) {
      this.state.online = Boolean(patch.online);
      if (!this.state.online) this.state.mode = 'offline';
      else if (this.state.mode === 'offline') this.state.mode = 'online';
    }
    if (patch.mode !== undefined) {
      this.state.mode = patch.mode;
      this.state.online = patch.mode !== 'offline';
    }
    if (patch.yaw !== undefined && Number.isFinite(Number(patch.yaw))) {
      this.state.yaw = clamp(Number(patch.yaw), -128, 128);
    }
    if (patch.pitch !== undefined && Number.isFinite(Number(patch.pitch))) {
      this.state.pitch = clamp(Number(patch.pitch), 3, 87);
    }
    if (patch.accentHex && typeof patch.accentHex === 'string') {
      this.state.accentHex = patch.accentHex;
    }
  }

  setExternalImage(img) {
    this._externalImage = img;
    this._externalImageAt = performance.now();
  }

  clearExternalImage() {
    this._externalImage = null;
    this._externalImageAt = 0;
  }

  hasActiveExternalImage(nowMs = performance.now()) {
    return Boolean(this._externalImage && nowMs - this._externalImageAt < this._externalTimeoutMs);
  }

  render(nowMs = performance.now()) {
    const ctx = this.ctx;
    if (!ctx) return;

    // If live hardware raster mirror frame is active, draw it 1:1
    if (this.hasActiveExternalImage(nowMs)) {
      ctx.fillStyle = '#060709';
      ctx.fillRect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT);
      ctx.drawImage(this._externalImage, 0, 0, SCREEN_WIDTH, SCREEN_HEIGHT);
      return;
    }

    const t = nowMs / 1000;
    const expr = this.state.online ? this.state.expression : 'offline';

    // Smooth gaze tracking from yaw (-128..128) & pitch (3..87, center 45)
    let targetGazeX = (this.state.yaw / 128) * 22;
    let targetGazeY = -((this.state.pitch - 45) / 42) * 14;
    if (expr === 'think') {
      targetGazeX += 11 + Math.sin(t * 1.4) * 3;
      targetGazeY -= 8;
    } else if (expr === 'nap') {
      targetGazeX *= 0.2;
      targetGazeY = 6;
    }
    this._gazeX = lerp(this._gazeX, clamp(targetGazeX, -24, 24), 0.14);
    this._gazeY = lerp(this._gazeY, clamp(targetGazeY, -16, 16), 0.14);

    // Natural blink scheduling (disabled for closed/squint-only states)
    this.#updateBlink(nowMs, expr);

    // 1. Pure OLED black（老板红线：机身屏 100% 纯黑干净，只留表情；过渡灰 <5%）
    ctx.fillStyle = '#060709';
    ctx.fillRect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT);

    // 2. Hero vector expression（唯一常驻内容，居中，占比按红线几何）
    this.#drawFace(ctx, expr, t, nowMs);

    // 3. 常驻状态栏已按红线移除；仅保留低电告警（<15%）这一种例外轻提示。
    if (this.state.battery <= 15) {
      this.#drawHint(ctx, this.state.charging ? 'CHG' : 'BAT LOW');
    }
  }

  #updateBlink(nowMs, expr) {
    const canBlink = expr === 'neutral' || expr === 'cute' || expr === 'think' || expr === 'ai';
    if (!canBlink) {
      this._isBlinking = false;
      this._blink = lerp(this._blink, 0, 0.2);
      return;
    }
    if (!this._isBlinking && nowMs >= this._nextBlinkAt) {
      this._isBlinking = true;
      this._blinkStartAt = nowMs;
    }
    if (this._isBlinking) {
      const dur = 190;
      const p = (nowMs - this._blinkStartAt) / dur;
      if (p >= 1) {
        this._isBlinking = false;
        this._blink = 0;
        this._nextBlinkAt = nowMs + 2600 + Math.random() * 2800;
      } else {
        // Fast close (0..0.42), smooth open (0.42..1)
        this._blink = p < 0.42 ? Math.sin((p / 0.42) * (Math.PI / 2)) : Math.cos(((p - 0.42) / 0.58) * (Math.PI / 2));
      }
    }
  }

  #drawHint(ctx, text) {
    // 底部 2 秒轻提示胶囊（仅低电/点触，非常驻）
    ctx.save();
    ctx.font = '600 10px -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif';
    const w = ctx.measureText(text).width + 18;
    const x = (SCREEN_WIDTH - w) / 2;
    drawRoundedRect(ctx, x, 214, w, 16, 8);
    ctx.fillStyle = 'rgba(255, 255, 255, 0.07)';
    ctx.fill();
    ctx.fillStyle = this.state.battery <= 15 ? 'rgba(248, 113, 113, 0.9)' : 'rgba(235, 240, 248, 0.66)';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, SCREEN_WIDTH / 2, 222.5);
    ctx.restore();
  }

  #drawFace(ctx, expr, t, nowMs) {
    const breathY = Math.sin(t * 2.1) * 2.4;
    // 老板红线：表情居中放大。双眼横向 55%~65% 屏宽，五官纵向 45%~62% 屏高，
    // 质心对齐屏心 (160,120)；眨眼/眼神微动保留灵动。
    const cx = SCREEN_WIDTH / 2 + this._gazeX * 0.5;
    const cy = 118 + this._gazeY * 0.5 + breathY;
    const eyeSpan = 80;
    // 五官纵向锚点：眼线上移、嘴线下移，保证包围盒高度 ≥45% 屏高（run12: neutral 差 1px 起步）
    const eyeY = cy - 34;
    const mouthY = cy + 58;

    const ink = expr === 'offline' ? '#8B929E' : '#F6F8FC';

    ctx.save();

    // Dance or cute gentle head-bob rotation in 2D screen space
    if (expr === 'dance') {
      const wobble = Math.sin(t * 6.8) * 0.065;
      const bounce = Math.abs(Math.sin(t * 6.8)) * -7;
      ctx.translate(SCREEN_WIDTH / 2, 136 + bounce);
      ctx.rotate(wobble);
      ctx.translate(-SCREEN_WIDTH / 2, -136);
    } else if (expr === 'cute') {
      const tilt = Math.sin(t * 2.8) * 0.04;
      ctx.translate(SCREEN_WIDTH / 2, 136);
      ctx.rotate(tilt);
      ctx.translate(-SCREEN_WIDTH / 2, -136);
    } else if (expr === 'greet') {
      const hop = Math.sin(t * 5.2) * 3.5;
      ctx.translate(0, hop);
    }

    ctx.fillStyle = ink;
    ctx.strokeStyle = ink;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    // 红线：无任何 shadowBlur 光晕（锐利灵动，不做雾化）
    ctx.shadowBlur = 0;

    switch (expr) {
      case 'greet':
        this.#drawGreet(ctx, cx, eyeSpan, eyeY, mouthY, t);
        break;
      case 'cute':
        this.#drawCute(ctx, cx, eyeSpan, eyeY, mouthY, t);
        break;
      case 'shy':
        this.#drawShy(ctx, cx, eyeSpan, eyeY, mouthY, t);
        break;
      case 'think':
        this.#drawThink(ctx, cx, eyeSpan, eyeY, mouthY, t);
        break;
      case 'surprised':
        this.#drawSurprised(ctx, cx, eyeSpan, eyeY, mouthY, t);
        break;
      case 'nap':
        this.#drawNap(ctx, cx, eyeSpan, eyeY, mouthY, t);
        break;
      case 'dance':
        this.#drawDance(ctx, cx, eyeSpan, eyeY, mouthY, t);
        break;
      case 'ai':
        this.#drawAi(ctx, cx, eyeSpan, eyeY, mouthY, t);
        break;
      case 'touch':
        this.#drawTouch(ctx, cx, eyeSpan, eyeY, mouthY, t, nowMs);
        break;
      case 'offline':
        this.#drawOffline(ctx, cx, eyeSpan, eyeY, mouthY);
        break;
      case 'neutral':
      default:
        this.#drawNeutral(ctx, cx, eyeSpan, eyeY, mouthY);
        break;
    }

    ctx.restore();
  }


  #drawCapsuleEye(ctx, x, y, w, h, blinkAmount = 0, catchlight = true) {
    const openScale = Math.max(0.11, 1 - blinkAmount * 0.9);
    const eh = h * openScale;
    const ew = w + blinkAmount * 4;
    drawRoundedRect(ctx, x - ew / 2, y - eh / 2, ew, eh, Math.min(ew, eh) / 2);
    ctx.fill();

    if (catchlight && openScale > 0.45) {
      ctx.save();
      ctx.shadowBlur = 0;
      ctx.fillStyle = 'rgba(6, 7, 9, 0.16)';
      ctx.beginPath();
      ctx.arc(x + ew * 0.14, y - eh * 0.18, Math.min(ew, eh) * 0.14, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  }

  #drawNeutral(ctx, cx, eyeSpan, eyeY, mouthY) {
    this.#drawCapsuleEye(ctx, cx - eyeSpan, eyeY, 24, 34, this._blink, true);
    this.#drawCapsuleEye(ctx, cx + eyeSpan, eyeY, 24, 34, this._blink, true);

    // Restrained friendly subtle arc smile
    ctx.lineWidth = 4.6;
    ctx.beginPath();
    ctx.moveTo(cx - 20, mouthY - 1);
    ctx.quadraticCurveTo(cx, mouthY + 11, cx + 20, mouthY - 1);
    ctx.stroke();
  }

  #drawGreet(ctx, cx, eyeSpan, eyeY, mouthY, t) {
    ctx.lineWidth = 7.5;
    for (const dir of [-1, 1]) {
      const ex = cx + dir * eyeSpan;
      ctx.beginPath();
      ctx.arc(ex, eyeY + 10, 20, Math.PI * 1.15, Math.PI * 1.85);
      ctx.stroke();
    }

    // Warm friendly smile with gentle pulse
    const open = 15 + Math.sin(t * 5.2) * 2.5;
    ctx.lineWidth = 5.2;
    ctx.beginPath();
    ctx.moveTo(cx - 24, mouthY - 4);
    ctx.quadraticCurveTo(cx, mouthY + open, cx + 24, mouthY - 4);
    ctx.stroke();
  }

  #drawSparkle(ctx, x, y, r, color) {
    ctx.save();
    ctx.shadowBlur = 0;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(x, y - r);
    ctx.quadraticCurveTo(x + r * 0.16, y - r * 0.16, x + r, y);
    ctx.quadraticCurveTo(x + r * 0.16, y + r * 0.16, x, y + r);
    ctx.quadraticCurveTo(x - r * 0.16, y + r * 0.16, x - r, y);
    ctx.quadraticCurveTo(x - r * 0.16, y - r * 0.16, x, y - r);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  #drawSurprised(ctx, cx, eyeSpan, eyeY, mouthY, t) {
    // 惊讶：圆眼 + O 嘴，形态锐利一眼可辨（与 touch 的弹跳喜感区分：无腮红、更静态）
    const pop = 1 + Math.sin(t * 4.2) * 0.04;
    const r = 22 * pop;
    for (const dir of [-1, 1]) {
      const ex = cx + dir * eyeSpan;
      ctx.beginPath();
      ctx.arc(ex, eyeY - 2, r, 0, Math.PI * 2);
      ctx.fill();
      // 小高光
      ctx.save();
      ctx.shadowBlur = 0;
      ctx.fillStyle = 'rgba(6, 7, 9, 0.2)';
      ctx.beginPath();
      ctx.arc(ex + 5, eyeY - 7, 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
    ctx.lineWidth = 5;
    ctx.beginPath();
    ctx.ellipse(cx, mouthY + 6, 10, 14 * pop, 0, 0, Math.PI * 2);
    ctx.stroke();
  }

  #drawShy(ctx, cx, eyeSpan, eyeY, mouthY, t) {
    // 害羞（总监红线：无腮红）：微眯月牙 + 短抿嘴，靠形态而非色块表达。
    // 上下眼睑都画出来保证包围盒高度 ≥108px；眯合度带轻微波动显灵动。
    const squint = 0.55 + Math.sin(t * 1.6) * 0.08;
    ctx.lineWidth = 6.5;
    for (const dir of [-1, 1]) {
      const ex = cx + dir * eyeSpan;
      // 眯下的上眼睑弧
      ctx.beginPath();
      ctx.arc(ex, eyeY + 8, 20, Math.PI * 1.15, Math.PI * 1.85);
      ctx.stroke();
      // 下方留一道细缝（害羞但不闭眼）
      ctx.beginPath();
      ctx.arc(ex, eyeY - 12 + 20 * squint, 20, Math.PI * 0.2, Math.PI * 0.8);
      ctx.stroke();
    }
    // 短抿嘴（克制，不笑开）
    ctx.lineWidth = 4.5;
    ctx.beginPath();
    ctx.moveTo(cx - 16, mouthY + 4);
    ctx.quadraticCurveTo(cx, mouthY + 12, cx + 16, mouthY + 4);
    ctx.stroke();
  }

  #drawCute(ctx, cx, eyeSpan, eyeY, mouthY, t) {
    // 卖萌（总监红线：无腮红）：大椭圆眼 + 星光 + ω 猫笑。
    const openScale = Math.max(0.14, 1 - this._blink * 0.86);
    const rx = 20;
    const ry = 26 * openScale;
    const twinkle = 0.8 + Math.sin(t * 5.6) * 0.2;

    for (const dir of [-1, 1]) {
      const ex = cx + dir * eyeSpan;
      // Soft luminous rounded oval eye with subtle lower-edge cute curve
      ctx.beginPath();
      ctx.ellipse(ex, eyeY, rx, ry, 0, 0, Math.PI * 2);
      ctx.fill();

      if (openScale > 0.45) {
        // Gentle translucent pearlescent iris depth (avoiding dark cutout holes)
        ctx.save();
        ctx.shadowBlur = 0;
        ctx.fillStyle = 'rgba(182, 206, 238, 0.24)';
        ctx.beginPath();
        ctx.ellipse(ex, eyeY + 4 * openScale, rx * 0.66, ry * 0.56, 0, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }

    // Twin delicate 4-point sparkles beside outer eyes
    this.#drawSparkle(ctx, cx - eyeSpan - 27, eyeY - 14, 7.2 * twinkle, 'rgba(255, 240, 246, 0.88)');
    this.#drawSparkle(ctx, cx + eyeSpan + 28, eyeY - 12, 6.4 * (1.7 - twinkle), 'rgba(255, 240, 246, 0.82)');

    // Adorable cat-smile ω
    ctx.lineWidth = 4.6;
    ctx.beginPath();
    ctx.moveTo(cx - 20, mouthY + 2);
    ctx.quadraticCurveTo(cx - 10, mouthY + 13, cx, mouthY + 2);
    ctx.quadraticCurveTo(cx + 10, mouthY + 13, cx + 20, mouthY + 2);
    ctx.stroke();
  }

  #drawThink(ctx, cx, eyeSpan, eyeY, mouthY, t) {
    // Left eye open calm, right eye slightly narrowed/contemplative
    this.#drawCapsuleEye(ctx, cx - eyeSpan, eyeY + 1, 22, 30, this._blink, true);
    this.#drawCapsuleEye(ctx, cx + eyeSpan, eyeY - 2, 24, 21, this._blink * 0.6, false);

    // Subtle thoughtful brows
    ctx.lineWidth = 3.8;
    ctx.beginPath();
    ctx.moveTo(cx - eyeSpan - 14, eyeY - 24);
    ctx.quadraticCurveTo(cx - eyeSpan, eyeY - 28, cx - eyeSpan + 14, eyeY - 22);
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(cx + eyeSpan - 14, eyeY - 20);
    ctx.quadraticCurveTo(cx + eyeSpan, eyeY - 26, cx + eyeSpan + 14, eyeY - 26);
    ctx.stroke();

    // Small contemplative offset mouth
    ctx.lineWidth = 4.4;
    ctx.beginPath();
    ctx.moveTo(cx - 10, mouthY + 4);
    ctx.quadraticCurveTo(cx + 2, mouthY, cx + 14, mouthY + 5);
    ctx.stroke();

  }

  #drawNap(ctx, cx, eyeSpan, eyeY, mouthY, t) {
    // Gentle drooping closed eyelids (︶ ︶)
    ctx.lineWidth = 6;
    for (const dir of [-1, 1]) {
      const ex = cx + dir * eyeSpan;
      ctx.beginPath();
      ctx.arc(ex, eyeY - 2, 18, Math.PI * 0.16, Math.PI * 0.84);
      ctx.stroke();
    }

    // Soft rhythmic breathing mouth
    const r = 4.2 + Math.sin(t * 1.9) * 1.6;
    ctx.lineWidth = 3.5;
    ctx.beginPath();
    ctx.arc(cx, mouthY + 3, r, 0, Math.PI * 2);
    ctx.stroke();

    // Gently rising translucent Z glyphs
    ctx.save();
    ctx.shadowBlur = 0;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const glyphs = [
      { char: 'z', size: 12, offset: 0, baseX: 234 },
      { char: 'Z', size: 16, offset: 0.45, baseX: 252 },
      { char: 'z', size: 11, offset: 0.82, baseX: 266 },
    ];
    for (const g of glyphs) {
      const p = ((t * 0.36 + g.offset) % 1);
      const y = 96 - p * 44;
      const x = g.baseX + Math.sin(p * Math.PI * 2) * 5;
      const alpha = Math.sin(p * Math.PI) * 0.62;
      ctx.font = `600 ${g.size}px -apple-system, BlinkMacSystemFont, "SF Pro Display", sans-serif`;
      ctx.fillStyle = `rgba(218, 228, 245, ${alpha.toFixed(2)})`;
      ctx.fillText(g.char, x, y);
    }
    ctx.restore();
  }

  #drawDance(ctx, cx, eyeSpan, eyeY, mouthY, t) {
    // 跳舞：节拍弧眼 + 大 D 笑（节奏感由 drawFace 的 wobble/bounce 承担）。
    // 红线整改：腮红与角落均衡器竖线已按总监口径整块移除，只留纯白锐利五官。
    ctx.lineWidth = 8;
    for (const dir of [-1, 1]) {
      const ex = cx + dir * eyeSpan;
      ctx.beginPath();
      ctx.arc(ex, eyeY + 12, 20, Math.PI * 1.12, Math.PI * 1.88);
      ctx.stroke();
    }

    ctx.lineWidth = 4.8;
    ctx.beginPath();
    ctx.moveTo(cx - 30, mouthY - 2);
    ctx.quadraticCurveTo(cx, mouthY + 24, cx + 30, mouthY - 2);
    ctx.closePath();
    ctx.fill();
  }

  #drawAi(ctx, cx, eyeSpan, eyeY, mouthY, t) {
    // Attentive bright eyes
    this.#drawCapsuleEye(ctx, cx - eyeSpan, eyeY - 4, 24, 34, this._blink, true);
    this.#drawCapsuleEye(ctx, cx + eyeSpan, eyeY - 4, 24, 34, this._blink, true);

    // Restrained pearlescent harmonic voice wave bars (Apple/Siri restraint)
    ctx.save();
    ctx.shadowBlur = 0;
    const barCount = 9;
    const spacing = 10;
    const startX = cx - ((barCount - 1) * spacing) / 2;
    for (let i = 0; i < barCount; i++) {
      const dist = Math.abs(i - (barCount - 1) / 2);
      const env = Math.max(0.25, 1 - dist * 0.19);
      const amp = 4 + (Math.sin(t * 7.5 + i * 0.72) * 0.5 + 0.5) * 16 * env;
      const bx = startX + i * spacing;
      ctx.fillStyle = i % 2 === 0 ? '#E8F2FF' : '#9CCAFD';
      drawRoundedRect(ctx, bx - 2.2, mouthY + 2 - amp / 2, 4.4, amp, 2.2);
      ctx.fill();
    }
    ctx.restore();
  }

  #drawTouch(ctx, cx, eyeSpan, eyeY, mouthY, t, nowMs) {
    const elapsed = (nowMs - this._exprChangedAt) / 1000;
    const pop = 1 + Math.exp(-elapsed * 5) * Math.sin(elapsed * 22) * 0.14;
    const r = 17.5 * pop;
    for (const dir of [-1, 1]) {
      const ex = cx + dir * eyeSpan;
      ctx.beginPath();
      ctx.arc(ex, eyeY, r, 0, Math.PI * 2);
      ctx.fill();

      ctx.save();
      ctx.shadowBlur = 0;
      ctx.fillStyle = 'rgba(182, 206, 238, 0.22)';
      ctx.beginPath();
      ctx.arc(ex, eyeY + 3, r * 0.56, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }

    // Small delighted 'o' mouth
    ctx.lineWidth = 4.4;
    ctx.beginPath();
    ctx.ellipse(cx, mouthY + 5, 8.5, 10.5 * pop, 0, 0, Math.PI * 2);
    ctx.stroke();
  }

  #drawOffline(ctx, cx, eyeSpan, eyeY, mouthY) {
    // 半垂但仍可辨的眼（加高到 16px 以满足五官纵向 ≥45% 红线）
    this.#drawCapsuleEye(ctx, cx - eyeSpan, eyeY - 4, 24, 16, 0, false);
    this.#drawCapsuleEye(ctx, cx + eyeSpan, eyeY - 4, 24, 16, 0, false);

    ctx.lineWidth = 3.8;
    ctx.beginPath();
    ctx.moveTo(cx - 16, mouthY + 8);
    ctx.lineTo(cx + 16, mouthY + 8);
    ctx.stroke();
  }
}
