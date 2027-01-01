"""Tests for ``gw-agent setup``."""
from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import unittest
from unittest import mock

from api_agent_gateway import cli
from api_agent_gateway.contract import parse_profile
from tests.helpers import GatewayCase


class SetupCommandTests(GatewayCase):
    def _run_setup(self, argv: list[str], *, stdin_text: str = '', env: dict[str, str] | None = None) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        in_stream = io.StringIO(stdin_text)
        run_env = {'HOME': self.tmp} if env is None else env
        with mock.patch('sys.stdin', in_stream), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['setup', *argv], env=run_env)
        return code, out.getvalue(), err.getvalue()

    def test_creates_new_profiles_file_mode_0600_and_parseable(self):
        target = os.path.join(self.tmp, 'new-state', 'profiles.json')
        code, _, err = self._run_setup([
            '--profiles-file', target,
            '--profile', 'primary',
            '--adapter', 'openai-chat-tools',
            '--base-url', 'https://api.example.invalid/v1',
            '--model', 'example-model',
            '--auth-env', 'GW_PROVIDER_ENV_NAME',
            '--context-cap-tokens', '65536',
            '--max-output-tokens', '4096',
            '--allowed-data-classes', 'synthetic,internal-code',
        ])
        self.assertEqual(code, 0, err)
        st = os.stat(target)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        with open(target, 'r', encoding='utf-8') as fh:
            doc = json.load(fh)
        parsed = parse_profile(doc, 'primary')
        self.assertEqual(parsed.auth_env, 'GW_PROVIDER_ENV_NAME')
        self.assertEqual(parsed.allowed_data_classes, ['synthetic', 'internal-code'])
        self.assertEqual(parsed.context_cap_tokens, 65536)
        self.assertEqual(parsed.max_output_tokens, 4096)

    def _setup_url(self, target, url, *options):
        return self._run_setup([
            '--profiles-file', target, '--profile', 'vpn',
            '--adapter', 'openai-chat-tools', '--base-url', url,
            '--model', 'example-model', '--no-auth-env',
            '--context-cap-tokens', '65536', '--max-output-tokens', '4096',
            '--allowed-data-classes', 'synthetic', *options,
        ])

    def test_http_allow_host_repeats_and_profile_parses(self):
        target = os.path.join(self.tmp, 'vpn.json')
        url = 'http://10.23.45.67:8080/v1'
        code, _, err = self._setup_url(target, url, '--http-allow-host', '10.23.45.67',
                                       '--http-allow-host', 'backup.example.invalid')
        self.assertEqual(code, 0, err)
        with open(target, encoding='utf-8') as fh:
            doc = json.load(fh)
        self.assertEqual(doc['profiles']['vpn']['http_allow_hosts'],
                         ['10.23.45.67', 'backup.example.invalid'])
        self.assertEqual(parse_profile(doc, 'vpn').base_url, url)

    def test_unlisted_http_host_requires_explicit_option(self):
        target = os.path.join(self.tmp, 'unlisted.json')
        for options in ([], ['--http-allow-host', '10.23.45.68']):
            with self.subTest(options=options):
                code, _, err = self._setup_url(target, 'http://10.23.45.67/v1', *options)
                self.assertNotEqual(code, 0)
                self.assertIn('--http-allow-host', err)
                self.assertIn('plain http is unencrypted', err.lower())
                self.assertFalse(os.path.exists(target))

    def test_public_http_ip_refused_even_when_listed(self):
        target = os.path.join(self.tmp, 'public.json')
        # TEST-NET-3 stands in for an address outside the permitted networks.
        code, _, err = self._setup_url(target, 'http://203.0.113.42/v1',
                                       '--http-allow-host', '203.0.113.42')
        self.assertNotEqual(code, 0)
        self.assertIn('PROFILE_INVALID', err)
        self.assertNotIn('--http-allow-host', err)
        self.assertFalse(os.path.exists(target))

    def test_default_profile_omits_http_allow_hosts(self):
        target = os.path.join(self.tmp, 'default.json')
        code, _, err = self._setup_url(target, 'https://api.example.invalid/v1')
        self.assertEqual(code, 0, err)
        with open(target, encoding='utf-8') as fh:
            self.assertNotIn('http_allow_hosts', json.load(fh)['profiles']['vpn'])

    def test_messages_by_flags_and_prompts(self):
        self._check_format('anthropic-messages')

    def test_gemini_by_flags_and_prompts(self):
        self._check_format('gemini-generate-content')

    def _check_format(self, adapter):
        options = ['--profile', '--adapter', '--base-url', '--model', '--auth-env',
                   '--context-cap-tokens', '--max-output-tokens', '--allowed-data-classes']
        values = ['messages', adapter, self.profile['base_url'], 'example-model',
                  'GW_PROVIDER_ENV_NAME', '65536', '4096', 'synthetic']
        flags = [item for pair in zip(options, values) for item in pair]
        for name, args, answers in [('flags', flags, ''), ('questions', [], '\n'.join(values) + '\n')]:
            target = os.path.join(self.tmp, name + '.json')
            code, _, err = self._run_setup(['--profiles-file', target, *args], stdin_text=answers)
            self.assertEqual(code, 0, err)
            with open(target, encoding='utf-8') as fh:
                parsed = parse_profile(json.load(fh), 'messages')
            self.assertEqual(parsed.adapter, adapter)
            self.assertEqual(parsed.base_url, self.profile['base_url'])
            self.assertEqual(parsed.auth_env, 'GW_PROVIDER_ENV_NAME')

    def test_adds_profile_alongside_existing_without_changing_existing(self):
        os.chmod(self.profiles_path, 0o600)
        with open(self.profiles_path, 'r', encoding='utf-8') as fh:
            before = json.load(fh)

        code, _, err = self._run_setup([
            '--profiles-file', self.profiles_path,
            '--profile', 'local',
            '--adapter', 'openai-chat-tools',
            '--base-url', 'http://127.0.0.1:8080/v1',
            '--model', 'local-model',
            '--no-auth-env',
            '--context-cap-tokens', '32768',
            '--max-output-tokens', '2048',
            '--allowed-data-classes', 'synthetic',
        ])
        self.assertEqual(code, 0, err)
        with open(self.profiles_path, 'r', encoding='utf-8') as fh:
            after = json.load(fh)
        self.assertEqual(after['profiles']['fake'], before['profiles']['fake'])
        self.assertIsNone(parse_profile(after, 'local').auth_env)
        self.assertEqual(parse_profile(after, 'fake').model, 'fake-model')

    def test_prompts_for_missing_options_and_optional_auth_env(self):
        target = os.path.join(self.tmp, 'prompted.json')
        answers = '\n'.join([
            'prompted-profile',
            '',  # default adapter openai-chat-tools
            'http://127.0.0.1:9000/v1',
            'local-qwen',
            '',  # optional auth_env omitted
            '16384',
            '1024',
            'synthetic, internal-code',
        ]) + '\n'
        code, out, err = self._run_setup(['--profiles-file', target], stdin_text=answers)
        self.assertEqual(code, 0, err)
        self.assertIn('ONLY the variable name', out)
        with open(target, 'r', encoding='utf-8') as fh:
            doc = json.load(fh)
        parsed = parse_profile(doc, 'prompted-profile')
        self.assertIsNone(parsed.auth_env)
        self.assertEqual(parsed.allowed_data_classes, ['synthetic', 'internal-code'])

    def test_refuses_existing_profile_without_replace_and_allows_with_replace(self):
        os.chmod(self.profiles_path, 0o600)
        with open(self.profiles_path, 'rb') as fh:
            before_bytes = fh.read()

        base_args = [
            '--profiles-file', self.profiles_path,
            '--profile', 'fake',
            '--adapter', 'openai-chat-tools',
            '--base-url', 'https://api.example.invalid/v1',
            '--model', 'replaced-model',
            '--no-auth-env',
            '--context-cap-tokens', '65536',
            '--max-output-tokens', '4096',
            '--allowed-data-classes', 'synthetic',
        ]
        code, _, _ = self._run_setup(base_args)
        self.assertNotEqual(code, 0)
        with open(self.profiles_path, 'rb') as fh:
            self.assertEqual(fh.read(), before_bytes)

        code, _, err = self._run_setup([*base_args, '--replace'])
        self.assertEqual(code, 0, err)
        with open(self.profiles_path, 'r', encoding='utf-8') as fh:
            doc = json.load(fh)
        self.assertEqual(parse_profile(doc, 'fake').model, 'replaced-model')

    def test_refuses_invalid_auth_env_without_repeating_value(self):
        target = os.path.join(self.tmp, 'bad-env.json')
        bad_name = 'not-a-valid-env-name-991'
        code, out, err = self._run_setup([
            '--profiles-file', target,
            '--profile', 'bad',
            '--adapter', 'openai-chat-tools',
            '--base-url', 'https://api.example.invalid/v1',
            '--model', 'example-model',
            '--auth-env', bad_name,
            '--context-cap-tokens', '65536',
            '--max-output-tokens', '4096',
            '--allowed-data-classes', 'synthetic',
        ])
        self.assertNotEqual(code, 0)
        self.assertNotIn(bad_name, out)
        self.assertNotIn(bad_name, err)
        self.assertFalse(os.path.exists(target))

    def test_refuses_invalid_values_and_leaves_existing_file_unchanged(self):
        os.chmod(self.profiles_path, 0o600)
        with open(self.profiles_path, 'rb') as fh:
            before_bytes = fh.read()

        invalid_cases = [
            ['--base-url', 'http://example.invalid/v1'],
            ['--max-output-tokens', '65536'],
            ['--adapter', 'text-tools'],
            ['--allowed-data-classes', ''],
        ]
        for extra in invalid_cases:
            args = [
                '--profiles-file', self.profiles_path,
                '--profile', 'another',
                '--adapter', 'openai-chat-tools',
                '--base-url', 'https://api.example.invalid/v1',
                '--model', 'example-model',
                '--no-auth-env',
                '--context-cap-tokens', '65536',
                '--max-output-tokens', '4096',
                '--allowed-data-classes', 'synthetic',
                *extra,
            ]
            code, _, _ = self._run_setup(args)
            self.assertNotEqual(code, 0)
            with open(self.profiles_path, 'rb') as fh:
                self.assertEqual(fh.read(), before_bytes)

    def test_refuses_unsafe_malformed_or_unreadable_existing_file(self):
        # Unsafe permissions (group/other writable)
        os.chmod(self.profiles_path, 0o622)
        with open(self.profiles_path, 'rb') as fh:
            before_bytes = fh.read()
        args = [
            '--profiles-file', self.profiles_path,
            '--profile', 'second',
            '--adapter', 'openai-chat-tools',
            '--base-url', 'https://api.example.invalid/v1',
            '--model', 'example-model',
            '--no-auth-env',
            '--context-cap-tokens', '65536',
            '--max-output-tokens', '4096',
            '--allowed-data-classes', 'synthetic',
        ]
        code, _, _ = self._run_setup(args)
        self.assertNotEqual(code, 0)
        with open(self.profiles_path, 'rb') as fh:
            self.assertEqual(fh.read(), before_bytes)

        # Malformed JSON
        malformed = os.path.join(self.tmp, 'malformed.json')
        with open(malformed, 'w', encoding='utf-8') as fh:
            fh.write('{not json')
        os.chmod(malformed, 0o600)
        code, _, _ = self._run_setup(['--profiles-file', malformed, *args[2:]])
        self.assertNotEqual(code, 0)
        with open(malformed, 'r', encoding='utf-8') as fh:
            self.assertEqual(fh.read(), '{not json')

        # Symlink target
        link_path = os.path.join(self.tmp, 'link.json')
        os.symlink(self.profiles_path, link_path)
        code, _, _ = self._run_setup(['--profiles-file', link_path, *args[2:]])
        self.assertNotEqual(code, 0)

        # Unreadable (directory)
        dir_target = os.path.join(self.tmp, 'dir-as-file')
        os.mkdir(dir_target)
        code, _, _ = self._run_setup(['--profiles-file', dir_target, *args[2:]])
        self.assertNotEqual(code, 0)

    def test_atomic_replace_preserves_old_content_on_failure(self):
        os.chmod(self.profiles_path, 0o600)
        with open(self.profiles_path, 'rb') as fh:
            before_bytes = fh.read()
        with mock.patch('api_agent_gateway.profile_setup.os.replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self._run_setup([
                    '--profiles-file', self.profiles_path,
                    '--profile', 'second',
                    '--adapter', 'openai-chat-tools',
                    '--base-url', 'https://api.example.invalid/v1',
                    '--model', 'example-model',
                    '--no-auth-env',
                    '--context-cap-tokens', '65536',
                    '--max-output-tokens', '4096',
                    '--allowed-data-classes', 'synthetic',
                ])
        with open(self.profiles_path, 'rb') as fh:
            self.assertEqual(fh.read(), before_bytes)
        leftovers = [name for name in os.listdir(self.tmp) if name.startswith('.profiles.json.')]
        self.assertEqual(leftovers, [])


if __name__ == '__main__':  # pragma: no cover
    unittest.main()
