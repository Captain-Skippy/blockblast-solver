"""A failed in-app re-entry must never fall back to force-stop (2026-10-14: it erased i2 game 9)."""
import unittest
from unittest.mock import patch, Mock
import numpy as np
import fast_play as f


class Frame:
    sequence = 1  # video.Frame field the Settings probe log reads (85162ea)

    def array(self): return np.zeros((2400, 1080, 3), dtype=np.uint8)


class NoColdFallback(unittest.TestCase):
    def test_gear_failure_refuses_cold_relaunch(self):
        video = Mock(); video.get.return_value = Frame()
        with patch.object(f.subprocess, 'run') as run, patch.object(f.time, 'sleep'), \
             patch.object(f, 'TAP', None):
            with self.assertRaises(f.SafetyHold):
                f.relaunch('emulator-5554', video, Mock(), 'gear')
        sent = [' '.join(map(str, c.args[0])) for c in run.call_args_list]
        self.assertFalse(any('force-stop' in s or 'monkey' in s for s in sent), sent)


if __name__ == '__main__':
    unittest.main()
