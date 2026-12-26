"""ctypes wrapper for the solver engine (../blockblast/_engine.so, built by `make` in the repo root).
Piece shapes and their dealt counts come from ../blockblast/data/pieces.json."""
import ctypes, json, collections, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
import os
PIECES = ROOT / 'blockblast' / 'data' / 'pieces.json'
_default_lib = ROOT / 'blockblast' / ('_engine.dylib' if sys.platform == 'darwin' else '_engine.so')
lib = ctypes.CDLL(os.environ.get('BB_LIB') or str(_default_lib))
u64, cint, cl, cd = ctypes.c_uint64, ctypes.c_int, ctypes.c_long, ctypes.c_double
P = ctypes.POINTER
lib.bb_init.argtypes = [cint, P(cint), P(cint), P(cd)]
lib.bb_set_weights.argtypes = [P(cd), cint]
lib.bb_step_export.argtypes = [u64, P(cl), u64, cint, P(u64), P(cl)]
lib.bb_choose.argtypes = [u64, P(cl), P(cint), cint, cint, cint, cd, cd, u64, P(cint), P(cd)]
lib.bb_choose.restype = cint
lib.bb_sim_batch.argtypes = [cint, u64, cint, cint, cint, cd, cd, P(cl), P(cint), P(cint), P(cint)]

FIELDS = ('score', 'combo', 'blanks', 'remembered', 'pending', 'waiting', 'restored_guard',
          'protect', 'remaining_at_clear', 'slot', 'round')
FRESH = dict(score=0, combo=0, blanks=0, remembered=0, pending=0, waiting=0, restored_guard=0,
             protect=0, remaining_at_clear=0, slot=0, round=1)


def load_shapes():
    shapes = {}
    for p in json.loads(PIECES.read_text())['pieces']:
        shapes[p['id']] = tuple(sorted((x, y) for y, row in enumerate(p['shape']) for x, ch in enumerate(row) if ch == '#'))
    return shapes


def load_freq():
    return collections.Counter({p['id']: p['seen'] for p in json.loads(PIECES.read_text())['pieces']})


def mask_of(cells, x=0, y=0):
    return sum(1 << (8*(y+cy) + x+cx) for cx, cy in cells)


class Engine:
    def __init__(self, freq=None):
        self.shapes = load_shapes()
        freq = freq if freq is not None else load_freq()
        self.ids = sorted(self.shapes)
        self.index = {sid: k for k, sid in enumerate(self.ids)}
        self.by_cells = {}
        for sid in self.ids:
            self.by_cells.setdefault(self.shapes[sid], sid)
        flat, counts, w = [], [], []
        for sid in self.ids:
            cells = self.shapes[sid]
            counts.append(len(cells)); w.append(float(freq.get(sid, 0)))
            for x, y in cells:
                flat += [x, y]
        n = len(self.ids)
        lib.bb_init(n, (cint * len(flat))(*flat), (cint * n)(*counts), (cd * n)(*w))

    @staticmethod
    def _state(st):
        return (cl * 11)(*[int(st[f]) for f in FIELDS])

    def set_weights(self, w):
        lib.bb_set_weights((cd * len(w))(*w), len(w))

    def step(self, board, st, mask, cells):
        out = (cl * 11)(); b = u64()
        lib.bb_step_export(board, self._state(st), mask, cells, ctypes.byref(b), out)
        return b.value, dict(zip(FIELDS, out))

    def choose(self, board, st, shape_ids, K=24, M=48, lam=1.0, death=-1000.0, seed=1):
        n = len(shape_ids)
        ids = (cint * 3)(*([self.index[s] for s in shape_ids] + [0] * (3 - n)))
        out = (cint * 9)(); v = cd()
        placed = lib.bb_choose(board, self._state(st), ids, n, K, M, lam, death, seed, out, ctypes.byref(v))
        # (index into shape_ids, x, y) in play order
        return [(out[3*d], out[3*d+1], out[3*d+2]) for d in range(placed)], v.value

    def sim_batch(self, n, seed=1, cap=3000, K=0, M=0, lam=1.0, death=-1000.0):
        s = (cl * n)(); m = (cint * n)(); c = (cint * n)(); r = (cint * n)()
        lib.bb_sim_batch(n, seed, cap, K, M, lam, death, s, m, c, r)
        return list(s), list(m), list(c), list(r)


lib.bb_set_help.argtypes = [cd, cint]


def set_help(p=0.7, tries=3):
    lib.bb_set_help(p, tries)
lib.bb_set_combo_multiple.argtypes = [cint]


def set_combo_multiple(m=0):
    lib.bb_set_combo_multiple(m)
lib.bb_set_pool.argtypes = [P(cint), cint]
lib.bb_nonfit.argtypes = [u64]
lib.bb_nonfit.restype = cint
lib.bb_sim2.argtypes = [u64, cint, cint, cint, P(cd), P(cd), cint, cint, cd, cd, P(cint), P(cint), P(cint)]
lib.bb_sim2.restype = cl


def set_pool(engine, shape_ids):
    flags = [1 if sid in shape_ids else 0 for sid in engine.ids]
    lib.bb_set_pool((cint * len(flags))(*flags), len(flags))


def nonfit(board):
    return lib.bb_nonfit(board)


def sim2(seed, cap, deadline_move, switch_move, w1, w2, K=0, M=0, lam=1.0, death=-1000.0):
    """Sequential only: switches global weights mid-game."""
    m, post, starved = cint(), cint(), cint()
    score = lib.bb_sim2(seed, cap, deadline_move, switch_move, (cd * 16)(*w1), (cd * 16)(*w2),
                        K, M, lam, death, ctypes.byref(m), ctypes.byref(post), ctypes.byref(starved))
    return score, m.value, post.value, starved.value


if hasattr(lib, 'bb_set_combo_time'):
    lib.bb_set_combo_time.argtypes = [cint]


def set_combo_time(on=1):
    lib.bb_set_combo_time(on)


if hasattr(lib, 'bb_set_perfect_protect'):
    lib.bb_set_perfect_protect.argtypes = [cint]


def set_perfect_protect(on=1):
    lib.bb_set_perfect_protect(on)


if hasattr(lib, 'bb_set_death_p'):
    lib.bb_set_death_p.argtypes = [cd, cd, cd, cd]


def set_death_p(a=0.0, b=0.0005, c=0.002, d=0.01):
    lib.bb_set_death_p(a, b, c, d)


if hasattr(lib, 'bb_set_crowd_threshold'):
    lib.bb_set_crowd_threshold.argtypes = [cint]


def set_crowd_threshold(t=24):
    lib.bb_set_crowd_threshold(t)


# Hard-mode lookahead and survival-veto parameters (off unless hl_set(True)).
HL_FIELDS = ('evaluated', 'candidates', 'rank', 'hazard', 'hazard_bb18', 'ms', 'expectimax', 'weight', 'weight_bb18',
             'exact')
HL_PARAMS = (
    'k', 'm', 'prep', 'prep_same', 'ds', 'mix', 'dead', 'budget', 'gate', 'ent', 'dealer', 'exact', 'xmix',
    'veto', 'veto_n', 'veto_k', 'veto_max', 'veto_lo9', 'veto_hi9', 'veto_p5',
    'veto2', 'veto2_s', 'veto2_k', 'veto2_n', 'veto2_c', 'veto2_bands', 'veto2_eps', 'veto2_depth', 'veto2_nodes',
    'veto2_diag', 'veto2_lo_w',
    'qf', 'qf_n', 'lastc',
    'cw', 'gd', 'gd_qf', 'gd_hi9', 'sg',
    'qsmall', 'qsmall_n',
    'hist', 'hist_n',
    'fm', 'fm_scale', 'fmdiag',
)
if hasattr(lib, 'bb_hl_set_catalog'):
    lib.bb_hl_set_catalog.argtypes = [P(cint), cint]
    lib.bb_hl_set_catalog.restype = cint
    lib.bb_hl_last.argtypes = [P(cd)]
    lib.bb_hl_weight.argtypes = [u64]
    lib.bb_hl_weight.restype = cd
    lib.bb_hl_swap_hazard_idx.argtypes = [u64, P(cint)]
    lib.bb_hl_swap_hazard_idx.restype = cd
if hasattr(lib, 'bb_set_param'):
    lib.bb_set_param.argtypes = [ctypes.c_char_p, cd]


def parse_hl_params(text):
    """'m=12,mix=0.5' -> {'m': 12.0, 'mix': 0.5}; unknown names or non-finite values raise ValueError."""
    out = {}
    for part in filter(None, (text or '').split(',')):
        name, _, value = part.partition('=')
        name = name.strip()
        if name not in HL_PARAMS:
            raise ValueError(f'unknown hard-lookahead parameter {name!r} (known: {", ".join(HL_PARAMS)})')
        v = float(value)
        if v != v or v in (float('inf'), float('-inf')):
            raise ValueError(f'hard-lookahead parameter {name} must be finite')
        out[name] = v
    return out


def hl_configure(engine, params=None):
    """Give the engine the catalog ids of its shape indices and set lookahead parameters (stays off)."""
    if not hasattr(lib, 'bb_hl_set_catalog'):
        raise RuntimeError('this engine library has no hard-mode lookahead (needs the 2026-10-20 libbb18.so)')
    rc = lib.bb_hl_set_catalog((cint * len(engine.ids))(*engine.ids), len(engine.ids))
    if rc:
        raise RuntimeError(f'bb_hl_set_catalog failed ({rc})')
    for name, v in (params or {}).items():
        lib.bb_set_param(f'hl_{name}'.encode(), float(v))


def hl_set(on):
    lib.bb_set_param(b'hl', 1.0 if on else 0.0)


def hl_last():
    out = (cd * 10)()
    lib.bb_hl_last(out)
    return {k: round(out[i], 4) for i, k in enumerate(HL_FIELDS)}


def hl_weight(board):
    """The board weight W the hard-mode dealer keys on."""
    return lib.bb_hl_weight(board)


def hl_swap_hazard(engine, board, shape_ids):
    """Exact P(unsolvable) if the dealer repeats this tray on `board` and swaps its middle."""
    ids = [engine.index[s] for s in shape_ids]
    return lib.bb_hl_swap_hazard_idx(board, (cint * 3)(*ids))
