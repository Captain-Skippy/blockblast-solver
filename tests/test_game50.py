"""Reproduce the last-deal illustration from a compact public fixture."""
import json
from itertools import permutations
from pathlib import Path
import unittest

from blockblast import Solver

FIXTURE = Path(__file__).resolve().parents[1] / 'docs/data/game50.json'


def board(rows):
    return sum(1 << i for i, cell in enumerate(''.join(rows)) if cell == '#')


def outcomes(start, pieces, shapes):
    """Independently count ordered placement sequences, clearing lines together."""
    initial = {(i % 8, i // 8) for i in range(64) if start & (1 << i)}
    lines = [{(i, j) for i in range(8)} for j in range(8)]
    lines += [{(i, j) for j in range(8)} for i in range(8)]
    choices = []
    for pid in pieces:
        shape = shapes[pid]
        choices.append([
            {(x + i, y + j) for i, j in shape}
            for x in range(8 - max(i for i, _ in shape))
            for y in range(8 - max(j for _, j in shape))
        ])

    best = complete = 0
    for order in permutations(choices):
        boards = [initial]
        for depth, placements in enumerate(order, 1):
            following = []
            for current in boards:
                for mask in placements:
                    if current.isdisjoint(mask):
                        filled = current | mask
                        cleared = set().union(*(line for line in lines if line <= filled))
                        following.append(filled - cleared)
            boards = following
            if boards:
                best = max(best, depth)
        complete += len(boards)
    return best, complete


class Game50Test(unittest.TestCase):
    def test_same_next_deal(self):
        d = json.loads(FIXTURE.read_text())
        solver = Solver('hard')
        start = board(d['start'])
        original, state = start, d['state']
        for slot, x, y in d['originalPlan']:
            original, state = solver.step(original, state, d['tray'][slot], x, y)
        self.assertEqual(original, board(d['original']))
        replay = solver.solve(start, d['tray'], d['state'], seed=4541)
        self.assertEqual(len(replay.moves), 3)
        self.assertEqual(replay.boards[-1], board(d['replay']))
        for key in ('original', 'replay'):
            self.assertEqual(outcomes(board(d[key]), d['next'], solver.shapes),
                             (d[key + 'Max'], d[key + 'Solutions']))
