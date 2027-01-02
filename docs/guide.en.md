# CodexDeck User Guide

[Dashboard controls](#dashboard-controls)

[Home](../README.en.md) · [Docs Portal](README.md) · [简体中文](guide.md) / **English**

[Daily Workflow](#daily-workflow) · [Switching Pages & Layout](#switching-pages--layout) · [Basic terminology](#basic-terminology) · [F1 Monitor Shortcuts](#f1-monitor-shortcuts) · [Reading Session Signals](#reading-session-signals) · [Scripting, Diagnostics & Export](#scripting-diagnostics--export) · [Privacy & Read-Only Boundary](#privacy--read-only-boundary) · [Troubleshooting](#troubleshooting)

One terminal is running tests, another is editing code, and a third Codex session is waiting for approval. Open `codexdeck`, press `!` to jump to the session that needs you, and press `y` to copy its terminal clues so you can respond in the original window without moving the session.

## Daily Workflow

1. Start Codex in your work terminal as usual, then run `codexdeck` in another terminal (activate your virtual environment first if installed from source).
2. Press `!` to jump to the next session waiting for user action or recovery. Press `1` for the Activity timeline or `2` for recorded Command Output.
3. Press `y` to copy the working directory, PID, TTY, or tmux details via OSC 52 (or read them from the details header if clipboard access is unavailable), then approve or reply in the original terminal.
4. Press `q` or `Ctrl+C` to close CodexDeck. Running Codex sessions continue unaffected.

## Switching Pages & Layout

The Full edition opens on F1 Monitor. See [Homes & Rotation](homes-and-rotation.en.md) and [Sessions & Maintenance](sessions-and-maintenance.en.md) for F2–F4 workflows:

- **Switching pages**: use `F1`–`F4`, the top bar buttons, or `Ctrl+G` to cycle pages; use `Alt+1`–`Alt+4` when your terminal or IDE intercepts function keys. Outside text inputs, `[` and `]` also switch pages. If Alt and a digit insert a symbol in a text field, use `Ctrl+G`.
- **Focus and terminal size.** Use at least 50 columns × 20 rows. F1–F4 and Alt+1–Alt+4 work during startup. Close dialogs before switching pages. If a text field captures `q`, press `Esc` to leave it first.
- **Concurrent tasks**: During quota checks or wakes, change defaults, groups and toggles, browse F3, rescan F4 or individually preview deletion, cleanup, deduplication, vacuum and history statistics. Sync, alignment, combined previews, additional probes, clearing markers, Home creation/removal and maintenance writes must wait.
- **Progress and cancellation**: Switching pages keeps tasks running. `Ctrl+K` stops only a cancellable task on this page. Committed changes remain. On exit, wait for all tasks or cancel eligible tasks and wait for the rest.
- **Wake confirmed**: Each Home returns to its local quota status after two minutes. New restrictions take priority. Batch scope is fixed at launch. Group-only wakes recheck membership in the original group before sending.
- **Narrow screens**: press `Enter` to open session details and `Esc` to return to the list. Dialog buttons wrap to fit the screen. Press `?` for help.

**Keyboard navigation** uses `Tab` and `Shift+Tab` to move between controls. Press `Enter` to activate a button or open a list, use the arrows and confirm with `Enter`. Toggle checkboxes with `Space` and go back with `Esc`. Letters and punctuation type text in fields. Leave the field for `?` help, or use `Ctrl+P` to search commands. On the main screen `Ctrl+Q` requests exit even while typing.

## Basic terminology

- A **Goal** is a task objective that Codex saves for a session along with its status, such as active, paused, or complete. Auto checks that status before continuing a Goal during quota handoff. [Automatic handoff and Goal recovery](homes-and-rotation.en.md#automatic-handoff-goal-recovery--subagents)
- A **shared session file** holds the conversation and can be read by several Homes. A **session index** is each Home’s own catalog for listing and locating conversations. A Home can have access to the file while the conversation is missing from its list because its local index lacks the entry. [Shared directories and index alignment](sessions-and-maintenance.en.md#shared-session-directories-sync-vs-align)
- **Wake** sends a real `hi` message to an eligible Home whose quota has reset. This starts its next 5-hour window early and can consume quota. For a quota reading alone, use `r` on F2. [Quota queries and wake](homes-and-rotation.en.md#quota-queries-vs-wake)

## F1 Monitor Shortcuts

| Action | Keys |
| --- | --- |
| Move cursor, open details, go back / cancel | `j`, `k`, arrow keys, `Enter`, `Esc` |
| Jump to the next pending or abnormal session | `!` (standalone monitor also accepts `]`) |
| Copy working directory and source terminal clues (PID / TTY / tmux) | `y` |
| Read the highlighted row’s tooltip, status, mode and source | `i`, then `Esc` to close |
| Expand or collapse subagents | `Space` |
| View Activity timeline, read-only Command Output | `1`, `2` (`3` also accepted) |
| Search / filter, next match, previous match, follow end | `/`, `n`, `N` (`Shift+N`), `f` |
| Toggle workspace-grouped vs flat view, hidden sessions, zoom | `g`, `h`, `z` |
| Immediate full refresh, command palette, settings, shortcuts help | `r`, `Ctrl+P`, `s`, `?` |
| Quit CodexDeck | `q`, `Ctrl+C` |

Press `Enter` on a session to open details and `Esc` to return. With multiple tasks, `Esc` returns to the task list first. During search, `Enter` confirms and `Esc` cancels.

Press `s` for Settings. Move with `Tab` or `Shift+Tab`, open a list with `Enter`, use the arrow keys and confirm with `Enter`. Toggle switches with `Space`. Changes take effect immediately.

## Reading Session Signals

| Signal / Symptom | Meaning & Next Step |
| --- | --- |
| **Input required / Action required** | The original terminal is waiting for tool approval, user input, or login confirmation. Handle it there. |
| **No recent messages** | Press `2` to check Command Output; a build or test suite may still be running. |
| **Suspected stall** | Multiple consecutive samples show no progress. Check the original terminal and output before interrupting. |
| **Stale TCP data** | The last connections remain available. Current status is unknown. Wait for a new sample or press `r` to refresh. |
| **Compaction estimate** | The estimate compares current context usage with a matching threshold. Cumulative usage cannot substitute for context, and reaching the threshold does not prove compaction has started. |
| **Monitoring impaired** | A primary data source failed for at least 3 consecutive full samples spanning 10+ seconds. Missing per-session CPU on shared processes alone does not trigger this state. |
| **Footer shows delayed updates** | Sampling fell behind its interval budget. Press `r` for a full refresh, or run `codexdeck doctor` if it persists. |

## Scripting, Diagnostics & Export

Monitoring, diagnostics, and single-session exports work non-interactively:

```bash
codexdeck monitor --once --format json
codexdeck monitor --watch --format ndjson
codexdeck monitor --codex-home "$HOME/.codex" --once
codexdeck doctor --format json
codexdeck export --session SESSION_ID
```

- Replace `SESSION_ID` with the full session ID or session key.
- `--codex-home` and `--pid` filter observation, diagnostics, and export only; they do not scope management commands.
- Exit code `0` on one-shot monitoring does not promise every auxiliary collector succeeded; add `--strict-observation` to exit with code `5` when observation is degraded. See [CLI Reference](cli-reference.en.md) for all exit codes.
- Machine output schemas: `schema_version: 1` for monitor snapshots, `doctor_schema_version: 2` for doctor reports, and `export_schema_version: 3` for session exports.

## Privacy & Read-Only Boundary

- **Read-only observation**: F1 Monitor, `monitor`, `doctor`, and `export` only read `/proc`, socket stats, SQLite databases, and rollout logs readable by the current user. They never inject stdin or alter Codex files.
- **Bounded output**: Command output and search cover retained recorded excerpts only; CodexDeck never attaches to PTYs.
- **Review before sharing**: JSON, diagnostics, and exports omit terminal transcript bodies, but titles, paths, error messages, task summaries, and screenshots may still contain sensitive details.

## Troubleshooting

| Symptom | First Check |
| --- | --- |
| Empty session list | Run `codexdeck doctor`; confirm CodexDeck runs on the same Linux distro/host, under the same user, with `/proc` and Codex data readable. |
| Only F1 appears in Full install | Run `type -a codexdeck` to check which binary is shadowed on `PATH`, and confirm `codexdeck` and `codexdeck-management` share the same version and Python environment. |
| Function keys intercepted by terminal/IDE | Use `Alt+1`–`Alt+4` or `Ctrl+G` to switch pages. |
| `q` does not quit | A search or input box has focus; press `Esc` or `F1` first, then `q`. |
| Running session differs from default Home | Run `codex-auto show`, `codex-auto home-path`, and check `CODEX_HOME` in that shell; see [Homes & Rotation](homes-and-rotation.en.md). |

## Dashboard controls


F1 monitors running work. F2 manages Homes and quota. F3 finds, resumes or deletes conversations. F4 maintains services and storage. Click Guide on F3 or F4 for in-app instructions.


### F2 · Homes & Rotation

Select a Home with `↑↓` or `j/k`. Press `Enter` for full details, `l` to switch between rows and scrollable details, or `y` to copy its path.

| Action | Keys |
| --- | --- |
| Browse groups | `,` and `.` switch tabs, `b` lists groups and `o` shows other Homes. Browsing keeps the active group unchanged. |
| Manage groups | `+` creates, `a` activates the displayed group and `e` edits it. In the `g` group list, press `Enter` to focus the group button and again to save. |
| Change membership | `m` joins or leaves the displayed group. `M` picks another group to join. In the editor, `Tab` changes panes, `Space` marks rows and `Enter` activates buttons. |

| Control or message | What it does |
| --- | --- |
| Refresh r / Refresh and wake W | The first checks quota. The second may send a real hi to eligible Homes and consume quota. |
| Plan | A dedicated column on wide screens, an inline label when space permits, or the selected Home's details on narrow screens. Plans update with quota queries. Missing plans appear as `—`, unrecognized plans as Unknown, and stale values are marked as old. |
| Tabs, …, comma and period | Browse a group or All Homes. Numbers show available/total. The dot marks the selected rotation group. Batch actions use the tab you are viewing. Stop keeps saved results. |
| + / Activate / Edit group | Create a group, select the displayed group for Auto, or edit its members. The rotation switch is separate. |
| Manage g | Select, rename, duplicate or delete groups. The group picker shows cached available-Home counts, 5h and weekly totals. Duplicating copies the order and auto-join setting. Deleting a group keeps its Homes. |
| Outside o | Show or hide nonmembers without changing the query scope. Row numbers show configured order. |
| Refresh R / Wake w | Check only the highlighted row. Wake asks before sending hi to an eligible Home. Neither changes the batch timestamp. |
| Membership / + / Copy path | Click a group to browse it. Append the Home to a group or confirm removal. Removing the last member deletes the empty group. Copy path sends the directory to your clipboard. |
| Default d / Clear c | Choose the next launch Home. At a quota interruption, existing Auto windows prefer an eligible in-group default. Press `c` to clear a local flag. Clearing a flag does not refill quota. ● marks running Homes. |
| Create n / Remove x | Sign in separately. Archiving retains the sub-Home. Permanent deletion removes its local data. Check backups and shared files first. |
| Rotation t / Groups g | Enable rotation and select, create or edit a group. Launch via Auto with the current Home in that group. |
| Add / Remove / Move to | Check one group member or highlight a row with no members checked. Choose **Move to**, enter a position starting at 1 and press Enter. Other members retain their relative order. Save to apply. Remove only takes the Home out of the group. |
| 5h / Weekly / Weekly reset | Sort cached percentages either way or order reset times nearest or farthest first. Missing data comes last. Undo reverts edits, Save applies, Back discards. Delete group retains Homes. |
| History h / Auto settings i | Review switches or change launch settings. Recovery preferences have individual descriptions and save when toggled, so you can adjust several in one dialog. Alignment on creation applies to future Homes only. |

### F3 · Library

Press `/` to filter workspaces and `Enter` or `Esc` to keep the filter and return to the table. Browse with `↑↓` or `j/k`, page with `PgUp/PgDn` and jump to the ends with `Ctrl+Home/End`. Press `→` to expand and again to enter the first child. Press `←` to fold. In details use `j/k` to scroll, then `Tab` and `Enter` to expand sync status.

**To delete just two sessions**, press u to clear old selections, check each with Space, choose Delete selection and press p. Check targets and skips. Default prune scans the target library by category.

| Control or message | What it does |
| --- | --- |
| Workspace / Home | Filter by directory and choose a library. Review all affected Homes, including shared copies. |
| Expand E / Refresh r | Toggle all branches. Click an arrow or press e for one branch. Refresh reloads the list. |
| Space / All A / Clear u | Toggle a row with Space or `Ctrl+Space`. Lowercase a adds visible rows, uppercase A selects all matches including collapsed children. Clear deselects. |
| Enter / Index Status / Back Esc | Inspect a session and per-Home index issues, show or hide the Homes with consistent indexes (Idx on narrow screens), or return to the list. |
| Copy ID y / Resume Y | Copy a thread ID or resume command. Review and run it in a work terminal. |
| Opts o / Preview p | On narrow screens open Opts for checkboxes. Preview shows scope. Apply commits changes. |

#### Top filters control the list

| Control or message | What it does |
| --- | --- |
| Main Threads / All Active (excl. empty) | Group subagents under parents or list nonempty records. |
| Empty / Preview empty cleanup | Initialization only. Preview checked entries or all matches if none are checked. Recent entries (24h), history and dependencies are protected. |
| Archived / Guardian Review / Side Chat | Archived conversations, automatic reviews and side discussions. |
| Missing file / Unindexed | For missing files, check directory access. For a file lacking an index, preview alignment. |
| Fork Ancestor / Other | Source records needed by forks, or other indexed records. |

#### Bottom actions determine what changes

| Control or message | What it does |
| --- | --- |
| Repair Subagent Index | Repair parent links and missing history without restarting agents. |
| Delete subagent sessions | Remove agents and verified reviews, keeping roots. For both agent tools, This tree uses the cursor’s tree. Uncheck for all trees in scope. |
| Delete selection | Use checked rows or the current row if none. Subagents includes descendants. Select forks separately. |

### F4 · Maintenance

Use `Tab` to focus a tool, `o` to preview it, `Space` to check steps and `p` to preview the batch. Press `Enter` after typing a history ID to preview. In Shared Config, select a field with `↑↓` or `j/k` and press `Enter` in the editor to preview changes.

In F3 and F4 maintenance previews, scroll with `PgUp/PgDn` even while entering a confirmation phrase. Press `r` outside text fields to retry. Tab to the confirmation button and press `Enter` to execute, or cancel with `Esc`.

Press **d** for [Storage](sessions-and-maintenance.en.md#storage-analysis), then **r** to scan all managed Homes. **Ctrl+K** stops the scan. Select an eligible log database and press **Enter** to preview. **Esc** returns to Tools.

Press `c` to switch between **Maintenance Tools** and **Shared Config**. The tools’ scope selector does not limit configuration sync.

| Shared Config | What it does |
| --- | --- |
| Categories / Refresh | Filter the fields and batch preview. When values exist, the table hides unset fields by default and puts conflicts first. Refresh reloads local files. |
| Show body / Hide body | Reveal a preset only when needed. Hide it before sharing the screen. |
| Source / Target / Preview Sync Field | For presets and key bindings, select a source and copy one field to a specific Home or all Homes. Review the preview before Apply Edit. |
| Direct Edit / Clear | Choose a target, enter a supported value or clear the field. Persistent requires verified model support for targets, with an explanation when support is unverified. Preview Edit, then Apply Edit. |
| Preview Sync / Confirm Sync | Batch sync spans all managed Homes. Resolve conflicting fields by selecting a source and previewing again. Unresolved conflicts are skipped. |
| Auto-sync on launch / Save Prefs | Save categories and the automatic switch separately from applying a preview. See [Home settings](homes-and-rotation.en.md). |

**Maintenance Tools**

| Control or message | What it does |
| --- | --- |
| Scope / Rescan r | Select all Homes or one and rescan directories. Check shared library scope. |
| Preview Focused o | Focus a task or use its Preview button. The step guide shows the scope and expected changes. Stopping idle daemons preserves conversations. |
| Merge and share sessions | Merge into the main Home and link directories. For one target select a sub-Home. |
| Align session indexes | Repair indexes, aliases, paths and Goals. Shared metadata may change. Full history adds subagent history to either operation above. |
| Default prune (4 types) | Delete reviews, side chats, archives and missing-file records. All Homes corresponds to `codex-s prune -e` after confirmation. Ignores row checks and workspace filters. Empty sessions and agents have separate actions. |
| Delete reviews only / Delete side chats only / Delete archives only / Remove missing-file entries | Clean one category across the selected scope. Check the Home scope before confirming. Archive deletion is permanent. |
| Vacuum DBs / Deduplicate Installs | Reclaim unused SQLite pages or hardlink matching static files. |
| Pagination Stats / Remove duplicate history | Inspect storage or prune verified cold copies, keeping the main Home and a complete source. |
| Restore Pagination / UUID | Select a target Home and paste the full ID copied with y on F3 to restore missing history from a complete copy. |
| Finalize Interrupted Deletions | Review pending deletions and finish index cleanup. Deleted files cannot be restored here. |
| Maintenance Task List / Preview Selected p | `[ ]` marks batch steps and `·` marks individual previews. Run checked steps in order (stop, merge, align, vacuum). Default prune is excluded. A failure stops later steps. Earlier changes remain. |
| Full subagent history | Adds time and storage costs to merge and alignment in either mode. |
| Last Run Summary / Environment | See recent results and detected editor integrations. |

### Blockers and results

| Control or message | What it does |
| --- | --- |
| Protected children | Return to F3 and choose Delete selection. To include children check Subagents (Opts on narrow screens) and preview again. Check attached reviews and shared parents if still blocked. |
| Dependent fork | Keep the parent if you need the fork. To remove both, select both and preview. |
| Busy client or daemon | Exit listed work terminals. For idle services preview and confirm Stop Daemons on F4, then retry. |
| Back / Re-preview / Apply | Back cancels the plan. Re-preview checks the same options. Go back to change scope. Type requested short IDs in order with spaces. |
| Cleanup complete / Skipped / Check results | Read the outcome. Skipped items remain. Check completed steps before retrying. Click Back or press Esc to close. |
