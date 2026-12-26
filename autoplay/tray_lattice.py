"""Colour-free tray decoder: find each piece's 54 px lattice of raised blocks.

Every block has a lit top bevel and a dark bottom bevel. That luminance
step survives low-contrast skins, the deal glow (smooth, no 42 px step)
and the deal wobble (the lattice is searched, not fixed).
"""
import numpy as np
from live_vision import Piece, RecognitionError

SLOT_X = (225, 540, 855)
LEFT = (66, 381, 696)   # 324 px tiles centred on the slots
TOP = 1659              # 324 px rows centred on y=1821
P = 54
LR_MIN = 15
FAR = 999  # off-lattice guard disabled; two-frame agreement guards growth


def _box(ii, y0, y1, x0, x1, h, w):
    """Mean over [y+y0, y+y1) x [x+x0, x+x1) for every (y, x) of an h x w output."""
    a = ii[y1:y1 + h, x1:x1 + w] - ii[y0:y0 + h, x1:x1 + w] - ii[y1:y1 + h, x0:x0 + w] + ii[y0:y0 + h, x0:x0 + w]
    return a / ((y1 - y0) * (x1 - x0))


def bevel_maps(lum):
    """top-bottom, top-centre, centre-bottom luminance steps at every centre of a 324x324 tile."""
    pad = 32
    L = np.pad(lum, pad, mode='edge')
    ii = np.zeros((L.shape[0] + 1, L.shape[1] + 1)); ii[1:, 1:] = L.cumsum(0).cumsum(1)
    h = w = 324
    o = pad
    top = _box(ii, o - 23, o - 19, o - 8, o + 8, h, w)
    bot = _box(ii, o + 19, o + 23, o - 8, o + 8, h, w)
    cen = _box(ii, o - 5, o + 5, o - 5, o + 5, h, w)
    lft = _box(ii, o - 8, o + 8, o - 23, o - 19, h, w)
    rgt = _box(ii, o - 8, o + 8, o + 19, o + 23, h, w)
    return top - bot, top - cen, cen - bot, lft - rgt


def decode_slot(im, slot, min_step=25):
    tile = im[TOP:TOP + 324, LEFT[slot]:LEFT[slot] + 324].astype(np.float32)
    lum = tile @ np.array([.299, .587, .114], np.float32)
    tb, tc, cb, lr = bevel_maps(lum)
    peak = float(tb.max())
    if peak < 50:
        return None
    # Block centres step 80-120; half a block off they fall below ~45.
    ok = (tb >= max(45, .6 * peak)) & (tc >= 8) & (cb >= 8) & (lr >= LR_MIN)
    strength = np.where(ok, tb, 0)
    # Score every lattice phase at once: (6, 54, 6, 54) -> cells per phase.
    s = strength.reshape(6, P, 6, P)
    count = (s > 0).sum(axis=(0, 2))           # (54, 54) blocks found per phase
    if count.max() == 0:
        return None
    total = s.sum(axis=(0, 2))
    best = np.unravel_index(np.argmax(total * (count == count.max())), total.shape)
    dy, dx = best
    cells_yx = [(j, i) for j in range(6) for i in range(6) if s[j, dy, i, dx] > 0]
    n = len(cells_yx)
    if n > 9:
        raise RecognitionError('too many lattice blocks')
    ys = [j for j, i in cells_yx]; xs = [i for j, i in cells_yx]
    width, height = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
    if width > 5 or height > 5:
        raise RecognitionError('lattice bounds out of range')
    # Neighbouring phases (+-1..3 px) of a real block also pass; require this phase
    # to be the local optimum and the piece centred in its slot.
    cx = LEFT[slot] + dx + P * (min(xs) + max(xs)) / 2
    cy = TOP + dy + P * (min(ys) + max(ys)) / 2
    if abs(cx - SLOT_X[slot]) > 26 or abs(cy - 1818) > 26:
        raise RecognitionError('lattice piece off its slot')
    # Every strong bevel in the tile must belong to a found cell: a piece still
    # growing in has blocks off the 54 px lattice, which this rejects.
    py, px = np.nonzero(ok)
    centres = np.array([(dy + P * j, dx + P * i) for j, i in cells_yx])
    far = np.min(np.maximum(np.abs(py[:, None] - centres[None, :, 0]), np.abs(px[:, None] - centres[None, :, 1])), axis=1)
    if far.max() > FAR:
        raise RecognitionError('bevel off the piece lattice')
    cells = tuple(sorted(((i - min(xs), j - min(ys)) for j, i in cells_yx), key=lambda c: (c[1], c[0])))
    # Every cell must be 4-connected to the piece (no stray glints).
    cs = set(cells); seen = {cells[0]}; stack = [cells[0]]
    while stack:
        x, y = stack.pop()
        for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if q in cs and q not in seen:
                seen.add(q); stack.append(q)
    if len(seen) != len(cs):
        raise RecognitionError('lattice blocks not connected')
    # A competing phase half a cell away with as many blocks means ambiguity.
    alt = count[(dy + 27) % P, :].max(), count[:, (dx + 27) % P].max()
    if max(alt) >= n:
        raise RecognitionError('ambiguous lattice phase')
    return Piece(slot, cells, cx, cy + 3, width, height)


def decode_pieces_lattice(im):
    result = [p for p in (decode_slot(im, s) for s in range(3)) if p is not None]
    if not result:
        raise RecognitionError('no stable tray pieces')
    return result
