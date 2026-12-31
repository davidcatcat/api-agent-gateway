"""Tests for stop_group when killing a group is refused for an already-ended command."""
from __future__ import annotations

import subprocess
import unittest
from unittest import mock

import api_agent_gateway.tools as tools_module
from api_agent_gateway.tools import stop_group

_REFUSAL = PermissionError('Operation not permitted')


class StopEndedCommandTests(unittest.TestCase):
    def test_permission_error_for_ended_command_collects_the_result(self):
        proc = subprocess.Popen(
            ['python3', '-c', 'import sys; sys.exit(7)'],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        with proc.stdout:
            # The command has ended, but its result is not collected yet.
            while proc.poll() is None:
                proc.wait()
            # Make the call that ends the group give the refusal macOS gives
            # for such a group, on every system.
            with mock.patch.object(tools_module.os, 'killpg', side_effect=_REFUSAL):
                stop_group(proc)
        self.assertEqual(proc.returncode, 7)

    def test_permission_error_for_running_command_escapes_without_waiting(self):
        proc = subprocess.Popen(
            ['python3', '-c', 'import time; time.sleep(60)'],
            start_new_session=True,
        )
        # Ends the program this test started; run after the refusal fake is
        # gone, so it uses the real kill of the group.
        self.addCleanup(stop_group, proc)
        with mock.patch.object(tools_module.os, 'killpg', side_effect=_REFUSAL):
            with self.assertRaises(PermissionError):
                stop_group(proc)
        # stop_group must not have waited for the command: it is still running.
        self.assertIsNone(proc.poll())


if __name__ == '__main__':
    unittest.main()
