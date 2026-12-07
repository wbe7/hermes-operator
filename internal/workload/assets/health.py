"""Health checks for the operator-managed Linux gateway in Hermes v2026.9.14."""

import json
import os
from pathlib import Path
import socket
import sys
import time


def _live_start_ticks(pid: int) -> int | None:
    if type(pid) is not int or pid < 1:
        return None
    # Field 22 counts ticks since boot. The parenthesized name can contain spaces.
    stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    if stat[0] in {'Z', 'X', 'x'}:
        return None
    return int(stat[19])


def _epoch_start(start_ticks: int) -> float | None:
    with Path('/proc/stat').open() as stat_file:
        for line in stat_file:
            if line.startswith('btime '):
                return int(line.split()[1]) + start_ticks / os.sysconf('SC_CLK_TCK')
    return None


def process_started_at(pid: int) -> float | None:
    start_ticks = _live_start_ticks(pid)
    return _epoch_start(start_ticks) if start_ticks is not None else None


def _gateway_started_at(home: Path, pid: int, start_ticks: int) -> float | None:
    """Confirm the live process still owns this gateway state."""
    if _live_start_ticks(pid) != start_ticks:
        return None
    proc = Path('/proc') / str(pid)
    argv = (proc / 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
    if (len(argv) != 7 or argv[:3] != [os.fsencode(sys.executable), b'-I', b'-c']
            or b'from hermes_cli.main import main' not in argv[3]
            or argv[4:] != [b'gateway', b'run', b'--no-supervise']):
        return None
    environment = (proc / 'environ').read_bytes().split(b'\0')
    if b'HERMES_HOME=' + os.fsencode(home) not in environment:
        return None
    return _epoch_start(start_ticks)


def _tick(home: Path, pid: int) -> bool:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(str(home / 'state' / f'gateway.loop-tick.{pid}.sock'))
        return client.recv(1) == b'1'


def healthy(home: Path, *, readiness: bool, telegram_enabled: bool = True) -> bool:
    try:
        record = json.loads((home / 'gateway_state.json').read_text())
        if record.get('gateway_state') in {None, 'stopped', 'startup_failed'}:
            return False
        pid, start_ticks = record['pid'], record['start_time']
        if type(pid) is not int or pid < 1 or type(start_ticks) is not int or start_ticks < 0:
            return False
        started_at = _gateway_started_at(home, pid, start_ticks)
        if started_at is None:
            return False

        beat = json.loads((home / 'state/gateway.heartbeat').read_text())
        age = time.monotonic() - float(beat['monotonic'])
        if (beat.get('pid') != pid or not started_at <= float(beat['start_time']) <= time.time()
                or not 0 <= age <= 90 or not beat.get('loop_tick_socket') or not _tick(home, pid)):
            return False
        if not readiness:
            return True
        if record['gateway_state'] != 'running' or record.get('session_store', {}).get('status') != 'ok':
            return False
        if not telegram_enabled:
            return True
        telegram = record.get('platforms', {}).get('telegram', {})
        return (telegram.get('state') == 'connected' and telegram.get('writer_pid') == pid
                and telegram.get('writer_start_time') == start_ticks)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        return False
