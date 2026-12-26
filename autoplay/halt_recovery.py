"""Bounded cooldown for repeated identical controller halts; no device calls."""
class HaltBackoff:
    def __init__(self):
        self.reason = None
        self.times = []
        self.level = 0

    def observe(self, reason, now):
        if reason is None or reason != self.reason:
            self.reason, self.times, self.level = reason, [], 0
        if reason is None:
            return 0
        self.times = [t for t in self.times if now - t <= 90]
        self.times.append(now)
        if len(self.times) < 3:
            return 0
        self.level += 1
        self.times = []
        return min(120, 30 * 2 ** min(self.level - 1, 2))


def halt_reason(output):
    return next((s for s in reversed(output.splitlines()) if s.startswith('HALT:')), None)
