"""Test device selection without reading or writing a phone."""
import subprocess
from unittest.mock import patch

import pytest
import run


@pytest.mark.parametrize('cli,expected', [([], 'fallback'), (['--serial', 'selected'], 'selected')])
def test_target_consistency(tmp_path, monkeypatch, cli, expected):
    monkeypatch.setenv('BB_SERIAL', 'fallback')
    monkeypatch.setenv('BB_SCRCPY_SERVER', __file__)
    monkeypatch.setenv('BB_WIDE_SCORE_READER', '1')
    with patch.object(subprocess, 'run') as adb, patch.object(subprocess, 'call', return_value=0) as launch:
        assert run.main(['--base', str(tmp_path), *cli]) == 0
    calls = [call.args[0] for call in adb.call_args_list if 'push' in call.args[0]]
    assert len(calls) == 1 and calls[0][1:3] == ['-s', expected]
    env = launch.call_args.kwargs['env']
    assert env['BB_SERIAL'] == expected
    assert env['BB_WIDE_SCORE_READER'] == '1'
