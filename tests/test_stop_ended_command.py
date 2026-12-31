"""Tests for stop_group when killing a group is refused for an already-ended command."""
from __future__ import annotations

import subprocess
import unittest

import api_agent_gateway.tools as tools_module
from api_agent_gateway.tools import stop_group


def _refuse(_pid: int, _sig: int) -> None:
    raise PermissionError('Operation not permitted')


class StopEndedCommandTests(unittest.TestCase):
    def test_permission_error_for_ended_command_collects_the_result(self):
        proc = subprocess.Popen(
            ['python3', '-c', 'import sys; sys.exit(7)'],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        with proc.stdout:
            while proc.poll() is None:
                proc.wait()
            real_killpg = tools_module.os.killpg
            self.addCleanup(setattr, tools_module.os, 'killpg', real_killpg)
            # Make the call that ends the group give the refusal macOS gives
            # for a just-ended group whose result is uncollected, on every
            # system.
            tools_module.os.killpg = _refuse
            stop_group(proc)
        self.assertEqual(proc.returncode, 7)

    def test_permission_error_for_running_command_escapes_without_waiting(self):
        proc = subprocess.Popen(
            ['python3', '-c', 'import time; time.sleep(60)'],
            start_new_session=True,
        )
        real_killpg = tools_module.os.killpg
        self.addCleanup(setattr, tools_module.os, 'killpg', real_killpg)
        tools_module.os.killpg = _refuse
        with self.assertRaises(PermissionError):
            stop_group(proc)
        # stop_group must not have waited for the command: it is still
        # running, and only the real kill of its group may end it.
        self.assertIsNone(proc.poll())
        self.addCleanup(stop_group, proc)


if __name__ == '__main__':
    unittest.main()
