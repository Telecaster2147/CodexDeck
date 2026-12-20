# 安装与入门

[首页](../README.md) · [文档目录](README.md) · **简体中文** / [English](getting-started.en.md)

## 运行要求

请在运行 Codex 的同一台 Linux 主机上使用同一个用户安装 CodexDeck。WSL 用户在对应的发行版内运行，SSH 用户在远端主机安装。

| 版本 | 系统与 Python | 外部命令依赖 | 包含内容 |
| --- | --- | --- | --- |
| 监控版（`monitor`） | Linux，Python 3.10+ | 必需 `ps`；建议安装 `ss` 以采集套接字状态 | `codexdeck`（F1 只读监控、诊断与导出） |
| 完整版（`full`） | Linux，Python 3.11+ | 必需 `ps` 和官方 `codex` CLI；建议安装 `ss` | 监控版全部功能，加上 F2–F4 管理页与 `codexdeck auto`、`codexdeck sessions`、`codexdeck clean` 及原有入口 |

查看当前用户已有进程与数据目录需要读取 `/proc` 和对应 Codex 目录的权限；缺少 `ss` 时仅会减少网络连接细节，不影响监控进程运行。

## 3 分钟快速上手

如果你已经装好官方 `codex` CLI 并登录了主账号（`~/.codex`），可以按以下四步在 3 分钟内跑通「多窗口监控 + 多账号额度自动轮换」：

1. **安装完整版**：运行安装脚本安装 `full` 版（是否接管日常 `codex` 命令按需选择；保留原生命令时用 `codexdeck auto` 启动自动轮换）。
2. **打开看板**：在新终端运行 `codexdeck`，`F1` 页会只读展示当前各工作区的 Codex 会话状态与命令输出。
3. **添加并启用轮换组**。在 F2 按 `n` 新建 Home（如 `work`），在另一终端运行 `codexdeck auto --auto-home work login`。回到 F2 按 `g` 建组，加入两个 Home 并保存。点组名，再点「启用本组」。确认默认 Home 在组内，仅在自动轮换关闭时按 `t`。
4. **启动工作会话**。回到项目目录运行 `codexdeck auto`，或运行 `codexdeck auto resume` 恢复会话。当前 Home 的 5 小时额度耗尽时，会自动切换到组内下一个可用 Home 并续接原对话。

```bash
curl -fsSL https://raw.githubusercontent.com/Telecaster2147/CodexDeck/main/install.sh -o install.sh
sh install.sh --yes --profile full --wrap-codex no
codexdeck
codexdeck auto --auto-home work login
codexdeck auto
```

## 使用 Release 安装器（推荐）

`install.sh` 会创建一个只由当前用户拥有的隔离虚拟环境，校验每个 wheel 的 SHA-256 摘要，并把命令链接到 `~/.local/bin`。它不会修改系统 Python 或替换原生 `codex` 二进制文件。

### 交互式安装

```bash
curl -fsSL https://raw.githubusercontent.com/Telecaster2147/CodexDeck/main/install.sh -o install.sh
sh install.sh
```

向导支持简体中文和英文。用方向键或数字选择，按 Enter 确认、Esc 返回、Q 取消。窄屏使用单行数字菜单。设置 `NO_COLOR`、`TERM=dumb` 或传入 `--no-color` 可关闭彩色样式。

1. 选择语言并查看环境检测结果。
2. 对照监控版与完整版的功能。首次交互安装检测到 Python 3.11+ 时默认选中推荐的完整版。Bash 接管单独选择，首次安装默认保留原生命令。
3. 检查变更清单，然后明确选择继续。最终确认页直接按 Enter 会取消。
4. 执行页展示当前步骤与耗时。完成页提供后续命令，也可直接打开看板。

### 非交互或指定版本安装

使用 `--yes` 跳过向导和确认。只传入 `--profile` 或 `--wrap-codex` 会跳过对应的选择，交互模式仍会要求确认变更。输入或输出未连接终端，或在 CI 中运行时，脚本自动使用非交互模式。首次非交互安装默认使用 `monitor`，升级沿用原版本类型和 Bash 接管选择，可用 `--profile` 和 `--wrap-codex` 覆盖。

```bash
sh install.sh --yes --profile full --wrap-codex no
```

若需要安装特定版本、从本地已下载的 wheel 安装或离线安装，可结合以下参数：

```bash
sh install.sh --yes --profile full --wrap-codex no \
  --wheel dist/codexdeck-1.3.0rc1-py3-none-any.whl \
  --management-wheel dist/codexdeck_management-1.3.0rc1-py3-none-any.whl
```

常用安装选项与环境变量

| 选项 / 环境变量 | 说明 |
| --- | --- |
| `--version VERSION` / `CODEXDECK_VERSION` | 指定从 GitHub Release 拉取的版本号（不加时默认读取 latest） |
| `--checksum` / `--management-checksum` | 指定监控包或管理包的 `.sha256` 校验文件（默认读取同路径或同目录下同名 `.sha256`） |
| `--no-index --wheelhouse PATH` | 完全离线安装，从本地目录解析依赖 wheel |
| `--install-root PATH` / `CODEXDECK_INSTALL_ROOT` | 自定义隔离运行环境与版本目录（默认 `~/.local/share/codexdeck`） |
| `--bin-dir PATH` / `CODEXDECK_BIN_DIR` | 自定义用户命令链接目录（默认 `~/.local/bin`） |
| `--lang en` / `--lang zh` | 指定向导语言并跳过语言选择 |
| `--yes` | 在终端内也以非交互方式执行 |
| `--no-color` | 关闭彩色输出 |
| `--verbose` | 同时在终端显示 pip 输出 |

安装过程默认将 pip 的详细输出写入安装目录中的私有 `install-*.log`。脚本在完成或失败时显示日志位置。

## 从源码安装（uv）

在包含基础包与 `management/` 子目录的源码根目录，可以用 [uv](https://docs.astral.sh/uv/) 创建虚拟环境直接运行（若只需要只读监控，去掉第二行中的 `-e ./management`）：

```bash
uv venv --python 3.11 .venv-deck
uv pip install --python .venv-deck/bin/python -e . -e ./management
source .venv-deck/bin/activate
codexdeck --version
codexdeck
```

在其他终端运行这些命令时，也需要先激活同一虚拟环境或直接调用其中的可执行文件路径。虚拟环境只隔离 Python 依赖，启动后的看板和管理命令仍会读取当前用户的真实 Home、XDG 目录与会话数据。

## 可选的 Bash 接管（`--wrap-codex`）

在完整版中选择 `--wrap-codex yes` 时，安装器会在 `~/.bashrc` 中写入一段受 `# >>> CodexDeck managed wrapper >>>` 标记包裹的 `codex` 函数：

- **只对交互式 Bash 生效**：非交互脚本、子进程调用以及 `codex-r` 仍直接执行原生 `codex`。
- **不覆盖用户现有配置**：如果检测到 `~/.bashrc` 或环境中已经存在用户自定义的 `codex` 别名或函数，安装器会直接中止并提示人工核对。
- **行为等价于显式调用 `codex-auto`**：支持将 `codex resume --shared` 转为 `codex-auto resume --all`，并在轮换开启时提供额度耗尽后的自动续接能力。

如果选择 `--wrap-codex no`，F1–F4 面板与全部 CLI 工具依然可用，在需要轮换启动时显式运行 `codex-auto` 即可。启用或停用接管后，需要新开一个交互式 Bash 终端才会生效。

## 升级

1. **先结束手头的任务**。升级时，安装器会保留检测到仍有进程使用的旧版本目录。旧窗口继续使用原版本，重新启动看板和工作会话后再验证新版。离线安装完整版请为目标 Python 准备包括 `tomlkit` 在内的依赖 wheel。
2. **不要混装不同版本的包**：完整版要求 `codexdeck` 与 `codexdeck-management` 版本完全一致，不要将不同版本的基础包与管理包装在同一个环境中。
3. **运行新版安装器**：若通过 `install.sh` 装在 `~/.local/share/codexdeck`，直接运行新版 `install.sh` 即可（非交互模式会沿用原有部署并完成新版本校验后切换 `current` 指针）。若使用源码虚拟环境，建议新建干净虚拟环境重新安装。
4. **注意目录与快捷键约定**：
   - 显示偏好保存在 `~/.config/codexdeck/preferences.json`，管理配置与状态默认遵循 XDG 目录；若你原本设置了 `CODEX_AUTO_DIR` 或已存在 `~/bin/.codex-auto`，既有数据布局仍会继续兼容（见 [CLI 参考](cli-reference.md)）。
   - 完整版 4 页看板中，跳到下一条待处理会话的主快捷键为 `!`（`]` 在独立监控模式下兼容该跳转，在完整面板中用于向右切页）。

## 卸载与降级

请使用与安装时一致的 `--install-root`、`--bin-dir`（或对应的环境变量）运行仓库中的 `uninstall.sh`。在终端中，卸载向导会在变更前列出计划并要求确认。默认计划为完整卸载，也可传入下表的参数指定操作。加 `--yes` 可直接执行指定操作。降级到监控版时，pip 输出会保存到安装目录中的私有 `uninstall-*.log`，可加 `--verbose` 同时在终端显示。

```bash
sh uninstall.sh --disable-wrapper
sh uninstall.sh --remove-management
sh uninstall.sh
```

各模式说明：

| 命令 | 效果 | 保留的内容 |
| --- | --- | --- |
| `sh uninstall.sh --disable-wrapper` | 仅移除 `~/.bashrc` 中的受管 `codex` 函数并关闭接管标记 | 保留全部完整版面板与 CLI 命令 |
| `sh uninstall.sh --remove-management` | 使用已缓存的监控包 wheel 降级为纯监控版，移除管理命令与接管片段 | 保留 `codexdeck` 及原有 Home、配置与历史 |
| `sh uninstall.sh` | 移除安装器创建的所有命令链接、隔离运行环境与接管片段 | 保留原生 `codex`、Home 目录（`~/.codex`、`~/.multicodex`）、凭据和历史会话 |
| `sh uninstall.sh --purge-config` | 在完整卸载的同时删除 `~/.config/codexdeck/preferences.json` | 仍保留 Auto 设置、轮换组、额度缓存及共享清单等其他文件 |

如果是通过 `uv` 创建的源码虚拟环境，先运行 `deactivate`，再删除对应的 `.venv-deck` 目录即可。

## 安装后检查

安装或升级完成后，在新打开的终端中运行以下命令确认入口解析与数据源权限正常：

```bash
type -a codexdeck
type -a codex codex-auto codex-s
codexdeck --version
codexdeck doctor
```

- 如果安装的是完整版但打开 `codexdeck` 后只有 F1 页面，请先对照 `type -a codexdeck` 输出的第一个路径，检查是否仍命中旧的源码虚拟环境或个人 `~/bin` 入口，以及两个包的版本是否一致。
- 接下来可以继续阅读[使用指南](guide.md)了解 F1 运行页操作，或查看[Home 与轮换](homes-and-rotation.md)配置多账号轮换。
