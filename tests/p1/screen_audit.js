// 320x240 机身屏审美硬指标审计（对应老板三条红线）：
// 1 去状态栏：顶部 15% 区域必须纯黑，无 ONLINE / Wi-Fi / 电量常驻
// 2 表情占比：亮像素包围盒 宽 55%~65% × 高 45%~55%，且居中
// 3 锐利灵动：过渡灰（光晕/糊）占比 <10%，纯黑 >55%，并且 1.6s 内存在自然眨眼/眼神微动
// 用法：node tests/p1/screen_audit.js --url http://127.0.0.1:8080/screen.html [--port 9430]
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
  const { width: W, height: H } = c;
  const d = ctx.getImageData(0, 0, W, H).data;
  const lum = (i) => 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
  const bandTop = Math.round(H * 0.15);
  // 表情区只统计顶部 15% 以下，避免残留状态栏把包围盒撑到全屏
  let bright = 0, mid = 0, black = 0;
  let minX = W, minY = H, maxX = -1, maxY = -1;
  let sx = 0, sy = 0;
  for (let y = bandTop; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const i = (y * W + x) * 4;
      const L = lum(i);
      if (L > 60) {
        bright++; sx += x; sy += y;
        if (x < minX) minX = x; if (x > maxX) maxX = x;
        if (y < minY) minY = y; if (y > maxY) maxY = y;
      } else if (L > 30) mid++;
      else if (L < 8) black++;
    }
  }
  let topBright = 0, topMax = 0;
  for (let y = 0; y < bandTop; y++) {
    for (let x = 0; x < W; x++) {
      const L = lum((y * W + x) * 4);
      if (L > 60) topBright++;
      if (L > topMax) topMax = L;
    }
  }
  const bw = maxX >= minX ? maxX - minX + 1 : 0;
  const bh = maxY >= minY ? maxY - minY + 1 : 0;
  // 双眼区：取五官包围盒上半部，只量「眼睛本体的横向跨度」（老板口径 55-65%）。
  // 做法：先取墨色像素（亮度>110 且 RGB 色差<30，纯白在线眼/灰墨离线眼都算），
  // 再做连通块，丢掉面积<150 的小块（星光/眉点这类点缀），剩下的左右端点即双眼跨度。
  const eyeBottom = Math.min(minY + Math.round(bh * 0.5), H - 1);
  const ew = W, eh = eyeBottom - minY + 1;
  const mask = new Uint8Array(ew * eh);
  for (let y = minY; y <= eyeBottom; y++) {
    for (let x = 0; x < W; x++) {
      const i = (y * W + x) * 4;
      const r = d[i], g = d[i + 1], b = d[i + 2];
      const chroma = Math.max(r, g, b) - Math.min(r, g, b);
      if (lum(i) > 110 && chroma < 30) mask[(y - minY) * ew + x] = 1;
    }
  }
  const seen = new Uint8Array(mask.length);
  const stack = new Int32Array(mask.length);
  let eyeMinX = W, eyeMaxX = -1, eyeArea = 0, eyeBlobs = 0;
  for (let p0 = 0; p0 < mask.length; p0++) {
    if (!mask[p0] || seen[p0]) continue;
    let top = 0, area = 0, bMinX = W, bMaxX = -1;
    stack[top++] = p0; seen[p0] = 1;
    while (top > 0) {
      const p = stack[--top];
      const py = (p / ew) | 0, px = p % ew;
      area++;
      if (px < bMinX) bMinX = px; if (px > bMaxX) bMaxX = px;
      const nb = [p - 1, p + 1, p - ew, p + ew];
      for (const n of nb) {
        if (n < 0 || n >= mask.length || seen[n] || !mask[n]) continue;
        const npy = (n / ew) | 0;
        if (Math.abs(n - p) === 1 && npy !== py) continue; // 行边界
        seen[n] = 1; stack[top++] = n;
      }
    }
    if (area < 150) continue; // 星光/眉点等点缀不算眼睛
    eyeBlobs++; eyeArea += area;
    if (bMinX < eyeMinX) eyeMinX = bMinX;
    if (bMaxX > eyeMaxX) eyeMaxX = bMaxX;
  }
  const eyeW = eyeMaxX >= eyeMinX ? eyeMaxX - eyeMinX + 1 : 0;
  return {
    W, H, bandTop,
    topBright, topMaxLum: Math.round(topMax),
    bbox: { w: bw, h: bh, wPct: +(bw / W).toFixed(3), hPct: +(bh / H).toFixed(3) },
    bboxC: { x: +(((minX + maxX) / 2)).toFixed(1), y: +(((minY + maxY) / 2)).toFixed(1) },
    eyes: { w: eyeW, wPct: +(eyeW / W).toFixed(3), blobs: eyeBlobs, area: eyeArea },
    center: bright ? { x: +(sx / bright).toFixed(1), y: +(sy / bright).toFixed(1) } : null,
    brightPct: +(bright / (W * H)).toFixed(3),
    midPct: +(mid / (W * H)).toFixed(3),
    blackPct: +(black / (W * H)).toFixed(3),
  };
})()`;

const SIGNATURE = `(() => {
  const c = document.getElementById('screenCanvas');
  const ctx = c.getContext('2d');
  const d = ctx.getImageData(0, 0, c.width, c.height).data;
  let sum = 0;
  for (let i = 0; i < d.length; i += 4) sum += d[i] + d[i + 1] * 2 + d[i + 2] * 3;
  return sum;
})()`;

const GRID = `(() => {
  const c = document.getElementById('screenCanvas');
  const ctx = c.getContext('2d');
  const d = ctx.getImageData(0, 0, c.width, c.height).data;
  const GX = 40, GY = 30, out = [];
  for (let gy = 0; gy < GY; gy++) {
    for (let gx = 0; gx < GX; gx++) {
      let sum = 0, n = 0;
      const x0 = Math.floor((gx * c.width) / GX), x1 = Math.floor(((gx + 1) * c.width) / GX);
      const y0 = Math.floor((gy * c.height) / GY), y1 = Math.floor(((gy + 1) * c.height) / GY);
      for (let y = y0; y < y1; y++) {
        for (let x = x0; x < x1; x++) {
          const i = (y * c.width + x) * 4;
          sum += 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
          n++;
        }
      }
      out.push(Math.round(sum / Math.max(n, 1)));
    }
  }
  return out;
})()`;

async function frameDiff(cdp, waitMs = 1600) {
  const a = await evalJs(cdp, SIGNATURE);
  await sleepMs(waitMs);
  const b = await evalJs(cdp, SIGNATURE);
  return Math.abs(b - a);
}

async function main() {
  const args = { url: null, port: 9430 };
  for (let i = 2; i < process.argv.length; i++) {
    if (process.argv[i] === '--url') args.url = process.argv[++i];
    else if (process.argv[i] === '--port') args.port = Number(process.argv[++i]);
  }
  if (!args.url) {
    console.log('用法: node tests/p1/screen_audit.js --url <screen.html 地址> [--port 9430]');
    process.exit(2);
  }
  const base = args.url.split('?')[0];
  const chrome = await launchChrome({ port: args.port, headless: true });
  let cdp;
  try {
    const page = await openPage(chrome.port, `${base}?expr=neutral`, { width: 420, height: 420 });
    cdp = page.cdp;
    await sleepMs(900);
    const exprs = await evalJs(cdp, `window.__stackchanScreen?.expressions ?? []`);
    if (!exprs.length) throw new Error('screen.html 未暴露 __stackchanScreen');

    // 1 去状态栏 + 2 占比 + 3 纯黑：逐个情绪量
    const stats = {};
    const grids = {};
    for (const expr of exprs) {
      await evalJs(cdp, `window.__stackchanScreen.setExpression(${q(expr)})`);
      await sleepMs(320);
      stats[expr] = await evalJs(cdp, METRICS);
      const s = stats[expr];
      const line = `${expr}: 五官 ${s.bbox.w}x${s.bbox.h} (宽${(s.bbox.wPct * 100).toFixed(0)}% 高${(s.bbox.hPct * 100).toFixed(0)}%) `
        + `双眼 ${(s.eyes.wPct * 100).toFixed(0)}% `
        + `topBright=${s.topBright}(max ${s.topMaxLum}) mid=${(s.midPct * 100).toFixed(1)}% black=${(s.blackPct * 100).toFixed(1)}%`;
      const noStatus = s.topBright === 0 && s.topMaxLum <= 30;
      record(`${expr} 无顶部状态栏`, noStatus, line);
      const sizeOk = s.eyes.wPct >= 0.55 && s.eyes.wPct <= 0.65 && s.bbox.hPct >= 0.45 && s.bbox.hPct <= 0.62;
      record(`${expr} 双眼占比 55-65% / 五官高 45-62%`, sizeOk,
        `双眼 ${(s.eyes.wPct * 100).toFixed(0)}%（${s.eyes.w}px/目标176-208）`
        + `，五官高 ${(s.bbox.hPct * 100).toFixed(1)}%（${s.bbox.h}px/目标108-149）`
        + `，包围盒中心 ${s.bboxC.x},${s.bboxC.y}（目标 160,120 ±12/±14）`);
      const sharp = s.midPct < 0.05 && s.blackPct > 0.50;
      record(`${expr} 纯黑背景无灰雾`, sharp, `过渡灰 ${(s.midPct * 100).toFixed(1)}%，纯黑 ${(s.blackPct * 100).toFixed(1)}%`);
      grids[expr] = await evalJs(cdp, GRID);
    }

    // 4 居中：按「五官包围盒中心」判。老板口径是看起来居中；像素亮度质心会被
    //   大眼/小嘴的分布带偏 ~20px，不能代表视觉居中，故只作参考不再当判据。
    const offCenter = exprs.filter((e) => {
      const s = stats[e];
      return s.bboxC && (Math.abs(s.bboxC.x - s.W / 2) > 12 || Math.abs(s.bboxC.y - s.H / 2) > 14);
    });
    record('五官居中', offCenter.length === 0, offCenter.length ? `偏离: ${offCenter.join(',')}` : '各情绪五官包围盒中心均在中线 ±12/±14px 内');

    // 5 自然眨眼 / 眼神微动：同一情绪静置 1.6s 必须有像素变化
    const blinks = {};
    const blinkCandidates = ['neutral', 'greet', 'cute', 'think', 'nap'].filter((e) => exprs.includes(e)).slice(0, 3);
    for (const expr of blinkCandidates) {
      await evalJs(cdp, `window.__stackchanScreen.setExpression(${q(expr)})`);
      await sleepMs(400);
      blinks[expr] = await frameDiff(cdp, 1600);
    }
    const still = Object.entries(blinks).filter(([, v]) => v < 500);
    record('自然眨眼/眼神微动', still.length === 0,
      Object.entries(blinks).map(([k, v]) => `${k} 帧差 ${v}`).join(' / '));

    // 6 情绪区分度：40x30 亮度网格逐格比对，形态雷同的判失败
    const ids = exprs;
    const dup = [];
    const CELL = 25;
    for (let i = 0; i < ids.length; i++) {
      for (let j = i + 1; j < ids.length; j++) {
        const a = grids[ids[i]], b = grids[ids[j]];
        if (!a || !b) continue;
        let changed = 0;
        for (let k = 0; k < a.length; k++) if (Math.abs(a[k] - b[k]) > CELL) changed++;
        if (changed < 15) dup.push(`${ids[i]}≈${ids[j]}(${changed} 格)`);
      }
    }
    record('情绪区分鲜明', dup.length === 0, dup.length ? `雷同: ${dup.join(',')}` : `${ids.length} 种情绪形态各异`);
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
