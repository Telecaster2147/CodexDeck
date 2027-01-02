# Sessions & Maintenance

[Home](../README.en.md) · [Docs Portal](README.md) · [简体中文](sessions-and-maintenance.md) / **English**

[F3 Session Library](#f3-session-library) · [Shared Session Directories: sync vs. align](#shared-session-directories-sync-vs-align) · [Empty Sessions](#empty-sessions) · [Paged History & Install Deduplication](#paged-history--install-deduplication) · [F4 Maintenance, Recovery & Vacuum](#f4-maintenance-recovery--vacuum) · [Background Processes & Terminal Exit](#background-processes--terminal-exit)

## F3 Session Library

Unlike F1's observation filters, **F3 Library** covers `~/.codex`, all managed sub-Homes, registered shared Homes, and the currently selected external Home. When multiple Homes share the same physical directory, rows are deduplicated by physical file while keeping per-Home index differences visible.

| Shortcut | Action |
| --- | --- |
| `/` / `Esc` | `/` focuses the workspace filter; `Esc` leaves details or input focus |
| `j` / `k` / `↑` / `↓` | Move selection |
| `→` / `←` / `e` / `E` | Expand or collapse subagents on the selected main branch (`E` toggles all) |
| First column | Click the checkbox to toggle selection. Review checked rows before previewing deletion. |
| `Space` / `Ctrl+Space` | Toggle row selection |
| `a` / `A` / `u` | `a` select visible; `A` select all matching; `u` clear selection |
| `y` / `Y` | `y` copy thread ID; `Y` copy resume command (run in your work terminal) |
| `r` / `o` / `p` | `r` refresh; `o` narrow screen: toggle action options; `p` preview selected action |

- **Tree expansion**: In **Main Threads**, click an expandable main session or press `e` to toggle its subagents. Workspace or text searches matching a subagent automatically expand that branch.
- **Category selector**: Offers `Main Threads`, `All Active (excl. empty)`, `Empty`, `Archived`, `Guardian Review`, `Side Chat`, `Missing file` (ghost sessions), `Fork Ancestor`, `Other`, and `Unindexed`. Switching categories clears selections, details, and resume commands that are no longer visible.
- **Index status toggle**: In the details pane, click **Index Status** (`Idx` on narrow screens) to expand or collapse per-Home index consistency details for the selected session.
- **Quitting from Library**: While typing in the search field, `q` enters text; press `Esc` or switch back to F1 before pressing `q` to quit.

### History revisions and local caches

CodexDeck recognizes the two extra checkpoint fields in Codex 0.179 when comparing paginated history with 0.177.4. A new destination revision refers to the actual copied checkpoint. Divergent histories and incomplete schema upgrades remain protected.

The native turn metadata cache stays local. Shared deletion records evidence for the selected sessions only. Cleanup skips unknown formats, links and unverifiable rows. If the cache changes during recovery, review the retained entries before trying again.

### Seeing the same conversations after a Home switch

With automatic session sync enabled, changing the default Home prepares its local index. Auto checks again at interactive startup and before the first page of each resume picker. New conversations, forks, renames, completions, archives and restores trigger background updates. A plain native client bypasses these hooks. Reopen the managed picker to catch changes made elsewhere.

A refresh drops a retry only when the file, local index entries, names, child links and active writer locks are all absent across the shared Homes. This removes only the retry record. It never deletes a conversation or its index.

With session sync on, `codex-auto resume` and the managed `codex resume` can list conversations created by other accounts in the same shared library. Auto checks the file path and thread ID and preserves creator metadata, search filters and pagination cursors. Independent Homes and clients with sync off keep the native account filter. Codex still checks the provider and access when opening a conversation.

Only managed Homes sharing both physical directories participate. The indexer verifies file headers and local database pointers. Independent copies, conflicting names and busy writers are protected. A native deletion can hide a stale picker entry only after confirmation and checks for both a missing source row and missing file. No files or index rows are automatically deleted. Use F4 to review residual records.

When a native delete notification precedes the database commit, Auto retries briefly in the background. Each page rechecks the library and sync setting without rewriting the cursor. Disabling sync or changing the library while a cross-account request is in flight may return an empty page. Reopen the picker to query with the current settings.

Once a sync or picker check sees the file or source index entry again, the old marker is retired. Each library keeps up to 512 markers for 30 days. Old and new windows store markers separately. Older markers without source information no longer filter results in new windows. Timeouts, locks and expired markers can leave stale entries visible in a native list.

Manual and automatic resume prepare the selected thread, subagent history, names and Goal on demand. Manual resume can warn and fall back to Codex. Quota rotation checks the source and target file and can try another Home. Only verified interruptions qualify for automatic continuation. Turning off automatic index sync leaves existing resume safeguards in place.

## Shared Session Directories: sync vs. align

New sub-Homes symlink `sessions` and `archived_sessions` to `~/.codex` by default, keeping credentials, configuration, `state_*.sqlite` indexes, Goals, and paged history databases separate. Exit affected Codex clients before syncing or aligning.

```bash
codexdeck sessions list --all-homes
codexdeck sessions sync
codexdeck sessions sync -e
codex-s align
codex-s align -e
```

| Command | Default mode | Behavior & scope |
| --- | --- | --- |
| `codexdeck sessions sync` (`codex-s sync`) | Preview only (`-e` / `--execute` to apply) | Merges standalone sessions from `~/.multicodex/*` into `~/.codex` and links them. `--dry-run` remains available for an explicit preview. |
| `codex-s sync-homes [targets...]` | Preview only (`-e` executes) | Shares session dirs from `--codex-home` to target Homes (or `--all` for all sub-Homes). |
| `codex-s align` (alias `fix-visibility`) | Preview only (`-e` executes) | Aligns indexes, `model_provider`, names, Goals, and clears legacy account bindings (`--keep-account` skips clearing, `--no-index` skips cleaning malformed `session_index.jsonl` lines, `--active-only` skips archived). Unset `CODEX_SQLITE_HOME` before running. |
| `codex-s repair-spawn-index [thread_id]` | Preview only (`-e` executes) | Repairs local subagent sessions, parent-child edges, and paged history. Passing a specific `thread_id` locks only that thread so other windows and shared daemons can stay open; omitting it or passing `--all` requires related Homes to be idle. |

> [!WARNING]
> Homes linked to the same physical session directories share the underlying rollout files. Deleting a shared file removes it for every peer Home. Migration backups stay on disk, and downgrading or uninstalling never reverses a deletion.

- **Full subagent paged history**: Pass `--with-subagent-history` to `sync`, `sync-homes`, or `align` (or check the option in F4) to scan and backfill full subagent paged history. This scan is slower and skips records with conflicts, active sessions, or preserved migration backups.

## Empty Sessions

Opening a new Codex window without sending a message can leave a rollout containing only initialization metadata. An empty title, zero tokens, or a single blank index is never enough to prove a session is empty: `codex-sessions` checks initialization records, all linked Home indexes, paged history, Goals, pins, aliases, attachments, parent-child edges, and Fork references across every peer Home sharing that session root.

```bash
codex-s list --category empty
codex-s list --all-homes --category empty
codex-s prune-empty
codex-s prune-empty --id FULL_THREAD_ID
codex-s prune-empty -e
```

- **Hidden from normal views**: F3 `Main Threads` and `All Active (excl. empty)`, standard `codex-s list` / `--main` / `--all` / standard JSON output, and regular `codex-s prune` all exclude empty sessions. View them explicitly in F3 `Empty` or with `codex-s list --category empty` (cannot be combined with `--main` or `--all`). The Empty view shows counts and sizes without resume commands.
- **24-hour grace period**: Newly opened empty threads appear immediately in the Empty list, but are protected for at least 24 hours from the latest of metadata creation time, file mtime, and linked DB timestamps (retained if creation time cannot be verified).
- **Preview & execute**: In F3 `Empty`, select rows (or leave unselected to preview all matches in scope) and click **Preview empty cleanup**, or run `codex-s prune-empty` (repeatable `--id FULL_UUID`, `-e` to apply). Preview shows protection reasons and affected Homes. Execution stops if an active client, write lock, or target change is detected; shared rollouts are deleted once while each linked Home clears its own index.

## Paged History & Install Deduplication

### Inspecting, pruning, and restoring paged history

`codex-s history-stats` reports per-Home `thread_history_*.sqlite` size, free pages, record bytes, and embedded image bytes (encoded record size differs from on-disk image files):

```bash
codex-s history-stats
codex-s prune-history
codex-s prune-history --thread FULL_THREAD_ID -e
codex-s --codex-home "$HOME/.multicodex/work" restore-history --thread FULL_THREAD_ID
codex-s --codex-home "$HOME/.multicodex/work" restore-history --thread FULL_THREAD_ID -e
```

- **Retention rules**: `prune-history` previews by default and targets only paginated main sessions whose records meet `--min-mib` (default `32` MiB) and whose shared rollout has been idle for at least `--hours` (default `24`). It retains the main Home copy and the latest complete copy reaching the shared rollout tail, skipping unique non-empty history, conflicts, unfinished latest turns, incomplete Goals, live records, external image dependencies, or changed rollouts.
- **Locks & safety**: Scanning does not hold the global write lock. Before writing, each target is rechecked for idle status, per-Home thread locks, DB identity, and rollout state, committing per copy. Raw rollouts, image files, credentials, thread indexes, and Goals are never deleted. Regular `prune`, `sync`, and startup never auto-prune history.
- **Reading after pruning & restore**: Pruned sub-Homes may show empty paged history until re-projected by `codex resume FULL_THREAD_ID` (which reclaims disk space back) or restored via `restore-history -e` (target must be idle with an initialized history DB; never overwrites non-empty records).

### Install hardlink deduplication

`codexdeck auto dedup-installs` (also available as `codex-a dedup-installs`) checks content, file identity, and permissions across versioned app-server binaries, voice assets, static plugin assets, and read-only Git packs. It previews by default and accepts `--dry-run` for an explicit preview. Use `-e` or `--execute` to hardlink the matching files.

```bash
codexdeck auto dedup-installs
codexdeck auto dedup-installs -e
```

- The launcher also checks install signatures automatically when installations change.
- Never edit hardlinked files in place—replace them whole on update. Git worktrees, indexes, locks, plugin identities, and SQLite DBs remain separate per Home, and older app-server versions remain available for rollback.

## Storage analysis

In F4, press `d`, then `r`. The scan covers the local main Home and managed sub-Homes, independent of the Tools selection and rotation group. External or symlinked Homes are excluded. Press `Ctrl+K` to cancel. Opening F4, launching Codex and switching Homes never start this scan.

- Usage counts allocated file blocks once per device and inode. Shared sessions and hard links count once. Skipped paths can make totals incomplete.
- Only eligible log databases contribute to the free-page estimate. Install deduplication has its own estimate. Cold history is the logical size of candidate records under the default policy. Do not add these figures together. A dash means the estimate was unavailable.
- Analysis keeps plugin worktrees, images and history in place. It does not apply maintenance or delete records.

### Compact one log database

Keep the target idle until completion. Select an eligible row and press `Enter`, then review the Home and estimate before confirming. Alternatively, replace `work` below with a managed name or `.codex` for the main Home.

```bash
codex-s storage
codex-s vacuum-logs --home work --json
```

Only a `ready` preview supplies a `token`. To proceed, replace `TOKEN` in `codex-s vacuum-logs --home work -e --expect TOKEN`. A changed file requires a new preview. These commands do not accept a global `--codex-home` override.

Only a recognized `logs_2.sqlite` with at least **32 MiB** and **25%** free pages qualifies. Keep at least three times the database size available. Active clients, unexplained occupancy, linked files, sidecars (even empty ones) or an unfamiliar schema block compaction. Leave sidecars intact. The operation checks integrity, records and sequence numbers before and after rewriting. Actual net savings may differ from the estimate. Regular `vacuum` and batch maintenance exclude logs.

## F4 Maintenance, Recovery & Vacuum

Press `c` in F4 for [Shared Config](guide.en.md#f4--maintenance). Its batch sync covers all managed Homes.

Choose a Home or All Homes in **Maintenance Tools**. The task list groups cleanup, synchronization and recovery. Press `o` for the focused task or `p` for checked steps. Batch execution follows the order `clean` → `sync` → `align` → `vacuum`. All steps start unchecked. The page also shows the last run and local editor integration status.

- **Concurrent tasks**: During quota checks or wakes, change defaults, groups and toggles, browse F3, rescan F4 or individually preview deletion, cleanup, deduplication, vacuum and history statistics. Sync, alignment, combined previews, additional probes, clearing markers, Home creation/removal and maintenance writes must wait.
- **Progress and cancellation**: Switching pages keeps tasks running. `Ctrl+K` stops only a cancellable task on this page. Committed changes remain. On exit, wait for all tasks or cancel eligible tasks and wait for the rest.
- **Wake confirmed**: Each Home returns to its local quota status after two minutes. New restrictions take priority. Batch scope is fixed at launch. Group-only wakes recheck membership in the original group before sending.
- **Preview first**: F4 and CLI maintenance commands preview affected scope, blockers, and equivalent CLI commands before writing. Deleting main sessions requires typing the short confirmation ID shown in the modal (or passing `--allow-main` on CLI).

```bash
codex-s prune
codex-s prune-subagents --all
codex-s delete TARGET_ID --allow-main --with-subagents
codex-s recover-deletions --all
codex-s vacuum --all-homes
```

### Category pruning & overlap

- `codex-s prune` (add `--no-ghosts` to skip missing-file ghosts) previews and cleans `review`, `sidechat`, `archived`, and `ghost` while protecting active main sessions, active subagents, and fork ancestors. Atomic commands (`prune-reviews`, `prune-sidechats`, `prune-archived`, `prune-ghosts`, `prune-empty`) target one category at a time.
- `codex-s prune-subagents` (by main session name/title/prefix or `--all`, plus optional `--include-sidechats`) includes **Guardian Reviews directly attached to the selected subagents** in the same preview and confirmation list while keeping Guardian Reviews attached directly to the main session. Because `prune` / `prune-reviews` and `prune-subagents` overlap, re-preview the other after executing one.
- Shared path conflicts, multi-parent edges, fork dependencies, or active Homes trigger skips or blockers (inspect `skipped_shared` in `--json`). Unarchived and linked counts describe cleanup scope, not live running agent counts.

### Finalizing interrupted deletions (`recover-deletions`)

Shared session deletion records original index pointers and rollout identity before removing the rollout and finalizing each DB. If interrupted mid-operation:

1. Run `codex-s recover-deletions --all` (or **Finalize Interrupted Deletions** in F4) to preview pending journal entries.
2. Verify the affected scope, then add `-e` (or confirm in F4) to finalize.

Recovery finalizes only metadata whose rollout is confirmed absent with matching identity; it never deletes files again or restores deleted rollouts, and preserves conflicting, recreated, or legacy uncertain entries.

### Database compaction (`vacuum`)

`vacuum` requires affected Homes to be idle and rechecks each DB before compacting. Free-page sizes in preview are estimates; actual net savings compare main DB and WAL allocated blocks and can be negative while WAL files adjust or long-running read transactions block truncation. If `prune-history` committed with a compaction warning, wait for clients/readers to close and run `codex-s --codex-home PATH vacuum -e` without re-pruning history.

## Background Processes & Terminal Exit

Each Home keeps independent credentials, control sockets, and DBs, so background daemons are likewise isolated per Home.

- **Private backends vs. persistent daemon**: `codex-auto` reuses a verified local daemon when present, or starts a private stdio backend tied to that terminal window instead of spawning persistent daemons for every rotation target. Set `CODEX_AUTO_PERSIST_DAEMON=1` before launch if you want a shared daemon to remain running after the terminal disconnects. Auto never force-stops an existing shared daemon on window exit.
- **Terminal disconnect guard**: On Linux, interactive Auto windows use a lightweight guard that monitors terminal disconnect and frontend exit. Only when both occur while the launcher is suspended does it resume the launcher to exit cleanly and tear down its private backend; normal `Ctrl+Z` suspension while the terminal remains attached is preserved.

### Stopping idle managed daemons (`codex-clean`)

```bash
codexdeck clean
codexdeck clean --home "$HOME/.multicodex/work"
codexdeck clean -e
```

- `codex-clean` previews by default (`-e` / `--execute` applies; pair with `--timeout` seconds and `-f` / `--force` for `SIGKILL` after timeout).
- Targets only recognized idle managed daemons (`managed app-server`, `daemon pid-update-loop`, `daemon code-mode-host`) and protects all connected or waiting local, desktop, and remote clients.
- Stops immediately if a new client appears, process identity changes, or remote routing or process ancestry cannot be verified. If interrupted, check per-PID outcomes and re-preview—never bulk-kill background processes by name.
