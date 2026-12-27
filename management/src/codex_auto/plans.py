"""Safe account plan identifiers reported by native quota snapshots."""

from __future__ import annotations

_PLAN_LABELS = {
    "free": "Free",
    "go": "Go",
    "plus": "Plus",
    "pro": "Pro",
    "prolite": "Pro Lite",
    "promax": "Pro Max",
    "team": "Team",
    "self_serve_business_prolite": "Self-serve Business Pro Lite",
    "self_serve_business_usage_based": "Self-serve Business Usage-based",
    "business": "Business",
    "ent26": "Ent26",
    "hc_consumption": "HC Consumption",
    "law": "Law",
    "finserv": "Financial Services",
    "enterprise_cbp_automation": "Enterprise CBP Automation",
    "enterprise_cbp_usage_based": "Enterprise CBP Usage-based",
    "enterprise": "Enterprise",
    "edu": "Edu",
    "edu_plus": "Edu Plus",
    "edu_pro": "Edu Pro",
    "sci": "Sci",
    "sci_plus": "Sci Plus",
    "unknown": "Unknown",
}


def normalize_plan(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    plan = value.strip().lower()
    return plan if plan in _PLAN_LABELS else "unknown"


def plan_label(value: str | None, *, en: bool = False) -> str:
    plan = normalize_plan(value)
    if plan is None:
        return "—"
    if plan == "unknown" and not en:
        return "未知"
    return _PLAN_LABELS[plan]
