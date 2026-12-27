"""Read-only presentation of the Auto data shown on the quota page."""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rich.text import Text

from codex_auto import cli
from codex_auto.config_ui import fit
from codex_auto.constants import AUTO_DIR
from codex_auto.homes import home_path, list_homes
from codex_auto.quota import QuotaTotal, QuotaView, read_quota
from codex_auto.rotation import ROTATION_OVERRIDES, RotationState, rotation_blocker

from .homes import saved_default

SWITCH = "CODEX_AUTO_ACCOUNT_SWITCH"
OVERRIDES = (
    "CODEX_HOME", "CODEX_AUTO_HOME_GROUP", SWITCH, "CODEX_NO_AUTO_SWITCH",
    "CODEX_AUTO_DIR", "CODEX_AUTO_BIN", *ROTATION_OVERRIDES,
)
SUBCELL_BLOCKS = " ▏▎▍▌▋▊▉█"
TRACK_CHAR = "─"

_STATUS_EN = {
    "可用": "Ready",
    "到期待查": "Due check",
    "不可用 · 额度耗尽": "Exhausted",
    "不可用 · 工作区受限": "Workspace limit",
    "不可用 · 恢复时间未知": "Unavailable · reset unknown",
    "不可用 · 工作区受限 · 恢复时间未知": "Workspace limit · reset unknown",
    "目录缺失": "Missing dir",
    "查询失败": "Probe failed",
    "查询已中断": "Query stopped",
    "查询已停止": "Query stopped",
    "查询超时": "Query timed out",
    "查询未完成": "Query incomplete",
    "已有额度查询或 Home 操作正在进行，请稍后重试": "Another quota query or Home operation is in progress. Try again shortly.",
    "Home 已变化，请重新选择": "Home changed. Select it again.",
    "确认后账号身份已变化": "Account changed after confirmation",
    "已发送，未确认短窗口启动": "Sent · 5h window start unconfirmed",
    "发送后账号身份已变化": "Account changed after sending",
    "标记已被其他操作更新": "Quota marker changed in another operation",
    "额度状态未确认，沿用原标记": "Quota status unconfirmed · previous marker kept",
    "原生 Codex 未返回额度，请检查登录状态或连接": "Codex returned no quota · check sign-in or connection",
    "标记已保存，额度快照写入失败": "Marker saved · quota snapshot could not be written",
    "唤醒候选": "Wake candidate",
    "跳过唤醒": "Wake skipped",
    "周额度已耗尽": "Weekly quota exhausted",
    "5h 额度已耗尽": "5h quota exhausted",
    "工作区额度受限": "Workspace quota restricted",
    "本轮已确认唤醒": "Wake already confirmed for this window",
    "本轮 5h 已有用量": "Current 5h window already in use",
    "无 5h 额度窗口": "No 5h quota window",
    "额度窗口信息不足": "Incomplete quota window data",
    "其他额度限制或服务拒绝": "Other quota limit or access denied",
    "未确认新的满额 5h 窗口": "No new full 5h window confirmed",
    "未确认账号身份": "Account identity unconfirmed",
    "排队期间额度标记已更新": "Quota marker changed while waiting",
    "排队期间账号身份已变化": "Account changed while waiting",
    "发送前账号身份已变化": "Account changed before sending",
    "发送前额度标记已更新": "Quota marker changed before sending",
    "发送前额度窗口已改变": "Quota window changed before sending",
    "Home 有活跃客户端": "Home has an active client",
    "仍有唤醒待核": "Wake awaiting confirmation",
    "短窗口已开始": "5h window already started",
    "待发送": "Sending",
    "已发待核": "Sent · pending",
    "唤醒确认": "Wake confirmed",
    "唤醒失败": "Wake failed",
}

_EVENT_EN = {
    "Home 额度耗尽": "Home quota exhausted",
    "自动续接窗口已启动": "Auto-resume window started",
    "自动续接窗口未打开原会话": "Auto-resume window missed thread",
    "自动续接已打开原会话": "Auto-resume opened thread",
    "自动续接发出 turn/start": "Auto-resume sent turn/start",
    "自动续接发出 turn/steer": "Auto-resume sent turn/steer",
    "恢复前未能完成会话对齐": "Session alignment incomplete",
    "会话恢复准备失败": "Session resume prep failed",
    "会话恢复准备超时": "Session resume prep timed out",
    "正在对齐会话索引": "Aligning session index",
    "额度刷新后已唤醒 Home": "Home woken after quota refresh",
    "额度刷新后唤醒未完成": "Wake incomplete after refresh",
    "无法保存自动切换后的默认 Home": "Failed to save rotated default",
    "到期额度复查 · 已确认可用": "Due recheck · confirmed ready",
    "到期额度复查 · 仍受限": "Due recheck · still limited",
    "到期额度复查 · 待核": "Due recheck · unconfirmed",
    "跳过轮换目标 · 原会话不可恢复": "Skipped target · unrecoverable",
    "未找到可轮换 Home": "No rotatable Home found",
    "无法启动到期额度复查": "Failed to start due recheck",
    "未继续轮换": "Rotation stopped",
    "没有可继续轮换": "No remaining rotation target",
    "跳过候选": "Candidate skipped",
    "当前 Home": "Current Home",
    "候选不可用": "Candidate unavailable",
}


def norm_lang(lang: str | None) -> str:
    return "en" if lang == "en" else "zh"


def translate_status(status: str, lang: str = "zh") -> str:
    if norm_lang(lang) == "zh":
        return status
    if status in _STATUS_EN:
        return _STATUS_EN[status]
    if status.endswith("，沿用当前标记"):
        reason = translate_status(status.removesuffix("，沿用当前标记"), lang)
        return f"{reason} · current marker kept"
    if status.startswith("不可用 · 工作区受限 · 刷新 "):
        return "Workspace limit · reset " + status.removeprefix("不可用 · 工作区受限 · 刷新 ")
    if status.startswith("不可用 · 刷新 "):
        return "Unavailable · reset " + status.removeprefix("不可用 · 刷新 ")
    return status


_BLOCKER_EN = {
    "显式指定 Home": "Explicit Home override",
    "环境变量关闭": "Disabled by env",
    "开关关闭": "Switch off",
    "未选择轮换组": "No group selected",
    "当前 Home 不在轮换组": "Current Home not in group",
    "默认或环境 Home 目录无效": "Invalid default or env Home dir",
}


def translate_blocker(text: str, lang: str = "zh") -> str:
    if norm_lang(lang) == "zh" or not text:
        return text
    if text in _BLOCKER_EN:
        return _BLOCKER_EN[text]
    if text.startswith("环境变量覆盖 "):
        return "Env override " + text.removeprefix("环境变量覆盖 ")
    if text.startswith("轮换组不存在："):
        return "Group not found: " + text.removeprefix("轮换组不存在：")
    return text


def subcell_bar(
    value: int | None,
    *,
    track_width: int = 6,
    style: str = "",
    track_style: str = "dim",
    stale: bool = False,
) -> Text:
    """Render a sub-cell block progress bar with a dim empty track and percentage."""
    if value is None:
        bar = TRACK_CHAR * track_width
        out = Text(f"{bar} {'—':>4}", style=style, justify="right")
        if track_width > 0 and track_style:
            out.stylize(track_style, 0, track_width)
        return out
    clamped = max(0, min(100, int(value)))
    eighths = round(clamped / 100 * track_width * 8)
    if clamped > 0 and eighths == 0:
        eighths = 1
    full, rem = divmod(eighths, 8)
    filled = "█" * full + (SUBCELL_BLOCKS[rem] if rem else "")
    empty_len = max(0, track_width - len(filled))
    track = TRACK_CHAR * empty_len
    if stale:
        pct = f"~{clamped}%"
        body = f"{filled}{track}{pct}" if len(pct) >= 5 else f"{filled}{track} {pct:>4}"
    else:
        body = f"{filled}{track} {clamped:>3}%"
    out = Text(body, style=style, justify="right")
    if empty_len > 0 and track_style:
        out.stylize(track_style, len(filled), track_width)
    return out


def quota_style(value: int | None, *, stale: bool = False, in_scope: bool = True) -> str:
    if stale or value is None:
        return "dim"
    if value < 20:
        return "red"
    if not in_scope:
        return "dim"
    if value >= 50:
        return "green"
    return "yellow"


def query_stopped(reason: str | None) -> bool:
    return reason in {
        "查询已中断", "查询已中断，沿用当前标记", "已取消，已提交的操作保留",
    }


def status_style(status: str, *, in_scope: bool = True) -> str:
    if status.startswith("不可用") or status in {"目录缺失", "查询失败", "唤醒失败"}:
        return "red"
    if not in_scope:
        return "dim"
    if status in {"可用", "唤醒确认"}:
        return "green"
    if status in {"到期待查", "唤醒候选", "待发送", "已发待核"}:
        return "yellow"
    if status in {"跳过唤醒", "查询已停止"}:
        return "dim"
    return ""


@dataclass(frozen=True)
class PanelConfig:
    default: str
    selected: str | None
    launch_home: str | None
    saved_switch: bool
    switch_enabled: bool
    blocker: str | None
    overrides: tuple[str, ...]

    def render(self, lang: str = "zh") -> str:
        paused_by_codex_home = self.switch_enabled and self.blocker == "显式指定 Home"
        if norm_lang(lang) == "en":
            if paused_by_codex_home:
                return f"Next default {self.default} · Rotation paused (CODEX_HOME set)"
            switch = "Inactive" if self.blocker and self.switch_enabled else "On" if self.switch_enabled else "Off"
            parts = [f"Next default {self.default}", f"Auto-rotate {switch}"]
            if "CODEX_HOME" in self.overrides:
                parts.append(f"Env Home {self.launch_home or 'external'}")
            if self.blocker:
                parts.append(translate_blocker(self.blocker, lang))
            return " · ".join(parts)
        if paused_by_codex_home:
            return f"下次默认 {self.default} · 自动轮换 暂停（终端设了 CODEX_HOME）"
        switch = "未生效" if self.blocker and self.switch_enabled else "开" if self.switch_enabled else "关"
        parts = [f"下次默认 {self.default}", f"自动轮换 {switch}"]
        if "CODEX_HOME" in self.overrides:
            parts.append(f"环境 Home {self.launch_home or '外部目录'}")
        if self.blocker:
            parts.append(self.blocker)
        return " · ".join(parts)


def read_panel_config(directory: Path, state: RotationState, view: QuotaView) -> PanelConfig:
    settings = cli.load_settings(directory)
    values, _, _ = cli.parse_wrapper_args([], directory=directory)
    default = saved_default(settings)
    explicit = os.environ.get("CODEX_HOME")
    launch_home = None
    blocked = view.issue
    try:
        if explicit:
            home = Path(explicit).expanduser().resolve()
            launch_home = next((name for name in list_homes() if home_path(name) == home), None)
        else:
            home = home_path(default)
            launch_home = default
        if blocked is None:
            blocked = rotation_blocker(home, values["account_switch"], state.groups.get(view.group, []))
    except (OSError, ValueError, RuntimeError):
        blocked = "默认或环境 Home 目录无效"
    return PanelConfig(
        default,
        state.selected,
        launch_home,
        settings.get(SWITCH, "1").strip().lower() not in {"0", "false", "no", "off"},
        values["account_switch"] and os.environ.get("CODEX_NO_AUTO_SWITCH") != "1",
        blocked,
        tuple(name for name in OVERRIDES if name in os.environ),
    )


def percent(value: int | None, *, stale: bool = False) -> str:
    if value is None:
        return "—"
    return f"~{value}%" if stale else f"{value}%"


def _window_total(label: str, total: QuotaTotal, counts: bool, lang: str = "zh") -> str:
    en = norm_lang(lang) == "en"
    unknown = "unknown" if en else "未知"
    applicable = total.total - total.not_applicable
    if total.not_applicable and not applicable:
        return f"{label} N/A" if en else f"{label} 不适用"
    amount = f"{total.remaining}%" if total.remaining is not None else unknown
    if not counts:
        return f"{label} {amount}"
    excluded = ""
    if total.not_applicable:
        excluded = f" · {total.not_applicable} N/A" if en else f" · {total.not_applicable} 不适用"
    return (
        f"{label} {amount} ({total.confirmed}/{applicable}{excluded})"
        if en else f"{label} {amount}（{total.confirmed}/{applicable}{excluded}）"
    )


def age(timestamp: int | None, lang: str = "zh") -> str:
    en = norm_lang(lang) == "en"
    if timestamp is None:
        return "no probe" if en else "暂无查询"
    seconds = max(0, int(time.time()) - timestamp)
    if seconds < 60:
        return "just now" if en else "刚刚"
    if seconds < 3600:
        return f"{seconds // 60}m ago" if en else f"{seconds // 60}m 前"
    if seconds < 86400:
        return f"{seconds // 3600}h ago" if en else f"{seconds // 3600}h 前"
    return f"{seconds // 86400}d ago" if en else f"{seconds // 86400}d 前"


def timestamp_label(timestamp: int | None, lang: str = "zh") -> str:
    unknown = "unknown" if norm_lang(lang) == "en" else "未知"
    if timestamp is None:
        return unknown
    try:
        return datetime.fromtimestamp(timestamp).astimezone().strftime("%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return unknown


def _resolve_color(colors: Mapping[str, str] | None, token: str) -> str:
    if not token or token == "dim":
        return token
    if colors is None:
        return token
    return {
        "cyan": colors.get("primary", ""),
        "green": colors.get("success", ""),
        "yellow": colors.get("warning", ""),
        "red": colors.get("error", ""),
        "muted": colors.get("muted", "dim"),
    }.get(token, token)


def _window_total_text(
    label: str,
    total: QuotaTotal,
    counts: bool,
    lang: str = "zh",
    colors: Mapping[str, str] | None = None,
) -> Text:
    en = norm_lang(lang) == "en"
    unknown = "unknown" if en else "未知"
    applicable = total.total - total.not_applicable
    out = Text()
    out.append(f"{label} ", style="dim")
    if total.not_applicable and not applicable:
        out.append("N/A" if en else "不适用", style="dim")
        return out
    amount = f"{total.remaining}%" if total.remaining is not None else unknown
    style = _resolve_color(colors, quota_style(total.remaining))
    out.append(amount, style=f"bold {style}" if style and style != "dim" else (style or "bold"))
    if not counts:
        return out
    excluded = ""
    if total.not_applicable:
        excluded = f" · {total.not_applicable} N/A" if en else f" · {total.not_applicable} 不适用"
    suffix = (
        f" ({total.confirmed}/{applicable}{excluded})"
        if en else f"（{total.confirmed}/{applicable}{excluded}）"
    )
    out.append(suffix, style="dim")
    return out


def quota_summary(view: QuotaView, *, counts: bool = True, lang: str = "zh") -> str:
    en = norm_lang(lang) == "en"
    group = view.group or ("All Homes" if en else "全部 Home")
    avail = (
        f"{view.available_count}/{view.short.total} ready"
        if en else f"{view.available_count}/{view.short.total} 可用"
    )
    week_label = "Week" if en else "周"
    return " · ".join((
        group,
        avail,
        _window_total("5h", view.short, counts, lang),
        _window_total(week_label, view.week, counts, lang),
        age(view.checked_at, lang),
    ))


def quota_summary_text(
    view: QuotaView,
    *,
    counts: bool = True,
    lang: str = "zh",
    colors: Mapping[str, str] | None = None,
    prefix: str = "",
) -> Text:
    en = norm_lang(lang) == "en"
    out = Text()
    primary = colors.get("primary", "cyan") if colors else "cyan"
    group_style = f"bold {primary}" if primary and primary != "bold" else "bold"
    if prefix:
        out.append(prefix, style="dim")
    group = view.group or ("All Homes" if en else "全部 Home")
    out.append(group, style=group_style if view.group else "bold")
    out.append(" · ", style="dim")
    total = view.short.total
    avail_token = "red" if view.available_count == 0 else "yellow" if view.available_count < total else "green"
    avail_style = _resolve_color(colors, avail_token)
    avail = (
        f"{view.available_count}/{total} ready"
        if en else f"{view.available_count}/{total} 可用"
    )
    out.append(avail, style=avail_style or "bold")
    out.append(" · ", style="dim")
    out.append_text(_window_total_text("5h", view.short, counts, lang, colors))
    out.append(" · ", style="dim")
    out.append_text(_window_total_text("Week" if en else "周", view.week, counts, lang, colors))
    out.append(" · ", style="dim")
    out.append(age(view.checked_at, lang), style="dim")
    if view.issue:
        out.append(" · ", style="dim")
        err_style = _resolve_color(colors, "red")
        out.append(translate_blocker(view.issue, lang), style=err_style or "bold")
    return out


def compact_summary(width: int, lang: str = "zh") -> str:
    if width <= 0:
        return ""
    en = norm_lang(lang) == "en"
    try:
        view = read_quota(directory=AUTO_DIR)
        if view.issue:
            prefix = "Quota" if en else "额度"
            return fit(f"{prefix} · {translate_blocker(view.issue, lang)}", width)
        summary = quota_summary(view, counts=False, lang=lang)
        if not view.rotation_enabled:
            summary += " · Auto-rotate off" if en else " · 自动轮换关"
        return fit(summary, width)
    except (OSError, ValueError, RuntimeError):
        return fit("Quota · local state unavailable" if en else "额度 · 本地状态读取失败", width)


# Auto and --watch read this same log. Show recognized stages and omit command,
# thread IDs and arbitrary backend error bodies.
_EVENT_PREFIXES = (
    "Home 额度耗尽",
    "自动续接窗口已启动",
    "自动续接窗口未打开原会话",
    "自动续接已打开原会话",
    "自动续接发出 turn/start",
    "自动续接发出 turn/steer",
    "恢复前未能完成会话对齐",
    "会话恢复准备失败",
    "会话恢复准备超时",
    "正在对齐会话索引",
    "额度刷新后已唤醒 Home",
    "额度刷新后唤醒未完成",
    "无法保存自动切换后的默认 Home",
    "到期额度复查 · 已确认可用",
    "到期额度复查 · 仍受限",
    "到期额度复查 · 待核",
    "跳过轮换目标 · 原会话不可恢复",
    "未找到可轮换 Home",
    "无法启动到期额度复查",
)
_SAFE_EVENT_DETAILS = (
    "未继续轮换", "没有可继续轮换", "跳过候选", "当前 Home", "候选不可用",
)


_EVENT_STYLE: dict[str, tuple[str, str]] = {
    "Home 额度耗尽": ("⚠", "yellow"),
    "自动续接窗口已启动": ("✓", "green"),
    "自动续接窗口未打开原会话": ("✗", "red"),
    "自动续接已打开原会话": ("✓", "green"),
    "自动续接发出 turn/start": ("✓", "green"),
    "自动续接发出 turn/steer": ("✓", "green"),
    "恢复前未能完成会话对齐": ("⚠", "yellow"),
    "会话恢复准备失败": ("✗", "red"),
    "会话恢复准备超时": ("✗", "red"),
    "正在对齐会话索引": ("↻", "yellow"),
    "额度刷新后已唤醒 Home": ("✓", "green"),
    "额度刷新后唤醒未完成": ("⚠", "yellow"),
    "无法保存自动切换后的默认 Home": ("✗", "red"),
    "到期额度复查 · 已确认可用": ("✓", "green"),
    "到期额度复查 · 仍受限": ("⚠", "yellow"),
    "到期额度复查 · 待核": ("↻", "yellow"),
    "跳过轮换目标 · 原会话不可恢复": ("⚠", "yellow"),
    "未找到可轮换 Home": ("✗", "red"),
    "无法启动到期额度复查": ("✗", "red"),
    "未继续轮换": ("⚠", "yellow"),
    "没有可继续轮换": ("✗", "red"),
    "跳过候选": ("⚠", "yellow"),
    "当前 Home": ("·", "dim"),
    "候选不可用": ("⚠", "yellow"),
}


def _collect_rotation_events(
    directory: Path, home_name: str | None, lang: str = "zh",
) -> tuple[str, list[tuple[str, str, str]]]:
    en = norm_lang(lang) == "en"
    if home_name is None:
        return ("Select a Home to view rotation history." if en else "选择 Home 查看最近轮换记录。", [])
    home = home_path(home_name)
    prefix = f" profile={home} "
    group_prefix = f" profile={directory} 未找到可轮换 Home"
    log_path = directory / "codex-auto.log"
    empty = f"No rotation events for {home_name}." if en else f"{home_name} 暂无轮换记录。"
    try:
        with log_path.open("rb") as stream:
            length = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, length - 65536))
            lines = stream.read(65536).decode("utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return (empty, [])
    events: list[tuple[str, str, str]] = []
    cutoff = time.time() - 3 * 24 * 3600
    for line in reversed(lines):
        if len(line) < 21:
            continue
        body = line[21:]
        local = body.startswith(prefix)
        if not local and not body.startswith(group_prefix):
            continue
        try:
            stamp = time.mktime(time.strptime(line[:21], "[%Y-%m-%d %H:%M:%S]"))
        except ValueError:
            continue
        if stamp < cutoff:
            continue
        detail = body[len(prefix):] if local else "未找到可轮换 Home"
        supported = next(
            (item for item in (*_EVENT_PREFIXES, *_SAFE_EVENT_DETAILS) if detail.startswith(item)),
            None,
        )
        if supported:
            label = _EVENT_EN.get(supported, supported) if en else supported
            events.append((line[6:17], supported, label))
            if len(events) == 30:
                break
    return ("" if events else empty, events)


def recent_rotation_events(directory: Path, home_name: str | None, lang: str = "zh") -> str:
    empty, events = _collect_rotation_events(directory, home_name, lang)
    if not events:
        return empty
    return "\n".join(f"{stamp}  {label}" for stamp, _, label in events)


def recent_rotation_events_text(
    directory: Path,
    home_name: str | None,
    *,
    lang: str = "zh",
    colors: Mapping[str, str] | None = None,
) -> Text:
    en = norm_lang(lang) == "en"
    empty, events = _collect_rotation_events(directory, home_name, lang)
    out = Text()
    if home_name is not None:
        out.append(home_name, style="bold")
        out.append("  ", style="dim")
        count_label = f"Last 3 days · {len(events)} events" if en else f"最近 3 天 · {len(events)} 条"
        out.append(count_label, style="dim")
    if not events:
        if home_name is not None:
            out.append("\n")
        out.append(empty, style="dim")
        return out
    for stamp, raw_key, label in events:
        icon, token = _EVENT_STYLE.get(raw_key, ("·", "dim"))
        style = _resolve_color(colors, token)
        out.append("\n")
        out.append(stamp, style="dim")
        out.append("  ", style="dim")
        out.append(f"{icon} ", style=style or "bold")
        out.append(label, style=style)
    return out
