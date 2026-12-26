"""Opt-in Adventure-first restart. All uncertainties latch a hold before further input."""
import hashlib
import io
import json
import math
import re
import subprocess
import time
from pathlib import Path

MONITOR_INTERVAL = 60
PACKAGE = 'com.block.juggle'
ACTIVITY = PACKAGE + '/org.cocos2dx.javascript.AppActivity.Default'
HERE = Path(__file__).resolve().parent


def atomic(path, value):
    tmp = path.with_suffix(path.suffix + '.next')
    tmp.write_text(json.dumps(value, indent=2) + '\n')
    tmp.replace(path)


def send_notice(message):
    """Run the optional notification command (BB_NOTIFY_CMD, e.g. a script that pushes a phone
    notification) with `message` as its last argument. Returns a receipt dict, or None if unset."""
    import os, shlex
    cmd = os.environ.get('BB_NOTIFY_CMD')
    if not cmd:
        return None
    argv = shlex.split(cmd) + [message]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        return dict(command=argv[0], returncode=r.returncode, output=(r.stdout+r.stderr)[-1000:])
    except Exception as exc:
        return dict(command=argv[0], error=repr(exc))


def notify_hold(run, reason):
    """Tell the operator; delivery failures stay visible in the durable hold."""
    message = 'Block Blast restart HOLD: ' + reason + '; ' + str(run)
    receipt = send_notice(message)
    receipts = [receipt] if receipt else []
    atomic(run/'restart-alert.json', receipts)
    return receipts


class RestartHold(RuntimeError):
    pass


def hold(run, reason, notify=notify_hold, **details):
    atomic(run/'SUPERVISOR_HOLD.json', dict(time=time.time(), reason=reason, **details))
    notify(run, reason)
    raise RestartHold(reason)


def pss_kib(text):
    # TOTAL PSS already INCLUDES SwapPss. Never add it again.
    m = re.search(r'^\s*TOTAL PSS:\s*([\d,]+)\b', text, re.M)
    if not m:
        raise ValueError('missing TOTAL PSS')
    return int(m[1].replace(',', ''))


def elapsed_seconds(text):
    value = text.strip().split()[-1]
    days, _, clock = value.rpartition('-')
    fields = list(map(int, clock.split(':')))
    if len(fields) not in (2, 3):
        raise ValueError('unrecognized Android process elapsed time: '+value)
    return (int(days)*86400 if days else 0) + sum(v*60**i for i,v in enumerate(reversed(fields)))


class RestartPolicy:
    """Automatic triggers: memory and app age; optional statistics-history size (--history-restart). Speed belongs to the lead."""
    def __init__(self, path, now, process_age, history=None):
        self.path = path
        self.history = history   # history_restart.HistoryTrigger, opt-in (--history-restart)
        old = json.loads(path.read_text()) if path.exists() else {}
        last = old.get('last_restart', now-process_age)
        if not isinstance(last,(int,float)) or not math.isfinite(last):
            raise ValueError('invalid last app restart time')
        # Retire persisted rate evidence too, so rollback-era baselines cannot
        # become an automatic trigger in this release.
        self.data = dict(last_restart=last,supervisor_started=now,
                         policy_version=2,rate_trigger_enabled=False)
        self.save()

    def save(self):
        atomic(self.path,self.data)

    def reason(self, now, pss, run=None):
        if pss*1024 > 1_500_000_000:
            return 'TOTAL PSS > 1.5 GB'
        if now-self.data['last_restart'] >= 4*3600:
            return '4 hours since app restart'
        if self.history is not None:
            # Never raises: an estimator fault disables only this trigger and alerts.
            return self.history.reason(now, self.data['last_restart'], run)
        return None

    def evidence(self, run, device, now):
        if self.history is not None:
            self.history.evidence(run, device, now)

    def restarted(self, now):
        self.data['last_restart'] = now
        self.save()


def checkpoint_digest(cp):
    return hashlib.sha256(json.dumps(cp, sort_keys=True).encode()).hexdigest()


def settled_handoff(run, request, cp, pieces):
    """Called only after the controller's normal exact full-tray proof."""
    atomic(run/'restart-ready.json', dict(request=request, checkpoint=checkpoint_digest(cp),
                                        pieces=pieces, time=time.time()))


def perform_restart(run, io_device, notify=notify_hold, sqlite_mode=None):
    """Controller must be exited. No retries, recovery taps, Replay, or direct cold Classic.

    sqlite_mode (opt-in, sqlite_mode.SqliteMode): set the debug.sqlite.* properties just before
    `am start` and clear them once the game has opened jsb.sqlite, even if the restart fails."""
    restart = None
    stage = 'checkpoint'
    try:
        for marker in ('STOP', 'COMBO_HOLD', 'combo-pending.json', 'SUPERVISOR_HOLD.json', 'restart-active.json'):
            if (run/marker).exists():
                raise ValueError('unsafe marker '+marker)
        request = json.loads((run/'restart-request.json').read_text())
        ready = json.loads((run/'restart-ready.json').read_text())
        cp = json.loads((run/'state.json').read_text())
        if ready['request'] != request or ready['checkpoint'] != checkpoint_digest(cp) or cp.get('partial'):
            raise ValueError('settled checkpoint handshake mismatch')
        if len(ready['pieces']) != 3 or cp['state'].get('slot', 0) != 0:
            raise ValueError('checkpoint is not a full settled tray')
        nums = [int(p.name.split('-')[1]) for p in run.glob('restart-*') if p.is_dir() and p.name.split('-')[1].isdigit()]
        restart = run/f'restart-{max(nums, default=0)+1}';restart.mkdir()
        atomic(restart/'state-before.json', cp)
        atomic(restart/'request.json', request)
        atomic(run/'restart-active.json', dict(directory=str(restart), stage=stage))
        def guard_input():
            for marker in (run/'STOP', run.parent/'STOP', run/'COMBO_HOLD', run/'SUPERVISOR_HOLD.json'):
                if marker.exists():
                    raise ValueError('restart input stopped by '+str(marker))
        def command(*args):
            guard_input();return io_device.shell(*args)
        def tap(x,y):
            guard_input();io_device.tap(x,y)
        def verify(name):
            nonlocal stage
            stage = name
            atomic(run/'restart-active.json', dict(directory=str(restart), stage=stage))
            return io_device.verify(name, restart)
        before = verify('before')
        if (before['board'] != cp['board'] or before['pieces'] != ready['pieces']
                or not before.get('score_identity')):
            raise ValueError('before screen differs from settled checkpoint or unreadable score identity')
        atomic(restart/'scene-before.json', before)
        (restart/'pss-before.txt').write_text(io_device.meminfo())
        pss_kib((restart/'pss-before.txt').read_text())
        stage = 'network-before-stop';io_device.require_denied()
        command('input', 'keyevent', 'KEYCODE_HOME')
        verify('android-home')
        command('am', 'force-stop', PACKAGE)
        stage = 'network-before-launch';io_device.require_denied()
        if sqlite_mode is None:
            command('am', 'start', '-n', ACTIVITY)
        else:
            try:
                stage = 'sqlite-mode-set';sqlite_mode.apply(command)
                stage = 'launch';command('am', 'start', '-n', ACTIVITY)
                stage = 'sqlite-mode-open';sqlite_mode.wait_open(io_device.shell)
            finally:
                # Never guarded by STOP: other apps must get the platform defaults back.
                try:
                    sqlite_mode.clear(io_device.shell)
                finally:
                    atomic(restart/'sqlite-mode.json', sqlite_mode.log)
        verify('home')
        tap(540, 1570);verify('adventure')
        tap(540, 2280);verify('level')
        tap(100, 200);verify('adventure-back')
        tap(75, 165);verify('home-back')
        tap(600, 1780);after = verify('after')
        from restart_identity import same_scene
        if not same_scene(before, after):
            raise ValueError('restored score identity/board/tray mismatch')
        atomic(restart/'scene-after.json', after)
        stage = 'network-after';io_device.require_denied()
        (restart/'pss-after.txt').write_text(io_device.meminfo())
        pss_kib((restart/'pss-after.txt').read_text())
        if json.loads((run/'state.json').read_text()) != cp:
            raise ValueError('controller checkpoint changed during restart')
        result = dict(time=time.time(), status='restored_exactly', before=before, after=after,
                      pss_before_kib=pss_kib((restart/'pss-before.txt').read_text()),
                      pss_after_kib=pss_kib((restart/'pss-after.txt').read_text()))
        atomic(restart/'result.json', result)
        (run/'restart-active.json').unlink()
        # Consume only this transaction's handshake files after success.
        print('Remove exact completed restart handshakes:', run/'restart-ready.json', run/'restart-request.json', flush=True)
        (run/'restart-ready.json').unlink();(run/'restart-request.json').unlink()
        return result
    except Exception as exc:
        reason = 'automatic restart '+stage+': '+type(exc).__name__+': '+str(exc)
        failure_dir = restart or run
        if failure_dir is not None:
            atomic(failure_dir/'restart-failure.json', dict(time=time.time(), stage=stage, reason=reason))
            try:io_device.evidence(failure_dir/'restart-failure.png')
            except Exception as evidence_error:
                atomic(failure_dir/'evidence-error.json', dict(error=repr(evidence_error)))
        hold(run, reason, notify, restart=str(restart), stage=stage)


def restart_score(reader, im):
    """Current score, OCR votes checked against every visible glyph.

    Keeping the horizontal screen margins avoids a tight-crop Tesseract error
    reproduced at 41,179,522. Clipped digits need unique visual interpretations
    and a fully visible Best to bound digit count, never to supply a digit.
    """
    import numpy as np
    from collections import Counter
    from wide_score import masks, segments, glyph_options, read_wide
    crop = reader.normalized(im)[270:500, :]
    reads = []
    best_reading = None
    for color, threshold, mask in masks(crop, 'game'):
        parsed = segments(mask)
        if parsed is None:
            continue
        band, boxes = parsed
        n = len(boxes)
        if not 1 <= n <= 15:
            continue
        clipped = boxes[0][0] < 4 or boxes[-1][1] > crop.shape[1]-4
        if clipped:
            # A fully visible Best is an upper bound on a settled current score,
            # never its value. Equal digit count proves no extra digit is wholly
            # offscreen. Every clipped/current glyph must independently have ONE
            # visual interpretation; do not use the bound to choose a digit.
            if n < 10:
                continue
            if best_reading is None:
                best_reading = read_wide(reader, im, 'best')
            if best_reading is None or best_reading.source != 'full_width' or len(str(best_reading.score)) != n:
                continue
            options = [glyph_options(band[:,x:y], 'left' if i==0 and x<4 else
                       'right' if i==n-1 and y>crop.shape[1]-4 else None)
                       for i,(x,y) in enumerate(boxes)]
            if any(len(values) != 1 for values in options):
                continue
            digits = ''.join(next(iter(values)) for values in options)
            if digits[0] == '0' or int(digits) > best_reading.score:
                continue
            middle = band.copy();middle[:,:boxes[1][0]] = False;middle[:,boxes[-2][1]:] = False
            raw = np.pad(np.where(middle,0,255).astype('uint8'),30,constant_values=255)
            votes = [reader.text(raw,psm=psm).strip() for psm in (7,8,13)]
            if votes.count(digits[1:-1]) < 2:
                continue
            reads.append((int(digits),color,threshold))
            continue
        raw = np.pad(np.where(band, 0, 255).astype('uint8'), 30, constant_values=255)
        votes = [reader.text(raw, psm=psm).strip() for psm in (7,8,13)]
        winners = [value for value,count in Counter(votes).items()
                   if count >= 2 and re.fullmatch(r'\d{'+str(n)+r'}', value)]
        if len(winners) != 1:
            continue
        value = winners[0]
        if any(digit not in glyph_options(band[:,x:y]) for digit,(x,y) in zip(value,boxes)):
            continue
        reads.append((int(value),color,threshold))
    values = {value for value,_,_ in reads}
    if len(values) != 1 or len({(color,t) for _,color,t in reads}) < 2:
        return None
    value = values.pop()
    reader.restart_score_evidence = (dict(source='unique_visible_glyphs', best_upper_bound=best_reading.score)
        if best_reading is not None else dict(source='full_width'))
    return value


class DeviceIO:
    """Synchronous direct captures, fixed trusted UI anchors and independent score OCR."""
    def __init__(self, adb, serial):
        self.adb, self.serial = str(adb), serial
        from restart_identity import RestartReader
        self.reader = RestartReader(wide_scores=True)

    def shell(self, *args):
        return subprocess.check_output([self.adb, '-s', self.serial, 'shell', *args], text=True, timeout=20)

    def tap(self, x, y):
        self.shell('input', 'tap', str(x), str(y))

    def meminfo(self):
        return self.shell('dumpsys', 'meminfo', '-S', PACKAGE)

    def process_age(self):
        rows = self.shell('ps', '-A', '-o', 'ETIME,NAME').splitlines()
        return elapsed_seconds(next(r.split()[0] for r in rows if r.split()[-1] == PACKAGE))

    def require_denied(self):
        value = self.shell('cmd', 'connectivity', 'get-package-networking-enabled', PACKAGE).strip()
        if value != PACKAGE+':deny':
            raise ValueError('network block not proved: '+value)

    def capture(self):
        from PIL import Image
        png = subprocess.check_output([self.adb, '-s', self.serial, 'exec-out', 'screencap', '-p'], timeout=20)
        return png, self.reader.normalized(Image.open(io.BytesIO(png)).convert('RGB'))

    def evidence(self, path):
        png, _ = self.capture();path.write_bytes(png)

    @staticmethod
    def identity(im):
        import numpy as np
        from PIL import Image
        spec = json.loads((HERE/'fixtures/restart/anchors.json').read_text())
        matches = []
        for kind, anchors in spec.items():
            ok = True
            for item in anchors:
                x1,y1,x2,y2 = item['box']
                expected = np.array(Image.open(HERE/'fixtures/restart'/item['file']).convert('RGB')).astype('int16')
                got = im[y1:y2, x1:x2].astype('int16')
                if kind == 'classic':
                    # Crown shape is stable across Classic themes; its background and
                    # gear tint are not. Exact board/tray/score proof follows separately.
                    def crown(a, threshold=50):
                        corners=np.stack([a[:5,:5],a[:5,-5:],a[-5:,:5],a[-5:,-5:]])
                        background=np.median(corners,axis=(0,1,2))
                        return np.max(abs(a-background),axis=2)>threshold
                    # Low-contrast skins (gold crown on gold, game 43 Oct 22: max channel
                    # gap ~48) lose crown pixels at 50; relax only the live threshold and
                    # keep the reference outline fixed at 50.
                    b = crown(expected)
                    ok = any(np.count_nonzero(a & b)/max(1,np.count_nonzero(a | b)) >= .8
                             for a in (crown(got, t) for t in (50, 40, 30)))
                    break
                if got.shape != expected.shape or np.mean(np.max(abs(got-expected),axis=2) <= 35) < .92:
                    ok = False;break
            if ok:matches.append(kind)
        return matches[0] if len(matches)==1 else 'unknown'

    def classic_scene(self, im):
        from fast_play import decode_pieces_bounds
        from live_vision import decode_board
        from combo_safety import tray_key
        from restart_identity import score_identity
        if self.identity(im) != 'classic':
            return None
        board = decode_board(im)
        try:
            pieces = decode_pieces_bounds(im)
        except Exception:
            # Reuse the controller's existing independent lattice + floating
            # grid + full-size/complement/footprint proof, never a loose retry.
            from tray_lattice import decode_pieces_lattice
            from tray_early import confirm
            from bbpy import load_shapes
            catalog=set(load_shapes().values())
            pieces=confirm(im,decode_pieces_lattice(im),catalog)
        pieces = json.loads(json.dumps(tray_key(pieces)))
        if not 1 <= len(pieces) <= 3:return None
        proof = score_identity(self.reader, im, restart_score)
        if proof is None:return None
        return dict(kind='classic',board=board,pieces=pieces,**proof)

    def verify(self, stage, directory):
        import numpy as np
        if stage=='before':
            clear=getattr(getattr(self,'reader',None),'clear_restart_cache',None)
            if clear:clear()
        wanted = {'before':'classic', 'after':'classic', 'android-home':'android-home',
                  'adventure-back':'adventure', 'home-back':'home'}.get(stage, stage)
        # A short transition pause avoids capturing the previous screen at tap return.
        # Input still requires TWO matching direct captures, never this timer alone.
        time.sleep(.6 if stage not in ('before','after') else 2.5)
        deadline = time.monotonic()+25;previous = None;classic_seen=False
        while time.monotonic() < deadline:
            png, im = self.capture();(directory/(stage+'-latest.png')).write_bytes(png)
            kind = self.identity(im)
            if wanted == 'android-home':
                activity = self.shell('dumpsys', 'activity', 'activities')
                launcher = re.search(r'(?:mResumedActivity|topResumedActivity).*launcher', activity, re.I)
                if kind != 'unknown' or not launcher:
                    raise ValueError('Android HOME not proved by screenshot and foreground launcher')
                # Require a rendered, stable launcher image as well as OS identity.
                # This refuses black/loading frames without storing launcher templates.
                view = im[200:2200:8, ::8]
                if float(view.std()) < 15 or float(np.abs(np.diff(view.astype('int16'),axis=1)).mean()) < 1:
                    raise ValueError('Android HOME screenshot is blank/unrendered')
                key = dict(kind='android-home', visual=hashlib.sha256((view//16).tobytes()).hexdigest())
            elif kind != wanted:
                if kind != 'unknown':
                    raise ValueError('unexpected '+kind+' screen at '+stage)
                previous = None;time.sleep(.3);continue
            elif wanted == 'classic':
                try:
                    key = self.classic_scene(im)
                except Exception:
                    previous = None;time.sleep(.3);continue
                if key is None:
                    previous = None;time.sleep(.3);continue
            else:
                key = dict(kind=kind)
            if wanted=='classic'and not classic_seen:
                # Expensive OCR must leave one full window for a SECOND fresh
                # capture. Unknown screens still have the original deadline.
                classic_seen=True;deadline=max(deadline,time.monotonic()+25)
            from restart_identity import same_scene
            stable = same_scene(previous, key) if wanted == 'classic' and previous is not None else previous == key
            if stable:
                (directory/(stage+'.png')).write_bytes(png)
                atomic(directory/(stage+'.json'), key)
                return key
            previous = key;time.sleep(.35)
        raise ValueError('unrecognized/unsettled screen at '+stage)


def monitor_controller(cmd, output, env, run, base, device, policy):
    """Request a settled exit; never signal/kill the controller or stop its input helper."""
    import uuid
    request_path = run/'restart-request.json'
    if request_path.exists() or (run/'restart-ready.json').exists():
        hold(run, 'stale restart handshake; audit before controller input')
    proc = subprocess.Popen(cmd, stdout=output, stderr=subprocess.STDOUT, env=env)
    next_check = 0
    requested = None
    while proc.poll() is None:
        now = time.time()
        if requested is None and now >= next_check and not (base/'STOP').exists():
            next_check = now+MONITOR_INTERVAL
            error = None
            try:
                pss = pss_kib(device.meminfo())
                reason = policy.reason(now, pss, run)
                atomic(run/'restart-monitor.json', dict(time=now, total_pss_kib=pss,
                                                       reason=reason, policy=policy.data))
            except Exception as exc:
                reason = 'monitor failed; checkpoint and hold';error = repr(exc)
            if not reason and getattr(policy, 'history', None) is not None:
                try:policy.evidence(run, device, now)   # read-only logcat, best effort
                except Exception:pass
            if reason:
                requested = dict(id=uuid.uuid4().hex, time=now, reason=reason, monitor_error=error)
                atomic(request_path, requested)
        if requested is not None and now-requested['time'] > 120:
            # No further supervisor inputs. Keep marker durable; the controller still
            # sees the request and must finish its current guarded tray, never SIGKILL.
            if not (run/'SUPERVISOR_HOLD.json').exists():
                atomic(run/'SUPERVISOR_HOLD.json', dict(time=now, reason='settled restart checkpoint overdue'))
                notify_hold(run, 'settled restart checkpoint overdue; preserve current game')
        time.sleep(.25)
    return proc
