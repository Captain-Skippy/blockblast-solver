#!/usr/bin/env python3
"""Start the autoplayer on a phone connected over USB (EXPERIMENTAL: tested on one Pixel at 1080x2400).

    python3 autoplay/run.py --base ~/blockblast-runs            # start (or resume) play
    touch ~/blockblast-runs/STOP                                 # stop after the current controller exits

Reference settings from Game 51. Read autoplay/README.md first.
"""
import argparse
import gzip
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = ROOT / 'blockblast' / 'data'

# The Game 51 configuration (229T+, 1.1M+ consecutive hard-mode trays with zero deaths).
LIVE_FLAGS = (
    '--helper-dex', '/data/local/tmp/block-blast-input2.dex', '--first-delay', '0.0',
    '--drag-ms', '70', '--drag-min-ms', '60', '--drag-px-per-ms', '12',
    '--gap', '0.0', '--clear-gap', '0.0', '--cadence', '0.7', '--cadence-ramp', '0:0.3', '--aim-dy', '0',
    '--crowd-threshold', '20', '--K', '16', '--M', '48', '--combo-multiple', '0',
    '--combo-time', '1', '--perfect-protect', '0', '--relaunch-every', '72',
    '--reset-slip', '8', '--reset-mode', 'gear', '--reset-pad', '.1,.05,.1,.05',
    '--ocr-every', '30', '--max-trays', '1000000', '--tray-decoder', 'float',
    '--settle-ms', '-1', '--combo-guard', '5', '--video-source', 'scrcpy',
    '--careful-fill', '24', '--careful-drag-ms', '90', '--hard-crowd', '20', '--careful-hard',
    '--sync-reset-state', '--tray-consensus', '--checkpoint-moves',
    '--sticky-regime', '--reentry-any-combo', '--crowd-confirm-fill', '30',
    '--slow-file', '--early-tray-confirm', '--combo-guard2', '--adaptive-cadence',
    '--avoid-dup-trap', '--late-landing-grace', '2.0',
    '--auto-app-restart', '--history-restart', '--history-restart-bytes', '2075000',
    '--sqlite-mode', 'wal',
    '--hard-lookahead', '--hard-lookahead-params',
    'm=12,k=6,mix=0.5,ds=3,dealer=1,exact=1,xmix=0.5,veto=1,veto_hi9=0.9,veto2=1,veto2_depth=6,veto2_s=128,qf=0.2,lastc=1,gd=1,qsmall=1,hist=1,fm=1,veto_max=1',
    '--focus-recheck')


def weights(base):
    """The supervisor reads plain JSON weights; unpack the repo's copies into the run folder once."""
    out = base / 'weights'
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name in ('friendly', 'hard'):
        dst = out / f'{name}.json'
        src = DATA / f'{name}.json.gz'
        if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
            dst.write_bytes(gzip.decompress(src.read_bytes()))
        paths[name] = dst
    return paths


def command(base, hours):
    w = weights(base)
    return [sys.executable, str(HERE / 'supervise.py'), str(base), '--weights', str(w['friendly']),
            '--hard-weights', str(w['hard']), '--hours', str(hours), *LIVE_FLAGS]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--base', type=Path, default=Path('blockblast-runs'),
                    help='folder for game logs, checkpoints and screenshots (one game-NN folder per game)')
    ap.add_argument('--hours', type=float, default=168, help='stop after this many hours (default 168)')
    ap.add_argument('--serial', help='adb serial of the phone (default: the only connected device)')
    ap.add_argument('--threads', type=int, default=8, help='planner threads (default 8)')
    ap.add_argument('--print', action='store_true', help='print the supervisor command and exit')
    a = ap.parse_args(argv)
    if not any((ROOT / 'blockblast' / n).exists() for n in ('_engine.so', '_engine.dylib')):
        subprocess.run(['make', '-C', str(ROOT)], check=True)
    base = a.base.expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, OMP_NUM_THREADS=str(a.threads))
    env.setdefault('BB_SCRCPY_PORT', '27183')
    cmd = command(base, a.hours)
    if a.print:
        print(' '.join(cmd))
        return 0
    scrcpy = Path(env.get('BB_SCRCPY_SERVER') or Path.home() / '.local/share/scrcpy-server/scrcpy-server-v5.0.1')
    if not scrcpy.exists():
        print(f'scrcpy server 5.0.1 not found at {scrcpy}: download scrcpy-server-v5.0.1 from '
              'https://github.com/Genymobile/scrcpy/releases and set BB_SCRCPY_SERVER to its path', file=sys.stderr)
        return 2
    sys.path.insert(0, str(HERE))
    from device_profile import ADB, target
    serial = a.serial or target()
    # The touch helper runs on the phone from /data/local/tmp (no install, no root).
    subprocess.run([str(ADB), '-s', serial, 'push', str(HERE / 'input-helper' / 'block-blast-input2.dex'),
                    '/data/local/tmp/block-blast-input2.dex'], check=True, capture_output=True)
    env['BB_SERIAL'] = serial
    return subprocess.call(cmd, cwd=HERE, env=env)


if __name__ == '__main__':
    sys.exit(main())
