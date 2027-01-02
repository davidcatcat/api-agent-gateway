# API Agent Gateway (`gw-agent`)

A standalone tool that runs a bounded agent loop against an API-only chat model
inside one Git working directory. File tools are confined to declared paths.
Python 3.11 or newer, standard library only. MIT licence.

**Supported formats and limitations**

- The gateway supports OpenAI-compatible Chat Completions with tool calls
  (`openai-chat-tools`), Anthropic Messages (`anthropic-messages`) and
  Gemini generateContent (`gemini-generate-content`).
- Every run needs an authorization record written by the caller (below) or
  created interactively with `gw-agent authorize`.
- The automatic tests use a local fake server. They do not show that a
  particular provider or model works.

The gateway started as a part of
[llmtool](https://github.com/davidcatcat/davidcattoolsproject), which is one
possible caller. Neither imports the other: the command line and the JSON files
below are the whole contract. The
[original design](https://github.com/davidcatcat/davidcattoolsproject/blob/main/docs/reports/api-agent-gateway-design-20261102.md)
is background; where it differs, this page is current.

## Install and test

For published versions, open **Releases** on this repository's GitHub page.
If the version you want has a wheel (`.whl`), download it. In the download
directory, calculate its SHA-256 using the actual filename in place of
`package.whl`:

```sh
shasum -a 256 package.whl
```

On Linux you can also use `sha256sum package.whl`. Compare the full digest
with the SHA-256 published for that exact file on the release page. Only
install the wheel if the two match, again using the actual filename:

```sh
python -m pip install ./package.whl
gw-agent --version
```

To install from a checkout, run these commands at the repository root:

```sh
python -m pip install .
gw-agent --help
```

The tests need no installation and no network:

```sh
PYTHONDONTWRITEBYTECODE=1 python -B -m unittest discover -s tests
```

## Commands

```
gw-agent setup     [--profile <name>] [--adapter <format>] [--base-url <url>] \
                   [--http-allow-host <host>]... \
                   [--model <name>] [--auth-env <ENV_VAR> | --no-auth-env] \
                   [--context-cap-tokens <n>] [--max-output-tokens <n>] \
                   [--allowed-data-classes <c1,c2>] [--replace]
gw-agent run       --authorization-file auth.json --workdir <repository root> --profile <name> \
                   --task-file task.json --result-file result.json --audit-file audit.jsonl
gw-agent resume    <session_id> (same flags as run)
gw-agent authorize --authorization-file auth.json --profile <name> --task-file task.json [--session-id <id>]
gw-agent sessions  --json
gw-agent end       <session_id> [--reason ended|task_terminal]
```

All six commands accept `--state-dir`, default `$GW_AGENT_STATE_DIR` or
`~/.local/state/api-agent-gateway`. They also accept `--profiles-file`, default
`$GW_AGENT_PROFILES` or `<state-dir>/profiles.json`. For `run` and `resume`,
stdout is not part of the contract. `sessions` and `end` print one JSON object.

## Quickstart (install, setup, authorize, run)

1. **Install** from a published wheel or a checkout as described in
   [Install and test](#install-and-test).

2. **Setup a profile:**

   ```sh
   gw-agent setup
   ```

   Pass any of `--profile`, `--adapter`, `--base-url`, `--model`, `--auth-env`
   (or `--no-auth-env` for a local model that needs no key),
   `--context-cap-tokens`, `--max-output-tokens`, and `--allowed-data-classes`,
   or answer the terminal prompts for any missing fields. Only the **name** of
   the environment variable belongs in `--auth-env` (never the API key itself).
   The command validates the profile with the same rules as `run`, keeps any
   other existing profiles, refuses to overwrite an existing profile of the same
   name unless `--replace` is given, and writes the file atomically with mode
   `0600`.

3. **Authorize a run:**

   If your profile uses an API key, export it in the named environment variable
   (for example `export OPENAI_API_KEY=...`), then create an authorization record:

   ```sh
   gw-agent authorize --authorization-file auth.json --profile <name> --task-file task.json
   ```

4. **Run:**

   ```sh
   gw-agent run --authorization-file auth.json --workdir <repository root> --profile <name> \
     --task-file task.json --result-file result.json --audit-file audit.jsonl
   ```

## Authorization record (run and resume)

The gateway never decides on its own that data may be sent to the model. The
caller decides that for this task, profile, data class and `egress_basis` (the
reason why sending is allowed), then writes a fresh record and passes it with
`--authorization-file`. Both `run` and
`resume` require it, and both validate it before any provider call:

```json
{"schema_version": 1, "authorization_ref": "...", "checked_at": "2026-11-02T10:00:00Z",
 "scope_digest": "<64 hex>", "task_id": "...", "egress_basis": "...",
 "data_class": "...", "profile": "<profile name>", "session_id": null}
```

- `authorization_ref`: non-empty, at most 512 characters.
- `checked_at`: UTC, at most 15 minutes old and at most 60 seconds in the future.
- `scope_digest`: SHA-256 hex digest of the [canonical JSON](#canonical-json)
  of the task's scope object (see [Sessions](#sessions)). A record issued for
  a different scope does not authorize this one.
- `task_id`, `egress_basis`, `data_class`, `profile`: must equal the task's
  values and the `--profile` in use.
- `session_id`: `null` (or absent) for `run`; the session ID for `resume`.
- `task_sha256` (optional): SHA-256 hex digest of the raw `task.json` file
  bytes.
- `profile_sha256` (optional): SHA-256 hex digest of the
  [canonical JSON](#canonical-json) of the selected profile entry.

A record without `task_sha256` or `profile_sha256` stays valid; if either
field is present with a wrong value, it is refused with the same codes below.
A missing, malformed, stale or mismatched record is refused with
`RUN_AUTHORIZATION_INVALID` on `run` and `SESSION_AUTHORIZATION_INVALID` on
`resume` (exit 5). Without the flag at all, the CLI exits 2 (usage). The SHA-256
of the record is bound in the audit header (`authorization_sha256`).

### Canonical JSON

Sort the keys of every object by Unicode code point, keeping array order.
Use `,` between items and `:` between keys and values, with no extra
whitespace. Escape non-ASCII characters as lowercase `\uXXXX` escapes
(a UTF-16 surrogate pair for characters above U+FFFF). Encode the result
as ASCII and hash those bytes without a trailing newline.

For example, the gateway computes the following digest for an invented object.

- Input: `{"fruit": "poire dorée", "count": 2}`
- Canonical JSON: `{"count":2,"fruit":"poire dor\u00e9e"}`
- SHA-256: `a43dcd0e2059b9704c50a15023ff84383d75060b4b44e323bfb71cde419adec3`

### `gw-agent authorize`

A person can create an authorization record interactively with:

```sh
gw-agent authorize --authorization-file auth.json --profile <name> --task-file task.json
```

Pass `--session-id <session_id>` to authorize a `resume`. The command validates
the task file, applies the same profiles-file safety check as `run` and `resume`
(refusing a file writable by group or others, while accepting a file that others
can only read because it holds no API key), parses the profile, and checks that
`data_class` is allowed by the profile. It neither reads nor displays the API
key, and escapes control characters before printing the mode (`run` or `resume`,
and the session ID when given), task ID, source commit, goal, acceptance
criteria, findings, readable and writable paths, whether shell commands are
allowed (and, when allowed, that shell commands are not limited by the listed
paths), whether test runs are allowed, data class, `egress_basis`, budgets, and
the profile name, address (`base_url`) and model.

Only after the person types `yes` on an interactive terminal does it write a
new authorization record with mode `0600` (existing files are never
overwritten). The written record always holds both `task_sha256` and
`profile_sha256`, so any later change of the task file or the selected profile
entry needs a new `yes`. Any other answer, end of input, or non-terminal input
writes no record and exits non-zero. No switch or environment variable skips
the question. The question informs a person and is no protection against a
program that runs with the same user rights.

## task.json

| Field | Rule |
|---|---|
| `schema_version` | `1` |
| `task_id` | `[A-Za-z0-9][A-Za-z0-9._-]{0,127}` |
| `source_sha` | Must equal the workdir `HEAD`. The workdir must be the repository top level. |
| `goal`, `acceptance[]` | Text sent to the model, after screening |
| `read_paths[]`, `write_paths[]` | Relative files. A trailing `/` means a subtree. `.`, `..`, absolute paths and `.git` are refused. Write paths are also readable. |
| `egress_basis` | Required and non-empty (`EGRESS_BASIS_MISSING`), and must match the authorization record. |
| `data_class` | Must be listed in the profile's `allowed_data_classes`. |
| `budgets` | Required integers: `max_turns`, `max_wall_seconds`, `max_tool_result_bytes`, `max_sent_bytes`. Budgets apply to each invocation. `max_input_tokens` and `max_output_tokens` are still accepted but never stop a run. |
| `findings[]` | Optional review findings for a repair round |
| `allow_commands` | Optional boolean. Only `true` enables `run_command`. |
| `allow_test_runs` | Optional boolean. Set to `true` to permit test runners. Requires `allow_commands: true` when enabled. |

Unknown keys are refused (`TASK_INVALID`).

## Optional shell access

Set `"allow_commands": true` in task.json and authorize the resulting scope
to offer `run_command` alongside the five standard tools. Omission and
`false` preserve the original scope digest and tool set.

**Commands run with the rights of the gateway process.** The caller's
sandbox is the security boundary. File-tool path checks do not constrain
the shell, its filesystem access, Git or networking. Isolate the gateway
from sensitive files and services before enabling this option.

`run_command` takes a `command` string and optional `timeout_seconds`
(1–86400, default 120). It runs `/bin/sh -c` in the workdir with a minimal
PATH and closed input. The result contains `exit_code`, `timed_out`,
`truncated` and screened combined stdout and stderr in `output`, all within
`max_tool_result_bytes`. Timeout kills the command's process group. If the
run deadline expires, the run ends with `WALL_TIME_EXCEEDED`.

To run tests through the shell, set both `"allow_commands": true` and
`"allow_test_runs": true` and authorize the new scope. The gateway then
omits the instruction forbidding tests and allows test commands under the
usual command limits. Enabling test runs without shell access yields `TASK_INVALID`.

Omitting `allow_test_runs` or setting it to `false` preserves the existing
scope digest and instruction to leave tests for after handoff. In this case,
before starting any process, `run_command` refuses command text that
starts a test runner (`python -m unittest`, `pytest`, a test or check `make`
target, a test file or `-c` text that imports the test runner, also inside a
longer shell line, a command substitution or text handed to a shell or `eval`) with `COMMAND_TEST_RUN_REFUSED`; the refusal is audited as a
failed tool call, is not listed in `commands`, and the run continues. This is a
check of the command text for a model that follows instructions, not a
boundary: a run that writes and starts its own program is not stopped by it.

Enabled invocations list screened command strings in start order in
`result.json` under `commands`. Keep sensitive data out of commands.
`changed_paths` tracks only edits made with `apply_edit`.

## Profiles file

```json
{"schema_version": 1, "profiles": {"gw": {
  "adapter": "openai-chat-tools", "base_url": "https://host/v1", "model": "name",
  "auth_env": "ENV_VAR_NAME", "context_cap_tokens": 131072, "max_output_tokens": 16384,
  "max_length_retries": 2,
  "allowed_data_classes": ["synthetic"], "session_expiry_hours": 72,
  "timeout_seconds": 120, "tool_choice": "auto", "request_extra": {}}}}
```

- **`base_url`:** HTTPS is required, except plain HTTP to a loopback host or
  to a host explicitly named in the profile's optional `http_allow_hosts`
  list. For example, use `gw-agent setup --base-url http://10.23.45.67:8080/v1 --http-allow-host 10.23.45.67`.
  Repeat `--http-allow-host` for each host, omitting the scheme and port.
  Use `http_allow_hosts` only for company VPN endpoints. Listed IP
  addresses must be private or link-local, while listed hostnames are allowed
  for VPN DNS names. Plain HTTP traffic is unencrypted and can be observed or
  changed by parties able to reach the network path. Public IP addresses are
  refused even when listed. The client uses no proxies and follows no
  redirects.
- **`auth_env`:** names the environment variable that holds the API key. The
  key is read at run time and never stored. It is also screened as a literal.
- **`session_expiry_hours`:** at most 72.
- **`request_extra`:** carries provider-specific switches, such as thinking
  on/off. For example,
  `{"chat_template_kwargs":{"enable_thinking":false}}` is sent unchanged on
  every request. It cannot override `model`, `messages`, `tools`, `tool_choice`,
  `max_tokens` or `stream`. The profile digest includes this object, so changing
  it prevents resuming a session created with the prior profile.
- **`max_output_tokens`:** the limit for one reply, sent as `max_tokens`
  or as `generationConfig.maxOutputTokens` for Gemini. With
  thinking enabled, start with 16384: thinking tokens count toward the
  provider's output limit.
- **`max_length_retries`:** integer from 0 through 5, default 2. A response
  ending with `finish_reason: "length"` is audited, but its assistant message
  and any partial tool calls are discarded. The gateway adds a fixed user
  nudge and makes another normal, budgeted turn. The retry count is consecutive;
  any non-length response resets it. Once the configured retries are exceeded,
  the run ends with `BUDGET_EXCEEDED` / `OUTPUT_TRUNCATED` (exit 6). A retry is
  a budgeted turn, never a fallback model.
- **`adapter`:** `text-tools` is refused with `ADAPTER_NOT_IMPLEMENTED`.
- **File safety:** the profiles file must be a regular file owned by the
  current user and not writable by group or others (`PROFILES_UNSAFE`).
- **Timeout:** `timeout_seconds` is a total deadline per call, including a
  slowly dripping response.

### Gemini generateContent

This adapter has not yet been tried with the real provider. Select
`gemini-generate-content` at the API format prompt or pass
`gw-agent setup --adapter gemini-generate-content`. Use a bare model ID
without the `models/` prefix and check the limits for your chosen model.

```json
{"schema_version": 1, "profiles": {"gemini": {
  "adapter": "gemini-generate-content",
  "base_url": "https://generativelanguage.googleapis.com/v1beta",
  "model": "gemini-2.5-flash", "auth_env": "GEMINI_API_KEY",
  "context_cap_tokens": 65536, "max_output_tokens": 16384,
  "allowed_data_classes": ["synthetic"], "tool_choice": "auto",
  "request_extra": {"generationConfig": {"thinkingConfig": {"thinkingBudget": 1024}}}}}}
```

The gateway posts to `/models/{model}:generateContent` under the base URL
and sends the key in the `x-goog-api-key` header. It sends the existing tool
schemas as `parametersJsonSchema`. Tool choice maps to `AUTO` or, for
`required`, `ANY`. The gateway controls `contents`, `systemInstruction`,
`tools`, `toolConfig` and `generationConfig.maxOutputTokens`. Other generation
settings can go in `request_extra`. Output usage includes thinking tokens.

Some models require a thought signature on the first function call of each
replayed answer. Screening can alter opaque signatures, so the gateway
discards them along with thought text. When translating session history it
sends Gemini's documented replacement `skip_thought_signature_validator`
on that first call. Losing the original reasoning context can reduce answer
quality. The adapter supports only non-streaming requests with gateway tools.

### Anthropic Messages

This adapter has not yet been tried with the real provider. Choose
`anthropic-messages` at the API format prompt or pass
`gw-agent setup --adapter anthropic-messages`. Replace `your-model-id` with
a model available to your account and check its context and output limits.

```json
{"schema_version": 1, "profiles": {"anthropic": {
  "adapter": "anthropic-messages", "base_url": "https://api.anthropic.com/v1",
  "model": "your-model-id", "auth_env": "ANTHROPIC_API_KEY",
  "context_cap_tokens": 200000, "max_output_tokens": 4096,
  "allowed_data_classes": ["synthetic"], "tool_choice": "auto",
  "request_extra": {}}}}
```

The gateway appends `/messages` to the base URL. It sends the key only in
`x-api-key` and sets `anthropic-version` to `2023-06-01`. The system prompt
is separate from the conversation, so `request_extra` also reserves `system`
for this format. Provider settings such as `thinking` pass through screening
with the rest of the request.

The adapter translates the existing session history into content blocks.
Each assistant turn with tool calls is followed by one user turn containing
all matching results first. Only a `tool_use` stop runs tools. The gateway
retries `max_tokens` as `length`, records `refusal` as `content_filter`, and
counts cache reads and writes toward input usage.

Anthropic allows omitting all thinking blocks. The gateway drops both
thinking and redacted thinking blocks before saving or replaying an answer.
Compaction can shorten or summarize earlier history, which can cause the
provider to reject retained reasoning blocks. The tradeoff is that the
model loses that reasoning on later turns.

Leave `tool_choice` at `auto` unless the model supports forced tool use.
`required` maps to `any`, which some models refuse. Streaming, provider-side
tools, prompt caching controls and model fallback are unsupported.

### Local Ollama without an API key

This setup has not yet been tried with a real Ollama server. With Ollama
running on the same computer, replace `local-model` with the name of an
installed model that supports tool calls.

Set the context size in the Ollama model itself. The OpenAI-compatible
`/v1` endpoint cannot set it. This example assumes at least 32768 tokens.
Keep `context_cap_tokens` at or below the model's configured context size
or Ollama may cut off the start of the conversation.

```sh
gw-agent setup --profile ollama --adapter openai-chat-tools \
  --base-url http://127.0.0.1:11434/v1 --model local-model --no-auth-env \
  --context-cap-tokens 32768 --max-output-tokens 4096 \
  --allowed-data-classes synthetic
```

In a new profiles file, this creates the following profile.

```json
{"schema_version": 1, "profiles": {"ollama": {
  "adapter": "openai-chat-tools", "base_url": "http://127.0.0.1:11434/v1",
  "model": "local-model", "auth_env": null,
  "context_cap_tokens": 32768, "max_output_tokens": 4096,
  "allowed_data_classes": ["synthetic"], "session_expiry_hours": 72,
  "timeout_seconds": 120, "tool_choice": "auto", "max_length_retries": 2,
  "request_extra": {}}}}
```

Ollama's documentation lists `tool_choice` as unsupported. Leave it at
`auto` and do not rely on `required` to force a tool call. Use
`--profile ollama` for both `authorize` and `run` in the quickstart.

## result.json and exit codes

`result.json` is created with `O_EXCL`, mode 0600, outside the workdir. It
holds `status`, `code`, `session_id`, `run_id`, `task_id`, `changed_paths[]`,
`summary`, `served_model`, `usage` (`REPORTED` / `PARTIAL` / `UNKNOWN`),
`turns`, `budget_used` and `audit_sha256`.

| status | exit |
|---|---|
| `DONE` | 0 |
| `BLOCKED` (`MODEL_REPORTED_BLOCKED`, `NO_TOOL_CALL`) | 3 |
| `MODEL_ERROR` (`HTTP_<n>`, `HTTP_REDIRECT_REFUSED`, `MALFORMED_RESPONSE`, `TIMEOUT`, `NETWORK_TIMEOUT`, `TRANSPORT_ERROR`, `AUTH_ENV_MISSING`, …) | 4 |
| `POLICY_REFUSED` (`EGRESS_BASIS_MISSING`, `RUN_AUTHORIZATION_INVALID`, `DATA_CLASS_NOT_AUTHORIZED`, `SOURCE_SHA_MISMATCH`, `CONFINEMENT_VIOLATION`, `EGRESS_SCREEN_RESIDUAL`, `SESSION_*`, …) | 5 |
| `BUDGET_EXCEEDED` (`TURN_BUDGET_EXCEEDED`, `OUTPUT_TRUNCATED`, `WALL_TIME_EXCEEDED`, `SENT_BYTES_EXCEEDED`, `TOOL_RESULT_BYTES_EXCEEDED`, `CONTEXT_EXHAUSTED`) | 6 |
| usage error (no result file) | 2 |
| internal error | 1 |

Each budget has its own `code`. Length re-prompts are the only retry: they use
the same configured model and consume the ordinary turn, sent-byte and wall-time
budgets. No fallback model is ever used.

## Sessions

- **Binding.** A session is bound to:
  - the workdir identity (device and inode);
  - the recorded HEAD;
  - the profile name and the profile digest;
  - the `task_id`;
  - `scope_digest`, the SHA-256 of the [canonical JSON](#canonical-json) of
    an object containing `read_paths` and `write_paths` (each sorted with
    duplicates removed), `egress_basis`, `data_class` and `budgets`, plus
    `"allow_commands": true` and `"allow_test_runs": true` each only when enabled.
- **Resume checks.** `resume` checks all of the following before any provider
  call:
  - lock, then workdir, profile and task (`SESSION_WORKDIR_MISMATCH`,
    `SESSION_PROFILE_MISMATCH`, `SESSION_TASK_MISMATCH`);
  - scope (`SESSION_SCOPE_CHANGED`);
  - the authorization record (`SESSION_AUTHORIZATION_INVALID`);
  - `HEAD` == `source_sha`, and `HEAD` descends from the recorded HEAD
    (`SESSION_HEAD_NOT_DESCENDANT`).

  The record format is the one described under Authorization record, with
  `session_id` set; its `scope_digest` must also equal the session's recorded
  digest.
- **Changes allowed on resume:** only `goal`, `acceptance` and `findings`.
- **Lock.** Each session has an `flock`. A second `resume` while one is running
  is refused with `SESSION_LOCKED`, not queued. So is an `end` while it is running.
- **Storage.**
  - State lives under the state directory: directories are 0700, files 0600.
    The state directory must not be inside a Git worktree.
  - Deletion happens on `end`, on `end --reason task_terminal` (for a
    caller whose task is finished for good), and on expiry. Expiry is checked on
    every gateway start and by `sessions`.
  - Deletion leaves only a content-free tombstone.
- **Screening.** Every provider call screens the complete serialized request,
  never only the delta: system prompt, contract, retained history, compaction
  summary, findings and tool results.
- **Compaction.**
  - When the request plus `max_tokens` would exceed `context_cap_tokens`, older
    turn groups are replaced by a bounded, deterministic, screened summary. That
    summary lists the tool names and paths, not file contents.
  - Among older turn groups, the latest successful `read_file` for each path in
    `write_paths` (unless superseded by a later successful `apply_edit` on that
    path) is removed last; those reads are removed too when the request does
    not fit otherwise.
  - The contract, the latest findings round and the latest turn are always kept.
  - Each compaction is recorded in the audit chain. If the request still does
    not fit, the run ends with `CONTEXT_EXHAUSTED`.

## Confinement

- **Paths.** The workdir is opened once as a directory descriptor. Each
  component is opened with `O_NOFOLLOW` relative to its parent descriptor. The
  gateway refuses:
  - symlinks, `..`, absolute paths and `.git`, in any case;
  - FIFOs, sockets and devices;
  - files with `st_nlink > 1`;
  - cross-device directories;
  - anything outside the declared sets;
  - case or Unicode-normalization variants of an on-disk name
    (`NAME_MISMATCH`), because scope matching is exact while APFS is not.
- **Listings.** `list_dir` and `grep` show only entries that are in scope or
  lead to in-scope entries.
- **Writes.**
  - Writes go to a temp file in the same directory descriptor, followed by
    `renameat`. Creating a new file uses `linkat`, which never overwrites.
  - The directory chain is re-verified before and after the rename, and the
    final inode is checked.
  - If an identity changes, the run ends with `CONFINEMENT_VIOLATION`.
  - A new file's parent directory must already exist.

## Audit log

- **Creation.** The log is created with `O_CREAT|O_EXCL|O_NOFOLLOW`, mode 0600,
  outside the workdir.
- **Records.** It is a canonical-JSON hash chain (`seq`, `prev_sha256`).
  - The header binds `run_id`, `task_id`, `source_sha`, the workdir identity,
    the profile and its digest, the budgets, the SHA-256 of `task.json`,
    `scope_digest`, the SHA-256 of the authorization record, and on resume
    the session ID.
  - `model_call`, `tool`, `compaction`, `refusal` and `end` records hold only
    counts, codes and digests: path digests, the SHA-256 of what was sent, and
    redaction counts. The exception is a `command_end` tool record, which
    includes the screened command text, exit code and timeout flag. It
    never includes command output. A `model_call` record whose `finish_reason`
    is `length` also records `text_bytes`, `reasoning_bytes` (0 when the
    provider reply has no reasoning field) and `tool_argument_bytes` for the
    cut reply, alongside `tool_calls`; no part of its content is kept.
- **`audit_sha256`.** `audit_sha256` in `result.json` is the digest of the final
  record. `api_agent_gateway.audit.verify(path)` re-checks the chain.
- **Limit.** The chain detects tampering after the fact. It does not protect
  against the same UID rewriting the whole log.

## Screening

- **Order.** Screening happens after authorization, never instead of it. The
  set of credential shapes is small. It covers:
  - private-key blocks, including a block with no END marker and bare PEM body
    lines;
  - AWS access keys, `sk-` keys, GitHub tokens and Slack tokens;
  - JWTs and Bearer/Basic values;
  - quoted credential assignments;
  - the profile's own API key as a literal.
- **Replacement.** Every match is replaced with `[REDACTED:credential]`.
- **Residual check.** A residual check runs on the serialized body. If a match
  remains, the run is refused with `EGRESS_SCREEN_RESIDUAL`.

## Known limits

- **`text-tools` adapter:** not implemented.
- **Data-class content classification:** none. `data_class` is enforced as an
  authorization check against the profile. Read scope and credential screening
  are the content controls. Other "outside the data class" detection, such as
  customer data, is not attempted.
- **Screening guards against accidental sending only.** It knows a small set
  of text shapes, and a credential written without quotes may not be
  recognized. A model that may edit files, or that has the optional shell, can
  find ways to uncover a hidden value. Keep credentials out of the workdir.
- **Not done:**
  - no streaming;
  - compaction uses no model-written summary;
  - the gateway does not create directories.
- **Budgets:** apply to each invocation. They are not cumulative across a
  session's rounds. `scope_digest` stops any change to the ceilings, but total
  spend over many repair rounds is bounded only by how many rounds the
  caller starts.
- **Concurrent same-UID attacker:** if another local process moves a parent
  directory out of the workdir during an edit, the write can land in the moved
  directory. The re-verification detects this and ends the run with
  `CONFINEMENT_VIOLATION`, but does not undo it. The standard file tools
  cannot rename directories. An enabled shell can.

## Contributing, security and changelog

- [CONTRIBUTING.md](CONTRIBUTING.md) — how to report a problem, propose a
  change, and run the offline tests.
- [SECURITY.md](SECURITY.md) — how to report a security problem privately.
- [CHANGELOG.md](CHANGELOG.md) — release history and unreleased changes.
