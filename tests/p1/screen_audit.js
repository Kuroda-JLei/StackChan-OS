// 320x240 机身屏表情硬指标审计（对应老板两条口径）：
//   spec=video-ref（默认，老板参考视频风格）：近黑底、小白点眼、短横线嘴、无状态栏、眼距 25%~40%
//   spec=classic（旧口径，保留可回归）：双眼横向跨 55%~65%、五官高 45%~62%、纯黑 >50%
// 公共项：顶部 15% 无状态栏、居中、无灰雾光晕、静置有自然眨眼/微动、各情绪形态可区分。
// 口径（2026-12-06）：?pure=1 裸屏会关闭情绪微装饰层（pet_renderer.setDecorations(false)），
// 只审计五官几何——装饰亮块（泪滴/Zzz/思考点/晕眩星）是刻意的表情签名，不属于"状态栏"。
// 用法：node tests/p1/screen_audit.js --url http://127.0.0.1:8080/screen.html [--spec video-ref|classic] [--port 9430]
import { launchChrome, openPage, evalJs, sleepMs } from './cdp.js';

const q = (s) => JSON.stringify(s);
const rows = [];

function record(name, ok, detail) {
  rows.push({ name, ok, detail });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}: ${detail}`);
}

const METRICS = `(() => {
  const c = document.getElementById('screenCanvas');
  const ctx = c.getContext('2d');
  const W = c.width, H = c.height;
  const d = ctx.getImageData(0, 0, W, H).data;
  const L = (i) => 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
  const INK = 120;
  const areas = { ink: 0, mid: 0, dark: 0 };
  let minX = W, minY = H, maxX = -1, maxY = -1;
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const i = (y * W + x) * 4;
      const l = L(i);
      if (l > INK) { areas.ink++; if (x < minX) minX = x; if (x > maxX) maxX = x; if (y < minY) minY = y; if (y > maxY) maxY = y; }
      else if (l > 30) areas.mid++;
      else areas.dark++;
    }
  }
  const bandTop = Math.round(H * 0.15);
  let topMax = 0;
  for (let y = 0; y < bandTop; y++) for (let x = 0; x < W; x++) { const l = L((y * W + x) * 4); if (l > topMax) topMax = l; }
  // 背景亮度：四角 6x6 均值（避开五官）
  let corner = 0, n = 0;
  for (const [bx, by] of [[0, 0], [W - 6, 0], [0, H - 6], [W - 6, H - 6]]) {
    for (let y = by; y < by + 6; y++) for (let x = bx; x < bx + 6; x++) { corner += L((y * W + x) * 4); n++; }
  }
  // 连通块（L>INK）→ 取最大的两个当眼睛，其余用于找嘴
  const mask = new Uint8Array(W * H);
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) if (L((y * W + x) * 4) > INK) mask[y * W + x] = 1;
  const seen = new Uint8Array(W * H);
  const stack = new Int32Array(W * H);
  const blobs = [];
  for (let p0 = 0; p0 < mask.length; p0++) {
    if (!mask[p0] || seen[p0]) continue;
    let top = 0, area = 0, bMinX = W, bMaxX = -1, bMinY = H, bMaxY = -1;
    stack[top++] = p0; seen[p0] = 1;
    while (top > 0) {
      const p = stack[--top];
      const py = (p / W) | 0, px = p % W;
      area++;
      if (px < bMinX) bMinX = px; if (px > bMaxX) bMaxX = px;
      if (py < bMinY) bMinY = py; if (py > bMaxY) bMaxY = py;
      const nb = [p - 1, p + 1, p - W, p + W];
      for (const n of nb) {
        if (n < 0 || n >= mask.length || seen[n] || !mask[n]) continue;
        const npy = (n / W) | 0;
        if (Math.abs(n - p) === 1 && npy !== py) continue;
        seen[n] = 1; stack[top++] = n;
      }
    }
    if (area >= 6) blobs.push({ area, x: bMinX, y: bMinY, w: bMaxX - bMinX + 1, h: bMaxY - bMinY + 1 });
  }
  // 先认嘴（中线附近、眼睛高度以下），再从剩余块里取最左/最右当两只眼
  const cxOf = (b) => b.x + b.w / 2;
  const mouth = blobs.find((b) => Math.abs(cxOf(b) - W / 2) <= 14 && b.y >= 128 && (b.w >= 18 || (b.w <= 20 && b.h <= 24))) || null;
  const eyeBlobs = blobs.filter((b) => b !== mouth && b.w <= 38 && b.h <= 40 && b.y < 128).sort((a, b) => a.x - b.x);
  const eyes = eyeBlobs.length >= 2 ? [eyeBlobs[0], eyeBlobs[eyeBlobs.length - 1]] : eyeBlobs;
  const eyeSpan = eyes.length === 2 ? eyes[1].x + eyes[1].w - eyes[0].x : 0;
  const eyeGap = eyes.length === 2 ? eyes[1].x - (eyes[0].x + eyes[0].w) : 0;
  return {
    W, H, bandTop,
    topMax: Math.round(topMax),
    corner: +(corner / n).toFixed(1),
    inkPct: +(areas.ink / (W * H)).toFixed(4),
    midPct: +(areas.mid / (W * H)).toFixed(4),
    darkPct: +(areas.dark / (W * H)).toFixed(4),
    bbox: { x: minX, y: minY, w: maxX - minX + 1, h: maxY - minY + 1 },
    bboxC: { x: +((minX + maxX) / 2).toFixed(1), y: +((minY + maxY) / 2).toFixed(1) },
    blobs: blobs.slice(0, 6),
    eyes, eyeSpan, eyeGap,
    eyeDiam: eyes.length === 2 ? +((eyes[0].w + eyes[1].w) / 2).toFixed(1) : 0,
    mouth: mouth ? { w: mouth.w, h: mouth.h, y: mouth.y } : null,
    face: Boolean(window.stackchanFace),
    emotion: window.stackchanFace?.emotion ?? null,
  };
})()`;

const SIGNATURE = `(() => {
  const c = document.getElementById('screenCanvas');
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let sum = 0;
  for (let i = 0; i < d.length; i += 4) sum += d[i] + d[i + 1] * 2 + d[i + 2] * 3;
  return sum;
})()`;

const GRID = `(() => {
  const c = document.getElementById('screenCanvas');
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  const GX = 32, GY = 24, out = [];
  for (let gy = 0; gy < GY; gy++) {
    for (let gx = 0; gx < GX; gx++) {
      let sum = 0, n = 0;
      const x0 = Math.floor((gx * c.width) / GX), x1 = Math.floor(((gx + 1) * c.width) / GX);
      const y0 = Math.floor((gy * c.height) / GY), y1 = Math.floor(((gy + 1) * c.height) / GY);
      for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
        const i = (y * c.width + x) * 4;
        sum += 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
        n++;
      }
      out.push(Math.round(sum / Math.max(n, 1)));
    }
  }
  return out;
})()`;

// 窗口内多点采样：只取首尾两帧会撞上同一相位（眨眼/游离恰好回到原位）而误判静止。
// 每 stepMs 取一次签名，返回相对首帧的最大偏差；真正静止的脸各帧一致，偏差仍接近 0。
async function frameDiff(cdp, waitMs = 6000, stepMs = 250) {
  const first = await evalJs(cdp, SIGNATURE);
  const until = Date.now() + waitMs;
  let maxDiff = 0;
  while (Date.now() < until) {
    await sleepMs(Math.min(stepMs, Math.max(0, until - Date.now())));
    const cur = await evalJs(cdp, SIGNATURE);
    const d = Math.abs(cur - first);
    if (d > maxDiff) maxDiff = d;
  }
  return maxDiff;
}

function checkVideoRef(expr, s) {
  record(`${expr} 无顶部状态栏`, s.topMax <= 30, `顶部 15% 最大亮度 ${s.topMax}（阈值 <=30）`);
  record(`${expr} 近黑背景`, s.corner <= 24, `四角背景亮度 ${s.corner}（阈值 <=24）`);
  const centered = Math.abs(s.bboxC.x - s.W / 2) <= 12 && s.bboxC.y >= 90 && s.bboxC.y <= 160;
  record(`${expr} 五官居中`, centered, `包围盒 ${s.bbox.w}x${s.bbox.h} 中心 ${s.bboxC.x},${s.bboxC.y}（x±12, y 90-160）`);
  // pet-v2 口径（2026-12-06）：胶囊/弯月/惊讶大眼，眼距按外沿 40%~55%（与 fw_display_audit 一致）。
  const eyesOk = s.eyes.length === 2 && s.eyeSpan / s.W >= 0.40 && s.eyeSpan / s.W <= 0.55
    && s.eyeDiam >= 5 && s.eyeDiam <= 36 && Math.abs(s.eyes[0].w - s.eyes[1].w) <= 4;
  record(`${expr} 点眼距 40%-55%`, eyesOk,
    `眼距 ${s.eyeSpan}px=${(s.eyeSpan / s.W * 100).toFixed(0)}%，直径 ${s.eyeDiam}px，眼块 ${s.eyes.length}（阈值 128-176px / 5-36px / 左右等大）`);
  record(`${expr} 短横线嘴`, Boolean(s.mouth), s.mouth ? `嘴 ${s.mouth.w}x${s.mouth.h} @y${s.mouth.y}` : '未找到独立嘴形块');
  record(`${expr} 无灰雾光晕`, s.midPct < 0.05, `过渡灰 ${(s.midPct * 100).toFixed(1)}%（阈值 <5%）`);
}

function checkClassic(expr, s) {
  const sizeOk = s.eyeSpan / s.W >= 0.55 && s.eyeSpan / s.W <= 0.65 && s.bbox.h / s.H >= 0.45 && s.bbox.h / s.H <= 0.62;
  record(`${expr} 双眼占比 55-65% / 五官高 45-62%`, sizeOk,
    `双眼 ${(s.eyeSpan / s.W * 100).toFixed(0)}%（${s.eyeSpan}px），五官高 ${(s.bbox.h / s.H * 100).toFixed(1)}%（${s.bbox.h}px）`);
  record(`${expr} 无顶部状态栏`, s.topMax <= 30, `顶部 15% 最大亮度 ${s.topMax}`);
  record(`${expr} 纯黑背景无灰雾`, s.midPct < 0.05 && s.darkPct > 0.50,
    `过渡灰 ${(s.midPct * 100).toFixed(1)}%，近黑 ${(s.darkPct * 100).toFixed(1)}%`);
}

async function main() {
  const args = { url: null, port: 9430, spec: 'video-ref' };
  for (let i = 2; i < process.argv.length; i++) {
    if (process.argv[i] === '--url') args.url = process.argv[++i];
    else if (process.argv[i] === '--port') args.port = Number(process.argv[++i]);
    else if (process.argv[i] === '--spec') args.spec = process.argv[++i];
  }
  if (!args.url) {
    console.log('用法: node tests/p1/screen_audit.js --url <screen.html 地址> [--spec video-ref|classic] [--port 9430]');
    process.exit(2);
  }
  const base = args.url.split('?')[0];
  const chrome = await launchChrome({ port: args.port, headless: true });
  let cdp;
  try {
    const page = await openPage(chrome.port, `${base}?pure=1`, { width: 320, height: 240 });
    cdp = page.cdp;
    await sleepMs(700);
    const exprs = await evalJs(cdp, `(window.stackchanFace ? [...document.querySelectorAll('#emotions button')].map((b) => b.dataset.emotion) : [])`);
    if (!exprs.length) throw new Error('screen.html 未暴露 window.stackchanFace / 表情按钮');
    console.log(`[SPEC] ${args.spec}（表情 ${exprs.length} 种：${exprs.join('/')}）`);

    const stats = {};
    const grids = {};
    for (const expr of exprs) {
      await evalJs(cdp, `window.stackchanFace.setEmotion(${q(expr)})`);
      await sleepMs(420);
      stats[expr] = await evalJs(cdp, METRICS);
      const s = stats[expr];
      if (s.W !== 320 || s.H !== 240) record(`${expr} 画布原生 320x240`, false, `实际 ${s.W}x${s.H}`);
      if (args.spec === 'classic') checkClassic(expr, s);
      else checkVideoRef(expr, s);
      record(`${expr} 页面已切到该情绪`, s.emotion === expr, `stackchanFace.emotion=${s.emotion}`);
      grids[expr] = await evalJs(cdp, GRID);
    }

    record('画布原生 320x240', Object.values(stats).every((s) => s.W === 320 && s.H === 240),
      Object.values(stats).map((s) => `${s.W}x${s.H}`).filter((v, i, a) => a.indexOf(v) === i).join('/'));

    const blinkCandidates = ['neutral', 'happy', 'sleepy', 'thinking'].filter((e) => exprs.includes(e)).slice(0, 3);
    const blinks = {};
    for (const expr of blinkCandidates) {
      await evalJs(cdp, `window.stackchanFace.setEmotion(${q(expr)})`);
      await sleepMs(400);
      blinks[expr] = await frameDiff(cdp, 6000);
    }
    const still = Object.entries(blinks).filter(([, v]) => v < 200);
    record('自然眨眼/眼神微动', still.length === 0, Object.entries(blinks).map(([k, v]) => `${k} 6s 帧差 ${v}`).join(' / '));

    const dup = [];
    const CELL = 6;
    for (let i = 0; i < exprs.length; i++) {
      for (let j = i + 1; j < exprs.length; j++) {
        const a = grids[exprs[i]], b = grids[exprs[j]];
        if (!a || !b) continue;
        let changed = 0;
        for (let k = 0; k < a.length; k++) if (Math.abs(a[k] - b[k]) > CELL) changed++;
        if (changed < 4) dup.push(`${exprs[i]}~${exprs[j]}(${changed} 格)`);
      }
    }
    record('情绪区分鲜明', dup.length === 0, dup.length ? `雷同: ${dup.join(',')}` : `${exprs.length} 种情绪形态各异`);
  } catch (err) {
    record('运行器', false, `异常: ${err.message}`);
  } finally {
    try { cdp?.close(); await chrome.close(); } catch { /* ignore */ }
  }

  const failed = rows.filter((r) => !r.ok).length;
  console.log(JSON.stringify({ total: rows.length, failed }));
  process.exit(failed > 0 ? 1 : 0);
}

main().catch((e) => {
  console.error('[FAIL] 运行器异常:', e.message);
  process.exit(1);
});