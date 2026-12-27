"""Navigation projection and stable Textual row widgets."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from rich.cells import cell_len
from rich.text import Text
from textual.widgets import ListItem, Static

from codexdeck.codex.thread_relations import ThreadAncestor
from codexdeck.models import (
    InstanceSnapshot,
    LifecycleState,
    MonitorSnapshot,
    RecoveryState,
    SessionHealth,
    SilenceState,
)
from codexdeck.presentation.attention import session_attention_item
from codexdeck.presentation.tui.display_text import readable_detail, reconnect_detail
from codexdeck.presentation.tui.i18n import (
    lifecycle_label,
    recovery_label,
    t,
    translate_domain_text,
    translate_reconnect_detail,
)
from codexdeck.presentation.tui.theme import STATE_COLORS
from codexdeck.presentation.tui.thread_tree import ThreadTree, dashboard_sessions
from codexdeck.utils import compact_path, format_duration, operator_text


def session_title(session: SessionHealth, *, max_cells: int = 80) -> str:
    value = (
        session.process.session_title or session.process.thread_relation.nickname
        or session.process.current_task or session.session_id[:12]
    )
    return operator_text(value, max_cells=max_cells)


def session_status(session: SessionHealth, language: str = "zh") -> str:
    if session.process_exited:
        return t("nav.status_exited", language)
    if session.process.foreground_active is False:
        return t("nav.status_background", language)
    if session.protocol_uncertain:
        return t("nav.status_uncertain", language)
    if session.attention_request:
        attention_keys = {
            "APPROVAL": "nav.attention_approval",
            "PERMISSIONS": "nav.attention_permissions",
            "USER_INPUT": "nav.attention_user_input",
            "MCP_ELICITATION": "nav.attention_mcp",
            "AUTH_ELICITATION": "nav.attention_auth",
        }
        return t(attention_keys.get(session.attention.value, "nav.attention_default"), language)
    if session.resting_until is not None:
        remaining = session.resting_until - time.time()
        if remaining > 0:
            status = t("nav.status_resting", language)
            wake = t("inspector.wake_estimate", language, duration=format_duration(remaining))
            return f"{status} · {wake}"
    if (
        session.lifecycle == LifecycleState.RUNNING_TOOL
        and session.current_operation.category != "idle"
        and session.current_operation.label
    ):
        label = translate_domain_text(readable_detail(session.current_operation.label), language)
        phase = translate_domain_text(session.phase, language) or t("nav.status_running_tool", language)
        return f"{phase} · {operator_text(label, max_cells=48)}" if label else phase
    if session.recovery in {RecoveryState.RECONNECTING, RecoveryState.TRANSPORT_FALLBACK}:
        return recovery_label(session.recovery.value, language)
    idle_label = lifecycle_label(LifecycleState.IDLE.value, "zh")
    if session.phase and (session.phase != idle_label or session.lifecycle == LifecycleState.IDLE):
        return translate_domain_text(session.phase, language)
    recovery = recovery_label(session.recovery.value, language)
    return recovery or lifecycle_label(session.lifecycle.value, language)


def session_marker(
    session: SessionHealth, colors: Mapping[str, str] = STATE_COLORS,
) -> tuple[str, str]:
    """Return a unique, monochrome-safe glyph and semantic color per state."""

    if session.attention_request:
        return "?", colors["warning"]
    if session.current_failure or session.lifecycle == LifecycleState.FAILED:
        return "×", colors["error"]
    if (
        session.network.state.value == "STALLED"
        or session.alert_level == "严重"
        or session.silence.state == SilenceState.STALL_SUSPECT
    ):
        return "!", colors["error"]
    if session.alert:
        return "△", colors["warning"]
    if session.protocol_uncertain:
        return "~", colors["warning"]
    if session.silence.state == SilenceState.OBSERVER_BLIND:
        return "◌", colors["warning"]
    if session.recovery.value in {"SUSPECT", "RECONNECTING", "TRANSPORT_FALLBACK"}:
        return "↻", colors["warning"]
    if session.process_exited:
        return "○", colors["muted"]
    if session.lifecycle == LifecycleState.COMPACTING:
        return "C", colors["warning"]
    if session.lifecycle == LifecycleState.COMPLETED:
        return "✓", colors["success"]
    if session.network.state.value == "ACTIVE":
        return "●", colors["success"]
    return "◦", colors["info"]


def _session_badge(
    session: SessionHealth,
    colors: Mapping[str, str],
    language: str,
) -> tuple[str, str] | None:
    if session.attention_request:
        return t("nav.badge_attention", language), colors["warning"]
    if session.current_failure or session.lifecycle == LifecycleState.FAILED:
        return t("nav.badge_failure", language), colors["error"]
    if (
        session.network.state.value == "STALLED"
        or session.alert_level == "严重"
        or session.silence.state == SilenceState.STALL_SUSPECT
    ):
        return t("nav.badge_stall", language), colors["error"]
    if session.alert:
        return t("nav.badge_alert", language), colors["warning"]
    if session.protocol_uncertain:
        return t("nav.badge_sync", language), colors["warning"]
    if session.silence.state == SilenceState.OBSERVER_BLIND:
        return t("nav.badge_blind", language), colors["warning"]
    if session.recovery.value in {"SUSPECT", "RECONNECTING", "TRANSPORT_FALLBACK"}:
        return t("nav.badge_retry", language), colors["warning"]
    return None


def network_color(session: SessionHealth) -> str:
    if session.network.state.value in {"STALLED", "已关闭"}:
        return STATE_COLORS["error"]
    if session.network.state.value in {"SUSPECT", "UNKNOWN"}:
        return STATE_COLORS["warning"]
    if session.network.state.value == "ACTIVE":
        return STATE_COLORS["success"]
    return STATE_COLORS["info"]


def matches_session(session: SessionHealth, query: str) -> bool:
    if not query:
        return True
    failure = session.current_failure or session.latest_failure
    values = (
        session.session_id,
        session.process.session_title,
        session.process.current_task,
        session.process.model,
        session.process.thread_relation.nickname,
        session.process.cwd,
        failure.message if failure else "",
    )
    return query.casefold() in " ".join(values).casefold()


def session_is_visible(session: SessionHealth) -> bool:
    """Keep unknown/headless sessions, but hide exited or confirmed background jobs."""

    return not session.process_exited and session.process.foreground_active is not False


def session_counts(
    snapshot: MonitorSnapshot, *, include_hidden: bool,
) -> tuple[int, int, int, int]:
    """Count pending sessions without sorting the navigation queue."""
    sessions = dashboard_sessions(snapshot)
    visible = [s for s in sessions if include_hidden or session_is_visible(s)]
    hidden = len(sessions) - len(visible)
    pending = sum(session_attention_item(s) is not None for s in visible)
    issues = sum(
        bool(s.current_failure or s.attention_request or s.alert)
        or s.network.state.value == "STALLED"
        or s.silence.state in {SilenceState.STALL_SUSPECT, SilenceState.OBSERVER_BLIND}
        for s in visible
    )
    return len(visible), hidden, pending, issues


def session_hidden_label(session: SessionHealth, language: str = "zh") -> str:
    if session.process_exited:
        if any(event.kind == "SESSION_CLOSED" for event in session.events):
            return t("nav.hidden_closed", language)
        return t("nav.hidden_exited", language)
    if session.process.foreground_active is False:
        return t("nav.hidden_background", language)
    return ""


def session_workspace(session: SessionHealth, language: str = "zh") -> str:
    cwd = session.process.cwd.strip()
    return operator_text(compact_path(cwd), max_cells=96) if cwd else t("nav.workspace_unknown", language)


def workspace_group_key(instance_id: str, workspace: str) -> str:
    return f"workspace:{instance_id}:{workspace}"


def thread_branch_key(instance: InstanceSnapshot, thread_id: str) -> str:
    return f"thread-branch:{instance.instance_id}:{thread_id}"


def thread_workspace(
    instance: InstanceSnapshot,
    tree: ThreadTree,
    root_id: str,
    grouped: bool,
    language: str = "zh",
    *,
    sessions: Mapping[str, SessionHealth] | None = None,
) -> str:
    if root_id in tree.subagents:
        return t("nav.unowned_subagents", language)
    if not grouped:
        return ""
    if sessions is None:
        sessions = {session.session_id: session for session in instance.sessions}
    if root_id in sessions:
        return session_workspace(sessions[root_id], language)
    ancestor = instance.thread_ancestors.get(root_id)
    if ancestor and ancestor.cwd:
        return operator_text(compact_path(ancestor.cwd), max_cells=96)
    return t("nav.workspace_unknown", language)


def navigation_tree(instance: InstanceSnapshot, show_hidden: bool) -> ThreadTree:
    tree = ThreadTree.from_instance(instance)
    if show_hidden:
        return tree
    omitted = {
        session.session_id for session in instance.sessions if not session_is_visible(session)
    }
    omitted.update(instance.thread_ancestors.keys() - {
        session.session_id for session in instance.sessions
    })
    parents = {}
    for child, parent in tree.parents.items():
        if child in omitted:
            continue
        while parent in omitted and parent in tree.parents:
            parent = tree.parents[parent]
        if parent not in omitted:
            parents[child] = parent
    return ThreadTree(parents, tree.hidden, tree.subagents)


def active_group_keys(
    snapshot: MonitorSnapshot, show_hidden: bool = False, language: str = "zh",
) -> tuple[set[str], set[str]]:
    workspaces: set[str] = set()
    branches: set[str] = set()
    for instance in snapshot.instances:
        tree = navigation_tree(instance, show_hidden)
        sessions = {session.session_id: session for session in instance.sessions}
        for session in sessions.values():
            if session.session_id in tree.hidden:
                continue
            ancestors = tree.ancestors_of(session.session_id)
            branches.update(thread_branch_key(instance, ancestor) for ancestor in ancestors)
            root = ancestors[-1] if ancestors else session.session_id
            workspaces.add(workspace_group_key(
                instance.instance_id, thread_workspace(instance, tree, root, True, language, sessions=sessions),
            ))
    return workspaces, branches


@dataclass(frozen=True)
class NavigationRow:
    """Desired content and domain keys, independent of widget construction."""

    _content: Text
    kind: str
    key: str
    instance_id: str
    session_key: str = ""
    classes: str = ""
    branch_key: str = ""
    title: str = ""

    @property
    def key_value(self) -> str:
        return self.key


class NavigationItem(ListItem):
    """A focusable row carrying a domain key."""

    def __init__(self, row: NavigationRow) -> None:
        super().__init__(Static(row._content), classes=row.classes)
        self._content = row._content
        self.tooltip = Text(row.title) if row.title else None
        self.kind = row.kind
        self.key_value = row.key
        self.instance_id = row.instance_id
        self.session_key = row.session_key
        self.branch_key = row.branch_key

    def update_from(self, row: NavigationRow) -> bool:
        """Refresh row content without replacing the focused widget."""

        changed = self._content != row._content
        self._content = row._content
        self.kind = row.kind
        self.instance_id = row.instance_id
        self.session_key = row.session_key
        self.branch_key = row.branch_key
        if (self.tooltip.plain if isinstance(self.tooltip, Text) else "") != row.title:
            self.tooltip = Text(row.title) if row.title else None
        if changed:
            self.query_one(Static).update(self._content)
        return changed


def _fit(text: Text, width: int) -> Text:
    text.truncate(max(0, width), overflow="ellipsis")
    return text


def _workspace_item(
    instance: InstanceSnapshot,
    workspace: str,
    sessions: list[SessionHealth],
    *,
    open_group: bool,
    width: int,
    colors: Mapping[str, str],
    language: str,
) -> NavigationRow:
    marker = "▼" if open_group else "▶"
    label = _fit(Text(f"{marker}  {workspace}", style="bold"), width)
    sessions_key = "nav.workspace_session_one" if len(sessions) == 1 else "nav.workspace_sessions"
    status = Text(
        f"   {t(sessions_key, language, count=len(sessions))}",
        style=colors["muted"],
    )
    failures = sum(bool(item.current_failure) for item in sessions)
    if failures:
        errors_key = "nav.workspace_error_one" if failures == 1 else "nav.workspace_errors"
        status.append("  ·  ", style=colors["muted"])
        status.append(
            t(errors_key, language, count=failures),
            style=colors["error"],
        )
    actions = sum(bool(item.attention_request) for item in sessions)
    if actions:
        status.append("  ·  ", style=colors["muted"])
        status.append(
            t("nav.workspace_pending", language, count=actions),
            style=colors["warning"],
        )
    label.append("\n")
    label.append_text(_fit(status, width))
    return NavigationRow(
        label,
        kind="workspace",
        key=workspace_group_key(instance.instance_id, workspace),
        instance_id=instance.instance_id,
        classes="workspace-row",
        title=workspace,
    )


def _session_heading(
    *,
    width: int,
    colors: Mapping[str, str],
    indent: str,
    marker: str,
    marker_color: str,
    title: str,
    muted: bool,
    branch_key: str,
    branch_open: bool,
    agent_count: int,
    agent_attention: int,
    language: str,
    context: str = "",
) -> Text:
    label = Text(f"{indent}{marker}  ")
    label.stylize(f"bold {marker_color}", len(indent), len(indent) + 3)
    suffix = Text()
    if branch_key:
        disclosure = "▼" if branch_open else "▶"
        full = Text(f"  {disclosure} {t('nav.subagent_count', language, count=agent_count)}", style=colors["muted"])
        if agent_attention:
            full.append(f" · ?{agent_attention}", style=colors["warning"])
        if width - label.cell_len - full.cell_len >= 10:
            suffix = full
        else:
            compact = Text(f"  {disclosure} {agent_count}", style=colors["muted"])
            if agent_attention:
                compact.append(f" · ?{agent_attention}", style=colors["warning"])
            if width - label.cell_len - compact.cell_len >= 10:
                suffix = compact
            else:
                tight = Text(f" {disclosure}{agent_count}", style=colors["muted"])
                if agent_attention:
                    tight.append(f"?{agent_attention}", style=colors["warning"])
                suffix = tight
    if context:
        max_ctx = 16 if width >= 44 else 12
        available = max(0, min(max_ctx, width - label.cell_len - suffix.cell_len - 12))
        if available:
            suffix.append("  ")
            suffix.append_text(_fit(Text(context, style=colors["muted"]), available))

    title_width = width - label.cell_len - suffix.cell_len
    label.append_text(_fit(Text(title, style=colors["muted"] if muted else ""), title_width))
    if context and suffix:
        label.append(" " * max(0, width - label.cell_len - suffix.cell_len))
    label.append_text(suffix)
    return label


def _session_item(
    instance: InstanceSnapshot,
    session: SessionHealth,
    *,
    grouped: bool,
    now: float,
    width: int,
    colors: Mapping[str, str],
    language: str,
    indent: str = "",
    branch_key: str = "",
    branch_open: bool = False,
    agent_count: int = 0,
    agent_attention: int = 0,
    context: str = "",
) -> NavigationRow:
    hidden_label = session_hidden_label(session, language)
    marker, color = session_marker(session, colors)
    if hidden_label:
        marker, color = "○", colors["muted"]
    operation = session.current_operation
    category = operation.category
    operation_label = operation.label
    detail = operation.detail
    started_at = operation.started_at
    if category == "idle" and session.lifecycle != LifecycleState.IDLE:
        category = session.lifecycle.value.lower()
        operation_label = session_status(session, language)
        detail = session.phase
        started_at = session.phase_since
    age = format_duration(max(0, now - (started_at or now)))
    full_title = session_title(session, max_cells=512)
    title = full_title
    if not grouped and not indent:
        title = f"{Path(session_workspace(session, language)).name} · {title}"
    label = _session_heading(
        width=width, colors=colors, indent=indent, marker=marker, marker_color=color,
        title=title, muted=bool(hidden_label), branch_key=branch_key, branch_open=branch_open,
        agent_count=agent_count, agent_attention=agent_attention, language=language,
        context=context,
    )
    if hidden_label:
        category = hidden_label
        operation_label = session_status(session, language)
        detail = operation_label
    if category == "recovery" and session.recovery == RecoveryState.RECONNECTING:
        detail = translate_reconnect_detail(reconnect_detail(detail), language)
    elif category == "recovery" and session.recovery == RecoveryState.TRANSPORT_FALLBACK:
        detail = ""
    else:
        detail = translate_domain_text(
            readable_detail(detail) or readable_detail(operation_label),
            language,
        )
    if session.silence.state != SilenceState.NORMAL:
        detail = (
            t("nav.silence_blind", language)
            if session.silence.state == SilenceState.OBSERVER_BLIND
            else t("nav.silence_stall", language)
        )
    is_resting = (
        not hidden_label
        and not session.attention_request
        and not session.protocol_uncertain
        and session.resting_until is not None
        and session.resting_until > now
        and session.silence.state == SilenceState.NORMAL
    )
    resting_label = (
        f"{t('nav.status_resting', language)} · "
        f"{t('inspector.wake_estimate', language, duration=format_duration(session.resting_until - now))}"
        if is_resting and session.resting_until is not None
        else ""
    )
    status_label = session_status(session, language)
    category_label = hidden_label or {
        "attention": t("nav.cat_attention", language),
        "tool": t("nav.cat_tool", language),
        "model": t("nav.cat_model", language),
        "idle": t("nav.cat_idle", language),
        "failure": t("nav.cat_failure", language),
        "compaction": t("nav.cat_compaction", language),
    }.get(category, status_label)
    badge = None if hidden_label else _session_badge(session, colors, language)
    show_detail = bool(detail and not is_resting and detail not in {category_label, status_label})
    second_line = Text(f"{indent}   ", style=colors["muted"])
    if badge is not None:
        badge_text, badge_color = badge
        second_line.append(f"{badge_text} ", style=f"bold {badge_color}")
        if is_resting:
            second_line.append(resting_label, style=colors["muted"])
        elif show_detail:
            second_line.append(operator_text(detail, max_cells=18), style=colors["muted"])
        elif status_label and status_label != badge_text:
            second_line.append(operator_text(status_label, max_cells=18), style=colors["muted"])
    elif is_resting:
        second_line.append(resting_label, style=colors["muted"])
    else:
        status = operator_text(category_label, max_cells=12 if show_detail else 16)
        text = f"{status} · {operator_text(detail, max_cells=16)}" if show_detail else status
        second_line.append(text, style=colors["muted"])
    age_suffix = f" · {age}"
    fitted = _fit(second_line, width - cell_len(age_suffix))
    fitted.append(" ", style=colors["muted"])
    fitted.append(f"· {age}", style=colors["muted"])
    label.append("\n")
    label.append_text(fitted)
    return NavigationRow(
        label,
        kind="session",
        key=f"session:{session.key}",
        instance_id=instance.instance_id,
        session_key=session.key,
        classes="session-row",
        branch_key=branch_key,
        title=f"{full_title} · {context}" if context else full_title,
    )


def _ancestor_item(
    instance: InstanceSnapshot,
    thread_id: str,
    ancestor: ThreadAncestor | None,
    indent: str,
    branch_key: str,
    branch_open: bool,
    agent_count: int,
    agent_attention: int,
    *,
    width: int,
    colors: Mapping[str, str],
    language: str,
) -> NavigationRow:
    title = operator_text(
        (ancestor.title or ancestor.relation.nickname if ancestor else "") or thread_id[:8],
        max_cells=512,
    )
    label = _session_heading(
        width=width, colors=colors, indent=indent, marker="○", marker_color=colors["muted"],
        title=title, muted=True, branch_key=branch_key, branch_open=branch_open,
        agent_count=agent_count, agent_attention=agent_attention, language=language,
    )
    label.append("\n")
    label.append_text(
        _fit(Text(f"{indent}   {t('nav.no_active_ancestor', language)}", style=colors["muted"]), width)
    )
    return NavigationRow(
        label, kind="ancestor", key=branch_key, instance_id=instance.instance_id,
        classes="session-row", branch_key=branch_key, title=title,
    )


def _session_order(item: SessionHealth) -> tuple[bool, bool, bool, bool, bool, bool, int]:
    return (
        not session_is_visible(item),
        not bool(item.attention_request),
        not bool(item.current_failure),
        item.silence.state != SilenceState.STALL_SUSPECT,
        item.silence.state != SilenceState.OBSERVER_BLIND,
        item.alert_level != "严重",
        item.process.identity.start_time,
    )


def navigation_rows(
    snapshot: MonitorSnapshot,
    *,
    query: str,
    grouped: bool,
    show_hidden: bool,
    collapsed: set[str],
    now: float | None = None,
    expanded_threads: set[str] | None = None,
    width: int = 36,
    colors: Mapping[str, str] = STATE_COLORS,
    session_context: Callable[[SessionHealth], str] | None = None,
    language: str = "zh",
) -> list[NavigationRow]:
    """Project one snapshot into desired rows without touching mounted widgets."""

    projected: list[NavigationRow] = []
    observed_at = time.time() if now is None else now
    for instance in snapshot.instances:
        tree = navigation_tree(instance, show_hidden)
        sessions = {session.session_id: session for session in instance.sessions}
        matches = {
            key for key, session in sessions.items()
            if key not in tree.hidden and (show_hidden or session_is_visible(session))
            and matches_session(session, query)
        }
        if not matches:
            continue
        ancestors = {key: tree.ancestors_of(key) for key in matches}
        included = matches | {parent for chain in ancestors.values() for parent in chain}
        root_sessions: dict[str, list[SessionHealth]] = {}
        for key in sorted(matches):
            chain = ancestors[key]
            root_sessions.setdefault(chain[-1] if chain else key, []).append(sessions[key])
        children: dict[str, list[str]] = {}
        groups: dict[str, list[str]] = {}
        counts: dict[str, int] = {}
        attention: dict[str, int] = {}
        for key in matches:
            if key not in tree.parents:
                continue
            needs_attention = session_attention_item(sessions[key]) is not None
            for ancestor in ancestors[key]:
                counts[ancestor] = counts.get(ancestor, 0) + 1
                if needs_attention:
                    attention[ancestor] = attention.get(ancestor, 0) + 1
        for key in sorted(included):
            if key in tree.parents:
                children.setdefault(tree.parents[key], []).append(key)
                continue
            workspace = thread_workspace(instance, tree, key, grouped, language, sessions=sessions)
            groups.setdefault(workspace, []).append(key)

        for workspace, roots in sorted(groups.items(), key=lambda entry: entry[0].casefold()):
            if workspace:
                group_key = workspace_group_key(instance.instance_id, workspace)
                open_group = group_key not in collapsed
                workspace_sessions = [
                    session for root in roots for session in root_sessions[root]
                ]
                projected.append(
                    _workspace_item(
                        instance,
                        workspace,
                        workspace_sessions,
                        open_group=open_group,
                        width=width,
                        colors=colors,
                        language=language,
                    )
                )
                if not open_group:
                    continue
            ordered = sorted(
                roots,
                key=lambda key: (
                    _session_order(sessions[key])
                    if key in sessions
                    else (True, True, True, True, True, True, 0)
                ),
            )
            pending = [(key, 0) for key in reversed(ordered)]
            while pending:
                key, depth = pending.pop()
                indent = "  " * (min(depth, 4) - 1) + "└ " if depth else ""
                branch_key = thread_branch_key(instance, key) if key in children else ""
                branch_open = bool(branch_key and (query or branch_key in (expanded_threads or ())))
                if key in sessions:
                    projected.append(_session_item(
                        instance, sessions[key], grouped=grouped, now=observed_at, indent=indent,
                        branch_key=branch_key, branch_open=branch_open,
                        agent_count=counts.get(key, 0), agent_attention=attention.get(key, 0),
                        width=width, colors=colors, language=language,
                        context=(
                            operator_text(session_context(sessions[key])) if session_context else ""
                        ),
                    ))
                else:
                    projected.append(_ancestor_item(
                        instance, key, instance.thread_ancestors.get(key), indent, branch_key,
                        branch_open, counts.get(key, 0), attention.get(key, 0),
                        width=width, colors=colors, language=language,
                    ))
                if branch_open:
                    pending.extend((child, depth + 1) for child in reversed(children[key]))
    return projected


def navigation_items(
    snapshot: MonitorSnapshot,
    *,
    query: str,
    grouped: bool,
    show_hidden: bool,
    collapsed: set[str],
    now: float | None = None,
    expanded_threads: set[str] | None = None,
    width: int = 36,
    colors: Mapping[str, str] = STATE_COLORS,
    session_context: Callable[[SessionHealth], str] | None = None,
    language: str = "zh",
) -> list[NavigationItem]:
    return [NavigationItem(row) for row in navigation_rows(
        snapshot, query=query, grouped=grouped, show_hidden=show_hidden,
        collapsed=collapsed, now=now, expanded_threads=expanded_threads, width=width,
        colors=colors, session_context=session_context, language=language,
    )]
