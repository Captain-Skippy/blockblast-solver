"""Offline regression checks for evidence privacy and the downloadable site."""
from pathlib import Path
from datetime import date, datetime
import base64
import math
import gzip
import json
import struct
import re
import unittest

from PIL import Image

from tools.standalone import PUBLIC_DATA, WEIGHTS, build

ROOT = Path(__file__).resolve().parents[1]


class ReleaseTests(unittest.TestCase):
    def test_ocr_templates_only_contain_digits(self):
        # Keep source screenshots, their paths and hashes out of the templates.
        data = json.loads((ROOT / 'autoplay/score_glyphs.json').read_text())
        self.assertEqual(set(data), {'glyphs'})
        self.assertEqual(set(data['glyphs']), set('0123456789'))
        for templates in data['glyphs'].values():
            self.assertTrue(templates)
            for template in templates:
                self.assertEqual(set(template), {'w', 'h', 'data'})
                bits = base64.b64decode(template['data'], validate=True)
                self.assertEqual(len(bits), (template['w'] * template['h'] + 7) // 8)

    def test_screenshot_edges(self):
        for folder in ('docs/media', 'media', 'tests/screens'):
            for path in (ROOT / folder).iterdir():
                if path.suffix not in {'.png', '.jpg', '.jpeg', '.webp'} or path.name == 'record-progression.png':
                    continue
                with self.subTest(file=path.name), Image.open(path) as image:
                    self.assertEqual(image.format, 'PNG')
                    self.assertFalse(image.getexif())
                    self.assertEqual(image.size, (1080, 2400))
                    for y in (0, image.height - 56):
                        strip = image.crop((0, y, image.width, y + 56))
                        self.assertIsNotNone(strip.getcolors(maxcolors=1))

    def test_public_score_data(self):
        # These files can be downloaded independently of the UI. Reject new
        # fields or free text anywhere, even in points the graphs skip.
        data = ROOT / 'docs/data'
        self.assertEqual({p.name for p in data.iterdir()}, set(PUBLIC_DATA + WEIGHTS + ('days.json', 'check.bin')))
        history = json.loads((data / 'games.json').read_text())
        snap = json.loads((data / 'live.json').read_text())

        def metric(n):
            self.assertIn(type(n), (float, int))
            self.assertTrue(math.isfinite(n) and n >= 0)

        self.assertEqual(set(snap), {'game', 'status', 'score', 'score_t', 'score_source',
                                    'combo', 'total_trays', 'hard_trays', 'total_days',
                                    'updated_at', 'updated_unix'})
        for key in set(snap) - {'status', 'score_source', 'updated_at'}:
            metric(snap[key])
        self.assertEqual((snap['game'], snap['status'], snap['score_source']),
                         (51, 'snapshot', 'screen'))
        self.assertRegex(snap['updated_at'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        end = datetime.fromisoformat(snap['updated_at'].replace('Z', '+00:00')).timestamp()
        self.assertEqual(end, snap['updated_unix'])

        self.assertEqual(set(history), {'games', 'daily'})
        self.assertEqual([g['g'] for g in history['games']], list(range(1, 52)))
        prev = 0
        for g in history['games']:
            self.assertEqual(set(g), {'g', 't0', 'final_b', 'pts'})
            self.assertEqual(g['t0'], g['pts'][0][0])
            self.assertEqual(g['final_b'], g['pts'][-1][1])
            for timestamp, score in g['pts']:
                self.assertIs(type(timestamp), int)
                self.assertTrue(prev <= timestamp <= end)
                if timestamp != end:
                    self.assertEqual(timestamp % 60, 0)
                metric(score)
                prev = timestamp
        for row in history['daily']:
            self.assertEqual(set(row), {'date', 'trays', 'gained_t', 'end_t', 'combo', 'partial'})
            self.assertEqual(date.fromisoformat(row['date']).isoformat(), row['date'])
            self.assertIs(type(row['partial']), bool)
            for key in ('trays', 'gained_t', 'end_t', 'combo'):
                metric(row[key])

    def test_daily_screens(self):
        from datetime import timedelta, timezone
        folder = ROOT / 'docs/media/days'
        entries = json.loads((ROOT / 'docs/data/days.json').read_text())
        self.assertEqual(len(entries), 48)
        allowed = {'billion.png'}
        previous = 0
        for i, d in enumerate(entries):
            day = date(2026, 11, 10) + timedelta(days=i)
            self.assertEqual(set(d), {'day', 't', 'score'} | ({'estimate'} if i < 2 else set()))
            self.assertEqual(d['day'], day.strftime('%m%d'))
            self.assertIs(type(d['t']), int)
            self.assertEqual(datetime.fromtimestamp(d['t'], timezone(timedelta(hours=-5))).date(), day)
            self.assertEqual(d['score'] is None, i < 2)
            value = d.get('estimate', d['score'])
            self.assertIs(type(value), int)
            self.assertGreater(value, previous)
            previous = value
            allowed.update({d['day'] + ext for ext in ('.png', '.webp')})
        self.assertEqual(previous, 615413473617916)
        self.assertEqual({p.name for p in folder.iterdir()}, allowed)
        for name in allowed:
            with self.subTest(name=name), Image.open(folder / name) as image:
                self.assertFalse(image.getexif())
                self.assertFalse(image.info.keys() & {'xmp', 'exif', 'comment'})
                if name.endswith('.webp'):
                    self.assertEqual(image.size, (405, 900))
                    continue
                self.assertEqual(image.size, (540, 1200) if name == 'billion.png' else (1080, 2400))
                h = image.width * 64 // 1080
                for y in (0, image.height - h):
                    self.assertIsNotNone(image.crop((0, y, image.width, y + h)).getcolors(maxcolors=1))

    def test_four_hour_log(self):
        # Start and finish come from the two screenshots, independent of check.js.
        from blockblast.vision import read_screenshot
        if __package__:
            from .test_game50 import outcomes
        else:
            from test_game50 import outcomes
        web = ROOT / 'docs'
        shapes = {p['id']: [(x, y) for y, line in enumerate(p['shape'])
                             for x, c in enumerate(line) if c == '#']
                  for p in json.loads((web / 'data/pieces.json').read_text())['pieces']}
        raw = (web / 'data/check.bin').read_bytes()
        self.assertEqual(len(raw), 7966 * 14)
        board = read_screenshot(web / 'media/start-520.png').board
        lines = [v for j in range(8) for v in (255 << (8*j), 0x0101010101010101 << j)]
        total = sixes = 0
        for tray, (saved, *moves) in enumerate(struct.iter_unpack('<Q6B', raw)):
            self.assertEqual(saved, board)
            if tray * 3 + 1 == 8254:
                self.assertEqual(saved, 6348680379020853055)
                self.assertEqual(moves, [33, 17, 17, 56, 13, 33])
                self.assertEqual(outcomes(board, moves[::2], shapes), (3, 1))
            for piece, square in zip(moves[::2], moves[1::2]):
                for x, y in shapes[piece]:
                    self.assertLess(square % 8 + x, 8)
                    self.assertLess(square // 8 + y, 8)
                    cell = 1 << (square + x + 8*y)
                    self.assertFalse(board & cell)
                    board |= cell
                completed = [line for line in lines if board & line == line]
                for line in completed:
                    board &= ~line
                total += len(completed)
                sixes += len(completed) == 6
        self.assertEqual((total, sixes), (14008, 8))
        self.assertEqual(board, read_screenshot(web / 'media/game51-524T.png').board)

    def test_download_is_self_contained(self):
        page = build()
        self.assertIsNone(re.search(r'(?:src=|href=|url\()["\x27]\./', page))
        self.assertNotIn('data:application/pdf;base64,', page)
        self.assertNotIn('.workers.dev', page)
        self.assertNotIn("new Worker('./", page)
        self.assertIn('new Worker(URL.createObjectURL', page)
        start = page.index('const workerSource = ') + len('const workerSource = ')
        worker, _ = json.JSONDecoder().raw_decode(page, start)
        self.assertIn('wasmBinary: bytes("AGFzbQ', worker)
        for name in ('game50.json', 'pieces.json', 'replay.json', 'games.json',
                     'friendly.f32.gz', 'hard.f32.gz'):
            self.assertIn(f'"./data/{name}":', worker if name.endswith(".gz") else page)

    def test_browser_uses_native_catalog_and_weights(self):
        native = ROOT / 'blockblast/data'
        web = ROOT / 'docs/data'
        self.assertEqual(json.loads((native / 'pieces.json').read_text()),
                         json.loads((web / 'pieces.json').read_text()))
        for mode in ('friendly', 'hard'):
            with self.subTest(mode=mode):
                weights = json.loads(gzip.decompress((native / f'{mode}.json.gz').read_bytes()))
                binary = gzip.decompress((web / f'{mode}.f32.gz').read_bytes())
                self.assertTrue(struct.pack(f'<{len(weights)}f', *weights) == binary)

    def test_game51_replay_matches_phone(self):
        from blockblast import Solver
        from blockblast.vision import read_screenshot

        data = ROOT / 'docs/data'
        frames = json.loads((data / 'replay.json').read_text())
        snap = json.loads((data / 'live.json').read_text())
        games = json.loads((data / 'games.json').read_text())
        t, billions = games['games'][-1]['pts'][-1]
        self.assertEqual(t, snap['updated_unix'])
        self.assertAlmostEqual(billions, snap['score'] / 1e9, places=6)
        self.assertEqual(games['daily'][-1]['end_t'], snap['score_t'])
        screen = read_screenshot(ROOT / 'docs/media/game51-524T.png')
        solver = Solver('hard')
        self.assertEqual([set(shape) for shape in screen.pieces],
                         [set(solver.shapes[i]) for i in frames[0]['ids']])
        # The controller started this sequence on a freshly reopened board.
        board, state = screen.board, {'combo': snap['combo']}
        menu_visits = []
        self.assertEqual(len(frames), 18)
        self.assertEqual(frames[0]['downMs'], [0, 292, 625])
        self.assertEqual(frames[-1]['downMs'][-1], 30586)
        last_up = 0
        for index, tray in enumerate(frames):
            self.assertEqual(len(tray['downMs']), 3)
            self.assertEqual(len(tray['dragMs']), 3)
            for down, duration in zip(tray['downMs'], tray['dragMs']):
                self.assertGreaterEqual(down, last_up)
                self.assertGreater(duration, 0)
                last_up = down + duration
            self.assertEqual(int(tray['board']), board)
            self.assertEqual(tray['combo0'], state['combo'])
            self.assertEqual(sorted(move[0] for move in tray['plan']), [0, 1, 2])
            for move, (slot, x, y) in enumerate(tray['plan'], start=1):
                if move in tray.get('menuBeforeMoves', []):
                    # Mirror the Settings → Home → Classic visit in fast_play.after_reentry.
                    menu_visits.append(index * 3 + move)
                    state.update(blanks=0, remaining_at_clear=0, remembered=0)
                shape = solver.shapes[tray['ids'][slot]]
                for i, j in shape:
                    self.assertTrue(0 <= x+i < 8 and 0 <= y+j < 8)
                    self.assertFalse(board & (1 << ((y+j)*8 + x+i)))
                board, state = solver.step(board, state, tray['ids'][slot], x, y)
            self.assertEqual(state['combo'], tray['combo1'])
        self.assertEqual(menu_visits, [6])
        self.assertEqual(state['combo'], 3307482)
