"""Interactive terminal authorization for one ``gw-agent`` run or resume."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import unicodedata
from typing import Callable, Mapping, Optional, TextIO

from .contract import (EXIT_CODES, EXIT_USAGE, POLICY_REFUSED, SCHEMA_VERSION,
                       Profile, Refusal, Task, parse_profile, parse_task, read_json_file)
from .sessions import valid_id


def _sanitize_terminal_text(value: str) -> str:
    """Escape control and format characters so task text cannot spoof terminal output."""
    out: list[str] = []
    for ch in value:
        code = ord(ch)
        if ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            out.append('\\r')
        elif ch == '\t':
            out.append('\\t')
        elif code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F or unicodedata.category(ch) in ('Cc', 'Cf', 'Cs'):
            if code <= 0xFF:
                out.append(f'\\x{code:02x}')
            elif code <= 0xFFFF:
                out.append(f'\\u{code:04x}')
            else:
                out.append(f'\\U{code:08x}')
        else:
            out.append(ch)
    return ''.join(out)


def _format_summary(task: Task, profile: Profile, session_id: Optional[str]) -> str:
    read_paths = ', '.join(_sanitize_terminal_text(p) for p in task.read_paths) or '(none)'
    write_paths = ', '.join(_sanitize_terminal_text(p) for p in task.write_paths) or '(none)'
    budgets = ', '.join(f'{k}={v}' for k, v in sorted(task.budgets.items()))
    extra_fields = sorted(profile.request_extra)
    extra = (', '.join(_sanitize_terminal_text(k) for k in extra_fields) + ' (names only; values are not shown)'
             if extra_fields else 'none')
    lines = [
        f'Mode:           {"resume" if session_id else "run"}',
        *( [f'Session ID:     {_sanitize_terminal_text(session_id)}'] if session_id else [] ),
        f'Task ID:        {_sanitize_terminal_text(task.task_id)}',
        f'Source commit:  {task.source_sha}',
        f'Goal:           {_sanitize_terminal_text(task.goal)}',
        'Acceptance:',
        *(f'  - {_sanitize_terminal_text(item)}' for item in task.acceptance),
        'Findings:',
        *(f'  - {_sanitize_terminal_text(item)}' for item in task.findings),
        f'Read paths:     {read_paths}',
        f'Write paths:    {write_paths}',
        f'Shell commands: {"allowed" if task.allow_commands else "not allowed"}',
        *(['Shell commands are not limited by the listed paths.'] if task.allow_commands else []),
        f'Test runs:      {"allowed" if task.allow_test_runs else "not allowed"}',
        f'Data class:     {_sanitize_terminal_text(task.data_class)}',
        f'Egress basis:   {_sanitize_terminal_text(task.egress_basis)}',
        f'Budgets:        {budgets}',
        f'Profile:        {_sanitize_terminal_text(profile.name)}',
        f'Address:        {_sanitize_terminal_text(profile.base_url)}',
        f'Model:          {_sanitize_terminal_text(profile.model)}',
        f'API format:     {_sanitize_terminal_text(profile.adapter)}',
        f'Extra request fields: {extra}',
    ]
    return '\n'.join(lines) + '\n'


def _write_authorization_file(path: str, record: dict) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        data = json.dumps(record, indent=2, sort_keys=True).encode('utf-8') + b'\n'
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)


def run_authorize(
    args: argparse.Namespace,
    env: Mapping[str, str],
    clock: Callable[[], float],
    *,
    check_private_file: Callable[[str], None],
    default_state_dir: Callable[[Mapping[str, str]], str],
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """Validate task/profile, show sanitized details on a terminal, and write auth record on 'yes'."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    err_stream = sys.stderr if stderr is None else stderr

    try:
        task_obj, raw = read_json_file(args.task_file, 'TASK')
        task = parse_task(task_obj, raw)
        state_dir = args.state_dir or default_state_dir(env)
        profiles_path = (args.profiles_file or env.get('GW_AGENT_PROFILES')
                         or os.path.join(state_dir, 'profiles.json'))
        check_private_file(profiles_path)
        profiles, _ = read_json_file(profiles_path, 'PROFILES')
        profile = parse_profile(profiles, args.profile)
        if task.data_class not in profile.allowed_data_classes:
            raise Refusal(POLICY_REFUSED, 'DATA_CLASS_NOT_AUTHORIZED')
        if args.session_id is not None and not valid_id(args.session_id):
            raise Refusal(POLICY_REFUSED, 'SESSION_NOT_FOUND')
        if os.path.lexists(args.authorization_file):
            raise Refusal(POLICY_REFUSED, 'AUTHORIZATION_FILE_EXISTS')
    except Refusal as exc:
        print(f'gw-agent: {exc.code}', file=err_stream)
        return EXIT_CODES[exc.status]

    if in_stream is None or not hasattr(in_stream, 'isatty') or not in_stream.isatty():
        print('gw-agent: authorization requires an interactive terminal', file=err_stream)
        return EXIT_USAGE

    out_stream.write(_format_summary(task, profile, args.session_id))
    out_stream.write('Type "yes" to authorize: ')
    out_stream.flush()

    try:
        answer = in_stream.readline()
    except (EOFError, KeyboardInterrupt):
        print('gw-agent: authorization cancelled', file=err_stream)
        return 1

    if answer == '' or answer.rstrip('\r\n') != 'yes':
        print('gw-agent: authorization not granted', file=err_stream)
        return 1

    record = {
        'schema_version': SCHEMA_VERSION,
        'authorization_ref': f'gw-agent-authorize-{secrets.token_hex(8)}',
        'checked_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(clock())),
        'scope_digest': task.scope_digest(),
        'task_sha256': task.sha256,
        'profile_sha256': profile.sha256,
        'task_id': task.task_id,
        'session_id': args.session_id,
        'egress_basis': task.egress_basis,
        'data_class': task.data_class,
        'profile': profile.name,
    }
    try:
        _write_authorization_file(args.authorization_file, record)
    except OSError as exc:
        print(f'gw-agent: cannot write authorization file ({exc})', file=err_stream)
        return EXIT_CODES[POLICY_REFUSED]
    return 0
