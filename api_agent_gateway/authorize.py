"""Interactive terminal authorization for ``gw-agent run`` and ``gw-agent resume``."""
from __future__ import annotations

import json
import os
import secrets
import sys
import time
import unicodedata
from typing import Callable, Optional, TextIO

from .contract import (EXIT_CODES, EXIT_USAGE, POLICY_REFUSED, SCHEMA_VERSION, Profile, Refusal, Task,
                       parse_profile, parse_task, read_json_file)
from .sessions import valid_id

_NAMED_ESCAPES = {'\n': '\\n', '\r': '\\r', '\t': '\\t'}


def sanitize_terminal_text(text: str) -> str:
    """Escape control and format characters so task text cannot alter terminal output."""
    out: list[str] = []
    for ch in text:
        if ch in _NAMED_ESCAPES:
            out.append(_NAMED_ESCAPES[ch])
        else:
            code = ord(ch)
            if code < 0x20 or code == 0x7f or 0x80 <= code <= 0x9f or unicodedata.category(ch) in ('Cc', 'Cf'):
                out.append(f'\\x{code:02x}' if code <= 0xff else f'\\u{code:04x}')
            else:
                out.append(ch)
    return ''.join(out)


def _format_paths(paths: list[str]) -> str:
    if not paths:
        return '(none)'
    return ', '.join(sanitize_terminal_text(p) for p in paths)


def format_summary(task: Task, profile: Profile, session_id: Optional[str] = None) -> str:
    """Format the task and profile details for human review on the terminal."""
    budgets = ', '.join(f'{sanitize_terminal_text(k)}={v}' for k, v in sorted(task.budgets.items()))
    lines = [
        'Gateway authorization request:',
        f'  Mode: {"resume" if session_id is not None else "run"}',
    ]
    if session_id is not None:
        lines.append(f'  Session ID: {sanitize_terminal_text(session_id)}')
    lines.extend([
        f'  Task ID: {sanitize_terminal_text(task.task_id)}',
        f'  Goal: {sanitize_terminal_text(task.goal)}',
        f'  Readable paths: {_format_paths(task.read_paths)}',
        f'  Writable paths: {_format_paths(task.write_paths)}',
        f'  Shell commands allowed: {"yes" if task.allow_commands else "no"}',
        f'  Data class: {sanitize_terminal_text(task.data_class)}',
        f'  Reason for sending: {sanitize_terminal_text(task.egress_basis)}',
        f'  Budgets: {budgets}',
        f'  Profile: {sanitize_terminal_text(profile.name)}',
        f'  Profile address: {sanitize_terminal_text(profile.base_url)}',
        f'  Profile model: {sanitize_terminal_text(profile.model)}',
    ])
    return '\n'.join(lines)


def write_authorization(path: str, record: dict) -> None:
    """Create a new 0600 authorization record without overwriting an existing file."""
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
    *,
    task_file: str,
    profile_name: str,
    authorization_file: str,
    profiles_path: str,
    check_profiles_file: Callable[[str], None],
    session_id: Optional[str] = None,
    clock: Callable[[], float] = time.time,
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """Validate task/profile, prompt a person on a terminal, and write an authorization record."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    err_stream = sys.stderr if stderr is None else stderr

    try:
        if session_id is not None and not valid_id(session_id):
            raise Refusal(POLICY_REFUSED, 'SESSION_NOT_FOUND')
        task_obj, raw = read_json_file(task_file, 'TASK')
        task = parse_task(task_obj, raw)
        check_profiles_file(profiles_path)
        profiles, _ = read_json_file(profiles_path, 'PROFILES')
        profile = parse_profile(profiles, profile_name)
        if task.data_class not in profile.allowed_data_classes:
            raise Refusal(POLICY_REFUSED, 'DATA_CLASS_NOT_AUTHORIZED')
    except Refusal as exc:
        print(f'gw-agent: {exc.code}', file=err_stream)
        return EXIT_CODES[exc.status]

    if os.path.lexists(authorization_file):
        print('gw-agent: authorization file already exists', file=err_stream)
        return EXIT_CODES[POLICY_REFUSED]

    if not in_stream.isatty():
        print('gw-agent: authorize requires a terminal on stdin', file=err_stream)
        return EXIT_USAGE

    print(format_summary(task, profile, session_id), file=out_stream)
    action = 'resume' if session_id is not None else 'run'
    out_stream.write(f"Authorize this {action}? Type 'yes' to continue: ")
    out_stream.flush()

    answer = in_stream.readline()
    if answer == '' or answer.strip() != 'yes':
        print('gw-agent: authorization declined', file=err_stream)
        return EXIT_CODES[POLICY_REFUSED]

    record = {
        'schema_version': SCHEMA_VERSION,
        'authorization_ref': f'gw-agent-authorize-{secrets.token_hex(8)}',
        'checked_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(clock())),
        'scope_digest': task.scope_digest(),
        'task_id': task.task_id,
        'egress_basis': task.egress_basis,
        'data_class': task.data_class,
        'profile': profile.name,
        'session_id': session_id,
    }
    try:
        write_authorization(authorization_file, record)
    except OSError as exc:
        print(f'gw-agent: cannot write authorization file: {exc}', file=err_stream)
        return EXIT_CODES[POLICY_REFUSED]

    print(f'Wrote authorization record to {authorization_file}', file=out_stream)
    return 0
