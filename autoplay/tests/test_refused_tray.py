"""Offline regression for a bounced placement and a fresh tray reread."""
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import fast_play as play


class RefusedTrayTests(unittest.TestCase):
    def test_identical_refusal_allows_only_one_retry_after_reread(self):
        piece = SimpleNamespace(slot=2, cells=((0, 0), (1, 0), (2, 0), (3, 0)))
        guard = play.RefusedMoves()
        key = guard.key(17, piece, 0, 4)
        guard.check(key)
        guard.refused(key)
        guard.check(key)  # the one retry follows a fresh read in the controller
        guard.refused(key)
        with self.assertRaises(play.SafetyHold):
            guard.check(key)
        guard.landed()
        guard.check(key)

    def test_changed_shape_is_a_different_move(self):
        h3 = SimpleNamespace(slot=2, cells=((0, 0), (1, 0), (2, 0)))
        h4 = SimpleNamespace(slot=2, cells=((0, 0), (1, 0), (2, 0), (3, 0)))
        guard = play.RefusedMoves()
        guard.refused(guard.key(17, h3, 0, 4))
        guard.check(guard.key(17, h4, 4, 3))

    def test_reread_discards_frames_received_before_refusal(self):
        now = time.monotonic()
        piece = SimpleNamespace(slot=2, cells=((0, 0),))
        class Frame:
            def __init__(self, seq, received_at):
                self.sequence, self.received_at = seq, received_at
            def array(self):
                return self.sequence
        class Video:
            def __init__(self):
                self.frames = iter((Frame(1, now - 1), Frame(2, now + .01), Frame(3, now + .08)))
            def get(self, **_):
                return next(self.frames)
        with patch.object(play, 'read', return_value=(17, [piece])), patch.object(play, 'SETTLE', .04):
            board, pieces, seen, mismatch = play.wait_tray(Video(), 17, timeout=1,
                min_pieces=1, fresh_after=now)
        self.assertEqual((board, pieces, mismatch), (17, [piece], False))
        self.assertEqual(seen, now + .01)

    def test_crowded_minimum_is_recomputed_for_each_board(self):
        sparse = (1 << 25) - 1
        crowded = (1 << 26) - 1
        self.assertEqual(play.crowded_drag_duration(60, sparse, 26, 90), 60)
        self.assertEqual(play.crowded_drag_duration(60, crowded, 26, 90), 90)
        self.assertEqual(play.crowded_drag_duration(120, crowded, 26, 90), 120)
        self.assertEqual(play.crowded_drag_duration(60, crowded, 26, 0), 60)


if __name__ == '__main__':
    unittest.main()
