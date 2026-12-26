"""Device-free retirement of automatic speed-based restart evidence."""
import json,tempfile,unittest
from pathlib import Path
import app_restart as r

class NoRateTriggerTests(unittest.TestCase):
 def test_old_flat_or_ramp_baseline_is_retired_preserving_app_age(self):
  for context in ({'release':'auto2','cadence_ramp':'0:0.3'}, {'release':'auto5','cadence_ramp':'6000:0.25,34000:0.7'}):
   with self.subTest(context=context),tempfile.TemporaryDirectory() as td:
    path=Path(td)/'policy.json';r.atomic(path,dict(last_restart=1000,baseline=100,samples=[],previous={'time':1001},rate_context=context,rate_eligible_after=0,log_offset=123))
    p=r.RestartPolicy(path,3400,2400)
    self.assertEqual(p.data['last_restart'],1000)
    self.assertFalse(p.data['rate_trigger_enabled']);self.assertNotIn('baseline',p.data)
    self.assertIsNone(p.reason(3400,700000));self.assertIsNone(p.reason(10000,700000))
    self.assertIn('4 hours',p.reason(15400,700000));self.assertIn('PSS',p.reason(3400,1464844))
 def test_even_stale_slow_or_stalled_evidence_never_triggers(self):
  with tempfile.TemporaryDirectory() as td:
   p=r.RestartPolicy(Path(td)/'policy.json',1000,0)
   for samples in ([],[dict(start=1000,time=10000,work=8999)]):
    p.data.update(baseline=100,samples=samples,previous=dict(time=1000))
    for now in (1000,1600,3400,10000):self.assertIsNone(p.reason(now,700000))
 def test_successful_restart_updates_age_and_survives_supervisor_change(self):
  with tempfile.TemporaryDirectory() as td:
   path=Path(td)/'policy.json';p=r.RestartPolicy(path,1000,700);self.assertEqual(p.data['last_restart'],300)
   p.restarted(2000);q=r.RestartPolicy(path,3400,1400);self.assertEqual(q.data['last_restart'],2000)
   self.assertIsNone(q.reason(16399,700000));self.assertIn('4 hours',q.reason(16400,700000))
 def test_unreadable_age_metadata_fails_without_inventing_a_restart_time(self):
  with tempfile.TemporaryDirectory() as td:
   path=Path(td)/'policy.json'
   for value in ('unknown',None,float('nan'),float('inf')):
    r.atomic(path,dict(last_restart=value))
    with self.assertRaises(ValueError):r.RestartPolicy(path,1000,0)

if __name__=='__main__':unittest.main()
