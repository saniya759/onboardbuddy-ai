"""HR ROI Analytics service computed live from tenant-scoped database records."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from backend import database as db


def _parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    try:
        if "T" in text:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        return datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def compute_company_analytics(
    company_id: str,
    manager_name: str | None = None,
) -> dict[str, Any]:
    interns = db.get_all_interns(company_id=company_id, manager_name=manager_name)
    intern_ids = {i["id"] for i in interns}
    tickets = [t for t in db.get_tickets(company_id=company_id) if t["intern_id"] in intern_ids]
    leaves = [l for l in db.get_leaves(company_id=company_id) if l["intern_id"] in intern_ids]
    meetings = [m for m in db.get_meetings(intern_id=None, company_id=company_id) if m["intern_id"] in intern_ids]
    interns_with_meeting = {m["intern_id"] for m in meetings}
    interns_pending_meeting = max(0, len(interns) - len(interns_with_meeting))

    now = datetime.now(timezone.utc)
    total_tasks = 0
    completed_tasks = 0
    onboarding_days: list[float] = []
    intern_rows: list[dict[str, Any]] = []
    role_counts: Counter[str] = Counter()

    for intern in interns:
        cl = db.get_checklist_for_intern(intern["id"], company_id=company_id)
        stats = cl["stats"]
        total_tasks += stats["total"]
        completed_tasks += stats["completed"]
        role_counts[intern["role"]] += 1

        joined = _parse_date(intern.get("join_date")) or _parse_date(intern.get("created_at"))
        if joined:
            days = max(0.0, (now - joined).total_seconds() / 86400.0)
            onboarding_days.append(min(days, 365.0))

        intern_tickets = [t for t in tickets if t["intern_id"] == intern["id"] and t["status"] != "resolved"]
        intern_leaves = [l for l in leaves if l["intern_id"] == intern["id"] and l["status"] == "pending_approval"]
        intern_rows.append(
            {
                "id": intern["id"],
                "name": intern["name"],
                "email": intern["email"],
                "role": intern["role"],
                "manager_name": intern["manager_name"],
                "join_date": intern["join_date"],
                "completion_percent": stats["percent"],
                "completed_tasks": stats["completed"],
                "total_tasks": stats["total"],
                "open_tickets_count": len(intern_tickets),
                "pending_leaves_count": len(intern_leaves),
            }
        )

    pending_tickets = [t for t in tickets if t["status"] != "resolved"]
    pending_leaves = [l for l in leaves if l["status"] == "pending_approval"]

    delayed_systems: Counter[str] = Counter(
        t.get("system_name", "Unknown") for t in pending_tickets
    )
    top_delayed = [
        {"system_name": name, "count": cnt} for name, cnt in delayed_systems.most_common(5)
    ]

    completion_rate = round((completed_tasks / total_tasks) * 100) if total_tasks else 0
    avg_days = round(sum(onboarding_days) / len(onboarding_days), 1) if onboarding_days else 0.0

    interns_by_id = {i["id"]: i for i in interns}
    enriched_tickets = [
        {
            **t,
            "intern_name": interns_by_id.get(t["intern_id"], {}).get("name", "Unknown"),
            "intern_role": interns_by_id.get(t["intern_id"], {}).get("role", ""),
        }
        for t in pending_tickets
    ]
    enriched_leaves = [
        {
            **l,
            "intern_name": interns_by_id.get(l["intern_id"], {}).get("name", "Unknown"),
            "intern_role": interns_by_id.get(l["intern_id"], {}).get("role", ""),
        }
        for l in pending_leaves
    ]

    return {
        "kpis": {
            "active_interns": len(interns),
            "avg_onboarding_days": avg_days,
            "scheduled_meetings": len(meetings),
            "interns_with_meeting": len(interns_with_meeting),
            "interns_pending_meeting": interns_pending_meeting,
            "completion_rate": completion_rate,
            "completed_tasks": completed_tasks,
            "total_tasks": total_tasks,
            "pending_tickets": len(pending_tickets),
            "pending_leaves": len(pending_leaves),
        },
        "delayed_systems": top_delayed,
        "role_breakdown": [{"role": r, "count": c} for r, c in role_counts.items()],
        "interns": intern_rows,
        "pending_ticket_queue": enriched_tickets,
        "pending_leave_queue": enriched_leaves,
    }
