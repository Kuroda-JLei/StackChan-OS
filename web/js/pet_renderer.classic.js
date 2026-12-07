const WIDTH = 320;
const HEIGHT = 240;
const EMOTIONS = Object.freeze([
  { id: 'neutral', label: '待机' }, { id: 'happy', label: '开心' },
  { id: 'thinking', label: '思考' }, { id: 'speaking', label: '回应' },
  { id: 'sleepy', label: '困倦' }, { id: 'surprised', label: '惊讶' },
  { id: 'sad', label: '委屈' }, { id: 'dizzy', label: '头晕' },
  { id: 'shy', label: '害羞' }, { id: 'love', label: '喜爱' },
  { id: 'angry', label: '傲娇' }, { id: 'curious', label: '好奇' },
  { id: 'proud', label: '得意' }, { id: 'focused', label: '专注' },
]);

// [rx, ry, mouthW, curve, open, gx, gy] —— 与 firmware/main/display.cpp kPoses 逐项一致。
const POSES = {
  neutral:   [12, 13, 26, 0, 0, 0, 0],
  happy:     [14, 10, 34, 7, 0, 0, -1],
  thinking:  [11, 12, 16, 0, 0, 6, -4],
  speaking:  [12, 13, 28, 2.8, 5, 0, 0],
  sleepy:    [13, 3.6, 16, 0.5, 0, 0, 4],
  surprised: [13, 17, 11, 0, 10, 0, -2],
  sad:       [11, 9, 20, -4.8, 0, 0, 3],
  dizzy:     [12, 12, 20, -1.5, 1, 0, 0],
  shy:       [12, 9, 20, 4.5, 0, 0, 2],
  love:      [14, 14, 30, 8, 0, 0, -1],
  angry:     [12, 8, 18, -5, 0, 0, 0],
  curious:   [12, 15, 14, 0, 4, 4, -3],
  proud:     [13, 11, 32, 6.5, 0, 3, -1],
  focused:   [13, 8.5, 22, 1.5, 0, 0, 0],
};

const ALIASES = {
  greet: 'happy', cute: 'happy', touch: 'happy',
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
  return emotion === 'happy' || emotion === 'sleepy' || emotion === 'love' ? BLINK_SLOW : BLINK_FAST;
}

const follow = (a, b, dt, speed = 12) => a + (b - a) * (1 - Math.exp(-dt * speed));
const smooth = (x) => x * x * (3 - 2 * x);

// 7x6 像素爱心（同固件 kRows）：喜爱眼的桃心与摸头/害羞飘心共用同一份点阵。
const HEART_ROWS = [[1, 0], [2, 0], [4, 0], [5, 0], [0, 1], [1, 1], [2, 1], [3, 1], [4, 1], [5, 1], [6, 1],
  [0, 2], [1, 2], [2, 2], [3, 2], [4, 2], [5, 2], [6, 2],
  [1, 3], [2, 3], [3, 3], [4, 3], [5, 3], [2, 4], [3, 4], [4, 4], [3, 5]];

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
    // P4c：舵机跟随偏置（-1..1，正=头向右/向下），由 state 流/3D 头向驱动。
    this.gazeBias = { x: 0, y: 0 };
    // ?pure=1（screen_audit）时关闭情绪微装饰层（泪滴/Zzz/思考点/晕眩星）：
    // 装饰亮块会被审计的连通块选眼逻辑误当右眼，且 Zzz 侵入顶部 15% 亮带。
    this.decorations = true;
    // 3D 小屏可读性：描边/微装饰尺寸倍率（仅 chat.js 的贴图实例设为 1.7；屏显/审计实例保持 1）。
    this.strokeScale = 1;
    // P4d：装饰层（对齐固件 display.cpp 摸头腮红/爱心）——凑近贴贴/抚摸时由外部驱动。
    this.blushTarget = 0;
    this.blushLevel = 0;
    this.heartsOn = false;
  }

  setCustomPose(pose) {
    this.customPose = Array.isArray(pose) && pose.length === 7 ? [...pose] : null;
    return this;
  }

  setEyeSpan(span) {
    this.eyeSpan = Number.isFinite(Number(span)) ? Math.max(40, Math.min(86, Number(span))) : 64;
    return this;
  }

  /** 开关情绪微装饰层（审计裸屏用；默认开，聊天/屏显行为不变）。 */
  setDecorations(on) {
    this.decorations = on !== false;
    return this;
  }

  /** 小尺寸可读性：描边宽度与微装饰尺寸整体缩放（0.5–3，默认 1）。 */
  setStrokeScale(k) {
    const v = Number(k);
    this.strokeScale = Number.isFinite(v) ? Math.max(0.5, Math.min(3, v)) : 1;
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
    // 「立即眨眼」恒为干净的 180ms 闭合-睁开：惊讶也照眨（用户显式点击），
    // 不用 happy/sleepy 的 300ms 慢眨（半阖眼易被看成困倦/头晕）。
    this.startBlink(this.now(), BLINK_FAST);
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

  /** P4c：舵机/3D 头向跟随偏置（-1..1）。偏置有效时自动游离衰减到 22%。 */
  setGazeBias(x = 0, y = 0) {
    this.gazeBias.x = Number.isFinite(x) ? Math.max(-1, Math.min(1, x)) : 0;
    this.gazeBias.y = Number.isFinite(y) ? Math.max(-1, Math.min(1, y)) : 0;
    return this;
  }

  /** P4d：腮红浓度 0..1（害羞/抚摸），render 内淡入淡出。 */
  setBlush(level = 0) {
    this.blushTarget = Number.isFinite(level) ? Math.max(0, Math.min(1, level)) : 0;
    return this;
  }

  /** P4d：爱心升起装饰开关（凑近贴贴/抚摸期间）。 */
  setHearts(on = false) {
    this.heartsOn = Boolean(on);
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
    // P4c：头向偏置（±12/±7px）为主导；偏置有效时游离衰减到 22% 并暂停重掷。
    const bx = this.gazeBias.x, by = this.gazeBias.y;
    const bmag = Math.hypot(bx, by);
    const wanderK = bmag > 0.12 ? 0.22 : 1;
    if (bmag <= 0.12 && now >= gaze.next) {
      gaze.tx = (this.random() - .5) * GAZE.rangeX;
      gaze.ty = (this.random() - .5) * GAZE.rangeY;
      gaze.next = now + (this.random() < GAZE.chain
        ? GAZE.chainDelay
        : GAZE.holdMin + this.random() * GAZE.holdVar);
    }
    const gazeTx = Math.max(-14, Math.min(14, gaze.tx * wanderK + bx * 12));
    const gazeTy = Math.max(-8, Math.min(8, gaze.ty * wanderK + by * 7));
    const jump = Math.hypot(gazeTx - gaze.seenX, gazeTy - gaze.seenY);
    gaze.seenX = gazeTx;
    gaze.seenY = gazeTy;
    if (jump > GAZE.blinkJump) this.blinkOnChange(emotion);
    gaze.x = follow(gaze.x, gazeTx, dt, GAZE.speed);
    gaze.y = follow(gaze.y, gazeTy, dt, GAZE.speed);

    const [rx, ry, mouthW, curve, open, gx, gy] = this.pose;
    const y = 96 + gaze.y + gy;
    const ink = this.inkColor || '#f5f7fa';
    const eyeSpan = this.eyeSpan || 64;
    const sk = this.strokeScale || 1;
    // 微装饰（思考点/Zzz/晕眩星）只半幅跟随 strokeScale：3D 缩略屏 sk=1.7 时若等比放大，
    // 装饰会与眉毛/眼眶糊成白块（SDD-2026-12-07 §二-3）。上限 1.6 防越界。
    const dk = Math.min(1.6, 1 + (sk - 1) * 0.5);

    ctx.globalAlpha = 1;
    ctx.fillStyle = '#090a0d';
    ctx.fillRect(0, 0, WIDTH, HEIGHT);

    ctx.fillStyle = ink;
    ctx.strokeStyle = ink;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    const h = Math.max(.1, blink);
    const EYE = {
      neutral: 'capsule', happy: 'crescent', thinking: 'capsule', speaking: 'capsule',
      sleepy: 'lid', surprised: 'capsule', sad: 'tilt', dizzy: 'cross',
      shy: 'capsule', love: 'heart', angry: 'capsule', curious: 'capsule',
      proud: 'wink', focused: 'capsule',
    }[emotion];
    for (const [idx, cx] of [[0, 160 - eyeSpan], [1, 160 + eyeSpan]]) {
      const x = cx + gaze.x + gx;
      if (EYE === 'crescent') {
        // 开心向上弯眼 ^ ^
        ctx.lineWidth = 5.4 * sk;
        ctx.beginPath();
        ctx.moveTo(x - rx, y + 3);
        ctx.quadraticCurveTo(x, y - 14 * h, x + rx, y + 3);
        ctx.stroke();
      } else if (EYE === 'cross') {
        // 眩晕旋转感 X X 眼
        ctx.lineWidth = 4.6 * sk;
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
      } else if (EYE === 'lid') {
        // 困倦：垂坠的 ‿ 闭合眼皮（比胶囊扁更高识别度），眨眼时压平
        ctx.lineWidth = 5.2 * sk;
        ctx.beginPath();
        ctx.moveTo(x - rx, y - 1);
        ctx.quadraticCurveTo(x, y + 8 * (0.55 + 0.45 * h), x + rx, y - 1);
        ctx.stroke();
      } else if (EYE === 'tilt') {
        // 委屈八字微倾胶囊眼（外侧略下垂）
        const tilt = idx === 0 ? -0.34 : 0.34;
        ctx.beginPath();
        ctx.ellipse(x, y + 2, rx, Math.max(2, ry * h * 0.85), tilt, 0, Math.PI * 2);
        ctx.fill();
      } else if (EYE === 'heart') {
        // 喜爱：桃心眼（7x6 点阵，缩放到约 18×16px），眨眼时压扁
        const s = 2.6 * sk * (0.45 + 0.55 * h);
        ctx.beginPath();
        for (const [dx, dy] of HEART_ROWS) ctx.rect(x - 3.5 * s + dx * s, y - 3 * s + dy * s, s, s);
        ctx.fill();
      } else if (EYE === 'wink') {
        // 得意：左眼饱满胶囊，右眼眨成一条上扬弧
        if (idx === 0) {
          ctx.beginPath();
          ctx.ellipse(x, y, rx, Math.max(1.8, ry * h), 0, 0, Math.PI * 2);
          ctx.fill();
        } else {
          ctx.lineWidth = 5 * sk;
          ctx.beginPath();
          ctx.moveTo(x - rx, y + 1);
          ctx.quadraticCurveTo(x, y - 7 * h, x + rx, y + 1);
          ctx.stroke();
        }
      } else {
        // 饱满几何胶囊眼（thinking 大小眼；curious 右眼略小；surprised 由 ry 撑大）
        const eyeH = (emotion === 'thinking' && idx === 1) ? ry * h * 0.60
          : (emotion === 'curious' && idx === 1) ? ry * h * 0.72 : ry * h;
        const eyeY = (emotion === 'thinking' && idx === 0) ? y - 3 : y;
        ctx.beginPath();
        ctx.ellipse(x, eyeY, rx, Math.max(1.8, eyeH), 0, 0, Math.PI * 2);
        ctx.fill();
        if (emotion === 'focused') {
          // 专注：眼内一颗朝视线方向的暗瞳孔，「盯着看」一眼可辨
          ctx.save();
          ctx.fillStyle = '#090a0d';
          ctx.beginPath();
          ctx.arc(x + gaze.x * 0.25, eyeY + gaze.y * 0.2, Math.max(1.6, rx * 0.36), 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
        }
      }
    }

    // ---- 眉眼结构层：拉开 8 情绪在小尺寸下的 silhouette 差异 ----
    if (emotion === 'surprised' || emotion === 'thinking') {
      // 惊讶双眉高挑 / 思考单眉上挑（外侧上扬弧线）
      ctx.lineWidth = 4.2 * sk;
      for (const [idx, cx] of [[0, 160 - eyeSpan], [1, 160 + eyeSpan]]) {
        if (emotion === 'thinking' && idx === 0) continue;
        const x = cx + gaze.x + gx;
        const lift = emotion === 'thinking' ? 4 : 0;
        ctx.beginPath();
        ctx.moveTo(x - rx * 0.8, y - ry - 12 + lift);
        ctx.quadraticCurveTo(x, y - ry - 20 + lift, x + rx * 0.8, y - ry - 12 + lift);
        ctx.stroke();
      }
    } else if (emotion === 'sad') {
      // 委屈八字眉：内端下压
      ctx.lineWidth = 4.2 * sk;
      for (const [idx, cx] of [[0, 160 - eyeSpan], [1, 160 + eyeSpan]]) {
        const x = cx + gaze.x + gx;
        const inner = idx === 0 ? 1 : -1;
        ctx.beginPath();
        ctx.moveTo(x - rx * 0.9 * inner, y - ry - 8);
        ctx.lineTo(x + rx * 0.9 * inner, y - ry - 16);
        ctx.stroke();
      }
    } else if (emotion === 'sleepy') {
      // 困倦：上眼皮垂帘（眼睛上方一条下压的钝弧）
      ctx.lineWidth = 3.6 * sk;
      for (const cx of [160 - eyeSpan, 160 + eyeSpan]) {
        const x = cx + gaze.x + gx;
        ctx.beginPath();
        ctx.moveTo(x - rx, y - 10);
        ctx.quadraticCurveTo(x, y - 5, x + rx, y - 10);
        ctx.stroke();
      }
    } else if (emotion === 'angry') {
      // 傲娇：倒八字锐眉（内端下压、外端上挑），与委屈的八字眉正好相反
      ctx.lineWidth = 4.6 * sk;
      for (const [idx, cx] of [[0, 160 - eyeSpan], [1, 160 + eyeSpan]]) {
        const x = cx + gaze.x + gx;
        const inner = idx === 0 ? 1 : -1;
        ctx.beginPath();
        ctx.moveTo(x - rx * 0.95 * inner, y - ry - 15);
        ctx.lineTo(x + rx * 0.95 * inner, y - ry - 5);
        ctx.stroke();
      }
    } else if (emotion === 'curious' || emotion === 'proud') {
      // 好奇/得意：单侧挑眉（右眉上扬）
      ctx.lineWidth = 4.2 * sk;
      const x = 160 + eyeSpan + gaze.x + gx;
      ctx.beginPath();
      ctx.moveTo(x - rx * 0.8, y - ry - 12);
      ctx.quadraticCurveTo(x, y - ry - 22, x + rx * 0.8, y - ry - 12);
      ctx.stroke();
    }

    // ---- 情绪微装饰层：一眼可辨的锚点（泪滴 / Zzz / 思考点 / 晕眩星）----
    if (this.decorations && emotion === 'sad') {
      // 左眼下挂一滴摇晃的泪
      const tx = 160 - eyeSpan + gaze.x + gx + rx * 0.5;
      const ty = y + ry * h * 0.9 + 6 + Math.sin(now / 520) * 2.2;
      ctx.beginPath();
      ctx.moveTo(tx, ty - 5);
      ctx.quadraticCurveTo(tx + 5, ty + 2, tx, ty + 6);
      ctx.quadraticCurveTo(tx - 5, ty + 2, tx, ty - 5);
      ctx.fill();
    } else if (this.decorations && emotion === 'sleepy') {
      // 右上飘 Zzz（三颗错峰、渐隐渐现）
      ctx.save();
      ctx.fillStyle = ink;
      ctx.textBaseline = 'alphabetic';
      const zx = Math.min(160 + eyeSpan + gaze.x + gx + rx + 14 * dk, WIDTH - 4 - 32.7 * dk);
      for (let i = 0; i < 3; i++) {
        const ph = (now / 1400 + i * 0.33) % 1;
        ctx.globalAlpha = 0.35 + 0.55 * Math.sin(ph * Math.PI);
        const size = [13, 17, 21][i] * dk;
        ctx.font = `700 ${size}px system-ui, sans-serif`;
        ctx.fillText(['z', 'z', 'Z'][i], zx + i * 9 * dk, y - 22 - i * 16 * dk - ph * 4);
      }
      ctx.restore();
    } else if (this.decorations && emotion === 'thinking') {
      // 右上三颗思考点，逐个点亮。锚在右眼外上方：与眼眶、右眉保持 ≥18px 净距，
      // 且跟随眼神/情绪偏移（gx/gy），任何 gaze 都不会贴回眼睛。
      ctx.save();
      // 夹紧：表情库把眼距拉到 82 时，最右一颗点会越出 320 画布（复验实测右缘 325.9）。
      const bx = Math.min(160 + eyeSpan + gaze.x + gx + rx + 12 * dk, WIDTH - 4 - 27.2 * dk);
      const by = y - ry - 22 - 6 * dk;
      for (let i = 0; i < 3; i++) {
        const lit = ((now / 480) | 0) % 3;
        ctx.globalAlpha = i <= lit ? 0.95 : 0.3;
        ctx.beginPath();
        ctx.arc(bx + i * 12 * dk, by - i * 4 * dk, 3.2 * dk, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    } else if (this.decorations && emotion === 'dizzy') {
      // 头顶两颗绕行小星
      ctx.save();
      ctx.fillStyle = ink;
      for (let i = 0; i < 2; i++) {
        const a = now / 420 + i * Math.PI;
        const sx = 160 + Math.cos(a) * (eyeSpan + 14);
        const sy = y - ry - 20 + Math.sin(a) * 6;
        ctx.beginPath();
        ctx.arc(sx, sy, 3.4 * dk, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }

    // 嘴型：保留情绪弧度，同时叠加说话口型开合（voice_level）
    ctx.lineWidth = 4.5 * sk;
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

    // ---- P4d 装饰层：腮红 + 升起爱心（参数对齐固件 display.cpp 摸头段）----
    // 害羞/喜爱：腮红与爱心由表情自带（不靠外部摸头驱动）；审计裸屏 decorations=false 保持干净。
    const autoBlush = this.decorations && (emotion === 'shy' || emotion === 'love') ? 1 : 0;
    this.blushLevel = follow(this.blushLevel, Math.max(this.blushTarget, autoBlush), dt, 5);
    if (this.blushLevel > 0.02) {
      ctx.save();
      ctx.globalAlpha = Math.min(1, this.blushLevel) * 0.45;
      ctx.fillStyle = '#ff8fa3';
      for (const cx of [160 - eyeSpan + gaze.x, 160 + eyeSpan + gaze.x]) {
        ctx.beginPath();
        ctx.ellipse(cx, y + 24, 10, 5, 0, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }
    if (this.heartsOn || (this.decorations && (emotion === 'shy' || emotion === 'love'))) {
      // 7x6 像素爱心（同固件 kRows），两颗错峰升起：rise 循环 46px，>8px 才现身
      ctx.save();
      ctx.fillStyle = '#ff6b8a';
      const t = now / 1000;
      for (let i = 0; i < 2; i++) {
        const rise = (t * 26 + i * 23) % 46;
        const hx = 160 + (i === 0 ? -44 : 34) + Math.sin(t * 2 + i * 1.7) * 6;
        const hy = 74 - rise;
        if (hy <= 8) continue;
        ctx.globalAlpha = Math.min(1, rise / 10) * Math.min(1, (74 - 8 - rise) / 12 + 0.35);
        const s = 2.4 * sk;
        for (const [dx, dy] of HEART_ROWS) {
          ctx.fillRect(hx + dx * s, hy + dy * s, s, s);
        }
      }
      ctx.restore();
    }
    return this;
  }
}

globalThis.StackChanPet = { WIDTH, HEIGHT, EMOTIONS, POSES, GAZE, BLINK_FAST, BLINK_SLOW, blinkDurFor, normalizeEmotion, StackChanFace };
