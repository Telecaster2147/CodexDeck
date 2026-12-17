"""Contextual walkthroughs for the library and maintenance pages."""

from textual.binding import Binding
from textual.containers import VerticalScroll

from .i18n import op_description, op_label
from .panel_common import ChoiceDialog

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
            "2. Create & select a rotation group · Press g to create, edit, or select a group. Press t to toggle auto-rotation (rotation is active only when a group is selected and the current Home is in it).",
            "3. Launch via `codex-auto` · Start Codex with `codex-auto` in your working terminal so exhausted 5h/week sessions automatically switch and resume.",
            "",
            "Refresh (r) vs. Wake (W)",
            "· Browse with comma and period. The dot on a tab marks the selected group. Activate changes the saved group.",
            "· r and W use the displayed tab. R and w target one Home only. w asks before sending hi.",
            "· Click a membership to view its group or + to join another. o toggles outside rows.",
            "· Refresh (r): Probes remaining 5h and weekly quota without sending any message.",
            "· Wake (W): Codex's 5h rolling window starts only after a Home's first message. W probes quota and sends a `hi` message to eligible Homes with an unstarted 5h window to start their countdown early (asks confirmation first; may use a small amount of quota).",
            "",
            "Other shortcuts",
            "· d: Set selected Home as next launch default · c: Clear quota/error marker",
            "· h: View rotation history · i: View Auto settings, env overrides & paths",
        ]
    else:
        title = "F2 · Home 管理与自动轮换"
        lines = [
            "三步上手",
            "1. 新建并登录 Home · 按 n 在 ~/.multicodex 下新建独立 Home，再到终端执行 `CODEX_HOME=~/.multicodex/<name> codex login` 完成登录。",
            "2. 创建并选择轮换组 · 按 g 创建、排序或选择轮换组，按 t 开关自动轮换（仅当已选组且当前 Home 在组内时生效）。",
            "3. 用 `codex-auto` 启动 · 在工作终端用 `codex-auto` 启动会话，5h 或周额度耗尽时会自动切换到组内下一个可用 Home 并续接原对话。",
            "",
            "只查额度 (r) 与查询并唤醒 (W)",
            "· 点标签或按逗号和句号键浏览。标签上的圆点标出已选组，点击「启用本组」才切换。",
            "· r 和 W 作用于当前标签。R 只查选中行，w 确认后仅尝试唤醒选中行。",
            "· 详情点击所属组跳转，+ 加入其他组。o 收起或展开组外成员。",
            "· 只查额度 (r)：仅探测 5h 与周剩余额度，不发送任何消息。",
            "· 查询并唤醒 (W)：Codex 的 5h 滚动窗口从收到首条消息时才开始计时。W 会先确认，再向符合条件的未计时 Home 发送一条 `hi` 提前开启 5h 窗口（会消耗少量额度）。",
            "",
            "常用操作",
            "· d：设为下次默认 Home · c：清除受限或失败标记",
            "· h：查看轮换记录 · i：查看 Auto 配置、环境变量覆盖与路径",
        ]
    page.app.push_screen(GuideDialog(title, "\n".join(lines)))


def show_page_help(page, operations, categories=None):
    lang = page._lang
    en = lang == "en"
    if categories:
        title = "F3 · Find and manage conversations" if en else "F3 · 查找、恢复和删除会话"
        lines = [
            "1. Filter by workspace and Home. Press Y to copy a resume command; click Index Status in the inspector to check per-Home index alignment.",
            "2. Space checks a row. Choose Delete selection for checked rows only. With no checks it uses the cursor.",
            "3. For child agents open Opts (o on narrow screens) → Subagents. Preview with p. Check the affected Homes before applying.",
            "Category cleanup ignores checks and workspace filters. Shared files affect multiple Homes.",
            "", "View filters",
        ] if en else [
            "1. 用工作区和 Home 找会话。按 Y 复制恢复命令到工作终端运行；详情区「索引状态」可展开查看各 Home 的索引对齐情况。",
            "2. 空格勾选行，底部选「删除选中会话」。没勾选时只取当前行。",
            "3. 要一起删除子代理，勾「含子代理」（窄屏点「选项」或按 o）。按 p 预览，核对目标和关联 Home 后确认。",
            "按类别清理会忽略工作区筛选和勾选。删除共享正文会影响关联 Home。",
            "", "顶部分类 · 控制列表显示",
        ]
        lines.extend(f"{label} · {category_hint(key, lang)}" for label, key in categories)
    else:
        title = "F4 · Maintain Homes and storage" if en else "F4 · 整理服务、会话目录与磁盘空间"
        lines = [
            "1. Select a Home or all Homes. Rescan with r.",
            "Config Sync covers all managed Homes. Preview changes and select conflict sources before applying.",
            "2. Press o for the selected tool only. Default prune covers four categories. Use F3 to delete specific rows.",
            "3. Press p for checked steps only, in order. A failure stops later steps. Earlier changes remain.",
            "Full history affects Sync and Align in both modes. Review shared Homes and blockers before applying.",
        ] if en else [
            "1. 先选目标 Home 或全部 Home。按 r 重扫。",
            "配置同步独立覆盖所有受管 Home，先预览，冲突项需选择来源后重新预览。",
            "2. 按 o 只预览下拉框中的单项工具。默认清理覆盖四类，按行删除请去 F3。",
            "3. 按 p 只预览勾选的组合步骤。按顺序执行，失败即停止，已完成的步骤会保留。",
            "全量补历史只影响同步和补索引，单项和组合都生效。执行前检查共享范围和阻塞项。",
        ]
    lines.extend(["", "Actions" if en else "操作下拉框 · 选中后先预览"])
    lines.extend(f"{op_label(op, lang)} · {op_description(op, lang)}" for op in operations)
    page.app.push_screen(GuideDialog(title, "\n".join(lines)))
