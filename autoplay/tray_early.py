"""Early proof of a freshly dealt tray, before the deal glow fades.

The deal tween scales each piece 0 -> tray size in 0.16 s; a DragonBones glow
(~0.63 s) follows. The settled bounds decoder refuses frames until the glow
fades (~0.25-0.3 s after the pieces reach full size), so --tray-consensus waits
for it. This module proves the same facts on a glowing frame from three
independent looks, all at the fixed tray grid:

1. the colour-free bevel lattice and the floating contrast grid (strong
   contrast only, so the soft glow drops out) decode the same slots and shapes;
2. every shape is in the game's catalog;
3. per piece, at the fixed grid of a settled piece centred on its slot:
   a. every read cell is a full-size bevelled block (a growing piece fails);
   b. no position in the bounding box grown by one cell, outside the shape,
      shows the piece's face colour (a dropped cell or a shortened bar fails);
   c. the slot's strong-contrast mask lies inside the read shape's footprint
      (an unread block fails).
Misreads documented in rounds 19/30/33 were all catalog-valid shapes with
missing cells; (b) and (c) target exactly those. Coordinates are the fixed
slot geometry of the proved shape, not measured bounds.
"""
import numpy as np
from live_vision import Piece, RecognitionError, validate_tray_geometry
import tray_grid

SLOT_X = (225, 540, 855)
SLOT_Y = 1818
GRID_LEFT = (70, 390, 710)  # tray_grid tiles


def _pos(slot, w, h, x, y):
    return int(SLOT_X[slot] + (2 * x - w + 1) * 27), int(SLOT_Y + (2 * y - h + 1) * 27)


def _centre(im, gx, gy):
    return np.median(im[gy - 5:gy + 5, gx - 5:gx + 5], axis=(0, 1)).astype(float)


def background(im):
    return np.median(im[1730:1900, 15:30], axis=(0, 1)).astype(float)


def grid_float(im, bg):
    """tray_grid with FLOAT on (floating grid, fixed grid fallback), whatever --tray-decoder selected."""
    out = []
    for slot in range(3):
        try:
            p = tray_grid._decode_slot(im, slot, bg, 20, True)
        except RecognitionError:
            p = None
        if p is None:
            p = tray_grid._decode_slot(im, slot, bg, 20, False)
        if p is not None:
            out.append(p)
    if not out:
        raise RecognitionError('no stable tray pieces')
    return out


def complement_empty(im, p):
    face = np.median([_centre(im, *_pos(p.slot, p.width, p.height, x, y)) for x, y in p.cells], axis=0)
    cells = set(p.cells)
    for y in range(-1, p.height + 1):
        for x in range(-1, p.width + 1):
            if (x, y) in cells:
                continue
            if np.abs(_centre(im, *_pos(p.slot, p.width, p.height, x, y)) - face).max() <= 40:
                raise RecognitionError('piece-coloured block outside the read shape')


def footprint(im, p, bg, slack=8, max_out=250):
    left = GRID_LEFT[p.slot]
    tile = im[1670:1970, left:left + 300]
    dev = np.abs(tile.astype(np.int16) - bg.astype(np.int16)).max(2)
    mask = dev >= max(45, float(np.percentile(dev, 99)) * .55)
    fp = np.zeros(mask.shape, bool)
    for x, y in p.cells:
        gx, gy = _pos(p.slot, p.width, p.height, x, y)
        gx -= left; gy -= 1670
        fp[max(gy - 27 - slack, 0):gy + 27 + slack, max(gx - 27 - slack, 0):gx + 27 + slack] = True
    if np.count_nonzero(mask & ~fp) > max_out:
        raise RecognitionError('piece contrast outside the read shape')


def validate(im, pieces, catalog, bg=None):
    bg = background(im) if bg is None else bg
    for p in pieces:
        if catalog and tuple(sorted(p.cells)) not in catalog:
            raise RecognitionError('tray shape not in the catalog')
        validate_tray_geometry(im, p.slot, p.cells, p.width, p.height)
        complement_empty(im, p)
        footprint(im, p, bg)


def confirm(im, lattice_pieces, catalog):
    """Return pieces at fixed slot geometry, or raise RecognitionError."""
    if not catalog:
        raise RecognitionError('early tray proof needs the piece catalog')
    bg = background(im)
    grid = grid_float(im, bg)
    if [p.identity() for p in lattice_pieces] != [p.identity() for p in grid]:
        raise RecognitionError('lattice and floating grid disagree')
    validate(im, lattice_pieces, catalog, bg)
    return [Piece(p.slot, p.cells, float(SLOT_X[p.slot]), float(SLOT_Y), p.width, p.height)
            for p in lattice_pieces]
