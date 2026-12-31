"""Tests for stop_group when killing a group is refused for an already-ended command."""
from __future__ import annotations

import subprocess
import unittest
from typing import Optional
from unittest import mock

import api_agent_gateway.tools as tools_module
from api_agent_gateway.tools import stop_group

_REFUSAL = PermissionError('Operation not permitted')


class _EndedPopen:
    """Stand-in for the process object of a command that already ended.

    Its return code stays unknown until something asks for it (poll or
    wait), which then reports 7; stop_group must be the one to ask.
    """

    def __init__(self, pid: int = 1) -> None:
        self.pid = pid
        self.returncode: Optional[int] = None
        self.poll_calls = 0
        self.wait_calls = 0

    def poll(self) -> Optional[int]:
        self.poll_calls += 1
        return 7

    def wait(self, *args: object, **kwargs: object) -> int:
        self.wait_calls += 1
        self.returncode = 7
        return 7


class StopEndedCommandTests(unittest.TestCase):
    def test_permission_error_for_ended_command_collects_the_result(self):
        # The command has ended, but this Popen object does not know it yet:
        # its return code is unknown until stop_group asks for it.
        proc = _EndedPopen()
        with mock.patch.object(tools_module.os, 'killpg', side_effect=_REFUSAL):
            stop_group(proc)
        # stop_group had to ask for the exit status itself; an implementation
        # that only read a stored return code would never have polled.
        self.assertGreaterEqual(proc.poll_calls, 1)
        self.assertEqual(proc.returncode, 7)

    def test_permission_error_for_running_command_escapes_without_waiting(self):
        # A program that waits for input the test never sends; no timeout.
        proc = subprocess.Popen(
            ['python3', '-c', 'input()'],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )
        # Cleanup ends the program this test started and collects its result
        # first, then closes the input pipe afterwards; these also run when
        # an assertion below fails, so no pipe is left open.
        self.addCleanup(proc.stdin.close)
        self.addCleanup(stop_group, proc)
        with mock.patch.object(tools_module.os, 'killpg', side_effect=_REFUSAL):
            with self.assertRaises(PermissionError):
                stop_group(proc)
        # stop_group must not have waited for the command: it is still running.
        self.assertIsNone(proc.poll())


if __name__ == '__main__':
    unittest.main()
