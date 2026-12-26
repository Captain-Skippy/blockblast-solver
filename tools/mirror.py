"""Read a bounded tail of one Game 51 log and emit only board and score data.

This read-only adapter is optional. Keep the log and the adapter off the web
server's static file path. Never serve the log itself.
"""
import argparse
import functools
import json
import math
from pathlib import Path
import time


@functools.lru_cache(maxsize=1)
def shapes():
    catalog = Path(__file__).resolve().parents[1] / 'docs/data/pieces.json'
    return {p['id']: [(x, y) for y, row in enumerate(p['shape'])
                      for x, c in enumerate(row) if c == '#']
            for p in json.loads(catalog.read_text())['pieces']}


def tray_data(row):
    """Validate the three landings before exposing any coordinates."""
    board = row['board']
    ids, plan, drags = row['ids'], row['plan'], row['drags']
    if not (type(board) is int and 0 <= board < 1 << 64 and
            len(ids) == len(plan) == len(drags) == 3 and
            all(type(i) is int and i in shapes() for i in ids) and
            sorted(p[0] for p in plan) == [0, 1, 2]):
        raise ValueError('Incomplete tray')
    for slot, x, y in plan:
        if any(type(n) is not int for n in (slot, x, y)):
            raise ValueError('Invalid placement')
        for dx, dy in shapes()[ids[slot]]:
            if not (0 <= x+dx < 8 and 0 <= y+dy < 8):
                raise ValueError('Outside board')
            cell = 1 << (8*(y+dy)+x+dx)
            if board & cell:
                raise ValueError('Overlap')
            board |= cell
        clear = 0
        for i in range(8):
            for mask in (255 << (8*i), 0x0101010101010101 << i):
                if board & mask == mask:
                    clear |= mask
        board &= ~clear
    if board != row['predicted_board']:
        raise ValueError('Unexpected end board')
    stamp = round(row['time'] * 1000) - int(row['exec_ms'])
    starts = [round(1000 * (d['down_request_mono'] - drags[0]['down_request_mono'])) for d in drags]
    durations = [int(d['helper_elapsed_ms']) for d in drags]
    if not (0 <= starts[0] < starts[1] < starts[2] <= 30000 and
            all(0 < ms < 1000 for ms in durations) and
            all(a + b <= c for a, b, c in zip(starts, durations, starts[1:]))):
        raise ValueError('Invalid timestamps')
    return stamp, {'board': str(row['board']), 'ids': ids, 'plan': plan,
                   'downMs': starts, 'dragMs': durations}


def snapshot(path, now=None):
    now = time.time() if now is None else now
    with open(path, 'rb') as f:
        start = max(0, f.seek(0, 2) - 1024*1024)
        f.seek(start)
        if start:
            f.readline()
        records = f.read(1024*1024).split(b'\n')[:-1]
    recent, times = [], []
    score = score_at = None
    previous = None
    for raw in records:
        if not raw.startswith((b'{"kind": "tray",', b'{"kind": "combo_audit",')):
            continue
        try:
            row = json.loads(raw)
            t = row['time']
            if not math.isfinite(t) or t > now + 1:
                continue
            if row['kind'] == 'combo_audit':
                crown = row.get('crown')
                if row.get('status') == 'ok' and type(crown) is int and 0 < crown < 2**53:
                    score, score_at = crown, round(t * 1000)
                continue
            times.append(t)
            if now - t > 40:
                continue
            stamp, tray = tray_data(row)
            if row['board'] != previous or (recent and stamp < recent[-1][2]):
                recent.clear()
            previous = row['predicted_board']
            recent.append((stamp, tray, stamp+tray['downMs'][-1]+tray['dragMs'][-1]))
        except (KeyError, ValueError, OverflowError, TypeError, IndexError):
            recent.clear()
            previous = None
    result = {'sampledMs': round(now*1000), 'score': score, 'scoreMs': score_at,
              'traysPerMinute': sum(t > now-60 for t in times) if times and times[0] <= now-60 else None,
              'lastMs': round(times[-1]*1000) if times else None, 'trays': []}
    if recent:
        base = result['startMs'] = recent[0][0]
        for stamp, tray, _ in recent:
            tray['downMs'] = [ms+stamp-base for ms in tray['downMs']]
            result['trays'].append(tray)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    print(json.dumps(snapshot(parser.parse_args().log), separators=(',', ':')))
