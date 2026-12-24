# Changelog

See the [documentation index](docs/README.md#版本说明--releases) for release notes.

## 1.3.0

[GitHub Release](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.3.0)

### 中文

- **自动续跑**　额度中断后，Auto 核对 Persistent 模式、模型、工作目录与权限，按中断回合防止重复启动。默认禁止降级，手动恢复等待输入。原生 Tab 队列和草稿保留在原窗口。
- **Goal**　已完成的目标保持完成。普通和 Persistent 模式都可以续跑之后提交的新任务。同秒或缺少证据时等待用户确认。
- **共享会话**　切换 Home 后，开启同步的受管恢复列表可显示同一共享库中其他账号创建的会话。自动同步默认开启，可用 `codex-a session-sync off` 恢复原生账号筛选。关闭同步不会分离已共享的文件。
- **同步状态**　短暂出现、未生成会话的通知不再长期累积为待同步项。仍有索引、名称、子线程关系或写锁的记录会保留。
- **看板和设置**　F1 显示休眠预计结束时间和模型初始预算。F2 支持指定轮换顺位、配置恢复策略，按实际时长显示额度窗口。F4 在写入 Persistent 设置前核验目标模型能力。

### English

- **Automatic recovery.** After a quota interruption, Auto checks Persistent mode, model, workspace and permissions. Windows coordinate to avoid continuing the same turn twice. Fallback is off by default. Manual resume waits for input. Tab messages and drafts stay in the original client.
- **Goals.** A completed Goal stays complete. Both ordinary and Persistent sessions can resume a later user task. If the timestamps fall in the same second or evidence is missing, Auto waits for input.
- **Shared sessions.** With sync enabled, the managed resume picker can list other accounts’ conversations in the same shared library after a Home switch. Sync is on by default. Run `codex-a session-sync off` to restore the native account filter. Files remain shared.
- **Sync status.** Transient notifications no longer leave permanent retries. Entries with index rows, names, child links or active writer locks are retained.
- **Dashboard and controls.** F1 shows estimated wake times and initial model budgets. F2 adds numbered rotation positions, recovery settings and quota windows by duration. F4 checks destination model support before writing Persistent settings.

## 1.2.1

[GitHub Release](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.2.1)

- Shared session indexes refresh at startup and before resume. Managed Homes receive verified archive and name changes.
- The dashboard adds quick guides, clearer quota controls, focused library actions and a grouped maintenance list.
- Long conversations reuse unchanged history and defer hidden terminal rendering.
- History repair supports the 0.177.4 and 0.179.0 checkpoint layouts. Shared deletion verifies native turn cache entries.
- Auto recognizes Gateway spending limits and offers CLI and daemon diagnostics with `codex-auto show --versions`.

## 1.1.0

[GitHub Release](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.1.0)

- **F2** separates group browsing from activation. Batch actions follow the displayed tab. Use `R` and `w` for a single Home.
- **F4** adds Shared Config, field comparisons, previewed edits, source selection for presets and key bindings, and opt-in automatic sync.
- **Auto** resumes interrupted work before the native Tab queue drains during a supported reconnect.
- **F1 and F3** improve launch-group visibility, tree navigation, selection and copy targets. Startup keys and narrow or monochrome layouts are more consistent.
- **Installer** compares editions and retains detected in-use runtime directories during upgrades. Full now depends on `tomlkit`.

## 1.0.0

[GitHub Release](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.0.0)

- Ships two coordinated distributions: the read-only `codexdeck` monitor (Linux, Python 3.10+) and the optional `codexdeck-management` package (Python 3.11+ and official Codex CLI).
- Organizes the TUI into four pages (`F1` Monitor, `F2` Homes & rotation, `F3` Session library, `F4` Maintenance) alongside standalone CLI commands (`codex-auto`, `codex-a`, `codex-sessions`, `codex-s`, `codex-clean`, `codex-r`).
- Keeps interactive Bash wrapping opt-in during installation without replacing the native `codex` binary.
