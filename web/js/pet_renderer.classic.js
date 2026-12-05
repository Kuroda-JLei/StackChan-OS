const WIDTH = 320;
const HEIGHT = 240;
const EMOTIONS = Object.freeze([
  { id: 'neutral', label: '待机' }, { id: 'happy', label: '开心' },
  { id: 'thinking', label: '思考' }, { id: 'speaking', label: '回应' },
  { id: 'sleepy', label: '困倦' }, { id: 'surprised', label: '惊讶' },
  { id: 'sad', label: '委屈' }, { id: 'dizzy', label: '头晕' },
]);

// [rx, ry, mouthW, curve, open, gx, gy]
const POSES = {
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

// 眼神层：扫视（快到位）+ 停顿（慢停留），眨眼与眼动/情绪切换耦合。
const GAZE = Object.freeze({
  speed: 35,        // 一阶阻尼速度：5px 跳变约 70ms 到位 90%
  rangeX: 10,       // 自动扫视横向幅度 ±5px
  rangeY: 6,        // 自动扫视纵向幅度 ±3px
  holdMin: 800,     // 停顿最短 0.8s
  holdVar: 1800,    // 停顿随机增量 -> 0.8~2.6s
  chain: 0.2,       // 20% 概率连环扫视
  chainDelay: 180,  // 连环扫视间隔
  blinkJump: 3,     // 目标跳变 >3px 才带一次眨眼
  blinkGuard: 400,  // 距上次眨眼 >400ms 才允许再眨，避免叠眨
});
const BLINK_FAST = 180;   // 普通情绪眨眼
const BLINK_SLOW = 300;   // 开心/困倦慢眨
const BLINK_NONE = 0;            // 惊讶不眨

function blinkDurFor(emotion) {
  if (emotion === 'surprised') return BLINK_NONE;
  return emotion === 'happy' || emotion === 'sleepy' ? BLINK_SLOW : BLINK_FAST;
}

const follow = (a, b, dt, speed = 12) => a + (b - a) * (1 - Math.exp(-dt * speed));
const smooth = (x) => x * x * (3 - 2 * x);

function normalizeEmotion(name) {
  const key = typeof name === 'string' ? name.toLowerCase().trim() : '';
  const mapped = ALIASES[key] || key;
  return Object.hasOwn(POSES, mapped) ? mapped : 'neutral';
}

class StackChanFace {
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
    this.blinkDur = BLINK_FAST;
    this.lastBlinkAt = -Infinity;
    this.level = 0;
    this.audio = 0;
    this.reactionUntil = 0;
    this.customPose = null;
    this.inkColor = '#f5f7fa';
    this.gaze = { x: 0, y: 0, tx: 0, ty: 0, next: this.last + 1600, seenX: 0, seenY: 0 };
  }

  setCustomPose(pose) {
    this.customPose = Array.isArray(pose) && pose.length === 7 ? [...pose] : null;
    return this;
  }

  setEyeSpan(span) {
    this.eyeSpan = Number.isFinite(Number(span)) ? Math.max(40, Math.min(86, Number(span))) : 64;
    return this;
  }

  /** 起一次眨眼；dur<=0 视为不眨。眨眼间隔：20% 概率连眨两下。 */
  startBlink(now = this.now(), dur = BLINK_FAST) {
    if (!(dur > 0)) return this;
    this.blinkStart = now;
    this.blinkDur = dur;
    this.lastBlinkAt = now;
    this.blinkAt = now + (this.random() < 0.2 ? 320 : 2200 + this.random() * 3200);
    return this;
  }

  /** 耦合眨眼：情绪切换/大眼跳时带一次；惊讶不眨（并清掉进行中的眨眼），400ms 内不叠眨。 */
  blinkOnChange(next) {
    const dur = blinkDurFor(next);
    if (!dur) {
      this.blinkStart = -Infinity;
      return this;
    }
    const now = this.now();
    if (now - this.lastBlinkAt < GAZE.blinkGuard) return this;
    return this.startBlink(now, dur);
  }

  blinkNow() {
    const dur = blinkDurFor(this.emotion);
    if (dur) this.startBlink(this.now(), dur);
    return this;
  }

  /** 外部事件让眼睛先看过去：目标按 ±5/±3px 夹紧，并冻结自动扫视 holdMs。 */
  lookAt(x, y = 0, holdMs = 1200) {
    const g = this.gaze;
    g.tx = Math.max(-GAZE.rangeX / 2, Math.min(GAZE.rangeX / 2, Number.isFinite(x) ? x : 0));
    g.ty = Math.max(-GAZE.rangeY / 2, Math.min(GAZE.rangeY / 2, Number.isFinite(y) ? y : 0));
    g.next = this.now() + Math.max(400, holdMs);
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
    const next = normalizeEmotion(name);
    const changed = next !== this.emotion;
    this.emotion = next;
    this.customPose = null;
    if (changed) this.blinkOnChange(next);
    return this;
  }

  setSpeakingLevel(level) {
    this.level = Number.isFinite(level) ? Math.max(0, Math.min(1, level)) : 0;
    return this;
  }

  react(name = 'happy', duration = 1600) {
    const next = normalizeEmotion(name);
    const changed = next !== this.reaction;
    this.reaction = next;
    this.reactionUntil = this.now() + Math.max(0, Number.isFinite(duration) ? duration : 0);
    if (changed) this.blinkOnChange(next);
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
    this.audio = follow(this.audio, this.level, dt, 24);

    const blinkDur = blinkDurFor(emotion);
    if (now >= this.blinkAt) {
      if (blinkDur) this.startBlink(now, blinkDur);
      else this.blinkAt = now + 1200 + this.random() * 2000;   // 惊讶：跳过这次眨眼
    }
    const phase = (now - this.blinkStart) / this.blinkDur;
    const blink = phase >= 0 && phase < 1
      ? (phase < .34 ? 1 - smooth(phase / .34) : smooth((phase - .34) / .66))
      : 1;

    const gaze = this.gaze;
    if (now >= gaze.next) {
      gaze.tx = (this.random() - .5) * GAZE.rangeX;
      gaze.ty = (this.random() - .5) * GAZE.rangeY;
      gaze.next = now + (this.random() < GAZE.chain
        ? GAZE.chainDelay
        : GAZE.holdMin + this.random() * GAZE.holdVar);
    }
    const jump = Math.hypot(gaze.tx - gaze.seenX, gaze.ty - gaze.seenY);
    gaze.seenX = gaze.tx;
    gaze.seenY = gaze.ty;
    if (jump > GAZE.blinkJump) this.blinkOnChange(emotion);
    gaze.x = follow(gaze.x, gaze.tx, dt, GAZE.speed);
    gaze.y = follow(gaze.y, gaze.ty, dt, GAZE.speed);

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
        // 开心向上弯眼 ^ ^
        ctx.lineWidth = 5.4;
        ctx.beginPath();
        ctx.moveTo(x - rx, y + 3);
        ctx.quadraticCurveTo(x, y - 14 * h, x + rx, y + 3);
        ctx.stroke();
      } else if (emotion === 'dizzy') {
        // 眩晕旋转感 X X 眼
        ctx.lineWidth = 4.6;
        const s = 9;
        const wob = Math.sin(now / 120 + idx * 1.4) * 0.16;
        ctx.save();
        ctx.translate(x, y);
        ctx.rotate(wob);
        ctx.beginPath();
        ctx.moveTo(-s, -s); ctx.lineTo(s, s);
        ctx.moveTo(s, -s); ctx.lineTo(-s, s);
        ctx.stroke();
        ctx.restore();
      } else if (emotion === 'sad') {
        // 委屈八字微倾胶囊眼（外侧略下垂）
        const tilt = idx === 0 ? -0.26 : 0.26;
        ctx.beginPath();
        ctx.ellipse(x, y + 2, rx, Math.max(2, ry * h * 0.85), tilt, 0, Math.PI * 2);
        ctx.fill();
      } else {
        // 饱满几何胶囊眼（thinking 呈大小眼思考态）
        const eyeH = (emotion === 'thinking' && idx === 1) ? ry * h * 0.72 : ry * h;
        const eyeY = (emotion === 'thinking' && idx === 0) ? y - 2 : y;
        ctx.beginPath();
        ctx.ellipse(x, eyeY, rx, Math.max(1.8, eyeH), 0, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    // 嘴型：保留情绪弧度，同时叠加说话口型开合（voice_level）
    ctx.lineWidth = 4.5;
    const mouthOpen = open + this.audio * 9.0;
    const my = 152 + gaze.y * 0.3;
    if (emotion === 'dizzy' && mouthOpen < 2.2) {
      // 晕眩波浪嘴
      ctx.beginPath();
      for (let i = 0; i <= 16; i++) {
        const u = i / 16;
        const mx = 160 - mouthW + mouthW * 2 * u;
        const waveY = my + Math.sin(u * Math.PI * 2.5 + now / 180) * 3.4;
        if (i === 0) ctx.moveTo(mx, waveY);
        else ctx.lineTo(mx, waveY);
      }
      ctx.stroke();
    } else {
      ctx.beginPath();
      ctx.moveTo(160 - mouthW, my);
      ctx.quadraticCurveTo(160, my + curve * 2 - mouthOpen, 160 + mouthW, my);
      ctx.quadraticCurveTo(160, my + curve * 2 + mouthOpen, 160 - mouthW, my);
      ctx.closePath();
      if (mouthOpen > .3) ctx.fill();
      ctx.stroke();
    }
    return this;
  }
}

globalThis.StackChanPet = { WIDTH, HEIGHT, EMOTIONS, POSES, GAZE, BLINK_FAST, BLINK_SLOW, blinkDurFor, normalizeEmotion, StackChanFace };
