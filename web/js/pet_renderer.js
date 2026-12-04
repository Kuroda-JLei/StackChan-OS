export const WIDTH = 320;
export const HEIGHT = 240;
export const EMOTIONS = Object.freeze([
  { id: 'neutral', label: '待机' }, { id: 'happy', label: '开心' },
  { id: 'thinking', label: '思考' }, { id: 'speaking', label: '回应' },
  { id: 'sleepy', label: '困倦' }, { id: 'surprised', label: '惊讶' },
  { id: 'sad', label: '委屈' }, { id: 'dizzy', label: '头晕' },
]);

// [rx, ry, mouthW, curve, open, gx, gy]
export const POSES = {
  neutral:   [12, 13, 26, 0, 0, 0, 0],
  happy:     [14, 10, 30, 5.5, 0, 0, -1],
  thinking:  [11, 12, 16, 0, 0, 6, -4],
  speaking:  [12, 13, 28, 2.8, 3, 0, 0],
  sleepy:    [13, 2.2, 16, 0.5, 0, 0, 2],
  surprised: [13, 17, 11, 0, 10, 0, -2],
  sad:       [11, 10, 20, -3.5, 0, 0, 3],
  dizzy:     [12, 12, 20, -1.5, 1, 0, 0],
};

const ALIASES = {
  greet: 'happy', cute: 'happy', shy: 'happy', touch: 'happy',
  think: 'thinking', ai: 'speaking', nap: 'sleepy', dance: 'happy', offline: 'neutral',
};

const follow = (a, b, dt, speed = 12) => a + (b - a) * (1 - Math.exp(-dt * speed));
const smooth = (x) => x * x * (3 - 2 * x);

export function normalizeEmotion(name) {
  const key = typeof name === 'string' ? name.toLowerCase().trim() : '';
  const mapped = ALIASES[key] || key;
  return Object.hasOwn(POSES, mapped) ? mapped : 'neutral';
}

export class StackChanFace {
  constructor(canvas, { now = () => performance.now(), random = Math.random } = {}) {
    canvas.width = WIDTH;
    canvas.height = HEIGHT;
    this.ctx = canvas.getContext('2d', { alpha: false });
    this.now = now;
    this.random = random;
    this.emotion = 'neutral';
    this.pose = [...POSES.neutral];
    this.last = now();
    this.blinkAt = this.last + 2200;
    this.blinkStart = -Infinity;
    this.level = 0;
    this.audio = 0;
    this.reactionUntil = 0;
    this.customPose = null;
    this.inkColor = '#f5f7fa';
    this.gaze = { x: 0, y: 0, tx: 0, ty: 0, next: this.last + 1600 };
  }

  setCustomPose(pose) {
    this.customPose = Array.isArray(pose) && pose.length === 7 ? [...pose] : null;
    return this;
  }

  setEyeSpan(span) {
    this.eyeSpan = Number.isFinite(Number(span)) ? Math.max(40, Math.min(86, Number(span))) : 64;
    return this;
  }

  blinkNow() {
    this.blinkStart = this.now();
    this.blinkAt = this.blinkStart + 2400;
    return this;
  }

  getPose() {
    return [...this.pose];
  }

  setInkColor(hex) {
    this.inkColor = typeof hex === 'string' && hex.trim() ? hex : '#f5f7fa';
    return this;
  }

  setEmotion(name) {
    this.emotion = normalizeEmotion(name);
    this.customPose = null;
    return this;
  }

  setSpeakingLevel(level) {
    this.level = Number.isFinite(level) ? Math.max(0, Math.min(1, level)) : 0;
    return this;
  }

  react(name = 'happy', duration = 1600) {
    this.reaction = normalizeEmotion(name);
    this.reactionUntil = this.now() + Math.max(0, Number.isFinite(duration) ? duration : 0);
    return this;
  }

  render(now = this.now()) {
    if (!Number.isFinite(now)) return this;
    const ctx = this.ctx;
    const dt = Math.max(0, Math.min(.1, (now - this.last) / 1000));
    this.last = now;
    const emotion = now < this.reactionUntil ? this.reaction : this.emotion;
    const target = this.customPose || POSES[emotion];
    this.pose = this.pose.map((value, i) => follow(value, target[i], dt));
    this.audio = follow(this.audio, emotion === 'speaking' ? this.level : 0, dt, 22);

    if (now >= this.blinkAt) {
      this.blinkStart = now;
      this.blinkAt = now + (this.random() < 0.2 ? 320 : 2200 + this.random() * 3200);
    }
    const phase = (now - this.blinkStart) / 180;
    const blink = phase >= 0 && phase < 1
      ? (phase < .34 ? 1 - smooth(phase / .34) : smooth((phase - .34) / .66))
      : 1;

    const gaze = this.gaze;
    if (now >= gaze.next) {
      gaze.tx = (this.random() - .5) * 6;
      gaze.ty = (this.random() - .5) * 3;
      gaze.next = now + 1600 + this.random() * 2200;
    }
    gaze.x = follow(gaze.x, gaze.tx, dt, 6);
    gaze.y = follow(gaze.y, gaze.ty, dt, 6);

    const [rx, ry, mouthW, curve, open, gx, gy] = this.pose;
    const y = 96 + gaze.y + gy;
    const ink = this.inkColor || '#f5f7fa';
    const eyeSpan = this.eyeSpan || 64;

    ctx.globalAlpha = 1;
    ctx.fillStyle = '#090a0d';
    ctx.fillRect(0, 0, WIDTH, HEIGHT);

    ctx.fillStyle = ink;
    ctx.strokeStyle = ink;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    const h = Math.max(.1, blink);
    for (const [idx, cx] of [[0, 160 - eyeSpan], [1, 160 + eyeSpan]]) {
      const x = cx + gaze.x + gx;
      if (emotion === 'happy') {
        // Clean, cute upward-curved ^ ^ happy arcs
        ctx.lineWidth = 5.4;
        ctx.beginPath();
        ctx.moveTo(x - rx, y + 3);
        ctx.quadraticCurveTo(x, y - 14 * h, x + rx, y + 3);
        ctx.stroke();
      } else if (emotion === 'dizzy') {
        // Clean graphic > < or x x eyes
        ctx.lineWidth = 4.6;
        const s = 9;
        ctx.beginPath();
        ctx.moveTo(x - s, y - s); ctx.lineTo(x + s, y + s);
        ctx.moveTo(x + s, y - s); ctx.lineTo(x - s, y + s);
        ctx.stroke();
      } else {
        // Clean, friendly solid OLED eye pills (no creepy dark pupil cutouts)
        const eyeH = (emotion === 'thinking' && idx === 1) ? ry * h * 0.78 : ry * h;
        ctx.beginPath();
        ctx.ellipse(x, y, rx, Math.max(1.8, eyeH), 0, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    // Friendly, clean mouth
    ctx.lineWidth = 4.5;
    const mouthOpen = open + this.audio * 7.5;
    const my = 152 + gaze.y * 0.3;
    ctx.beginPath();
    ctx.moveTo(160 - mouthW, my);
    ctx.quadraticCurveTo(160, my + curve * 2 - mouthOpen, 160 + mouthW, my);
    ctx.quadraticCurveTo(160, my + curve * 2 + mouthOpen, 160 - mouthW, my);
    ctx.closePath();
    if (mouthOpen > .3) ctx.fill();
    ctx.stroke();
    return this;
  }
}
