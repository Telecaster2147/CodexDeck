# Changelog

See the [documentation index](docs/README.md#版本说明--releases) for release notes.

## 1.1.0

[简体中文](docs/releases/v1.1.0.md) · [English](docs/releases/v1.1.0.en.md)

- Separate browsing from rotation selection and distinguish batch from single-Home actions.
- Show group membership and order, add individual wake confirmation and handle navigation during startup.

## 1.0.0

[简体中文](docs/releases/v1.0.0.md) · [English](docs/releases/v1.0.0.en.md)

- Ships two coordinated distributions: the read-only `codexdeck` monitor (Linux, Python 3.10+) and the optional `codexdeck-management` package (Python 3.11+ and official Codex CLI).
- Organizes the TUI into four pages (`F1` Monitor, `F2` Homes & rotation, `F3` Session library, `F4` Maintenance) alongside standalone CLI commands (`codex-auto`, `codex-a`, `codex-sessions`, `codex-s`, `codex-clean`, `codex-r`).
- Keeps interactive Bash wrapping opt-in during installation without replacing the native `codex` binary.
