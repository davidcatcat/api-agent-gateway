"""Tests for ``gw-agent authorize`` interactive authorization command."""
from __future__ import annotations

import contextlib
import io
import json
import os
import stat
from unittest.mock import patch

from api_agent_gateway import cli
from helpers import FAKE_API_KEY, GatewayCase, reply, tool_call


class _FakeTTY(io.StringIO):
    def __init__(self, text: str = '', *, tty: bool = True):
        super().__init__(text)
        self._tty = tty
        self.read_called = False

    def isatty(self) -> bool:
        return self._tty

    def readline(self, size: int = -1) -> str:
        self.read_called = True
        return super().readline(size)


class AuthorizeCommandTests(GatewayCase):
    def _run_authorize(self, task: dict, *, stdin: _FakeTTY, session_id: str | None = None,
                       auth_path: str | None = None, profile: str = 'fake',
                       env_extra: dict | None = None) -> tuple[int, str, str, str]:
        task_path = self._file('task', task)
        if auth_path is None:
            self.counter += 1
            auth_path = os.path.join(self.out, f'auth-{self.counter}.json')
        argv = ['authorize', '--authorization-file', auth_path, '--profile', profile,
                '--task-file', task_path, '--state-dir', self.state, '--profiles-file', self.profiles_path]
        if session_id is not None:
            argv += ['--session-id', session_id]
        env = {'HOME': self.tmp}
        if env_extra:
            env.update(env_extra)
        out = io.StringIO()
        err = io.StringIO()
        with patch('sys.stdin', stdin), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv, env=env)
        return code, auth_path, out.getvalue(), err.getvalue()

    def test_yes_writes_0600_record_accepted_by_run(self):
        task = self.task(allow_commands=True)
        code, auth_path, out, _ = self._run_authorize(task, stdin=_FakeTTY('yes\n'))
        self.assertEqual(code, 0)
        self.assertEqual(stat.S_IMODE(os.stat(auth_path).st_mode), 0o600)
        for expected in (task['task_id'], task['goal'], 'src/', 'tests/test_app.py',
                         'src/app.py', 'tests/', 'allowed', task['data_class'],
                         task['egress_basis'], 'max_turns=10', 'fake',
                         self.profile['base_url'], self.profile['model']):
            self.assertIn(expected, out)

        self.server.script = [reply(tool_call('finish', summary='ok'))]
        run_code, result, _ = self.run_task(task, auth=auth_path)
        self.assertEqual((run_code, result['status']), (0, 'DONE'), result)

    def test_yes_with_session_id_accepted_by_resume(self):
        task = self.task()
        self.server.script = [reply(tool_call('finish', summary='one'))]
        _, first_result, _ = self.run_task(task)
        sid = first_result['session_id']

        code, auth_path, out, _ = self._run_authorize(task, stdin=_FakeTTY('yes\n'), session_id=sid)
        self.assertEqual(code, 0)
        self.assertIn(sid, out)
        with open(auth_path) as fh:
            record = json.load(fh)
        self.assertEqual(record['session_id'], sid)

        self.server.script = [reply(tool_call('finish', summary='two'))]
        resume_code, resume_result, _ = self.resume(sid, task, auth=auth_path)
        self.assertEqual((resume_code, resume_result['status']), (0, 'DONE'), resume_result)

    def test_non_yes_eof_and_non_tty_refuse_without_writing(self):
        task = self.task()
        for label, tty in (('no', _FakeTTY('no\n')), ('upper', _FakeTTY('YES\n')),
                           ('short', _FakeTTY('y\n')), ('empty', _FakeTTY('\n')),
                           ('eof', _FakeTTY('')), ('not_tty', _FakeTTY('yes\n', tty=False))):
            with self.subTest(case=label):
                code, auth_path, _, _ = self._run_authorize(task, stdin=tty)
                self.assertNotEqual(code, 0)
                self.assertFalse(os.path.exists(auth_path))

    def test_invalid_task_profile_or_disallowed_data_class_refused_before_question(self):
        bad_task = self.task(egress_basis=None)
        tty = _FakeTTY('yes\n')
        code, auth_path, out, _ = self._run_authorize(bad_task, stdin=tty)
        self.assertNotEqual(code, 0)
        self.assertFalse(tty.read_called)
        self.assertEqual(out, '')
        self.assertFalse(os.path.exists(auth_path))

        tty = _FakeTTY('yes\n')
        code, auth_path, out, _ = self._run_authorize(self.task(), stdin=tty, profile='missing')
        self.assertNotEqual(code, 0)
        self.assertFalse(tty.read_called)
        self.assertEqual(out, '')
        self.assertFalse(os.path.exists(auth_path))

        tty = _FakeTTY('yes\n')
        code, auth_path, out, _ = self._run_authorize(self.task(data_class='restricted'), stdin=tty)
        self.assertNotEqual(code, 0)
        self.assertFalse(tty.read_called)
        self.assertEqual(out, '')
        self.assertFalse(os.path.exists(auth_path))

    def test_profiles_file_permissions_checked_before_question(self):
        os.chmod(self.profiles_path, 0o664)
        tty = _FakeTTY('yes\n')
        code, auth_path, out, err = self._run_authorize(self.task(), stdin=tty)
        self.assertNotEqual(code, 0)
        self.assertIn('PROFILES_UNSAFE', err)
        self.assertFalse(tty.read_called)
        self.assertEqual(out, '')
        self.assertFalse(os.path.exists(auth_path))

        os.chmod(self.profiles_path, 0o644)
        code, auth_path, _, _ = self._run_authorize(self.task(), stdin=_FakeTTY('yes\n'))
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(auth_path))

    def test_existing_authorization_file_is_not_overwritten(self):
        existing = os.path.join(self.out, 'existing-auth.json')
        with open(existing, 'w') as fh:
            fh.write('KEEP_ME\n')
        tty = _FakeTTY('yes\n')
        code, _, _, _ = self._run_authorize(self.task(), stdin=tty, auth_path=existing)
        self.assertNotEqual(code, 0)
        self.assertFalse(tty.read_called)
        with open(existing) as fh:
            self.assertEqual(fh.read(), 'KEEP_ME\n')

    def test_api_key_not_read_or_shown_and_control_chars_escaped(self):
        task = self.task(
            goal='Fix bug\x1b[2J\r\nSpoofed: ok\x07\x9b',
            egress_basis='reason\x1b[31mred',
        )
        code, auth_path, out, err = self._run_authorize(
            task, stdin=_FakeTTY('yes\n'), env_extra={'GW_TEST_KEY': FAKE_API_KEY}
        )
        self.assertEqual(code, 0)
        self.assertNotIn(FAKE_API_KEY, out)
        self.assertNotIn(FAKE_API_KEY, err)
        with open(auth_path) as fh:
            self.assertNotIn(FAKE_API_KEY, fh.read())
        for raw_ctrl in ('\x1b', '\r', '\x07', '\x9b'):
            self.assertNotIn(raw_ctrl, out)
        self.assertIn('\\x1b[2J\\r\\nSpoofed: ok\\x07\\x9b', out)
        self.assertIn('reason\\x1b[31mred', out)
