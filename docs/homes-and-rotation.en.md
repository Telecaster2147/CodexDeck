# Homes & Rotation

[Home](../README.en.md) · [Docs Portal](README.md) · [简体中文](homes-and-rotation.md) / **English**

[What a Home Is](#what-a-home-is) · [Share preferences](#share-preferences-across-homes) · [Creating & Logging Into Homes](#creating--logging-into-homes) · [New-Home Auto-Alignment](#new-home-auto-alignment) · [Removing or Archiving Sub-Homes](#removing-or-archiving-sub-homes) · [Project Trust Preflight](#project-trust-preflight) · [Quota Queries vs. Wake](#quota-queries-vs-wake) · [Rotation Groups & Sorting](#rotation-groups--sorting) · [Automatic Handoff, Goal Recovery & Subagents](#automatic-handoff-goal-recovery--subagents)

The Full edition of CodexDeck manages multiple isolated Codex directories as managed Homes. The dashboard and `codex-auto` manage Home configuration, quota checks, rotation groups, and automatic handoff; actual Codex sessions always run in their original work terminals, and opening or closing the dashboard never takes over or terminates existing clients.

## What a Home Is

- **Main Home**: `~/.codex`.
- **Sub-Homes**: `~/.multicodex/<name>`. Names are 1–48 characters, starting with an ASCII letter or digit and containing only letters, digits, `_`, or `-`.
- **What stays separate vs. shared**: Each Home keeps its own credentials, config, `state_*.sqlite` index, paged history DB, and skill caches; shared user skills belong in `~/.agents/skills/`. New sub-Homes inherit only allowlisted preferences with startup update and quota model-switch prompts disabled, and symlink `sessions` and `archived_sessions` to the main Home by default.

Launch Home resolution follows this precedence order:

1. Explicit `--auto-home <name>` on the command line
2. `CODEX_HOME` environment variable
3. Saved default Home
4. Main Home `~/.codex`

`codex-auto home-path` prints the resolved absolute path. Auto-rotation updates the saved default only after the target session opens successfully; already-open terminals keep their original Home and do not migrate when the default changes.

On **F2 Homes & Rotation**:

- **●** and bold highlighting mark every Home where F1 Monitor detects an active session process (including Homes outside the active group).
- The cursor row is the inspected target, not necessarily the default Home for future launches (shown separately in the details pane).

Use the tabs, … or `,` and `.` to browse cached data. The tab dot marks Auto’s selected group. **Activate** saves a selection. Environment overrides take precedence. Browsing never changes an existing session. F1 shows a session’s launch group only when its Auto frontend identifies it.

| F2 Shortcut | Action |
| --- | --- |
| `j` / `k` / `↑` / `↓` | Move selection |
| `R` / `w` / `o` | Check one Home, confirm a single wake, or toggle outside rows |
| `r` / `W` | `r` refresh quota only; `W` refresh quota and wake eligible Homes |
| `d` / `c` | `d` set default Home; `c` clear limit or error markers |
| `n` / `x` | `n` create sub-Home; `x` delete or archive sub-Home |
| `t` / `g` / `h` / `i` | `t` toggle rotation; `g` manage groups; `h` rotation log; `i` Auto config |

## Share preferences across Homes

Use **F4 → Shared Config** (`c`) or `codex-a config-sync`. Batch sync covers all managed Homes, even outside rotation groups. For one field, choose a single target or all Homes in [Shared Config](guide.en.md#f4--maintenance). Auto-sync is off by default. This action is independent of session sync and index alignment.

- Default categories are `ui` (theme, status line, terminal title and supported display preferences), `presets` (slots 0–9) and `keymap` (known TUI key bindings). Opt in to `model` and `agents` only if the target accounts support those settings.
- In Codex, use `/presets` then `n` to create a prompt or slash command. Each slot includes the input and its optional label. Check prompts for private data before sharing. Credential detection is best effort. The panel hides prompt bodies by default. Show body can reveal them. The CLI preview and sync baseline omit them. Login files, providers, MCP, trust, approval rules and storage paths are excluded.
- Batch sync fills missing fields when existing values agree. Later edits or deletions in any Home can propagate, including changes made to just one Home in the editor. Missing files do not count as field deletions. Resolve conflicts by choosing a source and previewing again. Check deletion sources carefully.
- Saving automatic preferences enables local checks on interactive Auto launch, managed Home creation, manual selection and automatic handoff. Running clients may need a restart to reload settings. No periodic network check runs. The configuration directory holds `config-sync.json`. The state directory holds `config-sync-baseline.json` with field hashes and directory identities.
- Each write checks the preview and replaces an independent file. A write failure triggers a rollback attempt. Avoid concurrent external edits. After interruption, preview again. [Command examples](cli-reference.en.md).

## Creating & Logging Into Homes

Press `n` on F2 to create a sub-Home, or run:

```bash
codex-a use
codex-auto --auto-home work login
codex-auto home-path
```

In `codex-a use`, press `n` and enter a name. Log in separately for each Home—never copy credentials across Homes or share login outputs publicly. Then use `g` on F2 (or `codex-a`) to add Homes to a rotation group, select the group, and enable automatic rotation.

Start sessions in your work terminal with `codex-auto resume` (or `codex resume` if the Bash wrapper is enabled). If `CODEX_HOME` is set in that shell, the explicit override wins and auto-rotation stays inactive for that launch.

## New-Home Auto-Alignment

Auto-alignment on new Home creation is **off** by default. Toggle it in either place:

- Press `i` on F2 to open **Auto config** and toggle the switch.
- Run `codex-a` (or `codex-auto -ac`) and choose item `7`.

Both write `CODEX_AUTO_ALIGN_NEW_HOME` (`"1"` or `"0"`) in Auto's `settings.json` (inspect with `codex-auto show`). Changes affect only Homes created afterward.

- **When off**: New sub-Homes symlink `sessions` and `archived_sessions` to `~/.codex`. To align indexes later, preview **Align** in F4 or run:

```bash
codex-s --codex-home "$HOME/.multicodex/work" align
codex-s --codex-home "$HOME/.multicodex/work" align -e
```

- **When on**: Initializes independent session and Goal DBs in a staging directory, reading only peer Homes that share the same session directories to verify active/archived indexes, names, and subagent relations. Rollouts missing usable indexes are temporarily copied for the native server to index (which can require extra disk space). Does not copy credentials, legacy account bindings, or full paged history, does not rewrite shared rollouts, and does not close open windows; you still log in separately.
- Only records readable at creation time are aligned; later sessions in the main Home require subsequent sync or resume checks. If an index conflict, manifest drift, or verification failure occurs, creation aborts cleanly without altering your existing default Home or groups.

## Removing or Archiving Sub-Homes

The main Home (`~/.codex`) cannot be removed. Press `x` on F2 (or `d` inside `codex-a use`), choose a removal mode, review the inventory, affected groups, and default status, then type the exact Home name to confirm (cancelling leaves everything untouched).

| Mode | CLI choice | Behavior & safeguards |
| --- | --- | --- |
| Permanent delete | `1` | Permanently removes credentials, config, images, skills, caches, and local DBs inside the sub-Home; unlinks shared `sessions` / `archived_sessions` without deleting shared rollouts. Checks running processes, standalone rollouts, paged history, and Goals (protecting to main Home via `preserve-home` when needed), and aborts on history conflicts, pending deletion recovery records, migration backups, or uncertain DBs. Irreversible; if interrupted mid-way, re-inspect the inventory. |
| Archive | `2` | Moves the Home directory on the same filesystem to private `~/.multicodex/.retired/<name>/home`. Stops if an archive with that name already exists. Retains credentials (keep private) and does not free disk space; shared rollouts remain in the original location, so verify symlinks and path references before restoring. |

Removing the active group or its last member clears the group selection, reverting quota totals to all managed Homes. Passing an invalid group explicitly still raises an error.

## Project Trust Preflight

By default, auto-rotation only carries over existing project trust decisions from the source Home.

Setting `"CODEX_AUTO_TRUST_CWD": "1"` in Auto's `settings.json` enables preflight trust checks before switching Homes and before the native UI checks project permissions: if the target Home lacks an exact trust entry for that directory (even if a parent Git root entry exists), Auto marks that directory `trusted` so project-level configuration can apply on first open.

- **Safeguards**: Explicitly denied directories (and their subdirectories), filesystem root `/`, and unverifiable configs retain native handling. Because trust propagates across Homes, verify your trust scope before enabling.
- **Temporary bypass**: Override per command without erasing saved trust entries:

```bash
CODEX_AUTO_TRUST_CWD=0 codex resume
```

## Quota Queries vs. Wake

Codex's 5-hour rolling quota window starts counting down only when the first message is sent. **Wake** sends a lightweight `hi` message to eligible reset sub-Homes ahead of time so their 5h window is already active when rotation needs them. Pressing `W` on F2 always opens a confirmation dialog before queuing any message (`r` only refreshes readings).

F2 totals and batch actions use the displayed tab. All Homes counts each managed directory once, even for overlapping groups.

- **Totals**: The `5h` total sums available Homes only; the weekly total includes all valid readings in scope. Combined percentages can exceed `100%`, and multiple Homes logged into the same account share upstream quota. Timeouts or missing readings do not equal zero.
- **Display**: F2 highlights Homes outside the selected rotation group in yellow. Unavailable statuses and low quotas stay red. Stale readings stay gray. Valid 5h and weekly reset times are shown when available and omitted when missing or expired.

- F2 shows each Home’s **account plan**, such as Free, Plus or Pro. Look for the Plan column, an inline label when space permits, or the Home details on narrow screens. `codex-a list`, `codex-a show` and `codex-a quota` show plan information too. No extra request is needed. After upgrading, press `r` to check the current list or `R` to check one Home. Missing plans appear as `—` in F2 details and are omitted from the CLI. Unrecognized plans appear as Unknown. Stale readings are marked. Actual quota and status determine rotation and wake eligibility. The plan cannot tell you how much quota remains.

| Goal | Action | Network probe? | Sends messages? |
| --- | --- | --- | --- |
| Read cached values | Default F2 view / `codex-a list` | No | No |
| Refresh selected row only | **Refresh R** in F2 details (below list on narrow screens) | Yes | No (does not overwrite batch time/count) |
| Batch refresh | `r` on F2 | Yes (up to 3 concurrent) | No |
| Refresh & wake | `W` on F2 / `codex-a quota` | Yes | **May send `hi` to eligible Homes** |

Normal monitoring, launch rechecks, and exhausted-group rechecks never send `hi`. `W` on F2 and `codex-a quota` queue eligible Homes in the background after the batch refresh to send a real `hi` message and start a new 5h window, which can consume quota.

### Wake verification & deduplication

- Passing an estimated reset time moves a Home to **Due check** rather than marking it ready. Launch rotation uses known available Homes first and rechecks due markers in the background; if none are ready, it rechecks group members (without `hi`) before stopping.
- Confirmed query count reflects quota reads, not successful wakes. Check Auto logs for wake confirmations and post-queue skip reasons.

<details>
<summary>Internal deduplication &amp; pre-send check thresholds (60s / 10s)</summary>

- A new full 5h window on the same account is recognized only when 5h usage is `0` and the reset time advances by at least 60 seconds (queued candidates allow up to 10 seconds of natural clock drift while waiting, without relaxing initial detection or already-woken deduplication).
- Before sending, Auto skips the wake if account identity, quota markers, or usage changed, if an active client is running in that Home, or if a wake confirmation is still pending. Post-send verification by the native server determines final wake status.

</details>

## Rotation Groups & Sorting

Press `g` on F2 and click **Edit**, or enter item `3` in `codex-a` (`-ac`), to edit members and sort the current draft by cached local quota:

The F2 group picker shows cached available-Home counts, 5h and weekly totals, with the selected group's members and auto-join setting. The editor also shows cached plans and quota for individual Homes.

To move one Home in F2, select it, choose **Move to**, and enter the desired position. Enter `1` for the first slot. With no selection, F2 uses the highlighted row. Selecting multiple Homes disables this action. You can undo the move before saving.

| Sort action | Metric | Order |
| --- | --- | --- |
| `w+` / `w-` | Weekly remaining % | Ascending / Descending |
| `h+` / `h-` | 5h remaining % | Ascending / Descending |
| `r+` / `r-` | Weekly reset time | Soonest first / Furthest first |

- Sorting modifies only the draft until saved. On F2, click Undo or press `Esc` to cancel; in CLI, use `u` to undo, `Enter` to save, or `q` to cancel.
- Ties preserve relative order; `0%` is a valid reading; missing, stale, or invalid-version entries always sort last.
- Sorting never queries quota, sends messages, or removes unavailable Homes, and subsequent refreshes do not reorder saved groups.

## Automatic Handoff, Goal Recovery & Subagents

When rotation is enabled, Auto watches its connection to the active interactive session for genuine main-thread quota errors, distinguishing them from subagent errors, capacity busy responses, and normal exits. Concurrent windows never steal from one another.

```bash
codex-auto --watch
codex-auto show
```

### Live rotation

Press `d` in **F2** to set a default Home or `g` to edit and save the order. With automatic rotation enabled, each window reads these settings **when its own main conversation hits a quota limit**. Saving never interrupts work. You can close the dashboard. There is no separate switch.

Suppose the launch group is ordered A → B → C → D and the window is using A.

| Action | At the next quota interruption |
| --- | --- |
| Set C as the default | When A runs out, Auto tries C first. If C is unavailable or cannot resume the thread, the search starts at B, the successor of A. |
| The window is now on C and C is still the default | When C runs out, Auto tries D. |
| Save A → D → C → B while C is running | If C is still the default, B is next. Unsaved edits have no effect. |

- Each window stays with its launch group. Browsing or activating another group does not reassign it. A default outside the group is ignored. If the current Home was removed, an eligible in-group default still takes priority and the ordered search starts at the head. Rotation stops if the launch group name is missing.
- Each window reads the preference independently. Other windows using a Home do not change its priority. Without an explicitly saved default, Auto follows the group order.
- If the preferred target changes during preparation, Auto rechecks it before handoff. Repeated changes pause rotation for manual recovery. Once native handoff begins, further edits apply next time. Auto only considers updating the default after the original thread opens. A fallback preserves a different saved preference, and settings saved during handoff take precedence.
- Retries and quota rechecks are bounded per interruption. After model output or tool progress on the new connection, a later interruption can use Homes whose quota has recovered. Open and turn-start acknowledgements alone do not reset the retry limit.

Windows opened before an upgrade keep their existing Auto logic. Launch or resume with the updated Auto when convenient. Explicit `--auto-home` and `CODEX_HOME` launches still bypass rotation.

### Target preparation & fallback

1. Auto uses the priority described above and rechecks group quota once if no candidate is ready.
2. For each candidate target, Auto checks project trust, thread readability, on-demand index alignment if missing, single-thread subagent index repair (acquiring only the target thread lock so unrelated Homes and daemons stay running; full alignment still requires idle check), paged history, Goal state, and a compatible model.
3. Explicit `--model`/`-m`/`-p`/`-c` flags take priority over historical model fallback.
4. If a candidate cannot resume the thread, Auto skips to the next member. If the global maintenance write lock remains busy after a short wait, Auto pauses rotation and prints `codex resume <thread_id>`.

### Persistent and long-running work

Persistent selects a reasoning mode. A Goal stores the objective. You can use both together. On manual resume, Auto tries to restore a compatible model and reasoning effort and waits for your input. Explicit launch options take precedence.

- **F1** shows observed mode, Goal or daemon recovery, and an estimated wake time for timed sleep. The full edition also shows recovery receipts for five minutes. Catalog budgets describe initial time or cost units. They cannot tell you how much quota remains.
- **F2 Auto settings** and option 9 in `codex-a` control recovery. Persistent continuation, original model preference and child handoff review default to on. Fallback to a non-Persistent effort defaults to off. Inspect these settings with `codex-auto show`.
- **F4** checks the main and default child models against each destination Home's local catalog. Persistent edits and sync stop if support cannot be verified, including missing catalogs and custom providers or catalogs.
- **Quota windows** follow their reported duration. A weekly-only account has no applicable five-hour window. Unknown and inapplicable windows are distinct. Wake requires a verified five-hour window.

Before continuing an ordinary or Persistent turn or reactivating a Goal, Auto checks the thread, working directory and known permissions. These include the approval policy, reviewer, sandbox and permission profile. Auto will not continue automatically if the target omits a known field, reports a conflict or changes permissions during preparation. Older protocols may omit source fields, which cannot be compared. Persistent also checks the model and reasoning effort. If no compatible Home is available, review the session manually.

Codex CLI 0.177.4 can report a null profile at startup and `:workspace` on resume. Auto accepts this difference only on ordinary reconnects in the original window with the same default workspace sandbox, `on-request` policy and `user` reviewer. Extra writable roots, network access or a different approval setting prevent this exception.

An unresolved MCP call, pending approval, input request or unconfirmed permission change pauses automatic rotation. Check the outcome in the original window before continuing to avoid submitting an action twice. After you switch between open main threads, background receipts update only their own thread.

Windows sharing an Auto state directory claim each interrupted thread and turn once. The destination must be idle with the same latest turn. Native recovery and user interruption prevent another start. Check the thread before retrying if a receipt is missing.

If a model lookup times out or the connection fails, Auto can try the original model and Persistent effort using the destination Home’s own native catalog from the last 24 hours. Custom providers and custom catalogs do not qualify. A negative response takes precedence. Cached support alone cannot start a turn. Auto still verifies the settings reported by the resumed session.

If the lookup remains inconclusive, Auto tries other eligible Homes first. It then rechecks the deferred catalogs once in the latest saved order. It never repeats an actual resume attempt for this reason. If verification still fails, check your connection and model before resuming manually.

Auto resumes an eligible Goal first. Completed Goals stay complete. If you start a new task in the same conversation, both ordinary and Persistent modes can continue that later task after a quota interruption. Auto checks the Goal records in both Homes, user input in the latest turn and when that turn started. Timestamps have one-second resolution. If completion and the next turn fall in the same second, or evidence is missing, check the thread and continue manually.

### Tab queue during automatic reconnection

When the same native TUI reconnects during rotation (tested with Codex CLI 0.177.4, 0.179.0 and 0.180.0), Auto first resumes an eligible Goal or sends `continue` for a confirmed interrupted task. Tab messages remain in the native queue until the resumed turn ends. The TUI then processes them in order. A draft stays in the composer. If recovery fails or times out, check the conversation before retrying. Keep the window open to retain its local inputs.

Closing the CLI and launching `codex resume` starts a new client. Auto does not save or replay keyboard input across processes.

### Goal recovery after quota limit

Standard `usageLimited` handoffs follow normal Goal recovery. If the native server marks the Goal `paused` on quota interruption, Auto reactivates it during rotation only when evidence confirms the pause came from that interruption on the matching turn and thread; manual pauses, clears, interrupts, or normal manual `resume` launches never reactivate paused Goals.

<details>
<summary>Exact conditions for reactivating a <code>paused</code> Goal (5s window)</summary>

All of the following must hold simultaneously:

- The source window observed an active Goal in the interrupted turn;
- The pause occurred within 5 seconds of the quota failure;
- Source and target Homes have matching Goal identity and timestamps;
- The target thread is idle and its latest turn is still the interrupted turn.

</details>

### Subagent handoff

- **Concrete items only**: Normal continuation relies on Goal recovery or `continue`; no generic reminder is appended when nothing is pending. Legacy open edges, in-progress turns, or empty completion timestamps never trigger alerts, and handoff never bulk-rewrites history.
- **Pre-close check**: Before closing the old frontend connection, Auto queries loaded threads on the original server to inspect active subagents without shutting down shared daemons.
- **Verify on disk**: Auto logs record candidate, loaded, silent, and alert counts per main session. A handoff prompt does not mean old subagents were restarted; the resumed model should inspect workspace outputs and only recover stopped subagents whose work remains unfinished.

<details>
<summary>Late-failure tracking &amp; pre-close verification details (15s / 5min windows)</summary>

- **Original-server verification**: Auto verifies main-thread ownership, unique parent edges, shared files, and latest turn state (disk state alone never proves a subagent is alive). Only confirmed active subagents without pending user waits are interrupted and rechecked.
- **Late-failure tracking**: Handoff checks quota failures from the last 15 seconds and monitors locally for late subagent quota failures for up to 5 minutes while the resumed main turn remains active and un-interrupted, deduplicating by `(child_thread, turn)` and stopping if a new main turn starts or lineage/files diverge.

</details>
