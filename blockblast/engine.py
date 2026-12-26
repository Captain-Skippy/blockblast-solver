"""Python interface to the C solver engine (engine/blockblast.c).

Boards are 64-bit ints, bit index 8*y + x (x = column 0-7 left to right, y = row 0-7 top to bottom).
Pieces are ids from data/pieces.json.
"""
import ctypes
import gzip
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = HERE / 'data'
LIB = HERE / ('_engine.dylib' if sys.platform == 'darwin' else '_engine.so')

# The engine's full rules state, in the order the C code expects (11 longs).
FIELDS = ('score', 'combo', 'blanks', 'remembered', 'pending', 'waiting', 'restored_guard',
          'protect', 'remaining_at_clear', 'slot', 'round')
FRESH = dict(score=0, combo=0, blanks=0, remembered=0, pending=0, waiting=0, restored_guard=0,
             protect=0, remaining_at_clear=0, slot=0, round=1)

# Parameters of the Game 51 hard-mode planner: C2 n-tuple weights + 1-deal and 2-deal
# survival vetoes across the game's board-weight dealer bands.
RECORD_LOOKAHEAD = dict(
    m=12, k=6, mix=0.5, ds=3, dealer=1, exact=1, xmix=0.5,
    veto=1, veto_hi9=0.9, veto2=1, veto2_depth=6, veto2_s=128,
    qf=0.2, lastc=1, gd=1, qsmall=1, hist=1, fm=1, veto_max=1,
)


def _build():
    if not (ROOT / 'Makefile').exists():
        raise RuntimeError(f'engine library {LIB.name} is missing and there is no Makefile to build it')
    print(f'building the engine ({LIB.name}) ...', file=sys.stderr)
    r = subprocess.run(['make', '-C', str(ROOT)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError('could not build the engine; run `make` in the repo and check the error:\n'
                           + r.stdout[-2000:] + r.stderr[-2000:])


def _load_lib():
    path = os.environ.get('BLOCKBLAST_LIB')
    if not path:
        if not LIB.exists() or LIB.stat().st_mtime < (ROOT / 'engine' / 'blockblast.c').stat().st_mtime:
            _build()
        path = str(LIB)
    lib = ctypes.CDLL(path)
    u64, cint, cl, cd, P = ctypes.c_uint64, ctypes.c_int, ctypes.c_long, ctypes.c_double, ctypes.POINTER
    lib.bb_init.argtypes = [cint, P(cint), P(cint), P(cd)]
    lib.bb_init.restype = cint
    lib.bb_set_weights.argtypes = [P(cd), cint]
    lib.bb_step_export.argtypes = [u64, P(cl), u64, cint, P(u64), P(cl)]
    lib.bb_choose.argtypes = [u64, P(cl), P(cint), cint, cint, cint, cd, cd, u64, P(cint), P(cd)]
    lib.bb_choose.restype = cint
    lib.bb_set_param.argtypes = [ctypes.c_char_p, cd]
    lib.bb_hl_set_catalog.argtypes = [P(cint), cint]
    lib.bb_hl_set_catalog.restype = cint
    lib.bb_hl_weight.argtypes = [u64]
    lib.bb_hl_weight.restype = cd
    lib.bb_hl_veto_last.argtypes = [P(cd)]
    lib.bb_r15_active.restype = cint
    lib.bb_r18_active.restype = cint
    return lib


def load_pieces():
    """{id: ((x, y), ...)} for every piece, cells sorted."""
    doc = json.loads((DATA / 'pieces.json').read_text())
    out, seen = {}, {}
    for p in doc['pieces']:
        out[p['id']] = tuple(sorted((x, y) for y, row in enumerate(p['shape']) for x, ch in enumerate(row) if ch == '#'))
        seen[p['id']] = p['seen']
    return out, seen


def mask_of(cells, x=0, y=0):
    return sum(1 << (8 * (y + cy) + x + cx) for cx, cy in cells)


@dataclass
class Move:
    piece: int      # piece id
    slot: int       # tray slot 0-2 (left to right) the piece came from
    x: int          # column of the piece's top-left bounding-box cell
    y: int          # row of the piece's top-left bounding-box cell


@dataclass
class Plan:
    moves: list
    value: float
    boards: list = field(default_factory=list)   # board after each move (line clears applied)
    states: list = field(default_factory=list)   # rules state after each move

    @property
    def complete(self):
        return bool(self.moves) and len(self.moves) == self._n

    _n: int = 3


class Solver:
    """The record engine. mode='friendly' (normal play) or 'hard' (the late-game dealer).

    reentry=True models the Settings -> Home -> Classic menu trick that keeps a combo alive
    (the autoplayer does this); leave it off when you play by hand.
    """
    _lib = None

    def __init__(self, mode='friendly', reentry=False, lookahead=True, lookahead_seconds=None):
        if Solver._lib is None:
            Solver._lib = _load_lib()
        self.lib = Solver._lib
        self.shapes, seen = load_pieces()
        self.ids = sorted(self.shapes)
        self.index = {pid: k for k, pid in enumerate(self.ids)}
        flat, counts, freq = [], [], []
        for pid in self.ids:
            cells = self.shapes[pid]
            counts.append(len(cells))
            freq.append(float(seen[pid]))
            for x, y in cells:
                flat += [x, y]
        n = len(self.ids)
        ci, cd = ctypes.c_int, ctypes.c_double
        if self.lib.bb_init(n, (ci * len(flat))(*flat), (ci * n)(*counts), (cd * n)(*freq)) != 0:
            raise RuntimeError('bb_init failed')
        if self.lib.bb_hl_set_catalog((ci * n)(*self.ids), n) != 0:
            raise RuntimeError('bb_hl_set_catalog failed')
        self.set_mode(mode, reentry=reentry, lookahead=lookahead, lookahead_seconds=lookahead_seconds)

    def set_mode(self, mode, reentry=False, lookahead=True, lookahead_seconds=None):
        if mode not in ('friendly', 'hard'):
            raise ValueError("mode must be 'friendly' or 'hard'")
        w = json.loads(gzip.decompress((DATA / f'{mode}.json.gz').read_bytes()))
        self.lib.bb_set_weights((ctypes.c_double * len(w))(*w), len(w))
        active = self.lib.bb_r18_active() if mode == 'hard' else self.lib.bb_r15_active()
        if not active:
            raise RuntimeError(f'the engine did not accept the {mode} weights')
        if not reentry:
            # Never plan a menu re-entry: the combo guard only triggers at combo >= this.
            self.param('guard', 1e9)
        on = mode == 'hard' and lookahead
        for k, v in RECORD_LOOKAHEAD.items():
            self.param(f'hl_{k}', v)
        if lookahead_seconds is not None:
            self.param('hl_budget', lookahead_seconds)
        self.param('hl', 1.0 if on else 0.0)
        self.mode, self.reentry = mode, reentry

    def param(self, name, value):
        self.lib.bb_set_param(name.encode(), float(value))

    def board_weight(self, board):
        """Board weight metric W used by the late-game dealer bands (low <=310, mid <=430, high >430)."""
        return float(self.lib.bb_hl_weight(board))

    def last_veto(self):
        """Summary of the survival veto on the most recent hard-mode solve."""
        out = (ctypes.c_double * 24)()
        self.lib.bb_hl_veto_last(out)
        return dict(
            ran=bool(out[0]),
            candidates=int(out[1]),
            risk_planner=float(out[2]),
            risk_final=float(out[3]),
            changed=bool(out[4]),
            min_risk=float(out[8]),
            safe_boards=int(out[9]),
        )

    @staticmethod
    def _state(st):
        return (ctypes.c_long * 11)(*[int(st.get(f, FRESH[f])) for f in FIELDS])

    def step(self, board, state, piece, x, y):
        """Place `piece` with its top-left at (x, y); returns (board, state) after line clears."""
        cells = self.shapes[piece]
        pm = mask_of(cells, x, y)
        if pm & board:
            raise ValueError(f'piece {piece} does not fit at ({x}, {y})')
        out = (ctypes.c_long * 11)()
        b = ctypes.c_uint64()
        self.lib.bb_step_export(board, self._state(state), pm, len(cells), ctypes.byref(b), out)
        return b.value, dict(zip(FIELDS, out))

    def solve(self, board, pieces, state=None, seed=1):
        """Best plan for the tray `pieces` (1-3 piece ids, in tray order). Returns a Plan;
        plan.moves is empty if no piece fits, shorter than the tray if not all of them can be placed."""
        state = dict(FRESH, **(state or {}))
        n = len(pieces)
        if not 1 <= n <= 3:
            raise ValueError('a tray has 1 to 3 pieces')
        for p in pieces:
            if p not in self.index:
                raise ValueError(f'unknown piece id {p}')
        ci = ctypes.c_int
        idx = (ci * 3)(*([self.index[p] for p in pieces] + [0] * (3 - n)))
        out = (ci * 9)()
        v = ctypes.c_double()
        placed = self.lib.bb_choose(board, self._state(state), idx, n, 24, 48, 1.0, -1000.0, seed, out, ctypes.byref(v))
        plan = Plan(moves=[], value=v.value, _n=n)
        b, st = board, state
        for d in range(placed):
            slot, x, y = out[3 * d], out[3 * d + 1], out[3 * d + 2]
            m = Move(piece=pieces[slot], slot=slot, x=x, y=y)
            b, st = self.step(b, st, m.piece, x, y)
            plan.moves.append(m)
            plan.boards.append(b)
            plan.states.append(st)
        return plan
