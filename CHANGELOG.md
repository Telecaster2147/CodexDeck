# Changelog

See the [documentation index](docs/README.md#版本说明--releases) for release notes.

## 1.3.4

### 修复

- 修复共享会话删除后，其他 Home 的恢复列表可能仍显示旧条目，以及会话恢复后再次被旧删除记录隐藏的问题。
- 修复在同一窗口切回另一主会话时，Auto 可能丢失该会话的审批设置、推理模式和未完成工具状态的问题。
- 修复普通续跑和 Goal 恢复在工作目录或审批权限变化后仍可能自动执行的问题。普通模式与 Persistent 都会复核已知权限。
- 修复 TCP 采样超时后重复使用旧数据，导致误报网络停滞的问题。
- 修复缓存、推理和上下文 token 数为零时显示错误，以及将累计用量当作当前上下文预测压缩的问题。F1 时间线在统计范围不一致时也不会再显示误导性的剩余量。

### 改进

- 额度中断时，如果 MCP 调用尚无最终结果，或仍有待确认的审批与输入，Auto 会提示并暂停轮换。请在原窗口核对操作结果，再决定是否继续。
- 在 Codex CLI 0.177.4 的原窗口重连时，Auto 能识别默认工作区权限标识的两种写法，避免因标识变化而中断普通续跑。
- 原生删除通知早于数据库提交时，Auto 会短暂重查。恢复列表翻页时重新核对同步开关和共享范围，保留原始游标。
- TCP 数据过期时保留最近的连接信息，当前状态显示为未知。只有连续两次有效异常采样且近期没有可信进展，才会确认停滞。

### 升级说明

监控版需要 Python 3.10 或更高版本。完整版需要 Python 3.11 或更高版本，请将两个组件一同升级至 1.3.4。升级后重新打开看板，新开的 Auto 窗口使用新逻辑，运行中的窗口保持原版本。

新旧窗口分别保存列表隐藏标记。新版忽略缺少来源信息的旧标记。原生列表中可能重新出现缺少正文的旧条目，可在 F4 预览核对。本次更新不会自动删除其他 Home 的索引或会话文件。

### Fixed

- Fixed stale entries that could remain in another Home’s resume picker after a shared session was deleted. An old deletion record can no longer hide a session again after Auto observes its restoration.
- Switching back to a main thread in the same window now retains its approval settings, reasoning mode and unresolved tool actions.
- Fixed automatic continuations and Goal restarts that could proceed after the working directory or approval settings changed. Ordinary and Persistent recovery both verify known permissions.
- Fixed false network stalls when TCP collection timed out and reused an earlier sample.
- Preserved zero counts for cached, reasoning and context tokens. Compaction estimates no longer use cumulative usage as current context. The F1 timeline omits the remaining count when the scopes differ.

### Improved

- If quota runs out while an MCP call lacks a final result or an approval or input request is pending, Auto warns you and pauses rotation. Check the outcome in the original window before continuing.
- Auto recognizes both representations of the default workspace profile when reconnecting the original Codex CLI 0.177.4 window. This preserves ordinary continuation when the effective settings match.
- Auto retries briefly when a native delete notification arrives before the database commit. Each picker page rechecks sync settings and sharing scope while keeping its original cursor.
- When TCP data goes stale, the last connections stay visible with an unknown current status. Confirming a stall requires two consecutive fresh abnormal samples without recent trusted progress.

### Upgrading

Monitor requires Python 3.10 or later. Full requires Python 3.11 or later and both packages at 1.3.4. Reopen the dashboard after upgrading. New Auto windows use the updated behavior. Running windows keep their original version.

Old and new windows store visibility markers separately. New windows ignore legacy markers without source information. Old entries with missing files may reappear in native lists. Review them in F4. This update does not automatically remove other Homes’ indexes or session files.

## 1.3.3

### 新增

- F1 按 `i` 查看高亮行的长标题、状态、模式和来源信息，按 `Esc` 关闭。
- F2 新增八个快捷键。`b` 浏览组，`+` 建组，`a` 启用浏览组，`e` 编辑，`m` 加入或退出，`M` 选择其他组加入，`y` 复制路径，`l` 切换列表和详情。

### 改进

- 按 `?` 查看中英文快捷键帮助。弹窗支持 `Tab` 和 `Shift+Tab` 双向移动焦点，维护预览在输入确认词时也能用 `PgUp/PgDn` 翻页。
- 从 `Ctrl+P` 命令面板可直接浏览轮换组、搜索工作区或打开存储分析，无需先访问对应页面。

### 修复

- 修复部分终端中 `Alt+1–4`、`Ctrl+Space` 和大写 `N` 无效，以及宽屏详情无法用回车进入、用 Esc 返回的问题。
- 修复 F2 组编辑器首次勾选失效、窄屏所属组跳转错误，以及保存设置时焦点意外移动的问题。
- 修复 F3 搜索后无法收起子代理树、首次搜索丢失焦点，以及滚动详情时误选其他会话的问题。
- 修复 F4 更换配置来源或隐藏字段后仍可应用旧预览、冲突项遍历不全，以及存储扫描或返回工具页时丢失焦点的问题。

### 升级说明

监控版需要 Python 3.10 或更高版本。完整版需要 Python 3.11 或更高版本，并同时升级两个组件至 1.3.3。升级后重新打开看板。运行中的 Auto 窗口继续使用原版本，新开窗口加载新版。

### Added

- Press `i` in F1 to read the highlighted row’s full title, status, mode and source details. Press `Esc` to close.
- F2 adds eight shortcuts. Use `b` to browse groups, `+` to create, `a` to activate, `e` to edit, `m` to join or leave, `M` to join another group, `y` to copy the path and `l` to switch between the table and details.

### Improved

- Press `?` for updated English and Chinese help. Navigate dialogs with `Tab` and `Shift+Tab`. Scroll maintenance previews with `PgUp/PgDn` while entering a confirmation phrase.
- Open group browsing, workspace search and storage analysis directly from the `Ctrl+P` command palette before visiting those pages.

### Fixed

- Restored `Alt+1–4`, `Ctrl+Space` and uppercase `N` in terminals with alternate key encodings. Enter and Esc now open and leave details on wide screens.
- Fixed initial selection in the F2 group editor, membership navigation on narrow screens and unexpected focus changes when saving settings.
- Fixed F3 branch folding after searches, initial search focus and accidental selection changes while scrolling session details.
- F4 now invalidates stale previews after changing a source or hiding a field, cycles through every conflict and retains focus after storage scans and when returning to Tools.

### Upgrading

Monitor requires Python 3.10 or later. Full requires Python 3.11 or later and both packages at 1.3.3. Reopen the dashboard after upgrading. Existing Auto windows keep their original version until restarted.

## 1.3.2

### 新增

- F4 新增独立的存储分析页面，按实际分配空间汇总受管 Home，硬链接和共享会话只统计一次。
- 新增 `codex-s storage` 和 `codex-s vacuum-logs`。可以预览并手动压缩单个空闲 Home 的原生日志库。
- 分开展示日志空闲页、安装文件去重预计收益和冷分页候选记录大小。分析不会执行清理。

### 修复

- 修复 Persistent 会话因额度中断后，短暂的模型目录超时导致所有可用 Home 被跳过的问题。Auto 可用目标 Home 的近期缓存尝试原模式恢复，必要时对尚未尝试恢复的目标再探测一次。
- 恢复后若模型、推理强度或已知权限发生变化，停止自动续跑。默认仍禁止降级。

### 安全与兼容

- 日志压缩需明确确认，执行前重新检查占用、库结构、文件身份和磁盘余量。现有数据库压缩与组合维护范围保持不变。
- 插件工作树、分页历史和生成图片保持原位。启动、自动轮换和会话恢复均不触发存储分析或日志压缩。

### Added

- F4 has a dedicated storage view. Shared sessions and hard links count once across managed Homes.
- Use `codex-s storage` to analyze usage and `codex-s vacuum-logs` to preview or explicitly compact a single idle Home’s native log database.
- Log free pages, estimated installation savings and cold history record sizes are reported separately.

### Fixed

- Temporary model catalog timeouts could skip every available Home after a Persistent quota interruption. Auto can now try the original mode using a recent catalog from the destination and recheck inconclusive probes once before giving up.
- Auto stops continuation if the verified model, effort or known permissions change. Downgrades remain off by default.

### Safety and compatibility

- Log compaction rechecks usage, schema, file identity and disk capacity. Existing vacuum and batch maintenance scopes stay unchanged.
- Plugin working trees, paginated history and generated images stay in place. Launching, rotating and resuming sessions do not trigger analysis or log compaction.

## 1.3.1

### 新增

- 已开启自动轮换的窗口支持热切换。F2 修改默认 Home 或保存组内顺序后，正在运行的任务继续使用当前 Home。
- 本窗口主会话因额度中断时，Auto 优先尝试启动组内可用且不同于当前的默认 Home。否则按最新顺序从当前 Home 的下一位开始查找。
- F2 和命令行可查看每个 Home 的账号套餐，如 Free、Plus、Pro。套餐随额度查询更新，无需额外请求。

### 改进

- 各窗口在自己的额度中断时读取设置，交接前重新核对首选目标。F2 提示默认值与顺序的生效时机。
- F1 在会话列表显示休眠及预计唤醒时间，突出 Persistent、Goal 续跑和恢复结果。顶部统计突出待处理与异常，空间允许时优先保留底部帮助入口。
- F2 优化额度合计、浏览组与已选组提示。组选择器显示可用数量和额度，编辑成员时可查看套餐、5h 和周额度，以及成员顺序。
- F2 将 Auto 配置按同步、轮换状态和本地程序分区，恢复策略改为带说明的独立开关，可在同一弹窗内连续调整。轮换记录突出成功、等待与失败。
- F3 优化列表与详情间距、窄屏按钮、会话元数据和逐 Home 索引状态，便于定位缺失索引与旧路径。
- F4 用标记区分可组合勾选与单项预览，突出维护结果、保留项与失败原因。共享配置把自动同步开关与保存偏好放在同一行。
- 优化窄屏弹窗按钮布局、普通设置开关和主题状态配色。

### 修复

- 修复旧窗口交接完成时可能覆盖用户刚保存的默认 Home 的问题。首选目标无法恢复会话时，保留用户选择。
- 修复连续额度中断时重复尝试同一 Home 的问题。新连接有实际工作进展后，后续中断可再次选择已恢复额度的 Home。
- 修复窄屏帮助入口可能消失、状态栏文字未及时更新，以及截断带格式的长文本时弹窗可能报错的问题。
- F2 保存恢复策略失败时会撤回勾选并提示「未保存」。多个窗口修改相同开关时，按本次选择保存。
- 修复 F4 切换类别或目标后，编辑器可能残留上一字段输入的问题。
- F4 明确提示部分目标模型未确认支持 Persistent 的情况，并以脱敏说明展示能力检查失败原因。

### Added

- Windows with automatic rotation enabled now pick up saved Home preferences and group order without interrupting running work.
- On a main-thread quota interruption, Auto tries a different eligible default in the launch group first. Otherwise it starts with the next Home in the latest saved order.
- F2 and the CLI show each Home’s account plan, such as Free, Plus or Pro. Plans update with quota readings and require no extra requests.

### Changed

- Each window reads preferences at its own interruption. Auto rechecks the preferred target before handoff. F2 explains when changes take effect.
- F1 shows resting sessions with estimated wake times in the list and highlights Persistent, Goal continuation and recovery results. The header emphasizes pending items and issues, and the shortcut footer prioritizes Help when space permits.
- F2 improves quota totals and indicators for viewed and selected groups. The group picker shows available Homes and quotas, while the editor shows plans, cached 5h and weekly readings, and member order.
- F2 organizes Auto settings into sync, rotation and local program sections. Recovery preferences now have individual switches and descriptions, so several settings can be adjusted in one dialog. Rotation history highlights successes, waits and failures.
- F3 improves list and detail spacing, narrow-screen buttons, session metadata and per-Home index status to help identify missing indexes and outdated paths.
- F4 marks which steps support batch selection and which require individual previews. Results highlight retained items and failures. Shared Config places the automatic sync switch next to Save Prefs.
- Dialog buttons adapt to narrow terminals, and settings switches and status colors are clearer across themes.

### Fixed

- An older handoff could overwrite a newly saved default. Falling back from an unavailable default now preserves that preference.
- Consecutive quota failures could retry the same Home. Once the new connection shows real progress, later interruptions can use recovered Homes again.
- The footer now updates status text promptly and shows Help when space permits on narrow screens. Clipping long, styled text no longer breaks dialogs.
- F2 rolls back a recovery switch if saving fails. When two windows edit the same switch, F2 saves the value you chose.
- F4 clears the previous field’s input when a change of category or target selects another field.
- F4 now explains when Persistent support is unverified for target models and reports capability-check failures with safe descriptions.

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
