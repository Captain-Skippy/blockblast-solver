"""Offline CLI wiring: stop before OCR, file writes, target lookup or input."""
import os,sys,types,unittest,contextlib,io
from unittest.mock import patch
sys.modules.setdefault('video',types.SimpleNamespace(VideoStream=None))
sys.modules.setdefault('input_transport',types.SimpleNamespace(InputTransport=None))
sys.modules.setdefault('probe',types.SimpleNamespace(ADB='unused',target=lambda:None))
import fast_play

class Tests(unittest.TestCase):
    def parse_to_reader(self,args,expected):
        with patch.object(sys,'argv',['fast_play.py','unused','--weights','unused']+args),patch.object(fast_play,'ScreenReader',side_effect=RuntimeError('offline OCR sentinel')) as reader,patch.object(fast_play,'target',side_effect=AssertionError('device lookup')):
            with self.assertRaisesRegex(RuntimeError,'offline OCR sentinel'):fast_play.main()
            reader.assert_called_once_with(wide_scores=expected)
    def test_flag_off_by_default(self):
        with patch.dict(os.environ,{'BB_WIDE_SCORE_READER':'0'}):self.parse_to_reader(['--observe-score'],False)
    def test_environment_switch_reaches_identical_common_controller_profile(self):
        with patch.dict(os.environ,{'BB_WIDE_SCORE_READER':'1'}):self.parse_to_reader(['--observe-score'],True)
    def test_flag_reaches_reader(self):self.parse_to_reader(['--observe-score','--wide-score-reader'],True)
    def test_flag_requires_observation_before_device_lookup(self):
        with patch.object(sys,'argv',['fast_play.py','unused','--weights','unused','--wide-score-reader']),patch.object(fast_play,'ScreenReader') as reader,patch.object(fast_play,'target',side_effect=AssertionError('device lookup')),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):fast_play.main()
            reader.assert_not_called()
if __name__=='__main__':unittest.main()
