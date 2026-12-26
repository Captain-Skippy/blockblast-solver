"""Late-landing grace for a tray read that shows only part of the plan (--late-landing-grace).

Game 40 (2026-10-19): every SafetyHold 'fault re-entry did not
preserve board and remaining slots' was a drag sent during the game's per-placement save
freeze (classFiveRoundData -> SQLite on the GL thread, p95 ~0.5-0.6 s, max ~0.73 s). The
frozen screen read as a settled partial tray, the controller reconciled and re-entered, and
meanwhile the queued drag landed exactly as planned and the game dealt a fresh tray.

Before reconciling, wait a bounded time for fresh frames that prove the WHOLE plan landed:
two consecutive fresh frames (>= settle apart) whose strict board read equals the model board
after every planned move AND whose tray is a full, identical, freshly dealt 3-piece tray that
differs from the tray the plan was made for. The game deals only after all placements, and the
exact model board cannot be reached with a piece missing, so this is the same proof every normal
tray accepts, with a stricter board read. Anything else (timeout, other boards, unreadable
frames, a partial plan, an uncertain previous tray) returns None: the caller reconciles and
re-enters exactly as before. It never guesses a combo; the model state after the full plan is
the state the controller already holds.
"""
import time

MAX_GRACE = 3.0


def validate(seconds):
    if not 0 <= seconds <= MAX_GRACE:
        raise ValueError(f'--late-landing-grace must be within 0..{MAX_GRACE} s')
    return seconds


def full_plan_sent(prev):
    """Every slot the tray started with was the target of a sent drag."""
    if prev is None:
        return False
    plan, tray = prev[2], prev[3]
    initial = set(prev[4]) if len(prev) > 4 else {p.slot for p in tray}
    try:
        used = [tray[idx].slot for idx, _x, _y in plan]
    except (IndexError, TypeError, ValueError):
        return False
    return bool(initial) and len(used) == len(initial) and set(used) == initial


def eligible(enabled, live, prev, prev_uncertain, expected, mismatch, pieces):
    """Only a fully sent, certain tray whose read shows a missing landing."""
    return bool(enabled and live and prev is not None and not prev_uncertain and expected is not None
                and (mismatch or len(pieces) < 3) and full_plan_sent(prev))


def stale_how(prev, pieces):
    """'k/n landed' for the stale read (adaptive cadence treats it as a drop: the drag WAS late)."""
    initial = set(prev[4]) if len(prev) > 4 else {p.slot for p in prev[3]}
    remaining = {p.slot for p in pieces} & initial if len(pieces) < 3 else initial
    return f'{len(initial) - len(remaining)}/{len(initial)} landed late'


def observe(video, expected, old_tray, after, grace, read_board, read_tray, errors,
            settle=0.04, clock=time.monotonic):
    """Return (board, pieces, first_seen) or None after `grace` seconds.

    Frames received before `after` are ignored. read_board must be a strict decoder (no
    model-guided fallback); read_tray returns the decoded tray pieces (slot, cells)."""
    if grace <= 0 or expected is None or old_tray is None:
        return None
    deadline = clock() + grace
    seq, prev = 0, None
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            return None
        try:
            frame = video.get(after_sequence=seq, after_time=after, timeout=min(.5, remaining))
        except TimeoutError:
            continue
        seq = frame.sequence
        if frame.received_at < after:
            continue
        try:
            im = frame.array()
            board = read_board(im)
            if board != expected:
                prev = None
                continue
            pieces = read_tray(im)
        except errors:
            prev = None
            continue
        ident = tuple((p.slot, p.cells) for p in pieces)
        if len(pieces) != 3 or ident == old_tray:
            prev = None
            continue
        if prev is not None and prev[0] == ident and frame.received_at - prev[1] >= settle:
            return board, pieces, prev[1]
        if prev is None or prev[0] != ident:
            prev = (ident, frame.received_at)
