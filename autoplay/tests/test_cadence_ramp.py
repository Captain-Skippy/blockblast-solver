import unittest

from fast_play import parse_ramp, ramp_cadence


class CadenceRampTests(unittest.TestCase):
    PTS = parse_ramp('34000:0.7,6000:0.25')

    def test_sorted_points(self):
        self.assertEqual(self.PTS, [(6000, 0.25), (34000, 0.7)])

    def test_flat_before_and_after(self):
        self.assertEqual(ramp_cadence(self.PTS, 0, 0.7), 0.25)
        self.assertEqual(ramp_cadence(self.PTS, 6000, 0.7), 0.25)
        self.assertEqual(ramp_cadence(self.PTS, 90000, 0.7), 0.7)

    def test_linear_between(self):
        self.assertAlmostEqual(ramp_cadence(self.PTS, 20000, 0.7), 0.475)

    def test_unset_uses_default(self):
        self.assertEqual(ramp_cadence(parse_ramp(''), 20000, 0.7), 0.7)

    def test_refuses_below_game_gate(self):
        with self.assertRaises(ValueError):
            parse_ramp('0:0.15')


if __name__ == '__main__':
    unittest.main()
