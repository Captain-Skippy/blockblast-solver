"""Checks for the public fields in a read-only Game 51 snapshot."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.mirror import shapes, snapshot

ROOT = Path(__file__).resolve().parents[1]


def play(board, tray):
    counts = []
    for slot, x, y in tray['plan']:
        for dx, dy in shapes()[tray['ids'][slot]]:
            cell = 1 << (8 * (y + dy) + x + dx)
            assert not board & cell
            board |= cell
        masks = [255 << (8*i) for i in range(8)] + [0x0101010101010101 << i for i in range(8)]
        clears = [m for m in masks if board & m == m]
        counts.append(len(clears))
        for m in clears:
            board &= ~m
    return board, counts


class MirrorTests(unittest.TestCase):
    def test_reels(self):
        clips = json.loads((ROOT / 'docs/data/moments.json').read_text())
        stats = []
        for clip in clips:
            board = start = int(clip['trays'][0]['board'])
            lines = []
            end = 0
            for tray in clip['trays']:
                self.assertEqual(board, int(tray['board']))
                board, clear = play(board, tray)
                lines.extend(clear)
                for t, ms in zip(tray['downMs'], tray['dragMs']):
                    self.assertGreaterEqual(t, end)
                    end = t + ms
            stats.append((start.bit_count(), board.bit_count(), len(lines), sum(lines), end, lines[-1]))
        self.assertEqual(stats[0], (41, 0, 9, 12, 3800, 6))
        self.assertEqual(stats[1], (20, 5, 9, 13, 3213, 6))
        self.assertEqual(stats[2][2:5], (9, 8, 2518))
        self.assertEqual(stats[3][2:5], (15, 19, 6472))
        self.assertEqual(stats[4][1], 0)

    def test_filter(self):
        rows = []
        for tray in json.loads((ROOT / 'docs/data/replay.json').read_text())[:3]:
            start = tray['downMs'][0]
            end = tray['downMs'][-1] + tray['dragMs'][-1]
            board = int(tray['board'])
            rows.append(dict(kind='tray', time=100+end/1000, exec_ms=end-start, board=board,
                             predicted_board=play(board, tray)[0], ids=tray['ids'], plan=tray['plan'],
                             private='omit', drags=[dict(down_request_mono=200+t/1000,
                                helper_elapsed_ms=d, coords=['omit']) for t, d in
                                zip(tray['downMs'], tray['dragMs'])]))
        events = [dict(rows[0], time=10)] + rows + [
            dict(kind='combo_audit', time=107, status='ok', crown=42),
            dict(kind='combo_audit', time=108, status='unsettled', crown=99)]
        with TemporaryDirectory() as folder:
            p = Path(folder) / 'sample'
            p.write_text(''.join(json.dumps(v)+'\n' for v in events)+'{"kind": "tray",')
            data = snapshot(p, 109)
            self.assertNotIn('omit', json.dumps(data))
            self.assertEqual(data['score'], 42)
            self.assertEqual(data['traysPerMinute'], 3)
            self.assertEqual(data['trays'][1]['downMs'][-1], 5420)
            self.assertEqual(snapshot(p, 190)['trays'], [])
            p.write_text(json.dumps(dict(rows[-1], predicted_board=-1))+'\n')
            self.assertEqual(snapshot(p, 109)['trays'], [])
