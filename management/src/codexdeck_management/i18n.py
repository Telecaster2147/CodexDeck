"""Shared bilingual (zh / en) strings for the CodexDeck management shell and F4 maintenance."""

from __future__ import annotations

import re

BRAILLE_SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧")

_PAGE_LABELS = {
    "zh": ("运行", "Home 与轮换", "会话库", "维护"),
    "en": ("Monitor", "Homes & Rotation", "Library", "Maintenance"),
}

_PAGE_TITLES = {
    "zh": ("F1 运行监控", "F2 Home 与轮换", "F3 会话库", "F4 系统维护"),
    "en": ("F1 Monitor", "F2 Homes & Rotation", "F3 Session Library", "F4 Maintenance"),
}

_MODE_LABELS = {
    "zh": {2: "Home 与轮换", 3: "会话库", 4: "维护"},
    "en": {2: "Homes", 3: "Library", 4: "Maintenance"},
}

SHELL = {
    "zh": {
        "browse_groups": ("Home · 浏览轮换组 (b)", "查看分组，不改变选组"),
        "filter_workspace": ("会话库: 搜索工作区 (/)", "聚焦工作区筛选输入框"),
        "open_storage": ("维护 · 存储分析 (d)", "打开存储页，按 r 分析"),
        "brand": "CODEXDECK",
        "metrics_wide": "会话 {sessions}  待处理 {pending}  异常 {issues}",
        "metrics_quota": "会话 {sessions} · 待 {pending}",
        "metrics_narrow": "会{sessions} 待{pending} 异{issues}",
        "quota_na": "5h —",
        "summary_fallback": "本地额度状态不可用 · F2 检查",
        "busy_notice": "已有管理任务正在进行",
        "running_count": "任务 {count}",
        "cancel_hint": "Ctrl+K 取消",
        "cancel_progress": "停止中，保留已提交结果",
        "cycle_page": "切页",
        "cancel_task": "停止任务",
        "quit_title": "任务仍在运行",
        "quit_stop": "停止可取消任务后退出",
        "quit_wait": "等任务结束后退出",
        "help_title": "管理面板控制说明",
        "help_subtitle": "底部栏显示当前页高频操作；这里汇总全局切页、F2–F4 快捷键与安全边界。",
        "palette_switch_title": "页面：{title}",
        "palette_switch_help": "切换到 {title}",
        "palette_next": ("下一页", "切换至右侧页面 (])"),
        "palette_prev": ("上一页", "切换至左侧页面 ([)"),
        "palette_cycle": ("循环切页", "按 F1 → F2 → F3 → F4 顺序切换 (Ctrl+G)"),
        "palette_cancel": ("停止本页任务", "取消本页可中断的后台任务 (Ctrl+K)"),
        "palette_help": ("管理面板快捷键帮助", "打开完整分组控制说明 (?)"),
        "default_page_hints": (
            ("Tab", "焦点", "tab"),
            ("Enter", "操作", "enter"),
            ("[]", "切页", "right_square_bracket"),
            ("?", "帮助", "question_mark"),
        ),
    },
    "en": {
        "brand": "CODEXDECK",
        "browse_groups": ("Home · Browse groups (b)", "View groups without changing rotation"),
        "filter_workspace": ("Library: Filter workspace (/)", "Focus workspace search input"),
        "open_storage": ("Maintenance · Storage (d)", "Open storage, then press r to scan"),
        "metrics_wide": "Sessions {sessions}  Pending {pending}  Issues {issues}",
        "metrics_quota": "Sess {sessions} · Pend {pending}",
        "metrics_narrow": "S{sessions} P{pending} !{issues}",
        "quota_na": "5h —",
        "summary_fallback": "Local quota unavailable · check F2",
        "busy_notice": "Management task already running",
        "running_count": "Tasks {count}",
        "cancel_hint": "Ctrl+K Cancel",
        "cancel_progress": "Stopping; committed results preserved",
        "cycle_page": "Cycle Page",
        "cancel_task": "Cancel Task",
        "quit_title": "Management tasks still running",
        "quit_stop": "Stop cancellable & exit",
        "quit_wait": "Wait & exit",
        "help_title": "MANAGEMENT CONTROLS",
        "help_subtitle": "Footer shows active page hints; full F2–F4 shortcuts and safety boundaries below.",
        "palette_switch_title": "Page: {title}",
        "palette_switch_help": "Switch to {title}",
        "palette_next": ("Next Page", "Switch to the next page (])"),
        "palette_prev": ("Previous Page", "Switch to the previous page ([)"),
        "palette_cycle": ("Cycle Page", "Cycle F1 -> F2 -> F3 -> F4 (Ctrl+G)"),
        "palette_cancel": ("Cancel Page Task", "Stop the current page's cancellable task (Ctrl+K)"),
        "palette_help": ("Management Controls Help", "Open grouped shortcut reference (?)"),
        "default_page_hints": (
            ("Tab", "Focus", "tab"),
            ("Enter", "Activate", "enter"),
            ("[]", "Pages", "right_square_bracket"),
            ("?", "Help", "question_mark"),
        ),
    },
}

HELP_SECTIONS = {
    "zh": (
        (
            "全局与切页",
            (
                ("F1–F4", "直接切换到 运行 / Home 与轮换 / 会话库 / 维护 页面。"),
                ("Alt+1..4", "F 键被拦截时切页。输入框若显示符号，改用 Ctrl+G。"),
                ("[ / ]", "向左 / 向右切换页面（输入框未获焦点时生效）。"),
                ("Ctrl+G", "按 F1 → F2 → F3 → F4 顺序循环切页。"),
                ("Ctrl+P", "打开命令面板，搜索切页命令及已打开页面的操作。"),
                ("Ctrl+K", "停止当前页可取消的后台任务（如预览或查询额度）。"),
                ("s / ?", "s 打开设置中心（主题/语言）；? 查看当前页引导与全部快捷键。"),
                ("Esc / q", "Esc 逐层返回，q 退出。输入框内用 Ctrl+Q 退出，字母和标点作为文本。"),
                ("Tab / Shift+Tab", "前后移动焦点。Enter 操作按钮或展开列表，↑↓ 选择，Space 勾选。"),
                ("PgUp / PgDn", "帮助和预览翻页。预览中 Tab 到确认按钮再按 Enter，输入框外按 r 重新预览。"),
            ),
        ),
        (
            "F2 · Home 与轮换",
            (
                ("j / k / ↑↓", "上下选择 Home；● 仅表示存在运行中的会话，[默认] 表示下次默认。"),
                ("r / W", "r 查当前标签额度；W 确认后查额并向未计时 Home 发 hi 唤醒 5h 窗口。"),
                ("R / w", "R 查此 Home 额度；w 确认后仅唤醒此 Home 的 5h 窗口。"),
                (", / . / o", "逗号和句号浏览相邻组，b 浏览全部，o 显示其他 Home。★ 表示生效组。"),
                ("b / + / a / e", "b 浏览，+ 建组，a 启用浏览组，e 编辑。g 的列表按 Enter 聚焦选组按钮，再按 Enter 保存。"),
                ("m / M", "m 加入或退出浏览组，M 选其他组加入。编辑时 Tab 切栏，空格勾选，用指定顺位排序。"),
                ("Enter / l / y", "Enter 打开详情，l 在列表与详情间切换，↑↓ 滚动，y 复制路径。"),
                ("d / c", "d 设为默认 Home；c 解除限额标记（清除本地限额/失败冷却）。"),
                ("n / x", "n 新建 Home；x 删除 Home（先归档或彻底删除，再输入名称确认）。"),
                ("t / g / h / i", "t 开关自动轮换；g 轮换组管理；h 轮换记录；i 环境与对齐（Auto 诊断）。"),
            ),
        ),
        (
            "F3 · 会话库",
            (
                ("↑↓ / j / k", "浏览列表或滚动详情。PgUp/PgDn 翻页，Ctrl+Home/End 跳到列表首尾。"),
                ("→ / ← / e / E", "→ 展开，再按进入首个子代理。← 收起。e 切换当前树，E 切换所有树。"),
                ("/ · Esc · r", "/ 筛选工作区。Enter 或 Esc 保留筛选并回表。r 刷新索引。"),
                ("Space / a / A / u", "Space 或 Ctrl+Space 勾选，a 加选本屏，A 选全部匹配（含折叠项），u 清空。"),
                ("各 Home 同步状态", "Enter 进入详情，Tab 到同步状态后按 Enter 展开或收起，Esc 回表。"),
                ("p / o", "p 预览按行/树操作（默认删除选中会话）；o 窄屏展开选项；全局清理请去 F4。"),
                ("y / Y", "y 复制会话 ID；Y 复制终端恢复命令。"),
            ),
        ),
        (
            "F4 · 维护与安全边界",
            (
                ("r / p / o", "r 重扫，p 预览已勾选步骤，o 预览当前工具。输入历史 ID 后按 Enter 预览。"),
                ("c", "开关共享配置。↑↓ 或 j/k 选字段，Tab 切控件，编辑框按 Enter 预览，PgUp/PgDn 核对。"),
                ("d / Esc", "d 打开存储，r 分析，Tab 到日志列表，↑↓ 选择，Enter 预览。Esc 返回工具。"),
                ("预览先行", "所有写操作先预览受影响范围、阻塞项与 CLI；分页历史仅是缓存，不删对话。"),
                ("后台任务", "切页保留进行中的任务；会话需在另一终端手动启动。"),
            ),
        ),
    ),
    "en": (
        (
            "Global & Navigation",
            (
                ("F1–F4", "Jump directly to Monitor / Homes & Rotation / Library / Maintenance."),
                ("Alt+1..4", "Use when F-keys are captured. If an input receives symbols, use Ctrl+G."),
                ("[ / ]", "Switch to previous / next page (when not typing in an Input)."),
                ("Ctrl+G", "Cycle pages F1 -> F2 -> F3 -> F4."),
                ("Ctrl+P", "Search page shortcuts and actions on pages opened so far."),
                ("Ctrl+K", "Cancel a cancellable task on the current page."),
                ("s / ?", "s opens Settings (theme/lang); ? shows current page guide + shortcuts."),
                ("Esc / q", "Esc goes back one level. Quit with q or use Ctrl+Q while editing text."),
                ("Tab / Shift+Tab", "Move forward or back. Enter activates a button or opens a list, ↑↓ select, Space toggles."),
                ("PgUp / PgDn", "Page through help and previews. Tab to confirmation and press Enter. Retry a plan with r outside text fields."),
            ),
        ),
        (
            "F2 · Homes & Rotation",
            (
                ("j / k / ↑↓", "Move selection. ● marks running sessions only; [default] marks launch default."),
                ("r / W", "r check group/displayed quota; W confirms before waking eligible 5h windows."),
                ("R / w", "R check selected Home; w confirms before waking selected Home's 5h window."),
                (", / . / o", "Browse adjacent groups with comma or period, b lists all, o shows other Homes. ★ marks the active group."),
                ("b / + / a / e", "b browse, + create, a activate, e edit. In the g list press Enter to focus the group button, then Enter to save."),
                ("m / M", "m joins or leaves the displayed group. M picks a group to join. In the editor Tab changes panes, Space marks members, Move to sets position."),
                ("Enter / l / y", "Enter opens details. l swaps table and details, ↑↓ scroll, y copies the path."),
                ("d / c", "d set default Home; c Clear Limit (reset local limit/error cooldown marker)."),
                ("n / x", "n New Home; x Remove Home (choose Archive or Purge, then confirm name)."),
                ("t / g / h / i", "t toggle rotation; g Groups; h History (global bar); i Auto Info & alignment."),
            ),
        ),
        (
            "F3 · Session Library",
            (
                ("↑↓ / j / k", "Move through rows or scroll details. PgUp/PgDn page, Ctrl+Home/End jump to the first or last row."),
                ("→ / ← / e / E", "→ expands, then enters the first child. ← folds. e toggles one branch and E toggles all."),
                ("/ · Esc · r", "/ filters workspaces. Enter or Esc keeps the filter and returns to the table. r refreshes the index."),
                ("Space / a / A / u", "Space or Ctrl+Space toggles a row, a adds visible rows, A selects all matches including folded rows, u clears."),
                ("Per-Home Sync Status", "Enter opens details. Tab to sync status, Enter toggles it, Esc returns to the table."),
                ("p / o", "p preview row/tree op (Delete selected by default); o toggle narrow options; use F4 for global cleanup."),
                ("y / Y", "y copy session ID; Y copy resume command."),
            ),
        ),
        (
            "F4 · Maintenance & Safety",
            (
                ("r / p / o", "r rescans, p previews checked steps and o previews the current tool. Enter previews a history ID."),
                ("c", "Toggle Shared Config. ↑↓ or j/k select a field, Tab moves, Enter previews an edit and PgUp/PgDn scroll."),
                ("d / Esc", "d opens Storage, r scans. Tab to logs, ↑↓ select, Enter previews. Esc returns to Tools."),
                ("Preview first", "All mutations inspect scope, blockers & CLI first; pagination history is cache only and never deletes chats."),
                ("Background tasks", "Tasks persist across page switches; launch sessions externally."),
            ),
        ),
    ),
}

OP_LABELS = {
    "zh": {
        "clean": "停止空闲后台服务",
        "sync": "合并并共享会话目录",
        "align": "补齐跨 Home 会话索引",
        "vacuum": "压缩数据库释放空间",
        "dedup-installs": "去重安装文件",
        "delete": "删除选中会话",
        "prune": "默认清理 4 类（评审/旁聊/归档/缺文件）",
        "prune-reviews": "仅清理自动评审",
        "prune-sidechats": "仅清理旁聊",
        "prune-archived": "仅清理已归档会话",
        "prune-ghosts": "仅清理缺文件索引",
        "prune-empty": "清理空会话（保留最近 24 小时）",
        "prune-subagents": "清理选中树的子代理",
        "repair-spawn-index": "修复选中树子代理索引",
        "history-stats": "查看历史占用",
        "prune-history": "清理重复历史缓存（不删聊天记录）",
        "restore-history": "按 UUID 恢复单会话历史缓存",
        "recover": "完成中断的删除",
    },
    "en": {
        "clean": "Stop Idle Daemons",
        "sync": "Merge & Share Sessions",
        "align": "Align Cross-Home Indexes",
        "vacuum": "Compact DBs (Vacuum)",
        "dedup-installs": "Deduplicate Installs",
        "delete": "Delete selected",
        "prune": "Default prune (4 types)",
        "prune-reviews": "Prune reviews only",
        "prune-sidechats": "Prune side chats only",
        "prune-archived": "Prune archived only",
        "prune-ghosts": "Prune missing-file entries",
        "prune-empty": "Prune Empty (24h Grace)",
        "prune-subagents": "Prune selected subagents",
        "repair-spawn-index": "Repair subagent index",
        "history-stats": "Check History Usage",
        "prune-history": "Prune duplicate history cache (keeps chats)",
        "restore-history": "Restore history cache by UUID",
        "recover": "Finalize Interrupted Deletions",
    },
}

OP_DESCRIPTIONS = {
    "zh": {
        "prune": "删除自动评审、旁聊、已归档会话、缺文件记录（保留 24h 内空会话）",
        "prune-reviews": "仅删除 Guardian Review 自动评审记录",
        "prune-sidechats": "仅删除 Side Chat 旁聊记录",
        "prune-archived": "仅永久删除已归档会话",
        "prune-ghosts": "仅移除找不到会话正文的索引记录",
        "prune-subagents": "删除子代理及附属评审，保留主会话",
        "repair-spawn-index": "补齐子代理关系和缺失的分页历史缓存",
        "delete": "删除勾选项，未勾选时删除当前行",
        "clean": "停止空闲 Codex 后台进程与残留 daemon，不影响活动终端",
        "sync": "链接子 Home 会话目录至主 Home 并合并缺失文件与索引",
        "align": "补齐索引、别名、路径与 Goal，解决跨 Home 不可见",
        "vacuum": "整理并回收 SQLite 空闲页（需先确保无活跃客户端）",
        "dedup-installs": "以硬链接合并重复安装包以回收磁盘空间",
        "history": "仅在 sync 或 align 时可用；补齐全部子代理分页历史缓存（耗时较长）",
        "history-stats": "只读检查分页历史缓存、内嵌图片记录和数据库空闲页，不修改聊天",
        "prune-history": "仅清理已验证的冷分页历史缓存副本，保留主 Home 和完整来源，绝不删聊天记录",
        "restore-history": "选择目标 Home 并输入完整会话 UUID，重建该会话的分页历史缓存",
        "recover": "核对中断的会话删除记录并收尾剩余索引",
    },
    "en": {
        "prune": "Delete reviews, side chats, archives and missing-file records",
        "prune-reviews": "Delete automatic Guardian Review records only",
        "prune-sidechats": "Delete Side Chat conversations only",
        "prune-archived": "Permanently delete archived sessions only",
        "prune-ghosts": "Remove index entries with missing session files only",
        "prune-subagents": "Delete subagents and attached reviews. Keep roots",
        "repair-spawn-index": "Restore subagent links and missing pagination history cache",
        "delete": "Delete checked rows or the current row if none are checked",
        "clean": "Stop idle Codex daemons & background workers; keeps active terminals",
        "sync": "Link sub-Home session dirs to main Home and merge files & indexes",
        "align": "Backfill missing indexes, names, paths & Goals across Homes",
        "vacuum": "Compact SQLite DBs to reclaim free pages (requires idle Homes)",
        "dedup-installs": "Hardlink duplicate Codex installs to reclaim disk space",
        "history": "Active only with sync or align; backfills all subagent pagination cache (slower scan)",
        "history-stats": "Inspect pagination cache, embedded image records and free pages (read-only)",
        "prune-history": "Clean verified cold pagination cache copies only; keeps main Home & never deletes chats",
        "restore-history": "Select a target Home and enter the full session UUID to rebuild its pagination cache",
        "recover": "Review interrupted session deletions and finalize eligible indexes",
    },
}

STATE_LABELS = {
    "zh": {
        "已完成": "已完成",
        "已阻塞": "已阻塞",
        "未执行": "未执行",
        "执行中": "执行中",
        "部分完成或失败": "部分完成或失败",
    },
    "en": {
        "已完成": "Done",
        "已阻塞": "Blocked",
        "未执行": "Skipped",
        "执行中": "Running",
        "部分完成或失败": "Partial / Failed",
    },
}

MAINT = {
    "zh": {
        "all_homes": "全部 Home",
        "tab_tools": "维护工具",
        "tab_config": "共享配置",
        "scope_title": "目标范围",
        "scope_hint": "选择目标 Home 或全部 Home。按 r 重扫；按 o 预览当前焦点任务，勾选多项后按 p 批量预览。",
        "rescan": "重新扫描",
        "tasks_title": "维护任务清单",
        "group_cleanup": "日常清理与空间回收",
        "group_sync": "跨 Home 共享与索引",
        "group_recovery": "异常恢复",
        "combo_title": "维护任务清单",
        "combo_hint": "勾选可批量执行的步骤后按 p 预览；也可直接点击每项右侧「预览」或按 o 单步预览。",
        "sync_main": "主 Home 是同步来源。请选择其他 Home 或全部 Home 作为目标。",
        "sync_source": "同步来源",
        "sync_target": "同步目标",
        "history_label": "└ 全量补齐子代理分页历史",
        "preview_step_btn": "预览",
        "history_stats_btn": "查看历史占用",
        "preview_combo": "预览已勾选步骤 ({count})",
        "preview_single": "预览当前项 o",
        "single_title": "当前步骤 · 按 o 预览",
        "history_thread": "会话 UUID",
        "history_thread_placeholder": "输入完整会话 UUID…",
        "history_restore_scope": "请选择目标 Home，并输入完整的会话 UUID。",
        "step_guide_title": "当前步骤说明与安全边界",
        "step_guide_safety_default": "只读预览先行：预览只检查范围与阻塞项，确认后才会写入或删除。",
        "step_guide_safety_history": "安全边界：分页历史仅是 SQLite 检索缓存，清理或恢复缓存绝不删除原始聊天记录。",
        "step_guide_safety_combo": "可勾选多步按顺序批量预览（clean → sync → align → vacuum）；任一步受阻即停止，已完成步骤保留。",
        "step_guide_safety_prune": "安全边界：仅清理指定类别，24h 内新建空会话受保护；删除共享正文会影响关联 Home。",
        "step_guide_safety_sync": "安全边界：合并后子 Home 会话目录链接至主 Home；仅当勾选或选中 sync/align 时才可开启全量补历史。",
        "step_guide_cli_pending": "请选择非主 Home 或填写完整 UUID 以生成等价 CLI 命令。",
        "summary_title": "上次维护摘要",
        "summary_empty": "暂无本地维护记录。所有操作在预览确认前均为只读，不会改动磁盘。",
        "last_run_heading": "上次维护记录",
        "env_title": "集成与环境状态",
        "env_loading": "正在检测编辑器 CLI 集成状态…",
        "preview_cancelled": "已取消预览。",
        "preview_blocked": "预览受阻，请查看阻塞原因后重试。",
        "preview_ready": "预览已完成。",
        "preview_readonly": "只读预览已完成。",
        "preview_noop": "预览已完成：当前没有可执行的目标。",
        "preview_return": "已完成检查。请返回此页重新预览。",
        "task_execute": "执行维护",
        "task_preview": "预览维护",
        "task_scan": "扫描维护范围",
        "previewing": "正在预览…",
        "task_busy": "有任务正在运行，请在完成后重新预览。",
        "select_step": "请至少勾选一个批量维护步骤（或直接预览单项任务）。",
        "checked_ok": "已核对",
        "result_deleted": "已删除",
        "result_saved": "已回收字节",
        "remaining_candidates": "回读剩余候选",
        "remaining_confirmed": "回读发现目标仍存在",
        "result_retained": "保留原目录",
        "session_fallback": "会话",
        "failed_fallback": "失败",
        "footer_hints": (
            ("r", "重扫", "r"),
            ("p", "预览勾选", "p"),
            ("o", "预览当前", "o"),
            ("c", "共享配置", "c"),
            ("Tab", "焦点", "tab"),
            ("?", "帮助", "question_mark"),
        ),
        "config_footer_hints": (
            ("c", "维护工具", "c"),
            ("r", "刷新", "r"),
            ("Tab", "焦点", "tab"),
            ("Esc", "返回", "escape"),
            ("?", "帮助", "question_mark"),
        ),
        "palette_rescan": ("F4 维护：重新扫描范围", "重新扫描受管 Home 列表 (r)"),
        "palette_combo": ("F4 维护：预览已勾选步骤", "预览当前勾选的组合维护步骤 (p)"),
        "palette_single": ("F4 维护：预览当前焦点任务", "预览当前焦点所在的维护任务 (o)"),
        "palette_config_sync": ("维护 · 配置同步", "切换到共享配置子页 (c)"),
        # PlanScreen
        "plan_title": "预览受影响范围",
        "badge_blocked": "[受阻]",
        "badge_readonly": "[只读预览]",
        "badge_noop": "[无需执行]",
        "badge_confirm": "[需 ID 确认]",
        "badge_ready": "[就绪]",
        "summary_steps": "步骤 {count}",
        "summary_homes": "Home {count} 个",
        "summary_targets": "目标 {count} 项",
        "summary_files": "实际文件 {count} 个",
        "summary_reclaim": "预计回收 {size}",
        "blockers_title": "[阻塞] 存在阻止执行的问题，请解决后重新预览",
        "protected_title": "[保护与提示] 受保护项与安全边界",
        "clean_warning": "执行前请退出会使用这些后台服务的桌面和远端客户端。",
        "empty_readonly_note": "当前没有满 24 小时且可安全清理的空会话（24h 内新建空会话受保护）。",
        "noop_note": "当前预览没有可执行目标，无需确认执行。",
        "phrase_prompt": "输入唯一短 ID {phrase} 以确认删除主会话：",
        "phrase_input": "确认 ID",
        "phrase_locked": "[锁定]",
        "phrase_unlocked": "[已解锁]",
        "btn_cancel": "返回",
        "btn_retry": "重新预览",
        "btn_apply": "确认执行",
        "cli_prefix": "等价命令",
        "cli_preview_prefix": "预览命令",
        "cli_exec_prefix": "执行命令",
        "home_unknown": "Home 未知",
    },
    "en": {
        "all_homes": "All Homes",
        "tab_tools": "Maintenance Tools",
        "tab_config": "Shared Config",
        "scope_title": "Scope",
        "scope_hint": "Choose Homes, then press r to rescan, o to preview focused task, or check steps and press p.",
        "rescan": "Rescan",
        "tasks_title": "Maintenance Task List",
        "group_cleanup": "Cleanup & Space",
        "group_sync": "Cross-Home Sync & Index",
        "group_recovery": "Recovery",
        "combo_title": "Maintenance Task List",
        "combo_hint": "Check steps for batch preview (p), or click Preview / press o on any single task.",
        "sync_main": "The main Home is the sync source. Select another Home or All Homes.",
        "sync_source": "Sync source",
        "sync_target": "Sync target",
        "history_label": "└ Backfill full subagent pagination history",
        "preview_step_btn": "Preview",
        "history_stats_btn": "Check Usage",
        "preview_combo": "Preview Selected ({count})",
        "preview_single": "Preview Focused o",
        "single_title": "Focused Step · o to preview",
        "history_thread": "Session UUID",
        "history_thread_placeholder": "Enter full session UUID…",
        "history_restore_scope": "Select a target Home and enter the full session UUID.",
        "step_guide_title": "Current Step & Safety",
        "step_guide_safety_default": "Preview-first: preview inspects scope & blockers only; nothing mutates until confirmed.",
        "step_guide_safety_history": "Safety: pagination history is only a local SQLite search cache; original chats are never deleted.",
        "step_guide_safety_combo": "Check multiple steps to run in order (clean -> sync -> align -> vacuum); stops on failure while keeping prior steps.",
        "step_guide_safety_prune": "Safety: prunes selected categories only (24h empty sessions protected); deleting shared files affects linked Homes.",
        "step_guide_safety_sync": "Safety: links sub-Home session dirs to main Home; full history backfill unlocks only when sync or align is active.",
        "step_guide_cli_pending": "Choose a sub-Home or enter a valid UUID to show the equivalent CLI command.",
        "summary_title": "Last Run Summary",
        "summary_empty": "No maintenance runs recorded yet. All previews are strictly read-only.",
        "last_run_heading": "Last Maintenance Run",
        "env_title": "Environment & Integrations",
        "env_loading": "Checking editor CLI integrations…",
        "preview_cancelled": "Preview cancelled.",
        "preview_blocked": "Preview blocked; resolve blockers before applying.",
        "preview_ready": "Preview ready.",
        "preview_readonly": "Read-only preview ready.",
        "preview_noop": "Preview complete: no actionable targets.",
        "preview_return": "Preview finished; return to this page to review.",
        "task_execute": "Execute Maintenance",
        "task_preview": "Preview Maintenance",
        "task_scan": "Scan Maintenance Scope",
        "previewing": "Previewing…",
        "task_busy": "Another task is running; wait until it finishes.",
        "select_step": "Check at least one batch step (or preview a single task directly).",
        "checked_ok": "verified",
        "result_deleted": "deleted",
        "result_saved": "bytes reclaimed",
        "remaining_candidates": "Candidates remaining on recheck",
        "remaining_confirmed": "Confirmed target still present",
        "result_retained": "Retained dir",
        "session_fallback": "session",
        "failed_fallback": "failed",
        "footer_hints": (
            ("r", "Rescan", "r"),
            ("p", "Preview Checked", "p"),
            ("o", "Preview Focused", "o"),
            ("c", "Shared Config", "c"),
            ("Tab", "Focus", "tab"),
            ("?", "Help", "question_mark"),
        ),
        "config_footer_hints": (
            ("c", "Tools", "c"),
            ("r", "Refresh", "r"),
            ("Tab", "Focus", "tab"),
            ("Esc", "Back", "escape"),
            ("?", "Help", "question_mark"),
        ),
        "palette_rescan": ("F4 Maintenance: Rescan Scope", "Rescan managed Homes (r)"),
        "palette_combo": ("F4 Maintenance: Preview Selected Steps", "Preview checked batch pipeline (p)"),
        "palette_single": ("F4 Maintenance: Preview Focused Task", "Preview focused single tool (o)"),
        "palette_config_sync": ("Maintenance · Config sync", "Switch to Shared Config sub-tab (c)"),
        # PlanScreen
        "plan_title": "Preview Impact & Scope",
        "badge_blocked": "[BLOCKED]",
        "badge_readonly": "[READ-ONLY]",
        "badge_noop": "[NO ACTION]",
        "badge_confirm": "[CONFIRM ID]",
        "badge_ready": "[READY]",
        "summary_steps": "{count} step(s)",
        "summary_homes": "{count} Home(s)",
        "summary_targets": "{count} target(s)",
        "summary_files": "{count} file(s)",
        "summary_reclaim": "Reclaim {size}",
        "blockers_title": "[BLOCKED] Resolve these issues before applying",
        "protected_title": "[PROTECTED] Protected items & safety notices",
        "clean_warning": "Quit desktop or remote clients using these daemons before applying.",
        "empty_readonly_note": "No empty sessions past the 24h grace period (recent empty sessions are protected).",
        "noop_note": "No actionable targets in this preview; nothing to apply.",
        "phrase_prompt": "Type short ID {phrase} to confirm main session deletion:",
        "phrase_input": "Confirm ID",
        "phrase_locked": "[Locked]",
        "phrase_unlocked": "[Unlocked]",
        "btn_cancel": "Back",
        "btn_retry": "Re-preview",
        "btn_apply": "Apply",
        "cli_prefix": "CLI",
        "cli_preview_prefix": "Preview CLI",
        "cli_exec_prefix": "Execute CLI",
        "home_unknown": "Unknown Home",
    },
}


def normalize_lang(lang: str | None) -> str:
    return "en" if lang == "en" else "zh"


def page_labels(lang: str) -> tuple[str, str, str, str]:
    return _PAGE_LABELS[normalize_lang(lang)]


def page_titles(lang: str) -> tuple[str, str, str, str]:
    return _PAGE_TITLES[normalize_lang(lang)]


def mode_label(page: int, lang: str) -> str:
    return _MODE_LABELS[normalize_lang(lang)].get(page, "CODEXDECK")


def op_label(op: str, lang: str) -> str:
    return OP_LABELS[normalize_lang(lang)].get(op, op)


def op_description(op: str, lang: str) -> str:
    return OP_DESCRIPTIONS[normalize_lang(lang)].get(op, "")


def prune_hint(lang: str, selected: bool) -> str:
    if normalize_lang(lang) == "en":
        return ("Selected Home + shared copies · prune" if selected else "All Homes · codex-s prune -e")
    return "所选 Home 及共享副本 · prune" if selected else "全部 Home · codex-s prune -e"


def state_label(state: str, lang: str) -> str:
    return STATE_LABELS[normalize_lang(lang)].get(state, state)


def translate_integrations(raw: str, lang: str) -> list[tuple[bool, str]]:
    """Parse backend.integrations() into (available, localized_text) lines."""
    norm = normalize_lang(lang)
    parts = [part.strip() for part in raw.split("·") if part.strip()]
    items: list[tuple[bool, str]] = []
    for part in parts:
        if match := re.match(r"在\s+(\S+)\s+管理其 Codex 配置", part):
            editor = match.group(1)
            items.append((
                True,
                f"已检测到编辑器 CLI（{editor}）：可直接管理对应 Codex 配置"
                if norm == "zh"
                else f"Editor CLI detected ({editor}): ready for Codex configuration",
            ))
        elif "未检测到编辑器命令" in part:
            items.append((
                False,
                "未检测到编辑器命令（code / codium / cursor）"
                if norm == "zh"
                else "No editor CLI detected (code / codium / cursor)",
            ))
        else:
            items.append((True, part))
    return items
