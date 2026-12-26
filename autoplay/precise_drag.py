"""Round29: opt-in crowded hostile preflight and endpoint dwell.

No input or capture imports. Stream delivery time is a freshness margin, never
hardware capture proof. A preflight rejects ambiguous reads without filling
cells from the expected model. Endpoint repeats are provided by input2.dex.
"""
import time


def enabled(flag, regime, board, threshold=26, all_regimes=False):
    return bool(flag and (regime == 'hard' or all_regimes) and board.bit_count() >= threshold)


def target_mask(cells, x, y):
    if not cells or any(not (0 <= x+cx < 8 and 0 <= y+cy < 8) for cx, cy in cells):
        raise ValueError('target outside board')
    return sum(1 << (8*(y+cy)+x+cx) for cx, cy in cells)


def preflight(video, read_scene, board, pieces, pc, x, y, after=0.0,
              timeout=.8, clock=time.monotonic):
    """Two fresh exact board/slot/shape reads >=40ms apart, then use fresh center.

    All remaining slots must match, not just the target. Refusal sends no input
    and never updates the modeled board. read_scene must not use expected cells.
    """
    m = target_mask(pc.cells, x, y)
    if board & m:
        return dict(ok=False, reason='occupied target', polls=0)
    def key(ps):
        return tuple(sorted((p.slot, tuple(sorted(p.cells))) for p in ps))
    expected = key(pieces)
    started = clock()
    deadline = started + timeout
    seq, first, polls, last_error, last_frame = 0, None, 0, 'no fresh scene', None
    # Avoid already buffered imagery before beginning the preflight. after also
    # includes 120ms delivery allowance after the previous gesture completed.
    fresh_after = max(started, after)
    while clock() < deadline:
        try:
            frame = video.get(after_sequence=seq, timeout=min(.2, max(.001, deadline-clock())))
            seq = frame.sequence
            if frame.received_at < fresh_after:
                continue
            last_frame = frame
            polls += 1
            observed, actual = read_scene(frame.array())
            if observed != board or key(actual) != expected:
                first = None
                last_error = 'board or remaining shapes differ'
                continue
            fresh_pc = next(p for p in actual if p.slot == pc.slot)
            if first is None:
                first = (frame.received_at, fresh_pc.cx, fresh_pc.cy)
            elif abs(fresh_pc.cx-first[1]) > 2 or abs(fresh_pc.cy-first[2]) > 2:
                first = (frame.received_at, fresh_pc.cx, fresh_pc.cy)
                last_error = 'piece center still moving'
            elif frame.received_at-first[0] >= .04:
                return dict(ok=True, piece=fresh_pc, polls=polls,
                            elapsed_ms=round((clock()-started)*1000), sequence=seq)
        except TimeoutError:
            continue
        except ValueError as exc:
            first = None
            last_error = 'unreadable scene: '+str(exc)
    return dict(ok=False, reason=last_error, polls=polls,
                elapsed_ms=round((clock()-started)*1000), frame=last_frame)


def endpoint_hold(active, baseline, dwell=48):
    return max(baseline, dwell) if active else baseline


def drag_duration(active, baseline, minimum=90):
    """Crowding is per placement: a tray can start sparse and fill mid-tray."""
    return max(baseline, minimum) if active else baseline
