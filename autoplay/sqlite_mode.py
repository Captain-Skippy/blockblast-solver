"""Opt-in: open Block Blast's databases in SQLite WAL mode at an automatic app restart.

After every placement the game rewrites its
whole statistics history and other growing keys to jsb.sqlite through Android's default
SQLiteOpenHelper settings, journal_mode=TRUNCATE + synchronous=FULL. On the Pixel's f2fs that
costs 1.4-8 bytes of flash writes per history byte per placement (storaged, games 44-46,
~36 GB/h on average) and, once the rows pass the SQLite page cache, hundreds of ms of commit
time per save. Android reads the platform defaults from shell-settable debug.sqlite.*
properties when a database connection OPENS (SQLiteGlobal); the connection keeps them for its
life. So: set the properties just before `am start`, wait until the game has opened
jsb.sqlite (dumpsys dbinfo lists its pool), then clear them again, which limits every other
app's exposure to those seconds.

WAL + synchronous=NORMAL is corruption-safe on power loss (an emulator power cut keeps the
database consistent; it may lose the last seconds of saves). synchronous=OFF is NOT offered:
it cut writes further but corrupted the database in 2 of 5 emulator power cuts.

Nothing in the game's APK, code, or data is edited. Rollback: drop the flag; the next app
start opens with the platform defaults, and SQLite converts the file back from WAL by itself.
"""
import json
import time

PACKAGE = 'com.block.juggle'
JSB = '/data/user/0/com.block.juggle/databases/jsb.sqlite'
PROFILES = {
    # Checkpoint every ~40 MB of WAL instead of Android's 100 pages, which with 2-5 MB rows
    # means a checkpoint (and two fsyncs) after every single commit.
    'wal': {'debug.sqlite.journalmode': 'WAL',
            'debug.sqlite.syncmode': 'NORMAL',
            'debug.sqlite.wal.autocheckpoint': '10000'},
}
OPEN_TIMEOUT = 60
POLL = 1.0


class SqliteModeError(ValueError):
    pass


class SqliteMode:
    """`shell(*args)` runs one adb shell command and returns its stdout (DeviceIO.shell)."""

    def __init__(self, profile, clock=time.monotonic, sleep=time.sleep, timeout=OPEN_TIMEOUT):
        if profile not in PROFILES:
            raise SqliteModeError('unknown sqlite mode ' + repr(profile))
        self.profile, self.props = profile, PROFILES[profile]
        self.clock, self.sleep, self.timeout = clock, sleep, timeout
        self.log = dict(profile=profile, props=dict(self.props))

    def apply(self, shell):
        """Before `am start`: refuse to overwrite a value someone else set, then set ours."""
        before = {k: shell('getprop', k).strip() for k in self.props}
        self.log['before'] = before
        foreign = {k: v for k, v in before.items() if v and v != self.props[k]}
        if foreign:
            raise SqliteModeError('debug.sqlite properties already set by someone else: ' + json.dumps(foreign))
        for key, value in self.props.items():
            shell('setprop', key, value)
        got = {k: shell('getprop', k).strip() for k in self.props}
        if got != self.props:
            raise SqliteModeError('setprop did not take: ' + json.dumps(got))
        self.log['set_at'] = time.time()

    def wait_open(self, shell):
        """After `am start`: True once the game's jsb.sqlite pool exists, False on timeout."""
        start = self.clock()
        while True:
            if 'Connection pool for ' + JSB + ':' in shell('dumpsys', 'dbinfo', PACKAGE):
                self.log['opened_after_s'] = round(self.clock() - start, 1)
                return True
            if self.clock() - start >= self.timeout:
                self.log['opened_after_s'] = None
                return False
            self.sleep(POLL)

    def clear(self, shell):
        """Always runs (also after a failure): restore the platform defaults for everyone else."""
        for key in self.props:
            shell('setprop', key, "''")
        left = {k: shell('getprop', k).strip() for k in self.props}
        self.log['cleared_at'] = time.time()
        self.log['after_clear'] = left
        if any(left.values()):
            raise SqliteModeError('debug.sqlite properties not cleared: ' + json.dumps(left))
