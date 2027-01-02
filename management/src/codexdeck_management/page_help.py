"""Contextual 3-step quick guides for unified ? help and legacy page dialogs."""

from textual.binding import Binding
from textual.containers import VerticalScroll

from .i18n import normalize_lang, op_description, op_label
from .panel_common import ChoiceDialog

ROTATION_ON_LIMIT = (
    "修改设置不会切换运行中的窗口。主会话额度耗尽时，若默认 Home 与当前不同且在启动组内可用，Auto 会优先尝试它，"
    "否则按该组最新保存的顺序从当前 Home 的下一位开始。",
    "Open windows keep their Home. On a quota limit, Auto first tries a different saved default "
    "if eligible in the launch group. Otherwise it follows the latest saved order from the next Home.",
)

PAGE_GUIDES = {
    1: {
        "zh": (
            "F1 · 运行监控快速上手（3 步）",
            (
                ("1. 外部启动", "在另一个终端运行 codex 或 codex-auto；CodexDeck 仅只读监控，不接管窗口。"),
                ("2. 查状态定位", "↑↓/jk 选会话，1 看动态、2 看命令输出；! 跳到待处理，y 复制 cwd 与源终端定位。"),
                ("3. 切页管理", "F2 管理多 Home 与自动轮换，F3 查找与恢复历史会话，F4 清理空间与同步共享配置。"),
            ),
        ),
        "en": (
            "F1 · Monitor Quick Guide (3 Steps)",
            (
                ("1. Launch", "Start codex or codex-auto in another terminal; CodexDeck monitors read-only without hijacking."),
                ("2. Inspect", "Use ↑↓/jk to select, 1 Activity, 2 Output; ! jumps to pending, y copies cwd & terminal clues."),
                ("3. Switch", "F2 manages Homes & auto-rotation, F3 searches/resumes history, F4 runs maintenance & shared config."),
            ),
        ),
    },
    2: {
        "zh": (
            "F2 · Home 与轮换快速上手（3 步）",
            (
                ("1. 新建并登录", "按 n 在 ~/.multicodex 下新建 Home，再到终端执行 CODEX_HOME=~/.multicodex/<name> codex login。"),
                (
                    "2. 建组与轮换",
                    "按 g 创建或编辑轮换组（★ 标出当前生效轮换组，● 标出有会话运行中的 Home），"
                    "按 t 开关自动轮换。" + ROTATION_ON_LIMIT[0],
                ),
                ("3. 查额与唤醒", "r 查本页额度（只探测）；W 唤醒 5h 窗口（先确认再发一条 hi 提前开启 5h 倒计时）；R/w 针对当前行。"),
            ),
        ),
        "en": (
            "F2 · Homes & Rotation Quick Guide (3 Steps)",
            (
                ("1. Create Home", "Press n to create an isolated Home under ~/.multicodex, then run CODEX_HOME=~/.multicodex/<name> codex login."),
                (
                    "2. Group & ★",
                    "Press g to create/edit groups (★ marks active rotation group, ● marks running "
                    "Home). Press t to toggle auto-rotation. " + ROTATION_ON_LIMIT[1],
                ),
                ("3. Probe / Wake", "r probes quota read-only; W wakes the 5h window (confirms before sending hi to start 5h timer); R/w target current Home."),
            ),
        ),
    },
    3: {
        "zh": (
            "F3 · 会话库快速上手（3 步）",
            (
                ("1. 筛选与恢复", "按分类、工作区（/）和 Home 筛选；↑↓/jk 移动，→/← 或 e 展开子代理，Y 复制恢复命令。"),
                ("2. 按行操作", "删除用勾选行或光标行。树操作看光标所在树，取消限定会扩大范围。空会话未勾选时处理全部匹配。按 p 核对。"),
                ("3. 全局去 F4", "跨 Home 同步、补齐索引或按类别批量清理，请按 F4 到系统维护统一预览执行。"),
            ),
        ),
        "en": (
            "F3 · Session Library Quick Guide (3 Steps)",
            (
                ("1. Find & Resume", "Filter by category, workspace (/), and Home; ↑↓/jk browse, →/← or e expand subagents, Y copies resume command."),
                ("2. Row Actions", "Delete uses checked rows or the cursor. Tree actions use the cursor tree unless unrestricted. Empty cleanup without checks covers all matches. Preview with p."),
                ("3. Global -> F4", "For cross-Home sync, index alignment, or category-wide cleanup, press F4 to open Maintenance."),
            ),
        ),
    },
    4: {
        "zh": (
            "F4 · 系统维护与共享配置快速上手（3 步）",
            (
                ("1. 选范围与任务", "选 Home 后勾选步骤或单步预览。按 d 打开独立的存储分析，再按 r 统计全部受管 Home。"),
                ("2. 先预览再做", "所有写操作先预览受影响 Home、阻塞项与等价 CLI 命令；核对无误后再确认执行。"),
                ("3. 共享配置 c", "按 c 切到共享配置：默认只显示已设/冲突/部分项；冲突先选来源 Home 并预览，再确认写入全部 Home。"),
            ),
        ),
        "en": (
            "F4 · Maintenance & Shared Config Quick Guide (3 Steps)",
            (
                ("1. Scope & Tasks", "Pick Homes and preview steps. Press d for Storage, then r to analyze all managed Homes."),
                ("2. Preview First", "Every mutation previews affected Homes, blockers, and equivalent CLI commands before applying."),
                ("3. Config Sync", "Press c for Shared Config: shows set/conflict/partial fields by default; pick conflict source, preview, then apply."),
            ),
        ),
    },
}


def page_guide_sections(
    page_number: int, lang: str = "zh"
) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    """Return the 3-step quick-guide section for the active Dashboard page."""
    norm = normalize_lang(lang)
    entry = PAGE_GUIDES.get(page_number)
    if entry is None:
        return ()
    return (entry[norm],)

CATEGORIES = {
    "main": ("主会话和它创建的子代理，按 e 展开当前树", "Main sessions with their subagents. Press e to expand"),
    "all": ("除空会话外的所有分类，按列表显示", "Flat list of all categories except empty sessions"),
    "empty": ("仅初始化、没有对话回合的记录，最近 24 小时受保护", "No conversation turns. The newest 24 hours are protected"),
    "archived": ("归档后仍保存的会话", "Sessions retained after archiving"),
    "review": ("Guardian Review 自动审查记录", "Automatic Guardian Review records"),
    "sidechat": ("从会话发起的独立旁聊", "Side conversations linked to a session"),
    "ghost": ("有索引，但找不到对应正文文件", "Index entry without its session file"),
    "fork_ancestor": ("仍被分支会话依赖的来源记录", "Source records needed by forks"),
    "other": ("没有归入上述类型的索引记录", "Other indexed records"),
    "unindexed": ("有正文，缺少索引，先预览补齐会话索引", "File without an index. Preview Align session indexes"),
}


class GuideDialog(ChoiceDialog):
    """Open long explanations at the first line, with keyboard scrolling."""

    BINDINGS = [
        *ChoiceDialog.BINDINGS,
        Binding("j", "scroll_down", show=False),
        Binding("k", "scroll_up", show=False),
        Binding("q", "cancel", show=False),
    ]

    def __init__(self, title, detail, *, tone="default"):
        super().__init__(title, detail, tone=tone)
        self._initial_focus = ".quota-dialog-body"

    def on_mount(self):
        super().on_mount()
        self.call_after_refresh(self.query_one(VerticalScroll).scroll_home, animate=False)

    def action_scroll_down(self):
        self.query_one(VerticalScroll).scroll_relative(y=1, animate=False, immediate=True)

    def action_scroll_up(self):
        self.query_one(VerticalScroll).scroll_relative(y=-1, animate=False, immediate=True)


def category_hint(key, lang):
    return CATEGORIES.get(key, ("", ""))[lang == "en"]


def show_quota_help(page):
    lang_attr = getattr(page, "_lang", "zh")
    lang = lang_attr() if callable(lang_attr) else lang_attr
    en = lang == "en"
    if en:
        title = "F2 · Homes & Auto-Rotation"
        lines = [
            "3-step onboarding",
            "1. Create & log in a Home · Press n to create an isolated Home under ~/.multicodex, then run `CODEX_HOME=~/.multicodex/<name> codex login` in a terminal.",
            "2. Create & select a rotation group · Press g to create, edit, or select a group (★ marks active group, ● marks running Home). Press t to toggle auto-rotation.",
            "3. Launch via `codex-auto` · Start Codex with `codex-auto` in your working terminal.",
            ROTATION_ON_LIMIT[1],
            "",
            "Probe Quota (r) vs. Wake 5h Window (W)",
            "· Browse with comma and period. ★ marks the active group; ● marks running Homes. Choose Activate to switch the saved group.",
            "· r and W use the displayed tab. R and w target one Home only. w asks before sending hi.",
            "· b browses groups, + creates, a activates, e edits. m changes membership, M joins another group. o shows other Homes.",
            "· Probe Quota (r): Probes remaining 5h and weekly quota without sending any message.",
            "· Wake 5h Window (W): Codex's 5h rolling window starts only after a Home's first message. W probes quota and sends a `hi` message to eligible Homes with an unstarted 5h window to start their countdown early (asks confirmation first; may use a small amount of quota).",
            "",
            "Other shortcuts",
            "· d: Set selected Home as next launch default · c: Clear limit marker",
            "· h: View rotation history · i: View Auto info, env overrides & alignment",
        ]
    else:
        title = "F2 · Home 管理与自动轮换"
        lines = [
            "三步上手",
            "1. 新建并登录 Home · 按 n 在 ~/.multicodex 下新建独立 Home，再到终端执行 `CODEX_HOME=~/.multicodex/<name> codex login` 完成登录。",
            "2. 创建并选择轮换组 · 按 g 创建、排序或选择轮换组（★ 标出当前生效轮换组，● 标出运行中的 Home），按 t 开关自动轮换。",
            "3. 用 `codex-auto` 启动 · 在工作终端用 `codex-auto` 启动会话。",
            ROTATION_ON_LIMIT[0],
            "",
            "查额度 (r) 与唤醒 5h 窗口 (W)",
            "· 点标签或按逗号和句号键浏览。★ 标出当前生效组，● 标出运行中的 Home；点击「启用本组」才切换。",
            "· r 和 W 作用于当前标签。R 只查选中行，w 确认后仅尝试唤醒选中行。",
            "· b 浏览，+ 建组，a 启用，e 编辑，m 加入或退出，M 加入其他组，o 显示其他 Home。",
            "· 查额度 (r)：仅探测 5h 与周剩余额度，不发送任何消息。",
            "· 唤醒 5h 窗口 (W)：Codex 的 5h 滚动窗口从收到首条消息时才开始计时。W 会先确认，再向符合条件的未计时 Home 发送一条 `hi` 提前开启 5h 窗口（会消耗少量额度）。",
            "",
            "常用操作",
            "· d：设为下次默认 Home · c：解除限额标记",
            "· h：查看轮换记录 · i：查看环境与对齐信息",
        ]
    page.app.push_screen(GuideDialog(title, "\n".join(lines)))


def show_page_help(page, operations, categories=None):
    lang = page._lang
    en = lang == "en"
    if categories:
        title = "F3 · Find and manage conversations" if en else "F3 · 查找、恢复和删除会话"
        lines = [
            "1. Filter by workspace and Home. Press Y to copy a resume command; press Enter for details, Tab to Sync / Index Status and press Enter in the inspector to check per-Home alignment.",
            "2. Delete uses checked rows or the cursor. Tree actions use the cursor tree unless unrestricted. Empty cleanup without checks covers all matches. Preview with p.",
            "3. For child agents open Opts (o on narrow screens) → Subagents. Preview with p. Global sync or category cleanup lives in F4 Maintenance.",
            "Shared files affect multiple Homes.",
            "", "View filters",
        ] if en else [
            "1. 用工作区和 Home 找会话。按 Y 复制恢复命令到工作终端运行；详情区「各 Home 同步状态 / 索引状态」可展开查看对齐情况。",
            "2. 删除用勾选行或光标行。树操作看光标所在树，取消限定会扩大范围。空会话未勾选时处理全部匹配。按 p 核对。",
            "3. 要一起删除子代理，勾「含子代理」（窄屏点「选项」或按 o）。按 p 预览后确认。跨 Home 同步与全局清理请去 F4。",
            "删除共享正文会影响关联 Home。",
            "", "顶部分类 · 控制列表显示",
        ]
        lines.extend(f"{label} · {category_hint(key, lang)}" for label, key in categories)
    else:
        title = "F4 · Maintain Homes and storage" if en else "F4 · 整理服务、会话目录与磁盘空间"
        lines = [
            "1. Select a Home or all Homes. Rescan with r.",
            "2. Pick steps in the unified task list: preview a single step or press p to preview checked steps in order (full history only applies to Sync/Align).",
            "3. Press c for Shared Config: focuses set, conflict, and partial fields by default; pick a conflict source Home, preview, then apply.",
            "Storage (d) · Press r to scan all managed Homes. Enter reviews one eligible log DB. Esc returns to Tools.",
            "Review shared Homes and blockers before applying.",
        ] if en else [
            "1. 先选目标 Home 或全部 Home。按 r 重扫。",
            "2. 在统一维护清单勾选步骤或单步预览，按 p 顺序预览勾选项（全量补历史仅对同步与补索引生效）。",
            "3. 按 c 切到共享配置：默认聚焦已设/冲突/部分项；冲突先选来源 Home 并预览，再确认写入全部 Home。",
            "存储分析 d · 按 r 分析全部受管 Home，Enter 预览一个符合条件的日志库，Esc 返回工具。",
            "执行前检查共享范围、阻塞项与等价 CLI 命令。",
        ]
    lines.extend(["", "Actions" if en else "操作下拉框 · 选中后先预览"])
    lines.extend(f"{op_label(op, lang)} · {op_description(op, lang)}" for op in operations)
    page.app.push_screen(GuideDialog(title, "\n".join(lines)))
