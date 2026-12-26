"""Tray decoder that tolerates the deal sparkle and halo effect.

A fresh deal draws its pieces at full size about 0.33 s after the last
release, then plays ~250 ms of sparkles and a soft glow over the tray.
The bounds come from whole rows/columns of contrast (a sparkle is a few
pixels; a block column is 54), and a cell counts only with its raised
bevel (the glow has none), sampled on the fixed tray grid.
"""
import numpy as np
from live_vision import Piece, RecognitionError, tray_mask, validate_tray_geometry

SLOT_X = (225, 540, 855)
LEFT = (70, 390, 710)


FLOAT = False  # anchor the cell grid on the piece's own bounds (deal wobble on dark skins)


def decode_slot(im, slot, background, min_run=20):
    """Floating grid first (if enabled), the fixed grid when it cannot read the slot."""
    if FLOAT:
        try:
            p = _decode_slot(im, slot, background, min_run, True)
            if p is not None:
                return p
        except RecognitionError:
            pass
    return _decode_slot(im, slot, background, min_run, False)


def _decode_slot(im, slot, background, min_run, FLOAT):
    left = LEFT[slot]
    tile = im[1670:1970, left:left + 300]
    if FLOAT:
        # Strong contrast only: the deal glow is a soft, weaker halo than block faces.
        dev = np.abs(tile.astype(np.int16) - background.astype(np.int16)).max(2)
        strong = float(np.percentile(dev, 99))
        if strong < 45:
            return None
        mask = dev >= max(45, strong * .55)
    else:
        mask = tray_mask(tile, background, require_bright=False)
    xs = np.flatnonzero(mask.sum(0) >= min_run); ys = np.flatnonzero(mask.sum(1) >= min_run)
    if len(xs) == 0 or len(ys) == 0:
        if np.count_nonzero(mask) >= 400:
            raise RecognitionError('tray slot obscured')
        return None
    x0, x1 = int(xs[0] + left), int(xs[-1] + left)
    y0, y1 = int(ys[0] + 1670), int(ys[-1] + 1670)
    width, height = round((x1 - x0 + 1) / 54), round((y1 - y0 + 1) / 54)
    if not (1 <= width <= 5 and 1 <= height <= 5):
        raise RecognitionError('tray bounds out of range')
    if abs((x1 - x0 + 1) - width * 54) > 20 or abs((y1 - y0 + 1) - height * 54) > 20:
        raise RecognitionError('tray grid does not match block spacing')
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if FLOAT:
        if abs(cx - SLOT_X[slot]) > 24 or abs(cy - 1821) > 24:
            raise RecognitionError('tray is moving or obscured')
        ox, oy = round(cx - SLOT_X[slot]), round(cy - 1818)
    else:
        if abs(cx - SLOT_X[slot]) > 12 or abs(cy - 1821) > 9:
            raise RecognitionError('tray is moving or obscured')
        ox = oy = 0
    # Every cell of a piece shares one face colour and a strong bevel. The deal
    # glow can fake a weak gradient on an empty cell but not the face colour.
    grid = {}
    for y in range(height):
        for x in range(width):
            gx = SLOT_X[slot] + ox + (2 * x - width + 1) * 27
            gy = 1818 + oy + (2 * y - height + 1) * 27
            center = np.median(im[gy - 5:gy + 5, gx - 5:gx + 5], axis=(0, 1)).astype(float)
            top = np.median(im[gy - 23:gy - 19, gx - 8:gx + 8], axis=(0, 1)).astype(float)
            bottom = np.median(im[gy + 19:gy + 23, gx - 8:gx + 8], axis=(0, 1)).astype(float)
            grid[x, y] = (center, np.mean(top - bottom), np.mean(top - center), np.mean(center - bottom),
                          np.abs(center - background).max())
    bevelled = {k: v for k, v in grid.items() if v[1] >= 25 and v[2] >= 8 and v[3] >= 8 and v[4] > 10}
    if not bevelled:
        raise RecognitionError('no bevelled tray cell')
    ref = max(bevelled.values(), key=lambda v: v[1])
    cells = []
    for (x, y), v in grid.items():
        same_face = np.abs(v[0] - ref[0]).max() <= 40
        if (x, y) in bevelled and same_face and v[1] >= .5 * ref[1]:
            cells.append((x, y))
        elif same_face:
            raise RecognitionError('piece-coloured tray cell without a full bevel')
    cells.sort(key=lambda c: (c[1], c[0]))
    if not cells or len(cells) > 9:
        raise RecognitionError('invalid piece cell count')
    if (min(x for x, y in cells) != 0 or min(y for x, y in cells) != 0
            or max(x for x, y in cells) != width - 1 or max(y for x, y in cells) != height - 1):
        raise RecognitionError('piece bounding box disagrees with occupied cells')
    if not FLOAT:
        validate_tray_geometry(im, slot, cells, width, height)
    return Piece(slot, tuple(cells), cx, cy, width, height)


def decode_pieces_grid(im):
    background = np.median(im[1730:1900, 15:30], axis=(0, 1)).astype(float)
    result = [p for p in (decode_slot(im, s, background) for s in range(3)) if p is not None]
    if not result:
        raise RecognitionError('no stable tray pieces')
    return result
