"""Interactive ``gw-agent authorize`` command tests."""
from __future__ import annotations

import io
import json
import os
import stat
import time
from unittest.mock import patch

from api_agent_gateway import cli
from helpers import GatewayCase, reply, tool_call


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class AuthorizeCommandTests(GatewayCase):
    def _run_authorize(self, task_file: str, auth_file: str, *, profile: str = 'fake',
                       session_id: str | None = None, stdin: io.StringIO | None = None,
                       env: dict | None = None, clock=time.time) -> tuple[int, str, str]:
        argv = ['authorize', '--authorization-file', auth_file, '--profile', profile,
                '--task-file', task_file, '--state-dir', self.state,
                '--profiles-file', self.profiles_path]
        if session_id is not None:
            argv.extend(['--session-id', session_id])
        out = io.StringIO()
        err = io.StringIO()
        in_stream = _FakeTTY('yes\n') if stdin is None else stdin
        with patch('sys.stdin', in_stream), patch('sys.stdout', out), patch('sys.stderr', err):
            code = cli.main(argv, env={'HOME': self.tmp} if env is None else env, clock=clock)
        return code, out.getvalue(), err.getvalue()

    def test_authorize_yes_for_run_is_accepted(self):
        t = self.task()
        task_file = self._file('task', t)
        auth_file = os.path.join(self.out, 'auth-run.json')
        code, stdout, _ = self._run_authorize(task_file, auth_file)
        self.assertEqual(code, 0)
        self.assertEqual(os.stat(auth_file).st_mode & 0o777, 0o600)
        with open(auth_file) as fh:
            rec = json.load(fh)
        self.assertIsNone(rec['session_id'])
        self.assertEqual(rec['task_id'], t['task_id'])
        self.assertEqual(rec['profile'], 'fake')
        self.assertIn(t['task_id'], stdout)

        self.server.script = [reply(tool_call('finish', summary='ok'))]
        run_code, result, _ = self.run_task(t, auth=auth_file)
        self.assertEqual((run_code, result['status']), (0, 'DONE'), result)

    def test_authorize_yes_for_resume_is_accepted(self):
        t = self.task()
        self.server.script = [reply(tool_call('finish', summary='one'))]
        run_code, result, _ = self.run_task(t)
        self.assertEqual(run_code, 0)
        sid = result['session_id']

        task_file = self._file('task', t)
        auth_file = os.path.join(self.out, 'auth-resume.json')
        code, stdout, _ = self._run_authorize(task_file, auth_file, session_id=sid)
        self.assertEqual(code, 0)
        self.assertIn(sid, stdout)
        with open(auth_file) as fh:
            rec = json.load(fh)
        self.assertEqual(rec['session_id'], sid)

        self.server.script = [reply(tool_call('finish', summary='two'))]
        res_code, res_result, _ = self.resume(sid, t, auth=auth_file)
        self.assertEqual((res_code, res_result['status']), (0, 'DONE'), res_result)

    def test_non_yes_eof_and_non_tty_write_no_file(self):
        task_file = self._file('task', self.task())
        cases = [
            ('no', _FakeTTY('no\n')),
            ('y', _FakeTTY('y\n')),
            ('upper', _FakeTTY('YES\n')),
            ('blank', _FakeTTY('\n')),
            ('eof', _FakeTTY('')),
            ('non-tty', io.StringIO('yes\n')),
        ]
        for label, stream in cases:
            with self.subTest(case=label):
                auth_file = os.path.join(self.out, f'auth-{label}.json')
                code, _, _ = self._run_authorize(task_file, auth_file, stdin=stream)
                self.assertNotEqual(code, 0)
                self.assertFalse(os.path.lexists(auth_file))

    def test_invalid_task_profile_or_data_class_refused_before_prompt(self):
        bad_task = self._file('bad-task', self.task(egress_basis=''))
        good_task = self._file('good-task', self.task())
        disallowed_task = self._file('disallowed-task', self.task(data_class='restricted'))

        bad_cases = [
            ('bad-task', bad_task, 'fake', None),
            ('missing-profile', good_task, 'unknown-profile', None),
            ('disallowed-data-class', disallowed_task, 'fake', None),
            ('bad-session-id', good_task, 'fake', 'not-a-session-id'),
        ]
        for label, tf, prof, sid in bad_cases:
            with self.subTest(case=label):
                auth_file = os.path.join(self.out, f'refused-{label}.json')
                code, stdout, _ = self._run_authorize(tf, auth_file, profile=prof, session_id=sid)
                self.assertNotEqual(code, 0)
                self.assertNotIn("Type 'yes'", stdout)
                self.assertFalse(os.path.lexists(auth_file))

        os.chmod(self.profiles_path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IROTH)
        auth_file = os.path.join(self.out, 'refused-unsafe-profiles.json')
        code, stdout, _ = self._run_authorize(good_task, auth_file)
        self.assertNotEqual(code, 0)
        self.assertNotIn("Type 'yes'", stdout)
        self.assertFalse(os.path.lexists(auth_file))

    def test_existing_file_is_not_overwritten(self):
        task_file = self._file('task', self.task())
        auth_file = os.path.join(self.out, 'existing-auth.json')
        with open(auth_file, 'w') as fh:
            fh.write('do-not-overwrite')
        code, _, _ = self._run_authorize(task_file, auth_file)
        self.assertNotEqual(code, 0)
        with open(auth_file) as fh:
            self.assertEqual(fh.read(), 'do-not-overwrite')

    def test_api_key_not_read_and_control_chars_escaped(self):
        sentinel_env_val = 'not-read-env-sentinel-4419'
        t = self.task(
            goal='Fix bug\x1b[31mred\nFake: line\r\x08\x9b',
            egress_basis='owner-grant\x1b[2J\tref',
            allow_commands=True,
        )
        task_file = self._file('task', t)
        auth_file = os.path.join(self.out, 'auth-escaped.json')
        code, stdout, stderr = self._run_authorize(
            task_file, auth_file, env={'HOME': self.tmp, 'GW_TEST_KEY': sentinel_env_val}
        )
        self.assertEqual(code, 0)
        for ch in ('\x1b', '\r', '\x08', '\x9b'):
            self.assertNotIn(ch, stdout)
        self.assertIn('\\x1b', stdout)
        self.assertIn('\\n', stdout)
        self.assertIn('\\r', stdout)
        self.assertIn('\\x08', stdout)
        self.assertIn('\\x9b', stdout)
        self.assertIn('\\t', stdout)
        self.assertIn(self.profile['base_url'], stdout)
        self.assertIn(self.profile['model'], stdout)
        self.assertIn('Shell commands allowed: yes', stdout)
        self.assertIn('max_turns=10', stdout)
        self.assertNotIn(sentinel_env_val, stdout)
        self.assertNotIn(sentinel_env_val, stderr)
        with open(auth_file) as fh:
            self.assertNotIn(sentinel_env_val, fh.read())
