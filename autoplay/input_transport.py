"""Persistent shell-UID touch helper. Only drag() requests phone input.

Protocol failure invalidates the session. No gesture is retried or replayed.
"""
from collections import deque
import math
import queue
import subprocess
import sys
import threading
import time


class InputTransportError(RuntimeError):
    pass


class InputTransport:
    START_TIMEOUT = 5.0
    RESPONSE_GRACE = 2.0
    CLOSE_TIMEOUT = 1.0

    def __init__(self, adb, serial, dex='/data/local/tmp/block-blast-input.dex'):
        if not serial or any(c.isspace() for c in str(serial)):
            raise ValueError('a single explicit device serial is required')
        # adb shell passes a remote command through a shell: restrict this path.
        if not dex.startswith('/data/local/tmp/') or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-' for c in dex):
            raise ValueError('dex must be a plain path under /data/local/tmp/')
        self._lock = threading.RLock()
        self._closed = False
        self._failed = False
        self._sequence = 0
        self._replies = queue.Queue(maxsize=64)
        self._errors = deque(maxlen=20)
        self._reader_error = None
        self._process = subprocess.Popen(
            [str(adb), '-s', str(serial), 'shell', 'CLASSPATH='+dex,
             'app_process', '/', 'BlockBlastInput', '--input'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1)
        self._threads = [threading.Thread(target=self._read_stdout, daemon=True),
                         threading.Thread(target=self._read_stderr, daemon=True)]
        for thread in self._threads:
            thread.start()
        try:
            if self._receive(self.START_TIMEOUT) != 'HELLO 1 INPUT':
                raise InputTransportError('unexpected input-helper handshake')
        except Exception:
            self._failed = True
            self.close()
            raise

    def _read_stdout(self):
        try:
            while True:
                line = self._process.stdout.readline(513)
                if not line:
                    self._replies.put_nowait(None)
                    return
                if len(line) > 512 or not line.endswith('\n'):
                    raise InputTransportError('invalid or oversized helper response')
                self._replies.put_nowait(line.strip())
        except (OSError, ValueError, queue.Full, InputTransportError) as error:
            self._reader_error = str(error)

    def _read_stderr(self):
        try:
            for line in iter(lambda: self._process.stderr.readline(4096), ''):
                self._errors.append(line.rstrip())
        except (OSError, ValueError):
            return

    def _receive(self, timeout):
        deadline = time.monotonic()+timeout
        while True:
            if self._reader_error:
                raise InputTransportError(self._reader_error)
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                raise InputTransportError('input-helper response timed out; gesture was not retried')
            try:
                line = self._replies.get(timeout=min(remaining, .05))
            except queue.Empty:
                continue
            if line is None:
                detail='; '.join(self._errors)
                raise InputTransportError('input helper closed'+(': '+detail if detail else ''))
            if line.startswith('ERROR '):
                raise InputTransportError(line)
            return line

    @staticmethod
    def _integer(value, low, high, name):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or int(value) != value or not low <= value <= high:
            raise ValueError(f'{name} must be an integer between {low} and {high}')
        return int(value)

    def drag(self, sx, sy, ex, ey, duration_ms, hold_ms=0, end_hold_ms=0, sync_moves=0):
        coords=[self._integer(v, 0, 16383, 'coordinate') for v in (sx, sy, ex, ey)]
        duration=self._integer(duration_ms, 20, 3000, 'duration_ms')
        hold=self._integer(hold_ms, 0, 2000, 'hold_ms')
        steps=max(2, min(120, math.ceil(duration/8)))
        with self._lock:
            if self._closed or self._failed:
                raise InputTransportError('input transport is closed or failed')
            self._sequence += 1
            command_id=str(self._sequence)
            extra = f' {hold} {int(end_hold_ms)} {1 if sync_moves else 0}' if (end_hold_ms or sync_moves) else (f' {hold}' if hold else '')
            command='DRAG '+command_id+' '+' '.join(map(str, coords))+f' {duration} {steps}'+extra+'\n'
            started=time.monotonic()
            try:
                self._process.stdin.write(command)
                self._process.stdin.flush()
                response=self._receive((duration+hold+end_hold_ms)/1000+self.RESPONSE_GRACE).split()
                if len(response)!=3 or response[:2]!=['DONE', command_id] or not response[2].isdigit():
                    raise InputTransportError('unexpected drag response; gesture was not retried')
                return {'id': command_id, 'duration_ms': int(response[2]),
                        'round_trip_ms': (time.monotonic()-started)*1000}
            except (OSError, ValueError, InputTransportError) as error:
                self._failed = True
                self.close()
                if isinstance(error, InputTransportError):
                    raise
                raise InputTransportError('input-helper I/O failed; gesture was not retried') from error

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._process.poll() is None:
                    self._process.stdin.write('STOP\n')
                    self._process.stdin.flush()
                self._process.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                self._process.wait(timeout=self.CLOSE_TIMEOUT)
            except subprocess.TimeoutExpired:
                print(f'Terminating owned input-helper adb PID {self._process.pid}',file=sys.stderr)
                self._process.terminate()
                try:
                    self._process.wait(timeout=self.CLOSE_TIMEOUT)
                except subprocess.TimeoutExpired:
                    print(f'Killing unresponsive owned input-helper adb PID {self._process.pid}',file=sys.stderr)
                    self._process.kill()
                    self._process.wait(timeout=self.CLOSE_TIMEOUT)
            for stream in (self._process.stdout, self._process.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
            for thread in self._threads:
                thread.join(timeout=.1)
