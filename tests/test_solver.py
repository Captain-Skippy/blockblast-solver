"""Engine, text boards, CLI and screenshot reader. Run: make test (or python3 -m unittest discover -s tests)."""
import io
import json
import random
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from blockblast import board as B  # noqa: E402
from blockblast.cli import main  # noqa: E402
from blockblast.engine import Solver, mask_of  # noqa: E402

ROWS = [255 << (8 * i) for i in range(8)]
COLS = [0x0101010101010101 << i for i in range(8)]
SCREENS = Path(__file__).resolve().parent / 'screens'


def random_cases(n, seed=1):
    rnd = random.Random(seed)
    s = Solver()
    ids = [i for i in s.ids if i <= 42]
    out = []
    while len(out) < n:
        b = 0
        for c in rnd.sample(range(64), rnd.randint(0, 36)):
            b |= 1 << c
        if any(b & m == m for m in ROWS + COLS):
            continue
        out.append((b, rnd.choices(ids, k=rnd.choice([1, 2, 3, 3]))))
    return out


class EngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.friendly = Solver('friendly')

    def check_plan(self, solver, board, tray):
        plan = solver.solve(board, tray)
        b = board
        slots = set()
        for m in plan.moves:
            self.assertNotIn(m.slot, slots)
            slots.add(m.slot)
            self.assertEqual(m.piece, tray[m.slot])
            pm = mask_of(solver.shapes[m.piece], m.x, m.y)
            self.assertEqual(pm & b, 0, 'piece overlaps')
            self.assertEqual(bin(pm).count('1'), len(solver.shapes[m.piece]), 'piece off the board')
            filled = b | pm
            gone = 0
            for line in ROWS + COLS:
                if filled & line == line:
                    gone |= line
            b = filled & ~gone
        if plan.moves:
            self.assertEqual(b, plan.boards[-1])
        return plan

    def test_plans_are_legal(self):
        for board, tray in random_cases(300):
            self.check_plan(self.friendly, board, tray)

    def test_empty_board_places_everything(self):
        plan = self.friendly.solve(0, [13, 9, 7])
        self.assertEqual(len(plan.moves), 3)

    def test_no_fit_returns_no_moves(self):
        # A checkerboard: every row and column has holes, and no 3x3 square fits.
        board = sum(1 << (8 * y + x) for y in range(8) for x in range(8) if (x + y) % 2)
        plan = self.friendly.solve(board, [13])
        self.assertEqual(plan.moves, [])

    def test_clears_to_save_the_combo(self):
        # Row 7 is full except two cells. With no combo at stake the engine keeps the row as a setup;
        # with a combo of 10 and two non-clearing moves already made, it clears to keep the streak.
        board = (ROWS[7] & ~(3 << 56)) | (1 << 27)
        plan = self.friendly.solve(board, [3], {'combo': 10, 'blanks': 2})
        self.assertEqual((plan.moves[0].x, plan.moves[0].y), (0, 7))
        self.assertEqual(plan.boards[0], 1 << 27)
        self.assertEqual(plan.states[0]['combo'], 11)

    def test_hard_mode_and_lookahead(self):
        hard = Solver('hard', lookahead=True)
        try:
            for board, tray in random_cases(40, seed=2):
                self.check_plan(hard, board, tray)
        finally:
            hard.set_mode('friendly')


class TextTest(unittest.TestCase):
    def test_parse_example(self):
        board, pieces = B.parse_text((ROOT / 'examples' / 'board.txt').read_text())
        self.assertEqual(B.render(board, color=False)[0], '# # # . . . . .')
        self.assertEqual(len(pieces), 3)
        self.assertEqual(pieces[1], ((0, 0), (0, 1), (1, 0), (1, 1)))

    def test_parse_ids(self):
        text = '\n'.join(['........'] * 8) + '\npieces: 13, 9 7\n'
        self.assertEqual(B.parse_text(text), (0, [13, 9, 7]))

    def test_bad_board(self):
        with self.assertRaises(ValueError):
            B.parse_text('.......\n' * 8)

    def test_cli_runs(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main([str(ROOT / 'examples' / 'board.txt'), '--json'])
        self.assertEqual(rc, 0)
        d = json.loads(out.getvalue())
        self.assertTrue(d['all_placed'])
        self.assertEqual(len(d['moves']), 3)


class VisionTest(unittest.TestCase):
    def test_screenshots(self):
        from PIL import Image
        import numpy as np
        from blockblast.vision import read_screenshot
        expected = json.loads((SCREENS / 'expected.json').read_text())
        for name, exp in expected.items():
            img = Image.open(SCREENS / f'{name}.png').convert('RGB')
            # native size, plus rescaled to other phone widths
            for w in (img.width, 720, 1284):
                im = img if w == img.width else img.resize((w, round(img.height * w / img.width)), Image.LANCZOS)
                r = read_screenshot(np.asarray(im))
                rows = [''.join('#' if r.board >> (8 * y + x) & 1 else '.' for x in range(8)) for y in range(8)]
                self.assertEqual(rows, exp['board'], f'{name} at width {w}')
                self.assertEqual([B.shape_rows(p) for p in r.pieces], exp['pieces'], f'{name} at width {w}')


if __name__ == '__main__':
    unittest.main()
