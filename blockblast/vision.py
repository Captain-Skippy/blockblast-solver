"""Read the board and the three tray pieces from a Block Blast screenshot.

Works from proportions, not fixed pixel positions, so it should handle any phone resolution:
it finds the 8x8 board as the big square block of non-background color, fits the cell grid to
the edges inside it, then reads the tray below. Take the screenshot when the board is settled
(no line-clear animation, no "Good!"/"Great!" text over the board, no piece being dragged).
"""
from dataclasses import dataclass

import numpy as np
from PIL import Image


class VisionError(Exception):
    pass


ROWS = [255 << (8 * i) for i in range(8)]
COLS = [0x0101010101010101 << i for i in range(8)]


@dataclass
class Reading:
    board: int              # occupied cells, bit 8*y + x
    pieces: list            # per tray slot (left to right): tuple of (x, y) cells, or None if the slot is empty
    grid: tuple             # (x0, y0, cell) of the board in screenshot pixels
    tray_cell: float        # tray block size in pixels


def load(path):
    im = Image.open(path).convert('RGB')
    return np.asarray(im).astype(np.float32)


def _runs(mask):
    out, start = [], None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(mask)))
    return out


def _merge(runs, gap):
    """Join runs separated by less than `gap` (block edges and bevels can split a piece)."""
    out = []
    for r in runs:
        if out and r[0] - out[-1][1] < gap:
            out[-1] = (out[-1][0], r[1])
        else:
            out.append(r)
    return out


def _background(im):
    H, W, _ = im.shape
    strip = im[int(.25 * H):int(.95 * H), :max(2, int(.012 * W))].reshape(-1, 3)
    return np.median(strip, axis=0)


def _fit_axis(profile, cell, lo, hi):
    """Best offset in [lo, hi) for 9 grid lines spaced `cell` apart along `profile`, scored as the edge
    strength on the lines minus the strength halfway between them (cell middles are flat)."""
    n = len(profile)
    offs = np.arange(lo, hi)
    if len(offs) == 0:
        return -1e9, None
    on = np.rint(offs[:, None] + np.arange(9)[None, :] * cell).astype(int)
    ok = (on[:, 0] >= 1) & (on[:, -1] < n - 1)
    if not ok.any():
        return -1e9, None
    offs, on = offs[ok], on[ok]
    mid = np.rint(offs[:, None] + (np.arange(8)[None, :] + .5) * cell).astype(int)
    p3 = np.maximum(np.maximum(profile, np.roll(profile, 1)), np.roll(profile, -1))
    score = p3[on].mean(1) - profile[mid].mean(1)
    i = int(np.argmax(score))
    return float(score[i]), int(offs[i])


def _nonbg_rows(im):
    """Cumulative fraction, per row, of the middle 88% of the row that differs from the screen edge."""
    H, W, _ = im.shape
    edge = np.median(im[:, :max(2, int(.012 * W))], axis=1)
    span = im[:, int(.06 * W):int(.94 * W)]
    frac = (np.abs(span - edge[:, None, :]).max(2) > 22).mean(1)
    return np.concatenate([[0.0], np.cumsum(frac)])


def _fit_rows(im, dx, dy, fsum, x0, cell):
    """Best board top y0 for columns (x0, cell): 9 horizontal lines that line up with edges, 8 cell rows
    whose column lines carry vertical edges (score digits above the board line up with the horizontal
    lines by chance, but not with the columns), and rows that differ from the screen-edge background."""
    H, W, _ = im.shape
    on = [int(round(x0 + k * cell)) for k in range(1, 8)]
    mid = [int(round(x0 + (k + .5) * cell)) for k in range(8)]
    rowscore = (np.mean(np.stack([dx[:, p - 1:p + 2].max(1) for p in on]), axis=0)
                - np.mean(np.stack([dx[:, p] for p in mid]), axis=0))
    csum = np.concatenate([[0.0], np.cumsum(rowscore)])
    prof = dy[:, int(x0 + .1 * cell):int(x0 + 7.9 * cell)].mean(1)
    prof3 = np.maximum(np.maximum(prof, np.roll(prof, 1)), np.roll(prof, -1))
    offs = np.arange(max(1, int(.04 * H)), int(.96 * H - 8 * cell))
    if len(offs) == 0:
        return -1e9, None
    lines = np.rint(offs[:, None] + np.arange(9)[None, :] * cell).astype(int)
    mids = np.rint(offs[:, None] + (np.arange(8)[None, :] + .5) * cell).astype(int)
    fit = prof3[lines].mean(1) - prof[mids].mean(1)
    rows = np.clip((csum[lines[:, 1:]] - csum[lines[:, :-1]]) / np.maximum(1, lines[:, 1:] - lines[:, :-1]), -10, 4).sum(1)
    inside = (fsum[lines[:, 8]] - fsum[lines[:, 0]]) / np.maximum(1, lines[:, 8] - lines[:, 0])
    score = fit + rows + 15 * inside
    i = int(np.argmax(score))
    return float(score[i]), int(offs[i])


def _fit_cols(dx, y0, cell, x0):
    band = dx[y0:int(y0 + 8 * cell)].mean(0)
    best = None
    for c in np.arange(cell - 2, cell + 2.01, .1):
        sc, off = _fit_axis(band, c, max(1, int(x0 - 6)), int(x0 + 7))
        if off is not None and (best is None or sc > best[0]):
            best = (sc, off, float(c))
    return best


def find_grid(im, bg=None):
    """(x0, y0, cell): the top-left corner of the board's cell area and the cell size, in pixels.

    The board spans most of the screen width, so the cell is near width/9. Candidate columns come from
    fitting 9 vertical grid lines to the middle of the screen; each candidate gets the best rows, the
    columns are refit on those rows, and the best-scoring grid wins."""
    H, W, _ = im.shape
    g = im.mean(2)
    dx = np.abs(np.diff(g, axis=1))                    # vertical edges
    dy = np.abs(np.diff(g, axis=0))                    # horizontal edges
    fsum = _nonbg_rows(im)
    band = dx[int(.15 * H):int(.85 * H)].mean(0)
    cands = []
    for cell in np.arange(W / 9 * .9, W / 9 * 1.08, .25):
        lo, hi = int(W / 2 - 4 * cell - .3 * cell), int(W / 2 - 4 * cell + .3 * cell) + 1
        sc, off = _fit_axis(band, cell, max(1, lo), hi)
        if off is not None:
            cands.append((sc, off, float(cell)))
    cands.sort(reverse=True)
    picked = []
    for c in cands:
        if all(abs(c[1] - p[1]) > 3 or abs(c[2] - p[2]) > 1.5 for p in picked):
            picked.append(c)
        if len(picked) == 6:
            break
    best = None
    for _, x0, cell in picked:
        for _ in range(2):
            ys, y0 = _fit_rows(im, dx, dy, fsum, x0, cell)
            if y0 is None:
                break
            xs, x0, cell = _fit_cols(dx, y0, cell, x0)
        if y0 is None:
            continue
        ys, y0 = _fit_rows(im, dx, dy, fsum, x0, cell)
        total = ys + xs
        if best is None or total > best[0]:
            best = (total, x0, y0, cell)
    if best is None:
        raise VisionError('could not find the 8x8 board (is this a Block Blast game screen?)')
    return best[1], best[2], best[3]


def _cell_features(im, x0, y0, cell):
    """Per cell: center color, mean of a strip near the top, mean of a strip near the bottom."""
    feats = np.zeros((8, 8, 3, 3), np.float32)
    def patch(cx, cy, fx0, fy0, fx1, fy1):
        a, b = int(cx + fx0 * cell), int(cx + fx1 * cell)
        c, d = int(cy + fy0 * cell), int(cy + fy1 * cell)
        return np.median(im[c:max(d, c + 1), a:max(b, a + 1)].reshape(-1, 3), axis=0)
    for y in range(8):
        for x in range(8):
            cx, cy = x0 + x * cell, y0 + y * cell
            feats[y, x, 0] = patch(cx, cy, .3, .3, .7, .7)
            feats[y, x, 1] = patch(cx, cy, .3, .1, .7, .16)
            feats[y, x, 2] = patch(cx, cy, .3, .84, .7, .9)
    return feats


def read_board(im, grid):
    x0, y0, cell = grid
    f = _cell_features(im, x0, y0, cell)
    center, top, bottom = f[..., 0, :], f[..., 1, :], f[..., 2, :]
    spread = np.zeros((8, 8), np.float32)       # color spread inside the cell's face
    for y in range(8):
        for x in range(8):
            a, b = int(x0 + (x + .3) * cell), int(x0 + (x + .7) * cell)
            c, d = int(y0 + (y + .3) * cell), int(y0 + (y + .7) * cell)
            spread[y, x] = im[c:d, a:b].std(axis=(0, 1)).max()
    # Blocks are bevelled (lighter top edge, darker bottom edge) with a flat face.
    # Empty cells are flat. Floating text ("Great!") is neither: its face is not uniform.
    bevel = top.mean(-1) - bottom.mean(-1)
    flat = np.abs(top - bottom).max(-1) < 18
    cand = center[flat & (spread < 12)]
    empty_ref = None
    if len(cand):
        counts = [(np.abs(cand - c).max(-1) < 16).sum() for c in cand]
        empty_ref = cand[int(np.argmax(counts))]
    board = 0
    for y in range(8):
        for x in range(8):
            dist = 255.0 if empty_ref is None else float(np.abs(center[y, x] - empty_ref).max())
            uniform = spread[y, x] < 14
            if (bevel[y, x] > 20 and dist > 20 and spread[y, x] < 25) or (dist > 45 and uniform):
                board |= 1 << (8 * y + x)
    if any(board & m == m for m in ROWS + COLS):
        raise VisionError('a full row or column is showing: take the screenshot after the line-clear animation')
    return board


def read_tray(im, grid, bg):
    """Each tray slot's cells. Tray blocks are drawn smaller than board cells."""
    x0, y0, cell = grid
    H, W, _ = im.shape
    top = int(y0 + 8 * cell + .35 * cell)
    bot = min(H, int(y0 + 8 * cell + 4.2 * cell))
    if bot - top < cell:
        raise VisionError('no room for the tray below the board')
    area = im[top:bot]
    tray_bg = np.median(np.concatenate([area[:, :max(2, int(.03 * W))].reshape(-1, 3),
                                        area[:, -max(2, int(.03 * W)):].reshape(-1, 3)]), axis=0)
    mask = np.abs(area - tray_bg).max(2) > 22
    pieces, sizes = [], []
    for slot in range(3):
        a, b = int(slot * W / 3), int((slot + 1) * W / 3)
        m = mask[:, a:b]
        ys, xs = np.flatnonzero(m.any(1)), np.flatnonzero(m.any(0))
        if m.sum() < (.15 * cell) ** 2 or len(xs) == 0:
            pieces.append(None)
            continue
        # Keep the largest connected horizontal/vertical runs (drop stray pixels).
        rows = _merge(_runs(m.mean(1) > .02), .15 * cell)
        colsr = _merge(_runs(m.mean(0) > .02), .15 * cell)
        ry = max(rows, key=lambda r: r[1] - r[0])
        rx = max(colsr, key=lambda r: r[1] - r[0])
        pieces.append((a + rx[0], top + ry[0], a + rx[1], top + ry[1]))
    found = [p for p in pieces if p]
    if not found:
        raise VisionError('no tray pieces found below the board')
    # Tray blocks are drawn at 0.45 of a board cell; allow a little slack for other layouts.
    best = None
    for t in np.arange(.42 * cell, .485 * cell, .0025 * cell):
        err = 0.0
        for p in found:
            for size in (p[2] - p[0], p[3] - p[1]):
                k = (size - .08 * t) / t
                err += abs(k - round(k)) + (5 if round(k) > 5 else 0)
        if best is None or err < best[0] - 1e-9 or (abs(err - best[0]) < 1e-9 and abs(t - .45 * cell) < abs(best[1] - .45 * cell)):
            best = (err, t)
    t = best[1]
    out = []
    for p in pieces:
        if p is None:
            out.append(None)
            continue
        px0, py0, px1, py1 = p
        w = max(1, round((px1 - px0 - .08 * t) / t))
        h = max(1, round((py1 - py0 - .08 * t) / t))
        if w > 5 or h > 5:
            raise VisionError('a tray piece is larger than 5x5 blocks (screenshot taken mid-drag?)')
        sx, sy = (px1 - px0) / w, (py1 - py0) / h
        vals = {}
        for yy in range(h):
            for xx in range(w):
                cx, cy = int(px0 + (xx + .5) * sx), int(py0 + (yy + .5) * sy)
                r = max(1, int(.18 * sx))
                vals[(xx, yy)] = float(np.abs(im[cy - r:cy + r, cx - r:cx + r] - tray_bg).max(2).mean())
        top = max(vals.values())
        cells = [c for c, v in vals.items() if v > max(18.0, .45 * top)]
        if not cells:
            out.append(None)
            continue
        mx, my = min(c[0] for c in cells), min(c[1] for c in cells)
        out.append(tuple(sorted((cx - mx, cy - my) for cx, cy in cells)))
    return out, t


def read_screenshot(path_or_array):
    im = load(path_or_array) if not isinstance(path_or_array, np.ndarray) else path_or_array.astype(np.float32)
    bg = _background(im)
    grid = find_grid(im, bg)
    board = read_board(im, grid)
    pieces, t = read_tray(im, grid, bg)
    return Reading(board=board, pieces=pieces, grid=grid, tray_cell=t)
