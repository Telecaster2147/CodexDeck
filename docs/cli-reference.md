# CLI、退出码与目录参考

[首页](../README.md) · [文档目录](README.md) · **简体中文** / [English](cli-reference.en.md)

[命令总览](#命令总览) · [逐命令参数参考](#逐命令参数参考) · [预览与执行语义](#预览与执行语义) · [退出码](#退出码) · [XDG 目录与升级兼容](#xdg-目录与升级兼容) · [环境变量](#环境变量) · [日志、任务摘要与备份保留](#日志任务摘要与备份保留)

## 命令总览

| 命令 | 所属包 | 职责 |
| --- | --- | --- |
| `codexdeck` | 基础包（3.10+） | 运行监控 TUI（装有同版管理包时自动加载 F2–F4），以及只读脚本子命令 `monitor` / `doctor` / `export` |
| `codexdeck auto` / `codex-auto` | 管理包（3.11+） | 按 Home 轮换启动原生 Codex、查询与唤醒额度、查看事件日志与去重安装包 |
| `codex-a` | 管理包（3.11+） | 无参数时打开 `codex-auto -ac` 配置菜单；传入参数时等价于 `codex-auto` |
| `codexdeck sessions` / `codex-s` / `codex-sessions` | 管理包（3.11+） | 多 Home 会话索引查看、目录同步与对齐、分类清理、分页历史与数据库压缩 |
| `codexdeck clean` / `codex-clean` | 管理包（3.11+） | 安全预览并停止确认空闲的受管 Codex daemon |
| `codex-r` | 管理包（3.11+） | 绕过 Bash 接管函数，直接执行解析到的原生 `codex` 可执行文件 |

使用 `codexdeck auto`、`codexdeck sessions` 或 `codexdeck clean` 需要安装完整版。旧命令及其参数仍可使用。

## 逐命令参数参考

### `codexdeck`

```bash
codexdeck
codexdeck monitor --once --format json
codexdeck monitor --watch --format ndjson
codexdeck doctor --format json
codexdeck export --session SESSION_ID
```

- `codexdeck`（无子命令）：TTY 下进入交互界面；支持 `--version`。
- `codexdeck monitor`：
  - 过滤参数（可重复）：`--pid PID`、`--codex-home PATH`（仅限制监控范围，不影响管理页作用域）。
  - 采样模式（互斥）：`--once`（单次采样后退出）、`--watch`（持续输出，必须配合 `--format ndjson`）。
  - 输出格式：`--format {text,json,ndjson}`（默认 `text`）、`--json`（`--format json` 别名）、`--no-color`。
  - 视图与阈值：`--flat`（TUI 默认扁平视图）、`--all`（包含已结束会话与辅助进程）、`--strict-observation`（观测降级时返回退出码 `5`）、`--idle-threshold SEC`、`--event-lookback SEC`。
- `codexdeck doctor`：`--pid PID`、`--codex-home PATH`、`--format {text,json}`、`--json`（输出 `doctor_schema_version: 2`）。
- `codexdeck export --session SESSION_ID`：`--pid PID`、`--codex-home PATH`（输出 `export_schema_version: 3`，省略终端输出正文）。

### `codexdeck auto`（`codex-auto`、`codex-a`）

```bash
codex-a
codex-a list
codex-a quota
codexdeck auto --auto-home work login
codexdeck auto resume
```

- 常用子命令与菜单入口：
  - `use`：交互式选择、新建或移除 Home。
  - `list`：读取并列出全部 Home、本地缓存套餐与额度状态（不联网）。
  - `quota`：刷新所有存在 Home 的额度及返回的套餐，并在后台向符合条件的 Home 发送 `hi` 唤醒。
  - `dedup-installs`：默认预览，可显式加 `--dry-run`，加 `-e` / `--execute` 执行。其他参数有 `--home PATH`（限定目标 Home）、`--expect SIG`（校验预览签名）、`--json`。
  - `home-path`：输出当前解析出的 Home 绝对路径。
  - `show`：显示当前 Home、目录路径、原生 Codex 路径、轮换状态、组、套餐与额度缓存以及环境覆盖。
  - `--auto-config` / `-ac`：交互配置菜单（`1` 开关自动轮换、`2` 选组、`3` 编辑组与按额度排序、`4` 清除额度标记、`5` 查看配置、`6` 管理 Home、`7` 切换新建 Home 自动对齐）。
  - `--watch` / `-w`：持续查看 Auto 近期本地事件。
- 启动封装选项（在传给原生 `codex` 的参数之前，或用 `--` 分隔）：
  - `--auto-home NAME`：本次从指定 Home 启动（优先于 `CODEX_HOME`，同时停用该次自动轮换）。
  - `--auto-home-group NAME`：本次使用的轮换组。
  - `--auto-codex-bin PATH`：显式指定原生 Codex 可执行文件。
  - `--auto-account-switch` / `--auto-no-account-switch`：覆盖本次自动轮换开关。
  - `--auto-help` / `--auto-codex-help`。

套餐信息复用现有额度响应，旧缓存下次成功查询后更新。未返回套餐时命令行省略该字段，F2 详情显示 `—`。未识别的套餐显示「未知」，过期记录标为旧值。实际额度仍决定轮换与唤醒。

自动轮换窗口绑定启动组。修改默认 Home 或保存组内顺序不会迁移运行中的窗口。主会话额度中断时，优先尝试该组内可用且不同于当前的默认 Home，再按最新保存的顺序从当前 Home 的下一位循环查找。见[热切换](homes-and-rotation.md#热切换)。

#### 版本诊断

运行 `codex-auto show --versions` 可比较 CLI 安装元数据与当前 Home 的运行中 daemon 版本。仅向经过验证的本地控制套接字发起初始化握手，不启动 daemon，不查询额度。更新缓存仅供参考，无法确认的版本显示未知。普通 `show` 不发起握手。

Auto 会区分网关支出上限和账号额度耗尽。出现 `gatewaySpendLimitExceeded` 时请按 Codex 提示处理，其他 Home 也可能共用该网关。

#### 自动会话索引同步

受管交互客户端默认对同时共享会话和归档目录的 Home 开启。F2 的 Auto 设置或 `codex-a` 菜单第 8 项可切换，与新建 Home 时的对齐和共享配置同步相互独立。

恢复列表按共享库判断范围，可能列出其他账号创建的会话。关闭同步会恢复原生账号筛选，已经共享的正文文件仍然共享。

每一页都按当前共享范围核验。原生删除确认后的列表过滤只影响可见性，不会移除其他 Home 的索引。详见[会话与维护](sessions-and-maintenance.md)。

```bash
codex-a session-sync status
codex-a session-sync off
codex-a session-sync on
codex-a session-sync check
```

`status` 和 `codex-auto show` 显示最近同步时间、待同步项和冲突数。`check` 会重新检查并**写入**当前选中的 Home，即使自动同步已关闭也会执行。待重试记录和可重建的指纹分别存储在 Auto 状态目录的 `session-sync.json` 与 `session-sync/`，不存储对话正文。

#### 跨 Home 配置同步

`codexdeck auto config-sync` 与 `codex-a config-sync` 共用 F4 的本地同步逻辑。默认预览已保存类别，`--groups` 以逗号分隔本次范围，`-e` 应用无冲突项并记录基线。可重复使用 `--resolve 字段=Home`，将示例中的 `work` 换成预览给出的来源。选择标为删除的来源会在所有 Home 删除该字段。即使部分冲突跳过，命令也可能成功退出。

`--auto on|off` 需配合 `-e`，只保存偏好，不立即同步。`codex-a show` 查看当前设置。详见[同步范围、隐私与删除规则](homes-and-rotation.md)。

```bash
codex-a config-sync
codex-a config-sync --groups presets
codex-a config-sync --groups presets -e
codex-a config-sync --groups presets --resolve tui.presets.1=work -e
codex-a config-sync --groups ui,presets,keymap --auto on -e
codex-a config-sync --auto off -e
```

### `codexdeck sessions`（`codex-s`、`codex-sessions`）

全局选项 `--codex-home PATH`、`--codex-bin PATH` 置于 `sessions` 之后、具体操作之前，例如 `codexdeck sessions --codex-home PATH align`。

| 子命令 | 主要参数 | 说明 |
| --- | --- | --- |
| `list` / `ls` | `--all-homes`、`--main`、`--all`、`--category CAT`、`--json` | 分类统计会话与磁盘占用；空会话须用 `--category empty`（不可与 `--main`/`--all` 同用）。 |
| `sync` | `--dry-run`、`-e`/`--execute`、`--with-subagent-history`、`--json` | 默认预览。执行时将 `~/.multicodex/*` 会话合入 `~/.codex` 并建立链接。 |
| `sync-homes [targets...]` | `--all`、`-e`/`--execute`、`--with-subagent-history`、`--json` | 将 `--codex-home` 指定来源共享给目标 Home。 |
| `align` / `fix-visibility` | `-e`/`--execute`、`--provider P`、`--active-only`、`--keep-account`、`--no-index`、`--with-subagent-history`、`--json` | 对齐索引、`model_provider`、名称、Goal 与旧账号绑定。 |
| `prune` | `-e`/`--execute`、`--no-ghosts`、`--json` | 合并预览/清理 `review`、`sidechat`、`archived` 与 `ghost`。 |
| `prune-reviews` / `prune-sidechats` / `prune-archived` / `prune-ghosts` | `-e`/`--execute`、`--json` | 原子清理单一分类。 |
| `prune-empty` | `--id FULL_UUID`（可重复）、`-e`/`--execute`、`--json` | 清理满足 24 小时保护且无历史/依赖的空会话。 |
| `prune-subagents [target]` | `--all`、`--include-sidechats`、`-e`/`--execute`、`--json` | 清理子代理及其直接附属的 Guardian Review（保留主会话）。 |
| `delete targets...` | `--allow-main`、`--with-subagents`、`-e`/`--execute`、`--json` | 按名称或 ID 前缀定向删除指定会话。 |
| `recover-deletions` | `--all`、`-e`/`--execute`、`--json` | 核对并收尾已中断的共享会话删除。 |
| `repair-spawn-index [thread_id]` | `--all`、`-e`/`--execute`、`--json` | 补齐本地子代理索引、父子关系与分页历史。 |
| `vacuum` | `--all-homes`、`-e`/`--execute`、`--json` | 在相关客户端退出后压缩 `state_*.sqlite` 与 `thread_history_*.sqlite`。 |
| `storage` | `--json` | 只读分析全部本地受管 Home，详见[存储分析](sessions-and-maintenance.md#存储分析)。 |
| `vacuum-logs` | `--home NAME`、`--json`、`-e --expect TOKEN` | 预览一个空闲 Home 的日志库。执行时须附上匹配的预览令牌，主 Home 名为 `.codex`。 |
| `history-stats` | `--thread FULL_UUID`、`--json` | 只读统计分页历史库大小、空闲页与内嵌图片记录大小。 |
| `prune-history` | `--thread FULL_UUID`、`--min-mib N`（默认 32）、`--hours N`（默认 24）、`-e`/`--execute`、`--expected-history SIG`、`--json` | 清理已验证的冷分页副本，保留主 Home 与最新完整副本。 |
| `restore-history` | `--thread FULL_UUID`（必填，需配合 `--codex-home`）、`-e`/`--execute`、`--expected-history SIG`、`--json` | 从完整副本恢复空白分页历史。 |
| `preserve-home` / `sync-goal thread_id` | `sync-goal` 支持 `--clear-shared`、`--resume-after-limit` | 辅助写入命令：删除子 Home 前保护数据，或同步指定共享线程 Goal。 |

### `codexdeck clean`（`codex-clean`）与 `codex-r`

```bash
codexdeck clean
codexdeck clean -e --timeout 10 --force
codex-r --version
```

- `codex-clean`：`-e` / `--execute`（执行停止）、`--dry-run`（显式只预览，默认）、`-f` / `--force`（超时后对原目标发 `SIGKILL`）、`--timeout SEC`（1–60，默认 `5`）、`--home PATH`、`--expect SIG`、`--json`。
- `codex-r [args...]`：直接 `exec` 原生 `codex`，不加载轮换或终端包装。

## 预览与执行语义

| 模式 | 涉及命令 |
| --- | --- |
| **只读** | `codexdeck monitor/doctor/export`、`codex-a list/show/home-path`、`codex-s list/history-stats/storage`、`codex-clean --dry-run` |
| **需要匹配的预览令牌** | `codex-s vacuum-logs --home NAME -e --expect TOKEN` |
| **默认仅预览，加 `-e` / `--execute` 执行** | `codexdeck clean`、`codex-a config-sync`、`codexdeck auto dedup-installs`、`codexdeck sessions` 下 `sync`、`sync-homes`、`align`、`prune*`、`delete`、`recover-deletions`、`repair-spawn-index`、`vacuum`、`prune-history`、`restore-history` |
| **默认直接执行** | `codex-s preserve-home`、`codex-s sync-goal`、`codex-a quota`（查完后后台唤醒符合条件 Home） |

脚本若此前省略执行参数调用 `sync` 或 `dedup-installs`，请加 `-e` 或 `--execute` 以继续写入。`--dry-run` 仍可用于明确请求预览，例如 `codex-s sync --dry-run`。

带签名校验的命令（`codex-clean --expect`、`codex-a dedup-installs --expect`、`codex-s prune-history/restore-history --expected-history`）在目标状态变化时会拒绝写入，需要重新预览。

## 退出码

| 命令 | 退出码含义 |
| --- | --- |
| `codexdeck monitor`（单次） | `0` 正常；`1` 运行错误或参数过滤无匹配；`2` 网络阻塞；`3` 会话失败；`4` 严重告警或疑似停滞；`5` 启用 `--strict-observation` 且观测降级；`130` 中断 |
| `codexdeck doctor` | `0` 正常；`1` 未发现活动实例；`2` 观测降级 |
| `codex-auto` / `codex-a` | `0` 正常（或透传原生退出码）；`1` `quota` 未全部确认或启动唤醒失败；`2` 参数、配置或探针错误；`3` 轮换组所有 Home 额度耗尽；`4` 可用 Home 均无法恢复原会话；`75` 维护锁繁忙暂停轮换；`127` 未找到原生 `codex`；`130` 中断 |
| `codex-sessions` / `codex-s` | `0` 正常；`1` `prune-history` 存在目标失败或压缩警告；`2` 参数校验、运行或写锁冲突错误；`130` 中断 |
| `codex-clean` | `0` 成功或无目标；`2` 存在受保护客户端/阻塞项或错误；`130` 中断 |
| `codex-r` | 原生 `codex` 退出码；找不到原生程序时返回 `127` |

## XDG 目录与升级兼容

安装、运行与卸载请保持同一套目录环境。以下 XDG 变量只接受绝对路径，空值或相对路径均回退默认值。运行 `codex-a show` 或在 F2 打开 Auto 配置可核对当前生效路径。新建私有目录权限为 `0700`，私有配置文件为 `0600`。

| 用途 | 环境变量 | 默认位置 |
| --- | --- | --- |
| 用户命令链接 | `CODEXDECK_BIN_DIR` | `~/.local/bin` |
| 独立 Python 环境、安装记录与离线降级 wheel | `CODEXDECK_INSTALL_ROOT` / `XDG_DATA_HOME` | `~/.local/share/codexdeck/` |
| 面板界面偏好 | `XDG_CONFIG_HOME` | `~/.config/codexdeck/preferences.json` |
| 默认 Home、开关与轮换组 | `XDG_CONFIG_HOME` | `~/.config/codex-auto/settings.json` 与 `groups.json` |
| 共享配置类别与自动开关 | `XDG_CONFIG_HOME` | `~/.config/codex-auto/config-sync.json` |
| 字段摘要与目录身份 | `XDG_STATE_HOME` | `~/.local/state/codex-auto/config-sync-baseline.json` |
| 额度标记、唤醒记录、日志与跨进程锁 | `XDG_STATE_HOME` | `~/.local/state/codex-auto/` |
| 自定义共享 Home 清单、维护记录与写入锁 | `XDG_STATE_HOME` | `~/.local/state/codex-sessions/` |
| 可重建的 Goal 扫描缓存 | `XDG_CACHE_HOME` | `~/.cache/codex-sessions/` |
| 临时套接字与唤醒工作目录 | `XDG_RUNTIME_DIR` | `$XDG_RUNTIME_DIR/codex-auto/`（不可用时记录警告并回退到 `$XDG_CACHE_HOME/codex-auto/runtime/`） |

- **旧布局兼容**：显式设置 `CODEX_AUTO_DIR` 保持单目录布局。未设置有效 `XDG_CONFIG_HOME` 或 `XDG_STATE_HOME` 且已存在 `~/bin/.codex-auto` 时，继续沿用该目录；全新安装不会创建它。
- **旧版配置迁移**：若旧版设置留在状态目录而配置目录尚无 `settings.json`，会先只读兼容旧设置，并在首次修改后写入配置目录；旧合并格式的轮换组在下次保存状态时迁移（先成功保存组配置再更新状态）。
- **跨终端一致性**：更改 XDG 路径不会自动搬迁 `~/.codex`、`~/.multicodex` 或自定义 Home 清单。更换路径前请先退出相关进程，所有终端保持同一套变量以便共用维护锁。

## 环境变量

| 变量 | 用途 |
| --- | --- |
| `CODEX_HOME` | 显式指定 Codex Home 目录；在 `codex-auto` 中优先于保存的默认 Home 并停用该次自动轮换 |
| `CODEX_SQLITE_HOME` | 覆盖原生 SQLite 目录；执行 `codex-s sync` / `align` 时需先取消以免各 Home 共用同一数据库 |
| `CODEX_APP_SERVER_EXECUTABLE` | 为 `codex-sessions` 指定原生 Codex 可执行文件 |
| `CODEX_AUTO_DIR` | 强制 Auto 使用单一配置/状态目录 |
| `CODEX_AUTO_BIN` | 为 `codex-auto` 指定原生 `codex` 路径（与 `--auto-codex-bin` 对应） |
| `CODEX_AUTO_ACCOUNT_SWITCH` | 覆盖保存的自动轮换开关（`1`/`0`） |
| `CODEX_NO_AUTO_SWITCH` | 设为 `1` 时强制禁用自动轮换 |
| `CODEX_AUTO_HOME_GROUP` | 覆盖当前选中的轮换组 |
| `CODEX_AUTO_ALIGN_NEW_HOME` | 控制新建子 Home 是否自动对齐（`settings.json` 键，`"1"`/`"0"`） |
| `CODEX_AUTO_TRUST_CWD` | 设为 `"1"`（或环境变量 `1`/`0`）控制工作目录信任预检 |
| `CODEX_AUTO_PERSIST_DAEMON` | 设为 `1` 允许终端断开后保留共享后台 daemon |
| `CODEXDECK_INSTALL_ROOT` / `CODEXDECK_BIN_DIR` | 覆盖安装/卸载脚本的程序目录与命令链接目录 |
| `CODEXDECK_VERSION` / `CODEXDECK_REPOSITORY` | 覆盖 `install.sh` 下载目标版本或 GitHub 仓库 |
| `XDG_CONFIG_HOME` / `XDG_STATE_HOME` / `XDG_CACHE_HOME` / `XDG_DATA_HOME` / `XDG_RUNTIME_DIR` | 标准 XDG 基目录覆盖（仅接受绝对路径） |
| `NO_COLOR` / `TERM=dumb` | 关闭终端颜色与部分装饰输出 |

## 日志、任务摘要与备份保留

| 数据 | 保留策略与边界 |
| --- | --- |
| `codex-auto.log` | 在写入或整理时保留最近 72 小时记录。 |
| `deck-tasks.json` | 面板任务摘要在更新时保留最近 72 小时内最多 500 条；仅记录脱敏分类、结果与耗时，不含会话正文、路径、原始错误或用户输入。 |
| `last-maintenance.json` | 保存最近一次维护的步骤与状态；阻塞或失败时仅保存脱敏原因，不保存命令输出、路径或会话正文。 |
| 原生 `logs_*.sqlite`、生成图片、迁移备份、`.retired/` | **不受 72 小时自动清理限制**，卸载也不会删除。原生工具日志可能含有路径，分享前请自行核对。 |
