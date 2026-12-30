"""Tests for ``gw-agent authorize`` interactive authorization command."""
from __future__ import annotations

import contextlib
import io
import json
import os
import unittest.mock

from api_agent_gateway import cli
from helpers import GatewayCase, reply, tool_call


class _TtyInput(io.StringIO):
    def isatty(self) -> bool:
        return True


class AuthorizeCommandTests(GatewayCase):
    def _run_authorize(self, task_dict: dict, *, auth_path: str, stdin_obj, session_id=None,
                       env_extra=None) -> tuple[int, str, str]:
        task_path = self._file('task', task_dict)
        argv = ['authorize', '--authorization-file', auth_path, '--profile', 'fake',
                '--task-file', task_path, '--state-dir', self.state, '--profiles-file', self.profiles_path]
        if session_id is not None:
            argv += ['--session-id', session_id]
        env = {'HOME': self.tmp}
        if env_extra:
            env.update(env_extra)
        out = io.StringIO()
        err = io.StringIO()
        with unittest.mock.patch('sys.stdin', stdin_obj), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli.main(argv, env=env)
        return code, out.getvalue(), err.getvalue()

    def test_authorize_run_and_resume_accepted(self):
        task = self.task(allow_commands=True)
        auth_run = os.path.join(self.out, 'auth-run.json')
        code, stdout, _ = self._run_authorize(task, auth_path=auth_run, stdin_obj=_TtyInput('yes\n'))
        self.assertEqual(code, 0)
        self.assertEqual(os.stat(auth_run).st_mode & 0o777, 0o600)
        with open(auth_run) as fh:
            rec = json.load(fh)
        self.assertIsNone(rec['session_id'])
        for expected in (
            task['task_id'], task['goal'], 'src/', 'tests/test_app.py', 'src/app.py',
            'yes', task['data_class'], task['egress_basis'], 'max_turns=10',
            'fake', self.profile['model'], self.profile['base_url'],
        ):
            self.assertIn(expected, stdout)

        self.server.script = [reply(tool_call('finish', summary='one'))]
        run_code, result, _ = self.run_task(task, auth=auth_run)
        self.assertEqual((run_code, result['status']), (0, 'DONE'), result)
        sid = result['session_id']

        auth_resume = os.path.join(self.out, 'auth-resume.json')
        code2, _, _ = self._run_authorize(task, auth_path=auth_resume, stdin_obj=_TtyInput('yes\n'),
                                          session_id=sid)
        self.assertEqual(code2, 0)
        with open(auth_resume) as fh:
            self.assertEqual(json.load(fh)['session_id'], sid)
        self.server.script = [reply(tool_call('finish', summary='two'))]
        res_code, res_result, _ = self.resume(sid, task, auth=auth_resume)
        self.assertEqual((res_code, res_result['status']), (0, 'DONE'), res_result)

    def test_declined_eof_and_non_tty_write_no_record(self):
        task = self.task()
        for idx, stdin_obj in enumerate((
            _TtyInput('no\n'),
            _TtyInput('YES\n'),
            _TtyInput('y\n'),
            _TtyInput('\n'),
            _TtyInput(''),
            io.StringIO('yes\n'),  # not a terminal
        )):
            with self.subTest(idx=idx):
                auth_path = os.path.join(self.out, f'auth-decline-{idx}.json')
                code, _, _ = self._run_authorize(task, auth_path=auth_path, stdin_obj=stdin_obj)
                self.assertNotEqual(code, 0)
                self.assertFalse(os.path.lexists(auth_path))

    def test_invalid_inputs_refused_before_question(self):
        # 1. Invalid task
        bad_task = self.task(egress_basis='')
        auth_1 = os.path.join(self.out, 'auth-bad-task.json')
        code1, out1, _ = self._run_authorize(bad_task, auth_path=auth_1, stdin_obj=_TtyInput('yes\n'))
        self.assertNotEqual(code1, 0)
        self.assertEqual(out1, '')
        self.assertFalse(os.path.lexists(auth_1))

        # 2. Disallowed data_class
        disallowed = self.task(data_class='restricted-customer')
        auth_2 = os.path.join(self.out, 'auth-bad-class.json')
        code2, out2, _ = self._run_authorize(disallowed, auth_path=auth_2, stdin_obj=_TtyInput('yes\n'))
        self.assertNotEqual(code2, 0)
        self.assertEqual(out2, '')
        self.assertFalse(os.path.lexists(auth_2))

        # 3. Missing profile
        auth_3 = os.path.join(self.out, 'auth-bad-profile.json')
        task_path = self._file('task', self.task())
        out3 = io.StringIO()
        err3 = io.StringIO()
        with unittest.mock.patch('sys.stdin', _TtyInput('yes\n')), \
                contextlib.redirect_stdout(out3), \
                contextlib.redirect_stderr(err3):
            code3 = cli.main(
                ['authorize', '--authorization-file', auth_3, '--profile', 'no-such-profile',
                 '--task-file', task_path, '--state-dir', self.state, '--profiles-file', self.profiles_path],
                env={'HOME': self.tmp},
            )
        self.assertNotEqual(code3, 0)
        self.assertEqual(out3.getvalue(), '')
        self.assertFalse(os.path.lexists(auth_3))

    def test_existing_file_not_overwritten(self):
        auth_path = os.path.join(self.out, 'existing-auth.json')
        with open(auth_path, 'w') as fh:
            fh.write('keep-existing\n')
        code, _, _ = self._run_authorize(self.task(), auth_path=auth_path, stdin_obj=_TtyInput('yes\n'))
        self.assertNotEqual(code, 0)
        with open(auth_path) as fh:
            self.assertEqual(fh.read(), 'keep-existing\n')

    def test_api_key_not_read_and_control_chars_escaped(self):
        sentinel = 'SENTINEL_UNREAD_ENV_VALUE'
        task = self.task(
            goal='Fix\x1b[31mbug\x1b[0m\r\nnow\x08\x9b\u202e',
            egress_basis='grant\x1b[2Jref\t1',
        )
        auth_path = os.path.join(self.out, 'auth-ctrl.json')
        code, stdout, stderr = self._run_authorize(
            task, auth_path=auth_path, stdin_obj=_TtyInput('yes\n'),
            env_extra={'GW_TEST_KEY': sentinel},
        )
        self.assertEqual(code, 0)
        self.assertNotIn(sentinel, stdout)
        self.assertNotIn(sentinel, stderr)
        for raw_ctrl in ('\x1b', '\r', '\x08', '\x9b', '\u202e'):
            self.assertNotIn(raw_ctrl, stdout)
        for escaped in ('\\x1b', '\\r', '\\n', '\\x08', '\\x9b', '\\u202e', '\\t'):
            self.assertIn(escaped, stdout)
