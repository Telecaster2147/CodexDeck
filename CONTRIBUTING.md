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

## Release procedure

Keep a short public summary in `CHANGELOG.md`. Write the detailed notes locally in
`.local/releases/vX.Y.Z.md` and `.local/releases/vX.Y.Z.en.md`, each headed
`# CodexDeck X.Y.Z`. Use versioned links for any guides referenced in the notes.

1. Review `bash tools/create_draft.sh --preview` before uploading anything.
2. Push the release commit to `main`. From that clean checkout, run
   `bash tools/create_draft.sh` to create a GitHub draft targeting the exact commit.
3. After the push CI passes, dispatch **Release** on the same commit. The workflow
   verifies the draft and uploads the packages without publishing it.
4. Check the tag, both languages, all six assets and installation before publishing.
   For retries, reuse the draft. Never move a published tag.
