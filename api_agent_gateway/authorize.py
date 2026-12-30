"""Interactive terminal authorization for one ``gw-agent`` run or resume."""
from __future__ import annotations

import json
import os
import secrets
import stat
import sys
import time
import unicodedata
from typing import Callable, Optional, TextIO

from .contract import (
    BUDGET_LIMITS,
    EXIT_CODES,
    POLICY_REFUSED,
    SCHEMA_VERSION,
    Profile,
    Refusal,
    Task,
    parse_profile,
    parse_task,
    read_json_file,
)
from .sessions import valid_id

_CLOEXEC = getattr(os, 'O_CLOEXEC', 0)


def check_private_file(path: str) -> None:
    """The profiles file chooses base_url: it must be ours and not writable by others."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise Refusal(POLICY_REFUSED, 'PROFILES_UNREADABLE') from exc
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o022:
        raise Refusal(POLICY_REFUSED, 'PROFILES_UNSAFE')


def escape_terminal(text: str) -> str:
    """Escape control and format characters so untrusted text cannot alter terminal output."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch == '\\':
            out.append('\\\\')
        elif ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            out.append('\\r')
        elif ch == '\t':
            out.append('\\t')
        elif code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            out.append(f'\\x{code:02x}')
        elif unicodedata.category(ch) == 'Cf':
            out.append(f'\\u{code:04x}')
        else:
            out.append(ch)
    return ''.join(out)


def _format_summary(task: Task, profile: Profile, session_id: Optional[str]) -> str:
    read_paths = ', '.join(escape_terminal(p) for p in task.read_paths)
    write_paths = ', '.join(escape_terminal(p) for p in task.write_paths) if task.write_paths else '(none)'
    budgets = ', '.join(f'{k}={task.budgets[k]}' for k in BUDGET_LIMITS if k in task.budgets)
    lines = [
        f'Task ID:       {escape_terminal(task.task_id)}',
        f'Session ID:    {escape_terminal(session_id) if session_id is not None else "(new run)"}',
        f'Goal:          {escape_terminal(task.goal)}',
        f'Read paths:    {read_paths}',
        f'Write paths:   {write_paths}',
        f'Shell access:  {"yes" if task.allow_commands else "no"}',
        f'Data class:    {escape_terminal(task.data_class)}',
        f'Egress basis:  {escape_terminal(task.egress_basis)}',
        f'Budgets:       {budgets}',
        f'Profile:       {escape_terminal(profile.name)} '
        f'(model: {escape_terminal(profile.model)}, address: {escape_terminal(profile.base_url)})',
    ]
    return '\n'.join(lines) + '\n'


def _write_new_record(path: str, record: dict) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError as exc:
        raise Refusal(POLICY_REFUSED, 'AUTHORIZATION_FILE_EXISTS') from exc
    except OSError as exc:
        raise Refusal(POLICY_REFUSED, 'AUTHORIZATION_UNWRITABLE') from exc
    try:
        os.fchmod(fd, 0o600)
        data = json.dumps(record, indent=2, sort_keys=True).encode('utf-8') + b'\n'
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    except OSError as exc:
        raise Refusal(POLICY_REFUSED, 'AUTHORIZATION_UNWRITABLE') from exc
    finally:
        os.close(fd)


def run_authorize(
    *,
    authorization_file: str,
    profile_name: str,
    task_file: str,
    profiles_path: str,
    session_id: Optional[str] = None,
    clock: Callable[[], float] = time.time,
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """Validate task/profile, show escaped summary on terminal, require typed 'yes', write record."""
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr

    try:
        if session_id is not None and not valid_id(session_id):
            raise Refusal(POLICY_REFUSED, 'SESSION_NOT_FOUND')
        task_obj, raw = read_json_file(task_file, 'TASK')
        task = parse_task(task_obj, raw)
        check_private_file(profiles_path)
        profiles, _ = read_json_file(profiles_path, 'PROFILES')
        profile = parse_profile(profiles, profile_name)
        if task.data_class not in profile.allowed_data_classes:
            raise Refusal(POLICY_REFUSED, 'DATA_CLASS_NOT_AUTHORIZED')
        if os.path.lexists(authorization_file):
            raise Refusal(POLICY_REFUSED, 'AUTHORIZATION_FILE_EXISTS')
    except Refusal as exc:
        print(f'gw-agent authorize: refused ({exc.code})', file=stderr)
        return EXIT_CODES[exc.status]

    if stdin is None or not hasattr(stdin, 'isatty') or not stdin.isatty():
        print('gw-agent authorize: input must be a terminal', file=stderr)
        return EXIT_CODES[POLICY_REFUSED]

    stdout.write(_format_summary(task, profile, session_id))
    stdout.write('Type "yes" to authorize: ')
    stdout.flush()

    try:
        answer = stdin.readline()
    except OSError:
        answer = ''
    if not answer or answer.rstrip('\r\n') != 'yes':
        print('gw-agent authorize: not authorized', file=stderr)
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
        _write_new_record(authorization_file, record)
    except Refusal as exc:
        print(f'gw-agent authorize: refused ({exc.code})', file=stderr)
        return EXIT_CODES[exc.status]

    stdout.write(f'Wrote authorization record: {escape_terminal(authorization_file)}\n')
    stdout.flush()
    return 0
