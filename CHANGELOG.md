# Changelog

See the [documentation index](docs/README.md#版本说明--releases) for release notes.

## 1.3.0rc3

**本地预发布 · Unreleased preview**

- 修复手动切换 Home 后，已同步的会话仍被原生恢复列表的账号筛选隐藏的问题。保留原始账号标识、搜索条件和分页游标。
- The managed resume picker now shows verified shared conversations across accounts. It preserves creator metadata, search filters and pagination cursors.

## 1.3.0rc2

**本地预发布 · Unreleased preview**

- 已完成的 Goal 不再阻止后续用户任务在额度中断后续跑。普通和 Persistent 模式均检查回合、时间、用户输入和两端 Goal 状态。
- F2 支持直接指定组内 Home 的轮换顺位，保存前可以撤销。
- Completed Goals no longer block recovery of later user turns after a quota interruption. Ordinary and Persistent recovery verify the turn, timing, user input and Goal state in both Homes.
- F2 lets you move a Home directly to a numbered position and undo before saving.

## 1.3.0rc1

**本地预发布 · Unreleased preview**

- 自动轮换核验 Persistent 模式、工作目录及权限，按中断回合防止重复续跑。手动恢复等待用户输入。
- F1 显示休眠与模型预算，F2 提供恢复策略和实际额度窗口，F4 核对目标模型能力。
- Auto verifies Persistent mode, workspace and permissions before continuing once per interrupted turn. Manual resume waits for input.
- F1 shows sleep and catalog budgets. F2 adds recovery controls and quota windows. F4 checks destination model support.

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
