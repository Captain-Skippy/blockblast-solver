"""Text boards and pieces: parsing what people type, and drawing plans in the terminal."""
import re

FILLED = set('#XxOo@█■1')
EMPTY = set('.-_0·□')


def parse_rows(lines):
    """Rows of '#'/'.' (also X/O/1 and -/_/0) -> list of strings of '#' and '.'."""
    out = []
    for line in lines:
        cells = [c for c in line if not c.isspace()]
        if not cells:
            continue
        bad = [c for c in cells if c not in FILLED and c not in EMPTY]
        if bad:
            raise ValueError(f'unexpected character {bad[0]!r} in {line.strip()!r} (use # for a block, . for empty)')
        out.append(''.join('#' if c in FILLED else '.' for c in cells))
    return out


def board_from_rows(rows):
    if len(rows) != 8 or any(len(r) != 8 for r in rows):
        raise ValueError('the board must be 8 rows of 8 cells')
    b = 0
    for y, r in enumerate(rows):
        for x, c in enumerate(r):
            if c == '#':
                b |= 1 << (8 * y + x)
    return b


def cells_from_rows(rows):
    cells = [(x, y) for y, r in enumerate(rows) for x, c in enumerate(r) if c == '#']
    if not cells:
        raise ValueError('a piece has no blocks')
    mx, my = min(x for x, _ in cells), min(y for _, y in cells)
    return tuple(sorted((x - mx, y - my) for x, y in cells))


def parse_text(text):
    """A board file: 8 board rows, then the tray as either a line `pieces: 13 9 7` or up to three
    pieces drawn with # and ., each separated by a blank line. Lines starting with ; are comments.
    Returns (board, pieces) where each piece is a piece id (int) or a cell tuple."""
    lines = [l.rstrip('\n') for l in text.splitlines() if not l.lstrip().startswith(';')]
    pieces = None
    rest = []
    for l in lines:
        m = re.match(r'\s*(pieces|tray)\s*:\s*(.*)$', l, re.I)
        if m:
            pieces = [int(t) for t in re.split(r'[\s,]+', m.group(2).strip()) if t]
        else:
            rest.append(l)
    blocks, cur = [], []
    for l in rest:
        if l.strip():
            cur.append(l)
        elif cur:
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    if not blocks:
        raise ValueError('no board found')
    board_rows = parse_rows(blocks[0])
    extra = []
    if len(board_rows) > 8:            # tray drawn right under the board without a blank line
        extra, board_rows = board_rows[8:], board_rows[:8]
    board = board_from_rows(board_rows)
    if pieces is None:
        drawn = ([extra] if extra else []) + [parse_rows(b) for b in blocks[1:]]
        pieces = [cells_from_rows(r) for r in drawn]
    if not 1 <= len(pieces) <= 3:
        raise ValueError(f'the tray has {len(pieces)} pieces; give 1 to 3')
    return board, pieces


def shape_rows(cells):
    w = max(x for x, _ in cells) + 1
    h = max(y for _, y in cells) + 1
    return [''.join('#' if (x, y) in cells else '.' for x in range(w)) for y in range(h)]


def render(board, highlight=0, letter='A', color=True):
    """8 lines. `highlight` cells (a mask) are drawn as `letter`."""
    on = '\x1b[1;32m' if color else ''
    off = '\x1b[0m' if color else ''
    out = []
    for y in range(8):
        row = []
        for x in range(8):
            bit = 1 << (8 * y + x)
            if highlight & bit:
                row.append(f'{on}{letter}{off}')
            elif board & bit:
                row.append('#')
            else:
                row.append('.')
        out.append(' '.join(row))
    return out


def side_by_side(columns, gap=4):
    width = [max(len(_strip(l)) for l in c) if c else 0 for c in columns]
    n = max(len(c) for c in columns)
    out = []
    for i in range(n):
        parts = []
        for c, w in zip(columns, width):
            l = c[i] if i < len(c) else ''
            parts.append(l + ' ' * (w - len(_strip(l))))
        out.append((' ' * gap).join(parts).rstrip())
    return out


def _strip(s):
    return re.sub(r'\x1b\[[0-9;]*m', '', s)
