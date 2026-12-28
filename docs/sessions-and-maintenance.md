# 会话库、空会话与系统维护

[首页](../README.md) · [文档目录](README.md) · **简体中文** / [English](sessions-and-maintenance.en.md)

[F3 会话库](#f3-会话库) · [共享会话目录：sync 与 align](#共享会话目录sync-与-align) · [空会话分类与清理](#空会话分类与清理) · [分页历史与安装包去重](#分页历史与安装包去重) · [F4 系统维护、恢复与压缩](#f4-系统维护恢复与压缩) · [后台进程与窗口退出](#后台进程与窗口退出)

## F3 会话库

与仅限观察过滤器的 F1 不同，F3「会话库」覆盖 `~/.codex`、全部受管子 Home、已登记的共享 Home 以及当前选中的外部 Home。多个 Home 指向同一物理目录时，列表按物理文件去重展示，同时保留各 Home 本地的索引与可见性差异。

| 快捷键 | 作用 |
| --- | --- |
| `/` / `Esc` | `/` 聚焦工作区过滤框；`Esc` 从详情或输入框返回 |
| `j` / `k` / `↑` / `↓` | 上下移动光标 |
| `→` / `←` / `e` / `E` | 在主会话树中展开/收起当前分支（`E` 全部展开或收起） |
| 首列 | 点击复选框切换勾选状态。预览删除前核对已勾选行。 |
| `Space` / `Ctrl+Space` | 勾选或取消勾选当前会话 |
| `a` / `A` / `u` | `a` 勾选当前可见项；`A` 勾选全部匹配项；`u` 清空选择 |
| `y` / `Y` | `y` 复制线程 ID；`Y` 复制恢复命令（回工作终端确认执行） |
| `r` / `o` / `p` | `r` 刷新列表；`o` 窄屏下展开操作选项；`p` 预览所选操作 |

- **树形展开**：在「主会话（含子代理）」分类中，点击带箭头的主会话或按 `e` 可展开/收起子代理；工作区或关键字搜索命中子代理时，会自动展开对应分支。
- **分类菜单**：提供「主会话（含子代理）」「全部有效会话（不含空）」「空会话」「已归档」「自动评审（Guardian Review）」「旁聊（Side Chat）」「正文文件缺失（幽灵会话）」「Fork 祖先」「其他」「索引缺失」。切换分类会清除已不可见的选择、详情与恢复命令。
- **索引状态切换**：在会话详情区点击「索引状态」（窄屏显示「索引」）按钮，可展开或收起该会话在各 Home 中的索引一致性明细。
- **退出提示**：搜索框聚焦时按 `q` 会输入字母；先按 `Esc` 离开输入框或切回 F1，再按 `q` 退出看板。

### 分页历史与本地缓存

对比 Codex 0.177.4 与 0.179 的分页历史时，CodexDeck 能识别新版新增的两个检查点字段。写入新版目标库时，新的修订标识与实际复制的历史位置绑定。内容分叉或结构迁移不完整时保留数据。

原生回合元数据缓存留在各自的 Home。共享删除只为已选会话记录核验证据。未知格式、链接或无法核实的缓存行会保留。中断恢复期间若缓存发生变化，请先检查保留项。

### 切换 Home 后查看最新会话

开启自动会话同步后，修改默认 Home 会准备目标索引。Auto 在交互启动和每次读取恢复列表首页前再次检查。新建、Fork、重命名、回合完成、归档及取消归档会触发后台更新。直接使用原生客户端时不会触发这些操作。重新打开受管恢复列表可以补查其他客户端的变更。

对于缺少正文的待同步项，刷新会核对共享库各 Home 的索引、名称、子会话关系与写锁。确认没有关联记录和写入活动后，只清除失效的重试记录。会话和索引不会因此被删除。

开启自动会话同步后，通过 `codex-auto resume` 或已接管的 `codex resume` 打开列表，可以看到共享库中其他账号创建的会话。Auto 核对正文路径和会话 ID，保留原始账号标识、搜索条件和分页游标。关闭同步或使用独立 Home 时，沿用原生账号筛选。选择会话后，模型提供方和访问权限仍由原生 Codex 核验。

仅同时共享两个正文目录的受管 Home 参与。同步会验证文件头和本地索引指针，保护独立副本、冲突名称与正在写入的线程。只有原生删除得到确认、源索引和共享正文都已消失时，才在受管恢复列表隐藏残留记录。不会自动删除文件或索引行。残留记录可在 F4 预览处理。

手动恢复与自动续接均按需准备目标线程、子代理历史、名称和 Goal。手动恢复失败可警告后交由原生客户端尝试。额度轮换还会验证源和目标正文为同一份文件，必要时尝试其他 Home。只有核实中断后才自动继续任务。关闭自动索引同步仍保留原有恢复保护。

## 共享会话目录：sync 与 align

新建子 Home 默认将 `sessions` 和 `archived_sessions` 链接到主 Home（`~/.codex`），登录态、配置、`state_*.sqlite` 索引、Goal 与分页历史库各自独立。同步或对齐前，请先退出受影响的 Codex 客户端。

```bash
codexdeck sessions list --all-homes
codexdeck sessions sync
codexdeck sessions sync -e
codex-s align
codex-s align -e
```

| 命令 | 默认行为 | 说明与边界 |
| --- | --- | --- |
| `codexdeck sessions sync`（`codex-s sync`） | 仅预览（`-e` / `--execute` 执行） | 将 `~/.multicodex/*` 的独立会话合入 `~/.codex` 并建立链接。`--dry-run` 仍可显式请求预览。 |
| `codex-s sync-homes [targets...]` | 仅预览（`-e` 执行） | 将 `--codex-home` 指定来源的会话与目标 Home 共享，可用 `--all` 处理全部子 Home。 |
| `codex-s align`（别名 `fix-visibility`） | 仅预览（`-e` 执行） | 对齐主 Home 及子 Home（或 `--codex-home` 指定范围）的索引、`model_provider`、名称、Goal 与旧账号绑定（`--keep-account` 保留绑定，`--no-index` 跳过 `session_index.jsonl` 异常行清理，`--active-only` 仅处理未归档会话）。执行前需取消 `CODEX_SQLITE_HOME` 覆盖。 |
| `codex-s repair-spawn-index [thread_id]` | 仅预览（`-e` 执行） | 补齐子代理会话、父子关系与分页历史。传入指定主线程 ID 时只获取目标线程写锁，其他窗口与共享 daemon 可继续运行；省略线程 ID 或加 `--all` 时要求相关 Home 空闲。 |

> [!WARNING]
> 共享同一对物理目录的 Home 共用会话正文，在任一库中执行真实删除都会移除所有共享方可见的正文文件。同步产生的迁移备份会保留在本地，程序降级或卸载不能撤销已执行的删除。

- **全量补齐子代理分页历史**：`sync`、`sync-homes` 与 `align` 可附加 `--with-subagent-history`（F4 也可勾选），用于扫描并补齐全部子代理分页历史（耗时较长）。存在冲突记录、活动会话或受保护的迁移备份时会跳过对应项。

## 空会话分类与清理

打开新的 Codex 窗口但未发送对话时，磁盘上可能留下仅含初始化元数据的会话文件。空标题、零 token 或某一个索引空白都不能单独证明会话为空；`codex-sessions` 会核对所有共享同一正文根目录的 Home 的初始化记录、索引、分页历史、Goal、置顶、别名、附件、父子关系与 Fork 引用，确保不误删包含有效记录或依赖的会话。

```bash
codex-s list --category empty
codex-s list --all-homes --category empty
codex-s prune-empty
codex-s prune-empty --id FULL_THREAD_ID
codex-s prune-empty -e
```

- **默认隔离**：F3「主会话（含子代理）」「全部有效会话（不含空）」、常规 `codex-s list` / `--main` / `--all` / 普通 JSON 列表以及常规 `codex-s prune` 均排除空会话。只有在 F3 切换到「空会话」或 CLI 使用 `--category empty`（不可与 `--main` 或 `--all` 同用）时才单独展示。空会话视图只展示计数与大小，不提供恢复命令。
- **24 小时保护期**：新出现的空会话会立即单列展示，但按元数据创建时间、文件修改时间与关联库时间中的较晚者计算，未满 24 小时或无法核实创建时间的条目受保护，不会纳入删除。
- **确认与执行**：F3「空会话」页可勾选目标后点击「预览清理空会话」（未勾选时预览当前筛选下的全部匹配项），CLI 使用 `codex-s prune-empty`（可用 `--id` 指定完整 UUID）。预览会列出受保护原因与受影响的 Home；执行时遇到活跃客户端、写锁或目标变化会停止，共享正文只删除一次，各关联 Home 分别清除索引。

## 分页历史与安装包去重

### 统计、清理与恢复分页历史

`codex-s history-stats` 按 Home 统计 `thread_history_*.sqlite` 文件大小、空闲页与记录体积，并汇总内嵌图片记录大小（编码后的记录体积不同于磁盘图片文件）：

```bash
codex-s history-stats
codex-s prune-history
codex-s prune-history --thread FULL_THREAD_ID -e
codex-s --codex-home "$HOME/.multicodex/work" restore-history --thread FULL_THREAD_ID
codex-s --codex-home "$HOME/.multicodex/work" restore-history --thread FULL_THREAD_ID -e
```

- **保留规则**：`prune-history` 默认仅预览，仅处理体积不低于 `--min-mib`（默认 `32` MiB）且共享正文静置至少 `--hours`（默认 `24` 小时）的分页主会话。始终保留主 Home 副本以及达到共享正文末尾的最新完整副本，跳过独有非空历史、冲突记录、未结束回合、未完成 Goal、实时记录、外部图片依赖或正文已变化的线程。
- **锁与安全**：扫描阶段不占全局写锁；写入前逐项复核目标空闲、各 Home 线程写锁、数据库身份与正文状态，按副本逐一提交。不会删除原始会话正文、图片文件、登录态、线程索引或 Goal；常规 `prune`、`sync` 与启动均不会自动清理分页历史。
- **清理后读取与恢复**：子 Home 的分页副本被清理后，直接读取其分页历史可能显示为空。使用原生 `codex resume FULL_THREAD_ID` 可重新投影（会再次占用空间），也可用 `restore-history -e` 从完整副本恢复（要求目标 Home 空闲且已有独立历史库，不会覆盖非空记录）。

### 安装包硬链接去重

`codexdeck auto dedup-installs`（也可用 `codex-a dedup-installs`）比较版本化程序、语音资源、静态插件素材与只读 Git 包的内容、文件身份与权限。默认仅预览，也可显式加 `--dry-run`。传入 `-e` 或 `--execute` 才会用硬链接合并重复文件。

```bash
codexdeck auto dedup-installs
codexdeck auto dedup-installs -e
```

- 启动器在安装签名发生变化时也会按需自动检查一次。
- 硬链接文件不能就地修改，更新应整份替换；各 Home 的 Git 工作树、索引、锁、插件身份与 SQLite 数据库保持独立，旧版本程序仍可用于回退。

## 存储分析

在 F4 按 `d`，再按 `r`。扫描覆盖本地主 Home 和受管子 Home，与维护工具所选范围、轮换组无关。外部 Home 和以符号链接接入的 Home 不参与。按 `Ctrl+K` 可取消扫描。打开 F4、启动 Codex 和切换 Home 都不会自动扫描。

- 占用按文件实际分配块统计，同一设备上相同 inode 只计一次，共享会话和硬链接也只计一次。若有路径跳过，统计可能不完整。
- 日志空闲页估算只汇总符合压缩条件的库。安装去重另行估算。冷历史显示默认规则下候选记录的逻辑大小。三者不可相加，`—` 表示无法确认。
- 分析保留插件工作树、图片与分页历史，不执行维护或删除记录。

### 压缩单个日志库

请保持目标 Home 空闲直至完成。在列表选中符合条件的日志库，按 `Enter` 核对 Home 与估算，再确认执行。也可将下面的 `work` 换成受管名称，主 Home 使用 `.codex`。

```bash
codex-s storage
codex-s vacuum-logs --home work --json
```

仅当预览状态为 `ready` 时才提供 `token`。确认执行时，将 `codex-s vacuum-logs --home work -e --expect TOKEN` 中的 `TOKEN` 换成预览值。文件变化后需重新预览。这两个命令均不接受全局 `--codex-home` 参数。

仅支持已识别结构的 `logs_2.sqlite`，空闲页须同时达到 **32 MiB** 和 **25%**，磁盘余量至少为库大小的三倍。客户端活跃、无法核实占用、文件链接、附属文件残留（包括空文件）或结构未知都会阻止压缩。请勿手动删除附属文件。执行前后检查完整性、记录和自增序号，净回收可能与估算不同。常规 `vacuum` 与组合维护不处理日志库。

## F4 系统维护、恢复与压缩

在 F4 按 `c` 打开[共享配置](guide.md#f4--系统维护)，批量同步覆盖全部受管 Home。

在「维护工具」选择全部 Home 或单个 Home。任务清单按日常清理、共享与索引、异常恢复分组。按 `o` 预览当前任务，按 `p` 预览勾选步骤。批量维护按 `clean` → `sync` → `align` → `vacuum` 顺序处理，默认全部不勾选。页面也会显示上次维护摘要和编辑器集成状态。

- **并行任务**：查询或唤醒期间可切默认 Home、改轮换组和开关、浏览 F3、重扫 F4、单独预览删除、清理、去重、压缩及历史统计。同步、对齐、组合预览、重复查询、清标记、增删 Home 和维护执行仍需等待。
- **取消与进度**：切页保留任务。按 `Ctrl+K` 只停止当前页可取消的任务，已提交结果保留。退出时可等待全部任务，或请求停止可取消任务后等待其余任务结束。
- **唤醒确认**：每个 Home 独立显示两分钟，随后按本地最新额度恢复状态。新的限制优先显示。批次开始时固定查询范围，组内唤醒会在发送前复查原组成员。
- **预览先行**：F4 和 CLI 清理命令默认只预览影响范围、阻塞原因与等价 CLI 命令；删除主会话在面板中需要输入屏幕给出的短确认 ID，CLI 则需显式传入 `--allow-main`。

```bash
codex-s prune
codex-s prune-subagents --all
codex-s delete TARGET_ID --allow-main --with-subagents
codex-s recover-deletions --all
codex-s vacuum --all-homes
```

### 清理分类与范围重叠

- `codex-s prune`（可加 `--no-ghosts` 跳过缺文件幽灵）一次预览并清理 `review`、`sidechat`、`archived` 与 `ghost`，同时保护在用主会话、活跃子代理与 Fork 祖先；若只需单一分类，可用 `prune-reviews`、`prune-sidechats`、`prune-archived`、`prune-ghosts` 或 `prune-empty`。
- `codex-s prune-subagents`（指定主会话名称/标题/前缀或 `--all`，可加 `--include-sidechats`）在清理选中子代理时，会把**直接附属在这些子代理下的 Guardian Review** 一并列入预览与确认清单，同时保留主会话直属的审查记录。由于 `prune` / `prune-reviews` 与 `prune-subagents` 的审查范围存在重叠，执行其中一项后请重新预览另一项。
- 共享路径冲突、多父关系、保留的分支依赖或仍在使用的 Home 会触发跳过或阻塞；可用 `--json` 中的 `skipped_shared` 查看逐条原因。未归档数量与关联数量只反映清理范围，不代表当前正在运行的子代理数。

### 中断删除收尾（`recover-deletions`）

共享会话删除会先写入收尾日志记录各库原始索引指针与正文身份，再删除正文并清理各库索引。若中途异常退出：

1. 运行 `codex-s recover-deletions --all`（或在 F4 运行「收尾中断的删除」）预览待处理记录。
2. 核对影响范围后加 `-e`（或面板确认）执行收尾。

收尾操作只处理正文已确认不存在且身份匹配的残留索引，不会再次删文件，也不会恢复已删正文；若检测到正文仍在、已被重建、存在冲突或旧记录无法确认身份，则保留现场与待核对记录。

### 数据库压缩（`vacuum`）

`vacuum` 要求目标 Home 空闲，并在写入前逐库复核。预览显示的空闲页大小只是估算值，实际磁盘净回收按主数据库与 WAL 文件分配块的差额统计（存在长读事务或 WAL 扩展时可能为负）。若 `prune-history` 已提交但压缩阶段因占用出现警告，等读事务结束、客户端退出后直接运行 `codex-s --codex-home PATH vacuum -e` 即可，无需重复清理分页。

## 后台进程与窗口退出

不同 Home 拥有独立的登录态、控制套接字与数据库，后台服务同样各自隔离。

- **私有后端与常驻开关**：`codex-auto` 默认优先复用已验证的本地服务；没有现成服务时启动随窗口退出的私有后端，不会为每个轮换目标拉起常驻 daemon。若希望终端断开后仍保留共享后台服务，可在启动前设置 `CODEX_AUTO_PERSIST_DAEMON=1`。Auto 退出窗口时不会强行关闭已有的共享服务。
- **终端断开保护**：交互式会话在 Linux 上运行轻量保护进程，同时等待终端断开与前端退出。只有在两个条件均成立且启动器仍处于挂起状态时，才恢复启动器让它完成清理并退出；终端仍连接时保留用户的挂起操作（`Ctrl+Z`）。

### 停止空闲后台服务（`codex-clean`）

```bash
codexdeck clean
codexdeck clean --home "$HOME/.multicodex/work"
codexdeck clean -e
```

- `codex-clean` 默认只预览（加 `-e` / `--execute` 执行，配合 `--timeout` 秒数与 `-f` / `--force` 在超时后发送 `SIGKILL`）。
- 清理只针对已识别的受管空闲 daemon（如 `managed app-server`、`daemon pid-update-loop`、`daemon code-mode-host`），会保护所有已连接或等待连接的本地、桌面与远端客户端。
- 只要检测到新客户端、进程身份变化、无法确认远端路由或祖先链不完整，就会立即停止。执行中断时应核对逐 PID 结果并重新预览，不要按进程名称批量强杀。
