#!/usr/bin/env python3
"""Fast supervised Block Blast play on an Android phone over USB.

Video perception (screenrecord -> ffmpeg), the persistent shell-UID input
helper (/data/local/tmp/block-blast-input.dex), and the C engine (libbb3.so)
with the recovered combo/score rules. Gestures need --live. Stops on focus
loss, unreadable screens, a STOP file, the time/tray limits or Game Over.
Never reads or edits game state, score or RNG; it only sees the screen.
"""
import argparse, hashlib, json, os, subprocess, sys, threading, time, io, types
from PIL import Image
import numpy as np
from pathlib import Path

HERE = Path(__file__).resolve().parent
from live_vision import decode_board, decode_pieces as decode_pieces_bounds, drag_coordinates, RecognitionError  # noqa: E402
from tray_grid import decode_pieces_grid  # noqa: E402
import tray_grid  # noqa: E402
from tray_lattice import decode_pieces_lattice  # noqa: E402
import tray_early  # noqa: E402
from live_bevel import decode_board as bevel_board, VisionError  # noqa: E402
from bbpy import Engine, FRESH, set_combo_multiple, set_pool, mask_of, set_combo_time, set_perfect_protect  # noqa: E402
import bbpy  # noqa: E402
import duptrap  # noqa: E402
import late_landing  # noqa: E402
from video import VideoStream  # noqa: E402
from input_transport import InputTransport  # noqa: E402
from precise_drag import enabled as precise_enabled, preflight as precise_preflight, endpoint_hold, drag_duration
from device_profile import ADB, target  # noqa: E402

from score_observation import ScreenReader, ScoreMonitor, OCRError, read_settled, recalibrate, accepted_receipt, latest_accepted, score_rejection
from combo_safety import SafetyHold, StableProof, guard_required, tray_key, landing_matches, enable_bundle, write_pending, resolve_drag_geometry

PACKAGE = 'com.block.juggle/'


class Shell:
    """One persistent adb shell; each command returns after the device finishes it."""
    def __init__(self, serial):
        self.p = subprocess.Popen([str(ADB), '-s', serial, 'shell'], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.n = 0

    def run(self, cmd, timeout=10):
        self.n += 1; marker = f'__bb_done_{self.n}'
        self.p.stdin.write(f'{cmd}; echo {marker}\n'); self.p.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError('persistent adb shell closed')
            if line.strip() == marker:
                return
        raise RuntimeError('persistent adb shell command timed out')

    def close(self):
        try:
            self.p.stdin.write('exit\n'); self.p.stdin.flush(); self.p.wait(timeout=3)
        except Exception:
            self.p.kill()


class Focus(threading.Thread):
    """Polls the focused window once a second; drags refuse when stale or wrong."""
    def __init__(self, serial, recheck=False, event=None):
        super().__init__(daemon=True)
        self.serial, self.ok, self.at, self.stop = serial, False, 0.0, threading.Event()
        self.recheck, self.event, self.error = recheck, event, None

    def run(self):
        while not self.stop.is_set():
            try:
                poll_start = time.monotonic()
                result = subprocess.run([str(ADB), '-s', self.serial, 'shell', 'dumpsys window | grep mCurrentFocus'],
                                        capture_output=True, text=True, timeout=4)
                self.ok, self.at = PACKAGE in result.stdout, time.monotonic()
                self.error = None if self.ok else f'rc={result.returncode};other_or_null'
                if not self.ok and self.recheck and self.event:
                    self.event('focus_poll_failure', detail=self.error, seconds=round(self.at - poll_start, 3))
            except Exception as exc:
                self.ok = False
                self.error = type(exc).__name__
                if self.recheck and self.event:
                    self.event('focus_poll_failure', detail=self.error)
            self.stop.wait(1.0)

    def require(self):
        if self.ok and time.monotonic() - self.at <= 3.0:
            return
        if self.recheck:
            # A failed/stale background poll is not evidence of app focus loss.
            # Confirm synchronously; never bypass the focus gate or resend input.
            t0 = time.monotonic()
            prior = dict(ok=self.ok, age_s=round(t0 - self.at, 3), error=self.error)
            try:
                out = subprocess.run([str(ADB), '-s', self.serial, 'shell', 'dumpsys window | grep mCurrentFocus'],
                                     capture_output=True, text=True, timeout=4, check=True).stdout
                confirmed = PACKAGE in out
                detail = 'game' if confirmed else 'other_or_null'
            except Exception as exc:
                confirmed, detail = False, type(exc).__name__
            if self.event:
                self.event('focus_recheck', prior=prior, confirmed=confirmed, detail=detail,
                           seconds=round(time.monotonic() - t0, 3))
            if confirmed:
                self.ok, self.at = True, time.monotonic()
                return
        raise RuntimeError('Block Blast is not confirmed focused; input stopped')


def board_only(im, expected):
    """Board mask alone (no tray decode), tolerant of effects on expected-empty cells."""
    try:
        return decode_board(im)
    except RecognitionError:
        try:
            return bevel_board(im, expected=expected)
        except VisionError as exc:
            raise RecognitionError(str(exc)) from exc


TRAY_CONSENSUS = False  # round 19: bounds/full-size geometry must corroborate fast decoders
TRAY_GRID = True
CATALOG = set()  # sorted cell tuples of every game piece, set in main()
CONFIRM2 = True
SPECULATE = None  # start planning on a tray's first read, set in main()  # act on a tray only after two consecutive identical reads
LATTICE = True  # colour-free bevel-lattice tray read, two identical consecutive reads
EARLY_TRAY = False  # --early-tray-confirm: prove a fresh deal through the deal glow (tray_early)
TRAY_CONFIRM = [None]  # how the last fresh deal was proved: 'consensus' or 'early'
FAST_RESUME = False  # resume reads and adopts the real board (catches drift)
TAP = None  # fast tap through the input helper, set in main()
RESET_PAD = [.4, .15, .3, .3]  # before reset, after Settings opens, Home dwell, before the Classic tap
SETTLE = .04


def catalog_only(ps):
    """A decoded shape outside the game's catalog is a misread (glow counted as a block)."""
    if CATALOG and any(tuple(sorted(p.cells)) not in CATALOG for p in ps):
        raise RecognitionError('tray shape not in the catalog')
    return ps


def corroborate(im, pieces):
    pieces = catalog_only(pieces)
    if TRAY_CONSENSUS:
        settled = catalog_only(decode_pieces_bounds(im))
        if tuple(p.identity() for p in pieces) != tuple(p.identity() for p in settled):
            raise RecognitionError('fast tray disagrees with settled full-size bounds')
        return settled  # coordinates from full-size blocks, not a growing lattice
    return pieces


def decode_pieces(im):
    if TRAY_GRID:
        try:
            return corroborate(im, decode_pieces_grid(im))
        except RecognitionError:
            pass
    return catalog_only(decode_pieces_bounds(im))


def decode_lattice(im):
    return corroborate(im, decode_pieces_lattice(im))


def prove_deal(im, lattice_pieces):
    """Prove a fresh deal's lattice read on this frame: settled full-size bounds
    (consensus) or, with EARLY_TRAY, tray_early's proof, which holds through the
    ~0.6 s deal glow that keeps the bounds decoder refusing. Returns (pieces, how)."""
    try:
        return corroborate(im, lattice_pieces), 'consensus'
    except RecognitionError:
        if not EARLY_TRAY:
            raise
    return tray_early.confirm(im, catalog_only(lattice_pieces), CATALOG), 'early'


def grace_tray(im):
    """Late-landing grace tray read: the corroborated settled read, else a proved fresh-deal
    lattice read (the deal glow keeps the bounds decoder refusing for ~0.6 s)."""
    try:
        return decode_pieces(im)
    except RecognitionError:
        pass
    return prove_deal(im, catalog_only(decode_pieces_lattice(im)))[0]

def read(frame, expected):
    im = frame.array()
    try:
        board = decode_board(im)
    except RecognitionError:
        if expected is None or VERIFY_BOARD:
            raise
        try:
            board = bevel_board(im, expected=expected)
        except VisionError as exc:
            raise RecognitionError(str(exc)) from exc
    return board, decode_pieces(im)


CLEARING = [0]  # cells the last tray's placements cleared (their removal animates for a while)
BIG_CLEAR_HOLD = [0.0]
VERIFY_BOARD = False  # round 19: require a real board before trusting fast paths
STRICT_BOARD = [False]  # hard regime: accept a tray only with a clean board read matching the model  # after a 3+ line clear, board misreads persist through long effects


def clearing_only(obs, expected):
    """obs is the model board plus some cells of lines that were just cleared: the
    clear animation removes them one by one, so this is not a misplacement."""
    return expected is not None and obs != expected and not (expected & ~obs) and not (obs & ~expected & ~CLEARING[0])


def board_agrees(frame, expected):
    """Fast trust check: False only when the board reads cleanly and differs from the model."""
    try:
        obs = decode_board(frame.array())
    except RecognitionError:
        return not (STRICT_BOARD[0] or VERIFY_BOARD)  # mid-animation: cannot verify now (strict: keep waiting)
    return obs == expected or (not VERIFY_BOARD and clearing_only(obs, expected))


def wait_tray(video, expected, timeout, resync_after=0.45, min_pieces=3, old_tray=None, known=None, fresh_after=0.0):
    """Return (board, pieces, first_seen, mismatch) once three pieces and the board
    read identically on two frames >=40 ms apart. Fast path: a steady, different
    full tray proves every previous drag landed (the tray refills only after all
    three placements), so an unreadable board (score pop-ups) is accepted as the
    expected board."""
    deadline = time.monotonic() + timeout
    resync_after = max(resync_after, BIG_CLEAR_HOLD[0])
    TRAY_CONFIRM[0] = None
    seq, prev, first_seen, mismatch_since, last_err = 0, None, None, None, 'no frame'
    fast_prev = None; seen_ident = None; lat_prev = None; anim_since = None
    while time.monotonic() < deadline:
        try:
            frame = video.get(after_sequence=seq, timeout=1.0)
        except TimeoutError as exc:
            last_err = str(exc)[:200]; continue
        seq = frame.sequence
        if frame.received_at < fresh_after:
            continue
        if known is not None and expected is not None:
            # Resume after a reset: the tray is the one shown before it, and the
            # board is unchanged. Go as soon as those pieces read, before the
            # board's redraw animation ends.
            for dec in (decode_pieces, decode_lattice):
                try:
                    kp = dec(frame.array())
                except RecognitionError:
                    continue
                if tuple((p.slot, p.cells) for p in kp) == known and (not VERIFY_BOARD or board_agrees(frame, expected)):
                    return expected, kp, frame.received_at, False
        if EARLY_TRAY and LATTICE and SETTLE < 0 and expected is not None and old_tray is not None:
            # Fresh deal: two identical consecutive lattice reads, the second frame
            # proved by consensus or tray_early. A failed proof falls through to
            # the settled read below, so a persistent lattice misread cannot stall.
            im = frame.array()
            try:
                lp = catalog_only(decode_pieces_lattice(im)); lk = tuple((p.slot, p.cells) for p in lp)
            except RecognitionError:
                lp = lk = None
            if lk is not None and len(lp) == 3 and lk != old_tray:
                if lk != lat_prev:
                    lat_prev = lk
                    continue  # first lattice read: go straight to the confirming frame
                try:
                    proved, how = prove_deal(im, lp)
                except RecognitionError:
                    proved = None
                if proved is not None and board_agrees(frame, expected):
                    if SPECULATE:
                        SPECULATE(expected, proved)
                    TRAY_CONFIRM[0] = how
                    return expected, proved, frame.received_at, False
            else:
                lat_prev = lk
        elif LATTICE and SETTLE < 0 and expected is not None and old_tray is not None:
            # Fresh deal on any skin: the bevel lattice reads through glow and wobble.
            try:
                lp = decode_lattice(frame.array()); lk = tuple((p.slot, p.cells) for p in lp)
            except RecognitionError:
                lp = lk = None
            if lk is not None and len(lp) == 3 and lk != old_tray:
                if SPECULATE:
                    SPECULATE(expected, lp)
                if lk == lat_prev and board_agrees(frame, expected):
                    return expected, lp, frame.received_at, False
                lat_prev = lk
                continue  # first lattice read: go straight to the confirming frame
            lat_prev = lk
        try:
            board, pieces = read(frame, expected)
        except RecognitionError as exc:
            prev, last_err = None, str(exc)
            if expected is not None and old_tray is not None:
                try:
                    pieces = decode_pieces(frame.array())
                except RecognitionError:
                    fast_prev = None; continue
                ident = tuple((p.slot, p.cells) for p in pieces)
                if len(pieces) == 3 and ident != old_tray:
                    if SPECULATE:
                        SPECULATE(expected, pieces)
                    if SETTLE < 0 and (not CONFIRM2 or (fast_prev and fast_prev[0] == ident)) and board_agrees(frame, expected):
                        return expected, pieces, frame.received_at, False
                    if fast_prev and fast_prev[0] == ident and frame.received_at - fast_prev[1] >= SETTLE and (not VERIFY_BOARD or board_agrees(frame, expected)):
                        return expected, pieces, fast_prev[1], False
                    if not fast_prev or fast_prev[0] != ident:
                        fast_prev = (ident, frame.received_at)
                else:
                    fast_prev = None
            continue
        if len(pieces) < min_pieces:
            prev, last_err = None, f'{len(pieces)} tray pieces'; continue
        ident = (board, tuple((p.slot, p.cells) for p in pieces))
        if ident[1] != seen_ident:
            # First frame showing this exact tray; never inherit a stale timestamp.
            first_seen, seen_ident = frame.received_at, ident[1]
        agreed = not CONFIRM2 or (prev is not None and prev[0] == ident)
        if SETTLE < 0 and agreed and (expected is None or board == expected) and (old_tray is None or ident[1] != old_tray):
            return board, pieces, first_seen, False
        if prev and prev[0] == ident and frame.received_at - prev[1] >= SETTLE:
            if expected is None or board == expected:
                return board, pieces, first_seen, False
            if clearing_only(board, expected) and frame.received_at - (anim_since or frame.received_at) < 2.5:
                # Clear animation still on the board: the model board is right. If it
                # outlasts any animation, the clear did not happen: a real mismatch.
                anim_since = anim_since or frame.received_at
                if not VERIFY_BOARD and old_tray is not None and len(pieces) == 3 and ident[1] != old_tray:
                    return expected, pieces, first_seen, False
                mismatch_since = None; last_err = 'clear animation'; continue
            mismatch_since = mismatch_since or frame.received_at
            if frame.received_at - mismatch_since >= resync_after:
                return board, pieces, first_seen, True
        elif not prev or prev[0] != ident:
            prev = (ident, frame.received_at); mismatch_since = None
        last_err = 'settling'
    raise TimeoutError('no settled tray: ' + last_err)


_score_reader = None

def ocr_score(im, last=None):
    """Single-frame diagnostic. Backend failures propagate; animation is not certified."""
    global _score_reader
    if _score_reader is None:
        _score_reader = ScreenReader()
    v = _score_reader.score(im)
    return v if v is not None and (last is None or v >= last) else None


# Settings panel Home button (y 1340-1385): identical on every skin in 35 saved
# Settings captures (screencap and scrcpy video). The old loose green test also
# matched rows of green/yellow board blocks, so a closed panel looked open and
# the Home-tap loop ended in SafetyHold (game 42: 10:36 AM x2, 11:39 PM Oct 21).
SETTINGS_HOME_MEAN = (85, 201, 63)
SETTINGS_HOME_SPOTS = ((230, (51, 192, 23)), (620, (45, 191, 15)), (800, (45, 191, 15)))

def settings_home_button(im):
    """(shown, mean): the Settings panel's Home button is on screen."""
    px = im[1340:1385, 380:700].reshape(-1, 3).mean(0)
    shown = all(abs(float(a) - b) <= 20 for a, b in zip(px, SETTINGS_HOME_MEAN)) and all(
        all(abs(float(a) - b) <= 25 for a, b in zip(im[1340:1385, x:x + 40].reshape(-1, 3).mean(0), ref))
        for x, ref in SETTINGS_HOME_SPOTS)
    return shown, px


def relaunch(serial, video, event, mode='full', allow_cold=False, before_input=None):
    """Reopen the saved Classic game, which resets the dealer's wall-clock hard
    latch. full: HOME, force-stop, launcher start, tap Classic. inapp: BACK to the
    game's own home screen, tap Classic."""
    def sh(*cmd):
        if before_input: before_input()
        # Menu taps go through Android's own `input tap`: on game 38 (Oct 18) the
        # helper's fast taps were ignored by Settings Home / Classic while the
        # same taps via `input tap` worked every time.
        subprocess.run([str(ADB), '-s', serial, 'shell', *cmd], check=True, timeout=15, capture_output=True)
    t0 = time.monotonic()
    def home_visible():
        im = video.get(timeout=2).array()
        px = im[1765:1795, 480:720].reshape(-1, 3).mean(0)
        orange = np.median(im[1525:1550, 400:700].reshape(-1, 3), axis=0)
        return (px[1] > 170 and px[2] > 120 and px[0] < 120
                and orange[0] > 200 and 120 < orange[1] < 200 and orange[2] < 90)
    if mode == 'gear':
        # Settings gear -> Home -> Classic: the app's own route; bypasses the
        # 4 s post-placement BACK lock (rules-07 section 4).
        probe = []
        def settings_open():
            f = video.get(timeout=2)
            shown, px = settings_home_button(f.array())
            probe.append((round(time.monotonic() - t0, 2), f.sequence, [int(x) for x in px]))
            del probe[:-6]
            return shown
        for _ in range(3):
            sh('input', 'tap', '978', '204')
            # Opening Settings saves the game; with a long history the panel can
            # take several seconds. Re-tapping the gear early closes it again.
            until = time.monotonic() + 8.0
            while time.monotonic() < until and not settings_open():
                time.sleep(.05)
            if settings_open():
                break
        else:
            event('gear_reset_failed', probe=probe)
            if not allow_cold: raise SafetyHold('gear navigation failed; cold fallback refused')
            mode = 'full'
        if mode == 'gear':
            # Long games freeze for seconds while saving as Settings opens; a
            # single Home tap can be swallowed. Retry only while the panel shows.
            time.sleep(max(RESET_PAD[1], .5))
            for _ in range(5):
                sh('input', 'tap', '540', '1362')
                until = time.monotonic() + 8.0
                while time.monotonic() < until and settings_open() and not home_visible():
                    time.sleep(.1)
                if not settings_open():
                    break
            else:
                event('gear_home_failed', probe=probe)
                if not allow_cold: raise SafetyHold('Settings Home tap not accepted; cold fallback refused')
                mode = 'full'
    if mode == 'inapp':
        for _ in range(3):
            sh('input', 'keyevent', 'BACK')
            until = time.monotonic() + 2.0
            while time.monotonic() < until and not home_visible():
                time.sleep(.1)
            if home_visible():
                break
        else:
            event('inapp_reset_failed')
            if not allow_cold: raise SafetyHold('in-app navigation failed; cold fallback refused')
            mode = 'full'
    if mode not in ('inapp', 'gear'):
        sh('input', 'keyevent', 'HOME'); time.sleep(1.0)
        sh('am', 'force-stop', 'com.block.juggle'); time.sleep(0.3)
        sh('monkey', '--pct-syskeys', '0', '-p', 'com.block.juggle', '-c', 'android.intent.category.LAUNCHER', '1')
    # Home screen: the teal Classic button around (600, 1780).
    deadline = time.monotonic() + 25; seen = None
    while time.monotonic() < deadline:
        if home_visible():
            seen = seen or time.monotonic()
            if time.monotonic() - seen > (RESET_PAD[2] if mode in ('inapp', 'gear') else .6):
                break
        else:
            seen = None
        time.sleep(.1)
    else:
        raise RuntimeError('home screen Classic button not found after relaunch')
    on_home = home_visible
    time.sleep(max(RESET_PAD[3], .5) if mode == 'gear' else .8 if mode == 'inapp' else 1.0)
    for attempt in range(12):
        sh('input', 'tap', '600', '1780')
        gone = time.monotonic() + 1.5
        while time.monotonic() < gone and on_home():
            time.sleep(.1)
        if not on_home():
            break
    else:
        raise RuntimeError('Classic tap did not leave the home screen')
    event('relaunch', mode=mode, home_s=round(seen - t0, 2), taps=attempt + 1, total_s=round(time.monotonic() - t0, 2))
    return t0


def end_plan(e, board, ids):
    """Deliberately lose: place each piece where it fits without clearing a line
    (lowest, leftmost first) so the board fills and the game ends quickly."""
    plan, b = [], board
    for i, sid in enumerate(ids):
        cells = e.shapes[sid]; best = None
        for y in range(7, -1, -1):
            for x in range(8):
                if not all(0 <= x + cx < 8 and 0 <= y + cy < 8 for cx, cy in cells):
                    continue
                m = mask_of(cells, x, y)
                if b & m:
                    continue
                after = e.step(b, dict(FRESH), m, len(cells))[0]
                if after == b | m:
                    best = (x, y, after); break
                best = best or (x, y, after)
            if best and best[2] == b | mask_of(cells, best[0], best[1]):
                break
        if best:
            plan.append((i, best[0], best[1])); b = best[2]
    return plan


def deal_stats(e, board, ids):
    """(tray cells, best lines any single piece could clear now) for one deal."""
    cells = sum(len(e.shapes[i]) for i in ids); best = 0
    for sid in ids:
        sh = e.shapes[sid]; w = max(x for x, y in sh) + 1; h = max(y for x, y in sh) + 1
        for y in range(9 - h):
            for x in range(9 - w):
                m = mask_of(sh, x, y)
                if board & m:
                    continue
                f = board | m
                n = sum(1 for r in range(8) if (f >> (8 * r)) & 255 == 255)
                n += sum(1 for c in range(8) if all((f >> (8 * r + c)) & 1 for r in range(8)))
                best = max(best, n)
    return cells, best


def robust_order(e, board, state, plan, pieces):
    """Among orders of the planned placements that are legal and reach the same
    board and combo, prefer one where a dropped FIRST swipe (the drop-prone one)
    still leaves that piece placeable after the other two land."""
    import itertools
    def play(order):
        b, st = board, dict(state)
        for idx, x, y in order:
            m = mask_of(pieces[idx].cells, x, y)
            if m & b:
                return None
            b, st = e.step(b, st, m, len(pieces[idx].cells))
        return b, st
    base = play(plan)
    if base is None or len(plan) < 2:
        return plan, None
    best, best_key = plan, None
    for order in itertools.permutations(plan):
        res = play(order)
        if res is None or res[0] != base[0] or res[1]['combo'] < base[1]['combo']:
            continue
        rest = play(order[1:])
        first = pieces[order[0][0]]
        if rest is None:
            safe = True  # later swipes would be rejected too; the whole tray stays replannable
        else:
            safe = any(not (mask_of(first.cells, x, y) & rest[0])
                       for y in range(9 - first.height) for x in range(9 - first.width))
        # Count drags that immediately follow a clearing drag (touch is briefly
        # locked during clear effects; live data: ~19% drops vs 0% otherwise).
        b, after_clear = board, 0
        for k, (idx, x, y) in enumerate(order):
            m = mask_of(pieces[idx].cells, x, y); filled = b | m
            b, _ = e.step(b, dict(state), m, len(pieces[idx].cells))
            if b != filled and k < len(order) - 1:
                after_clear += 1
        key = (safe, -after_clear, res[1]['score'], order == tuple(plan))
        if best_key is None or key > best_key:
            best, best_key = list(order), key
    return best, (best_key[0] if best_key else None)


AIM_DY = 0


def touch_coords(pc, x, y, mode):
    """Swipe coordinates for piece pc to board (x, y). mode 'left': touch the
    piece's leftmost occupied cell (middle-most row) for slots 0 and 1, away from
    the right-hand neighbour whose hit box may overlap (slot 2 drops ~half as
    often). The drag is relative, so start and end shift by the same offset."""
    sx, sy, ex, ey = drag_coordinates(pc, x, y)
    # Long drags to the top rows land one row low (live offsets (0,+1) at rows 0-1);
    # a global -20 px fixed row 0 but overshot rows 1-2. Row-dependent correction,
    # plus AIM_DY as a global offset (negative = higher).
    ey += AIM_DY + (-22 if y == 0 else -8 if y == 1 else -3 if y == 2 else 0)
    if mode != 'left' or pc.slot == 2:
        return sx, sy, ex, ey
    minx = min(cx for cx, cy in pc.cells)
    col = [cy for cx, cy in pc.cells if cx == minx]
    mid = (pc.height - 1) / 2
    cy = min(col, key=lambda v: abs(v - mid))
    dx = round((minx - (pc.width - 1) / 2) * 54); dy = round((cy - mid) * 54)
    return sx + dx, sy + dy, ex + dx, ey + dy


def risky_moves(e, board, state, plan, pieces):
    """Indices k (not last) where a dropped drag k would strand piece k: after the
    other planned moves land (illegal ones skipped), piece k fits nowhere."""
    out = set()
    for k in range(len(plan) - 1):
        b = board
        for j, (idx, x, y) in enumerate(plan):
            if j == k:
                continue
            m = mask_of(pieces[idx].cells, x, y)
            if m & b:
                continue
            b, _ = e.step(b, dict(state), m, len(pieces[idx].cells))
        pc = pieces[plan[k][0]]
        if not any(not (mask_of(pc.cells, x, y) & b) for y in range(9 - pc.height) for x in range(9 - pc.width)):
            out.add(k)
    return out


def drag_landed(video, piece, expected_board, timeout=0.9, stale=0.15, board_before=None):
    """After a swipe: True once the board shows exactly the predicted placement;
    False if the piece is back in its slot on two consecutive frames (a bounced
    drop: its slot is empty in flight, so an empty slot alone proves nothing);
    None if undecided by the timeout."""
    # The video runs ~70-100 ms behind the phone and drags take ~60-70 ms, so the
    # first frames after a drag can still show the piece in its slot from before
    # the pickup. Judging those as a bounce re-sent a drag onto an empty slot,
    # which picked up the neighbouring piece (game 30). Ignore stale frames.
    t_fresh = time.monotonic() + stale
    deadline = time.monotonic() + timeout; seq = 0; seen_back = 0; seen_landed = 0
    while time.monotonic() < deadline:
        try:
            f = video.get(after_sequence=seq, timeout=.5); seq = f.sequence
            im = f.array()
        except TimeoutError:
            continue
        if f.received_at < t_fresh:
            continue
        obs = None
        try:
            obs = board_only(im, expected_board)
            if obs == expected_board and board_before is None:
                return True
        except RecognitionError:
            pass
        try:
            ps = decode_pieces(im)
        except RecognitionError:
            seen_back = seen_landed = 0; continue
        back = any(p.slot == piece.slot and p.cells == piece.cells for p in ps)
        if board_before is not None:
            # Retry only a proven bounce on the unchanged board. A lingering
            # sprite or a changed board must never trigger a second pickup.
            landed = obs == expected_board and not back
            seen_landed = seen_landed + 1 if landed else 0
            if seen_landed >= 2:
                return True
            back = back and obs == board_before
        if back:
            seen_back += 1
            if seen_back >= 2:
                return False
        else:
            seen_back = 0
    return None


class RefusedMoves:
    """Bound one identical refused placement to one reread and one retry."""
    def __init__(self):
        self.counts = {}

    @staticmethod
    def key(board, piece, x, y):
        return (board, piece.slot, tuple(sorted(piece.cells)), x, y)

    def check(self, key):
        if self.counts.get(key, 0) >= 2:
            raise SafetyHold('identical refused move exhausted after one fresh-tray retry')

    def refused(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1

    def landed(self):
        self.counts.clear()


def crowded_drag_duration(duration, board, threshold, minimum):
    return max(duration, minimum) if minimum and board.bit_count() >= threshold else duration


def reconcile(e, prev, observed, pieces):
    """Find which planned moves of the previous tray landed (in plan order) so that
    board and remaining tray slots match; replay only those through the rules."""
    board0, state0, plan, tray = prev[:4]
    initial_slots = set(prev[4]) if len(prev) > 4 else {p.slot for p in tray}
    remaining = sorted(p.slot for p in pieces)
    n = len(plan)
    for subset in sorted(range(1 << n), key=lambda m: -bin(m).count('1')):
        b, st, ok, used = board0, dict(state0), True, set()
        for k, (idx, x, y) in enumerate(plan):
            if not subset >> k & 1:
                continue
            pc = tray[idx]; m = mask_of(pc.cells, x, y)
            if m & b:
                ok = False; break
            b, st = e.step(b, st, m, len(pc.cells)); used.add(pc.slot)
        if not ok:
            continue
        left = sorted(initial_slots - used)
        if b == observed and (left == remaining or (not left and len(pieces) == 3)):
            return st, f'{bin(subset).count("1")}/{n} landed'
    return dict(state0, slot=3 - len(pieces) if len(pieces) < 3 else 0), 'no match; combo state kept from before tray'


def combo_guard2_required(state, clears=False, strict=False):
    """Keep the clear exemption only while the current segment is trusted."""
    return (strict or not clears) and state['blanks'] + 1 >= 3 + state.get('remaining_at_clear', 0)


def prefix_can_break(e, board, state, attempted, pieces, move):
    """Could any subset of the unproved intended drags make NEXT a fatal blank?

    At most eight subsets in a tray. This covers missed/rejected gestures,
    without spending screen latency where even the worst subset is safe.
    Off-target placements are handled by strict mode after detected uncertainty.
    """
    idx, x, y = move
    pc = pieces[idx]
    next_mask = mask_of(pc.cells, x, y)
    for subset in range(1 << len(attempted)):
        b, st, valid = board, dict(state), True
        for k, (i, xx, yy) in enumerate(attempted):
            if not subset >> k & 1:
                continue
            p = pieces[i]; m = mask_of(p.cells, xx, yy)
            if b & m:
                valid = False
                break
            b, st = e.step(b, st, m, len(p.cells))
        if not valid or b & next_mask:
            continue  # this intended drop would be rejected, not a blank
        nb, _ = e.step(b, st, next_mask, len(pc.cells))
        if nb == b | next_mask and st['blanks'] + 1 >= 3 + st.get('remaining_at_clear', 0):
            return True
    return False


class ComboRisk:
    """Persist uncertainty through Ready/restarts until a clear is proved."""
    def __init__(self, path, event=None):
        self.path, self.event = path, event
        try:
            self.uncertain = json.loads(path.read_text())['uncertain'] is not False
        except (OSError, ValueError, KeyError, TypeError):
            self.uncertain = True
        self.save('startup')
    def save(self, reason):
        tmp = self.path.with_suffix('.json.next')
        tmp.write_text(json.dumps(dict(uncertain=self.uncertain, reason=reason)) + '\n')
        tmp.replace(self.path)
        if self.event:
            self.event('combo_mode', uncertain=self.uncertain, reason=reason)
    def mark(self, reason):
        if not self.uncertain:
            self.uncertain = True
            self.save(reason)
    def clear(self, reason):
        if self.uncertain:
            self.uncertain = False
            self.save(reason)
    def strict(self, board):
        return self.uncertain or board == 0


class ComboBudget:
    """Upper bound until an exact prefix read or a checked re-entry."""
    def __init__(self, state):
        self.proved(state)
    def proved(self, state):
        self.upper = state['blanks']
        self.attempts = 0
    def sent(self):
        self.upper += 1
        self.attempts += 1
    def confirmed(self, state):
        # A single gesture from a trusted origin was proved by drag_landed's
        # fresh board + consumed-slot checks. Multiple unknown gestures still
        # need the exact full-prefix proof; one receipt cannot certify them.
        if self.attempts == 1:
            self.proved(state)
            return True
        return False
    def needs_proof(self):
        return self.attempts > 0 and self.upper >= 2


def parse_ramp(text):
    """'6000:0.25,34000:0.7' -> sorted [(6000, 0.25), (34000, 0.7)]."""
    if not text:
        return []
    pts = sorted((int(t), float(c)) for t, c in (x.split(':') for x in text.split(',')))
    if any(c < 0.17 for _, c in pts):
        raise ValueError('cadence below the game\'s 170 ms touch-down gate')
    return pts


def ramp_cadence(pts, trays, default):
    """Cadence for a game that has played `trays` trays; flat outside the points."""
    if not pts:
        return default
    if trays <= pts[0][0]:
        return pts[0][1]
    for (t0, c0), (t1, c1) in zip(pts, pts[1:]):
        if trays <= t1:
            return c0 + (c1 - c0) * (trays - t0) / (t1 - t0)
    return pts[-1][1]


def replay_prefix(e, board, state, attempted, pieces):
    """Predict the whole prefix without crediting it as observed."""
    state = dict(state)
    for idx, x, y in attempted:
        pc = pieces[idx]
        board, state = e.step(board, state, mask_of(pc.cells, x, y), len(pc.cells))
    return board, state


def confirm_prefix(video, board, pieces, after, timeout=1.5):
    """Read-only proof of every earlier gesture, including remaining slots.

    No retry/pickup and no optimistic board fallback. Two fresh clean frames
    stop a missed clear from being spent as blank budget by the next gesture.
    """
    deadline = time.monotonic() + timeout
    seq, seen = 0, 0
    while time.monotonic() < deadline:
        try:
            frame = video.get(after_sequence=seq, timeout=.5)
            seq = frame.sequence
            if frame.received_at < after:
                continue
            im = frame.array()
            matches = decode_board(im) == board and tray_key(decode_pieces(im)) == tray_key(pieces)
        except (RecognitionError, TimeoutError):
            seen = 0
            continue
        seen = seen + 1 if matches else 0
        if seen >= 2:
            return True
    return False


def reconcile_protected(e, prev, observed, pieces):
    st, how = reconcile(e, prev, observed, pieces)
    before = prev[1]['combo']
    # A partial subset or unmatched geometry is not proof that all omitted
    # gestures were rejected. Persist the maximum possible blank debt until
    # Ready; the caller sends no placement before that re-entry.
    prefix = how.split()[0]
    partial = '/' not in prefix or int(prefix.split('/')[0]) < int(prefix.split('/')[1])
    if partial:
        st = dict(st, blanks=max(st['blanks'], prev[1]['blanks'] + len(prev[2])),
                  remaining_at_clear=0)
    if st['combo'] < before:
        # Geometry replay is not a combo-label observation. Re-enter before
        # another placement; retain C and report the inference explicitly.
        how += f"; unverified combo {st['combo']} (kept {before})"
        st = dict(st, combo=before)
    return st, how


def after_reentry(state, mode):
    """Ready clears blank debt/R/recovery memory. Warm recovery flags persist.

    Round 12 source audit: warm Settings/Home is not a cold process start.
    This is controller bookkeeping; it never changes the game's save or score.
    """
    out = dict(state, blanks=0, remaining_at_clear=0, remembered=0)
    if mode == 'full':
        out.update(pending=0, waiting=0, restored_guard=0)
    return out


def checkpoint_state(run_dir, board, state, trays, moves, partial=False):
    """Atomically replace the controller-only checkpoint, never the game's save."""
    data = dict(board=board, state=state, trays=trays, moves=moves)
    if partial:
        data['partial'] = True
    temporary = run_dir / 'state.json.next'
    temporary.write_text(json.dumps(data))
    temporary.replace(run_dir / 'state.json')


def next_regime(current, three_line, tray_cells, trays_total, sticky=False):
    """Dealer regime from the last 100 deals. Sticky: once hard, never normal again."""
    if sticky and current == 'hard':
        return 'hard'
    if three_line < .04 and tray_cells < 14.6 and trays_total >= 1200:
        return 'hard'
    return 'normal' if tray_cells > 15.4 else current


def load_sticky_regime(run_dir):
    """('hard', source) if this game already entered the hard regime, else (None, None).

    regime.json is only ever written for hard, so a present but unreadable file
    still means hard. Without it (first start under this release), the game's own
    log is scanned for an earlier hard regime (2026-10-14: restarts at 09:57 and
    13:51 played ~100 trays in the normal regime before re-detecting hard)."""
    path = run_dir / 'regime.json'
    if path.exists():
        return 'hard', 'regime.json'
    log = run_dir / 'trays.jsonl'
    if log.exists():
        with log.open('rb') as f:
            for line in f:
                if b'"regime": "hard"' in line:
                    return 'hard', 'trays.jsonl'
    return None, None


def save_sticky_regime(run_dir, **info):
    """Atomically record that this game is in the hard regime."""
    temporary = run_dir / 'regime.json.next'
    temporary.write_text(json.dumps(dict(regime='hard', time=time.time(), **info)) + '\n')
    temporary.replace(run_dir / 'regime.json')


def apply_regime(e, a, want, event, tolerant=False):
    """Load the regime's weights, bay and crowding threshold into the engine.

    tolerant: a failing part is logged and skipped, never raised, so a restart in
    a hard game cannot crash-loop (game 29 halted 16 times on a ctypes
    ArgumentError at this switch). Returns the names of the failed parts."""
    weights, bay, crowd = ((a.hard_weights, a.hard_bay, a.hard_crowd) if want == 'hard'
                           else (a.weights, a.bay, a.crowd_threshold))
    def set_bay():
        import ctypes
        bbpy.lib.bb_set_bay.argtypes = [ctypes.c_double]
        bbpy.lib.bb_set_bay(float(bay))
    parts = [('weights', lambda: e.set_weights(json.loads(Path(weights).read_text())))]
    if bay is not None and hasattr(bbpy.lib, 'bb_set_bay'):
        parts.append(('bay', set_bay))
    if hasattr(bbpy, 'set_crowd_threshold'):
        parts.append(('crowd', lambda: bbpy.set_crowd_threshold(int(crowd))))
    if getattr(a, 'hard_lookahead', False):
        parts.append(('lookahead', lambda: bbpy.hl_set(want == 'hard')))
    failed = []
    for name, step in parts:
        try:
            step()
        except Exception as exc:
            if not tolerant:
                raise
            failed.append(name)
            event('regime_apply_error', regime=want, part=name, error=f'{type(exc).__name__}: {exc}'[:300])
            print(f'REGIME {want}: {name} not applied: {type(exc).__name__}: {exc}', flush=True)
    return failed


def fault_reentry(force_reset, live, ending, combo, combo_guard, any_combo):
    """Re-enter after a dropped, misplaced or unconfirmed drag or a reconcile.

    any_combo: regardless of the model combo, which drifted ~13,200 below the
    real one in game 30, so a low model combo skipped this protection."""
    if not (force_reset and live and not ending):
        return False
    return bool(any_combo or (combo_guard and combo >= combo_guard))


def crowded(board, fill):
    """Board has at least `fill` (> 0) filled cells."""
    return bool(fill) and bin(board).count('1') >= fill


def drag_confirmation(k, risky, board, crowd_fill, last):
    """Confirm drag k (re-send it if it bounced) on the current board.

    Crowded boards confirm every drag but the tray's last (index `last`). The
    last is never confirmed or re-sent: its slot refills when it lands, and a
    video frame from before the drag (lag above drag_landed's `stale`) shows
    the piece in its slot on the unchanged board, exactly like a bounce. Pixel
    game 32 (2026-10-14) confirmed 906 last drags at fill >= 30: 651 were
    logged off-plan from one frame under the clear/"Combo" overlay (the next
    tray read matched the plan in 650), and its one re-send (tray 6701) picked
    up the refilled same-shape piece, the game's only reconcile. The next tray
    read checks the last drag; a mismatch reconciles and re-enters."""
    return k in risky or (crowded(board, crowd_fill) and k != last)


def crowd_reentry_needed(board, state, clears, fill):
    """Crowded board, a non-clearing placement next and non-clear debt already > 0
    (game 30 08:32: breaks at fill 32-43): re-enter first so the debt is zero."""
    return crowded(board, fill) and not clears and state.get('blanks', 0) > 0


def slow_seconds(run_dir, default=6.0):
    """Minimum seconds per tray from RUN_DIR/SLOW, or None when the file is absent."""
    try:
        text = (run_dir / 'SLOW').read_text().strip()
    except FileNotFoundError:
        return None
    except OSError:
        return default
    try:
        value = float(text) if text else default
    except ValueError:
        return default
    if not 0 <= value < float('inf'):
        return default
    return min(value, 600.0)


def slow_wait(seconds, previous_start, now):
    """Pause so trays start at least `seconds` apart (first drag to first drag)."""
    if not seconds or previous_start is None:
        return 0.0
    return max(0.0, previous_start + seconds - now)


def settled_snapshot(video, timeout=8, after=0):
    """Real board and complete slot identities on two fresh separated frames."""
    proof=StableProof();deadline=time.monotonic()+timeout;seq=0
    while time.monotonic()<deadline:
        try:
            frame=video.get(after_sequence=seq,timeout=.5);seq=frame.sequence
            if frame.received_at<after: continue
            board,pieces=read(frame,None);key=(board,tray_key(pieces))
        except (RecognitionError,TimeoutError):
            proof.add(None,time.monotonic());continue
        if proof.add(key,frame.received_at): return board,pieces
    raise SafetyHold('no exact settled board/slot snapshot')


def capture_direct(serial):
    """Timestamp a fresh device capture request, never a buffered stream frame."""
    requested=time.monotonic()
    png=subprocess.run([str(ADB),'-s',serial,'exec-out','screencap','-p'],
                       capture_output=True,check=True,timeout=15).stdout
    pixels=np.asarray(Image.open(io.BytesIO(png)).convert('RGB'))
    return types.SimpleNamespace(received_at=requested,array=lambda:pixels)

def direct_snapshot(capture,after=0,reader=None,timeout=20):
    proof=StableProof(span=.5,required=3);deadline=time.monotonic()+timeout;score_values=[]
    while time.monotonic()<deadline:
        try:
            frame=capture()
            if frame.received_at<after:continue
            board,pieces=read(frame,None);score=reader.score(frame.array()) if reader else None
            key=(board,tray_key(pieces))
            if key!=proof.key:score_values=[]
            if score is not None:score_values.append(score)
        except (RecognitionError,OCRError,subprocess.SubprocessError,OSError):
            proof.add(None,time.monotonic());continue
        if proof.add(key,frame.received_at):
            if len(set(score_values))>1:raise SafetyHold('readable direct scores disagree')
            return board,pieces,(score_values[-1] if score_values else None)
    raise SafetyHold('no exact fresh direct board/slot'+('/score' if reader else '')+' snapshot')

def prove_drag(capture,piece,before_board,expected_board,before_pieces,after,timeout=8,expected_lines=None):
    """Only three direct captures certify a landed rule transition. Never resend."""
    proof=StableProof(span=.5,required=3);deadline=time.monotonic()+timeout
    before=tray_key(before_pieces);unchanged_at=None
    pending=dict(kind='drag',board=before_board,pieces=before)
    while time.monotonic()<deadline:
        try:
            frame=capture()
            if frame.received_at<after+.2:continue
            board,pieces=read(frame,None);key=tray_key(pieces)
        except (RecognitionError,subprocess.SubprocessError,OSError):
            proof.add(None,time.monotonic());continue
        verdict=None
        if landing_matches(before_board,expected_board,before,board,key,piece.slot):
            resolved=resolve_drag_geometry(pending,board,key)
            if resolved and resolved['outcome']=='landed' and resolved['slot']==piece.slot and (expected_lines is None or resolved['lines']==expected_lines):verdict=True
        elif board==before_board and key==before:verdict=False
        stable=proof.add((verdict,board,key) if verdict is not None else None,frame.received_at)
        if stable and verdict is True:return True
        unchanged_at=frame.received_at if stable and verdict is False else None
    return False if unchanged_at is not None and unchanged_at>=deadline-.5 else None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('run_dir', type=Path)
    p.add_argument('--live', action='store_true')
    p.add_argument('--weights', type=Path, required=True)
    p.add_argument('--phase2-weights', type=Path)
    p.add_argument('--phase2-at', type=float, default=1e9, help='seconds after segment start')
    p.add_argument('--combo-multiple', type=int, default=2)
    p.add_argument('--K', type=int, default=16); p.add_argument('--M', type=int, default=32)
    p.add_argument('--drag-ms', type=int, default=160); p.add_argument('--hold-ms', type=int, default=0)
    p.add_argument('--adb-swipe', action='store_true', help='use adb shell input swipe instead of the helper')
    p.add_argument('--relaunch-every', type=float, default=0, help='seconds of segment time before an app relaunch (0=never)')
    p.add_argument('--resume-combo', choices=['keep', 'reset'], default='keep')
    p.add_argument('--reset-mode', choices=['full', 'inapp', 'gear'], default='full')
    p.add_argument('--helper-dex', default='/data/local/tmp/block-blast-input.dex')
    p.add_argument('--perfect-wait', type=float, default=1.0)
    p.add_argument('--touch', choices=['center', 'left'], default='center')
    p.add_argument('--score-multiplier-check', action='store_true', help='report native/modeled score once at new-game trays 10–100; never ends/restarts games')
    p.add_argument('--cadence', type=float, default=0.21, help='min seconds between touch-downs')
    p.add_argument('--cadence-ramp', default='', help='TRAYS:SECONDS,... piecewise-linear cadence by game tray count '
                   '(the per-placement save freeze grows with the game); overrides --cadence when set')
    p.add_argument('--adaptive-cadence', action='store_true', help='SurfaceFlinger timing adjusts DOWN spacing')
    p.add_argument('--cadence-sample-seconds', type=float, default=45.)
    p.add_argument('--cadence-sample-interval', type=float, default=300.)
    p.add_argument('--cadence-sample-file', type=Path, help='supervisor-owned timing result')
    p.add_argument('--aim-dy', type=int, default=0, help='finger end y offset in px (negative = higher)')
    p.add_argument('--crowd-threshold', type=int, default=24, help='cells above which the crowding penalty applies')
    p.add_argument('--combo-time', type=int, default=1, help='0: plan as if combo breaks after 3 non-clears')
    p.add_argument('--perfect-protect', type=int, default=1, help='0: no combo protection after a perfect clear')
    p.add_argument('--sync-reset-state', action='store_true', help='sync blank debt/R after every re-entry, including startup; preserve warm recovery flags')
    p.add_argument('--tray-consensus', action='store_true', help='require full-size bounds/geometry to corroborate fast tray reads')
    p.add_argument('--early-tray-confirm', action='store_true', help='with --tray-consensus: also accept a fresh deal proved through the deal glow (lattice+grid agree, fixed-grid full-size, no unread blocks)')
    p.add_argument('--safe-drag-confirm', action='store_true', help='retry only unchanged-board bounces; replan after exhausted retries')
    p.add_argument('--refresh-refused-tray', action='store_true', help='confirm each drag; after a bounce reread the tray before at most one identical retry')
    p.add_argument('--focus-recheck', action='store_true', help='recheck failed/stale background focus before halting')
    p.add_argument('--verify-tray-board', action='store_true', help='require a clean real board in every tray/resume fast path')
    p.add_argument('--checkpoint-moves', action='store_true', help='checkpoint each sent placement so a mid-tray halt does not discard prior moves')
    p.add_argument('--verify-clears', action='store_true', help='confirm any clearing placement before the following drag')
    p.add_argument('--confirm-all', action='store_true', help='confirm each drag (but the last) before the next')
    p.add_argument('--dump-frames', type=float, default=0, help='seconds of 4/s frame dumps')
    p.add_argument('--drag-early-ms', type=int, default=0, help='duration of all but the last drag of a tray (0 = same as the last)')
    p.add_argument('--crowd-drag-ms', type=int, default=0, help='last-drag duration when the board has >= --crowd-fill cells')
    p.add_argument('--crowd-fill', type=int, default=24)
    p.add_argument('--drag-min-ms', type=int, default=0, help='dynamic drags: shortest duration; 0 = always --drag-ms')
    p.add_argument('--drag-px-per-ms', type=float, default=12.0, help='dynamic drags: finger speed, capped at --drag-ms')
    p.add_argument('--reset-slip', type=float, default=25, help='max seconds a reset may wait past --relaunch-every for a clearing tray')
    p.add_argument('--reset-pad', default='.4,.15,.3,.3', help='reset sleeps: before, after Settings, Home dwell, before Classic tap')
    p.add_argument('--big-clear-gap', type=float, default=0.0, help='pause after a 3+ line clear before the next drag')
    p.add_argument('--careful-hard', action='store_true', help='careful, confirmed drags on every placement in the hard dealer regime')
    p.add_argument('--careful-fill', type=int, default=0, help='at or above this many filled cells: slow drags and confirm each one')
    p.add_argument('--careful-drag-ms', type=int, default=90)
    p.add_argument('--per-placement-crowd-min-ms', type=int, default=0, help='minimum drag duration at current fill >= --precise-fill; 0 disables')
    p.add_argument('--precise-crowded', action='store_true', help='round29: fresh exact preflight and endpoint dwell on crowded hostile placements')
    p.add_argument('--precise-fill', type=int, default=26)
    p.add_argument('--precise-all-regimes', action='store_true', help='round29 rehearsal only: apply crowded gate in friendly play too')
    p.add_argument('--hard-weights', type=Path, help='weights used while the dealer is in its hard regime')
    p.add_argument('--hard-bay', type=float, default=0.0, help='bay weight in the hard regime')
    p.add_argument('--hard-crowd', type=int, default=18, help='crowding threshold in the hard regime')
    p.add_argument('--sticky-regime', action='store_true', help='persist the hard regime in RUN_DIR/regime.json; start hard on restart; never return to normal')
    p.add_argument('--reentry-any-combo', action='store_true', help='re-enter after every dropped/misplaced drag or reconcile, whatever the model combo')
    p.add_argument('--crowd-confirm-fill', type=int, default=0, help="at or above this fill confirm every drag but the tray's last (0 = off)")
    p.add_argument('--crowd-reentry-fill', type=int, default=0, help='at or above this fill re-enter before a non-clearing placement when blanks > 0 (0 = off)')
    p.add_argument('--slow-file', action='store_true', help='honour RUN_DIR/SLOW (seconds, default 6): minimum time per tray')
    p.add_argument('--bay', type=float, help='libbb12b only: weight of open multi-line bays per line-bonus unit')
    p.add_argument('--r13-reset-cost', type=float, help='libbb12 only: heuristic cost of a guard reset (default 6)')
    p.add_argument('--luck-min', type=float, default=0, help='end the game early if its score multiplier (on-screen/model) is below this')
    p.add_argument('--luck-trays', type=int, default=400, help='only judge luck within this many trays of the game')
    p.add_argument('--combo-guard', type=int, default=0, help='reset before a combo-breaking placement when combo >= this (0 = off)')
    p.add_argument('--combo-guard2', action='store_true', help='conditionally guard uncertainty and verify prefixes before spending blank debt')
    p.add_argument('--speculate', action='store_true', help='start planning on the first tray read')
    p.add_argument('--avoid-dup-trap', action='store_true',
                   help='when the full plan leaves the dealt board unchanged and the game\'s repeat-tray middle swap '
                        'could deal an unsolvable tray, play the best complete plan that changes the board (duptrap.py)')
    p.add_argument('--hard-lookahead', action='store_true',
                   help='hard regime only: re-rank the r18 planner\'s top plans by the repeat-tray swap hazard and a '
                        'one-tray expectimax over a W-band hostile dealer model')
    p.add_argument('--hard-lookahead-params', default='', metavar='K=V,...',
                   help='hl parameters: k, m, prep, prep_same, ds, mix, dead, budget, gate, ent (bbpy.HL_PARAMS)')
    p.add_argument('--late-landing-grace', type=float, default=0.0, metavar='SECONDS',
                   help='before reconciling a tray read that shows a fully sent plan only partly landed, wait up to '
                        'SECONDS for two fresh frames with the exact full-plan board and a fresh 3-piece deal; '
                        'if seen, the drag landed late (save freeze) and play continues (late_landing.py; 0 = off)')
    p.add_argument('--no-lattice', action='store_true', help='disable the bevel-lattice tray read')
    p.add_argument('--tray-decoder', choices=['float', 'grid', 'bounds'], default='float')
    p.add_argument('--settle-ms', type=float, default=40, help='two identical tray reads at least this far apart')
    p.add_argument('--trace-deal', type=int, default=0,
                   help='diagnostic: save tray-region frames from the first DOWN to the next accepted tray, every other tray, N times')
    p.add_argument('--video-source', choices=['screenrecord', 'scrcpy'], default='screenrecord')
    p.add_argument('--video-size', default='1080x2400'); p.add_argument('--video-bitrate', default='8M')
    p.add_argument('--end-hold-ms', type=int, default=0); p.add_argument('--sync-moves', action='store_true')
    p.add_argument('--ocr-every', type=int, default=10, help='trays between settled score OCR samples')
    p.add_argument('--first-delay', type=float, default=.35)
    p.add_argument('--gap', type=float, default=.025); p.add_argument('--clear-gap', type=float, default=.10)
    p.add_argument('--max-trays', type=int, default=2000); p.add_argument('--max-seconds', type=float, default=3600)
    p.add_argument('--state', type=Path, help='resume modeled combo state from a previous run state.json')
    p.add_argument('--observe-score', action='store_true', help='pause input and read an aligned settled score every score interval')
    p.add_argument('--wide-score-reader', action='store_true', default=os.environ.get('BB_WIDE_SCORE_READER')=='1', help='round25: color-aware full-width or unique bounded-continuity reads; default off')
    p.add_argument('--calibrate-combo', action='store_true', help='requires observe-score and sync-reset-state; repair controller combo from bounded screen increments')
    p.add_argument('--score-every', type=int, default=5, help='trays between aligned settled score observations')
    p.add_argument('--safety-observe-timeout', type=float, default=20, help='bounded settled-score timeout for opt-in combo safety; never lowers proof requirements')
    p.add_argument('--protect-combo', action='store_true', help='round23 bundle: strict transactions, base-three guard and verified warm entries')
    p.add_argument('--guard-any-placement', action='store_true', help='guard predicted clears too; spend no uncertain R credit')
    p.add_argument('--require-drag-proof', action='store_true', help='require exact board/slot transaction before model advance or next input')
    p.add_argument('--verified-reentry', action='store_true', help='settle score/board/slots before and after warm entry; refuse cold fallback')
    a = p.parse_args()
    if not 1 <= a.precise_fill <= 64: p.error('--precise-fill must be1..64')
    if a.sticky_regime and not a.hard_weights: p.error('--sticky-regime requires --hard-weights')
    if a.hard_lookahead and not a.hard_weights: p.error('--hard-lookahead requires --hard-weights')
    a.hl_params = {}
    if a.hard_lookahead or a.hard_lookahead_params:
        try: a.hl_params = bbpy.parse_hl_params(a.hard_lookahead_params)
        except ValueError as exc: p.error(str(exc))
    if a.precise_all_regimes and not a.precise_crowded: p.error('--precise-all-regimes requires --precise-crowded')
    if a.precise_crowded and (a.adb_swipe or not a.helper_dex.endswith('input2.dex')): p.error('--precise-crowded requires input2 helper')
    if a.refresh_refused_tray and not a.tray_consensus: p.error('--refresh-refused-tray requires --tray-consensus')
    if a.early_tray_confirm and not a.tray_consensus: p.error('--early-tray-confirm requires --tray-consensus')
    if a.per_placement_crowd_min_ms < 0: p.error('--per-placement-crowd-min-ms must be nonnegative')
    try: late_landing.validate(a.late_landing_grace)
    except ValueError as exc: p.error(str(exc))
    try: enable_bundle(a)
    except ValueError as exc: p.error(str(exc))
    safety = a.guard_any_placement or a.require_drag_proof or a.verified_reentry
    if (safety or a.refresh_refused_tray) and (a.run_dir / 'COMBO_HOLD').exists():
        p.error('COMBO_HOLD requires an audited resolution; no input sent')
    if a.wide_score_reader and not a.observe_score:
        p.error('--wide-score-reader requires --observe-score')
    if a.calibrate_combo and not (a.observe_score and a.sync_reset_state):
        p.error('--calibrate-combo requires --observe-score and --sync-reset-state')
    if a.safety_observe_timeout < 7 or a.safety_observe_timeout > 45:
        p.error('--safety-observe-timeout must be between7 and45 seconds')
    if a.score_every < 1:
        p.error('--score-every must be positive')
    global _score_reader
    # Fail before target(), helper setup, re-entry or any live input.
    if a.ocr_every or a.observe_score:
        _score_reader = ScreenReader(wide_scores=a.wide_score_reader)
    global AIM_DY, TRAY_GRID, SETTLE, VERIFY_BOARD, TRAY_CONSENSUS; AIM_DY = a.aim_dy
    VERIFY_BOARD = a.verify_tray_board
    TRAY_CONSENSUS = a.tray_consensus
    TRAY_GRID = a.tray_decoder in ('grid', 'float'); tray_grid.FLOAT = a.tray_decoder == 'float'; SETTLE = a.settle_ms / 1000
    RESET_PAD[:] = [float(x) for x in a.reset_pad.split(',')]
    global LATTICE; LATTICE = not a.no_lattice
    global EARLY_TRAY; EARLY_TRAY = a.early_tray_confirm
    a.run_dir.mkdir(parents=True, exist_ok=True)
    w1 = json.loads(a.weights.read_text()); w2 = json.loads(a.phase2_weights.read_text()) if a.phase2_weights else None
    e = Engine(); set_combo_multiple(a.combo_multiple); set_combo_time(a.combo_time); set_perfect_protect(a.perfect_protect); (bbpy.set_crowd_threshold(a.crowd_threshold) if hasattr(bbpy, 'set_crowd_threshold') else None); set_pool(e, set(range(2, 43))); e.set_weights(w1)
    CATALOG.update(e.by_cells)
    if a.hard_lookahead:
        bbpy.hl_configure(e, a.hl_params)  # stays off until apply_regime(hard)
    dup_geo = None
    if a.avoid_dup_trap:
        # Ranking parameters of each weights vector the engine may hold (normal / phase 2 / hard).
        dup_geo = duptrap.Geometry(e.shapes)
        dup_params = {'normal': duptrap.planner_params(w1),
                      'phase2': duptrap.planner_params(w2) if w2 else None,
                      'hard': duptrap.planner_params(json.loads(a.hard_weights.read_text())) if a.hard_weights else None}
    if a.bay is not None:
        # bb12b: value of open multi-line 'bays' (round 17: the dealer feeds them).
        import ctypes
        bbpy.lib.bb_set_bay.argtypes = [ctypes.c_double]
        bbpy.lib.bb_set_bay(a.bay)
    if a.r13_reset_cost is not None:
        # Round 13b engine (libbb12): heuristic price of a guard reset in its search.
        import ctypes
        bbpy.lib.bb_set_r13_reset_cost.argtypes = [ctypes.c_double]
        bbpy.lib.bb_set_r13_reset_cost(a.r13_reset_cost)
    # Speculative planning: the C planner releases the GIL, so it runs while the
    # second, confirming tray read arrives. One plan in flight at a time.
    import concurrent.futures
    spec_pool = concurrent.futures.ThreadPoolExecutor(1)
    spec = {'key': None, 'fut': None}
    def speculate(board_s, pieces_s):
        if spec['fut'] is not None or board_s is None:
            return
        ids_s = [e.by_cells.get(tuple(sorted(pc.cells))) for pc in pieces_s]
        if None in ids_s:
            return
        st = dict(state)
        spec['key'] = (board_s, tuple((pc.slot, pc.cells) for pc in pieces_s), json.dumps(st, sort_keys=True), trays)
        spec['fut'] = spec_pool.submit(lambda: e.choose(board_s, st, ids_s, K=a.K, M=a.M, seed=trays + 1))
    def take_plan(board_t, pieces_t, ids_t):
        fut, key = spec['fut'], spec['key']; spec['fut'] = spec['key'] = None
        if fut is not None:
            result = fut.result()  # also frees the engine before any new plan
            if key == (board_t, tuple((pc.slot, pc.cells) for pc in pieces_t), json.dumps(state, sort_keys=True), trays):
                return result, True
        return e.choose(board_t, state, ids_t, K=a.K, M=a.M, seed=trays + 1), False
    global SPECULATE
    SPECULATE = speculate if a.speculate else None
    serial = target()
    log = (a.run_dir / 'trays.jsonl').open('a', buffering=1)
    adaptive = None
    def event(kind, **kw):
        log.write(json.dumps({'kind': kind, 'time': time.time(), **kw}) + '\n')
        if adaptive is not None and kind in ('reconcile', 'late_landing'):
            adaptive.feedback(kw.get('how', ''))
    if _score_reader:
        event('ocr_startup', executable=_score_reader.exe, version=_score_reader.version,
              wide_score_reader=a.wide_score_reader,
              wide_score_sha256=hashlib.sha256((HERE/'wide_score.py').read_bytes()).hexdigest() if a.wide_score_reader else None,
              score_glyphs_sha256=hashlib.sha256((HERE/'score_glyphs.json').read_bytes()).hexdigest() if a.wide_score_reader else None,
              observation_sha256=hashlib.sha256((HERE/'score_observation.py').read_bytes()).hexdigest(),
              controller_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    focus = Focus(serial, a.focus_recheck, event); focus.start()
    vw, vh = map(int, a.video_size.split('x'))
    video = VideoStream(ADB, serial, a.run_dir / 'video', size=(vw, vh), bit_rate=a.video_bitrate,
                        source=a.video_source).start()
    helper = InputTransport(ADB, serial, dex=a.helper_dex) if a.live and not a.adb_swipe else None
    pshell = Shell(serial) if a.live and a.adb_swipe else None
    if helper:
        # A controller killed mid-drag leaves the game holding a selected piece and
        # the board unreadable. One tap on the empty strip between board and tray
        # (never the ad banner at the bottom) releases it.
        if not safety:
            helper.drag(540, 1600, 540, 1600, 20)
            time.sleep(.2)
        global TAP
        def guarded_tap(x,y):
            controller_input_guard()
            return helper.drag(x,y,x,y,20)
        TAP = guarded_tap
    state = dict(FRESH) if not a.state else json.loads(a.state.read_text())['state']
    expected = None if not a.state else json.loads(a.state.read_text())['board']
    if not a.perfect_protect:
        state = dict(state, protect=0)
    t_start = time.monotonic(); phase = 1; trays = 0; moves = 0; prev = None
    score_monitor = ScoreMonitor()
    score_checkpoint = a.run_dir / 'score-observation.json'
    if a.observe_score and score_checkpoint.exists():
        receipt = json.loads(score_checkpoint.read_text())
        score_monitor.ratio = receipt.get('ratio')
        score_monitor.ratio_bounds = receipt.get('ratio_bounds')
        score_monitor.divergences = receipt.get('divergences', 0)
        event('score_monitor_resume', **receipt)
        accepted=latest_accepted(a.run_dir/'trays.jsonl')
        if accepted:
            score_monitor.resume_anchor(accepted)
    wide_extra_gain = [0]
    if a.wide_score_reader and score_monitor.anchor is not None:
        saved_model=accepted.get('modeled_score')
        wide_extra_gain[0]=(state['score']-saved_model if isinstance(saved_model,int) and state['score']>=saved_model else None)
    score_due = [True]
    score_multiplier_attempts = 0
    score_last_input = [0.0]
    score_dir = a.run_dir / 'score-observations'
    if a.observe_score: score_dir.mkdir(exist_ok=True)
    ocr_last = [None, 0]; last_down = [0.0]; last_request = [None]; prev_uncertain = False
    reset_file = a.run_dir / 'last_reset'
    if reset_file.exists():
        seg_start = time.monotonic() - (time.time() - float(reset_file.read_text()))
    else:
        seg_start = time.monotonic() - (a.relaunch_every or 0)  # unknown: reset at the first opportunity
    nomatch_dumps = [0]
    risk = ComboRisk(a.run_dir / 'combo-guard2.json', event) if a.combo_guard2 else None
    if risk and a.state and json.loads(a.state.read_text()).get('partial'):
        risk.mark('partial checkpoint')
    combo_unverified = False
    prev_last_clear = False
    force_reset = bool(a.combo_guard2); luck = []; ending = False; deals = []; regime = ['normal']
    slow = [None, None]  # SLOW seconds in force, monotonic time of the last tray's first drag
    refused_moves = RefusedMoves(); refused_refresh_after = 0.0; pending_undecided = None
    if a.hard_weights and (a.run_dir / 'trays.jsonl').exists():
        # Seed the regime detector from this game's own log, so a restart in the
        # hard regime does not spend 100 trays bay farming first.
        past = []
        for line in (a.run_dir / 'trays.jsonl').read_text().splitlines()[-4000:]:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get('kind') == 'tray' and len(d.get('ids', [])) == 3:
                past.append(d)
        deals.extend(deal_stats(e, d['board'], d['ids']) for d in past[-100:])
    if a.sticky_regime:
        # Before any input: a game that was hard stays hard (weights and careful drags).
        sticky, source = load_sticky_regime(a.run_dir)
        if sticky == 'hard':
            regime[0] = 'hard'
            failed = apply_regime(e, a, 'hard', event, tolerant=True)
            if source != 'regime.json':
                try:
                    save_sticky_regime(a.run_dir, source=source)
                except OSError as exc:
                    event('regime_save_error', error=str(exc)[:300])
            event('regime', regime='hard', sticky=True, source=source, failed=failed)
            print(f'dealer regime -> hard (sticky, from {source})', flush=True)
    def sample_settled():
        """After any reset the screen shows a settled score: OCR it in the background."""
        if a.observe_score: return
        def run(im=video.get(timeout=2).array(), tray_no=trays, model_score=state['score']):
            try:
                v = ocr_score(im, None)
                event('settled_score', ocr=v, tray=tray_no, modeled=model_score)
                if v and model_score > 50000:
                    luck.append(v / model_score)
            except Exception as exc:
                event('settled_score', ocr=None, error=type(exc).__name__)
        threading.Thread(target=run, daemon=True).start()
    trays_total = [json.loads(a.state.read_text()).get('trays', 0) if a.state else 0]
    ramp = parse_ramp(a.cadence_ramp)
    if ramp:
        event('cadence_ramp', points=ramp, trays=trays_total[0], cadence=ramp_cadence(ramp, trays_total[0], a.cadence))
    if a.adaptive_cadence:
        from adaptive_cadence import AdaptiveCadence
        adaptive = AdaptiveCadence(a.run_dir/'adaptive-cadence.json', ADB, serial, event,
                                   a.cadence_sample_seconds, a.cadence_sample_interval,
                                   external=a.cadence_sample_file)
    last_cleared = False; relaunches = 0; skip_wait = None; last_exec_end = None
    event('start', live=a.live, args={k: str(v) for k, v in vars(a).items()}, state=state)
    # Post-mortem ring buffer: last ~12 s of frames (2/s), saved on halt / no full plan.
    import collections
    ring = collections.deque(maxlen=24)
    def ringer():
        seq = 0
        while True:
            try:
                f = video.get(after_sequence=seq, timeout=2); seq = f.sequence
                ring.append((time.time() - (time.monotonic() - f.received_at), f))
            except Exception:
                pass
            time.sleep(.5)
    threading.Thread(target=ringer, daemon=True).start()
    def save_ring(tag):
        d = a.run_dir / f'postmortem-{tag}-{int(time.time())}'; d.mkdir(exist_ok=True)
        for t, f in list(ring):
            try:
                f.image().resize((540, 1200)).save(d / f'{t:.3f}.png')
            except Exception:
                pass
        return d
    if a.dump_frames:
        # Diagnostic: save stream frames (4/s) for offline combo-label reading.
        dump_dir = a.run_dir / 'frames'; dump_dir.mkdir(exist_ok=True)
        def dumper():
            seq = 0; until = time.monotonic() + a.dump_frames
            while time.monotonic() < until:
                try:
                    f = video.get(after_sequence=seq, timeout=2); seq = f.sequence
                    f.image().resize((540, 1200)).save(dump_dir / f'{f.received_at - t_start + time.time() - time.monotonic() + t_start:.3f}.png')
                except Exception:
                    pass
                time.sleep(.25)
        threading.Thread(target=dumper, daemon=True).start()
    # Deal trace: every frame's tray rows (1600:2000) with DOWN/UP/seen/accept marks.
    trace = {'on': False, 'frames': [], 'marks': {}, 'saved': 0}
    if a.trace_deal:
        trace_dir = a.run_dir / 'deal-trace'; trace_dir.mkdir(exist_ok=True)
        def tracer():
            seq = 0
            while True:
                try:
                    f = video.get(after_sequence=seq, timeout=2); seq = f.sequence
                except Exception:
                    continue
                if trace['on'] and len(trace['frames']) < 200:
                    trace['frames'].append((f.received_at, f.array()[1600:2000].copy()))
        threading.Thread(target=tracer, daemon=True).start()
    pending_file = a.run_dir / 'combo-pending.json'
    def hold(reason):
        (a.run_dir / 'COMBO_HOLD').write_text(reason+'\n')
        event('combo_safety_hold', reason=reason)
        raise SafetyHold(reason)
    def controller_input_guard():
        if (a.run_dir/'SUPERVISOR_HOLD.json').exists():
            raise SafetyHold('supervisor hold; navigation input refused')
    def verified_input_guard():
        controller_input_guard();focus.require()
    def enter_saved_game(entry_board=None):
        if not a.verified_reentry:
            return relaunch(serial, video, event, a.reset_mode, before_input=controller_input_guard)
        # read_settled holds input through rolling score/deferred clear effects.
        b,ps,before_score=direct_snapshot(lambda:capture_direct(serial),after=score_last_input[0]+2.5,reader=_score_reader,timeout=a.safety_observe_timeout)
        accepted=latest_accepted(a.run_dir/'trays.jsonl')
        if accepted and before_score is not None and score_rejection(accepted['score'],before_score,state['score']-accepted['modeled_score']):
            hold('score observation rejected before entry; no navigation input')
        wanted=expected if entry_board is None else entry_board
        if wanted is not None and b != wanted:
            hold('pre-entry board differs from last confirmed checkpoint')
        key=tray_key(ps)
        write_pending(pending_file,dict(kind='entry',board=b,pieces=key,state=state,score=before_score))
        relaunch(serial,video,event,'gear',allow_cold=False,before_input=verified_input_guard)
        b2,ps2,after_score=direct_snapshot(lambda:capture_direct(serial),after=time.monotonic()+2.5,reader=_score_reader,timeout=a.safety_observe_timeout)
        if (b2,tray_key(ps2))!=(b,key) or (before_score is not None and after_score is not None and after_score!=before_score):
            hold('warm entry changed board, remaining slots or settled score')
        event('verified_reentry',board=b,pieces=key,score=after_score,source='three_fresh_direct_captures')
        # Normalize only after real Ready and checks. Warm recovery flags persist.
        checkpoint_state(a.run_dir,b,after_reentry(state,'gear'),trays_total[0],moves,partial=True)
        pending_file.unlink()
    if safety and pending_file.exists():
        hold('unresolved pending transaction; audit before restart')
    if safety and a.live:
        try: b0,ps0,_=direct_snapshot(lambda:capture_direct(serial),timeout=8)
        except Exception as exc: hold('startup snapshot failed: '+str(exc))
        if expected is not None and b0 != expected:
            hold('startup board differs from checkpoint; refuse stale history')
    if a.live and a.relaunch_every and time.monotonic() - seg_start >= a.relaunch_every:
        # Stale or unknown reset time: reopen before dealing any new tray, since
        # the death latch may already be armed. The visible tray survives the save.
        try: enter_saved_game()
        except Exception as exc: hold('startup entry failed: '+str(exc))
        seg_start = time.monotonic(); reset_file.write_text(str(time.time()))
        if a.sync_reset_state:
            state = after_reentry(state, a.reset_mode)
            event('startup_reset_state', state=state)
    def late_grace(board_o, pieces_o, seen_o, mismatch_o, where):
        """--late-landing-grace: replace a stale partial read when fresh frames prove the
        whole plan landed (late, after a save freeze); otherwise return the read unchanged."""
        if not late_landing.eligible(a.late_landing_grace, a.live, prev, prev_uncertain, expected,
                                     mismatch_o, pieces_o):
            return board_o, pieces_o, seen_o, mismatch_o
        t_g = time.monotonic()
        old = tuple((p.slot, p.cells) for p in prev[3])
        try:
            got = late_landing.observe(video, expected, old, t_g, a.late_landing_grace, decode_board, grace_tray,
                                       (RecognitionError, ValueError), settle=max(SETTLE, .04))
        except Exception as exc:  # never worse than no grace: fall back to reconcile + re-entry
            event('late_landing_error', tray=trays, where=where, error=f'{type(exc).__name__}: {exc}'[:300])
            return board_o, pieces_o, seen_o, mismatch_o
        ms = round((time.monotonic() - t_g) * 1000)
        if got is None:
            event('late_landing_absent', tray=trays, where=where, wait_ms=ms, observed=board_o,
                  pieces=[p.slot for p in pieces_o], expected=expected)
            return board_o, pieces_o, seen_o, mismatch_o
        how = late_landing.stale_how(prev, pieces_o)
        event('late_landing', tray=trays, where=where, how=how, wait_ms=ms, stale_board=board_o,
              stale_pieces=[p.slot for p in pieces_o], board=got[0], pieces=[(p.slot, p.cells) for p in got[1]])
        print(f'tray {trays}: late landing absorbed after {ms} ms ({how}); no reconcile', flush=True)
        return got[0], got[1], got[2], False
    try:
        while trays < a.max_trays and time.monotonic() - t_start < a.max_seconds:
            if (a.run_dir / 'SUPERVISOR_HOLD.json').exists():
                event('supervisor_hold');break
            if (a.run_dir / 'STOP').exists():
                event('stop_file'); print('STOP file present', flush=True); break
            if (a.relaunch_every and prev is not None and time.monotonic() - seg_start >= a.relaunch_every
                    and (last_cleared or time.monotonic() - seg_start >= a.relaunch_every + a.reset_slip)):
                # Let the last placement settle (save is written per placement), then relaunch.
                board_chk, pieces_chk, seen_chk, mm = wait_tray(video, expected, timeout=8, min_pieces=1,
                                                         old_tray=tuple((p.slot, p.cells) for p in prev[3]))
                board_chk, pieces_chk, seen_chk, mm = late_grace(board_chk, pieces_chk, seen_chk, mm, 'periodic')
                if mm or (a.combo_guard2 and len(pieces_chk) < 3):
                    # A drag was dropped: reconcile and play on; relaunch at the next settled tray.
                    state, how = (reconcile_protected if a.combo_guard2 else reconcile)(e, prev, board_chk, pieces_chk)
                    combo_unverified = '; unverified combo ' in how
                    if risk: risk.mark('periodic reconcile')
                    if a.observe_score: score_monitor.invalidate()
                    event('reconcile', how=how, observed=board_chk, pieces=[p.slot for p in pieces_chk], state=state)
                    if safety: hold('periodic entry found an unconfirmed placement')
                    force_reset = True
                    expected = board_chk; prev = None
                    skip_wait = (board_chk, pieces_chk, seen_chk)
                    continue
                time.sleep(RESET_PAD[0])
                trace['on'] = False; trace['frames'] = []
                enter_saved_game()
                score_due[0] = True
                seg_start = time.monotonic(); reset_file.write_text(str(time.time()))
                if a.resume_combo == 'reset':
                    state = dict(state, combo=0)
                state = after_reentry(state, a.reset_mode) if a.sync_reset_state else dict(state, blanks=0, remaining_at_clear=0, remembered=0, pending=0, waiting=0, restored_guard=0)
                prev = None; relaunches += 1; last_exec_end = None
                print(f'relaunched #{relaunches} at {time.monotonic()-t_start:.0f}s', flush=True)
                # The resumed tray keeps its pieces; wait for the board splash to finish.
                # The resume splash draws the board progressively: demand a long stable
                # read before believing a mismatch, then adopt what the game shows.
                board, pieces, seen, mismatch = wait_tray(video, expected, timeout=25, min_pieces=1, resync_after=2.0,
                                                          known=tuple((p.slot, p.cells) for p in pieces_chk) if FAST_RESUME else None)
                if board != expected:
                    event('resume_mismatch', expected=expected, observed=board)
                    print(f'resume mismatch: adopting observed board', flush=True)
                    expected = board
                cur_slots = len(pieces); state = dict(state, slot=(3 - cur_slots) % 3)
                # The resumed screen shows a settled score: the cleanest live score sample.
                # Read it in the background so play resumes at once.
                def settled_ocr(im=video.get(timeout=2).array(), tray_no=trays, model_score=state['score']):
                    try:
                        v = ocr_score(im, None)
                        event('settled_score', ocr=v, tray=tray_no, modeled=model_score)
                        if v and model_score > 50000:
                            luck.append(v / model_score)
                        print(f'settled score after relaunch: {v}', flush=True)
                    except Exception as exc:
                        event('settled_score', ocr=None, error=type(exc).__name__)
                if not a.observe_score:
                    threading.Thread(target=settled_ocr, daemon=True).start()
                skip_wait = (board, pieces, seen)
            t0 = time.monotonic()
            if skip_wait:
                (board, pieces, seen), mismatch, skip_wait = skip_wait, False, None
            else:
                trust_fast = prev is not None and not prev_uncertain
                board, pieces, seen, mismatch = wait_tray(video, expected, timeout=8, min_pieces=1,
                                                          old_tray=tuple((p.slot, p.cells) for p in prev[3]) if trust_fast else None,
                                                          fresh_after=refused_refresh_after)
            if refused_refresh_after:
                event('refused_tray_reread', tray=trays, board=board,
                      pieces=[(p.slot, p.cells) for p in pieces], frame_at=seen)
                refused_refresh_after = 0.0
                if pending_undecided is not None:
                    key_u, board_u, pieces_u = pending_undecided
                    if board == board_u and tray_key(pieces) == pieces_u:
                        refused_moves.refused(key_u)
                        event('undecided_confirmed_refused', tray=trays,
                              identical_refusals=refused_moves.counts[key_u])
                    pending_undecided = None
            board, pieces, seen, mismatch = late_grace(board, pieces, seen, mismatch, 'tray')
            if risk and len(pieces) < 3:
                risk.mark('partial remaining tray')
            if risk and mismatch:
                risk.mark('resync')
            if (risk and risk.uncertain and prev is not None and prev_last_clear
                    and not prev_uncertain and not mismatch and len(pieces) == 3):
                # Never confirm/re-pick a refilled last slot. A read-only exact
                # fresh deal + board proof confirms the previous clearing drag.
                if confirm_prefix(video, board, pieces, last_exec_end + .12):
                    risk.clear('confirmed last clear / fresh deal')
            if safety and mismatch:
                hold('real board differs from confirmed history')
            if prev is not None and (mismatch or (a.combo_guard2 and (prev_uncertain or len(pieces) < 3))):
                state, how = (reconcile_protected if a.combo_guard2 else reconcile)(e, prev, board, pieces)
                combo_unverified = '; unverified combo ' in how
                if risk: risk.mark('reconcile')
                if a.observe_score: score_monitor.invalidate()
                event('reconcile', how=how, observed=board, pieces=[p.slot for p in pieces], state=state)
                print(f'tray {trays}: dropped input reconciled ({how})', flush=True)
                if how.startswith('no match') and nomatch_dumps[0] < 5:
                    nomatch_dumps[0] += 1
                    event('postmortem', dir=str(save_ring('nomatch')))
                mismatch = False
                force_reset = True
            elif len(pieces) < 3:
                state = dict(state, slot=3 - len(pieces))
            if (a.combo_guard2 and force_reset and a.live and not ending) or fault_reentry(force_reset, a.live, ending, state['combo'], a.combo_guard, a.reentry_any_combo):
                # After a dropped or misplaced drag the game's non-clear count is unknown;
                # a reset zeroes it (and keeps the combo), so model and game agree again.
                time.sleep(RESET_PAD[0])
                enter_saved_game(board)
                score_due[0] = True
                seg_start = time.monotonic(); reset_file.write_text(str(time.time()))
                event('reconcile_reset', tray=trays, combo=state['combo'], blanks=state['blanks'])
                state = after_reentry(state, a.reset_mode) if a.sync_reset_state else dict(state, blanks=0, remaining_at_clear=0, remembered=0, pending=0, waiting=0, restored_guard=0)
                relaunches += 1
                reset_board, reset_pieces = board, pieces
                board, pieces, seen, reset_mm = wait_tray(video, board, timeout=25, min_pieces=1, resync_after=2.0,
                                                   known=tuple((p.slot, p.cells) for p in pieces))
                if a.combo_guard2 and (reset_mm or board != reset_board or tray_key(pieces) != tray_key(reset_pieces)):
                    hold('fault re-entry did not preserve board and remaining slots')
                if combo_unverified:
                    hold('replay inferred a combo loss; re-entered, needs a real combo-label audit')
                state = dict(state, slot=(3 - len(pieces)) % 3)
                sample_settled()
            if a.observe_score and (force_reset or mismatch): score_monitor.invalidate()
            force_reset = False
            if a.observe_score and (score_due[0] or trays % a.score_every == 0):
                if mismatch or force_reset: score_monitor.invalidate()
                try:
                    sample = read_settled(video, _score_reader, score_last_input[0],
                                          timeout=a.safety_observe_timeout if safety else 7,
                                          save=score_dir / f'{time.time():.3f}.png',
                                          score_bounds=score_monitor.read_bounds(wide_extra_gain[0]) if a.wide_score_reader else None)
                    observed = score_monitor.observe(sample.score, trays_total[0], state['combo'], sample.combo,
                                                     independent=sample.source!='continuity')
                    observed.update(modeled_score=state['score'],combo_label=sample.combo, combo_label_disagrees=(sample.combo is not None and sample.combo != state['combo']), sequence=sample.sequence,
                                    frame_at=sample.received_at, read_seconds=sample.seconds,
                                    reads=sample.reads, regime=regime[0],score_source=sample.source,
                                    score_confidence=sample.confidence,score_evidence=sample.evidence)
                    event('score_observation', **observed)
                    if safety and observed.get('rejected'):
                        hold('score observation rejected: '+observed['rejected'])
                    if safety and observed.get('divergence'):
                        hold('native score increment diverged; audit before further input')
                    correction = observed.get('calibration')
                    if correction and a.calibrate_combo and correction['offset']:
                        before = dict(state)
                        state = recalibrate(state, correction['combo'])
                        event('combo_calibration', before=before, after=state, **correction)
                        # Write the controller checkpoint immediately, before the next gesture.
                        checkpoint_state(a.run_dir, board, state, trays_total[0], moves)
                        print(f"OBSERVED COMBO {before['combo']} -> {state['combo']} ratio={correction['ratio']:.6f}", flush=True)
                    if correction and correction['offset'] and not a.calibrate_combo:
                        # Observation-only mode must not pretend the hypothetical correction occurred.
                        score_monitor.ratio = None; score_monitor.ratio_bounds = None; score_monitor.windows = []
                    receipt = accepted_receipt(observed,score_monitor,trays_total[0],state['score'])
                    if receipt is not None:
                        checkpoint = score_checkpoint.with_suffix('.json.next')
                        checkpoint.write_text(json.dumps(receipt)); checkpoint.replace(score_checkpoint)
                        score_due[0] = False
                        wide_extra_gain[0] = 0
                    else:
                        # Keep the accepted anchor and accumulated awards. Legacy
                        # observation retries next tray; safety already held above.
                        score_due[0] = True
                except OCRError as exc:
                    score_monitor.invalidate()
                    event('score_observation_failure', tray=trays_total[0], error=str(exc))
                    print('SCORE OBSERVATION FAILED:', str(exc), flush=True)
                    # Runtime backend failure stops play; a genuinely unreadable score can retry.
                    from score_observation import UnsettledScore
                    # Ten-digit UI text can clip both edges. Missing score is
                    # unavailable corroboration, not ambiguous placement history.
                    if safety:score_due[0]=False
                    elif not isinstance(exc, UnsettledScore):raise
            # Supervisor handoff is acknowledged only at an exactly proved full tray.
            # Never terminate an in-flight drag or restart from optimistic move checkpoints.
            request_path = a.run_dir / 'restart-request.json'
            if request_path.exists() and len(pieces) == 3 and not mismatch and not ending:
                if confirm_prefix(video, board, pieces, (last_exec_end or t_start) + .12):
                    from app_restart import settled_handoff
                    checkpoint_state(a.run_dir, board, state, trays_total[0], moves)
                    cp = json.loads((a.run_dir/'state.json').read_text())
                    settled_handoff(a.run_dir, json.loads(request_path.read_text()), cp,
                                    json.loads(json.dumps(tray_key(pieces))))
                    event('restart_checkpoint', board=board, trays=trays_total[0])
                    break
            multiplier_origin = a.run_dir/'score-multiplier-origin.json'
            if a.score_multiplier_check and trays_total[0] == 0 and not multiplier_origin.exists():
                from app_restart import atomic
                try:
                    ob, op, oscore = direct_snapshot(lambda:capture_direct(serial),
                        after=time.monotonic()+2.5, reader=ScreenReader(wide_scores=True), timeout=12)
                    eligible = oscore == 0 and ob == board and tray_key(op) == tray_key(pieces)
                    atomic(multiplier_origin, dict(eligible=eligible, native_initial_score=oscore, time=time.time()))
                    event('score_multiplier_origin', eligible=eligible, native_initial_score=oscore)
                except Exception as exc:
                    atomic(multiplier_origin, dict(eligible=False, error=str(exc), time=time.time()))
            if (a.score_multiplier_check and score_multiplier_attempts < 3 and 10 <= trays_total[0] <= 100
                    and multiplier_origin.exists() and json.loads(multiplier_origin.read_text()).get('eligible')
                    and not (a.run_dir/'score-multiplier.json').exists() and len(pieces) == 3):
                score_multiplier_attempts += 1
                try:
                    sb, sp, native_score = direct_snapshot(lambda:capture_direct(serial),
                        after=time.monotonic()+2.5, reader=ScreenReader(wide_scores=True), timeout=12)
                    if sb == board and tray_key(sp) == tray_key(pieces) and native_score is not None and state['score'] > 0:
                        report = dict(native_score=native_score, modeled_score=state['score'],
                                      ratio=native_score/state['score'], trays=trays_total[0],
                                      time=time.time(), action='report_only')
                        from app_restart import atomic
                        atomic(a.run_dir/'score-multiplier.json', report)
                        event('score_multiplier', **report)
                except Exception as exc:
                    event('score_multiplier_unavailable', error=str(exc))
            t_tray = time.monotonic()
            if trace['on']:
                trace['on'] = False
                fr = trace['frames']; trace['frames'] = []
                mk = dict(trace['marks'], seen=seen, t_tray=t_tray, mismatch=bool(mismatch),
                          pieces=[[pc.slot, [list(c) for c in pc.cells]] for pc in pieces])
                def save_trace(fr=fr, mk=mk, n=trays):
                    np.savez_compressed(trace_dir / f'{n:05d}.npz', t=np.array([x[0] for x in fr]),
                                        frames=np.stack([x[1] for x in fr]), marks=json.dumps(mk))
                if fr:
                    threading.Thread(target=save_trace, daemon=True).start(); trace['saved'] += 1
            if mismatch:
                event('resync', expected=expected, observed=board, pieces=len(pieces))
                print(f'RESYNC tray {trays}: expected {expected} observed {board}', flush=True)
            ids = []
            for pc in pieces:
                sid = e.by_cells.get(tuple(sorted(pc.cells)))
                if sid is None:
                    raise RuntimeError(f'unknown tray shape {pc.cells}')
                ids.append(sid)
            if phase == 1 and w2 and time.monotonic() - t_start >= a.phase2_at:
                e.set_weights(w2); phase = 2; event('phase2')
            if a.hard_weights and len(ids) == 3 and not (a.sticky_regime and regime[0] == 'hard'):
                # Dealer regime: after the game passes its previous best the dealer stops
                # offering multi-line pieces and deals smaller ones (games 18 and 25).
                deals.append(deal_stats(e, board, ids))
                if len(deals) >= 100:
                    recent = deals[-100:]
                    c3 = sum(b >= 3 for _, b in recent) / 100; cells = sum(c for c, _ in recent) / 100
                    want = next_regime(regime[0], c3, cells, trays_total[0], a.sticky_regime)
                    if want != regime[0]:
                        regime[0] = want
                        failed = apply_regime(e, a, want, event, tolerant=a.sticky_regime)
                        if a.sticky_regime and want == 'hard':
                            try:
                                save_sticky_regime(a.run_dir, source='detector', three_line=c3, tray_cells=cells)
                            except OSError as exc:
                                event('regime_save_error', error=str(exc)[:300])
                        event('regime', regime=want, three_line=c3, tray_cells=cells,
                              **({'sticky': True, 'failed': failed} if a.sticky_regime else {}))
                        print(f'dealer regime -> {want} (3-line deals {c3:.0%}, tray cells {cells:.1f})', flush=True)
            agree = [(x, y) for i, x in enumerate(luck) for y in luck[i + 1:] if abs(x / y - 1) < .03]
            if (a.luck_min and not ending and trays_total[0] < a.luck_trays and agree
                    and (agree[-1][0] + agree[-1][1]) / 2 < a.luck_min):
                # Low per-game score multiplier (fixed per game):
                # end this game early; the supervisor starts a fresh one.
                ending = True; (a.run_dir / 'END_GAME').write_text(f'{agree[-1][0]:.3f} {agree[-1][1]:.3f}')
                event('end_game', luck=list(agree[-1]), threshold=a.luck_min)
                print(f'ending game: score multiplier {agree[-1][1]:.3f} < {a.luck_min}', flush=True)
            ending = ending or (a.run_dir / 'END_GAME').exists()
            hl_note = None
            if ending:
                plan = end_plan(e, board, ids); value = 0.0; speculated = False
            else:
                (plan, value), speculated = take_plan(board, pieces, ids)
                if a.hard_lookahead and regime[0] == 'hard' and len(ids) == 3:
                    hl_note = bbpy.hl_last()
            if len(plan) < len(ids):
                # No complete sequence: play the largest placeable subset (reaches Game Over).
                import itertools
                for r in range(len(ids) - 1, 0, -1):
                    for sub in itertools.combinations(range(len(ids)), r):
                        sp, _ = e.choose(board, state, [ids[i] for i in sub], K=1, M=0)
                        if len(sp) == r:
                            plan = [(sub[i], x, y) for i, x, y in sp]; break
                    if len(plan) == r:
                        break
            dup_note = None
            if dup_geo is not None and not ending and len(plan) == len(ids) == 3:
                # Repeat-tray middle swap (games 35/39): avoid leaving the dealt board unchanged when the
                # game's random middle replacement could make the repeated tray unsolvable.
                key = 'hard' if regime[0] == 'hard' else 'phase2' if phase == 2 else 'normal'
                try:
                    dup = duptrap.check(e, dup_geo, board, state, ids, [tuple(m) for m in plan], dup_params[key],
                                        value=value)
                except Exception as exc:
                    dup = None
                    event('duptrap_error', tray=trays, board=board, ids=ids, error=f'{type(exc).__name__}: {exc}'[:300])
                if dup is not None:
                    plan = dup.pop('plan'); dup_note = dup['hazard']
                    event('duptrap_avoid', tray=trays, board=board, ids=ids, regime=key, **dup)
                    print(f"Tray {trays}: repeat-swap hazard {dup['hazard']:.3f} on an unchanged board; "
                          f"{'kept the plan (no alternative)' if dup['kept'] else 'playing an alternative'}", flush=True)
            drop_safe = None
            if len(plan) == len(pieces) == 3:
                plan, drop_safe = robust_order(e, board, state, [tuple(m) for m in plan], pieces)
            t_plan = time.monotonic()
            if len(plan) < len(pieces) and not ending:
                event('postmortem', dir=str(save_ring('noplan')))
                event('no_full_plan', board=board, ids=ids, placeable=len(plan))
                print(f'Tray {trays}: only {len(plan)} placeable; playing them and stopping', flush=True)
            rec = {'tray': trays, 'elapsed': round(time.monotonic() - t_start, 3), 'board': board, 'ids': ids,
                   'plan': plan, 'state_before': state, 'phase': phase, 'drop_safe': drop_safe,
                   'wait_ms': round((t_tray - t0) * 1000), 'plan_ms': round((t_plan - t_tray) * 1000)}
            if dup_note is not None:
                rec['duptrap_hazard'] = dup_note
            if hl_note is not None:
                rec['hl'] = hl_note
            if not a.live:
                event('dry_tray', **rec); print(json.dumps(rec), flush=True); break
            # A perfect clear (empty board) can lock touch for 0.7-3 s (skin change / effects).
            wait = seen + a.first_delay + (a.perfect_wait if board == 0 and trays else 0) - time.monotonic()
            rec['seen_after_exec_ms'] = round((seen - last_exec_end) * 1000) if last_exec_end else None
            rec['accept_after_seen_ms'] = round((t_tray - seen) * 1000)
            if EARLY_TRAY:
                rec['tray_confirm'] = TRAY_CONFIRM[0] or 'other'
            if wait > 0:
                time.sleep(wait)
            if a.slow_file:
                # Experiment switch: RUN_DIR/SLOW (seconds) sets a minimum time per tray.
                slow_s = slow_seconds(a.run_dir)
                if slow_s != slow[0]:
                    event('slow', on=slow_s is not None, seconds=slow_s, tray=trays)
                    print(f'SLOW {"on: %.1f s per tray" % slow_s if slow_s is not None else "off"}', flush=True)
                    slow[0] = slow_s
                pause = slow_wait(slow_s, slow[1], time.monotonic())
                if pause:
                    time.sleep(pause); rec['slow_wait_ms'] = round(pause * 1000)
                slow[1] = time.monotonic()
            rec['first_drag_after_seen_ms'] = round((time.monotonic() - seen) * 1000)
            precise_previous_end = [last_exec_end]
            drags = []
            cadence_wait_ms = 0.0
            cadences = []
            misplaced = False
            risky = risky_moves(e, board, state, plan, pieces) if len(plan) > 1 else set()
            STRICT_BOARD[0] = bool(a.careful_hard and regime[0] == 'hard')
            careful = (bool(a.careful_fill) and bin(board).count('1') >= a.careful_fill) or \
                (a.careful_hard and regime[0] == 'hard')  # round 18: slips cause most hostile deaths
            if a.confirm_all or careful:
                # Confirm every drag but the last before sending the next: a drop is
                # re-sent instead of stranding pieces (double drops ended games 2 and 3).
                risky = set(range(len(plan) - 1))
            if trace['saved'] < a.trace_deal and trays % 2 == 0 and not trace['on']:
                trace['frames'] = []; trace['marks'] = {'tray': trays, 'downs': []}; trace['on'] = True
            if a.verify_clears:
                vb, vs = board, dict(state)
                for vk, (vi, vx, vy) in enumerate(plan[:-1]):
                    vm = mask_of(pieces[vi].cells, vx, vy)
                    nb, vs = e.step(vb, vs, vm, len(pieces[vi].cells))
                    if nb != vb | vm:
                        risky.add(vk)
                    vb = nb
            CLEARING[0] = 0; BIG_CLEAR_HOLD[0] = 0.0
            replay_board, replay_state = board, dict(state)
            replay_slots = {p.slot for p in pieces}
            attempted_plan = []
            budget = ComboBudget(state)
            last_move_clear = False
            for k, (idx, x, y) in enumerate(plan):
                pc = pieces[idx]
                refused_key = refused_moves.key(board, pc, x, y) if a.refresh_refused_tray else None
                if refused_key is not None:
                    try:
                        refused_moves.check(refused_key)
                    except SafetyHold as exc:
                        hold(str(exc))
                focus.require()
                coords = touch_coords(pc, x, y, a.touch)
                crowd_g = crowded(board, a.crowd_reentry_fill) and not ending
                m_g = mask_of(pc.cells, x, y)
                clears_g = e.step(board, dict(state), m_g, len(pc.cells))[0] != board | m_g
                needs_prefix = a.combo_guard2 and budget.needs_proof()
                if needs_prefix and not risk.strict(board):
                    needs_prefix = prefix_can_break(e, replay_board, replay_state, attempted_plan, pieces, (idx, x, y))
                if needs_prefix:
                    # Any unproved gesture could have been a non-clearing
                    # misplacement. Prove the whole prefix before a possible
                    # third blank, even when the NEXT move intends to clear.
                    used = {pieces[i].slot for i, _, _ in plan[:k]}
                    remaining = [p for p in pieces if p.slot not in used]
                    proof = confirm_prefix(video, board, remaining, precise_previous_end[0] + .12)
                    event('combo_prefix_proof', tray=trays, move=k, proved=proof, blank_upper=budget.upper)
                    if not proof:
                        risk.mark('unconfirmed prefix')
                        misplaced = True
                        break
                    budget.proved(state)
                if (a.combo_guard2 and not ending) or a.guard_any_placement or (a.combo_guard and state['combo'] >= a.combo_guard and not ending) or crowd_g:
                    # Round 12: the combo breaks on the (3+R)th consecutive non-clearing
                    # placement; Settings -> Home -> Classic keeps C and zeroes that debt
                    # and R. Reset first instead of placing a planned break.
                    needs_guard = guard_required(state) if a.guard_any_placement else (not clears_g and state['blanks'] + 1 >= 3 + state.get('remaining_at_clear', 0))
                    if a.combo_guard2:
                        needs_guard = combo_guard2_required(state, clears_g, risk.strict(board))
                    crowd_why = crowd_g and not needs_guard and crowd_reentry_needed(board, state, clears_g, a.crowd_reentry_fill)
                    needs_guard = needs_guard or crowd_why
                    if needs_guard:
                        settled_g = None; until_g = time.monotonic() + 1.5; seq_g = 0
                        while time.monotonic() < until_g:
                            try:
                                fr_g = video.get(after_sequence=seq_g, timeout=.5); seq_g = fr_g.sequence
                                if board_only(fr_g.array(), board) == board:
                                    settled_g = True; break
                            except (RecognitionError, TimeoutError):
                                continue
                        if settled_g:
                            used_g = {pieces[i].slot for i, _, _ in plan[:k]}
                            remaining_g = tuple(sorted(((p.slot, p.cells) for p in pieces if p.slot not in used_g), key=lambda t: t[0]))
                            time.sleep(RESET_PAD[0])
                            enter_saved_game(board)
                            score_due[0] = True
                            seg_start = time.monotonic(); reset_file.write_text(str(time.time()))
                            event('combo_guard_reset', tray=trays, move=k, combo=state['combo'], blanks=state['blanks'],
                                  r=state.get('remaining_at_clear', 0),
                                  **({'reason': 'crowd', 'fill': bin(board).count('1')} if crowd_why else {}))
                            state = after_reentry(state, a.reset_mode) if a.sync_reset_state else dict(state, blanks=0, remaining_at_clear=0, remembered=0, pending=0, waiting=0, restored_guard=0)
                            relaunches += 1
                            # Home and Classic were observed in order. Reuse the
                            # established slot-proved resume through board redraw;
                            # the budget still blocks a third unproved placement.
                            gb,gps,_,gmm=wait_tray(video, board, timeout=25, min_pieces=1, resync_after=2.0, known=remaining_g)
                            if (safety or a.combo_guard2) and (gmm or gb!=board or tray_key(gps)!=tuple((slot,tuple(sorted(cells))) for slot,cells in remaining_g)):
                                hold('guard re-entry did not preserve exact remaining plan')
                            if a.combo_guard2:
                                replay_board, replay_state = board, dict(state)
                                replay_slots = {p.slot for p in gps}
                                attempted_plan = []
                                budget.proved(state)
                            last_down[0] = 0.0
                            sample_settled()
                        else:
                            event('combo_guard_skipped', tray=trays, move=k)
                            if a.guard_any_placement or a.combo_guard2: hold('guard boundary not settled; input refused')
                precise = precise_enabled(a.precise_crowded, regime[0], board, a.precise_fill, a.precise_all_regimes)
                precheck = None
                if precise:
                    used_slots = {pieces[pi].slot for pi, _, _ in plan[:k]}
                    remaining_pieces = [p for p in pieces if p.slot not in used_slots]
                    def precise_scene(im):
                        try:
                            return decode_board(im), decode_pieces_bounds(im)
                        except RecognitionError as exc:
                            raise ValueError(str(exc)) from exc
                    precheck = precise_preflight(video, precise_scene, board, remaining_pieces, pc, x, y,
                                                  after=precise_previous_end[0] + .12 if precise_previous_end[0] else 0)
                    proof_pc = precheck.pop('piece', None)
                    rejected_frame = precheck.pop('frame', None)
                    if rejected_frame is not None:
                        image_path = a.run_dir / ('r29-preflight-' + str(round(time.time(), 3)) + '.png')
                        rejected_frame.image().save(image_path)
                        precheck['image'] = str(image_path)
                    event('precise_preflight', tray=trays, move=k, fill=board.bit_count(), regime=regime[0], **precheck)
                    if not precheck['ok']:
                        misplaced = True
                        if a.observe_score: score_monitor.invalidate()
                        break  # no input/model advance; existing real-board reconciliation replans
                    coords = touch_coords(proof_pc, x, y, a.touch)
                    focus.require()
                def send():
                    nonlocal cadence_wait_ms
                    if (a.run_dir/'SUPERVISOR_HOLD.json').exists():
                        raise SafetyHold('supervisor hold before DOWN')
                    if a.require_drag_proof:focus.require()
                    # Game gate (rules-07): a DOWN <170 ms after the previous accepted DOWN
                    # is rejected. Keep >= a.cadence between DOWNs, whatever the input path.
                    cadence = ramp_cadence(ramp, trays_total[0], a.cadence)
                    if adaptive is not None:
                        cadence = adaptive.decision(cadence, tray=trays_total[0], move=k)
                    cadences.append(cadence)
                    wait_down = last_down[0] + cadence - time.monotonic()
                    if wait_down > 0:
                        cadence_sleep_started = time.monotonic()
                        time.sleep(wait_down)
                        cadence_wait_ms += (time.monotonic()-cadence_sleep_started)*1000
                    if (a.run_dir/'SUPERVISOR_HOLD.json').exists():
                        raise SafetyHold('supervisor hold after cadence sleep')
                    t_d = time.monotonic()
                    # last_down can be reset by menu/perfect waits; retain a separate
                    # clock for telemetry of actual controller requests.
                    down_spacing_ms = round((t_d - last_request[0]) * 1000, 3) if last_request[0] is not None else None
                    last_request[0] = t_d
                    last_down[0] = t_d
                    helper_result = None
                    dur = a.drag_ms
                    if careful:
                        # Crowded board: one dropped drag can end the game (game 25).
                        dur = a.careful_drag_ms
                    elif a.drag_early_ms and k < len(plan) - 1:
                        # Not the tray's last drag: the 175 ms touch spacing hides its
                        # length, so use the slow, accurate drag (0 drops at 90 ms).
                        dur = a.drag_early_ms
                    elif a.crowd_drag_ms and bin(board).count('1') >= a.crowd_fill:
                        # Crowded board: a misplaced last drag can end the game.
                        dur = a.crowd_drag_ms
                    elif a.drag_min_ms:
                        # Dynamic drags: a short move needs less time than a long one.
                        dist = ((coords[2] - coords[0]) ** 2 + (coords[3] - coords[1]) ** 2) ** .5
                        dur = int(max(a.drag_min_ms, min(a.drag_ms, dist / a.drag_px_per_ms)))
                    dur = drag_duration(precise, dur)
                    dur = crowded_drag_duration(dur, board, a.precise_fill, a.per_placement_crowd_min_ms)
                    if trace['on']:
                        trace['marks']['downs'].append(t_d)
                    if helper:
                        helper_result = helper.drag(*coords, dur, a.hold_ms, endpoint_hold(precise, a.end_hold_ms), a.sync_moves)
                    else:
                        pshell.run('input swipe ' + ' '.join(map(str, coords)) + f' {dur}')
                    precise_previous_end[0] = time.monotonic()
                    return {'duration_ms': dur, 'round_trip_ms': (time.monotonic() - t_d) * 1000,
                            'down_request_mono': t_d, 'down_spacing_ms': down_spacing_ms,
                            'helper_elapsed_ms': helper_result['duration_ms'] if isinstance(helper_result, dict) else None}
                if True:
                    before_pieces=[pieces[pi] for pi,_,_ in plan[k:]]
                    # If the plan is only a subset, unplaced slots still exist.
                    used_slots={pieces[pi].slot for pi,_,_ in plan[:k]}
                    before_pieces=[p for p in pieces if p.slot not in used_slots]
                    if a.require_drag_proof:
                        actual_board,actual_pieces,_=direct_snapshot(lambda:capture_direct(serial),timeout=8)
                        if actual_board!=board or tray_key(actual_pieces)!=tray_key(before_pieces):
                            hold('fresh pre-drag board or slots differ; no gesture sent')
                        write_pending(pending_file,dict(kind='drag',board=board,state=state,
                            pieces=tray_key(before_pieces),move=[pc.slot,x,y],trays=trays_total[0],moves=moves,attempts=1))
                    confirm_k = drag_confirmation(k, risky, board, a.crowd_confirm_fill, len(plan) - 1)
                    if risk and risk.uncertain and clears_g and k != len(plan) - 1:
                        confirm_k = True
                    if risk:
                        event('combo_policy', tray=trays, move=k, strict=risk.strict(board),
                              reason='uncertainty' if risk.uncertain else 'perfect_clear' if board == 0 else 'normal',
                              blanks=state['blanks'], r=state.get('remaining_at_clear', 0),
                              clears=clears_g)
                    attempted_plan.append((idx, x, y))
                    r = send()
                    budget.sent()
                    if a.require_drag_proof:
                        pred_board=e.step(board,dict(state),mask_of(pc.cells,x,y),len(pc.cells))[0]
                        # Receipt timestamps do not establish capture freshness. A
                        # stale unchanged stream can hide a committed placement;
                        # re-picking an empty slot could consume a neighbor.
                        filled=board|mask_of(pc.cells,x,y)
                        row_masks=[255<<(8*q) for q in range(8)]
                        col_masks=[sum(1<<(8*q+j) for q in range(8)) for j in range(8)]
                        lines=sum(filled&m==m for m in row_masks+col_masks)
                        landed=prove_drag(lambda:capture_direct(serial),pc,board,pred_board,before_pieces,last_down[0],expected_lines=lines)
                        if landed is not True:
                            hold('drag not proved landed; no next input or modeled advance')
                        r['confirmed']=True;r['confirmation_source']='three_fresh_direct_captures'
                    elif confirm_k or a.refresh_refused_tray:
                        # Dropping this drag would strand the piece: confirm, re-send if it bounced.
                        pred_board = e.step(board, dict(state), mask_of(pc.cells, x, y), len(pc.cells))[0]
                        if a.refresh_refused_tray:
                            landed = drag_landed(video, pc, pred_board, board_before=board)
                        else:
                            for retry in range(2):
                                landed = drag_landed(video, pc, pred_board, board_before=board if (a.safe_drag_confirm or precise or a.combo_guard2) else None)
                                if landed is not False:
                                    break
                                if risk:
                                    risk.mark('dropped drag')
                                    break  # re-read/re-enter before another gesture, never retry inline
                                event('drag_retry', tray=trays, move=k, retry=retry + 1)
                                time.sleep(.2); focus.require()
                                send()
                        if a.combo_guard2 and landed is not True:
                            # Clear/deal effects or a save freeze can outlast
                            # the short per-drag observation window. Prove the
                            # ENTIRE prefix before falling into fault recovery.
                            # This bounded wait sends no gesture or retry.
                            # Never probe an exhausted tray: its slots refill.
                            remaining_proof = [p for p in before_pieces if p.slot != pc.slot]
                            if remaining_proof:
                                prefix_board, _ = replay_prefix(e, replay_board, replay_state,
                                                               attempted_plan, pieces)
                                proof_start = time.monotonic()
                                prefix_proved = confirm_prefix(video, prefix_board, remaining_proof,
                                                               precise_previous_end[0] + .12, timeout=2.5)
                                event('combo_drag_settled', tray=trays, move=k, immediate=landed,
                                      proved=prefix_proved,
                                      wait_ms=round((time.monotonic() - proof_start) * 1000))
                                if prefix_proved:
                                    landed = True
                                    r['prefix_confirmed'] = True
                        r['confirmed'] = landed
                        if a.combo_guard2 and landed is not True:
                            risk.mark('unconfirmed drag')
                            # No optimistic clear and no later gesture. Read the
                            # real prefix, reconcile, and re-enter in the outer loop.
                            event('combo_drag_unconfirmed', tray=trays, move=k, landed=landed)
                            drags.append({'coords': coords, 'confirmed': landed, 'misplaced': True})
                            misplaced = True
                            break
                        if landed is False and a.refresh_refused_tray:
                            refused_moves.refused(refused_key)
                            refused_refresh_after = time.monotonic()
                            event('drag_refused_reread', tray=trays, move=k,
                                  identical_refusals=refused_moves.counts[refused_key])
                            drags.append({'coords': coords, 'confirmed': False, 'bounced': True})
                            misplaced = True
                            break
                        if landed is False and (a.safe_drag_confirm or precise):
                            event('drag_bounce_exhausted', tray=trays, move=k)
                            drags.append({'coords': coords, 'confirmed': False, 'bounced': True})
                            misplaced = True
                            break  # keep the actual pre-drag board/state; replan the remaining tray
                        if landed is None:
                            if a.refresh_refused_tray:
                                refused_refresh_after = time.monotonic()
                                event('drag_undecided_reread', tray=trays, move=k)
                                pending_undecided = (refused_key, board, tray_key(before_pieces))
                                misplaced = True
                            else:
                                # Undecided: the piece may have snapped to another legal cell.
                                # Read the real board; if it differs, stop and replan from it.
                                obs = None; until = time.monotonic() + 1.0; seqv = 0
                                while time.monotonic() < until:
                                    try:
                                        fr = video.get(after_sequence=seqv, timeout=.5); seqv = fr.sequence
                                        obs = board_only(fr.array(), pred_board); break
                                    except (RecognitionError, TimeoutError):
                                        continue
                                if obs is not None and obs != pred_board:
                                    event('misplaced', tray=trays, move=k, expected=pred_board, observed=obs)
                                    print(f'tray {trays}: drag {k} landed off-plan; replanning', flush=True)
                                    misplaced = True
                m = mask_of(pc.cells, x, y)
                filled = board | m
                move_score_before = state['score']
                board, state = e.step(board, state, m, len(pc.cells))
                cleared = board != filled
                last_move_clear = cleared
                if risk and r.get('confirmed') is True:
                    if r.get('prefix_confirmed'):
                        budget.proved(state)
                        if cleared:
                            risk.clear('confirmed clearing prefix')
                    elif budget.confirmed(state) and cleared:
                        risk.clear('confirmed clearing drag')
                if a.observe_score:
                    gone = filled & ~board
                    rows = [255 << (8*r) for r in range(8)]
                    cols = [0x0101010101010101 << c for c in range(8)]
                    lines = sum((gone & line) == line for line in rows + cols)
                    score_monitor.record(len(pc.cells), lines, board == 0, state['combo'],
                                         state['score'] - move_score_before,
                                         state['round'] - int(state['slot'] == 0))
                    if misplaced or r.get('confirmed', True) is not True: score_monitor.invalidate()
                    score_last_input[0] = time.monotonic()
                moves += 1
                if a.refresh_refused_tray and r.get('confirmed', True) is True:
                    refused_moves.landed()
                if a.checkpoint_moves:
                    checkpoint_state(a.run_dir, board, state, trays_total[0], moves, partial=True)
                if a.require_drag_proof:
                    pending_file.unlink()
                cleared = board != filled
                CLEARING[0] |= filled & ~board
                gone_n = filled & ~board
                n_lines = sum(1 for r in range(8) if (gone_n >> (8 * r)) & 255 == 255) + \
                    sum(1 for c in range(8) if all((gone_n >> (8 * r + c)) & 1 for r in range(8)))
                if n_lines >= 3:
                    BIG_CLEAR_HOLD[0] = 3.5
                    if k < len(plan) - 1 and a.big_clear_gap:
                        # A 3+ line clear plays a long effect; a drag during it lands
                        # off target (bb16's 5-6 line clears: ~6% misplaced trays).
                        time.sleep(a.big_clear_gap); last_down[0] = time.monotonic()
                if misplaced:
                    drags.append({'coords': coords, 'misplaced': True})
                    break
                drags.append({'coords': coords, 'helper_ms': r['duration_ms'], 'rt_ms': round(r['round_trip_ms']),
                              'helper_elapsed_ms': r.get('helper_elapsed_ms'),
                              'down_request_mono': r.get('down_request_mono'), 'down_spacing_ms': r.get('down_spacing_ms'),
                              **({'precise': True, 'preflight_ms': precheck['elapsed_ms'], 'end_hold_ms': endpoint_hold(True, a.end_hold_ms)} if precise else {}),
                              **({'confirmed': r['confirmed']} if 'confirmed' in r else {})})
                if k < len(plan) - 1 and board == 0:
                    # Perfect clear mid-tray: the game plays a full-screen effect (and may
                    # change skin or show an overlay). A touch now can land on it (an ad
                    # opened this way in game 26). Wait until the empty board reads again.
                    time.sleep(a.perfect_wait)
                    until_pc = time.monotonic() + 4.0; seq_pc = 0
                    while time.monotonic() < until_pc:
                        try:
                            fr_pc = video.get(after_sequence=seq_pc, timeout=.5); seq_pc = fr_pc.sequence
                            if board_only(fr_pc.array(), 0) == 0:
                                break
                        except (RecognitionError, TimeoutError):
                            continue
                    focus.require(); last_down[0] = time.monotonic()
                    event('perfect_pause', tray=trays, move=k)
                if k < len(plan) - 1:
                    time.sleep(a.clear_gap if cleared else a.gap)
            last_exec_end = time.monotonic()
            if trace['on']:
                trace['marks']['exec_end'] = last_exec_end
            prev_uncertain = misplaced or any(d.get('confirmed', True) is None for d in drags)
            if risk and prev_uncertain:
                risk.mark('partial or unconfirmed landing')
                # The missed/unknown gesture may itself have landed as a blank.
                # Carry a conservative debt in the durable checkpoint. No next
                # placement is permitted until reconciliation and Ready reset it.
                worst = max(state['blanks'], budget.upper)
                event('combo_debt_uncertain', tray=trays, modeled_blanks=state['blanks'], worst_blanks=worst)
                state = dict(state, blanks=worst, remaining_at_clear=0)
            prev_last_clear = last_move_clear and not prev_uncertain
            prev = (replay_board, replay_state, attempted_plan, pieces, replay_slots) if a.combo_guard2 else (rec['board'], rec['state_before'], plan, pieces)
            last_cleared = state['blanks'] < len(plan)
            expected = board
            rec.update(predicted_board=board, state_after=state, drags=drags,
                       exec_ms=round((time.monotonic() - t_plan) * 1000))
            rec['cadence_wait_ms'] = round(cadence_wait_ms, 3)
            rec['cadence_seconds'] = cadences[-1] if cadences else ramp_cadence(ramp,trays_total[0],a.cadence)
            if adaptive is not None:rec['cadences_seconds'] = cadences
            event('tray', **rec)
            if a.checkpoint_moves:
                checkpoint_state(a.run_dir, board, state, trays_total[0] + 1, moves)
            else:
                (a.run_dir / 'state.json').write_text(json.dumps({'board': board, 'state': state, 'trays': trays_total[0] + 1, 'moves': moves}))
            trays += 1; trays_total[0] += 1
            if not a.observe_score and a.ocr_every and trays % a.ocr_every == 0:
                def sample(ev_state=dict(state), tray_no=trays):
                    time.sleep(1.6)
                    try:
                        v = ocr_score(video.get(timeout=2).array(), ocr_last[0])
                    except Exception as exc:
                        event('score_ocr_failure', tray=tray_no, error=f'{type(exc).__name__}: {exc}')
                        v = None
                    if v:
                        ocr_last[0] = v; ocr_last[1] = 0
                    else:
                        ocr_last[1] += 1
                        if ocr_last[1] >= 4:  # anchor may be a misread; drop it
                            ocr_last[0] = None; ocr_last[1] = 0
                    event('score_ocr', tray=tray_no, ocr=v, modeled=ev_state['score'], combo=ev_state['combo'])
                threading.Thread(target=sample, daemon=True).start()
            if trays % 10 == 0:
                print(f'tray {trays} moves {moves} t={time.monotonic()-t_start:.0f}s score~{state["score"]} combo {state["combo"]} '
                      f'wait {rec["wait_ms"]}ms plan {rec["plan_ms"]}ms', flush=True)
            if len(plan) < len(pieces) and not ending:
                break
            if ending and not plan:
                time.sleep(1.0)  # nothing fits: Game Over is coming; let the supervisor see it
                break
    except Exception as exc:
        if risk:
            risk.mark('controller halt: ' + type(exc).__name__)
        if safety:
            (a.run_dir / 'COMBO_HOLD').write_text(f'{type(exc).__name__}: {exc}\n')
            event('combo_safety_hold',reason=f'{type(exc).__name__}: {exc}')
        event('halt', reason=f'{type(exc).__name__}: {exc}'[:500], trays=trays, moves=moves)
        try:
            event('postmortem', dir=str(save_ring('halt')))
        except Exception:
            pass
        print('HALT:', type(exc).__name__, str(exc)[:300], flush=True)
        import traceback; traceback.print_exc()
    finally:
        if adaptive is not None:adaptive.close()
        try:
            f = video.get(timeout=2)
            f.image().save(a.run_dir / f'end-{int(time.time())}.png')
        except Exception:
            pass
        if helper:
            helper.close()
        if pshell:
            pshell.close()
        video.close(); focus.stop.set()
        event('end', trays=trays, moves=moves, seconds=round(time.monotonic() - t_start, 1), state=state)
        print(f'END trays {trays} moves {moves} {time.monotonic()-t_start:.0f}s modeled score {state["score"]}', flush=True)


if __name__ == '__main__':
    main()
