import unittest
from halt_recovery import HaltBackoff,halt_reason
class Tests(unittest.TestCase):
 def test_halts_longer_than_old_15_second_gate_still_back_off(self):
  p=HaltBackoff();self.assertEqual([p.observe('focus',t) for t in (0,20,40,70,90,110,140,160,180)], [0,0,30,0,0,60,0,0,120])
 def test_different_reason_or_success_resets_storm(self):
  p=HaltBackoff();p.observe('focus',0);p.observe('focus',20)
  self.assertEqual(p.observe('video',40),0);self.assertEqual(p.observe(None,50),0)
  self.assertEqual(p.observe('focus',60),0)
 def test_old_failures_expire(self):
  p=HaltBackoff();self.assertEqual([p.observe('focus',t) for t in (0,91,182)], [0,0,0])
 def test_reason_comes_from_this_controller_output(self):
  self.assertEqual(halt_reason('HALT: focus\ntraceback\nEND trays 3 moves 9 16s'), 'HALT: focus')
  self.assertIsNone(halt_reason('STOP file present\nEND trays 2 moves 6 17s'))
if __name__=='__main__':unittest.main()
