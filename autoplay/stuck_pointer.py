"""Release an injected touch left held after the input helper died mid-drag.

Emulator stalls make the helper's synchronous DOWN outlive its response
deadline; the controller then kills the helper and the dispatcher keeps the
pointer down, so the piece hangs over the tray and the supervisor sees an
unknown screen. This is the manual recovery the lead did ~25 times on
2026-10-13/14: with the helper gone and the game focused, move the pointer
back to its pickup (if it had moved) and send one CANCEL there. The
controller's normal restart path then rereads the board.

Anything that does not match that exact proven shape is left alone, so the
supervisor's existing 120 s hold still applies.
"""
import gzip
import json
import re
import time

GAME = 'com.block.juggle/org.cocos2dx.javascript.AppActivity'
TRAY_Y = (1700, 1950)       # piece pickups in the tray row (recorded: 1816-1824)
HELPER = 'BlockBlastInput'

_EVENT = re.compile(r'MotionEvent\(deviceId=(-?\d+), eventTime=(\d+),.*?action=([A-Z_]+(?:\(\d+\))?),'
                    r'.*?pointers=\[0: \(([-\d.]+), ([-\d.]+)\)')
_TOUCHED = re.compile(r"name='([^']*)'.*?mDeviceStates=(-?\d+):\[touchingPointers=\[([^\]]*)\], "
                      r"downTimeInTarget=(\d+)")


def section(text, start, stops):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith(start):
            out = [line]
            for nxt in lines[i+1:]:
                if any(nxt.strip().startswith(s) for s in stops):
                    break
                out.append(nxt)
            return out
    return None


def parse_dispatcher(text):
    """Facts from `dumpsys input` needed to decide a release. Pure function."""
    head = section(text, 'Input Dispatcher State:', ('Display:',)) or []
    joined = '\n'.join(head)
    frozen = re.search(r'DispatchFrozen: (\w+)', joined)
    focus = re.search(r"FocusedWindows:\s*\n\s*displayId=0, name='([^']*)'", joined)
    touch = None
    for line in head:
        s = line.strip()
        if s.startswith('TouchStates'):
            touch = '<no displays touched>' not in s
    touched = []
    for line in head:
        m = _TOUCHED.search(line)
        if m:
            touched.append(dict(window=m.group(1), device=int(m.group(2)),
                                pointers=m.group(3), down_time=int(m.group(4))))
    recent = []
    queue = section(text, 'RecentQueue:', ('PendingEvent:', 'InboundQueue:', 'CommandQueue:', 'Connections:')) or []
    for line in queue:
        m = _EVENT.search(line)
        if m:
            recent.append(dict(device=int(m.group(1)), time=int(m.group(2)), action=m.group(3),
                               x=float(m.group(4)), y=float(m.group(5))))
    return dict(dispatcher=bool(head), frozen=None if not frozen else frozen.group(1) == 'true',
                focused=focus.group(1) if focus else None, touch_reported=touch,
                touched=touched, recent=recent)


def plan_release(info):
    """Return {'action': 'none'|'cancel'|'refuse', ...}. Never guesses."""
    if not info['dispatcher'] or info['touch_reported'] is None:
        return dict(action='refuse', reason='dispatcher state not found')
    if not info['touch_reported'] and not info['touched']:
        return dict(action='none', reason='no displays touched')
    if info['frozen'] is not False:
        return dict(action='refuse', reason='dispatch frozen or unknown')
    if not info['focused'] or GAME not in info['focused']:
        return dict(action='refuse', reason='game window not focused')
    game = [t for t in info['touched'] if GAME in t['window']]
    others = [t for t in info['touched'] if GAME not in t['window'] and not t['window'].startswith('[Gesture Monitor]')]
    if len(game) != 1 or others:
        return dict(action='refuse', reason='touch is not one pointer on the game window')
    held = game[0]
    if held['pointers'].count('Pointer(') != 1:
        return dict(action='refuse', reason='not exactly one held pointer')
    stream = [e for e in info['recent'] if e['device'] == held['device']]
    down = [i for i, e in enumerate(stream) if e['action'] == 'DOWN' and e['time'] == held['down_time']]
    if len(down) != 1:
        return dict(action='refuse', reason='held DOWN not in recent queue')
    pickup, after = stream[down[0]], stream[down[0]+1:]
    if any(e['action'] != 'MOVE' for e in after):
        return dict(action='refuse', reason='held stream has events other than MOVE after DOWN')
    if not TRAY_Y[0] <= pickup['y'] <= TRAY_Y[1]:
        return dict(action='refuse', reason='held DOWN is not a tray pickup')
    last = after[-1] if after else pickup
    x, y = int(round(pickup['x'])), int(round(pickup['y']))
    return dict(action='cancel', x=x, y=y, moved=(last['x'], last['y']) != (pickup['x'], pickup['y']),
                last=[last['x'], last['y']], moves=len(after), down_time=held['down_time'])


def release(shell, receipt_dir, clock=time.time):
    """One bounded attempt. `shell(args)` runs `adb -s SERIAL shell args` and returns stdout.

    Sends input only for an exact 'cancel' plan, and only after the helper is gone.
    Returns the receipt dict; receipt['released'] is True only if the dispatcher
    reports no touched display afterwards.
    """
    receipt = dict(started=clock())
    ps = shell(['ps', '-A', '-o', 'PID,ARGS'])
    receipt['helper_alive'] = HELPER in ps
    if receipt['helper_alive']:
        receipt.update(plan=dict(action='refuse', reason='input helper still running'), released=False)
        return receipt
    before = shell(['dumpsys', 'input'])
    plan = plan_release(parse_dispatcher(before))
    receipt['plan'] = plan
    if plan['action'] != 'cancel':
        receipt['released'] = plan['action'] == 'none'
        return receipt
    receipt_dir.mkdir(parents=True, exist_ok=True)
    (receipt_dir/'input-before.txt.gz').write_bytes(gzip.compress(before.encode()))
    x, y = str(plan['x']), str(plan['y'])
    sent = []
    if plan['moved']:
        shell(['input', 'touchscreen', 'motionevent', 'MOVE', x, y]); sent.append(['MOVE', x, y])
    shell(['input', 'touchscreen', 'motionevent', 'CANCEL', x, y]); sent.append(['CANCEL', x, y])
    receipt['sent'] = sent
    time.sleep(.3)
    after = shell(['dumpsys', 'input'])
    (receipt_dir/'input-after.txt.gz').write_bytes(gzip.compress(after.encode()))
    check = parse_dispatcher(after)
    receipt['released'] = check['touch_reported'] is False and not check['touched']
    receipt['completed'] = clock()
    (receipt_dir/'receipt.json').write_text(json.dumps(receipt, indent=1))
    return receipt


if __name__ == '__main__':
    # Read-only rehearsal: print what the supervisor would do on SERIAL now. Sends no input.
    import argparse, subprocess, sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'code'))
    from device_profile import ADB
    p = argparse.ArgumentParser(description='Read-only: print the stuck-pointer plan for one device (no input).')
    p.add_argument('serial')
    a = p.parse_args()
    sh = lambda args: subprocess.run([str(ADB), '-s', a.serial, 'shell', *args], capture_output=True,
                                     text=True, errors='replace', timeout=20, check=True).stdout
    alive = HELPER in sh(['ps', '-A', '-o', 'PID,ARGS'])
    print(json.dumps(dict(serial=a.serial, helper_alive=alive,
                          plan=plan_release(parse_dispatcher(sh(['dumpsys', 'input'])))), indent=1))
