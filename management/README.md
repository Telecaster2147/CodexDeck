# CodexDeck Management

[简体中文](#简体中文) · [English](#english)

## 简体中文

`codexdeck-management` 是 CodexDeck 的可选管理包，为监控面板补充多 Home 管理、额度轮换、共享会话库和维护操作，同时提供独立命令行工具。

### 运行要求

- Linux 环境与 Python 3.11+
- 同版本的 `codexdeck` 基础包（`1.3.0rc3`）
- 官方 Codex CLI（用于登录、额度查询与会话启动）

在 F4 按 `c` 进入「共享配置」，对照各 Home 的设置、编辑支持的字段或复制预设。配置同步使用管理包依赖 `tomlkit` 保留目标文件的注释。默认仅预览，自动同步需手动开启。

### 安装的命令

使用完整版安装或在同一虚拟环境中安装本包后，会注册以下命令：

- `codex-auto`：按默认 Home 和轮换组启动或恢复 Codex 会话
- `codex-a`：进入 Home 与轮换配置菜单（支持 `list`、`show`、`quota`、`config-sync`）
- `codex-sessions` / `codex-s`：列出、对齐、同步和清理多 Home 会话库
- `codex-clean`：预览并停止已确认空闲的受管 Codex 后台服务
- `codex-r`：直接调用原生 Codex CLI

交互式 Bash 对 `codex` 的接管在安装时单独询问，不会安装名为 `codex` 的替代程序。

`codexdeck auto`、`codexdeck sessions`、`codexdeck clean` 分别等价于 `codex-auto`、`codex-s`、`codex-clean`。

### 使用说明

运行 `codexdeck` 即可打开包含 F1–F4 的完整面板；工作会话仍由你在目标终端自行启动，开关面板不会关闭已有终端或接管外部客户端。

管理操作涉及当前用户的配置、唤醒状态或共享会话库。`codexdeck sessions sync` 和 `codexdeck auto dedup-installs` 默认预览，也接受 `--dry-run`。核对预览后加 `-e` 或 `--execute` 执行。

---

## English

`codexdeck-management` is the optional management package for CodexDeck. It adds multi-Home management, quota-aware rotation, shared session library tools, and maintenance workflows to the dashboard, along with standalone CLI commands.

### Requirements

- Linux with Python 3.11+
- The matching version of `codexdeck` (`1.3.0rc3`)
- The official Codex CLI (for login, quota checks, and launching sessions)

Open **F4 → Shared Config** with `c` to compare settings, edit supported fields or copy presets. Automatic sync is off by default. Full installs use `tomlkit` to preserve TOML comments.

### Installed Commands

Installing the full profile or installing this package into the same virtual environment registers:

- `codex-auto`: Launch or resume Codex sessions using your default Home and rotation group
- `codex-a`: Open the Home and rotation menu (or run subcommands such as `list`, `show`, `quota` and `config-sync`)
- `codex-sessions` / `codex-s`: List, align, sync, and prune multi-Home session libraries
- `codex-clean`: Preview and stop confirmed idle managed Codex daemons
- `codex-r`: Invoke the native Codex CLI directly

Interactive Bash wrapping for `codex` is configured separately during installation; this package never installs a binary named `codex`.

`codexdeck auto`, `codexdeck sessions`, and `codexdeck clean` are equivalent to `codex-auto`, `codex-s`, and `codex-clean` respectively.

### Usage Notes

Run `codexdeck` to open the full F1–F4 dashboard. You still launch work sessions manually in your terminal; opening or closing the dashboard does not terminate existing terminals or take over running clients.

Management commands work with your current configuration, wake state, and shared session stores. `codexdeck sessions sync` and `codexdeck auto dedup-installs` preview by default and accept `--dry-run`. Review the preview, then pass `-e` or `--execute` to apply.
