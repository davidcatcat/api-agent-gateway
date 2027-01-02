# Contributing

## Reporting a problem

Report bugs and documentation issues by opening a GitHub Issue in this
repository. Do not report security problems in a public Issue; see
[SECURITY.md](SECURITY.md) instead.

## Proposing a change

Propose a change by opening a pull request in this repository with a short
description of what changed and why.

## Requirements and tests

- **Python:** Python 3.11 or newer.
- **Dependencies:** Standard library only (no third-party packages at runtime
  or in tests).
- **Tests:** Every change needs tests. Run the offline test suite from the
  repository root (it needs no installation and no network):

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python -B -m unittest discover -s tests
  ```

- **No sensitive or private data:** Code, tests, examples, issues, and pull
  requests must not contain real credentials, API keys, tokens, addresses, or
  private/personal data.
