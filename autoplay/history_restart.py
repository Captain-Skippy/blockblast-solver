"""Opt-in app restart when Block Blast's statistics history passes the 2 MiB reload limit.

After every placement the game rewrites
`classFiveRoundData` (one score and one board weight per placement, one more pair per tray) to
SQLite on the GL thread, so the freeze grows with the game. At a cold start the app reads the
value back through Cocos2dxLocalStorage.getItem, an Android Cursor. A row larger than the 2 MiB
CursorWindow fails to load; getItem swallows the exception and returns null, so the game starts
a fresh, empty history and the freeze is gone. A restart below 2 MiB reloads the whole history
and changes nothing. Games 35-40: every restart with an estimated history >= 99.8% of 2 MiB
reset the freeze (5/5), every restart <= 92.5% did not (24/24).

This module rebuilds the history size from the controller's own trays.jsonl (the board weight the
game records per placement, reproduced exactly on 30,001 boards) and asks
for an ordinary settled restart once the estimate passes the trigger. Whether a restart reset
the history is decided first from the restart's own logcat capture (history-reload.txt: the
2 MiB load failing with "Row too big to fit into CursorWindow" means the game started a fresh
history), else from the first SurfaceFlinger sample after it (fresh history: frozen fraction ~0.01
in friendly play, ~0.11-0.19 in hard mode; the old one: 0.29-0.43); without either, from the size.
The game save is never read or edited.
"""
import json
import math
import os
import subprocess
import time
from pathlib import Path

CAP = 2 * 1024 * 1024        # Android config_cursorWindowSize, 2048 KB
TRIGGER = 2_150_000          # +2.5% over CAP: margin for estimator error (largest no-reset 92.5%)
# Opt-in lower trigger (--history-restart-bytes): every restart whose estimate
# reached 2,049,724 reset the history (game 44 restart-14, game 46 restart-5 at 2,060,276); the largest that
# kept it was 1,959,416 (game 44 restart-29). A miss costs one restart and a retry RETRY_STEP later.
MIN_TRIGGER = 2_000_000
MAX_TRIGGER = 3_000_000
RETRY_STEP = 60_000          # if a history restart did not reset: ~25-30 min more play
RETRY_GAP = 30 * 60
MIN_GAP = 20 * 60            # never two restarts closer than this
MAX_ATTEMPTS = 3
DECIDE_AFTER = 60            # first sample must finish this long after the restart
DECIDE_WITHIN = 25 * 60      # else decide from size alone
FRESH_FROZEN = 0.20          # frozen fraction below this = fresh history (hard mode ~0.12)
MIN_SAMPLE_TRAYS = 10        # sample must cover real play (idle screens freeze nothing)
EVIDENCE_WAIT = 5 * 60       # a large history waits this long for history-reload.txt before a sample decides
RELOAD_RESET = 'Row too big to fit into CursorWindow'   # logcat: the oversized history failed to load
EMPTY = len('object^_^{"scoreRound":[],"scoreStep":[],"weightRound":[],"weightStep":[]}')

_SHAPES = None
LINES = [255 << (8 * r) for r in range(8)] + [sum(1 << (8 * r + c) for r in range(8)) for c in range(8)]
W_SHAPES = {13: (3, 3, [7, 7, 7]), 11: (5, 1, [31]), 22: (1, 5, [1, 1, 1, 1, 1])}


def shapes():
    global _SHAPES
    if _SHAPES is None:
        from bbpy import load_shapes
        _SHAPES = {k: list(v) for k, v in load_shapes().items()}
    return _SHAPES


def place(board, sid, x, y):
    """Bit 8*y+x; full rows/columns clear together."""
    m = sum(1 << (8 * (y + cy) + x + cx) for cx, cy in shapes()[sid])
    if board & m:
        raise ValueError('overlap')
    b = board | m
    clear = 0
    for line in LINES:
        if b & line == line:
            clear |= line
    return b & ~clear


def weight(board):
    """The board weight the game records per placement, computed in the same float order."""
    R = [sum(1 << (7 - S) for S in range(8) if board >> (8 * C + S) & 1) for C in range(8)]

    def fits(shape, S, C):
        w, h, rows = shape
        i = 8 - w - S
        if i < 0 or C + h > 8:
            return False
        return not any(R[o + C] & (rows[o] << i) for o in range(h))
    i = o = n = l = d = 0
    g = [0] * 8
    y = [0] * 8
    s = sum(1 for C in range(8) for a in range(8) if not R[C] & (1 << a))
    for C in range(8):
        v = T = 0
        for S in range(8):
            b = 7 - S
            if R[C] & (1 << b):
                v += 1
                g[S] += 1
                continue
            n += fits(W_SHAPES[13], S, C)
            l += fits(W_SHAPES[11], S, C)
            d += fits(W_SHAPES[22], S, C)
            if S != 0 and R[C] & (1 << (b + 1)):
                T += 1
            if S != 7 and R[C] & (1 << (b - 1)):
                T += 1
            if C != 7 and R[C + 1] & (1 << b):
                y[S] += 1
            if C != 0 and R[C - 1] & (1 << b):
                y[S] += 1
        i += v * T
    for C in range(8):
        o += g[C] * y[C]
    a = i + o
    r = n + 20 if n >= 3 else 2 * n + 10 + l / 3 + 3 + d / 3 + 3
    q = (s - 32) * (s - 32)
    return 246 + (a - r - q / 5 if s >= 32 else (a - r + q / 5 if n > 0 else a - r + q / 2))


def jsnum(x):
    """JSON.stringify for these values: integers bare, else shortest round-trip digits."""
    if isinstance(x, int) or (math.isfinite(x) and x == int(x) and abs(x) < 1e21):
        return str(int(x))
    return repr(x)


def tray_bytes(event):
    """Characters one logged tray appends to the history (each element with its comma)."""
    before, after = event.get('state_before') or {}, event.get('state_after') or {}
    score = len(str(int(after.get('score') or before.get('score') or 0))) + 1
    board, widths = event.get('board'), []
    plan = event.get('plan') or []
    shapes()    # a missing shape catalog must fail loudly, never fall back silently
    try:
        for slot, x, y in plan:
            board = place(board, event['ids'][slot], x, y)
            widths.append(len(jsnum(weight(board))) + 1)
        exact = board == event.get('predicted_board')
    except (ValueError, KeyError, IndexError, TypeError):
        exact = False   # malformed/partial tray record
    if not exact or not widths:
        widths = [9] * max(1, len(plan))   # typical weight width; <0.1% of trays
    size = score * len(widths) + sum(widths)
    if len(widths) == 3:
        size += score + widths[-1]
    return size


def check_trigger(value):
    """Validated history trigger in bytes (MIN_TRIGGER..MAX_TRIGGER); raises ValueError otherwise."""
    if isinstance(value, bool):
        raise ValueError('history trigger must be an integer number of bytes')
    try:
        n = int(str(value).replace(',', '').replace('_', ''))
    except ValueError:
        raise ValueError(f'history trigger must be an integer number of bytes, got {value!r}') from None
    if not MIN_TRIGGER <= n <= MAX_TRIGGER:
        raise ValueError(f'history trigger must be {MIN_TRIGGER:,}-{MAX_TRIGGER:,} bytes, got {n:,}')
    return n


def atomic(path, value):
    tmp = path.with_suffix(path.suffix + '.next')
    tmp.write_text(json.dumps(value, indent=2) + '\n')
    tmp.replace(path)


class HistoryEstimate:
    """Incremental, persisted estimate for ONE game directory (game over clears the history)."""
    def __init__(self, run, cap=CAP, trigger=TRIGGER, state_path=None):
        self.run = Path(run)
        self.cap, self.trigger = cap, trigger
        self.path = Path(state_path) if state_path else self.run / 'history-estimate.json'
        fresh = dict(run=str(self.run), offset=0, bytes=EMPTY, trays=0, pending=None,
                     decisions=[], attempts=0, last_attempt_bytes=None, error=None)
        try:
            old = json.loads(self.path.read_text())
            log = self.run / 'trays.jsonl'
            if old.get('run') != str(self.run) or not log.exists() or old.get('offset', 0) > log.stat().st_size:
                old = fresh
        except (OSError, ValueError):
            old = fresh
        self.data = {**fresh, **old}

    def restarts(self):
        """Completed restarts of this game, oldest first: automatic ones by result.json time,
        the lead's manual restart-N-manual directories by their newest file."""
        out = []
        for d in self.run.glob('restart-*'):
            if not d.is_dir() or (d / 'restart-failure.json').exists():
                continue
            try:
                res = json.loads((d / 'result.json').read_text())
                if res.get('status') == 'restored_exactly':
                    out.append((float(res['time']), d.name))
            except FileNotFoundError:
                if d.name.endswith('-manual') and (d / 'state-before.json').exists():
                    out.append((max(p.stat().st_mtime for p in d.iterdir()), d.name))
            except (OSError, ValueError):
                continue
        return sorted(out)

    @staticmethod
    def _reload_reset(log):
        try:
            return RELOAD_RESET in log.read_text()
        except OSError:
            return False

    def _begin(self, when, name):
        self.data['pending'] = dict(time=when, name=name, bytes=self.data['bytes'], post=0, tray_times=[])

    def _decide(self, reset, how):
        p = self.data['pending']
        tried = p['bytes'] >= self.trigger or (self.data['attempts'] and p['bytes'] >= (self.data['last_attempt_bytes'] or 0))
        self.data['decisions'].append(dict(time=p['time'], restart=p['name'], bytes=p['bytes'],
                                           reset=reset, how=how))
        if reset:
            self.data['bytes'] = EMPTY + p['post']
            self.data['attempts'] = 0
            self.data['last_attempt_bytes'] = None
        else:
            self.data['bytes'] = p['bytes'] + p['post']
            if tried:
                self.data['attempts'] += 1
                self.data['last_attempt_bytes'] = p['bytes']
        self.data['pending'] = None

    def _event(self, d):
        p = self.data['pending']
        kind = d.get('kind')
        if p and d.get('time', 0) > p['time'] + DECIDE_WITHIN:
            self._decide(p['bytes'] >= self.cap, 'size only (no qualifying sample)')
            p = None
        if kind == 'tray':
            n = tray_bytes(d)
            self.data['trays'] += 1
            if p:
                p['post'] += n
                p['tray_times'] = (p['tray_times'] + [d['time']])[-400:]
            else:
                self.data['bytes'] += n
        elif kind == 'cadence_sample' and p:
            m = d.get('measurement') or {}
            done = d.get('finished_at') or d.get('time')
            if d.get('error') or m.get('frozen_fraction') is None or done < p['time'] + DECIDE_AFTER:
                return
            start = done - (m.get('duration_s') or 45)
            played = sum(1 for t in p['tray_times'] if start <= t <= done)
            if played < MIN_SAMPLE_TRAYS:
                return
            if p['bytes'] >= .95 * self.cap:
                log = self.run / p['name'] / 'history-reload.txt'
                if not log.exists() and done < p['time'] + EVIDENCE_WAIT:
                    return              # HistoryTrigger.evidence writes it >= 2 min after the restart
                if self._reload_reset(log):
                    self._decide(True, 'reload log: ' + RELOAD_RESET)
                    return
            fresh = m['frozen_fraction'] < FRESH_FROZEN
            # A small history also samples as fresh; only a large one can have reset.
            self._decide(fresh and p['bytes'] >= .95 * self.cap,
                         f"sample frozen {m['frozen_fraction']:.3f} p95 {m.get('p95_s')}")

    def update(self, now=None):
        """Read newly completed trays.jsonl lines; returns current estimate in bytes."""
        log = self.run / 'trays.jsonl'
        if not log.exists():
            return self.data['bytes']
        restarts = [r for r in self.restarts()
                    if r[1] not in {x['restart'] for x in self.data['decisions']}
                    and (not self.data['pending'] or r[1] != self.data['pending']['name'])]
        with log.open('rb') as f:
            f.seek(self.data['offset'])
            for raw in f:
                if not raw.endswith(b'\n'):
                    break            # line still being written
                self.data['offset'] += len(raw)
                if not (raw.startswith(b'{"kind": "tray"') or raw.startswith(b'{"kind": "cadence_sample"')):
                    continue
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                while restarts and d.get('time', 0) >= restarts[0][0]:
                    if self.data['pending']:
                        self._decide(self.data['pending']['bytes'] >= self.cap, 'size only (next restart)')
                    self._begin(*restarts.pop(0))
                self._event(d)
        now = time.time() if now is None else now
        while restarts and restarts[0][0] <= now:   # restart with no logged event yet
            if self.data['pending']:
                self._decide(self.data['pending']['bytes'] >= self.cap, 'size only (next restart)')
            self._begin(*restarts.pop(0))
        p = self.data['pending']
        if p and now > p['time'] + DECIDE_WITHIN:
            self._decide(p['bytes'] >= self.cap, 'size only (no qualifying sample)')
        self.data['updated'] = now
        atomic(self.path, self.data)
        return self.data['bytes']

    def reason(self, now, last_restart):
        """Restart request text, or None."""
        trigger = self.trigger
        if self.data['pending'] or now - last_restart < MIN_GAP or self.data['attempts'] >= MAX_ATTEMPTS:
            return None
        need = trigger
        if self.data['attempts']:
            if now - last_restart < RETRY_GAP:
                return None
            need = max(trigger, self.data['last_attempt_bytes'] + RETRY_STEP)
        if self.data['bytes'] >= need:
            return (f"statistics history ~{self.data['bytes']/1e6:.2f} MB >= {need/1e6:.2f} MB "
                    f"(2 MiB reload limit; attempt {self.data['attempts']+1})")
        return None


class HistoryTrigger:
    """Owned by RestartPolicy. Never raises into the restart monitor: an estimator fault
    disables only this trigger (age/PSS stay) and alerts once."""
    def __init__(self, trigger=TRIGGER, alert=None):
        self.trigger = trigger
        self.estimate = None
        self.failed = False
        self.alert = alert or alert_once

    def reason(self, now, last_restart, run):
        if self.failed or run is None:
            return None
        try:
            if self.estimate is None or self.estimate.run != Path(run):
                self.estimate = HistoryEstimate(run, trigger=self.trigger)
            self.estimate.update(now)
            if self.estimate.data['attempts'] >= MAX_ATTEMPTS:
                self.alert(run, f'{MAX_ATTEMPTS} history restarts did not reset the freeze; trigger paused')
            return self.estimate.reason(now, last_restart)
        except Exception as exc:
            self.failed = True
            self.alert(run, 'history restart trigger disabled: ' + type(exc).__name__ + ': ' + str(exc)[:300])
            return None

    def evidence(self, run, device, now):
        """Once per restart, >=2 min after it: logcat lines from the history reload (read-only)."""
        if self.failed or self.estimate is None or device is None:
            return None
        for when, name in self.estimate.restarts()[-1:]:
            out = Path(run) / name / 'history-reload.txt'
            if out.exists() or now < when + 120 or now > when + 3600:
                return None
            try:
                text = device.shell('logcat', '-d', '-v', 'epoch', '-t', f'{when - 90:.3f}')
                keys = ('CursorWindow', 'BlobTooBig', 'Row too big', 'Cocos2dxLocalStorage')
                hits = [line for line in text.splitlines() if any(k in line for k in keys)]
                out.write_text(f'logcat since {when - 90:.3f}: {len(text.splitlines())} lines, '
                               f'{len(hits)} matching {keys}\n' + '\n'.join(hits[:200]) + '\n')
            except Exception as exc:
                out.write_text('logcat capture failed: ' + repr(exc) + '\n')
            return out
        return None


def alert_once(run, text):
    marker = Path(run) / 'history-restart-alert.json'
    if marker.exists():
        return
    from app_restart import send_notice
    receipt = send_notice('Block Blast: ' + text + '; ' + str(run))
    receipts = [receipt] if receipt else []
    atomic(marker, dict(time=time.time(), text=text, receipts=receipts))
