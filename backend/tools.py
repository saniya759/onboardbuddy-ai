"""Agent tools and Company Handbook knowledge base for OnboardBuddy AI."""

from __future__ import annotations

from html import escape as html_escape
import os
import re
from pathlib import Path
from typing import Any

from backend import database as db
from backend import mongo_db
from backend.calendar_service import build_ics_invite
from backend.github_service import create_github_issue, invite_to_github_org
from backend.integrations_service import get_provider_config
from backend.notifications import send_email_notification
from backend.rag_service import search_company_handbook
from backend.slack_service import (
    is_slack_notifications_enabled,
    notify_slack_new_leave,
    notify_slack_new_ticket,
    send_slack_message,
)
from backend.teams_service import (
    is_teams_notifications_enabled,
    is_valid_teams_meet_link,
    notify_teams_new_leave,
    notify_teams_new_meeting,
    notify_teams_new_ticket,
    resolve_teams_meeting_link,
    send_teams_message,
)


def _record_audit(
    company_id: str | None,
    action: str,
    target: str = "",
    actor_email: str = "system",
    actor_role: str = "system",
    source: str = "agent",
    details: dict[str, Any] | None = None,
    db_path: str | Path | None = None,
) -> None:
    if not db.use_mongodb(db_path):
        return
    try:
        mongo_db.add_audit_log(
            company_id=company_id or "default",
            action=action,
            target=target,
            actor_email=actor_email,
            actor_role=actor_role,
            source=source,
            details=details,
        )
    except Exception:
        pass

HANDBOOK_DOCS: list[dict[str, Any]] = [
    {
        "id": "timings_wfh",
        "title": "Office Timings & Hybrid WFH Policy",
        "keywords": [
            "timing", "timings", "hours", "office", "shift", "wfh", "work from home",
            "remote", "hybrid", "attendance", "punch", "check in",
        ],
        "content": (
            "Core working hours are 10:00 AM to 7:00 PM IST (Monday to Friday), with flexible "
            "arrival between 9:30 AM and 10:30 AM. Interns follow a hybrid schedule: 3 days in office "
            "(Tue, Wed, Thu) and 2 days WFH (Mon, Fri). For extra WFH days, inform your reporting manager "
            "on Slack at least 1 day in advance."
        ),
    },
    {
        "id": "leave_policy",
        "title": "Leave & Holiday Policy for Interns",
        "keywords": [
            "leave", "leaves", "holiday", "holidays", "chutti", "sick", "casual",
            "vacation", "pto", "absent", "exam", "college",
        ],
        "content": (
            "Interns receive 1 paid casual/sick leave per month plus all official public holidays. "
            "College exam leaves are approved automatically when you share your exam timetable with HR "
            "and your manager 5 days in advance. Apply for leaves in the HR portal and ping your manager on Slack."
        ),
    },
    {
        "id": "stipend_reimbursement",
        "title": "Stipend, Payroll & Expense Reimbursement",
        "keywords": [
            "stipend", "salary", "pay", "payment", "payroll", "bank", "reimburse",
            "reimbursement", "expense", "bill", "travel", "food", "internet", "laptop",
        ],
        "content": (
            "Monthly stipends are credited on the last working day of each month to the bank account "
            "submitted during onboarding. Approved travel or software expenses (up to INR 1,500/month for "
            "home internet with valid GST invoice) can be reimbursed by uploading bills before the 25th."
        ),
    },
    {
        "id": "it_vpn_security",
        "title": "VPN, GitHub & IT Security Guidelines",
        "keywords": [
            "vpn", "github", "repo", "access", "password", "2fa", "security", "laptop",
            "aws", "jira", "figma", "slack", "email", "ticket", "it",
        ],
        "content": (
            "2-Factor Authentication (2FA) is mandatory on Work Email, Slack, and GitHub within 24 hours "
            "of joining. Staging servers and internal databases require the company WireGuard VPN. Never "
            "commit API keys or .env files to GitHub. Request missing tool access via IT tickets."
        ),
    },
    {
        "id": "code_review_git",
        "title": "Engineering Git & Code Review Workflow",
        "keywords": [
            "git", "branch", "pr", "pull request", "code review", "merge", "deploy",
            "testing", "test", "coding", "workflow",
        ],
        "content": (
            "Always create a feature branch from main (e.g., feat/your-task). Write unit tests for new "
            "logic, ensure all tests pass locally, and request at least 1 peer review before merging. "
            "Keep Pull Requests focused and under 300 lines when possible."
        ),
    },
    {
        "id": "support_contacts",
        "title": "HR, IT & Mentor Escalation Contacts",
        "keywords": [
            "hr", "contact", "help", "support", "mentor", "manager", "escalate",
            "problem", "issue", "who", "whom",
        ],
        "content": (
            "IT Helpdesk: #it-helpdesk on Slack (it-support@company.dev, SLA < 4 hours). "
            "HR & Payroll Queries: #hr-onboarding (people-ops@company.dev). "
            "Role & Task Guidance: Reach out to your assigned reporting manager during daily standups."
        ),
    },
]


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_onboarding_checklist",
        "description": (
            "Fetch the role-based Day-1 to Week-2 onboarding checklist and completion progress "
            "for the current intern from the database."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "intern_id": {
                    "type": "integer",
                    "description": "Numeric ID of the intern.",
                },
                "status_filter": {
                    "type": "string",
                    "enum": ["all", "pending", "in_progress", "completed"],
                    "description": "Filter tasks by status. Use 'all' unless user asks only for pending or completed.",
                },
            },
            "required": ["intern_id"],
        },
    },
    {
        "name": "answer_company_faq",
        "description": (
            "Search the official company handbook and policy documents for rules on office timings, "
            "WFH, leave policy, stipend, VPN/IT security, Git/PR workflow, or HR/IT contacts."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keywords or user question about company policy or setup.",
                }
            },
            "required": ["query"],
        },
    },
    {
        "name": "create_access_ticket",
        "description": (
            "Create an IT access request ticket in the database when the intern lacks access to a "
            "tool or system such as GitHub, Jira, Figma, AWS, VPN, Slack, or Analytics DB."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "intern_id": {
                    "type": "integer",
                    "description": "Numeric ID of the intern.",
                },
                "system_name": {
                    "type": "string",
                    "description": "Name of the system/tool needing access (e.g., 'GitHub', 'Jira', 'Figma', 'VPN').",
                },
                "reason": {
                    "type": "string",
                    "description": "Short reason why the intern needs access.",
                },
                "priority": {
                    "type": "string",
                    "enum": ["low", "medium", "high"],
                    "description": "Urgency of the request. Default is 'medium'.",
                },
            },
            "required": ["intern_id", "system_name", "reason"],
        },
    },
    {
        "name": "update_onboarding_progress",
        "description": (
            "Update the status of an onboarding checklist task in the database when an intern says "
            "they completed or started a task (e.g., 'GitHub setup done', 'completed email login')."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "intern_id": {
                    "type": "integer",
                    "description": "Numeric ID of the intern.",
                },
                "task_identifier": {
                    "type": "string",
                    "description": "Task ID number (e.g. '2') or keywords from the task title (e.g. 'GitHub', 'Email', 'FastAPI').",
                },
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "completed"],
                    "description": "New status for the task. Usually 'completed'.",
                },
            },
            "required": ["intern_id", "task_identifier", "status"],
        },
    },
    {
        "name": "get_manager_summary",
        "description": (
            "Generate a structured onboarding progress summary for the intern's reporting manager, "
            "including completed tasks, pending tasks, and open IT access blockers."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "intern_id": {
                    "type": "integer",
                    "description": "Numeric ID of the intern.",
                }
            },
            "required": ["intern_id"],
        },
    },
    {
        "name": "schedule_checkin_meeting",
        "description": (
            "HR/Manager-only tool: schedule a 1-on-1 Microsoft Teams onboarding check-in meeting "
            "for an intern and email the clickable Teams meeting link plus an .ics calendar invite attachment."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "intern_id": {
                    "type": "integer",
                    "description": "Numeric ID of the intern.",
                },
                "topic": {
                    "type": "string",
                    "description": "Agenda or topic of the 1-on-1 meeting (e.g., 'Week 1 check-in').",
                },
                "scheduled_date": {
                    "type": "string",
                    "description": "Meeting date (e.g., '2026-12-12' or 'Tomorrow').",
                },
                "scheduled_time": {
                    "type": "string",
                    "description": "Meeting time (e.g., '11:00 AM').",
                },
                "meet_link": {
                    "type": "string",
                    "description": "Optional Microsoft Teams meeting URL (uses Microsoft Graph or saved Default Teams Link if empty).",
                },
                "recipient_email": {
                    "type": "string",
                    "description": "Optional recipient email override (defaults to the intern's email address).",
                },
            },
            "required": ["intern_id", "topic", "scheduled_date", "scheduled_time"],
        },
    },
    {
        "name": "apply_intern_leave",
        "description": (
            "Submit a casual, sick, or college exam leave request for the intern in the database."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "intern_id": {
                    "type": "integer",
                    "description": "Numeric ID of the intern.",
                },
                "leave_date": {
                    "type": "string",
                    "description": "Date of leave (e.g., '2026-12-15').",
                },
                "leave_type": {
                    "type": "string",
                    "enum": ["casual", "sick", "exam"],
                    "description": "Type of leave: casual, sick, or exam.",
                },
                "reason": {
                    "type": "string",
                    "description": "Short reason for the leave request.",
                },
            },
            "required": ["intern_id", "leave_date", "leave_type", "reason"],
        },
    },
    {
        "name": "send_slack_message",
        "description": (
            "Post a message or status update to the company's connected Slack channel."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Message text to post in Slack.",
                },
                "channel": {
                    "type": "string",
                    "description": "Optional Slack channel (e.g., '#hr-onboarding'). Leave empty to use default channel.",
                },
                "confirm": {
                    "type": "boolean",
                    "description": "Set true when the user explicitly asked to send this Slack message.",
                },
            },
            "required": ["text", "confirm"],
        },
    },
    {
        "name": "send_teams_message",
        "description": (
            "Post a notification card or update to the company's connected Microsoft Teams webhook channel."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Message text to post in Microsoft Teams.",
                },
                "title": {
                    "type": "string",
                    "description": "Optional card title (default: 'OnboardBuddy AI').",
                },
                "confirm": {
                    "type": "boolean",
                    "description": "Set true when the user explicitly asked to send this Microsoft Teams message.",
                },
            },
            "required": ["text", "confirm"],
        },
    },
    {
        "name": "invite_to_github_org",
        "description": (
            "Invite a GitHub username to the company's connected GitHub organization."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "github_username": {
                    "type": "string",
                    "description": "GitHub username without @ (e.g., 'aarav-dev').",
                },
                "confirm": {
                    "type": "boolean",
                    "description": "Set true when the user explicitly asked to send this GitHub org invitation.",
                },
            },
            "required": ["github_username", "confirm"],
        },
    },
    {
        "name": "create_github_issue",
        "description": (
            "Create a GitHub issue in a repository inside the company's connected GitHub organization."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Repository name (e.g., 'onboarding' or 'owner/repo').",
                },
                "title": {
                    "type": "string",
                    "description": "Short issue title.",
                },
                "body": {
                    "type": "string",
                    "description": "Optional issue description.",
                },
                "confirm": {
                    "type": "boolean",
                    "description": "Set true when the user explicitly asked to create this GitHub issue.",
                },
            },
            "required": ["repo", "title", "confirm"],
        },
    },
    {
        "name": "get_connected_integrations",
        "description": (
            "Check which company integrations (GitHub, Slack, Microsoft Teams, Gmail SMTP Email) "
            "are currently connected for this workspace."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
]

INTERN_TOOL_SCHEMAS: list[dict[str, Any]] = [
    schema for schema in TOOL_SCHEMAS if schema["name"] != "schedule_checkin_meeting"
]


def tool_get_onboarding_checklist(
    intern_id: int,
    status_filter: str = "all",
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    intern = db.get_intern(intern_id, db_path=db_path, company_id=company_id)
    if not intern:
        return {"ok": False, "error": f"Intern with ID {intern_id} not found."}

    checklist = db.get_checklist_for_intern(
        intern_id, status_filter=status_filter, db_path=db_path, company_id=company_id
    )
    return {
        "ok": True,
        "intern": {
            "id": intern["id"],
            "name": intern["name"],
            "role": intern["role"],
            "manager_name": intern["manager_name"],
        },
        "stats": checklist["stats"],
        "items": [
            {
                "id": item["id"],
                "day_range": item["day_range"],
                "title": item["title"],
                "description": item["description"],
                "status": item["status"],
            }
            for item in checklist["items"]
        ],
    }


def tool_answer_company_faq(
    query: str,
    company_id: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    rag_matches: list[dict[str, Any]] = []
    if db.use_mongodb(db_path):
        rag_matches = search_company_handbook(query, company_id=company_id, top_k=3)

    tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
    scored: list[tuple[int, dict[str, Any]]] = []

    for doc in HANDBOOK_DOCS:
        score = 0
        title_tokens = set(re.findall(r"[a-z0-9]+", doc["title"].lower()))
        content_tokens = set(re.findall(r"[a-z0-9]+", doc["content"].lower()))

        for kw in doc["keywords"]:
            if kw in query.lower():
                score += 4
            elif any(part in tokens for part in kw.split()):
                score += 2

        score += len(tokens & title_tokens) * 2
        score += len(tokens & content_tokens)

        if score > 0:
            scored.append((score, doc))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    default_matches = [
        {"id": doc["id"], "title": doc["title"], "policy": doc["content"], "source": "default_handbook"}
        for _, doc in scored[:3]
    ]

    if rag_matches:
        combined = list(rag_matches[:2])
        for m in default_matches:
            if len(combined) >= 3:
                break
            combined.append(m)
        return {"ok": True, "source": "uploaded_handbook", "matches": combined}

    matches = default_matches

    if not matches:
        return {
            "ok": True,
            "matches": [],
            "note": (
                "No exact handbook section matched. Escalate to #hr-onboarding (people-ops@company.dev) "
                "or #it-helpdesk (it-support@company.dev)."
            ),
        }

    return {"ok": True, "matches": matches}


def tool_create_access_ticket(
    intern_id: int,
    system_name: str,
    reason: str,
    priority: str = "medium",
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    intern = db.get_intern(intern_id, db_path=db_path, company_id=company_id)
    if not intern:
        return {"ok": False, "error": f"Intern with ID {intern_id} not found."}

    clean_system = system_name.strip() or "General Workspace Tool"
    clean_reason = reason.strip() or f"Onboarding access requested by {intern['name']}."

    ticket, created_new = db.create_ticket_record(
        intern_id=intern_id,
        system_name=clean_system,
        reason=clean_reason,
        priority=priority,
        db_path=db_path,
        company_id=company_id,
    )
    email_status = None
    slack_status = None
    teams_status = None
    if created_new:
        email_cfg = get_provider_config("email", company_id=company_id) if db.use_mongodb(db_path) else {}
        it_email = str(email_cfg.get("it_team_email") or os.getenv("IT_TEAM_EMAIL", "")).strip()
        if it_email:
            email_status = send_email_notification(
                to_email=it_email,
                subject=f"[{ticket['ticket_code']}] IT Access Request: {ticket['system_name']}",
                body=(
                    f"Intern: {intern['name']} ({intern['email']})\n"
                    f"Role: {intern['role']}\n"
                    f"System: {ticket['system_name']}\n"
                    f"Priority: {ticket['priority']}\n"
                    f"Reason: {ticket['reason']}\n"
                ),
                company_id=company_id,
            )
        slack_status = notify_slack_new_ticket(ticket, intern, company_id=company_id)
        teams_status = notify_teams_new_ticket(ticket, intern, company_id=company_id)
        _record_audit(
            company_id=company_id or intern.get("company_id"),
            action="create_access_ticket",
            target=ticket["ticket_code"],
            actor_email=intern.get("email", "intern"),
            actor_role="intern",
            details={"system_name": ticket["system_name"], "priority": ticket["priority"]},
            db_path=db_path,
        )
    return {
        "ok": True,
        "created_new": created_new,
        "message": (
            f"Created new IT access ticket {ticket['ticket_code']} for {ticket['system_name']}."
            if created_new
            else f"An active ticket {ticket['ticket_code']} already exists for {ticket['system_name']}."
        ),
        "ticket": ticket,
        "email_notification": email_status,
        "slack_notification": slack_status,
        "teams_notification": teams_status,
    }


def tool_update_onboarding_progress(
    intern_id: int,
    task_identifier: str,
    status: str = "completed",
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    intern = db.get_intern(intern_id, db_path=db_path, company_id=company_id)
    if not intern:
        return {"ok": False, "error": f"Intern with ID {intern_id} not found."}

    checklist = db.get_checklist_for_intern(
        intern_id, status_filter="all", db_path=db_path, company_id=company_id
    )
    items = checklist["items"]
    if not items:
        return {"ok": False, "error": "No checklist items found for this intern."}

    raw_id = str(task_identifier).strip().lstrip("#")
    matched_item: dict[str, Any] | None = None

    if raw_id.isdigit():
        numeric_id = int(raw_id)
        for item in items:
            if item["id"] == numeric_id:
                matched_item = item
                break

    if matched_item is None:
        query_lower = raw_id.lower()
        query_tokens = set(re.findall(r"[a-z0-9]+", query_lower))
        best_score = 0
        for item in items:
            title_lower = item["title"].lower()
            desc_lower = item["description"].lower()
            score = 0
            if query_lower and query_lower in title_lower:
                score += 10
            elif query_lower and query_lower in desc_lower:
                score += 5
            title_tokens = set(re.findall(r"[a-z0-9]+", title_lower))
            desc_tokens = set(re.findall(r"[a-z0-9]+", desc_lower))
            score += len(query_tokens & title_tokens) * 3
            score += len(query_tokens & desc_tokens)

            if score > best_score:
                best_score = score
                matched_item = item

        if best_score == 0:
            matched_item = None

    if matched_item is None:
        return {
            "ok": False,
            "error": f"Could not find a checklist task matching '{task_identifier}'.",
            "available_tasks": [{"id": i["id"], "title": i["title"], "status": i["status"]} for i in items],
        }

    normalized_status = status.strip().lower()
    if normalized_status not in {"pending", "in_progress", "completed"}:
        normalized_status = "completed"

    updated = db.update_checklist_item_status(
        matched_item["id"], normalized_status, db_path=db_path, company_id=company_id
    )
    refreshed = db.get_checklist_for_intern(
        intern_id, status_filter="all", db_path=db_path, company_id=company_id
    )
    return {
        "ok": True,
        "updated_task": updated,
        "stats": refreshed["stats"],
    }


def tool_get_manager_summary(
    intern_id: int,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    intern = db.get_intern(intern_id, db_path=db_path, company_id=company_id)
    if not intern:
        return {"ok": False, "error": f"Intern with ID {intern_id} not found."}

    checklist = db.get_checklist_for_intern(
        intern_id, status_filter="all", db_path=db_path, company_id=company_id
    )
    tickets = db.get_tickets(intern_id=intern_id, db_path=db_path, company_id=company_id)
    stats = checklist["stats"]

    completed_titles = [i["title"] for i in checklist["items"] if i["status"] == "completed"]
    pending_titles = [
        f"[{i['day_range']}] {i['title']}"
        for i in checklist["items"]
        if i["status"] != "completed"
    ]
    open_tickets = [t for t in tickets if t["status"] == "open"]

    if stats["total"] > 0 and stats["completed"] == stats["total"] and not open_tickets:
        readiness = "Onboarding Complete"
    elif open_tickets:
        readiness = "Active - Waiting on IT Access Ticket(s)"
    elif stats["completed"] > 0:
        readiness = "On Track"
    else:
        readiness = "Just Started"

    return {
        "ok": True,
        "intern_name": intern["name"],
        "role": intern["role"],
        "manager_name": intern["manager_name"],
        "join_date": intern["join_date"],
        "readiness_status": readiness,
        "completion_stats": stats,
        "completed_tasks": completed_titles,
        "remaining_tasks": pending_titles,
        "open_tickets": [
            {
                "ticket_code": t["ticket_code"],
                "system_name": t["system_name"],
                "priority": t["priority"],
                "status": t["status"],
            }
            for t in open_tickets
        ],
    }


def tool_schedule_checkin_meeting(
    intern_id: int,
    topic: str,
    scheduled_date: str,
    scheduled_time: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
    meet_link: str = "",
    recipient_email: str = "",
    confirm: bool = True,
    require_meet_link: bool = False,
    actor_email: str = "system",
    actor_role: str = "hr_admin",
    source: str = "agent",
) -> dict[str, Any]:
    intern = db.get_intern(intern_id, db_path=db_path, company_id=company_id)
    if not intern:
        return {"ok": False, "error": f"Intern with ID {intern_id} not found."}

    clean_topic = (topic or "").strip() or "Onboarding Check-in"
    clean_date = (scheduled_date or "").strip() or "Tomorrow"
    clean_time = (scheduled_time or "").strip() or "11:00 AM"
    target_email = (recipient_email or "").strip() or str(intern.get("email") or "").strip()
    explicit_link = (meet_link or "").strip()

    if not confirm:
        # Resolve preview without generating extra external meetings unless Graph isn't needed
        preview_link = explicit_link
        if preview_link and not is_valid_teams_meet_link(preview_link):
            return {
                "ok": False,
                "error": (
                    "That Teams meeting link is incomplete (example/placeholder URL). "
                    "Open Microsoft Teams -> Calendar -> Meet now -> Get a link to share, and paste the full real URL."
                ),
            }
        if not preview_link:
            cid_p = company_id or intern.get("company_id")
            if cid_p and db.use_mongodb(db_path):
                t_cfg = get_provider_config("teams", company_id=cid_p)
                preview_link = str(t_cfg.get("default_meet_link") or "").strip()
                has_graph = bool(
                    t_cfg.get("graph_tenant_id")
                    and t_cfg.get("graph_client_id")
                    and t_cfg.get("graph_client_secret")
                    and t_cfg.get("graph_organizer_email")
                )
            else:
                preview_link = (os.getenv("TEAMS_DEFAULT_MEET_LINK") or "").strip()
                has_graph = False
            if not preview_link and has_graph:
                preview_link = "(Auto-generated via Microsoft Graph API on confirm)"
        if require_meet_link and not preview_link:
            return {
                "ok": False,
                "error": (
                    "Please enter a Microsoft Teams meeting link (get one in 3 sec: Teams -> Calendar -> Meet now -> "
                    "Get a link to share), or save Default Teams Meeting Link / Microsoft Graph in Integrations."
                ),
            }
        return {
            "ok": True,
            "preview": True,
            "confirm_required": True,
            "action": "schedule_checkin_meeting",
            "recipient_email": target_email,
            "meet_link": preview_link,
            "message": (
                f"PREVIEW: Would schedule 1-on-1 Microsoft Teams meeting with {intern['name']} "
                f"({target_email}) on {clean_date} at {clean_time} for '{clean_topic}' and email the Teams link directly "
                f"(no .ics attachment)."
            ),
        }

    link_res = resolve_teams_meeting_link(
        subject=clean_topic,
        scheduled_date=clean_date,
        scheduled_time=clean_time,
        explicit_link=explicit_link,
        company_id=company_id or intern.get("company_id"),
    )
    resolved_link = str(link_res.get("meet_link") or "").strip()
    if require_meet_link and not resolved_link:
        return {
            "ok": False,
            "error": str(
                link_res.get("reason")
                or "Please provide a Microsoft Teams meeting link before emailing the intern."
            ),
        }

    meeting = db.create_meeting_record(
        intern_id=intern_id,
        manager_name=intern["manager_name"],
        topic=clean_topic,
        scheduled_date=clean_date,
        scheduled_time=clean_time,
        db_path=db_path,
        company_id=company_id,
        meet_link=resolved_link,
        recipient_email=target_email,
    )

    email_status = None
    if target_email:
        teams_line = (
            f"Join Microsoft Teams Meeting:\n{resolved_link}\n"
            if resolved_link
            else "Microsoft Teams link will be shared separately by HR.\n"
        )
        plain_body = (
            f"Hi {intern['name']},\n\n"
            f"HR has scheduled your 1-on-1 onboarding check-in meeting on Microsoft Teams.\n\n"
            f"Meeting Ref: {meeting['meeting_code']}\n"
            f"Topic: {meeting['topic']}\n"
            f"Manager: {meeting['manager_name']}\n"
            f"Date & Time: {meeting['scheduled_date']} at {meeting['scheduled_time']}\n\n"
            f"{teams_line}\n"
            f"Simply click the Teams link above to join directly — no calendar file download needed.\n"
        )
        link_btn_html = (
            f"""
            <p style="margin:20px 0;">
              <a href="{html_escape(resolved_link)}"
                 style="display:inline-block;background:#4f46e5;color:#ffffff;padding:12px 22px;border-radius:8px;text-decoration:none;font-weight:600;">
                Join Microsoft Teams Meeting
              </a>
            </p>
            <p style="font-size:13px;color:#475569;">Direct link: <a href="{html_escape(resolved_link)}">{html_escape(resolved_link)}</a></p>
            """
            if resolved_link
            else ""
        )
        html_body = (
            f"<div style='font-family:Segoe UI,Arial,sans-serif;max-width:560px;color:#0f172a;line-height:1.5;'>"
            f"<h2 style='color:#4f46e5;margin-bottom:8px;'>1-on-1 Onboarding Check-in</h2>"
            f"<p>Hi <strong>{html_escape(intern['name'])}</strong>,</p>"
            f"<p>HR has scheduled your 1-on-1 onboarding check-in on Microsoft Teams:</p>"
            f"<ul style='padding-left:18px;'>"
            f"<li><strong>Meeting Ref:</strong> {html_escape(meeting['meeting_code'])}</li>"
            f"<li><strong>Topic:</strong> {html_escape(meeting['topic'])}</li>"
            f"<li><strong>Manager:</strong> {html_escape(meeting['manager_name'])}</li>"
            f"<li><strong>When:</strong> {html_escape(meeting['scheduled_date'])} at {html_escape(meeting['scheduled_time'])}</li>"
            f"</ul>"
            f"{link_btn_html}"
            f"</div>"
        )
        ics_description = (
            f"{meeting['topic']}\n\nManager: {meeting['manager_name']}\nMeeting Ref: {meeting['meeting_code']}"
            + (f"\n\nJoin Microsoft Teams Meeting:\n{resolved_link}" if resolved_link else "")
        )
        ics_content = build_ics_invite(
            summary=f"1-on-1 Check-in: {meeting['topic']}",
            description=ics_description,
            scheduled_date=meeting["scheduled_date"],
            scheduled_time=meeting["scheduled_time"],
            organizer_email=str(intern.get("manager_email") or intern.get("email") or ""),
            attendee_email=target_email,
        )
        email_status = send_email_notification(
            to_email=target_email,
            subject=f"[{meeting['meeting_code']}] Teams 1-on-1 Check-in: {meeting['topic']}",
            body=plain_body,
            html_body=html_body,
            ics_content=ics_content,
            ics_filename=f"{meeting['meeting_code']}.ics",
            company_id=company_id,
        )

    teams_status = notify_teams_new_meeting(meeting, intern, company_id=company_id)
    _record_audit(
        company_id=company_id or intern.get("company_id"),
        action="schedule_checkin_meeting",
        target=meeting["meeting_code"],
        actor_email=actor_email,
        actor_role=actor_role,
        source=source,
        details={
            "intern_id": intern_id,
            "recipient_email": target_email,
            "has_meet_link": bool(resolved_link),
        },
        db_path=db_path,
    )

    return {
        "ok": True,
        "message": (
            f"Scheduled Microsoft Teams check-in {meeting['meeting_code']} for {intern['name']} "
            f"on {meeting['scheduled_date']} at {meeting['scheduled_time']}."
        ),
        "meeting": meeting,
        "teams_meeting": link_res,
        "email_notification": email_status,
        "teams_notification": teams_status,
    }


def tool_apply_intern_leave(
    intern_id: int,
    leave_date: str,
    leave_type: str,
    reason: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    intern = db.get_intern(intern_id, db_path=db_path, company_id=company_id)
    if not intern:
        return {"ok": False, "error": f"Intern with ID {intern_id} not found."}

    leave = db.create_leave_record(
        intern_id=intern_id,
        leave_date=leave_date or "2026-12-15",
        leave_type=leave_type or "casual",
        reason=reason or "Personal leave request",
        db_path=db_path,
        company_id=company_id,
    )
    email_cfg = get_provider_config("email", company_id=company_id) if db.use_mongodb(db_path) else {}
    manager_email = str(email_cfg.get("manager_email") or os.getenv("MANAGER_EMAIL", "")).strip()
    email_status = None
    if manager_email:
        email_status = send_email_notification(
            to_email=manager_email,
            subject=f"[{leave['leave_code']}] Leave Request from {intern['name']}",
            body=(
                f"Intern: {intern['name']} ({intern['email']})\n"
                f"Type: {leave['leave_type']}\n"
                f"Date: {leave['leave_date']}\n"
                f"Reason: {leave['reason']}\n"
            ),
            company_id=company_id,
        )
    slack_status = notify_slack_new_leave(leave, intern, company_id=company_id)
    teams_status = notify_teams_new_leave(leave, intern, company_id=company_id)
    return {
        "ok": True,
        "message": (
            f"Submitted {leave['leave_type']} leave request {leave['leave_code']} for {leave['leave_date']} "
            f"(Status: {leave['status']})."
        ),
        "leave": leave,
        "email_notification": email_status,
        "slack_notification": slack_status,
        "teams_notification": teams_status,
    }


def tool_list_interns_overview(
    db_path: str | Path | None = None,
    company_id: str | None = None,
    manager_name: str | None = None,
) -> dict[str, Any]:
    """Return all onboarded interns with checklist progress, open tickets, and pending leaves."""
    interns = db.get_all_interns(db_path=db_path, company_id=company_id, manager_name=manager_name)
    overview: list[dict[str, Any]] = []
    for intern in interns:
        checklist = db.get_checklist_for_intern(
            intern["id"], status_filter="all", db_path=db_path, company_id=company_id
        )
        tickets = db.get_tickets(intern_id=intern["id"], db_path=db_path, company_id=company_id)
        leaves = db.get_leaves(intern_id=intern["id"], db_path=db_path, company_id=company_id)
        open_tickets = [t for t in tickets if t["status"] != "resolved"]
        pending_leaves = [l for l in leaves if l["status"] == "pending_approval"]
        overview.append(
            {
                "id": intern["id"],
                "name": intern["name"],
                "email": intern["email"],
                "role": intern["role"],
                "manager_name": intern["manager_name"],
                "join_date": intern["join_date"],
                "checklist_stats": checklist["stats"],
                "open_tickets_count": len(open_tickets),
                "pending_leaves_count": len(pending_leaves),
            }
        )
    return {"ok": True, "count": len(overview), "interns": overview}


def tool_get_pending_tickets(
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Return all unresolved IT access tickets enriched with intern details."""
    interns_by_id = {
        i["id"]: i for i in db.get_all_interns(db_path=db_path, company_id=company_id)
    }
    tickets = db.get_tickets(intern_id=None, db_path=db_path, company_id=company_id)
    pending: list[dict[str, Any]] = []
    for ticket in tickets:
        if ticket["status"] == "resolved":
            continue
        intern = interns_by_id.get(ticket["intern_id"], {})
        pending.append(
            {
                **ticket,
                "intern_name": intern.get("name", "Unknown"),
                "intern_email": intern.get("email", ""),
            }
        )
    return {"ok": True, "count": len(pending), "tickets": pending}


def tool_get_pending_leaves(
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Return all leave requests awaiting approval enriched with intern details."""
    interns_by_id = {
        i["id"]: i for i in db.get_all_interns(db_path=db_path, company_id=company_id)
    }
    leaves = db.get_leaves(intern_id=None, db_path=db_path, company_id=company_id)
    pending: list[dict[str, Any]] = []
    for leave in leaves:
        if leave["status"] != "pending_approval":
            continue
        intern = interns_by_id.get(leave["intern_id"], {})
        pending.append(
            {
                **leave,
                "intern_name": intern.get("name", "Unknown"),
                "intern_role": intern.get("role", ""),
                "manager_name": intern.get("manager_name", ""),
            }
        )
    return {"ok": True, "count": len(pending), "leaves": pending}


def tool_resolve_ticket(
    ticket_id: int,
    confirm: bool = False,
    db_path: str | Path | None = None,
    company_id: str | None = None,
    actor_email: str = "system",
    actor_role: str = "hr_admin",
    source: str = "agent",
) -> dict[str, Any]:
    """Mark an IT access ticket as resolved (requires confirm=True)."""
    existing = db.get_ticket(ticket_id=ticket_id, db_path=db_path, company_id=company_id)
    if not existing:
        return {"ok": False, "error": f"Ticket with ID {ticket_id} not found."}

    if not confirm:
        return {
            "ok": True,
            "preview": True,
            "confirm_required": True,
            "action": "resolve_ticket",
            "ticket": existing,
            "message": (
                f"PREVIEW: Would mark ticket {existing['ticket_code']} ({existing['system_name']}, "
                f"current status: {existing['status']}) as 'resolved'. Re-run with confirm=True to apply."
            ),
        }

    updated = db.update_ticket_status(
        ticket_id=ticket_id, status="resolved", db_path=db_path, company_id=company_id
    )
    _record_audit(
        company_id=company_id or existing.get("company_id"),
        action="resolve_ticket",
        target=updated["ticket_code"],
        actor_email=actor_email,
        actor_role=actor_role,
        source=source,
        details={"system_name": updated["system_name"]},
        db_path=db_path,
    )

    cid = company_id or updated.get("company_id")
    intern = db.get_intern(updated.get("intern_id"), db_path=db_path, company_id=cid)
    intern_name = str((intern or {}).get("name") or "Intern")
    intern_email = str((intern or {}).get("email") or "").strip()
    email_status = slack_status = teams_status = None
    if intern_email:
        email_status = send_email_notification(
            to_email=intern_email,
            subject=f"[{updated['ticket_code']}] IT access resolved: {updated['system_name']}",
            body=(
                f"Hi {intern_name},\n\n"
                f"Good news — your IT access ticket {updated['ticket_code']} for "
                f"{updated['system_name']} has been resolved.\n\n"
                f"You should now have access. If you still face issues, please reply to HR.\n"
            ),
            company_id=cid,
        )
    if is_slack_notifications_enabled(company_id=cid):
        slack_status = send_slack_message(
            channel=None,
            text=(
                f"Ticket *{updated['ticket_code']}* ({updated['system_name']}) RESOLVED\n"
                f"• Intern: {intern_name}"
            ),
            company_id=cid,
        )
    if is_teams_notifications_enabled(company_id=cid):
        teams_status = send_teams_message(
            title="IT Ticket Resolved",
            text=f"{updated['ticket_code']} — {updated['system_name']} — {intern_name}",
            company_id=cid,
        )

    return {
        "ok": True,
        "message": f"Ticket {updated['ticket_code']} ({updated['system_name']}) marked as resolved.",
        "ticket": updated,
        "email_notification": email_status,
        "slack_notification": slack_status,
        "teams_notification": teams_status,
    }


def tool_decide_leave(
    leave_id: int,
    approve: bool,
    confirm: bool = False,
    db_path: str | Path | None = None,
    company_id: str | None = None,
    actor_email: str = "system",
    actor_role: str = "hr_admin",
    source: str = "agent",
) -> dict[str, Any]:
    """Approve or reject a pending intern leave request (requires confirm=True)."""
    existing = db.get_leave(leave_id=leave_id, db_path=db_path, company_id=company_id)
    if not existing:
        return {"ok": False, "error": f"Leave request with ID {leave_id} not found."}

    new_status = "approved" if approve else "rejected"
    if not confirm:
        return {
            "ok": True,
            "preview": True,
            "confirm_required": True,
            "action": "decide_leave",
            "proposed_status": new_status,
            "leave": existing,
            "message": (
                f"PREVIEW: Would mark leave {existing['leave_code']} ({existing['leave_date']}, "
                f"{existing['leave_type']}) as '{new_status}'. Re-run with confirm=True to apply."
            ),
        }

    updated = db.update_leave_status(
        leave_id=leave_id, status=new_status, db_path=db_path, company_id=company_id
    )
    _record_audit(
        company_id=company_id or existing.get("company_id"),
        action="decide_leave",
        target=updated["leave_code"],
        actor_email=actor_email,
        actor_role=actor_role,
        source=source,
        details={"status": new_status},
        db_path=db_path,
    )

    cid = company_id or updated.get("company_id")
    intern = db.get_intern(updated.get("intern_id"), db_path=db_path, company_id=cid)
    intern_name = str((intern or {}).get("name") or "Intern")
    intern_email = str((intern or {}).get("email") or "").strip()
    email_status = slack_status = teams_status = None
    if intern_email:
        email_status = send_email_notification(
            to_email=intern_email,
            subject=f"[{updated['leave_code']}] Leave request {new_status.title()}",
            body=(
                f"Hi {intern_name},\n\n"
                f"Your {updated['leave_type']} leave request {updated['leave_code']} "
                f"for {updated['leave_date']} has been {new_status}.\n\n"
                f"Reason on file: {updated.get('reason', '')}\n"
            ),
            company_id=cid,
        )
    if is_slack_notifications_enabled(company_id=cid):
        slack_status = send_slack_message(
            channel=None,
            text=(
                f"Leave *{updated['leave_code']}* ({updated['leave_type']}, {updated['leave_date']}) "
                f"for {intern_name} → *{new_status.upper()}*"
            ),
            company_id=cid,
        )
    if is_teams_notifications_enabled(company_id=cid):
        teams_status = send_teams_message(
            title=f"Leave {new_status.title()}",
            text=f"{updated['leave_code']} — {intern_name} — {updated['leave_date']}",
            company_id=cid,
        )

    return {
        "ok": True,
        "message": f"Leave request {updated['leave_code']} marked as {new_status}.",
        "leave": updated,
        "email_notification": email_status,
        "slack_notification": slack_status,
        "teams_notification": teams_status,
    }


def tool_send_slack_message(
    text: str,
    channel: str = "",
    confirm: bool = False,
    company_id: str | None = None,
    actor_email: str = "system",
    actor_role: str = "hr_admin",
    source: str = "agent",
) -> dict[str, Any]:
    """Send a Slack message to a channel (requires confirm=True)."""
    cid = company_id or ("default" if db.use_mongodb() else None)
    cfg = get_provider_config("slack", company_id=cid) if cid else {}
    target_channel = (
        (channel or "").strip()
        or str(cfg.get("default_channel") or "").strip()
        or (os.getenv("SLACK_DEFAULT_CHANNEL") or "").strip()
    )
    if not confirm:
        return {
            "ok": True,
            "preview": True,
            "confirm_required": True,
            "action": "send_slack_message",
            "channel": target_channel or "(SLACK_DEFAULT_CHANNEL)",
            "text": text,
            "message": (
                f"PREVIEW: Would post Slack message to '{target_channel or 'default channel'}'. "
                "Re-run with confirm=True to send."
            ),
        }
    res = send_slack_message(channel=channel, text=text, company_id=company_id)
    if res.get("ok"):
        _record_audit(
            company_id=company_id,
            action="send_slack_message",
            target=res.get("channel", target_channel),
            actor_email=actor_email,
            actor_role=actor_role,
            source=source,
            details={"text_len": len(text or "")},
        )
    return res


def tool_send_teams_message(
    text: str,
    title: str = "OnboardBuddy AI",
    confirm: bool = False,
    company_id: str | None = None,
    actor_email: str = "system",
    actor_role: str = "hr_admin",
    source: str = "agent",
) -> dict[str, Any]:
    """Send a notification card to Microsoft Teams (requires confirm=True)."""
    cid = company_id or ("default" if db.use_mongodb() else None)
    cfg = get_provider_config("teams", company_id=cid) if cid else {}
    target_channel = (
        str(cfg.get("channel_name") or "").strip()
        or (os.getenv("TEAMS_CHANNEL_NAME") or "Teams Channel").strip()
    )
    if not confirm:
        return {
            "ok": True,
            "preview": True,
            "confirm_required": True,
            "action": "send_teams_message",
            "channel": target_channel,
            "text": text,
            "message": (
                f"PREVIEW: Would post Microsoft Teams notification to '{target_channel}'. "
                "Re-run with confirm=True to send."
            ),
        }
    res = send_teams_message(text=text, title=title or "OnboardBuddy AI", company_id=company_id)
    if res.get("ok"):
        _record_audit(
            company_id=company_id,
            action="send_teams_message",
            target=res.get("channel", target_channel),
            actor_email=actor_email,
            actor_role=actor_role,
            source=source,
            details={"text_len": len(text or "")},
        )
    return res


def tool_invite_to_github_org(
    github_username: str,
    confirm: bool = False,
    company_id: str | None = None,
    actor_email: str = "system",
    actor_role: str = "hr_admin",
    source: str = "agent",
) -> dict[str, Any]:
    """Invite a GitHub user to the configured GitHub organization (requires confirm=True)."""
    username = (github_username or "").strip().lstrip("@")
    cid = company_id or ("default" if db.use_mongodb() else None)
    cfg = get_provider_config("github", company_id=cid) if cid else {}
    org = (
        str(cfg.get("org") or "").strip()
        or (os.getenv("GITHUB_ORG") or "").strip()
        or "(GITHUB_ORG)"
    )
    if not confirm:
        return {
            "ok": True,
            "preview": True,
            "confirm_required": True,
            "action": "invite_to_github_org",
            "org": org,
            "github_username": username,
            "message": (
                f"PREVIEW: Would invite GitHub user '@{username}' to organization '{org}'. "
                "Re-run with confirm=True to send invitation."
            ),
        }
    res = invite_to_github_org(github_username=github_username, company_id=company_id)
    if res.get("ok"):
        _record_audit(
            company_id=company_id,
            action="invite_to_github_org",
            target=f"@{username}",
            actor_email=actor_email,
            actor_role=actor_role,
            source=source,
            details={"org": res.get("org", org)},
        )
    return res


def tool_create_github_issue(
    repo: str,
    title: str,
    body: str = "",
    confirm: bool = False,
    company_id: str | None = None,
    actor_email: str = "system",
    actor_role: str = "hr_admin",
    source: str = "agent",
) -> dict[str, Any]:
    """Create a GitHub issue in the specified repository (requires confirm=True)."""
    clean_repo = (repo or "").strip()
    cid = company_id or ("default" if db.use_mongodb() else None)
    cfg = get_provider_config("github", company_id=cid) if cid else {}
    org = str(cfg.get("org") or "").strip() or (os.getenv("GITHUB_ORG") or "").strip()
    target_repo = clean_repo if "/" in clean_repo else (f"{org}/{clean_repo}" if org else clean_repo)
    if not confirm:
        return {
            "ok": True,
            "preview": True,
            "confirm_required": True,
            "action": "create_github_issue",
            "repo": target_repo,
            "title": title,
            "body": body,
            "message": (
                f"PREVIEW: Would create GitHub issue '{title}' in '{target_repo}'. "
                "Re-run with confirm=True to create."
            ),
        }
    res = create_github_issue(repo=repo, title=title, body=body, company_id=company_id)
    if res.get("ok"):
        _record_audit(
            company_id=company_id,
            action="create_github_issue",
            target=f"{res.get('repo', target_repo)}#{res.get('issue_number', '')}",
            actor_email=actor_email,
            actor_role=actor_role,
            source=source,
            details={"title": title},
        )
    return res


def tool_get_connected_integrations(
    company_id: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return masked connection status for GitHub, Slack, Gmail Email, and Google Calendar."""
    from backend import integrations_service

    cid = company_id or ("default" if db.use_mongodb(db_path) else "default")
    items = integrations_service.list_company_integrations(cid)
    summary = [
        {
            "provider": i["provider"],
            "connected": i["connected"],
            "source": i["source"],
            "details": {
                k: v
                for k, v in (i.get("meta") or {}).items()
                if "preview" not in k and "token" not in k and "password" not in k and "webhook" not in k
            },
        }
        for i in items
    ]
    return {"ok": True, "company_id": cid, "integrations": summary}


def execute_tool(
    name: str,
    args: dict[str, Any] | None,
    default_intern_id: int,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Execute one named tool safely and return JSON-serializable output."""
    safe_args = dict(args or {})
    intern_id = int(safe_args.get("intern_id") or default_intern_id)

    try:
        if name == "get_onboarding_checklist":
            return tool_get_onboarding_checklist(
                intern_id=intern_id,
                status_filter=str(safe_args.get("status_filter", "all")),
                db_path=db_path,
                company_id=company_id,
            )
        if name == "answer_company_faq":
            return tool_answer_company_faq(
                query=str(safe_args.get("query", "")),
                company_id=company_id,
                db_path=db_path,
            )
        if name == "create_access_ticket":
            return tool_create_access_ticket(
                intern_id=intern_id,
                system_name=str(safe_args.get("system_name", "")),
                reason=str(safe_args.get("reason", "")),
                priority=str(safe_args.get("priority", "medium")),
                db_path=db_path,
                company_id=company_id,
            )
        if name == "update_onboarding_progress":
            return tool_update_onboarding_progress(
                intern_id=intern_id,
                task_identifier=str(safe_args.get("task_identifier", "")),
                status=str(safe_args.get("status", "completed")),
                db_path=db_path,
                company_id=company_id,
            )
        if name == "get_manager_summary":
            return tool_get_manager_summary(
                intern_id=intern_id, db_path=db_path, company_id=company_id
            )
        if name == "schedule_checkin_meeting":
            return tool_schedule_checkin_meeting(
                intern_id=intern_id,
                topic=str(safe_args.get("topic", "Onboarding Check-in")),
                scheduled_date=str(safe_args.get("scheduled_date", "Tomorrow")),
                scheduled_time=str(safe_args.get("scheduled_time", "11:00 AM")),
                db_path=db_path,
                company_id=company_id,
                meet_link=str(safe_args.get("meet_link", "")),
                recipient_email=str(safe_args.get("recipient_email", "")),
            )
        if name == "apply_intern_leave":
            return tool_apply_intern_leave(
                intern_id=intern_id,
                leave_date=str(safe_args.get("leave_date", "2026-12-15")),
                leave_type=str(safe_args.get("leave_type", "casual")),
                reason=str(safe_args.get("reason", "Personal leave")),
                db_path=db_path,
                company_id=company_id,
            )
        if name == "list_interns_overview":
            return tool_list_interns_overview(db_path=db_path, company_id=company_id)
        if name == "get_pending_tickets":
            return tool_get_pending_tickets(db_path=db_path, company_id=company_id)
        if name == "get_pending_leaves":
            return tool_get_pending_leaves(db_path=db_path, company_id=company_id)
        if name == "resolve_ticket":
            return tool_resolve_ticket(
                ticket_id=int(safe_args["ticket_id"]),
                confirm=bool(safe_args.get("confirm", False)),
                db_path=db_path,
                company_id=company_id,
            )
        if name == "decide_leave":
            return tool_decide_leave(
                leave_id=int(safe_args["leave_id"]),
                approve=bool(safe_args.get("approve", False)),
                confirm=bool(safe_args.get("confirm", False)),
                db_path=db_path,
                company_id=company_id,
            )
        if name == "send_slack_message":
            return tool_send_slack_message(
                text=str(safe_args.get("text", "")),
                channel=str(safe_args.get("channel", "")),
                confirm=bool(safe_args.get("confirm", False)),
                company_id=company_id,
            )
        if name == "send_teams_message":
            return tool_send_teams_message(
                text=str(safe_args.get("text", "")),
                title=str(safe_args.get("title", "OnboardBuddy AI")),
                confirm=bool(safe_args.get("confirm", False)),
                company_id=company_id,
            )
        if name == "invite_to_github_org":
            return tool_invite_to_github_org(
                github_username=str(safe_args.get("github_username", "")),
                confirm=bool(safe_args.get("confirm", False)),
                company_id=company_id,
            )
        if name == "create_github_issue":
            return tool_create_github_issue(
                repo=str(safe_args.get("repo", "")),
                title=str(safe_args.get("title", "")),
                body=str(safe_args.get("body", "")),
                confirm=bool(safe_args.get("confirm", False)),
                company_id=company_id,
            )
        if name == "get_connected_integrations":
            return tool_get_connected_integrations(company_id=company_id, db_path=db_path)

        return {"ok": False, "error": f"Unknown tool '{name}'."}
    except Exception as exc:
        return {"ok": False, "error": f"Tool '{name}' failed: {exc}"}
