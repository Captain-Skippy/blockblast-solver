"""Pure transaction and combo budget rules. No device imports or I/O at import."""
from dataclasses import dataclass

class SafetyHold(RuntimeError):
    pass

def guard_required(state):
    # Do not spend unverified R or perfect-protection credit. A predicted clear
    # can land as a blank; base-three permits at most two blanks after Ready.
    return state.get('blanks', 0) + 1 >= 3

def tray_key(pieces):
    return tuple(sorted((p.slot, tuple(sorted(p.cells))) for p in pieces))

def landing_matches(before_board, expected_board, before_tray, after_board,
                    after_tray, consumed_slot):
    remaining=tuple(p for p in before_tray if p[0] != consumed_slot)
    if after_board != expected_board:
        return False
    if remaining:
        return after_tray == remaining
    # After last placement the producer can refill. Board alone cannot certify
    # a last-piece perfect clear that looks exactly like the previous board.
    return (not after_tray or
            (len(after_tray)==3 and
             (expected_board != before_board or after_tray != before_tray)))

@dataclass
class StableProof:
    span: float = .15
    required: int = 2
    key: object = None
    since: float = 0
    count: int = 0
    def add(self, key, at):
        if key is None:
            self.key=None; self.count=0
            return False
        if key != self.key:
            self.key=key;self.since=at;self.count=1
            return False
        self.count+=1
        return self.count>=self.required and at-self.since>=self.span

def enable_bundle(args):
    if args.protect_combo:
        for field in ('focus_recheck','verify_tray_board','tray_consensus',
                      'safe_drag_confirm','verify_clears','checkpoint_moves',
                      'guard_any_placement','require_drag_proof','verified_reentry'):
            setattr(args,field,True)
    if args.guard_any_placement and not (args.require_drag_proof and args.verified_reentry):
        raise ValueError('guard-any-placement requires require-drag-proof and verified-reentry; unproved clear history cannot supply debt')
    if args.require_drag_proof or args.verified_reentry:
        for field in ('focus_recheck','verify_tray_board','tray_consensus','checkpoint_moves'):
            setattr(args,field,True)
    if args.guard_any_placement or args.require_drag_proof or args.verified_reentry:
        if not(args.sync_reset_state and args.observe_score and args.calibrate_combo):
            raise ValueError('combo safety requires sync-reset-state, observe-score and calibrate-combo')
        if args.reset_mode!='gear' or args.resume_combo!='keep':
            raise ValueError('combo safety requires warm gear re-entry and resume-combo keep')
        if args.perfect_protect or args.luck_min:
            raise ValueError('combo safety requires conservative perfect-protect 0 and luck-min 0')

def write_pending(path, data):
    """Atomic controller journal, distinct from game data and last confirmed state."""
    import json
    next_path=path.with_suffix('.json.next')
    next_path.write_text(json.dumps(data))
    next_path.replace(path)

def entry_resolution_valid(pending, checkpoint, entries, samples, following_kinds):
    """A failed observation can finish an already completed warm entry only."""
    import json
    if pending.get('kind')!='entry' or checkpoint.get('board')!=pending.get('board') or checkpoint.get('state')!=pending.get('state'):
        return False
    if len(entries)!=1 or entries[0].get('mode')!='gear':return False
    if any(k in ('start','tray','drag_retry','misplaced','reconcile') for k in following_kinds):return False
    if len(samples)<2 or samples[-1]['time']-samples[0]['time']<.25:return False
    expected=json.dumps({k:pending[k] for k in ('board','pieces')},sort_keys=True)
    return all(json.dumps({k:s[k] for k in ('board','pieces')},sort_keys=True)==expected and
               (pending.get('score') is None or s.get('score') is None or s['score']==pending['score']) for s in samples)

def resolve_drag_geometry(pending, observed_board, observed_pieces):
    """One journaled drag, one legal move at most; otherwise leave it unknown.

    Return a bounce or a uniquely identified consumed slot/line count. Position
    may have multiple witnesses if every witness gives the same rule transition.
    Never infer several moves, repairs, new games or a restored lost chain.
    """
    if pending.get('kind')!='drag':return None
    before=tuple((slot,tuple(tuple(c) for c in cells)) for slot,cells in pending['pieces'])
    after=tuple((slot,tuple(tuple(c) for c in cells)) for slot,cells in observed_pieces)
    board=pending['board']
    if board==observed_board and before==after:return dict(outcome='bounce')
    if len(before)==1 and len(after) in (0,3):
        slot,cells=before[0]
    elif len(after)==len(before)-1:
        removed=[p for p in before if p not in after]
        if len(removed)!=1 or tuple(p for p in before if p!=removed[0])!=after:return None
        slot,cells=removed[0]
    else:return None
    if not cells or len(set(cells))!=len(cells):return None
    rows=[255<<(8*y) for y in range(8)];cols=[sum(1<<(8*y+x) for y in range(8)) for x in range(8)]
    width=max(x for x,y in cells)+1;height=max(y for x,y in cells)+1;witnesses=[]
    for y in range(9-height):
        for x in range(9-width):
            mask=sum(1<<(8*(y+cy)+x+cx) for cx,cy in cells)
            if mask&board:continue
            filled=board|mask;lines=[m for m in rows+cols if filled&m==m];gone=0
            for m in lines:gone|=m
            if filled&~gone==observed_board:witnesses.append((x,y,len(lines)))
    if not witnesses or len({n for x,y,n in witnesses})!=1:return None
    return dict(outcome='landed',slot=slot,cells=cells,lines=witnesses[0][2],witnesses=witnesses)

def observer_hold_resolvable(hold, pending, checkpoint, samples, last_observation):
    """Release an OCR-only hold after actual scene and score agreement, no input."""
    if pending or not any(reason in (hold or '') for reason in ('score observation unavailable','score observation rejected')):return False
    if not last_observation or len(samples)<2 or samples[-1]['time']-samples[0]['time']<.25:return False
    score=samples[0].get('score');pieces=samples[0].get('pieces')
    if score is None or any(s.get('score')!=score or s.get('board')!=checkpoint['board'] or s.get('pieces')!=pieces for s in samples):return False
    expected_count=3-checkpoint['state'].get('slot',0)
    if pieces is None or len(pieces)!=expected_count:return False
    gain=score-last_observation['score']
    if gain<0:return False
    model_gain=checkpoint['state']['score']-last_observation['modeled_score']
    ratio=last_observation.get('ratio')
    if model_gain<0 or ratio is None:return False
    predicted=ratio*model_gain
    return abs(gain-predicted)<=max(4,.015*max(gain,predicted))
