# CLI, Exit Codes & Directories Reference

[Home](../README.en.md) · [Docs Portal](README.md) · [简体中文](cli-reference.md) / **English**

[Command Overview](#command-overview) · [Per-Command Reference](#per-command-reference) · [Preview vs. Execute Semantics](#preview-vs-execute-semantics) · [Exit Codes](#exit-codes) · [XDG Directories & Upgrade Compatibility](#xdg-directories--upgrade-compatibility) · [Environment Variables](#environment-variables) · [Log, Task Summary & Backup Retention](#log-task-summary--backup-retention)

## Command Overview

| Command | Package | Role |
| --- | --- | --- |
| `codexdeck` | Base (Python 3.10+) | Read-only monitoring TUI (loads F2–F4 when matching management package is installed) plus `monitor` / `doctor` / `export` |
| `codexdeck auto` / `codex-auto` | Management (Python 3.11+) | Home-rotating launcher for native Codex, quota refresh/wake, event log watch, and install dedup |
| `codex-a` | Management (Python 3.11+) | Opens `codex-auto -ac` when invoked without arguments; otherwise forwards arguments to `codex-auto` |
| `codexdeck sessions` / `codex-s` / `codex-sessions` | Management (Python 3.11+) | Multi-Home session inspection, directory sync & alignment, pruning, paged history, and SQLite compaction |
| `codexdeck clean` / `codex-clean` | Management (Python 3.11+) | Safely previews and stops idle managed Codex daemons |
| `codex-r` | Management (Python 3.11+) | Bypasses Bash wrappers and executes the resolved native `codex` binary directly |

`codexdeck auto`, `codexdeck sessions`, and `codexdeck clean` require the Full edition. The standalone commands continue to accept the same arguments.

## Per-Command Reference

### `codexdeck`

```bash
codexdeck
codexdeck monitor --once --format json
codexdeck monitor --watch --format ndjson
codexdeck doctor --format json
codexdeck export --session SESSION_ID
```

- `codexdeck` (no subcommand): launches the interactive TUI on a TTY; supports `--version`.
- `codexdeck monitor`:
  - Observation filters (repeatable): `--pid PID`, `--codex-home PATH` (scopes monitoring only, never management pages).
  - Sampling mode (mutually exclusive): `--once` (exit after one sample), `--watch` (continuous output, requires `--format ndjson`).
  - Output format: `--format {text,json,ndjson}` (default `text`), `--json` (alias for `--format json`), `--no-color`.
  - View & thresholds: `--flat` (start TUI in flat view), `--all` (include ended sessions and auxiliary processes), `--strict-observation` (exit `5` when observation is degraded), `--idle-threshold SEC`, `--event-lookback SEC`.
- `codexdeck doctor`: `--pid PID`, `--codex-home PATH`, `--format {text,json}`, `--json` (emits `doctor_schema_version: 2`).
- `codexdeck export --session SESSION_ID`: `--pid PID`, `--codex-home PATH` (emits `export_schema_version: 3`, omitting terminal transcript bodies).

### `codexdeck auto` (`codex-auto`, `codex-a`)

```bash
codex-a
codex-a list
codex-a quota
codexdeck auto --auto-home work login
codexdeck auto resume
```

- Subcommands & configuration:
  - `use`: interactive Home picker (create, select, or remove Homes).
  - `list`: reads local cache for all Homes, account plans and quota status (offline).
  - `quota`: refreshes quota and returned account plans across existing Homes and wakes eligible Homes in the background (`hi`).
  - `dedup-installs` previews by default. Use `--dry-run` for an explicit preview or `-e` / `--execute` to apply. Other options include `--home PATH`, `--expect SIG`, and `--json`.
  - `home-path`: prints the resolved active Home absolute path.
  - `show`: prints active Home, config/state directories, native binary, rotation status, group, cached plans and quota, and env overrides.
  - `--auto-config` / `-ac`: interactive configuration menu (`1` toggle rotation, `2` pick group, `3` edit & sort group, `4` clear quota markers, `5` show config, `6` manage Homes, `7` toggle new-Home auto-alignment).
  - `--watch` / `-w`: stream recent local Auto events.
- Wrapper flags (placed before native `codex` args, or separated with `--`):
  - `--auto-home NAME`: launch with this Home for one run (overrides `CODEX_HOME` and disables auto-rotation for that launch).
  - `--auto-home-group NAME`: override rotation group for one run.
  - `--auto-codex-bin PATH`: explicit path to native `codex`.
  - `--auto-account-switch` / `--auto-no-account-switch`: enable or disable rotation for one run.
  - `--auto-help` / `--auto-codex-help`.

Plans reuse existing quota responses. Older caches update after the next successful query. The CLI omits missing plans and F2 details show `—`. Unrecognized plans appear as Unknown. Stale readings are marked. Actual quota still determines rotation and wake eligibility.

Rotation stays within the launch group. Saving a default or reordering members leaves running windows in place. At a main-thread quota interruption, Auto tries a different eligible in-group default first, then cycles from the current Home’s successor in the latest saved order. See [Live rotation](homes-and-rotation.en.md#live-rotation).

#### Version diagnostics

Run `codex-auto show --versions` to compare the installed CLI package with the daemon responding at the current Home’s verified local control socket. This sends an initialization handshake only. It does not start a daemon or query quota. A cached update version is informational. Unknown versions remain unknown. Ordinary `show` skips this handshake.

Auto distinguishes a Gateway spend limit from account quota exhaustion. When Codex reports `gatewaySpendLimitExceeded`, follow its guidance. Changing Homes may still use the same Gateway.

#### Automatic session index sync

Managed interactive clients sync by default when their Homes share both the active and archived session directories. F2 Auto settings and option 8 in `codex-a` control this independently of new-Home alignment and configuration sync.

The managed resume picker can list sessions from other accounts in the same library. Turning sync off restores the native account filter. The underlying files remain shared.

Each page rechecks the current sharing scope. Filtering confirmed native deletions only affects visibility and leaves other Homes’ indexes intact. See [Sessions and maintenance](sessions-and-maintenance.en.md).

```bash
codex-a session-sync status
codex-a session-sync off
codex-a session-sync on
codex-a session-sync check
```

`status` and `codex-auto show` display the last check, pending items and conflicts. `check` performs a fresh **write** to the selected Home even when automatic sync is off. Retry receipts and rebuildable fingerprints live under the Auto state directory in `session-sync.json` and `session-sync/`. They contain no conversation text.

#### Cross-Home configuration

`codexdeck auto config-sync` and `codex-a config-sync` use the same local service as F4. With no flags, preview the saved categories. Choose a comma-separated subset with `--groups`. Add `-e` to apply the unambiguous changes and record a baseline. Repeat `--resolve FIELD=HOME` for conflicts, substituting an offered source for `work`. A deletion source removes the field everywhere. The command can succeed with unresolved fields skipped.

`--auto on|off` requires `-e` and only saves preferences. Use `codex-a show` to inspect them. [Scope, privacy and deletion rules](homes-and-rotation.en.md).

```bash
codex-a config-sync
codex-a config-sync --groups presets
codex-a config-sync --groups presets -e
codex-a config-sync --groups presets --resolve tui.presets.1=work -e
codex-a config-sync --groups ui,presets,keymap --auto on -e
codex-a config-sync --auto off -e
```

### `codexdeck sessions` (`codex-s`, `codex-sessions`)

Put the global options `--codex-home PATH` and `--codex-bin PATH` after `sessions` and before the action, as in `codexdeck sessions --codex-home PATH align`.

| Subcommand | Key flags | Description |
| --- | --- | --- |
| `list` / `ls` | `--all-homes`, `--main`, `--all`, `--category CAT`, `--json` | Lists sessions and disk usage by category. Empty sessions require `--category empty` (cannot combine with `--main` or `--all`). |
| `sync` | `--dry-run`, `-e`/`--execute`, `--with-subagent-history`, `--json` | Previews by default. When executed, merges `~/.multicodex/*` sessions into `~/.codex` and links directories. |
| `sync-homes [targets...]` | `--all`, `-e`/`--execute`, `--with-subagent-history`, `--json` | Shares sessions from `--codex-home` to target Homes. |
| `align` / `fix-visibility` | `-e`/`--execute`, `--provider P`, `--active-only`, `--keep-account`, `--no-index`, `--with-subagent-history`, `--json` | Aligns indexes, `model_provider`, names, Goals, and legacy account bindings. |
| `prune` | `-e`/`--execute`, `--no-ghosts`, `--json` | Combined preview/prune for `review`, `sidechat`, `archived`, and `ghost`. |
| `prune-reviews` / `prune-sidechats` / `prune-archived` / `prune-ghosts` | `-e`/`--execute`, `--json` | Atomic single-category prune. |
| `prune-empty` | `--id FULL_UUID` (repeatable), `-e`/`--execute`, `--json` | Prunes verified empty sessions past the 24h grace period. |
| `prune-subagents [target]` | `--all`, `--include-sidechats`, `-e`/`--execute`, `--json` | Prunes subagents and their directly attached Guardian Reviews (keeps main session). |
| `delete targets...` | `--allow-main`, `--with-subagents`, `-e`/`--execute`, `--json` | Targeted deletion by session name or ID prefix. |
| `recover-deletions` | `--all`, `-e`/`--execute`, `--json` | Inspects and finalizes interrupted shared deletions. |
| `repair-spawn-index [thread_id]` | `--all`, `-e`/`--execute`, `--json` | Backfills local subagent indexes, spawn edges, and paged history. |
| `vacuum` | `--all-homes`, `-e`/`--execute`, `--json` | Compacts `state_*.sqlite` and `thread_history_*.sqlite` when clients are idle. |
| `storage` | `--json` | Analyze all local managed Homes. [Storage analysis](sessions-and-maintenance.en.md#storage-analysis) explains the estimates. |
| `vacuum-logs` | `--home NAME`, `--json`, `-e --expect TOKEN` | Preview one idle log database. Execution requires the token from a matching preview. Use `.codex` for the main Home. |
| `history-stats` | `--thread FULL_UUID`, `--json` | Read-only stats for paged history DB size, free pages, and embedded images. |
| `prune-history` | `--thread FULL_UUID`, `--min-mib N` (default 32), `--hours N` (default 24), `-e`/`--execute`, `--expected-history SIG`, `--json` | Prunes verified cold paged-history copies while keeping main Home and latest complete copy. |
| `restore-history` | `--thread FULL_UUID` (required, plus `--codex-home`), `-e`/`--execute`, `--expected-history SIG`, `--json` | Restores blank paged history from a complete peer copy. |
| `preserve-home` / `sync-goal thread_id` | `sync-goal` supports `--clear-shared`, `--resume-after-limit` | Explicit helper writers for protecting sub-Home data or syncing one shared Goal. |

### `codexdeck clean` (`codex-clean`) and `codex-r`

```bash
codexdeck clean
codexdeck clean -e --timeout 10 --force
codex-r --version
```

- `codex-clean`: `-e` / `--execute` (stop eligible daemons), `--dry-run` (default preview), `-f` / `--force` (`SIGKILL` after timeout), `--timeout SEC` (1–60, default `5`), `--home PATH`, `--expect SIG`, `--json`.
- `codex-r [args...]`: `exec`s native `codex` directly without rotation or terminal wrappers.

## Preview vs. Execute Semantics

| Mode | Commands |
| --- | --- |
| **Read-only** | `codexdeck monitor/doctor/export`, `codex-a list/show/home-path`, `codex-s list/history-stats/storage`, `codex-clean --dry-run` |
| **Requires a matching preview** | `codex-s vacuum-logs --home NAME -e --expect TOKEN` |
| **Preview by default (`-e` / `--execute` to apply)** | `codexdeck clean`, `codex-a config-sync`, `codexdeck auto dedup-installs`, and the `codexdeck sessions` actions `sync`, `sync-homes`, `align`, `prune*`, `delete`, `recover-deletions`, `repair-spawn-index`, `vacuum`, `prune-history`, `restore-history` |
| **Executes by default** | `codex-s preserve-home`, `codex-s sync-goal`, `codex-a quota` (queues background wakes for eligible Homes) |

If an existing script relies on `sync` or `dedup-installs` writing by default, add `-e` or `--execute` to keep that behavior. An explicit preview such as `codex-s sync --dry-run` still works.

Signature-checked commands (`codex-clean --expect`, `codex-a dedup-installs --expect`, `codex-s prune-history/restore-history --expected-history`) abort if targets change after preview; re-preview before retrying.

## Exit Codes

| Command | Exit codes |
| --- | --- |
| `codexdeck monitor` (one-shot) | `0` ok; `1` runtime error or unmatched filter; `2` network stalled; `3` session failed; `4` critical alert or stall suspect; `5` observation degraded with `--strict-observation`; `130` interrupted |
| `codexdeck doctor` | `0` healthy; `1` no active instances found; `2` observation degraded |
| `codex-auto` / `codex-a` | `0` ok (or native exit code); `1` `quota` unconfirmed or wake launch failure; `2` usage, config, or probe error; `3` all group Homes exhausted; `4` available Homes failed to resume target; `75` maintenance lock busy; `127` native `codex` not found; `130` interrupted |
| `codex-sessions` / `codex-s` | `0` ok; `1` `prune-history` target failure or compaction warning; `2` validation, runtime, or lock error; `130` interrupted |
| `codex-clean` | `0` ok or no eligible daemons; `2` protected clients/blockers or error; `130` interrupted |
| `codex-r` | Native `codex` exit code, or `127` if native binary cannot be resolved |

## XDG Directories & Upgrade Compatibility

Keep the same directory environment across install, launch, and uninstall. XDG variables accept absolute paths only; empty or relative values fall back to defaults. Run `codex-a show` or open **Auto config** in F2 to inspect active paths. New private directories use `0700`, and private config files use `0600`.

| Purpose | Environment variable | Default location |
| --- | --- | --- |
| User command symlinks | `CODEXDECK_BIN_DIR` | `~/.local/bin` |
| Isolated Python env, install manifest & downgrade wheels | `CODEXDECK_INSTALL_ROOT` / `XDG_DATA_HOME` | `~/.local/share/codexdeck/` |
| Dashboard preferences | `XDG_CONFIG_HOME` | `~/.config/codexdeck/preferences.json` |
| Default Home, toggles & rotation groups | `XDG_CONFIG_HOME` | `~/.config/codex-auto/settings.json` and `groups.json` |
| Shared Config preferences | `XDG_CONFIG_HOME` | `~/.config/codex-auto/config-sync.json` |
| Field digests and directory identities | `XDG_STATE_HOME` | `~/.local/state/codex-auto/config-sync-baseline.json` |
| Quota markers, wake records, logs & cross-process locks | `XDG_STATE_HOME` | `~/.local/state/codex-auto/` |
| Custom shared Home registry, maintenance summary & write locks | `XDG_STATE_HOME` | `~/.local/state/codex-sessions/` |
| Rebuildable Goal scan cache | `XDG_CACHE_HOME` | `~/.cache/codex-sessions/` |
| Temporary sockets & wake working dirs | `XDG_RUNTIME_DIR` | `$XDG_RUNTIME_DIR/codex-auto/` (falls back with warning to `$XDG_CACHE_HOME/codex-auto/runtime/`) |

- **Legacy layout compatibility**: Explicit `CODEX_AUTO_DIR` keeps the single-directory layout. If neither `XDG_CONFIG_HOME` nor `XDG_STATE_HOME` is set to a valid absolute path and `~/bin/.codex-auto` already exists, Auto continues using it; new installs do not create it.
- **Legacy config migration**: If `settings.json` still sits in the XDG state dir while the config dir lacks one, Auto reads it read-only until your first edit, then writes to the config dir. Combined rotation group state migrates on next state save (saving group config before updating state).
- **Consistency across shells**: Changing XDG variables does not move `~/.codex`, `~/.multicodex`, or custom Home registries. Exit running tools before switching paths, and keep the same variables across terminals so locks stay shared.

## Environment Variables

| Variable | Purpose |
| --- | --- |
| `CODEX_HOME` | Override active Codex Home; takes precedence over saved default and disables auto-rotation for that launch |
| `CODEX_SQLITE_HOME` | Override native SQLite location; unset before running `codex-s sync` or `align` so each Home uses its own DB |
| `CODEX_APP_SERVER_EXECUTABLE` | Override native Codex executable used by `codex-sessions` |
| `CODEX_AUTO_DIR` | Force a single directory for Auto config and state |
| `CODEX_AUTO_BIN` | Override native `codex` path for `codex-auto` (same as `--auto-codex-bin`) |
| `CODEX_AUTO_ACCOUNT_SWITCH` | Override saved auto-rotation toggle (`1`/`0`) |
| `CODEX_NO_AUTO_SWITCH` | Set to `1` to force-disable auto-rotation |
| `CODEX_AUTO_HOME_GROUP` | Override active rotation group |
| `CODEX_AUTO_ALIGN_NEW_HOME` | Toggle auto-alignment on new Home creation (`settings.json` key, `"1"`/`"0"`) |
| `CODEX_AUTO_TRUST_CWD` | Set `"1"` (or env `1`/`0`) to control working-directory trust preflight |
| `CODEX_AUTO_PERSIST_DAEMON` | Set to `1` to keep a shared daemon alive after terminal disconnect |
| `CODEXDECK_INSTALL_ROOT` / `CODEXDECK_BIN_DIR` | Override program directory and command symlink directory for install/uninstall |
| `CODEXDECK_VERSION` / `CODEXDECK_REPOSITORY` | Override target release version or GitHub repo in `install.sh` |
| `XDG_CONFIG_HOME` / `XDG_STATE_HOME` / `XDG_CACHE_HOME` / `XDG_DATA_HOME` / `XDG_RUNTIME_DIR` | Standard XDG base directory overrides (absolute paths only) |
| `NO_COLOR` / `TERM=dumb` | Disable terminal colors and styled indicators |

## Log, Task Summary & Backup Retention

| Artifact | Retention & privacy boundaries |
| --- | --- |
| `codex-auto.log` | Retains the last 72 hours on write or prune. |
| `deck-tasks.json` | Retains up to 500 task summaries within the last 72 hours; stores only redacted category, status, and duration—never session bodies, paths, raw errors, or user input. |
| `last-maintenance.json` | Stores the last maintenance run steps, status, and redacted blocker reasons without command output, paths, or session bodies. |
| Native `logs_*.sqlite`, generated images, migration backups, `.retired/` | **Exempt from 72-hour auto-expiry** and preserved on uninstall. Native tool logs may contain paths—inspect before sharing. |
