"""Opt-in finite per-game planner schedules. No device imports or contact."""
import hashlib
import json
import os
from pathlib import Path

ALLOWED = {'--hard-weights': 1, '--hard-crowd': 1, '--careful-hard': 0,
           '--careful-fill': 1, '--careful-drag-ms': 1}

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

class ArmSchedule:
    def __init__(self, path, planner_dir):
        self.path = Path(path).resolve()
        self.planner_dir = Path(planner_dir).resolve()
        self.data = json.loads(self.path.read_text())
        if self.data.get('version') != 1:
            raise ValueError('arm schedule version must be 1')
        self.start = self.data['start_game']
        self.order = self.data['games']
        if type(self.start) is not int or self.start < 1 or not self.order:
            raise ValueError('positive start_game and nonempty games required')
        self.profiles = {}
        for name in set(self.order):
            arm = self.data['arms'][name]
            args = list(arm.get('flags', []))
            i = 0
            while i < len(args):
                option = args[i]
                if option not in ALLOWED:
                    raise ValueError('unsupported scheduled option: ' + option)
                count = ALLOWED[option]
                if count and (i + 1 >= len(args) or args[i + 1].startswith('--')):
                    raise ValueError('missing value: ' + option)
                if option == '--hard-weights':
                    args[i + 1] = self.resolve(args[i + 1])
                i += count + 1
            lib = self.resolve(arm['library'])
            weights = self.resolve(arm['weights'])
            self.profiles[name] = dict(arm=name, library=lib, weights=weights,
                library_sha256=digest(lib), weights_sha256=digest(weights), flags=args,
                hard_weights_sha256=(digest(args[args.index('--hard-weights') + 1])
                                     if '--hard-weights' in args else None))

    def resolve(self, path):
        p = Path(path)
        p = p if p.is_absolute() else self.planner_dir / p
        p = p.resolve(strict=True)
        if not p.is_file():
            raise ValueError('not a file: ' + str(p))
        return str(p)

    def exhausted(self, game):
        return game >= self.start + len(self.order)

    def profile(self, game):
        if game < self.start:
            return None
        if self.exhausted(game):
            raise ValueError('arm schedule exhausted')
        return self.profiles[self.order[game - self.start]]

    def controller(self, game, run, default_weights, default_flags):
        profile = self.profile(game)
        if profile is None:
            return default_weights, default_flags, None
        for key in ('library', 'weights'):
            if digest(profile[key]) != profile[key + '_sha256']:
                raise ValueError('scheduled planner file changed: ' + profile[key])
        if profile['hard_weights_sha256']:
            hard = profile['flags'][profile['flags'].index('--hard-weights') + 1]
            if digest(hard) != profile['hard_weights_sha256']:
                raise ValueError('scheduled hostile weights changed: ' + hard)
        args = default_flags + profile['flags']
        receipt = dict(profile, game=game, schedule_index=game-self.start,
                       common_flags=default_flags)
        path = run / 'arm.json'
        if path.exists():
            old = json.loads(path.read_text())
            if old != receipt:
                raise ValueError('refusing to change an active game arm: ' + str(path))
        else:
            atomic_json(path, receipt)
        return profile['weights'], args, dict(os.environ, BB_LIB=profile['library'])

def atomic_json(path, value):
    path = Path(path)
    pending = path.with_name(path.name + '.next')
    pending.write_text(json.dumps(value, indent=2) + '\n')
    pending.replace(path)
