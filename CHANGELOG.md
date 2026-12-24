# Changelog

See the [documentation index](docs/README.md#版本说明--releases) for release notes.

## 1.3.0

[GitHub Release](https://github.com/Telecaster2147/CodexDeck/releases/tag/v1.3.0)

### 新增

- Auto 支持在额度耗尽、自动切换 Home 后续跑 Persistent 任务。
- F1 显示当前推理模式、预计唤醒时间和模型初始预算。完整版可查看最近五分钟的恢复结果。
- F2 新增恢复策略设置，可控制自动续跑、模型保留、降级和子代理交接。
- F2 轮换组支持直接指定单个 Home 的顺位，保存前可撤销。

### 改进

- 自动续跑前核对最新回合、模型、工作目录和权限。多个窗口按中断回合去重。
- F4 在写入或同步 Persistent 设置前，分别检查主模型和默认子代理模型是否支持。
- 完整版安装向导、F2 和命令行增加共享会话跨账号可见范围提示。

### 修复

- 修复手动切换 Home 后，受管恢复列表仍隐藏上一个账号新建的共享会话的问题。
- 修复已完成的 Goal 阻止同一会话后续新任务在额度中断后续跑的问题。
- 修复短暂通知导致待同步数量长期不归零的问题。保留仍有索引、名称、父子关系或写锁的重试记录。
- 修复只有周额度的账号被误判为 5 小时额度已满，进而被错误列为可唤醒的问题。

### Added

- Auto can resume Persistent tasks after a quota limit triggers a Home switch.
- F1 shows the reasoning mode, estimated wake time and initial model budget. Full also shows recovery results from the last five minutes.
- F2 adds controls for automatic recovery, model retention, fallback and subagent handoff.
- F2 lets you move a Home directly to a numbered position in its rotation group and undo the move before saving.

### Changed

- Auto checks the latest turn, model, workspace and permissions before continuing. Windows coordinate to prevent duplicate recovery of the same turn.
- F4 checks Persistent support for both the main and default subagent models before applying or syncing settings.
- The Full installer, F2 and CLI explain when sessions are visible across accounts.

### Fixed

- After a manual Home switch, the managed resume picker could hide shared conversations just created under another account.
- A completed Goal could block recovery of a later task in the same conversation after a quota interruption.
- Transient notifications could leave permanent sync retries. Entries with index rows, names, parent or child links, or active writer locks are retained.
- Weekly-only accounts could appear to have a full five-hour window and incorrectly qualify for a wake request.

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
