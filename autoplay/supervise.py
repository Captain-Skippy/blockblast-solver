#!/usr/bin/env python3
"""Keep Block Blast play going for a bounded number of hours.

Classifies the Pixel screen and either runs fast_play.py (live, with the
relaunch cycle), taps Classic on the home screen, taps Play after a Game Over,
or relaunches the app from an unknown screen. One run directory per game;
the combo model carries across controller restarts through state.json.
Touch BASE/STOP to stop after the current controller exits (and pass it on).
"""
import argparse, io, json, subprocess, sys, time
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
from live_vision import decode_pieces, RecognitionError  # noqa: E402
from device_profile import ADB, target  # noqa: E402
from score_observation import require_ocr
from halt_recovery import HaltBackoff, halt_reason
from arm_schedule import ArmSchedule, atomic_json


def say(msg):
    print(time.strftime('%H:%M:%S'), msg, flush=True)


def screen(serial):
    png = subprocess.run([str(ADB), '-s', serial, 'exec-out', 'screencap', '-p'],
                         capture_output=True, timeout=15, check=True).stdout
    return png, np.array(Image.open(io.BytesIO(png)).convert('RGB'))


def classify(im):
    teal = im[1765:1795, 480:720].reshape(-1, 3).mean(0)
    orange = np.median(im[1525:1550, 400:700].reshape(-1, 3), axis=0)
    # Home: teal Classic button AND orange Adventure button above it (a teal
    # game skin alone must not count).
    if teal[1] > 170 and teal[2] > 120 and teal[0] < 120 and orange[0] > 200 and 120 < orange[1] < 200 and orange[2] < 90:
        return 'home'
    # Sample both sides of the Play button; its white triangle sits in the middle.
    row = np.concatenate([im[1640:1690, 280:440], im[1640:1690, 640:800]], axis=1).reshape(-1, 3).astype(float)
    mean, spread = row.mean(0), row.std(0).max()
    green = mean[1] > 140 and mean[0] < 110 and mean[2] < 90
    orange = mean[0] > 190 and 110 < mean[1] < 190 and mean[2] < 80
    if (green or orange) and spread < 40:
        return 'gameover'
    try:
        if decode_pieces(im):
            return 'game'
    except RecognitionError:
        pass
    return 'unknown'


def resolve_hold(run,base,serial,timeout):
    """Bounded no-input audit; resume only a proved controller transaction."""
    from hold_resolution import plan_resolution,commit_resolution,hold_timed_out,atomic,fresh_scene
    from fast_play import after_reentry,decode_pieces_bounds
    from live_vision import decode_board
    from combo_safety import tray_key
    from score_observation import ScreenReader
    from bbpy import Engine,mask_of,set_combo_multiple,set_combo_time,set_perfect_protect
    marker=run/'COMBO_HOLD';reader=ScreenReader();engine=Engine(freq={})
    status_path=run/'hold-recovery-status.json'
    held_at=marker.stat().st_mtime
    status=json.loads(status_path.read_text()) if status_path.exists() else {}
    if status.get('hold_at')!=held_at:status=dict(hold_at=held_at,polls=0)
    # Explicit STOP/reboot/network maintenance is not active audit time.
    audit_started=time.time();status.update(audit_started=audit_started,timed_out=False,resolved=False)
    def log(kind,**data):
        with (run/'trays.jsonl').open('a') as f:f.write(json.dumps(dict(kind=kind,time=time.time(),**data))+'\n')
    while marker.exists() and not (base/'STOP').exists() and not (run/'STOP').exists():
        error=None;samples=[]
        try:
            time.sleep(max(0,min(2.5,held_at+2.5-time.time())))
            events=[json.loads(l) for l in (run/'trays.jsonl').read_text().splitlines()]
            start=next(e for e in events[::-1] if e['kind']=='start')
            args=start['args']
            set_combo_multiple(int(args['combo_multiple']));set_combo_time(int(args['combo_time']));set_perfect_protect(int(args['perfect_protect']))
            for i in range(9):
                if (base/'STOP').exists() or (run/'STOP').exists() or (i and time.time()-audit_started>=timeout):break
                png,raw=screen(serial);im=reader.normalized(Image.fromarray(raw))
                samples.append(dict(time=time.time(),screen=classify(im),board=decode_board(im),pieces=tray_key(decode_pieces_bounds(im)),score=reader.score(Image.fromarray(raw))))
                if len(samples)>=3 and fresh_scene(samples[-3:],held_at):
                    samples=samples[-3:];break
                if i<8:time.sleep(.3)
            cp=json.loads((run/'state.json').read_text());pf=run/'combo-pending.json';intent=run/'combo-resolution.json'
            plan=plan_resolution(cp,json.loads(pf.read_text()) if pf.exists() else None,
                                 marker.read_text(),events,samples,pf.stat().st_mtime if pf.exists() else 0,held_at,
                                 lambda b,st,c,x,y:engine.step(b,st,mask_of(c,x,y),len(c)),after_reentry,
                                 json.loads(intent.read_text()) if intent.exists() else None)
            if plan and not (base/'STOP').exists() and not (run/'STOP').exists():
                commit_resolution(run,plan,time.time())
                log('combo_hold_resolved',cause=plan['cause'],seconds=time.time()-held_at,audit_seconds=time.time()-audit_started,samples=samples)
                status.update(resolved=True,completed_at=time.time());atomic(status_path,status)
                say('COMBO_HOLD automatically resolved: '+plan['cause']);return True
        except Exception as exc:error=type(exc).__name__+': '+str(exc)
        status['polls']+=1;status.update(last_at=time.time(),last_error=error,samples=samples,audit_seconds=time.time()-audit_started);atomic(status_path,status)
        log('combo_hold_poll',seconds=time.time()-held_at,error=error,samples=samples)
        if hold_timed_out(audit_started,time.time(),timeout):
            log('combo_hold_timeout',seconds=time.time()-held_at,audit_seconds=time.time()-audit_started,action='preserve_state_and_stop_without_input')
            status.update(timed_out=True);atomic(status_path,status)
            say('COMBO_HOLD ambiguous after timeout; preserve game and exit without input')
            from app_restart import send_notice
            reason=marker.read_text().strip()[:250]
            receipt=send_notice('Block Blast '+base.name+' COMBO_HOLD: '+reason+', '+str(run/'state.json'))
            if receipt and receipt.get('returncode'):say('notification failed: '+str(receipt.get('output')))
            log('combo_hold_notice',receipt=receipt)
            return False
        until=time.time()+min(15,max(0,audit_started+timeout-time.time()))
        while time.time()<until and not (base/'STOP').exists():time.sleep(max(0,min(1,until-time.time())))
    return False


def archive_combo_hold(run):
    """Move a SafetyHold's COMBO_HOLD into a timestamped hold-audit folder."""
    dest = run/time.strftime('hold-audit-%Y%m%d-%H%M%S')
    dest.mkdir(exist_ok=True)
    (run/'COMBO_HOLD').replace(dest/'COMBO_HOLD')
    (dest/'NOTE.txt').write_text('SafetyHold; supervisor archived COMBO_HOLD and relaunched the controller\n')
    return dest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('base', type=Path)
    p.add_argument('--auto-app-restart', action='store_true', help='opt-in Adventure-first restart only at proved controller handoff')
    p.add_argument('--history-restart', action='store_true', help='with --auto-app-restart: also restart once the estimated statistics history passes the 2 MiB reload limit (history_restart.py)')
    p.add_argument('--sqlite-mode', choices=('wal',), help='with --auto-app-restart: open the game databases in SQLite WAL mode at each automatic restart (sqlite_mode.py; cuts flash writes)')
    p.add_argument('--history-restart-bytes', type=int, default=None, help='history trigger in bytes, 2,000,000-3,000,000 (default history_restart.TRIGGER, 2,150,000)')
    p.add_argument('--hours', type=float, default=12)
    p.add_argument('--weights', default='weights-c.json')
    p.add_argument('--arm-schedule', type=Path, help='finite per-game planner schedule; pins each game arm')
    p.add_argument('--auto-resolve-holds', action='store_true', help='no-input evidence-only recovery; protect-combo enables this')
    p.add_argument('--hold-timeout', type=float, default=300, help='ambiguous hold seconds before preserving state and exiting')
    p.add_argument('--halt-backoff', action='store_true', help='cool down after three identical halts within 90 s')
    p.add_argument('--release-stuck-pointer', action='store_true', help='default off: after a helper timeout or on an unknown screen, CANCEL an injected tray pickup the dead helper left held (stuck_pointer.py), then reclassify; anything else still holds')
    a, fast_args = p.parse_known_args()
    a.fast_args = fast_args
    if (a.history_restart or a.history_restart_bytes is not None) and not a.auto_app_restart:
        p.error('--history-restart requires --auto-app-restart')
    if a.sqlite_mode and not a.auto_app_restart:
        p.error('--sqlite-mode requires --auto-app-restart')
    if a.history_restart_bytes is not None:
        from history_restart import check_trigger
        try:
            check_trigger(a.history_restart_bytes)
        except ValueError as exc:
            p.error('--history-restart-bytes: ' + str(exc))
    if not 30<=a.hold_timeout<=1800:p.error('hold-timeout must be30–1800 seconds')
    schedule = ArmSchedule(a.arm_schedule, HERE) if a.arm_schedule else None
    safety=any(x in fast_args for x in ('--protect-combo','--guard-any-placement','--require-drag-proof','--verified-reentry'))
    auto_resolve=a.auto_resolve_holds or '--protect-combo' in fast_args
    if auto_resolve and not safety:p.error('auto-resolve-holds requires combo safety flags')
    # Fail before screen classification can tap Play/Home or start a controller.
    exe, version = require_ocr()
    say(f'OCR ready: {exe} ({version})')
    a.base.mkdir(parents=True, exist_ok=True)
    serial = target(); deadline = time.time() + a.hours * 3600
    cadence_sampler = None
    if '--adaptive-cadence' in fast_args:
        from adaptive_cadence import SupervisorSampler
        def cadence_option(name, default):
            return float(fast_args[fast_args.index(name)+1]) if name in fast_args else default
        sample_path = a.base/'adaptive-freezes.json'
        fast_args += ['--cadence-sample-file', str(sample_path)]
        cadence_sampler = SupervisorSampler(sample_path, ADB, serial,
            cadence_option('--cadence-sample-seconds',45.), cadence_option('--cadence-sample-interval',300.))
        cadence_sampler.start()
    restart_io = restart_policy = None
    if a.auto_app_restart:
        from app_restart import DeviceIO, RestartPolicy, hold as restart_hold
    game = max([int(d.name.split('-')[-1]) for d in a.base.glob('game-*')] or [1])
    cursor = a.base / ('arm-cursor.json' if schedule else 'supervisor-cursor.json')
    pending_game = False
    if cursor.exists():
        saved = json.loads(cursor.read_text())
        latest = game
        game, pending_game = saved['game'], saved['pending_game']
        if latest > game or game > latest + 1:
            raise ValueError('arm cursor disagrees with game directories; audit before input')
    unknown = 0; quick = 0; adb_fail = 0; ambiguous_since = None
    halt_policy = HaltBackoff()
    # Stuck-pointer release: checked after an InputTransportError exit and on
    # unknown screens; bounded per episode, counters reset when a controller starts.
    pointer_due = False; pointer_checks = 0; pointer_sends = 0
    def hold_unknown(run, reason, **details):
        atomic_json(run/'SUPERVISOR_HOLD.json', dict(time=time.time(), reason=reason, **details))
        say('SUPERVISOR_HOLD: '+reason+'; no game input')
        from app_restart import send_notice
        receipt = send_notice('Block Blast '+a.base.name+' supervisor held: '+reason+'; '+str(run))
        if receipt and receipt.get('returncode'): say('notification failed: '+str(receipt.get('output')))

    def sh(*cmd):
        subprocess.run([str(ADB), '-s', serial, 'shell', *cmd], timeout=15, check=True, capture_output=True)
    while time.time() < deadline and not (a.base / 'STOP').exists():
        run=a.base/f'game-{game:02d}'
        run.mkdir(exist_ok=True)
        if a.auto_app_restart and (run/'restart-active.json').exists():
            restart_hold(run, 'interrupted app restart; manual screen audit required')
        if (run/'SUPERVISOR_HOLD.json').exists():
            say('SUPERVISOR_HOLD remains; audit before restarting'); break
        if a.auto_app_restart and (run/'COMBO_HOLD').exists():
            if safety:
                restart_hold(run, 'unresolved COMBO_HOLD; no controller restart or app input')
            # Without the resolve-path safety flags the controller's own SafetyHold
            # is followed by an ordinary resyncing relaunch (combo guard2 state is
            # kept in the checkpoint); archive the marker as the lead did by hand.
            say('COMBO_HOLD archived to '+str(archive_combo_hold(run)))
        if safety and (run/'combo-resolution.json').exists() and not (run/'COMBO_HOLD').exists():
            (run/'COMBO_HOLD').write_text('interrupted proved resolution; recapture before input\n')
        if safety and (a.base / f'game-{game:02d}' / 'COMBO_HOLD').exists():
            if auto_resolve and resolve_hold(a.base/f'game-{game:02d}',a.base,serial,a.hold_timeout):continue
            say('COMBO_HOLD: unresolved; supervisor exits without input')
            break
        if a.auto_app_restart and restart_policy is None:
            try:
                restart_io = DeviceIO(ADB, serial)
                history = None
                if a.history_restart:
                    from history_restart import HistoryTrigger, TRIGGER
                    history = HistoryTrigger(a.history_restart_bytes or TRIGGER)
                restart_policy = RestartPolicy(a.base/'app-restart-policy.json', time.time(), restart_io.process_age(), history)
            except Exception as exc:
                restart_hold(run, 'restart monitor initialization failed: '+repr(exc))
        try:
            png, im = screen(serial); kind = classify(im); adb_fail = 0
        except Exception as exc:
            if a.auto_app_restart:
                restart_hold(run, 'screen capture failed; no recovery input: '+repr(exc))
            adb_fail += 1
            say(f'screen capture failed ({type(exc).__name__}); attempt {adb_fail}')
            if adb_fail >= 2:
                # The phone can re-enumerate on USB; the ADB server then needs a restart.
                say('restarting the ADB server')
                subprocess.run([str(ADB), 'kill-server'], capture_output=True, timeout=15)
                time.sleep(1)
                subprocess.run([str(ADB), 'start-server'], capture_output=True, timeout=30)
            time.sleep(5)
            continue
        if a.auto_app_restart and kind == 'home':
            restart_hold(run, 'unexpected home outside restart transaction; direct cold Classic refused')
        if a.release_stuck_pointer and pointer_sends < 2 and (pointer_due or (
                kind not in ('game', 'home', 'gameover') and pointer_checks < 6)):
            pointer_due = False; pointer_checks += 1
            from stuck_pointer import release
            def guest(args):
                return subprocess.run([str(ADB), '-s', serial, 'shell', *args], capture_output=True,
                                      text=True, errors='replace', timeout=20, check=True).stdout
            try:
                receipt = release(guest, run / f'pointer-release-{int(time.time())}')
            except Exception as exc:
                receipt = dict(plan=dict(action='error', reason=type(exc).__name__+': '+str(exc)[:200]), released=False)
            plan = receipt.get('plan', {})
            if plan.get('action') != 'none':
                say(f"stuck pointer: {plan.get('action')} {plan.get('reason', '')}"
                    + (f" sent {receipt['sent']} released {receipt['released']}" if receipt.get('sent') else ''))
            if receipt.get('sent'):
                pointer_sends += 1
                if receipt.get('released'):
                    time.sleep(1); continue
        if kind == 'game' and pending_game:
            game += 1; pending_game = False
            atomic_json(cursor, dict(game=game, pending_game=False))
        if schedule and schedule.exhausted(game):
            say('arm schedule complete; no more game input'); break
        run = a.base / f'game-{game:02d}'; run.mkdir(exist_ok=True)
        # A no-full-plan exit may be hidden by an interstitial. Never resume its
        # checkpoint through animation/ad/home; wait for a real end panel.
        if (run/'ending.json').exists() and not pending_game and kind in ('game','home'):
            kind = 'unknown'
        if kind == 'game':
            unknown = 0; ambiguous_since = None; pointer_checks = 0; pointer_sends = 0
            weights, flags, controller_env = a.weights, a.fast_args, None
            if schedule:
                weights, flags, controller_env = schedule.controller(game, run, weights, flags)
                if controller_env:
                    say(f"arm {schedule.profile(game)['arm']} library {controller_env['BB_LIB']} game {game}")
                    if not (run / 'arm-start.png').exists():
                        (run / 'arm-start.png').write_bytes(png)
            cmd = [sys.executable, str(HERE / 'fast_play.py'), str(run), '--live', '--weights', weights,
                   '--max-seconds', str(max(60, deadline - time.time()))] + [x for x in flags if x != '--']
            if (run / 'state.json').exists():
                cmd += ['--state', str(run / 'state.json')]
            say(f'controller start game {game}')
            started = time.time()
            run_log = run / 'run.log'
            output_offset = run_log.stat().st_size if run_log.exists() else 0
            with run_log.open('a') as stream:
                if not a.auto_app_restart:
                    r = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT, env=controller_env)
                else:
                    from app_restart import monitor_controller
                    r = monitor_controller(cmd, stream, controller_env, run, a.base,
                                           restart_io, restart_policy)
            if a.auto_app_restart and (run/'restart-request.json').exists():
                from app_restart import perform_restart
                request = json.loads((run/'restart-request.json').read_text())
                if request.get('monitor_error'):
                    restart_hold(run, 'restart monitor failed: '+request['monitor_error'])
                if r.returncode or not (run/'restart-ready.json').exists() or (a.base/'STOP').exists():
                    restart_hold(run, 'controller exited without settled restart handoff or stop requested')
                sqlite_mode = None
                if a.sqlite_mode:
                    from sqlite_mode import SqliteMode
                    sqlite_mode = SqliteMode(a.sqlite_mode)
                perform_restart(run, restart_io, sqlite_mode=sqlite_mode)
                restart_policy.restarted(time.time())
                continue
            if safety and r.returncode and not (a.base/'STOP').exists():
                if not (run/'COMBO_HOLD').exists():(run/'COMBO_HOLD').write_text('controller failed before verified startup; rc='+str(r.returncode)+'\n')
                say('COMBO_HOLD: controller startup failure; evidence required')
                if auto_resolve:continue
                break
            rows = []
            if (run/'trays.jsonl').exists():
                for line in (run/'trays.jsonl').read_text().splitlines()[-100:]:
                    try: rows.append(json.loads(line))
                    except ValueError: pass
            end = next((e for e in reversed(rows) if e.get('kind') == 'end'), None)
            terminal = next((e for e in reversed(rows) if e.get('kind') == 'no_full_plan'), None)
            if terminal and end and terminal['time'] >= started and not any(
                    e.get('kind') == 'halt' and e['time'] >= terminal['time'] for e in rows):
                atomic_json(run/'ending.json', dict(time=terminal['time'], reason='no_full_plan',
                    status='awaiting_native_gameover', controller_end=end['time']))
            if a.halt_backoff:
                with run_log.open('rb') as stream:
                    stream.seek(output_offset)
                    this_output = stream.read().decode('utf-8', errors='replace')
                cooldown = halt_policy.observe(halt_reason(this_output), time.time())
                if cooldown:
                    say(f'repeated controller halt; cooldown {cooldown}s: {halt_reason(this_output)}')
                    until = time.time() + cooldown
                    while time.time() < until and not (a.base / 'STOP').exists():
                        time.sleep(max(0, min(1, until - time.time())))
            quick = quick + 1 if time.time() - started < 15 else 0
            if quick >= 5:
                say('controller failed 5 times within 15 s each; waiting 60 s before retrying')
                time.sleep(60); quick = 0
            if a.release_stuck_pointer:
                with run_log.open('rb') as stream:
                    stream.seek(max(output_offset, run_log.stat().st_size - 65536))
                    pointer_due = b'InputTransportError' in stream.read()
            tail = (run / 'run.log').read_text().splitlines()[-4:]
            reason = next((t for t in tail if t.startswith(('HALT', 'Tray'))), tail[-1] if tail else '')
            say(f'controller exit {r.returncode} game {game}: {reason[:160]}')
            if (a.base / 'STOP').exists():
                (run / 'STOP').unlink(missing_ok=True)
            time.sleep(2)
        elif kind == 'gameover':
            unknown = 0; ambiguous_since = None
            (run / f'gameover-{int(time.time())}.png').write_bytes(png)
            say(f'game {game} over; screenshot saved; starting a new game')
            # Persist for scheduled and ordinary games; repeated end screens or
            # a restart between Play and the new board cannot relabel the successor.
            pending_game = True
            atomic_json(cursor, dict(game=game, pending_game=True))
            if schedule and schedule.exhausted(game + 1):
                say('arm schedule complete; final screenshot saved; no new game'); break
            sh('input', 'tap', '540', '1665'); time.sleep(3)
        elif kind == 'home':
            if safety:
                (run/'COMBO_HOLD').write_text('unexpected home screen; entry history must be audited\n')
                say('COMBO_HOLD: unexpected home; no automatic entry')
                if auto_resolve:continue
                break
            # The app is alive: enter Classic directly. (A force-stop relaunch can
            # lose the saved game; observed 2026-10-10 at combo 175 / 14.66M.)
            if (run/'state.json').exists() and not pending_game:
                hold_unknown(run, 'unexpected home with checkpoint; game identity unproved')
                break
            unknown = 0; ambiguous_since = None
            say('home screen: tapping Classic'); time.sleep(1)
            sh('input', 'tap', '600', '1780'); time.sleep(4)
        else:
            if safety:
                (run/'COMBO_HOLD').write_text('unknown screen; automatic relaunch refused\n')
                say('COMBO_HOLD: unknown screen; automatic relaunch refused')
                if auto_resolve:continue
                break
            # Unknown includes ads. A force-stop here can discard a terminal
            # screen or saved game and silently carry the old combo into a new one.
            unknown += 1
            if ambiguous_since is None: ambiguous_since = time.time()
            if unknown == 1 or unknown % 5 == 0:
                (run / f'unknown-{int(time.time())}.png').write_bytes(png)
            if time.time() - ambiguous_since < 120:
                time.sleep(3); continue
            hold_unknown(run, 'screen unknown for 120s (possibly interstitial); preserve game and checkpoint',
                terminal_candidate=(run/'ending.json').exists())
            break
    if cadence_sampler is not None:cadence_sampler.close()
    say('supervisor done')


if __name__ == '__main__':
    main()
