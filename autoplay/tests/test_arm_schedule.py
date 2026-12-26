import importlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from arm_schedule import ArmSchedule

class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ('libA.so', 'libB.so', 'A.json', 'B.json', 'hard.json'):
            (self.root / name).write_text(name)
        self.path = self.root / 'schedule.json'
        self.data = dict(version=1, start_game=9, games=['A', 'B'] * 6,
            arms={n:dict(library=f'lib{n}.so', weights=f'{n}.json',
                         flags=['--hard-weights', 'hard.json', '--careful-hard']) for n in ('A','B')})
        self.save()
    def save(self):
        self.path.write_text(json.dumps(self.data))
    def test_alternation_and_quota(self):
        s=ArmSchedule(self.path,self.root)
        self.assertIsNone(s.profile(8))
        self.assertEqual([s.profile(i)['arm'] for i in range(9,21)],['A','B']*6)
        self.assertTrue(s.exhausted(21))
        with self.assertRaises(ValueError): s.profile(21)
    def test_warm_game_unchanged_and_receipt_pinned(self):
        s=ArmSchedule(self.path,self.root)
        run=self.root/'game-09';run.mkdir()
        self.assertEqual(s.controller(8,run,'old.json',['--sync-reset-state']),('old.json',['--sync-reset-state'],None))
        weights,args,env=s.controller(9,run,'old.json',['--sync-reset-state'])
        self.assertEqual(env['BB_LIB'],str(self.root/'libA.so'))
        self.assertEqual(args[0],'--sync-reset-state')
        self.assertEqual(json.loads((run/'arm.json').read_text())['arm'],'A')
        self.assertEqual(s.controller(9,run,'old.json',['--sync-reset-state'])[0],weights)
        with self.assertRaises(ValueError):s.controller(9,run,'old.json',['--protect-combo'])
        self.data['games'][0]='B';self.save()
        with self.assertRaises(ValueError):ArmSchedule(self.path,self.root).controller(9,run,'old.json',['--sync-reset-state'])
    def test_changed_library_and_bad_flag_refused(self):
        s=ArmSchedule(self.path,self.root);run=self.root/'game-09';run.mkdir()
        (self.root/'libA.so').write_text('changed')
        with self.assertRaises(ValueError):s.controller(9,run,'old',[])
        self.data['arms']['A']['flags']=['--state','override.json'];self.save()
        with self.assertRaises(ValueError):ArmSchedule(self.path,self.root)
    def test_supervisor_fake_games_stop_before_thirteenth(self):
        # All device entry points are replaced; no ADB or controller process runs.
        import supervise
        self.data['start_game']=1;self.data['games']=['A','B'];self.save()
        base=self.root/'base';calls=[];kinds=iter(['game','gameover','game','gameover'])
        def fake_run(cmd,**kwargs):
            calls.append((cmd,kwargs))
            return SimpleNamespace(returncode=0)
        with patch.object(supervise,'screen',side_effect=lambda serial:(b'png',next(kinds))), \
             patch.object(supervise,'classify',side_effect=lambda im:im), \
             patch.object(supervise,'target',return_value='fake-offline'), \
             patch.object(supervise,'require_ocr',return_value=('fake','1')), \
             patch.object(supervise.subprocess,'run',side_effect=fake_run), \
             patch.object(supervise.time,'sleep'), \
             patch.object(supervise.sys,'argv',['supervise',str(base),'--arm-schedule',str(self.path)]), \
             patch.object(supervise,'HERE',self.root):
            supervise.main()
        controllers=[c for c in calls if '--live' in c[0]]
        taps=[c for c in calls if 'tap' in c[0]]
        self.assertEqual(len(controllers),2);self.assertEqual(len(taps),1)
        self.assertEqual([c[1]['env']['BB_LIB'] for c in controllers],[str(self.root/'libA.so'),str(self.root/'libB.so')])
        self.assertEqual([json.loads((base/f'game-{i:02d}'/'arm.json').read_text())['arm'] for i in (1,2)],['A','B'])
        self.assertEqual(json.loads((base/'arm-cursor.json').read_text()),dict(game=2,pending_game=True))
    def test_restart_on_finished_screen_does_not_skip_arm(self):
        import supervise
        self.data['start_game']=1;self.data['games']=['A','B'];self.save()
        base=self.root/'base';base.mkdir();(base/'game-01').mkdir()
        (base/'arm-cursor.json').write_text(json.dumps(dict(game=1,pending_game=True)))
        kinds=iter(['gameover','game','gameover']);calls=[]
        with patch.object(supervise,'screen',side_effect=lambda serial:(b'png',next(kinds))), \
             patch.object(supervise,'classify',side_effect=lambda im:im), \
             patch.object(supervise,'target',return_value='fake'), \
             patch.object(supervise,'require_ocr',return_value=('fake','1')), \
             patch.object(supervise.subprocess,'run',side_effect=lambda cmd,**kw:(calls.append((cmd,kw)) or SimpleNamespace(returncode=0))), \
             patch.object(supervise.time,'sleep'), \
             patch.object(supervise.sys,'argv',['supervise',str(base),'--arm-schedule',str(self.path)]), \
             patch.object(supervise,'HERE',self.root):supervise.main()
        controllers=[c for c in calls if '--live' in c[0]]
        self.assertEqual(len(controllers),1);self.assertEqual(controllers[0][1]['env']['BB_LIB'],str(self.root/'libB.so'))

if __name__=='__main__':unittest.main()
