"""Duplicate-tray trap safeguard (--avoid-dup-trap).

The game's final dealing pass compares a new tray with the previous one as an unordered multiset.
On a repeat it replaces the MIDDLE piece with a random piece that fits on its own, but the choice is
biased: the first fitting id is found at any row, every later id only if it fits with its top row
on row 0. Nothing checks that the whole tray stays solvable. An all-same result ([a,a,a]) gets its
middle replaced again the same way.

Repeats come mostly after a plan that leaves the board exactly as it was dealt (every placed cell
cleared): the dealer then re-offers the same triple and the middle is swapped (games 35 and 39
died after such swaps). When the planner's chosen plan does that and the swap can kill
(hazard > 0), choose the planner's best complete plan whose end board differs.

Alternatives are ranked the way the C planner (libbb18 r15/r18 path, plan_enum + r15_q/r18_q)
ranks afterstates: q = tray reward (alpha * combo gain + beta * Wn(lines) - rho * guard
re-entries, with the live combo-guard re-entry modelled) + the engine's own board value, read
through bb_choose with an empty tray. Plans that keep the combo alive come first. The r18 hard
regime's extra top-12 rescoring (dealer impossibility / fragility penalties) is not exported by
the engine and is not applied to alternatives.
"""
import time

LINES = tuple([0xff << (8 * y) for y in range(8)] + [0x0101010101010101 << x for x in range(8)])
POOL_IDS = range(2, 43)  # the replacement piece is drawn from ids 2..42
DEFAULT_ID = 1           # the fallback when nothing fits


def clear(b):
    """(lines, board after clearing) for a filled board."""
    rem = 0; n = 0
    for m in LINES:
        if b & m == m:
            rem |= m; n += 1
    return n, b & ~rem


def wn(n):
    return 0 if n == 0 else 1 if n == 1 else n * (n - 1)


class Geometry:
    """Placement masks per shape id (bit 8*y + x, y = 0 the top row), from Engine.shapes."""

    def __init__(self, shapes):
        self.place = {}   # sid -> [(mask, bit)] in increasing bit order (the C enumeration order)
        self.row0 = {}    # sid -> masks with the shape's top row on board row 0
        for sid, cells in shapes.items():
            w = max(x for x, y in cells) + 1; h = max(y for x, y in cells) + 1
            base = sum(1 << (8 * y + x) for x, y in cells)
            pl = [(base << (8 * y + x), 8 * y + x) for y in range(9 - h) for x in range(9 - w)]
            self.place[sid] = pl
            self.row0[sid] = [m for m, b in pl if b < 8]

    def fits(self, board, sid):
        return any(not board & m for m, _ in self.place[sid])

    def pool(self, board, excluded):
        """Candidates for the replacement middle piece, row-loop bias preserved."""
        out = []
        for sid in POOL_IDS:
            if sid == excluded or sid not in self.place:
                continue
            if out:
                if any(not board & m for m in self.row0[sid]):
                    out.append(sid)
            elif self.fits(board, sid):
                out.append(sid)
        return out

    def solvable(self, board, ids):
        """Can every piece of the tray be placed in some order (line clears included)?"""
        memo = set()

        def rec(b, rest):
            if not rest:
                return True
            if len(rest) == 1:
                return self.fits(b, rest[0])
            key = (b, rest)
            if key in memo:
                return False
            done = set()
            for i, sid in enumerate(rest):
                if sid in done:
                    continue
                done.add(sid)
                others = rest[:i] + rest[i + 1:]
                for m, _ in self.place[sid]:
                    if b & m:
                        continue
                    if rec(clear(b | m)[1], others):
                        return True
            memo.add(key)
            return False
        return rec(board, tuple(sorted(ids)))


def hazard(geo, board, ids):
    """Chance that the game's repeat swap of ids[1] on `board` leaves an unsolvable tray.

    Returns (hazard, fatal ids, pool). Every pool id X gives [ids[0], X, ids[2]]; if that is
    all-same its middle is drawn again from pool(board, X), as the final pass does."""
    first, middle, last = ids
    pool = geo.pool(board, middle)
    if not pool:
        x = DEFAULT_ID
        bad = 0.0 if x in geo.place and geo.solvable(board, [first, x, last]) else 1.0
        return bad, ([x] if bad else []), pool
    total = 0.0; fatal = []
    for x in pool:
        if first == x == last:
            p2 = geo.pool(board, x)
            bad = (sum(not geo.solvable(board, [first, y, last]) for y in p2) / len(p2)) if p2 else \
                float(not (DEFAULT_ID in geo.place and geo.solvable(board, [first, DEFAULT_ID, last])))
        else:
            bad = 0.0 if geo.solvable(board, [first, x, last]) else 1.0
        if bad:
            fatal.append(x); total += bad
    return total / len(pool), fatal, pool


def planner_params(weights):
    """alpha, beta, rho, guard_c of an r15/r18 weights vector (bb18 r15_load/r18_load), else None."""
    if len(weights) > 22 and int(weights[16]) in (15015, 18018):
        return dict(alpha=weights[18], beta=weights[19], rho=weights[20], guard_c=int(weights[22]))
    return None


def g_state(state, board):
    """bb_choose's G state from a controller state dict (board, combo, blanks, R, remembered,
    pending, waiting, guard)."""
    return (board, int(state['combo']), int(state['blanks']), int(state['remaining_at_clear']),
            int(state['remembered']), int(state['pending']), int(state['waiting']), int(state['restored_guard']))


def advance(g, pm, remaining_after):
    """bb18 core advance() (r15 G model) for one placement; returns (G, lines)."""
    board, combo, blanks, R, remembered, pending, waiting, guard = g
    lines, after = clear(board | pm)
    old = blanks
    b = 0 if lines else old + 1
    c = combo
    if b >= 3 + R:
        c = 0
    if lines:
        c += 1
    base = c
    memory, pend, wait, gd = remembered, pending, waiting, guard
    pre = old
    if not pend and lines:
        gd = 0
    skip = False
    if pend:
        wait += 1
        if lines < 2 or memory < 3 or gd:
            if wait >= 1:
                pend = 0; memory = 0; wait = 0
                if lines >= 2 and remembered >= 3 and gd:
                    gd = 0
            skip = True
        else:
            c = memory + 1; b = 0; pre = 0; memory = 0; gd = 1; c -= 1
    if not skip:
        if base == 0 and memory != 0:
            pend = 1
        else:
            pend = 0
            if lines:
                memory = base
    if pre < 3 and lines - 1 > 0:
        c += lines - 1
    return (after, c, b, remaining_after if lines else R, memory, pend, wait, gd), lines


def full_plans(geo, board, state, ids, params, deadline=None):
    """Every distinct complete afterstate, as plan_enum sees it, with its best tray reward.

    Returns {(board, blanks, R, broken): (reward, resets, moves)}; moves = [(index, x, y)] in play
    order; broken = the combo was reset to 0 somewhere in the sequence."""
    n = len(ids); a, be, rho, gc = params['alpha'], params['beta'], params['rho'], params['guard_c']
    layer = {(0, g_state(state, board), False): (0.0, 0, ())}
    for depth in range(n):
        nxt = {}
        for (used, g, broken), (r, resets, moves) in layer.items():
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError('duplicate-trap enumeration over budget')
            seen = set()
            for k in range(n):
                if used & (1 << k) or ids[k] in seen:
                    continue
                seen.add(ids[k])
                for pm, bit in geo.place[ids[k]]:
                    if g[0] & pm:
                        continue
                    t = g; res = 0
                    nl = clear(g[0] | pm)[0]
                    if not nl and t[1] >= gc and t[2] + 1 >= 3 + t[3]:
                        t = (t[0], t[1], 0, 0, 0, t[5], t[6], t[7]); res = 1  # live guard re-entry
                    t2, _ = advance(t, pm, n - 1 - depth)
                    dr = a * (t2[1] - t[1]) + be * wn(nl) - rho * res
                    key = (used | (1 << k), t2, broken or (t[1] > 0 and t2[1] == 0))
                    val = (r + dr, resets + res, moves + ((k, bit & 7, bit >> 3),))
                    old = nxt.get(key)
                    if old is None or val[0] > old[0]:
                        nxt[key] = val
        layer = nxt
    leaves = {}
    for (used, g, broken), val in layer.items():
        key = (g[0], g[2], g[3], broken)
        old = leaves.get(key)
        if old is None or val[0] > old[0]:
            leaves[key] = val
    return leaves


def leaf_value(e, board, blanks, R):
    """The engine's own afterstate value (r15_q / r18_q with zero reward): bb_choose, empty tray."""
    st = dict(score=0, combo=0, blanks=blanks, remembered=0, pending=0, waiting=0, restored_guard=0,
              protect=0, remaining_at_clear=R, slot=0, round=1)
    return e.choose(board, st, [])[1]


def end_board(e, board, ids, plan):
    from bbpy import mask_of
    b = board
    for idx, x, y in plan:
        m = mask_of(e.shapes[ids[idx]], x, y)
        b = e.step(b, dict(score=0, combo=0, blanks=0, remembered=0, pending=0, waiting=0, restored_guard=0,
                           protect=0, remaining_at_clear=0, slot=0, round=1), m, len(e.shapes[ids[idx]]))[0]
    return b


def check(e, geo, board, state, ids, plan, params, value=None, budget=2.0):
    """None when the safeguard does not apply; otherwise a dict for the duptrap_avoid event with
    'plan' = the plan to play (the alternative, or the original when none exists)."""
    if len(ids) != 3 or len(plan) != 3 or end_board(e, board, ids, plan) != board:
        return None
    t0 = time.monotonic()
    h, fatal, pool = hazard(geo, board, ids)
    if h <= 0:
        return None
    out = dict(hazard=round(h, 6), fatal=fatal, pool=len(pool), original=[list(m) for m in plan],
               original_q=None if value is None else round(value, 4), alternative=None, kept=True)
    if params is None:
        out['reason'] = 'weights without r15/r18 header'
        out['plan'] = plan; out['ms'] = round((time.monotonic() - t0) * 1000, 1)
        return out
    leaves = full_plans(geo, board, state, ids, params, deadline=t0 + budget)
    best = None
    for (b, blanks, R, broken), (r, resets, moves) in leaves.items():
        if b == board:
            continue
        q = r + leaf_value(e, b, blanks, R)
        key = (not broken, q)
        if best is None or key > best[0]:
            best = (key, b, moves, resets)
    out['alternative_boards'] = len({k[0] for k in leaves if k[0] != board})
    if best is None:
        out['plan'] = plan
    else:
        (kept_combo, q), b, moves, resets = best
        out.update(alternative=[list(m) for m in moves], alt_board=b, alt_q=round(q, 4),
                   alt_combo_kept=kept_combo, alt_guard_reentries=resets, kept=False)
        out['plan'] = [tuple(m) for m in moves]
    out['ms'] = round((time.monotonic() - t0) * 1000, 1)
    return out
