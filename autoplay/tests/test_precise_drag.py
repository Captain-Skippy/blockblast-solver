"""Synthetic endpoint/preflight tests. No device, controller or service imports."""
import types
import unittest
from precise_drag import enabled, endpoint_hold, drag_duration, preflight, target_mask


def pc(slot=0, cells=((0,0),), cx=225, cy=1818):
    return types.SimpleNamespace(slot=slot, cells=cells, cx=cx, cy=cy)


class Stream:
    def __init__(self, scenes):
        self.scenes = iter(scenes)
        self.now = 1.0
        self.seq = 0
    def get(self, **kwargs):
        self.now += .025
        self.seq += 1
        try:
            scene = next(self.scenes)
        except StopIteration:
            raise TimeoutError()
        return types.SimpleNamespace(sequence=self.seq, received_at=self.now, array=lambda:scene)


class Tests(unittest.TestCase):
    def run_preflight(self, scenes, board=0, pieces=None, **kwargs):
        stream = Stream(scenes)
        return preflight(stream, lambda x:x, board, pieces or [pc()], pc(), 0, 0,
                         clock=lambda:stream.now, **kwargs)
    def test_gate_default_and_normal_are_unchanged(self):
        b=(1<<30)-1
        self.assertFalse(enabled(False,'hard',b))
        self.assertFalse(enabled(True,'normal',b))
        self.assertFalse(enabled(True,'hard',(1<<25)-1))
        self.assertTrue(enabled(True,'hard',(1<<26)-1))
        self.assertTrue(enabled(True,'normal',b,all_regimes=True))
    def test_hold_does_not_shorten_existing_dwell(self):
        self.assertEqual(endpoint_hold(False,0),0)
        self.assertEqual(endpoint_hold(True,0),48)
        self.assertEqual(endpoint_hold(True,100),100)
    def test_active_duration_is_per_placement_and_preserves_slow_drags(self):
        self.assertEqual(drag_duration(False,60),60)
        self.assertEqual(drag_duration(True,60),90)
        self.assertEqual(drag_duration(True,90),90)
        self.assertEqual(drag_duration(True,120),120)
    def test_exact_scene_and_fresh_coordinate(self):
        out=self.run_preflight([(0,[pc(cx=226)])]*4)
        self.assertTrue(out['ok'])
        self.assertEqual(out['piece'].cx,226)
        self.assertGreaterEqual(out['polls'],3)
    def test_wrong_board_cannot_be_filled_from_model(self):
        self.assertFalse(self.run_preflight([(4,[pc()])]*40)['ok'])
    def test_wrong_shape_refuses(self):
        self.assertFalse(self.run_preflight([(0,[pc(cells=((0,0),(0,1)))])]*40)['ok'])
    def test_neighbor_consumed_refuses(self):
        self.assertFalse(self.run_preflight([(0,[pc()])]*40,pieces=[pc(),pc(slot=1)])['ok'])
    def test_occupied_target_refuses_without_poll(self):
        out=self.run_preflight([],board=1)
        self.assertFalse(out['ok']);self.assertEqual(out['polls'],0)
    def test_animation_resets_stability(self):
        scenes=[(0,[pc()]),(4,[pc()]),(0,[pc()]),(0,[pc()]),(0,[pc()])]
        out=self.run_preflight(scenes)
        self.assertTrue(out['ok']);self.assertEqual(out['polls'],5)
    def test_stale_delivery_is_skipped(self):
        out=self.run_preflight([(0,[pc()])]*15,after=1.2)
        self.assertTrue(out['ok']);self.assertGreaterEqual(out['sequence'],10)
    def test_moving_piece_refuses(self):
        self.assertFalse(self.run_preflight([(0,[pc(cx=225+5*i)]) for i in range(40)])['ok'])
    def test_outside_target(self):
        with self.assertRaises(ValueError):target_mask(((0,0),(1,0)),7,0)
    def test_reader_rejects_reset_the_pair(self):
        stream=Stream([None]*40)
        def reader(x):raise ValueError('animation')
        out=preflight(stream,reader,0,[pc()],pc(),0,0,clock=lambda:stream.now)
        self.assertFalse(out['ok'])


if __name__=='__main__': unittest.main()
