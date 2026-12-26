"""Which phone to drive and which adb to use.

BB_ADB: the adb binary (default: adb on PATH). BB_SERIAL: the device serial (default: the only
device `adb devices` lists). Importing this module does not query a device.
"""
import os
import shutil
import subprocess
from pathlib import Path

ADB = Path(os.environ.get('BB_ADB') or shutil.which('adb') or 'adb')


def target():
    serial = os.environ.get('BB_SERIAL')
    if serial:
        return serial
    out = subprocess.run([str(ADB), 'devices'], capture_output=True, text=True, timeout=15).stdout
    devices = [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith('device')]
    if len(devices) != 1:
        raise RuntimeError(f'expected exactly one adb device, found {len(devices)}; set BB_SERIAL')
    return devices[0]
