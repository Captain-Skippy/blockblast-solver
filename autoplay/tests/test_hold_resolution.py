"""Device-free evidence and crash-recovery tests for automatic holds."""
import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import hold_resolution as h

class Tests(unittest.TestCase):
    def setUp(self):
        self.state=dict(score=100,combo=900,blanks=1,remaining_at_clear=0,remembered=900,slot=0)
        self.cp=dict(board=0,state=self.state,trays=10,moves=30)
        self.p=dict(kind='drag',board=0,state=self.state,pieces=[[0,[[0,0]]],[1,[[0,0]]],[2,[[0,0]]]],attempts=1)
        self.events=[dict(kind='start',time=0,args=dict(require_drag_proof='True',verified_reentry='True',guard_any_placement='True')),
                     dict(kind='score_observation',time=1,score=1000,modeled_score=100,ratio=1)]
        self.samples=[dict(time=t,screen='game',board=1,pieces=self.p['pieces'][1:],score=1001) for t in (10,10.3,10.6)]
    def step(self,b,s,c,x,y):return 1,dict(s,score=101,blanks=2,slot=1)
    def normalize(self,s,mode):return dict(s,blanks=0,remaining_at_clear=0,remembered=0)
    def plan(self,**kw):
        args=dict(checkpoint=self.cp,pending=self.p,hold='drag unproved',events=self.events,samples=self.samples,pending_at=2,hold_at=3,step=self.step,normalize=self.normalize)
        args.update(kw);return h.plan_resolution(**args)
    def test_single_drag_is_reconstructed_without_restoring_combo(self):
        plan=self.plan();self.assertEqual(plan['after']['moves'],31)
        self.assertEqual(plan['after']['state']['combo'],900);self.assertEqual(plan['after']['state']['blanks'],2)
    def test_exact_three_direct_samples_required(self):
        self.assertIsNone(self.plan(samples=self.samples[:2]))
        for field,value in [('board',2),('score',1100),('pieces',[]),('screen','home'),('time',4)]:
            samples=copy.deepcopy(self.samples);samples[-1][field]=value
            self.assertIsNone(self.plan(samples=samples))
    def test_short_span_refuses_but_clipped_score_is_corroborating_only(self):
        self.assertIsNone(self.plan(samples=[dict(s,time=10+i*.1) for i,s in enumerate(self.samples)]))
        self.assertIsNotNone(self.plan(samples=[dict(s,score=None) for s in self.samples]))
    def test_checkpoint_and_send_debt_must_be_known(self):
        self.assertIsNone(self.plan(checkpoint=dict(self.cp,board=2)))
        self.assertIsNone(self.plan(pending=dict(self.p,state=dict(self.state,blanks=2))))
    def test_later_input_or_reentry_blocks_reconstruction(self):
        for kind in ('tray','start','reconcile','misplaced','relaunch'):
            self.assertIsNone(self.plan(events=self.events+[dict(time=3,kind=kind,args={})]))
    def test_score_window_must_agree(self):
        self.assertIsNone(self.plan(samples=[dict(s,score=1100) for s in self.samples]))
        self.assertIsNotNone(self.plan(events=self.events[:1]))
    def test_legacy_multiple_sends_need_exact_block_points(self):
        events=self.events+[dict(kind='drag_retry',time=3),dict(kind='drag_retry',time=4)]
        p=dict(self.p);p.pop('attempts')
        self.assertIsNotNone(self.plan(pending=p,events=events))
        self.assertIsNone(self.plan(pending=p,events=events,samples=[dict(s,score=1002) for s in self.samples]))
        self.assertIsNone(self.plan(pending=p,events=events+[dict(kind='drag_retry',time=5)]))
    def test_unchanged_bounce_does_not_advance(self):
        samples=[dict(s,board=0,pieces=self.p['pieces'],score=1000) for s in self.samples]
        plan=self.plan(samples=samples);self.assertEqual(plan['after'],self.cp)
    def test_warm_entry_requires_logged_gear_and_exact_original_score(self):
        p=dict(self.p,kind='entry',score=1000)
        samples=[dict(s,board=0,pieces=p['pieces'],score=1000) for s in self.samples]
        events=self.events+[dict(time=3,kind='relaunch',mode='gear')]
        plan=self.plan(pending=p,samples=samples,events=events)
        self.assertEqual(plan['after']['state']['combo'],900);self.assertEqual(plan['after']['state']['blanks'],0)
        self.assertIsNone(self.plan(pending=p,samples=samples,events=self.events))
        self.assertIsNone(self.plan(pending=p,samples=samples,events=self.events+[dict(time=3,kind='relaunch',mode='full')]))
        self.assertIsNone(self.plan(pending=p,samples=samples,events=events+[dict(time=4,kind='tray')]))
    def test_bad_entry_score_is_repaired_only_by_accepted_numeric_window(self):
        p=dict(self.p,kind='entry',score=300)
        samples=[dict(s,board=0,pieces=p['pieces'],score=1000) for s in self.samples]
        events=self.events+[dict(kind='score_observation',time=2.1,score=300,modeled_score=100,ratio=1,rejected='score decreased'),dict(time=3,kind='relaunch',mode='gear')]
        self.assertIsNotNone(self.plan(pending=p,samples=samples,events=events))
        self.assertIsNone(self.plan(pending=p,samples=[dict(s,score=1007) for s in samples],events=events))
    def test_rejected_ocr_hold_can_resolve_but_native_divergence_cannot(self):
        cp=dict(self.cp,board=1,state=dict(self.state,score=101,slot=1))
        self.assertIsNotNone(self.plan(checkpoint=cp,pending=None,hold='score observation rejected: score decreased'))
        self.assertIsNone(self.plan(checkpoint=cp,pending=None,hold='native score increment diverged'))
    def test_ocr_only_hold_resolves_without_journal(self):
        cp=dict(self.cp,board=1,state=dict(self.state,score=101,slot=1))
        self.assertIsNotNone(self.plan(checkpoint=cp,pending=None,hold='score observation unavailable'))
        self.assertIsNone(self.plan(checkpoint=cp,pending=None,hold='native increment diverged'))
        self.assertIsNone(self.plan(checkpoint=cp,pending=None,hold='unknown screen'))
    def test_clipped_entry_score_needs_only_exact_logged_warm_scene(self):
        p=dict(self.p,kind='entry',score=1000)
        samples=[dict(s,board=0,pieces=p['pieces'],score=None) for s in self.samples]
        events=self.events+[dict(time=3,kind='relaunch',mode='gear')]
        self.assertIsNotNone(self.plan(pending=p,samples=samples,events=events))
        self.assertIsNone(self.plan(pending=p,samples=samples,events=events+[dict(time=4,kind='tray')]))
    def test_one_send_drag_score_is_optional_but_legacy_many_send_history_is_not(self):
        samples=[dict(s,score=None) for s in self.samples]
        self.assertIsNotNone(self.plan(samples=samples))
        p=dict(self.p);p.pop('attempts')
        self.assertIsNone(self.plan(pending=p,samples=samples,events=self.events+[dict(time=3,kind='drag_retry')]))
    def test_crash_after_checkpoint_can_finish_only_same_native_scene(self):
        intent=dict(self.plan(),time=12)
        samples=[dict(s,time=s['time']+10) for s in self.samples]
        for cp,p in ((self.cp,self.p),(intent['after'],self.p),(intent['after'],None)):
            self.assertIsNotNone(self.plan(checkpoint=cp,pending=p,samples=samples,intent=intent,hold_at=13))
        self.assertIsNone(self.plan(checkpoint=intent['after'],samples=[dict(s,score=1002) for s in samples],intent=intent,hold_at=13))
        self.assertIsNone(self.plan(samples=samples,intent=intent,hold_at=13,events=self.events+[dict(time=14,kind='tray')]))
    def test_commit_failure_keeps_intent_and_hold_for_proof_again(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as td:
            print('Delete exact test scratch directory:',td)
            run=Path(td);(run/'COMBO_HOLD').write_text('drag');h.atomic(run/'state.json',self.cp);h.atomic(run/'combo-pending.json',self.p)
            real_atomic=h.atomic
            def interrupted(path,value):
                if path.name=='state.json':raise OSError('interrupted checkpoint')
                real_atomic(path,value)
            with patch.object(h,'atomic',side_effect=interrupted):
                with self.assertRaises(OSError):h.commit_resolution(run,self.plan(),12)
            self.assertTrue((run/'COMBO_HOLD').exists());self.assertTrue((run/'combo-resolution.json').exists())
            h.commit_resolution(run,json.loads((run/'combo-resolution.json').read_text()),13)
            self.assertFalse((run/'COMBO_HOLD').exists());self.assertFalse((run/'combo-pending.json').exists())
            self.assertEqual(json.loads((run/'state.json').read_text())['moves'],31)
    def run_supervisor_recovery(self,ambiguous=False):
        import sys,types,os,numpy as np
        sys.modules.setdefault('probe',types.SimpleNamespace(ADB='forbidden-adb',target=lambda:(_ for _ in ()).throw(AssertionError('live target forbidden'))))
        import supervise,fast_play,live_vision,score_observation,bbpy
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as td:
            print('Delete exact test scratch directory:',td)
            base=Path(td);run=base/'game-01';run.mkdir()
            h.atomic(run/'state.json',self.cp);h.atomic(run/'combo-pending.json',self.p)
            marker=run/'COMBO_HOLD';marker.write_text('drag unproved');os.utime(marker,(3,3));os.utime(run/'combo-pending.json',(2,2))
            events=copy.deepcopy(self.events);events[0]['args'].update(combo_multiple='0',combo_time='1',perfect_protect='0')
            (run/'trays.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
            clock=[10.];raw=np.zeros((2400,1080,3),dtype=np.uint8)
            reader=types.SimpleNamespace(normalized=lambda im:raw,score=lambda im:1001)
            engine=types.SimpleNamespace(step=lambda b,st,m,n:self.step(b,st,None,None,None))
            with patch.object(supervise.time,'time',side_effect=lambda:clock[0]),patch.object(supervise.time,'sleep',side_effect=lambda n:clock.__setitem__(0,clock[0]+n)),patch.object(supervise,'screen',return_value=(b'',raw)) as capture,patch.object(supervise,'classify',return_value='game'),patch.object(live_vision,'decode_board',return_value=7 if ambiguous else 1),patch.object(fast_play,'decode_pieces_bounds',return_value=[types.SimpleNamespace(slot=i,cells=[(0,0)]) for i in (1,2)]),patch.object(score_observation,'ScreenReader',return_value=reader),patch.object(bbpy,'Engine',return_value=engine),patch.object(supervise.subprocess,'run',return_value=types.SimpleNamespace(returncode=0,stdout='',stderr='')) as external:
                result=supervise.resolve_hold(run,base,'forbidden-serial',5)
            self.assertGreaterEqual(capture.call_count,3)
            if ambiguous:self.assertGreaterEqual(clock[0]-10,5)
            if ambiguous:
                self.assertFalse(result);self.assertTrue(marker.exists());self.assertEqual(json.loads((run/'state.json').read_text()),self.cp)
                self.assertTrue(any(e['kind']=='combo_hold_timeout' for e in map(json.loads,(run/'trays.jsonl').read_text().splitlines())))
                self.assertTrue(all('threads' in c.args[0][0] and c.args[0][1:3]==['send',__import__('app_restart').lead_wake()[1]] for c in external.call_args_list))
            else:
                self.assertTrue(result);self.assertFalse(marker.exists());self.assertEqual(json.loads((run/'state.json').read_text())['moves'],31);external.assert_not_called()
    def test_supervisor_real_recovery_path_is_no_input(self):self.run_supervisor_recovery()
    def test_supervisor_timeout_preserves_all_ambiguous_state(self):self.run_supervisor_recovery(True)
    def test_ambiguous_timeout_stops_instead_of_manufacturing_a_reentry(self):
        self.assertFalse(h.hold_timed_out(0,299));self.assertTrue(h.hold_timed_out(0,300))
        self.assertIsNone(self.plan(samples=[dict(s,board=7) for s in self.samples]))

if __name__=='__main__':unittest.main()
