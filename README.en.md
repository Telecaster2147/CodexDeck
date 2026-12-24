<div align="center">

# CodexDeck

**Non-invasive terminal observability and multi-Home management for Codex CLI.**

[简体中文](README.md) · **English**

![Version](https://img.shields.io/badge/version-1.3.0-2563eb?style=flat-square)
![Platform](https://img.shields.io/badge/-Linux-334155?style=flat-square)
[![License](https://img.shields.io/badge/license-MIT-16845b?style=flat-square)](LICENSE)

[Why CodexDeck](#why-codexdeck) · [Four Pages](#four-pages) · [Install](#install) · [Documentation](#documentation)

</div>

> [What’s new in 1.3.0](CHANGELOG.md#130) · [Persistent recovery](docs/homes-and-rotation.en.md) · [Shared session visibility](docs/sessions-and-maintenance.en.md)

CodexDeck is built for developers running multiple Codex CLI terminals at once. Keep your existing shell, tmux, or SSH workflow while seeing in one dashboard which workspace is running tests, waiting for approval, or stalled on the network—plus optional multi-account directory (**Home**) management, automatic quota rotation, and preview-first maintenance.

## Why CodexDeck

- **Non-invasive, read-only observation**: Unlike PTY wrappers or network proxies, CodexDeck never attaches to or wraps PTYs, hijacks running terminal windows, intercepts/decrypts API traffic, or replaces the native `codex` binary. Closing CodexDeck leaves all running sessions untouched.
- **Evidence-based multi-axis state awareness**: Relying only on process liveness or idle stdout turns long test runs into false stall alerts. CodexDeck combines Codex protocol phases, process liveness, persisted command output, socket flow progress, and SQLite metadata to distinguish waiting for approval, active tool execution, upstream waiting, and confirmed network stalls.
- **Multi-Home isolation with conversation continuity**: Simple `CODEX_HOME` wrapper scripts only affect new launches and lose continuity when quota runs out. CodexDeck isolates logins, configs, quotas, and SQLite indexes per account directory (**Home**) while sharing session files; `codexdeck auto` rotates in group order and resumes the active conversation (aligning cross-Home session database indexes, preserving active task **Goals**, and checking running subagents) without disturbing other open windows.
- **Preview-first session library and safe maintenance**: Instead of blind `pkill` commands or manual file deletion, F3 groups thread trees by workspace, deduplicates shared sessions across Homes, isolates 24h-protected empty sessions, and previews cleanup and index alignment, then checks locks and active clients before writing.
- **Modular two-tier design and scriptable output**: The base Monitor edition runs standalone on Python 3.10+ with machine-readable `monitor --once --format json`, `--watch --format ndjson`, `doctor`, and `export`. The optional Full package (Python 3.11+) adds F2–F4 and companion CLIs sharing the same backend.

> CodexDeck is an independent project unaffiliated with OpenAI. Only group Homes you are authorized to use together. Shared session content may be sent to the destination workspace when you resume. Respect account and workspace limits. Do not use rotation to circumvent usage restrictions.

## Four pages

| Page | What it does |
| --- | --- |
| **F1 · Monitor** | Read-only workspace view of sessions, activity timelines, command output, and subagents; jump to pending requests with `!` and copy terminal clues with `y` |
| **F2 · Homes & Rotation** | Track 5-hour and weekly quotas, wake reset accounts on demand (sending a lightweight `hi` to start a new 5h window), create/switch isolated Homes, and configure rotation groups |
| **F3 · Library** | Search conversations and parent/child trees by workspace, copy resume commands, or inspect and preview empty-session cleanup |
| **F4 · Maintenance** | Compare Home settings, copy presets and preview edits in Shared Config. Use Maintenance Tools to sync sessions, align indexes, reclaim storage or stop idle services. |

## Install

CodexDeck runs on Linux, including WSL on Windows. Native Windows and macOS are currently unsupported.

Install CodexDeck on the same host and under the same user account as Codex. For WSL, use the same distribution. For SSH, install on the remote host.

Monitor requires Python 3.10+ and `ps` (`ss` recommended); Full requires Python 3.11+, `ps`, and the official `codex` CLI.

The following command installs the latest public release from GitHub.

```bash
curl -fsSL https://raw.githubusercontent.com/Telecaster2147/CodexDeck/main/install.sh -o install.sh
sh install.sh
```

The installer downloads release wheels, verifies their SHA-256 checksums, installs them into an isolated user-owned environment, and links commands into `~/.local/bin`. The bilingual wizard checks the environment and asks for confirmation after showing planned changes. Pass `--yes` for scripts. See [Getting Started](docs/getting-started.en.md) for local wheel/offline installs, `uv` source installs, the optional Bash wrapper (`--wrap-codex`), upgrading, and uninstalling.

The Full edition includes `codexdeck auto` for starting and resuming Codex, `codexdeck sessions` for the session library, and `codexdeck clean` for idle daemon maintenance. The standalone commands remain available. [CLI Reference](docs/cli-reference.en.md)

For offline installs, keep the checksum file (for example, `codexdeck-1.3.0-py3-none-any.whl.sha256`) next to its wheel.

## Safety boundary

- **Monitoring stays read-only**: F1, `monitor`, `doctor`, and `export` never inject stdin, send process signals, modify Codex files, or include terminal transcript bodies in JSON or export outputs.
- **Explicit management actions** work with the current user’s Homes and shared session library. Manual bulk sync, index alignment, and cleanup preview by default. Pass `-e` / `--execute` to apply them from the command line.
- **Review before sharing.** Diagnostics and exports may contain local paths, command arguments, or unrecognized tokens. Redact sensitive details and keep `auth.json`, `.env`, and private session logs out of public issues.

## Before you start

- **Sign-in and credentials.** The native Codex CLI handles sign-in and credential storage. CodexDeck queries quota through the Codex App Server, saves quota snapshots and rotation history locally, and updates configuration files, session files, or SQLite databases during sync and cleanup.
- **Quota and wake actions.** The dashboard shows the last known readings, which may be stale after a failed check. Signing in to the same account in multiple Homes does not increase its quota. In F2, `w` and `W` may send a real `hi` to eligible Homes and consume quota. So can `codex-a quota`. To check quota without sending a message, press `r` for the displayed tab or `R` for the highlighted row.
- **Shared session visibility.** Automatic session sync is on by default. With `codex-auto resume` or the managed `codex resume`, the picker can show sessions created by other accounts in the same shared library. Run `codex-a session-sync off` to restore the native account filter. The underlying files remain shared.
- **Resuming across accounts.** Resuming a shared session in another Home may send conversation content to the destination account’s workspace. Group only Homes authorized to share that content. Switching accounts may also prevent reuse of the previous prompt cache, so the same conversation may consume quota faster. For long sessions, consider lowering the context window limit or using `/compact` to reduce the active context.
- **Configuration sync.** Auto-sync is off by default. F4 batch sync covers all managed Homes, including those outside the rotation group. Private prompts in presets and deletions of previously synced fields can propagate. Review sources and destinations before confirming.
- **Disk usage.** Homes can share session files, but each keeps its own SQLite indexes and paginated history. Long conversations with images can take up substantial space. Backfilling all subagent history also takes time. Run `codex-s history-stats` to check usage by Home.
- **Cleanup and backups.** Deleting a shared session can affect multiple Homes. Review the affected Homes in the preview and back up important conversations first. If maintenance reports that a Home is busy, close the clients using it. SQLite files may not shrink immediately after records are deleted.
- **Reconnecting and quitting.** During automatic Home rotation, compatible native clients can retain messages queued with Tab and unsent drafts. After you close the CLI process, `codex resume` cannot recover those unsent inputs.

## Documentation

| Topic | 简体中文 | English |
| --- | --- | --- |
| Full documentation index | [文档目录](docs/README.md) | [Documentation Portal](docs/README.md) |
| Install, upgrade & uninstall | [安装与入门](docs/getting-started.md) | [Getting Started](docs/getting-started.en.md) |
| F1 monitor, shortcuts & export | [使用指南](docs/guide.md) | [User Guide](docs/guide.en.md) |
| Homes & account rotation | [Home 与轮换](docs/homes-and-rotation.md) | [Homes & Rotation](docs/homes-and-rotation.en.md) |
| Session library & maintenance | [会话与维护](docs/sessions-and-maintenance.md) | [Sessions & Maintenance](docs/sessions-and-maintenance.en.md) |
| CLI, exit codes & XDG paths | [CLI 参考](docs/cli-reference.md) | [CLI Reference](docs/cli-reference.en.md) |
| Release notes | [1.3.0 发布说明](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.3.0) | [1.3.0 Release Notes](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.3.0) |

Run `codexdeck doctor` first when troubleshooting, or open an issue on [GitHub Issues](https://github.com/Telecaster2147/CodexDeck/issues).

## License

[MIT](LICENSE)
