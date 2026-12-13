import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from health import healthy


class ProbeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.state = self.home / 'state'
        self.state.mkdir()
        self.record = {
            'pid': 42,
            'start_time': 100,
            'gateway_state': 'running',
            'session_store': {'status': 'ok'},
            'platforms': {
                'telegram': {'state': 'connected', 'writer_pid': 42, 'writer_start_time': 100},
            },
            'updated_at': '2000-01-01T00:00:00Z',
        }
        self.beat = {
            'pid': 42, 'start_time': 100, 'monotonic': time.monotonic(), 'loop_tick_socket': True,
        }

    def write_state(self):
        (self.home / 'gateway_state.json').write_text(json.dumps(self.record))
        (self.state / 'gateway.heartbeat').write_text(json.dumps(self.beat))

    def test_live_does_not_load_upstream_gateway_status(self):
        self.write_state()
        import health
        probe = Path(health.__file__).with_name('probe.py')
        with patch.dict(sys.modules, {'gateway': None, 'gateway.status': None, 'agent': None, 'hermes_cli': None}), \
                patch.object(sys, 'path', sys.path.copy()), \
                patch('health._gateway_started_at', return_value=99), \
                patch('health._tick', return_value=True):
            check = runpy.run_path(str(probe))['healthy']
            self.assertTrue(check(self.home, readiness=False))
            self.assertTrue(check(self.home, readiness=True))

    def test_idle_snapshot_and_remote_outage_do_not_break_liveness(self):
        with patch('health._gateway_started_at', return_value=99), patch('health._tick', return_value=True):
            self.record['platforms']['telegram']['state'] = 'retrying'
            self.write_state()
            self.assertTrue(healthy(self.home, readiness=False))
            self.assertFalse(healthy(self.home, readiness=True))
            self.record['platforms']['telegram'].update(state='connected', writer_start_time=99)
            self.write_state()
            self.assertFalse(healthy(self.home, readiness=True))

    def test_running_gateway_without_telegram_can_be_ready(self):
        with patch('health._gateway_started_at', return_value=99), patch('health._tick', return_value=True):
            self.record['platforms'] = {}
            self.write_state()
            self.assertTrue(healthy(self.home, readiness=True, telegram_enabled=False))
            self.assertFalse(healthy(self.home, readiness=True, telegram_enabled=True))
            self.record['session_store']['status'] = 'error'
            self.write_state()
            self.assertFalse(healthy(self.home, readiness=True, telegram_enabled=False))
            self.assertTrue(healthy(self.home, readiness=False))

    def test_missing_or_malformed_state_fails_closed(self):
        self.assertFalse(healthy(self.home, readiness=False))
        for raw in ('[]', 'null', '{', '{"gateway_state":"running","pid":true,"start_time":100}'):
            with self.subTest(raw=raw):
                (self.home / 'gateway_state.json').write_text(raw)
                self.assertFalse(healthy(self.home, readiness=False))

    def test_stale_heartbeat_and_unresponsive_socket_fail_liveness(self):
        with patch('health._gateway_started_at', return_value=99):
            original = self.beat
            for beat in (
                {'monotonic': time.monotonic() - 91}, {'monotonic': time.monotonic() + 5},
                {'pid': 43}, {'start_time': 98}, {'loop_tick_socket': False},
            ):
                with self.subTest(beat=beat), patch('health._tick') as tick:
                    self.beat = {**original, **beat}
                    self.write_state()
                    self.assertFalse(healthy(self.home, readiness=False))
                    tick.assert_not_called()
            self.beat = original
            self.write_state()
            self.assertFalse(healthy(self.home, readiness=False))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'requires Linux process metadata')
    def test_real_gateway_identity_and_socket(self):
        env = {**os.environ, 'HERMES_HOME': str(self.home)}
        command = [
            sys.executable, '-I', '-c', 'import time; time.sleep(30) # from hermes_cli.main import main',
            'gateway', 'run', '--no-supervise',
        ]
        with subprocess.Popen(command, env=env) as gateway:
            try:
                stat = Path(f'/proc/{gateway.pid}/stat')
                start_ticks = int(stat.read_text().rsplit(')', 1)[1].split()[19])
                self.record.update(pid=gateway.pid, start_time=start_ticks)
                self.beat.update(pid=gateway.pid, start_time=time.time(), monotonic=time.monotonic())
                self.write_state()
                with socket.socket(socket.AF_UNIX) as server:
                    server.bind(str(self.state / f'gateway.loop-tick.{gateway.pid}.sock'))
                    server.listen()
                    server.settimeout(2)
                    replies = []

                    def reply():
                        try:
                            with server.accept()[0] as connection:
                                connection.sendall(b'1')
                            replies.append(True)
                        except OSError:
                            replies.append(False)

                    worker = threading.Thread(target=reply)
                    worker.start()
                    try:
                        self.assertTrue(healthy(self.home, readiness=True, telegram_enabled=False))
                    finally:
                        worker.join(3)
                    self.assertEqual(replies, [True])
                    self.record['start_time'] += 1
                    self.write_state()
                    self.assertFalse(healthy(self.home, readiness=False), 'reused PID accepted')
            finally:
                gateway.terminate()
