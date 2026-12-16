# Contributing to CodexDeck

Thank you for your interest in contributing to CodexDeck.

## Repository Layout

- `src/codexdeck/`: Core read-only monitor, TUI, diagnostics, and exports (Linux, Python 3.10+). Must stay independent of `codexdeck-management`.
- `management/src/`: Optional Home, rotation, session library, and maintenance package (`codexdeck-management`, Python 3.11+).
- `tests/` and `management/tests/`: Unit, integration, replay, and governance test suites.
- `docs/`: Bilingual user guides (`*.md` in Simplified Chinese, `*.en.md` in English) and architecture references.
- `tools/`: Build, archive audit, performance, and PTY verification utilities.

## Development Setup

Using [uv](https://docs.astral.sh/uv/):

```bash
uv sync --locked
uv pip install -e . -e ./management pytest
```

## Verification Checks

Run lint, type checks, tests, and distribution audits before opening a pull request:

```bash
uvx ruff check src tests tools
uvx ruff check management/src management/tests
uvx mypy
uv run python -m unittest discover -s tests -v
.venv/bin/python -m pytest management/tests -q
uv run --with build python tools/build_suite.py
```

## Privacy and Hygiene Rules

- Never commit credentials, `.env` files, `auth.json`, SQLite state files, real rollout logs, local usernames, or real home directory names.
- All test fixtures must be synthetic and anonymized.
- Keep `src/codexdeck/` read-only: do not add PTY writes, signal sending, or Codex state mutations to the monitor package.
- Keep bilingual documentation pairs (`*.md` and `*.en.md`) and their `bash` examples synchronized, and verify all relative links resolve to public files.
