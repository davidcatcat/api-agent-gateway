# Changelog

Automated tests in this repository use a local fake server and do not test
against any real provider.

## Unreleased

- The interactive `authorize` prompt also names the API format and the extra
  request fields.
- The Anthropic Messages and Gemini generateContent formats look for the API
  key in the whole model name.
- `README.md` defines canonical JSON.
- An escaped echo of the API key is also refused when tool arguments are not
  valid JSON.
- `setup` has the `--http-allow-host` option for a model server on a private
  network without HTTPS.

## 0.2.1 (2027-01-01)

No new formats or commands.

- An authorization given by a person holds only for the task and profile that
  the person saw.
- A Chat Completions answer that repeats the API key is refused.
- The model name reported by a server is screened before it is stored.
- When a long conversation is shortened, the current content of the files to be
  changed goes last.
- Connecting and sending count in the total time limit.
- Stopping a command that has just ended keeps its end record.
- The check for test runs stays fast on very long command text.

## 0.2.0 (2026-12-31)

First public release under the MIT licence.

- Supported API formats: OpenAI Chat Completions, Anthropic Messages, and
  Gemini generateContent.
- Commands: `setup`, `authorize`, `run`, and `resume`.
