"""Run a task against a loopback server without an API key."""
from __future__ import annotations

import json
import os

from api_agent_gateway import cli
from tests.helpers import GatewayCase, reply, tool_call


class ProfileWithoutKeyTests(GatewayCase):
    def test_run_sends_no_authorization_header(self):
        self.write_profiles(auth_env=None, context_cap_tokens=32768)
        self.server.script.append(reply(tool_call('finish', summary='Finished')))
        task = self.task()
        result_file = self._file('result')
        # Supply only HOME because the shared run helper sets a provider key.
        code = cli.main([
            'run', '--profile', 'fake', '--profiles-file', self.profiles_path,
            '--workdir', self.repo, '--state-dir', self.state,
            '--task-file', self._file('task', task),
            '--authorization-file', self._file('auth', self.auth_for(None, task)),
            '--result-file', result_file, '--audit-file', os.path.join(self.out, 'audit.jsonl'),
        ], env={'HOME': self.tmp})

        with open(result_file, encoding='utf-8') as fh:
            result = json.load(fh)
        self.assertEqual(code, 0, result)
        self.assertEqual(result['status'], 'DONE')
        self.assertTrue(self.server.headers)
        for headers in self.server.headers:
            self.assertNotIn('authorization', {name.lower() for name in headers})
