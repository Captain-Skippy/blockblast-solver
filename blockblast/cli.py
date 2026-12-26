"""blockblast: show the best way to place the three pieces on a Block Blast board.

  python3 -m blockblast screenshot.png        read a screenshot of the game
  python3 -m blockblast board.txt             a board typed as text (see examples/)
  python3 -m blockblast --list-pieces         every piece and its id
"""
import argparse
import json
import sys
from pathlib import Path

from . import board as B
from .engine import Solver, mask_of

ROWS = [255 << (8 * i) for i in range(8)]
COLS = [0x0101010101010101 << i for i in range(8)]


def lines_cleared(before, pm):
    filled = before | pm
    return sum(1 for m in ROWS + COLS if filled & m == m)


def piece_ids(solver, pieces):
    by_cells = {}
    for pid in solver.ids:
        by_cells.setdefault(solver.shapes[pid], pid)
    out = []
    for p in pieces:
        if isinstance(p, int):
            if p not in solver.shapes:
                raise ValueError(f'unknown piece id {p} (see --list-pieces)')
            out.append(p)
        else:
            if p not in by_cells:
                raise ValueError('this piece is not a Block Blast shape:\n  ' + '\n  '.join(B.shape_rows(p)))
            out.append(by_cells[p])
    return out


def list_pieces(solver):
    seen = {}
    for pid in solver.ids:
        seen.setdefault(solver.shapes[pid], pid)
    blocks = []
    for pid in solver.ids:
        if seen[solver.shapes[pid]] != pid:
            continue
        rows = B.shape_rows(solver.shapes[pid])
        blocks.append([f'{pid:>3}'] + ['   ' + r for r in rows])
    for i in range(0, len(blocks), 8):
        print('\n'.join(B.side_by_side(blocks[i:i + 8], gap=3)))
        print()


def main(argv=None):
    ap = argparse.ArgumentParser(prog='blockblast', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('input', nargs='?', help='a screenshot (.png/.jpg) or a text board file; - reads text from stdin')
    ap.add_argument('--pieces', help='tray piece ids, e.g. 13,9,7 (overrides the tray in the input)')
    ap.add_argument('--hard', action='store_true',
                    help='use the hard-mode planner (for the late game, when the dealer starts handing out '
                         'pieces that do not fit)')
    ap.add_argument('--combo', type=int, default=0, help='current combo streak, if you know it (default 0)')
    ap.add_argument('--reentry', action='store_true',
                    help='plan as the autoplayer does, assuming a Settings -> Home -> Classic re-entry before '
                         'a move that would break a combo of 5+')
    ap.add_argument('--json', action='store_true', help='print the plan as JSON')
    ap.add_argument('--no-color', action='store_true')
    ap.add_argument('--list-pieces', action='store_true', help='print every piece id and its shape')
    a = ap.parse_args(argv)
    color = sys.stdout.isatty() and not a.no_color

    solver = Solver('hard' if a.hard else 'friendly', reentry=a.reentry)
    if a.list_pieces:
        list_pieces(solver)
        return 0
    if not a.input:
        ap.print_help()
        return 2

    try:
        if a.input != '-' and Path(a.input).suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp', '.bmp'):
            from .vision import read_screenshot, VisionError
            try:
                r = read_screenshot(a.input)
            except VisionError as e:
                print(f'could not read the screenshot: {e}', file=sys.stderr)
                return 1
            board, pieces = r.board, [p for p in r.pieces if p]
            if not a.json:
                print('Read from the screenshot:')
                tray = [[f'{chr(65 + i)}:'] + ['  ' + row for row in B.shape_rows(p)] for i, p in enumerate(pieces)]
                print('\n'.join(B.side_by_side([B.render(board, color=False)] + tray, gap=4)))
                print()
        else:
            text = sys.stdin.read() if a.input == '-' else Path(a.input).read_text()
            board, pieces = B.parse_text(text)
        if a.pieces:
            pieces = [int(t) for t in a.pieces.replace(',', ' ').split()]
        ids = piece_ids(solver, pieces)
    except (ValueError, OSError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 1

    plan = solver.solve(board, ids, state={'combo': a.combo})
    if a.json:
        print(json.dumps({
            'board': [''.join('#' if board >> (8 * y + x) & 1 else '.' for x in range(8)) for y in range(8)],
            'pieces': ids,
            'mode': solver.mode,
            'moves': [dict(slot=m.slot, piece=m.piece, row=m.y, column=m.x) for m in plan.moves],
            'all_placed': len(plan.moves) == len(ids),
            'value': plan.value,
        }, indent=2))
        return 0 if plan.moves else 3

    if not plan.moves:
        print('None of these pieces fit: the game is over.')
        return 3
    b = board
    for k, m in enumerate(plan.moves):
        cells = solver.shapes[m.piece]
        pm = mask_of(cells, m.x, m.y)
        n = lines_cleared(b, pm)
        letter = chr(65 + m.slot)
        h = max(y for _, y in cells) + 1
        w = max(x for x, _ in cells) + 1
        clear = f', clears {n} line{"s" if n != 1 else ""}' if n else ''
        print(f'{k + 1}. Piece {letter} ({w}x{h}): top-left corner at row {m.y + 1}, column {m.x + 1}{clear}')
        print('\n'.join('   ' + l for l in B.render(b, pm, letter, color)))
        print()
        b = plan.boards[k]
    if len(plan.moves) < len(ids):
        print(f'Only {len(plan.moves)} of the {len(ids)} pieces can be placed: the game ends after this.')
    print('Board after these moves:')
    print('\n'.join('   ' + l for l in B.render(b, color=color)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
