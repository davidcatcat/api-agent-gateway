"""Interactive and option-driven ``gw-agent setup`` for profiles.json."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import secrets
import sys
from typing import Any, Callable, Mapping, Optional, TextIO
from urllib.parse import urlsplit

from .audit import is_int
from .contract import (
    _ENV_NAME,
    EXIT_CODES,
    MAX_JSON_FILE,
    MAX_SESSION_EXPIRY_HOURS,
    POLICY_REFUSED,
    SCHEMA_VERSION,
    Refusal,
    _loopback,
    _private_or_link_local,
    _valid_http_allow_host,
    parse_profile,
    read_json_file,
)

_CLOEXEC = getattr(os, 'O_CLOEXEC', 0)


def _prompt(stdin: TextIO, stdout: TextIO, label: str, *, default: Optional[str] = None) -> str:
    suffix = f' [{default}]' if default is not None else ''
    stdout.write(f'{label}{suffix}: ')
    stdout.flush()
    line = stdin.readline()
    if line == '':
        raise Refusal(POLICY_REFUSED, 'SETUP_INPUT_EOF', 'unexpected end of input')
    value = line.rstrip('\r\n').strip()
    if not value and default is not None:
        return default
    return value


def _parse_strict_int(raw: str, field: str) -> int:
    if not raw or not raw.isascii() or not raw.isdigit():
        raise Refusal(POLICY_REFUSED, 'PROFILE_INVALID', f'{field} must be a positive integer')
    return int(raw)


def _parse_data_classes(items: list[str]) -> list[str]:
    classes: list[str] = []
    for item in items:
        for part in item.split(','):
            cleaned = part.strip()
            if not cleaned:
                raise Refusal(POLICY_REFUSED, 'PROFILE_INVALID', 'allowed data classes must be non-empty')
            classes.append(cleaned)
    if not classes:
        raise Refusal(POLICY_REFUSED, 'PROFILE_INVALID', 'at least one allowed data class is required')
    return classes


def _load_existing(profiles_path: str, check_private_file: Callable[[str], None]) -> Optional[dict[str, Any]]:
    try:
        os.lstat(profiles_path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refusal(POLICY_REFUSED, 'PROFILES_UNREADABLE') from exc
    check_private_file(profiles_path)
    doc, _ = read_json_file(profiles_path, 'PROFILES')
    if (not isinstance(doc, dict) or not is_int(doc.get('schema_version'), SCHEMA_VERSION)
            or not isinstance(doc.get('profiles'), dict)):
        raise Refusal(POLICY_REFUSED, 'PROFILES_INVALID')
    return doc


def _atomic_write_profiles(profiles_path: str, doc: dict[str, Any]) -> None:
    data = json.dumps(doc, indent=2, sort_keys=True).encode('utf-8') + b'\n'
    if len(data) > MAX_JSON_FILE:
        raise Refusal(POLICY_REFUSED, 'PROFILES_INVALID', 'profiles file exceeds maximum size')
    abs_path = os.path.abspath(profiles_path)
    dir_path = os.path.dirname(abs_path) or '.'
    name = os.path.basename(abs_path)
    os.makedirs(dir_path, mode=0o700, exist_ok=True)
    tmp = os.path.join(dir_path, f'.{name}.{secrets.token_hex(6)}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.close(fd)
    try:
        os.replace(tmp, abs_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _resolve_auth_env(args: argparse.Namespace, stdin: TextIO, stdout: TextIO) -> Optional[str]:
    if getattr(args, 'no_auth_env', False):
        return None
    if args.auth_env is not None:
        if args.auth_env == '':
            return None
        raw = args.auth_env.strip()
    else:
        raw = _prompt(
            stdin,
            stdout,
            'API key environment variable name (optional, press Enter for none; '
            'enter ONLY the variable name, never the API key itself)',
            default='',
        )
        if not raw:
            return None
    if not _ENV_NAME.fullmatch(raw):
        # Never repeat the invalid value in output in case a key was pasted.
        raise Refusal(
            POLICY_REFUSED,
            'INVALID_AUTH_ENV',
            'invalid environment variable name; enter only a variable name like OPENAI_API_KEY, not a key',
        )
    return raw


def _http_hint(base_url: str, hosts: list[str]) -> str:
    try:
        parts = urlsplit(base_url)
    except ValueError:
        return ''
    host = parts.hostname
    if (parts.scheme != 'http' or not host or _loopback(host) or not _valid_http_allow_host(host)
            or parts.username is not None or '?' in base_url or '#' in base_url):
        return ''
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass  # VPN hostnames need no DNS lookup.
    else:
        if not _private_or_link_local(host):
            return 'Plain HTTP to this IP address is refused. Use HTTPS.'
    if host not in hosts:
        return ('Plain HTTP is unencrypted. Use HTTPS or explicitly allow the VPN host '
                'with --http-allow-host HOST (without the port).')
    return ''


def run_setup(
    args: argparse.Namespace,
    env: Mapping[str, str],
    *,
    check_private_file: Callable[[str], None],
    default_state_dir: Callable[[Mapping[str, str]], str],
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """Add one profile to profiles.json, prompting for missing options."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    err_stream = sys.stderr if stderr is None else stderr

    state_dir = args.state_dir or default_state_dir(env)
    profiles_path = args.profiles_file or env.get('GW_AGENT_PROFILES') or os.path.join(state_dir, 'profiles.json')

    try:
        existing_doc = _load_existing(profiles_path, check_private_file)

        profile_name = args.profile if args.profile is not None else _prompt(in_stream, out_stream, 'Profile name')
        profile_name = profile_name.strip()
        if not profile_name:
            raise Refusal(POLICY_REFUSED, 'PROFILE_INVALID', 'profile name must be non-empty')

        if existing_doc is not None and profile_name in existing_doc['profiles'] and not args.replace:
            raise Refusal(POLICY_REFUSED, 'PROFILE_EXISTS', f'profile {profile_name!r} already exists (use --replace)')

        adapter = args.adapter if args.adapter is not None else _prompt(
            in_stream, out_stream, 'API format (openai-chat-tools, anthropic-messages or gemini-generate-content)',
            default='openai-chat-tools'
        )
        base_url = args.base_url if args.base_url is not None else _prompt(
            in_stream, out_stream, 'API base URL (e.g. https://api.example.com/v1)'
        )
        model = args.model if args.model is not None else _prompt(in_stream, out_stream, 'Model name')
        auth_env = _resolve_auth_env(args, in_stream, out_stream)

        if args.context_cap_tokens is not None:
            context_cap_tokens = args.context_cap_tokens
        else:
            context_cap_tokens = _parse_strict_int(
                _prompt(in_stream, out_stream, 'Context window limit (tokens, e.g. 131072)'),
                'context_cap_tokens',
            )

        if args.max_output_tokens is not None:
            max_output_tokens = args.max_output_tokens
        else:
            max_output_tokens = _parse_strict_int(
                _prompt(in_stream, out_stream, 'Max output tokens (e.g. 16384)'),
                'max_output_tokens',
            )

        if args.allowed_data_classes is not None:
            allowed_data_classes = _parse_data_classes(args.allowed_data_classes)
        else:
            raw_classes = _prompt(
                in_stream, out_stream, 'Allowed data classes (comma-separated, e.g. synthetic,internal-code)'
            )
            allowed_data_classes = _parse_data_classes([raw_classes])

        profile_entry = {
            'adapter': adapter,
            'base_url': base_url,
            'model': model,
            'auth_env': auth_env,
            'context_cap_tokens': context_cap_tokens,
            'max_output_tokens': max_output_tokens,
            'allowed_data_classes': allowed_data_classes,
            'session_expiry_hours': MAX_SESSION_EXPIRY_HOURS,
            'timeout_seconds': 120,
            'tool_choice': 'auto',
            'max_length_retries': 2,
            'request_extra': {},
        }
        if args.http_allow_hosts:
            profile_entry['http_allow_hosts'] = args.http_allow_hosts

        if existing_doc is None:
            candidate_doc: dict[str, Any] = {
                'schema_version': SCHEMA_VERSION,
                'profiles': {profile_name: profile_entry},
            }
        else:
            updated_profiles = dict(existing_doc['profiles'])
            updated_profiles[profile_name] = profile_entry
            candidate_doc = dict(existing_doc)
            candidate_doc['profiles'] = updated_profiles

        # Validate with the existing parser before writing anything.
        try:
            parse_profile(candidate_doc, profile_name)
        except Refusal as exc:
            if exc.code == 'PROFILE_INVALID':
                hint = _http_hint(base_url, args.http_allow_hosts or [])
                if hint:
                    raise Refusal(exc.status, exc.code, f'{exc.message}: {hint}') from exc
            raise
        _atomic_write_profiles(profiles_path, candidate_doc)
    except Refusal as exc:
        print(f'gw-agent setup: {exc.message}', file=err_stream)
        return EXIT_CODES[exc.status]

    print(f'gw-agent setup: saved profile {profile_name!r} to {profiles_path}', file=out_stream)
    return 0
