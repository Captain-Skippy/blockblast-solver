"""Conservative theme-independent recognition of the game's beveled blocks."""
import numpy as np

class VisionError(ValueError):
    pass

def decode_board(im, expected=None):
    """Structural board reading. With an expected mask, tiles the caller expects
    empty may read ambiguous (popups, particles, dissolving clears) and count as
    empty; a confident block there is still reported so the caller can judge.
    Expected-occupied tiles must read as blocks. A full line always raises."""
    if im.shape != (2400, 1080, 3):
        raise VisionError('unexpected screen dimensions')
    gutter = np.median(im[610:1500:120, 61:64], axis=(0, 1)).astype(float)
    # Split grid and within-tile axes without resampling; batch identical samples.
    cells = im[580:1540, 60:1020].reshape(8, 120, 8, 120, 3).transpose(0, 2, 1, 3, 4)
    def sample(top, bottom, left, right):
        return np.median(cells[:, :, top:bottom, left:right], axis=(2, 3)).astype(float)
    center = sample(48, 68, 48, 68)
    top = sample(7, 13, 45, 75)
    bottom = sample(107, 113, 45, 75)
    left = sample(45, 75, 7, 13)
    right = sample(45, 75, 107, 113)
    variation = np.max(np.abs(np.stack([top, bottom, left, right])-center), axis=(0, 3))
    flat = variation <= 10
    absent = flat & (np.max(np.abs(center-gutter), axis=2) < 4)
    block = (~flat & (np.mean(top-bottom, axis=2) >= 40)
             & (np.mean(top-center, axis=2) >= 10)
             & (np.mean(center-bottom, axis=2) >= 10)
             & (np.max(np.abs(top-center), axis=2) >= 20)
             & (np.max(np.abs(bottom-center), axis=2) >= 20))
    ambiguous = ~flat & ~block
    if expected is not None:
        occupied = np.array([bool(expected >> i & 1) for i in range(64)]).reshape(8, 8)
        ambiguous &= occupied
    # Preserve the first row-major rejection, including absent-grid precedence.
    invalid = np.flatnonzero((absent | ambiguous).reshape(-1))
    if invalid.size:
        y, x = divmod(int(invalid[0]), 8)
        if absent[y, x]:
            raise VisionError('board grid is absent or too low contrast')
        raise VisionError(f'ambiguous block bevel or animation at {x},{y}')
    result = sum(1 << int(i) for i in np.flatnonzero(block.reshape(-1)))
    rows = [255 << (8*i) for i in range(8)]
    columns = [0x0101010101010101 << i for i in range(8)]
    if any(result & line == line for line in rows+columns):
        raise VisionError('line-clear animation or non-board screen')
    return result
