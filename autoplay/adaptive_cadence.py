"""Read-only SurfaceFlinger freeze sampling and a persisted touch-down cadence.

Presentation timing measures past stalls, never authorizes input or visual proof.
No latency-clear, device input, app lifecycle, settings or private-store access.
"""
import json
import math
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path

LAYER = re.compile(r'[0-9a-f]+ SurfaceView\[com\.block\.juggle/[^\]]+\]\(BLAST\)#\d+')
FLOOR, CEILING, BASE_MARGIN = .25, .9, .15


def game_layers(output):
    return list(dict.fromkeys(m.group(0) for m in LAYER.finditer(output)))


def present_times(output):
    """Second column only. Reject zero, pending fences and malformed rows."""
    values = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) != 3:
            continue
        try:
            row = [int(x) for x in fields]
        except ValueError:
            continue
        if all(x >= 0 for x in row) and 0 < row[1] < 2**62:
            values.add(row[1])
    return sorted(values)


def percentile(values, q=.95):
    """Nearest rank: a small tail sample uses its maximum, not interpolation."""
    return sorted(values)[max(0, math.ceil(q * len(values)) - 1)] if values else 0.


class FrameGaps:
    def __init__(self):
        self.frames, self.pairs = set(), {}
        self.polls, self.advancing = 0, 0
        self.last = None

    def add(self, output):
        frames = present_times(output)
        if len(frames) < 2:
            raise ValueError('empty or malformed presentation ring')
        if self.last is not None and frames[-1] < self.last:
            raise ValueError('presentation clock moved backwards')
        self.polls += 1
        self.advancing += int(self.last is not None and frames[-1] > self.last)
        self.last = frames[-1]
        self.frames.update(frames)
        # Never fabricate a freeze by joining frames across a missing poll/ring.
        for a, b in zip(frames, frames[1:]):
            self.pairs[(a, b)] = (b-a) / 1e9

    def summary(self, duration, layer):
        gaps = list(self.pairs.values())
        coverage = sum(gaps)
        if self.advancing < 2 or coverage < max(5., duration * .8):
            raise ValueError('insufficient advancing frame coverage')
        freezes = [x for x in gaps if x > .1]
        return dict(layer=layer, duration_s=duration, coverage_s=coverage,
                    frames=len(self.frames), polls=self.polls, advancing_polls=self.advancing,
                    freeze_count=len(freezes), p95_s=percentile(freezes),
                    median_s=percentile(freezes,.5), p90_s=percentile(freezes,.9),
                    max_s=max(gaps), frozen_fraction=sum(freezes)/coverage,
                    freezes_per_minute=len(freezes)*60/coverage,
                    fps=len(self.frames)/coverage)


class FreezeSampler:
    def __init__(self, adb, serial, duration=45., poll=1., runner=None, raw=None):
        self.adb, self.serial = str(adb), serial
        self.duration, self.poll = duration, poll
        self.runner, self.raw = runner or subprocess.run, raw

    def shell(self, command):
        result = self.runner([self.adb,'-s',self.serial,'shell',command],
                             capture_output=True,text=True,timeout=4,check=True)
        return result.stdout

    def layer(self):
        layers = game_layers(self.shell('dumpsys SurfaceFlinger --list'))
        if len(layers) != 1:
            raise ValueError('expected one live game layer, found '+str(len(layers)))
        return layers[0]

    def sample(self, stop=None):
        stop = stop or threading.Event()
        layer = self.layer()
        gaps = FrameGaps()
        started = time.monotonic()
        while time.monotonic()-started < self.duration:
            if stop.is_set():
                raise InterruptedError('sampler stopped')
            out = self.shell('dumpsys SurfaceFlinger --latency '+shlex.quote(layer))
            if self.raw:
                self.raw(dict(layer=layer, monotonic=time.monotonic(), output=out))
            try:
                gaps.add(out)
            except ValueError:
                # A restart can replace the layer during a burst. Discard this
                # burst; next attempt discovers the new name, with no clock join.
                replacement = self.layer()
                if replacement != layer:
                    raise ValueError('game layer replaced during sample')
                raise
            if stop.wait(self.poll):
                raise InterruptedError('sampler stopped')
        if self.layer() != layer:
            raise ValueError('game layer replaced at end of sample')
        return gaps.summary(time.monotonic()-started, layer)


def clamp(value):
    return min(CEILING,max(FLOOR,value))


def dropped(how):
    m = re.match(r'^(\d+)/(\d+)\b', how)
    return bool(m and int(m[1]) < int(m[2]))


class CadencePolicy:
    """Fast upward / slower downward slew; stale/error measurements use fallback.

    Wall time is persisted across controller launches. Monotonic time is used by
    the caller for actual DOWN spacing. Drop boost expires over ten minutes.
    """
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.data.setdefault('value', .3)
        self.data.setdefault('at', 0.)
        self.data.setdefault('next_sample', 0.)

    def observe(self, measurement, now):
        p95 = measurement['p95_s']
        if not math.isfinite(p95) or p95 < 0 or not math.isfinite(now):
            raise ValueError('invalid freeze percentile')
        self.data.update(measurement=dict(measurement, at=now), error=None)

    def fail(self, reason):
        self.data['error'] = str(reason)[:200]

    def feedback(self, how, now):
        if not dropped(how):
            return False
        self.data.update(boost=min(.25,self.boost(now)+.05), boost_at=now,
                         next_sample=min(self.data['next_sample'],now))
        return True

    def boost(self, now):
        return min(.25,max(0.,self.data.get('boost',0.))) * max(0.,1.-max(0.,now-self.data.get('boost_at',0.))/600.)

    def decide(self, fallback, now):
        if not math.isfinite(fallback):
            raise ValueError('nonfinite fallback cadence')
        m = self.data.get('measurement')
        age = now-m['at'] if m else None
        good = bool(m and age is not None and 0 <= age <= 660 and not self.data.get('error'))
        boost = self.boost(now)
        target = clamp((m['p95_s']+BASE_MARGIN if good else fallback)+boost)
        old = clamp(self.data['value'])
        dt = max(0.,min(10.,now-self.data['at']))
        # At most +50/-10 ms per second, even when send() is called rapidly.
        value = min(target,old+.05*dt) if target >= old else max(target,old-.01*dt)
        self.data.update(value=value,at=now)
        return dict(cadence_s=value, target_s=target, fallback_s=fallback,
                    source='surfaceflinger' if good else 'fallback',
                    margin_s=BASE_MARGIN+boost, drop_boost_s=boost,
                    measurement=m, measurement_age_s=age, error=self.data.get('error'))


class AdaptiveCadence:
    """One bounded background sampler. Log/persist from the controller thread."""
    def __init__(self, path, adb, serial, event, duration=45., interval=300., external=None):
        if not 10 <= duration <= 60 or not 120 <= interval <= 600:
            raise ValueError('cadence sample must be 10..60 s, interval 120..600 s')
        self.path, self.event = Path(path), event
        self.duration, self.interval = duration, interval
        self.serial, self.adb = serial,str(adb)
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.pending = None
        self.thread = None
        self.last_saved = 0.
        self.external = Path(external) if external else None
        self.external_stamp = None
        try:
            saved=json.loads(self.path.read_text())
            if not isinstance(saved,dict):raise ValueError('invalid persisted policy')
            # No cross-device/cross-transport reuse; malformed data falls back.
            if saved.get('serial') != serial or saved.get('adb') != str(adb):
                saved={}
            for key in ('value','at','next_sample','boost','boost_at'):
                if key in saved and not math.isfinite(saved[key]):
                    raise ValueError('nonfinite persisted cadence')
            m=saved.get('measurement')
            if m and not isinstance(m,dict):raise ValueError('invalid persisted measurement')
            if m and (not math.isfinite(m['p95_s']) or not math.isfinite(m['at']) or m['p95_s']<0):
                raise ValueError('invalid persisted measurement')
            if saved.get('next_sample',0)>time.time()+interval:
                saved['next_sample']=0.
        except (OSError, ValueError, TypeError, KeyError):
            saved={}
        self.policy = CadencePolicy(saved)

    def save(self):
        data=dict(self.policy.data, serial=self.serial, adb=self.adb)
        tmp=self.path.with_suffix('.json.next')
        try:
            tmp.write_text(json.dumps(data,allow_nan=False)+'\n')
            tmp.replace(self.path)
        except OSError as exc:
            self.event('cadence_persist_error',error=str(exc)[:200])
        self.last_saved=time.time()

    def feedback(self, how):
        if self.policy.feedback(how,time.time()):
            self.event('cadence_feedback', how=how, boost_s=self.policy.boost(time.time()))
            self.save()

    def _sample(self):
        try:
            result=FreezeSampler(self.adb,self.serial,self.duration).sample(self.stop)
            pending=(result,None)
        except Exception as exc:
            pending=(None,type(exc).__name__+': '+str(exc))
        with self.lock:
            self.pending=pending

    def decision(self, fallback, **context):
        now=time.time()
        if self.external is not None:
            try:
                stamp=self.external.stat().st_mtime_ns
                if stamp != self.external_stamp:
                    data=json.loads(self.external.read_text())
                    if data['serial'] != self.serial or data['adb'] != self.adb:
                        raise ValueError('sampler device mismatch')
                    if data['error']:
                        self.policy.fail(data['error'])
                    else:
                        self.policy.observe(data['measurement'],data['finished_at'])
                    self.external_stamp=stamp
                    self.event('cadence_sample',measurement=data['measurement'],error=data['error'],
                               finished_at=data['finished_at'])
                    self.save()
            except FileNotFoundError:
                # Supervisor's first burst may still be running; cached sample
                # retains its own expiry rather than being timestamp-refreshed.
                pass
            except (OSError,ValueError,KeyError,TypeError) as exc:
                self.policy.fail(type(exc).__name__+': '+str(exc))
        with self.lock:
            pending,self.pending=self.pending,None
        if pending:
            measurement,error=pending
            if error:self.policy.fail(error)
            else:self.policy.observe(measurement,now)
            self.policy.data['next_sample']=now+(60 if error else self.interval)
            self.event('cadence_sample',measurement=measurement,error=error)
            self.save()
        if self.external is None and now >= self.policy.data['next_sample'] and (self.thread is None or not self.thread.is_alive()):
            # Persist reservation before starting. A controller dying mid-burst
            # retries after 60 s rather than launching one at every SafetyHold.
            self.policy.data['next_sample']=now+60
            self.save()
            self.thread=threading.Thread(target=self._sample,daemon=True,name='freeze-sampler')
            self.thread.start()
        result=self.policy.decide(fallback,now)
        self.event('cadence_decision',**context,**result)
        if now-self.last_saved>=5:self.save()
        return result['cadence_s']

    def close(self):
        self.stop.set()
        if self.thread:self.thread.join(timeout=5.)
        self.save()


class SupervisorSampler(threading.Thread):
    """Survives controller SafetyHolds. One read-only burst per five minutes.

    A separate atomic file has a single writer; controller logs retain the exact
    sample and its completion time. Restart/rename invalidates a whole burst.
    """
    def __init__(self,path,adb,serial,duration=45.,interval=300.):
        super().__init__(daemon=True,name='supervisor-freeze-sampler')
        if not 10 <= duration <= 60 or not 120 <= interval <= 600:
            raise ValueError('invalid sampler duty cycle')
        self.path,self.adb,self.serial=Path(path),str(adb),serial
        self.duration,self.interval=duration,interval
        self.stop=threading.Event()

    def run(self):
        due=0.
        try:
            prior=json.loads(self.path.read_text())
            if prior['serial']==self.serial and prior['adb']==self.adb:
                due=min(time.time()+self.interval,prior['finished_at']+(60 if prior['error'] else self.interval))
        except (OSError,ValueError,KeyError,TypeError):
            pass
        while not self.stop.is_set():
            if self.stop.wait(min(1.,max(0.,due-time.time()))):break
            if time.time()<due:continue
            try:
                result=FreezeSampler(self.adb,self.serial,self.duration).sample(self.stop)
                error=None
            except InterruptedError:
                break
            except Exception as exc:
                result,error=None,type(exc).__name__+': '+str(exc)
            row=dict(serial=self.serial,adb=self.adb,measurement=result,error=error,finished_at=time.time())
            try:
                tmp=self.path.with_suffix('.json.next')
                tmp.write_text(json.dumps(row,allow_nan=False)+'\n');tmp.replace(self.path)
            except OSError as exc:
                # Visible in supervisor.log; cadence expires to fallback if the
                # measurement cannot be delivered. Never hide a failed worker.
                print('cadence sampler write failed: '+str(exc),flush=True)
            due=time.time()+(60 if error else self.interval)

    def close(self):
        self.stop.set();self.join(timeout=5.)
