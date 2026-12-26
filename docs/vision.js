// Browser port of blockblast/vision.py: reads the 8x8 board and 3 tray pieces
// directly from an uploaded Block Blast screenshot via Canvas ImageData.

function median(arr) {
  if (!arr.length) return 0;
  const s = Float32Array.from(arr).sort();
  const mid = s.length >> 1;
  return s.length & 1 ? s[mid] : 0.5 * (s[mid - 1] + s[mid]);
}

function medianRGB(data, W, x0, y0, x1, y1) {
  const rs = [], gs = [], bs = [];
  for (let y = y0; y < y1; y++) {
    let idx = (y * W + x0) * 4;
    for (let x = x0; x < x1; x++, idx += 4) {
      rs.push(data[idx]);
      gs.push(data[idx + 1]);
      bs.push(data[idx + 2]);
    }
  }
  return [median(rs), median(gs), median(bs)];
}

function fitAxis(profile, cell, lo, hi) {
  const n = profile.length;
  let bestScore = -1e9;
  let bestOff = null;
  for (let off = lo; off < hi; off++) {
    const first = Math.round(off);
    const last = Math.round(off + 8 * cell);
    if (first < 1 || last >= n - 1) continue;
    let onSum = 0;
    for (let k = 0; k < 9; k++) {
      const p = Math.round(off + k * cell);
      onSum += Math.max(profile[p], profile[p - 1], profile[p + 1]);
    }
    let midSum = 0;
    for (let k = 0; k < 8; k++) {
      const m = Math.round(off + (k + 0.5) * cell);
      midSum += profile[m];
    }
    const sc = onSum / 9 - midSum / 8;
    if (sc > bestScore) {
      bestScore = sc;
      bestOff = off;
    }
  }
  return [bestScore, bestOff];
}

function computeNonBgRows(data, W, H) {
  const edgeW = Math.max(2, Math.floor(0.012 * W));
  const sx0 = Math.floor(0.06 * W);
  const sx1 = Math.floor(0.94 * W);
  const spanLen = Math.max(1, sx1 - sx0);
  const fsum = new Float64Array(H + 1);
  const rs = new Float32Array(edgeW);
  const gs = new Float32Array(edgeW);
  const bs = new Float32Array(edgeW);
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < edgeW; x++) {
      const idx = (y * W + x) * 4;
      rs[x] = data[idx];
      gs[x] = data[idx + 1];
      bs[x] = data[idx + 2];
    }
    const er = median(rs), eg = median(gs), eb = median(bs);
    let diff = 0;
    let idx = (y * W + sx0) * 4;
    for (let x = sx0; x < sx1; x++, idx += 4) {
      const d = Math.max(Math.abs(data[idx] - er), Math.abs(data[idx + 1] - eg), Math.abs(data[idx + 2] - eb));
      if (d > 22) diff++;
    }
    fsum[y + 1] = fsum[y] + diff / spanLen;
  }
  return fsum;
}

function fitRows(dx, dy, fsum, W, H, x0, cell) {
  const on = [];
  for (let k = 1; k < 8; k++) on.push(Math.round(x0 + k * cell));
  const mid = [];
  for (let k = 0; k < 8; k++) mid.push(Math.round(x0 + (k + 0.5) * cell));

  const csum = new Float64Array(H + 1);
  for (let y = 0; y < H; y++) {
    const rowOff = y * (W - 1);
    let onMean = 0;
    for (let i = 0; i < on.length; i++) {
      const p = on[i];
      const a = p > 0 ? dx[rowOff + p - 1] : 0;
      const b = p < W - 1 ? dx[rowOff + p] : 0;
      const c = p + 1 < W - 1 ? dx[rowOff + p + 1] : 0;
      onMean += Math.max(a, b, c);
    }
    let midMean = 0;
    for (let i = 0; i < mid.length; i++) {
      const p = Math.min(W - 2, Math.max(0, mid[i]));
      midMean += dx[rowOff + p];
    }
    csum[y + 1] = csum[y] + (onMean / on.length - midMean / mid.length);
  }

  const px0 = Math.max(0, Math.floor(x0 + 0.1 * cell));
  const px1 = Math.min(W, Math.floor(x0 + 7.9 * cell));
  const plen = Math.max(1, px1 - px0);
  const prof = new Float32Array(H - 1);
  for (let y = 0; y < H - 1; y++) {
    let s = 0;
    const off = y * W;
    for (let x = px0; x < px1; x++) s += dy[off + x];
    prof[y] = s / plen;
  }

  const lo = Math.max(1, Math.floor(0.04 * H));
  const hi = Math.floor(0.96 * H - 8 * cell);
  let bestScore = -1e9;
  let bestY0 = null;
  for (let off = lo; off < hi; off++) {
    const y8 = Math.round(off + 8 * cell);
    if (y8 >= H - 2) continue;
    let onS = 0, midS = 0, rowsS = 0;
    let prevL = Math.round(off);
    for (let k = 0; k < 9; k++) {
      const l = Math.round(off + k * cell);
      onS += Math.max(prof[l], prof[l - 1], prof[l + 1]);
      if (k > 0) {
        const span = Math.max(1, l - prevL);
        const avg = (csum[l] - csum[prevL]) / span;
        rowsS += Math.max(-10, Math.min(4, avg));
        prevL = l;
      }
      if (k < 8) {
        const m = Math.round(off + (k + 0.5) * cell);
        midS += prof[m];
      }
    }
    const l0 = Math.round(off);
    const inside = (fsum[y8] - fsum[l0]) / Math.max(1, y8 - l0);
    const sc = (onS / 9 - midS / 8) + rowsS + 15 * inside;
    if (sc > bestScore) {
      bestScore = sc;
      bestY0 = off;
    }
  }
  return [bestScore, bestY0];
}

function fitCols(dx, W, y0, cell, x0) {
  const y1 = Math.min(Math.floor(y0 + 8 * cell), Math.floor(dx.length / (W - 1)));
  const band = new Float32Array(W - 1);
  const rows = Math.max(1, y1 - y0);
  for (let y = y0; y < y1; y++) {
    const off = y * (W - 1);
    for (let x = 0; x < W - 1; x++) band[x] += dx[off + x];
  }
  for (let x = 0; x < W - 1; x++) band[x] /= rows;

  let best = null;
  for (let c = cell - 2; c <= cell + 2.001; c += 0.1) {
    const [sc, off] = fitAxis(band, c, Math.max(1, Math.floor(x0 - 6)), Math.floor(x0 + 7));
    if (off !== null && (!best || sc > best[0])) best = [sc, off, c];
  }
  return best;
}

function findGrid(data, W, H) {
  const g = new Float32Array(W * H);
  for (let i = 0, j = 0; i < g.length; i++, j += 4) {
    g[i] = (data[j] + data[j + 1] + data[j + 2]) / 3;
  }
  const dx = new Float32Array((W - 1) * H);
  for (let y = 0; y < H; y++) {
    const ro = y * W;
    const doff = y * (W - 1);
    for (let x = 0; x < W - 1; x++) dx[doff + x] = Math.abs(g[ro + x + 1] - g[ro + x]);
  }
  const dy = new Float32Array(W * (H - 1));
  for (let y = 0; y < H - 1; y++) {
    const r0 = y * W, r1 = (y + 1) * W;
    for (let x = 0; x < W; x++) dy[r0 + x] = Math.abs(g[r1 + x] - g[r0 + x]);
  }
  const fsum = computeNonBgRows(data, W, H);
  const by0 = Math.floor(0.15 * H), by1 = Math.floor(0.85 * H);
  const band = new Float32Array(W - 1);
  for (let y = by0; y < by1; y++) {
    const off = y * (W - 1);
    for (let x = 0; x < W - 1; x++) band[x] += dx[off + x];
  }
  for (let x = 0; x < W - 1; x++) band[x] /= Math.max(1, by1 - by0);

  const cands = [];
  for (let cell = (W / 9) * 0.9; cell < (W / 9) * 1.08; cell += 0.25) {
    const lo = Math.max(1, Math.floor(W / 2 - 4 * cell - 0.3 * cell));
    const hi = Math.floor(W / 2 - 4 * cell + 0.3 * cell) + 1;
    const [sc, off] = fitAxis(band, cell, lo, hi);
    if (off !== null) cands.push([sc, off, cell]);
  }
  cands.sort((a, b) => b[0] - a[0]);
  const picked = [];
  for (const c of cands) {
    if (picked.every((p) => Math.abs(c[1] - p[1]) > 3 || Math.abs(c[2] - p[2]) > 1.5)) {
      picked.push(c);
      if (picked.length === 6) break;
    }
  }

  let best = null;
  for (const [, x0Init, cellInit] of picked) {
    let x0 = x0Init, cell = cellInit, y0 = null, xs = 0, ys = 0;
    for (let iter = 0; iter < 2; iter++) {
      [ys, y0] = fitRows(dx, dy, fsum, W, H, x0, cell);
      if (y0 === null) break;
      const col = fitCols(dx, W, y0, cell, x0);
      if (!col) { y0 = null; break; }
      [xs, x0, cell] = col;
    }
    if (y0 === null) continue;
    [ys, y0] = fitRows(dx, dy, fsum, W, H, x0, cell);
    if (y0 === null) continue;
    const total = ys + xs;
    if (!best || total > best[0]) best = [total, x0, y0, cell];
  }
  if (!best) throw new Error('Could not find the 8x8 board in this image.');
  return [best[1], best[2], best[3]];
}

function readBoard(data, W, grid) {
  const [x0, y0, cell] = grid;
  const center = [], top = [], bot = [], spread = [];
  for (let y = 0; y < 8; y++) {
    for (let x = 0; x < 8; x++) {
      const cx = x0 + x * cell, cy = y0 + y * cell;
      const patch = (fx0, fy0, fx1, fy1) => {
        const a = Math.floor(cx + fx0 * cell), b = Math.max(a + 1, Math.floor(cx + fx1 * cell));
        const c = Math.floor(cy + fy0 * cell), d = Math.max(c + 1, Math.floor(cy + fy1 * cell));
        return medianRGB(data, W, a, c, b, d);
      };
      center.push(patch(0.3, 0.3, 0.7, 0.7));
      top.push(patch(0.3, 0.1, 0.7, 0.16));
      bot.push(patch(0.3, 0.84, 0.7, 0.9));

      // Color spread inside cell center
      const a = Math.floor(cx + 0.3 * cell), b = Math.max(a + 1, Math.floor(cx + 0.7 * cell));
      const c = Math.floor(cy + 0.3 * cell), d = Math.max(c + 1, Math.floor(cy + 0.7 * cell));
      const count = (b - a) * (d - c);
      let sr = 0, sg = 0, sb = 0, sr2 = 0, sg2 = 0, sb2 = 0;
      for (let yy = c; yy < d; yy++) {
        let idx = (yy * W + a) * 4;
        for (let xx = a; xx < b; xx++, idx += 4) {
          const r = data[idx], g = data[idx + 1], bl = data[idx + 2];
          sr += r; sg += g; sb += bl;
          sr2 += r * r; sg2 += g * g; sb2 += bl * bl;
        }
      }
      const stdR = Math.sqrt(Math.max(0, sr2 / count - (sr / count) ** 2));
      const stdG = Math.sqrt(Math.max(0, sg2 / count - (sg / count) ** 2));
      const stdB = Math.sqrt(Math.max(0, sb2 / count - (sb / count) ** 2));
      spread.push(Math.max(stdR, stdG, stdB));
    }
  }

  const cand = [];
  for (let i = 0; i < 64; i++) {
    const flat = Math.max(Math.abs(top[i][0] - bot[i][0]), Math.abs(top[i][1] - bot[i][1]), Math.abs(top[i][2] - bot[i][2])) < 18;
    if (flat && spread[i] < 12) cand.push(center[i]);
  }
  let emptyRef = null;
  if (cand.length) {
    let bestC = -1;
    for (const c of cand) {
      let cnt = 0;
      for (const o of cand) {
        if (Math.max(Math.abs(o[0] - c[0]), Math.abs(o[1] - c[1]), Math.abs(o[2] - c[2])) < 16) cnt++;
      }
      if (cnt > bestC) { bestC = cnt; emptyRef = c; }
    }
  }

  let lo = 0, hi = 0;
  for (let i = 0; i < 64; i++) {
    const bevel = (top[i][0] + top[i][1] + top[i][2] - bot[i][0] - bot[i][1] - bot[i][2]) / 3;
    const dist = emptyRef
      ? Math.max(Math.abs(center[i][0] - emptyRef[0]), Math.abs(center[i][1] - emptyRef[1]), Math.abs(center[i][2] - emptyRef[2]))
      : 255;
    const filled = (bevel > 20 && dist > 20 && spread[i] < 25) || (dist > 45 && spread[i] < 14);
    if (filled) {
      if (i < 32) lo |= (1 << i);
      else hi |= (1 << (i - 32));
    }
  }
  return [lo >>> 0, hi >>> 0];
}

function findRuns(mask) {
  const out = [];
  let start = null;
  for (let i = 0; i < mask.length; i++) {
    if (mask[i] && start === null) start = i;
    else if (!mask[i] && start !== null) { out.push([start, i]); start = null; }
  }
  if (start !== null) out.push([start, mask.length]);
  return out;
}

function mergeRuns(runs, gap) {
  const out = [];
  for (const r of runs) {
    if (out.length && r[0] - out[out.length - 1][1] < gap) out[out.length - 1][1] = r[1];
    else out.push([r[0], r[1]]);
  }
  return out;
}

function readTray(data, W, H, grid) {
  const [, y0, cell] = grid;
  const top = Math.floor(y0 + 8 * cell + 0.35 * cell);
  const bot = Math.min(H, Math.floor(y0 + 8 * cell + 4.2 * cell));
  if (bot - top < cell) throw new Error('No room for the tray below the board.');
  const stripW = Math.max(2, Math.floor(0.03 * W));
  const rs = [], gs = [], bs = [];
  for (let y = top; y < bot; y++) {
    for (let x = 0; x < stripW; x++) {
      let i = (y * W + x) * 4;
      rs.push(data[i]); gs.push(data[i + 1]); bs.push(data[i + 2]);
      i = (y * W + (W - 1 - x)) * 4;
      rs.push(data[i]); gs.push(data[i + 1]); bs.push(data[i + 2]);
    }
  }
  const tbg = [median(rs), median(gs), median(bs)];
  const th = bot - top;
  const mask = new Uint8Array(th * W);
  for (let y = 0; y < th; y++) {
    for (let x = 0; x < W; x++) {
      const i = ((top + y) * W + x) * 4;
      const d = Math.max(Math.abs(data[i] - tbg[0]), Math.abs(data[i + 1] - tbg[1]), Math.abs(data[i + 2] - tbg[2]));
      if (d > 22) mask[y * W + x] = 1;
    }
  }

  const boxes = [];
  for (let slot = 0; slot < 3; slot++) {
    const a = Math.floor((slot * W) / 3);
    const b = Math.floor(((slot + 1) * W) / 3);
    const sw = b - a;
    let sum = 0;
    const rowHit = new Uint8Array(th);
    const colHit = new Uint8Array(sw);
    for (let y = 0; y < th; y++) {
      let rc = 0;
      for (let x = 0; x < sw; x++) {
        if (mask[y * W + a + x]) { sum++; rc++; }
      }
      if (rc / sw > 0.02) rowHit[y] = 1;
    }
    for (let x = 0; x < sw; x++) {
      let cc = 0;
      for (let y = 0; y < th; y++) if (mask[y * W + a + x]) cc++;
      if (cc / th > 0.02) colHit[x] = 1;
    }
    if (sum < (0.15 * cell) ** 2) { boxes.push(null); continue; }
    const rRuns = mergeRuns(findRuns(rowHit), 0.15 * cell);
    const cRuns = mergeRuns(findRuns(colHit), 0.15 * cell);
    if (!rRuns.length || !cRuns.length) { boxes.push(null); continue; }
    const ry = rRuns.reduce((m, r) => (r[1] - r[0] > m[1] - m[0] ? r : m));
    const rx = cRuns.reduce((m, r) => (r[1] - r[0] > m[1] - m[0] ? r : m));
    boxes.push([a + rx[0], top + ry[0], a + rx[1], top + ry[1]]);
  }

  const found = boxes.filter(Boolean);
  if (!found.length) throw new Error('No tray pieces found below the board.');

  let best = null;
  for (let t = 0.42 * cell; t < 0.485 * cell; t += 0.0025 * cell) {
    let err = 0;
    for (const p of found) {
      for (const size of [p[2] - p[0], p[3] - p[1]]) {
        const k = (size - 0.08 * t) / t;
        err += Math.abs(k - Math.round(k)) + (Math.round(k) > 5 ? 5 : 0);
      }
    }
    if (!best || err < best[0] - 1e-9 || (Math.abs(err - best[0]) < 1e-9 && Math.abs(t - 0.45 * cell) < Math.abs(best[1] - 0.45 * cell))) {
      best = [err, t];
    }
  }
  const t = best[1];
  const out = [];
  for (const p of boxes) {
    if (!p) { out.push(null); continue; }
    const [px0, py0, px1, py1] = p;
    const w = Math.max(1, Math.round((px1 - px0 - 0.08 * t) / t));
    const h = Math.max(1, Math.round((py1 - py0 - 0.08 * t) / t));
    if (w > 5 || h > 5) throw new Error('A tray piece looks larger than 5x5 (mid-drag screenshot?).');
    const sx = (px1 - px0) / w, sy = (py1 - py0) / h;
    const vals = [];
    let topVal = 0;
    for (let yy = 0; yy < h; yy++) {
      for (let xx = 0; xx < w; xx++) {
        const cx = Math.floor(px0 + (xx + 0.5) * sx);
        const cy = Math.floor(py0 + (yy + 0.5) * sy);
        const r = Math.max(1, Math.floor(0.18 * sx));
        let acc = 0, cnt = 0;
        for (let y = Math.max(0, cy - r); y < Math.min(H, cy + r); y++) {
          for (let x = Math.max(0, cx - r); x < Math.min(W, cx + r); x++) {
            const idx = (y * W + x) * 4;
            acc += Math.max(Math.abs(data[idx] - tbg[0]), Math.abs(data[idx + 1] - tbg[1]), Math.abs(data[idx + 2] - tbg[2]));
            cnt++;
          }
        }
        const v = cnt ? acc / cnt : 0;
        vals.push([xx, yy, v]);
        if (v > topVal) topVal = v;
      }
    }
    const thresh = Math.max(18, 0.45 * topVal);
    const cells = vals.filter(([, , v]) => v > thresh).map(([x, y]) => [x, y]);
    if (!cells.length) { out.push(null); continue; }
    const mx = Math.min(...cells.map(([x]) => x));
    const my = Math.min(...cells.map(([, y]) => y));
    const norm = cells.map(([x, y]) => [x - mx, y - my]).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    out.push(norm);
  }
  return out;
}

export async function readScreenshotFile(file, pieceCatalog) {
  const bmp = await createImageBitmap(file);
  // Downscale very tall screenshots to max width 640 for instant browser decoding (<80 ms)
  const scale = bmp.width > 640 ? 640 / bmp.width : 1;
  const W = Math.round(bmp.width * scale);
  const H = Math.round(bmp.height * scale);
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(bmp, 0, 0, W, H);
  bmp.close?.();
  const { data } = ctx.getImageData(0, 0, W, H);

  const grid = findGrid(data, W, H);
  const [boardLo, boardHi] = readBoard(data, W, grid);
  const rawPieces = readTray(data, W, H, grid);

  // Map normalized cell tuples to catalog piece IDs
  const byKey = new Map();
  for (const p of pieceCatalog) {
    const cells = [];
    p.shape.forEach((row, y) => {
      for (let x = 0; x < row.length; x++) if (row[x] === '#') cells.push([x, y]);
    });
    cells.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const key = cells.map(([x, y]) => `${x},${y}`).join(';');
    if (!byKey.has(key)) byKey.set(key, p.id);
  }

  const pieceIds = rawPieces.map((cells) => {
    if (!cells) return null;
    const key = cells.map(([x, y]) => `${x},${y}`).join(';');
    return byKey.get(key) ?? null;
  });

  return { boardLo, boardHi, pieceIds };
}
