"""Exercise interactive authorization against the files used by run and resume."""
from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

from helpers import GatewayCase, cli


class AuthorizationBindingTests(GatewayCase):
    def setUp(self):
        super().setUp()
        self.profile.pop('auth_env')
        self.write_profiles()
        self.task_path = Path(self._file('task', self.task()))
        self.auth_path = Path(self._file('auth'))
        self.common = ['--task-file', str(self.task_path), '--authorization-file', str(self.auth_path),
                       '--profile', 'fake', '--profiles-file', self.profiles_path, '--state-dir', self.state]

    def authorize(self, sid=None):
        argv = ['authorize', *self.common]
        if sid:
            argv += ['--session-id', sid]
        with patch('sys.stdin', io.StringIO('yes\n')) as stdin, patch('sys.stdout', io.StringIO()) as out:
            with patch.object(stdin, 'isatty', return_value=True):
                self.assertEqual(cli.main(argv, env={'HOME': self.tmp}), 0)
        return out.getvalue()

    def execute_task(self, sid=None):
        result_path = Path(self._file('result'))
        argv = ['resume', sid] if sid else ['run']
        argv += [*self.common, '--workdir', self.repo, '--result-file', str(result_path),
                 '--audit-file', self._file('audit')]
        code = cli.main(argv, env={'HOME': self.tmp})
        return code, json.loads(result_path.read_text())

    def assert_refused(self, sid=None):
        before = len(self.server.requests)
        code, result = self.execute_task(sid)
        expected = 'SESSION_AUTHORIZATION_INVALID' if sid else 'RUN_AUTHORIZATION_INVALID'
        self.assertEqual((code, result['code']), (5, expected), result)
        self.assertEqual(len(self.server.requests), before)

    def test_run_binds_exact_task_file(self):
        self.authorize()
        for field, value in [('goal', 'Change the greeting'), ('acceptance', ['Check punctuation']),
                             ('findings', ['Missing punctuation']), ('source_sha', '0' * len(self.sha))]:
            with self.subTest(field=field):
                self.task_path.write_text(json.dumps(self.task(**{field: value})))
                self.assert_refused()
        self.task_path.write_text(json.dumps(self.task()) + '\n')
        self.assert_refused()

    def test_run_binds_profile_entry(self):
        self.authorize()
        for change in [{'base_url': self.profile['base_url'] + '/other'}, {'model': 'another-model'}]:
            with self.subTest(change=change):
                self.write_profiles(**change)
                self.assert_refused()

    def test_unchanged_run_and_changed_resume_goal(self):
        self.authorize()
        code, result = self.execute_task()
        self.assertEqual((code, result['status']), (0, 'DONE'), result)
        sid = result['session_id']
        self.assertIsNotNone(sid)
        self.auth_path = Path(self._file('resume-auth'))
        self.common[self.common.index('--authorization-file') + 1] = str(self.auth_path)
        self.authorize(sid)
        self.task_path.write_text(json.dumps(self.task(goal='Review the greeting')))
        self.assert_refused(sid)

    def test_legacy_record_and_individually_invalid_fields(self):
        legacy = self.auth_for(None, self.task())
        for field in ('task_sha256', 'profile_sha256'):
            for value in (None, False, 1, 1.5, [], {}, 'wrong'):
                with self.subTest(field=field, value=value):
                    self.auth_path.write_text(json.dumps({**legacy, field: value}))
                    self.assert_refused()
        self.auth_path.write_text(json.dumps(legacy))
        code, result = self.execute_task()
        self.assertEqual((code, result['status']), (0, 'DONE'), result)

    def test_question_escapes_instructions_and_explains_shell_access(self):
        task = self.task(allow_commands=True, acceptance=['First\nitem', 'Second\x1b[2J'],
                         findings=['One\rline', 'Two\u202e'])
        self.task_path.write_text(json.dumps(task))
        question = self.authorize()
        for item in (r'First\nitem', r'Second\x1b[2J', r'One\rline', r'Two\u202e'):
            self.assertIn(item, question)
        for item in task['acceptance'] + task['findings']:
            self.assertNotIn(item, question)
        self.assertIn('Shell commands are not limited by the listed paths.', question)

    def test_question_shows_profile_api_format(self):
        question = self.authorize()
        self.assertIn('API format:     ' + self.profile['adapter'], question)

    def test_question_lists_extra_request_field_names_without_values(self):
        self.write_profiles(request_extra={'zz_field': 'v-1', 'aa_field': 'v-2', 'beep\x1b[2J': 'v-3'})
        question = self.authorize()
        self.assertIn('Extra request fields: aa_field, beep\\x1b[2J, zz_field (names only; values are not shown)',
                      question)
        self.assertNotIn('beep\x1b[2J', question)
        for value in ('v-1', 'v-2', 'v-3'):
            self.assertNotIn(value, question)

    def test_question_says_no_extra_request_fields_when_absent(self):
        question = self.authorize()
        self.assertIn('Extra request fields: none', question)
