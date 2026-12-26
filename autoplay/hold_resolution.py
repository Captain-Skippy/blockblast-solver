"""Evidence-only recovery of controller holds. No device input in this module.

The supervisor captures fresh direct frames while the controller is stopped.
It may finish one known transaction; it cannot manufacture a saved chain.
"""
import json
from pathlib import Path
from combo_safety import entry_resolution_valid, resolve_drag_geometry, observer_hold_resolvable

INPUT_KINDS={'start','tray','drag_retry','misplaced','reconcile','relaunch'}

def same(a,b):
    return json.dumps(a,sort_keys=True)==json.dumps(b,sort_keys=True)

def fresh_scene(samples,after):
    if len(samples)<3 or samples[-1]['time']-samples[0]['time']<.5:return False
    first=samples[0]
    return all(s['time']>=after+2.5 and s.get('screen')=='game' and
               same([s.get(k) for k in ('board','pieces')],
                    [first.get(k) for k in ('board','pieces')]) for s in samples)

def gain_agrees(state,score,anchor):
    if not anchor or anchor.get('ratio') is None:return False
    real=score-anchor['score'];model=state['score']-anchor['modeled_score']
    predicted=anchor['ratio']*model
    return real>=0 and model>=0 and abs(real-predicted)<=max(4,.015*max(real,predicted))

def scores_corroborate(state,samples,anchor):
    """Unreadable/clipped score supplies no evidence; readable contradiction blocks."""
    from score_observation import score_rejection
    if not anchor:return True
    for sample in samples:
        score=sample.get('score')
        if score is None:continue
        model_gain=state['score']-anchor['modeled_score']
        if score_rejection(anchor['score'],score,model_gain):return False
        if anchor.get('ratio') is not None and not gain_agrees(state,score,anchor):return False
    return True

def plan_resolution(checkpoint,pending,hold,events,samples,pending_at,hold_at,step,normalize,intent=None):
    """Return one certified bookkeeping transition, or None (no action).

    step/normalize are injected so tests never import a device or native engine.
    Legacy repeated sends need an exact block-point proof of one committed blank.
    """
    if not fresh_scene(samples,hold_at):return None
    scene=samples[0]
    if intent:
        # Complete a crash-interrupted checkpoint update only if the fresh scene
        # still equals the proof and no subsequent controller/input ran.
        if (same(checkpoint,intent['before']) or same(checkpoint,intent['after'])) and \
           (pending is None or same(pending,intent['pending'])) and \
           not any(e['time']>intent['time'] and e['kind'] in INPUT_KINDS for e in events) and \
           same([scene[k] for k in ('board','pieces')],intent['scene'][:2]) and all(s.get('score') is None or intent['scene'][2] is None or s['score']==intent['scene'][2] for s in samples):
            return dict(intent,samples=samples)
        return None
    starts=[e for e in events if e['kind']=='start']
    if not starts:return None
    args=starts[-1]['args']
    if args.get('require_drag_proof')!='True' or args.get('verified_reentry')!='True':return None
    anchor=next((e for e in events[::-1] if e['kind']=='score_observation' and e.get('ratio') is not None and not e.get('rejected')),None)
    after=dict(checkpoint)
    if pending:
        if checkpoint['board']!=pending['board'] or not same(checkpoint['state'],pending['state']):return None
        following=[e for e in events if e['time']>=pending_at]
        if pending['kind']=='entry':
            entries=[e for e in following if e['kind']=='relaunch']
            # Exact board/slots, logged warm entry and no later input plus the
            # last accepted award window can disprove a bad journal score read.
            if not scores_corroborate(checkpoint['state'],samples,anchor):return None
            checked=dict(pending,score=pending.get('score') if not anchor else None)
            if not entry_resolution_valid(checked,checkpoint,entries,samples,[e['kind'] for e in following if e['kind']!='relaunch']):return None
            after['state']=normalize(pending['state'],'gear');cause='completed_warm_entry'
            reset_at=entries[0]['time']
        elif pending['kind']=='drag':
            if args.get('guard_any_placement')!='True':return None
            if pending['state'].get('blanks',0)>=2:return None
            if any(e['kind'] in INPUT_KINDS-{'drag_retry'} for e in following):return None
            retries=[e for e in following if e['kind']=='drag_retry']
            if len(retries)>2:return None
            resolved=resolve_drag_geometry(pending,scene['board'],scene['pieces'])
            if not resolved:return None
            if pending.get('attempts')!=1 or retries:
                # Older code could re-pick another slot. A zero-clear move with
                # exactly its positive block points since the pre-send anchor
                # rules out ANY additional committed placement. No tolerance.
                if not(anchor and anchor['modeled_score']==pending['state']['score'] and
                       abs(anchor['ratio']-1)<.02 and resolved['outcome']=='landed' and
                       resolved['lines']==0 and scene['score'] is not None and scene['score']-anchor['score']==len(resolved['cells'])):return None
            cause='confirmed_bounce' if resolved['outcome']=='bounce' else 'reconstructed_single_drag'
            if resolved['outcome']=='landed':
                x,y,_=resolved['witnesses'][0]
                board,state=step(pending['board'],dict(pending['state']),resolved['cells'],x,y)
                if board!=scene['board']:return None
                after.update(board=board,state=state,moves=checkpoint['moves']+1,partial=True)
            if not scores_corroborate(after['state'],samples,anchor):return None
            reset_at=None
        else:return None
    elif any(reason in hold for reason in ('score observation unavailable','score observation rejected')) and scene['board']==checkpoint['board'] and len(scene['pieces'])==3-checkpoint['state'].get('slot',0) and scores_corroborate(checkpoint['state'],samples,anchor):
        cause='settled_score_observation';reset_at=None
    elif any(reason in hold for reason in ('snapshot failed','no exact settled board/slot snapshot','no exact fresh direct','fresh pre-drag board or slots differ','real board differs from confirmed history')) and \
         scene['board']==checkpoint['board'] and len(scene['pieces'])==3-checkpoint['state'].get('slot',0) and \
         scores_corroborate(checkpoint['state'],samples,anchor):
        cause='settled_startup_snapshot';reset_at=None
    else:return None
    return dict(before=checkpoint,after=after,pending=pending,cause=cause,reset_at=reset_at,
                scene=[scene[k] for k in ('board','pieces','score')],samples=samples)

def atomic(path,value):
    tmp=path.with_suffix(path.suffix+'.next');tmp.write_text(json.dumps(value));tmp.replace(path)

def commit_resolution(run,plan,at):
    """Write an intent first; any interrupted phase can be re-proved and finished."""
    plan=dict(plan,time=plan.get('time',at))
    intent=run/'combo-resolution.json';atomic(intent,plan)
    atomic(run/'state.json',plan['after'])
    receipt=run/'score-observation.json'
    if receipt.exists() and plan['scene'][2] is not None:
        accepted=json.loads(receipt.read_text());accepted.update(accepted=True,score=plan['scene'][2],tray=plan['after']['trays'],modeled_score=plan['after']['state']['score'])
        atomic(receipt,accepted)
    if plan.get('reset_at') is not None:(run/'last_reset').write_text(str(plan['reset_at']))
    for name in ('combo-pending.json','COMBO_HOLD'):
        path=run/name
        if path.exists():
            print('Delete exact proved controller marker:',path,flush=True);path.unlink()
    with (run/'hold-recovery.jsonl').open('a') as f:f.write(json.dumps(dict(plan,completed_at=at))+'\n')
    print('Delete exact completed resolution intent:',intent,flush=True);intent.unlink()

def hold_timed_out(first_seen,now,timeout=300):
    # Stopping input preserves more possible chain/save state than blind entry,
    # new-game or force-stop. No autonomous gesture is justified by ambiguity.
    return now-first_seen>=timeout
