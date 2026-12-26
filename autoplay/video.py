#!/usr/bin/env python3
"""Read-only Pixel video over existing USB ADB; always retain the newest frame.

No phone app, port forwarding, input, settings, or persistent phone files.
Frame timestamps are local delivery times, not hardware capture timestamps.
"""
import dataclasses
import os
import fcntl
from pathlib import Path
import shutil
import subprocess
import threading
import time


@dataclasses.dataclass(frozen=True)
class Frame:
    sequence: int
    received_at: float
    rgb: bytes
    width: int = 1080
    height: int = 2400

    def image(self):
        from PIL import Image
        return Image.frombytes('RGB', (self.width, self.height), self.rgb)

    def array(self):
        import numpy as np
        a = np.frombuffer(self.rgb, dtype=np.uint8).reshape(self.height, self.width, 3)
        if self.width != 1080:
            # Half-size stream: nearest-neighbour upscale to the 1080x2400 layout
            # the vision code expects (validated identical on 127 saved frames).
            f = 1080 // self.width
            a = a.repeat(f, 0).repeat(f, 1)
        return a


def read_exact(stream, length):
    """Pipe reads may end at any byte, even in the middle of an RGB pixel."""
    result = bytearray(length)
    view = memoryview(result)
    offset = 0
    while offset < length:
        count = stream.readinto(view[offset:])
        if not count:
            return None
        offset += count
    return bytes(result)


class VideoStream:
    def __init__(self, adb, serial, state, ffmpeg=None, size=(1080, 2400), bit_rate='8M', source='screenrecord'):
        self.adb, self.serial = str(adb), serial
        self.source = source; self.server = self.sock = None
        self.state = Path(state)
        self.ffmpeg = ffmpeg or shutil.which('ffmpeg') or '/opt/homebrew/bin/ffmpeg'
        self.condition = threading.Condition()
        self.stop_event = threading.Event()
        self._latest = None
        self.error = None
        self.capture = self.decoder = self.thread = None
        self.logs = []
        self.lock_file = None
        self.size, self.bit_rate = size, bit_rate

    def start(self):
        if self.thread is not None:
            raise RuntimeError('video stream already started')
        self.state.mkdir(parents=True, exist_ok=True)
        self.lock_file = (self.state/'video.lock').open('a+')
        try:
            fcntl.flock(self.lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock_file.close()
            self.lock_file = None
            raise RuntimeError('video stream lock is held by another owner')
        # A second encoder adds work and may hit device encoder limits.
        try:
            check = subprocess.run([self.adb, '-s', self.serial, 'shell', 'pidof',
                                    'screenrecord'], capture_output=True, timeout=5)
            if check.stdout.strip():
                # Only our controller starts screenrecord on this phone; a leftover
                # one belongs to a controller that died. Stop it once and recheck.
                subprocess.run([self.adb, '-s', self.serial, 'shell', 'pkill', '-x', 'screenrecord'],
                               capture_output=True, timeout=5)
                time.sleep(1)
                check = subprocess.run([self.adb, '-s', self.serial, 'shell', 'pidof',
                                        'screenrecord'], capture_output=True, timeout=5)
                if check.stdout.strip():
                    raise RuntimeError('existing screenrecord process survived pkill; not starting a second stream')
            if check.returncode not in (0, 1):
                raise RuntimeError('cannot check screenrecord: '+check.stderr.decode(errors='replace')[-500:])
            self.logs = [(self.state / name).open('wb') for name in
                         ('video-adb.log', 'video-ffmpeg.log')]
            if self.source == 'scrcpy':
                return self._start_scrcpy()
            self.capture = subprocess.Popen([
                self.adb, '-s', self.serial, 'exec-out', 'screenrecord',
                '--output-format=h264', '--bit-rate', self.bit_rate, '--time-limit', '0',
                *(['--size', f'{self.size[0]}x{self.size[1]}'] if self.size != (1080, 2400) else []), '-'],
                stdout=subprocess.PIPE, stderr=self.logs[0])
            # nobuffer discards the initial IDR and produced no frames in a
            # bounded device trial. Small probe + single-thread decode is fast.
            self.decoder = subprocess.Popen([
                self.ffmpeg, '-hide_banner', '-loglevel', 'error',
                '-flags', 'low_delay', '-probesize', '32', '-analyzeduration', '0',
                '-threads', '1', '-f', 'h264', '-i', 'pipe:0', '-an',
                '-fps_mode', 'passthrough', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
                stdin=self.capture.stdout, stdout=subprocess.PIPE, stderr=self.logs[1], bufsize=0)
            self.capture.stdout.close()
            self.thread = threading.Thread(target=self._read, name='block-blast-video', daemon=True)
            self.thread.start()
            return self
        except BaseException:
            self.close()
            raise

    # scrcpy's server jar, version 5.0.1 (https://github.com/Genymobile/scrcpy/releases); set BB_SCRCPY_SERVER.
    SCRCPY_JAR = Path(os.environ.get('BB_SCRCPY_SERVER') or Path.home() / '.local/share/scrcpy-server/scrcpy-server-v5.0.1')
    SCRCPY_VERSION, SCRCPY_SCID, SCRCPY_PORT = '5.0.1', '1b1b1b1b', int(os.environ.get('BB_SCRCPY_PORT', 27183))  # emu farm: per instance

    def _start_scrcpy(self):
        """scrcpy's server (raw H.264 over an adb tunnel) with Android low-latency
        encoder hints, instead of screenrecord."""
        import socket
        adb = [self.adb, '-s', self.serial]
        remote = '/data/local/tmp/scrcpy-server.jar'
        size = subprocess.run(adb + ['shell', 'stat', '-c', '%s', remote], capture_output=True, timeout=5).stdout.strip()
        if size != str(self.SCRCPY_JAR.stat().st_size).encode():
            subprocess.run(adb + ['push', str(self.SCRCPY_JAR), remote], check=True, capture_output=True, timeout=30)
        subprocess.run(adb + ['shell', 'pkill', '-f', 'scid=' + self.SCRCPY_SCID], capture_output=True, timeout=5)
        subprocess.run(adb + ['forward', f'tcp:{self.SCRCPY_PORT}', f'localabstract:scrcpy_{self.SCRCPY_SCID}'],
                       check=True, capture_output=True, timeout=5)
        rate = str(int(float(self.bit_rate.rstrip('M')) * 1_000_000)) if self.bit_rate.endswith('M') else self.bit_rate
        self.server = subprocess.Popen(adb + ['shell',
            f'CLASSPATH={remote} app_process / com.genymobile.scrcpy.Server {self.SCRCPY_VERSION} '
            f'scid={self.SCRCPY_SCID} log_level=warn tunnel_forward=true audio=false control=false cleanup=false '
            f'raw_stream=true video_bit_rate={rate} max_fps=60 video_codec_options=latency=0,priority=0'
            + (f' max_size={max(self.size)}' if self.size != (1080, 2400) else '')],
            stdout=self.logs[0], stderr=self.logs[0])
        deadline = time.monotonic() + 8; first = b''
        while time.monotonic() < deadline:
            try:
                sock = socket.create_connection(('127.0.0.1', self.SCRCPY_PORT), timeout=2)
                sock.settimeout(3)
                first = sock.recv(65536)
                if first:
                    break
                sock.close()
            except OSError:
                pass
            time.sleep(.2)
        if not first:
            raise RuntimeError('scrcpy server did not stream')
        sock.settimeout(None); self.sock = sock
        self.capture = self.server
        self.decoder = subprocess.Popen([
            self.ffmpeg, '-hide_banner', '-loglevel', 'error',
            '-flags', 'low_delay', '-probesize', '32', '-analyzeduration', '0',
            '-threads', '1', '-f', 'h264', '-i', 'pipe:0', '-an',
            '-fps_mode', 'passthrough', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.logs[1], bufsize=0)
        def pump(data=first):
            try:
                while data:
                    self.decoder.stdin.write(data)
                    data = sock.recv(65536)
            except (OSError, ValueError):
                pass
        threading.Thread(target=pump, name='scrcpy-pump', daemon=True).start()
        self.thread = threading.Thread(target=self._read, name='block-blast-video', daemon=True)
        self.thread.start()
        return self

    def _read(self):
        sequence = 0
        try:
            # Keep draining stdout during shutdown so ffmpeg can flush and
            # terminate instead of blocking forever on a full pipe.
            while True:
                raw = read_exact(self.decoder.stdout, self.size[0] * self.size[1] * 3)
                if raw is None:
                    raise RuntimeError('video decoder closed stdout: '+self.diagnostics())
                if self.stop_event.is_set():
                    continue
                sequence += 1
                frame = Frame(sequence, time.monotonic(), raw, *self.size)
                with self.condition:
                    self._latest = frame
                    self.condition.notify_all()
        except Exception as exc:
            if not self.stop_event.is_set():
                with self.condition:
                    self.error = str(exc)
                    self.condition.notify_all()

    def get(self, after_sequence=0, after_time=0, timeout=3, max_age=.35):
        """Wait for a fresh frame beyond caller's sequence/time boundary."""
        deadline = time.monotonic() + timeout
        with self.condition:
            while True:
                if self.error:
                    raise RuntimeError(self.error)
                if self.stop_event.is_set():
                    raise RuntimeError('video stream closed')
                now = time.monotonic()
                frame = self._latest
                if (frame is not None and frame.sequence > after_sequence
                        and frame.received_at >= after_time
                        and now - frame.received_at <= max_age):
                    return frame
                remaining = deadline - now
                if remaining <= 0:
                    raise TimeoutError('no fresh video frame: '
                                       f'after_sequence={after_sequence} after_time={after_time:.6f} '
                                       f'max_age={max_age:.3f}; '+self.diagnostics())
                self.condition.wait(remaining)

    def latest(self, after_monotonic=0, after_sequence=0, timeout=.5):
        return self.get(after_sequence=after_sequence, after_time=after_monotonic, timeout=timeout)

    def diagnostics(self):
        frame = self._latest
        details = [('frame=none' if frame is None else
                    f'frame_sequence={frame.sequence} frame_age={time.monotonic()-frame.received_at:.3f}s')]
        for name, process in (('capture', self.capture), ('decoder', self.decoder)):
            details.append(f'{name}_exit={process.poll() if process is not None else "not_started"}')
        details.append(f'reader_alive={self.thread.is_alive() if self.thread is not None else False}')
        for path in (self.state/'video-adb.log', self.state/'video-ffmpeg.log'):
            try:details.append(path.name+': '+path.read_text(errors='replace')[-700:])
            except FileNotFoundError:pass
            except OSError as exc:details.append(path.name+': '+str(exc))
        return ' | '.join(details)

    def close(self):
        self.stop_event.set()
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        if self.server is not None:
            subprocess.run([self.adb, '-s', self.serial, 'shell', 'pkill', '-f', 'scid=' + self.SCRCPY_SCID],
                           capture_output=True, timeout=5)
            subprocess.run([self.adb, '-s', self.serial, 'forward', '--remove', f'tcp:{self.SCRCPY_PORT}'],
                           capture_output=True, timeout=5)
        with self.condition:
            self.condition.notify_all()
        # Only these Popen-owned host PIDs are terminated. ADB closes its
        # exec-out session, which also ends that session's phone encoder.
        for process in (self.capture, self.decoder):
            if process is not None and process.poll() is None:
                print('Stop owned video PID', process.pid, flush=True)
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    print('Kill unresponsive owned video PID', process.pid, flush=True)
                    process.kill()
                    process.wait(timeout=3)
        if self.thread is not None:
            self.thread.join(timeout=2)
        for process in (self.capture, self.decoder):
            if process is not None and process.stdout is not None:
                process.stdout.close()
        for log in self.logs:
            log.close()
        if self.capture is not None:
            # The host pipe can close a few milliseconds before Android reaps
            # its encoder. Wait for that real cleanup before releasing ownership.
            deadline = time.monotonic() + 2
            remaining = b''
            while time.monotonic() < deadline:
                try:
                    check = subprocess.run([self.adb, '-s', self.serial, 'shell',
                                            'pidof', 'screenrecord'], capture_output=True, timeout=.5)
                except (OSError, subprocess.TimeoutExpired):
                    break  # Disconnected device cannot be queried; host is closed.
                remaining = check.stdout.strip()
                if not remaining:
                    break
                time.sleep(.05)
            if remaining:
                print('Video cleanup: encoder PIDs still present:', remaining.decode(errors='replace'), flush=True)
        if self.lock_file is not None:
            self.lock_file.close()
            self.lock_file = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()
