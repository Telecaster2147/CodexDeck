"""Operator guidance shared by session previews and maintenance results."""

from .. import maintenance_backend as backend


def skipped_ids(plans):
    return {
        tid
        for plan in plans
        for row in backend.library_rows(plan.get("details"))
        for tid in row.get("skipped_shared", {})
    }


def next_steps(plans, lang):
    en = lang == "en"
    hints = []

    def add(zh, english):
        hints.append(english if en else zh)

    for plan in plans:
        step = plan["step"]
        op = step["op"]
        issues = " ".join(plan["issues"])
        if any(word in issues for word in ("PID", "客户端", "正在使用", "后台进程")):
            add("先退出列出的 Codex 客户端。若仍有后台服务，到 F4 选「停止后台服务」预览并确认，再回来重新预览。",
                "Close the listed clients. For idle services, preview and confirm Stop Daemons on F4, then preview again.")
        if "额度" in issues or "正在进行" in issues:
            add("等当前任务结束后点「重新预览」。", "Wait for the running task, then click Re-preview.")
        reasons = set()
        for row in backend.library_rows(plan.get("details")):
            reasons.update(row.get("skipped_shared", {}).values())
        for reason in sorted(reasons):
            if "级联" in reason:
                if op == "delete" and not step.get("subagents"):
                    add("要连同子代理删除，按 Esc 返回 F3 → 删除选中会话 → 勾选「含子代理」（窄屏先点「选项」）→ 按 p 重新预览。",
                        "To include child agents, press Esc → F3 → Delete selection → Subagents (Opts on narrow screens) → p.")
                else:
                    add("在 F3 展开子代理，检查保留的子会话和附属评审。需清理时先单独预览对应类别，再重新预览原操作。",
                        "Expand the F3 tree. Review retained children and reviews separately before retrying.")
            elif "fork" in reason.lower():
                add("保留分支时也要保留原会话。若两者都要删除，在 F3 用空格勾选原会话和依赖分支，再选「删除选中会话」预览。",
                    "Keep the parent if you need its fork. Otherwise select both with Space in F3 and preview Delete selection.")
            elif "align" in reason:
                add("先到 F4 预览「补齐会话索引」，核对归档状态后重试。",
                    "Preview Align session indexes on F4 and check archive status before retrying.")
            elif "父会话" in reason:
                add("在 F3 主会话树按 e 查看父子关系。共享的子会话需保留。",
                    "Press e on the F3 main tree to check parents. Keep children shared by other parents.")
        if reasons and step.get("op") == "delete" and plan.get("estimate", {}).get("target_count"):
            add("只会删除预览中的目标，跳过项会保留。若要一起删除，请先返回调整范围。",
                "Only previewed targets will be deleted. Go back to change the scope if you need the skipped items too.")
    return list(dict.fromkeys(hints))


def result_heading(rows, plans, lang):
    en = lang == "en"
    if not rows or len(rows) != len(plans) or any(
        row["state"] != "已完成" or row.get("error") for row in rows
    ):
        return ("Check results" if en else "未全部完成，请核对结果"), "error"
    skipped = len(skipped_ids(plans))
    if skipped:
        return (f"Finished · {skipped} skipped" if en else f"执行结束 · 跳过 {skipped} 条"), "warning"
    if all(row["op"] in backend.PRUNE | {"delete", "prune-subagents", "prune-history", "clean"}
           for row in rows):
        return ("Cleanup complete" if en else "清理完成"), "default"
    return ("Maintenance complete" if en else "维护完成"), "default"
