"""Role-aware Slack bot router for both Interns and HR/Managers."""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from typing import Any

from backend import database as db
from backend import integrations_service, mongo_db, slack_service, tools
from backend.agent import run_onboarding_agent


def strip_bot_mentions(text: str) -> str:
    cleaned = re.sub(r"<@[A-Z0-9]+>", "", text or "")
    cleaned = re.sub(r"^@?onboardbuddy\b[:,]?\s*", "", cleaned.strip(), flags=re.IGNORECASE)
    return cleaned.strip()


def verify_slack_signature(
    raw_body: bytes,
    timestamp: str | None,
    signature: str | None,
    company_id: str = "default",
) -> bool:
    """Verify Slack X-Slack-Signature when a signing_secret is configured for the company."""
    cfg = integrations_service.get_provider_config("slack", company_id=company_id)
    secret = str(cfg.get("signing_secret") or "").strip()
    if not secret:
        return True
    if not timestamp or not signature:
        return False
    try:
        ts_int = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts_int) > 300:
        return False

    basestring = f"v0:{timestamp}:".encode("utf-8") + raw_body
    expected = "v0=" + hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def _resolve_actor(
    company_id: str,
    role: str | None = None,
    user_email: str | None = None,
    intern_id: int | None = None,
    manager_name: str | None = None,
) -> dict[str, Any]:
    email = (user_email or "").strip().lower()
    matched_user = mongo_db.get_user_by_email(email) if (email and db.use_mongodb()) else None

    if matched_user and matched_user.get("company_id") == company_id:
        eff_role = (role or matched_user.get("role") or "intern").strip().lower()
        return {
            "role": eff_role if eff_role in {"hr_admin", "manager", "intern"} else "intern",
            "email": matched_user["email"],
            "name": matched_user["name"],
            "intern_id": intern_id or matched_user.get("intern_id"),
            "manager_name": manager_name or matched_user.get("manager_name"),
        }

    interns = db.get_all_interns(company_id=company_id)
    matched_intern = None
    if email:
        for i in interns:
            if i["email"].strip().lower() == email:
                matched_intern = i
                break

    eff_role = (role or ("intern" if matched_intern or intern_id else "intern")).strip().lower()
    if eff_role not in {"hr_admin", "manager", "intern"}:
        eff_role = "intern"

    return {
        "role": eff_role,
        "email": email or f"{eff_role}@workspace.local",
        "name": (matched_intern["name"] if matched_intern else eff_role.replace("_", " ").title()),
        "intern_id": intern_id or (matched_intern["id"] if matched_intern else None),
        "manager_name": manager_name,
    }


def _find_intern_by_query(company_id: str, query: str) -> dict[str, Any] | None:
    interns = db.get_all_interns(company_id=company_id)
    clean = query.strip().lstrip("#")
    if clean.isdigit():
        target_id = int(clean)
        return next((i for i in interns if i["id"] == target_id), None)
    q_lower = clean.lower()
    for i in interns:
        if q_lower in i["name"].lower() or q_lower == i["email"].lower():
            return i
    return None


def _unwrap_slack_tokens(text: str) -> str:
    # Convert <https://url|label> or <mailto:a@b.com|a@b.com> from Slack into plain strings
    text = re.sub(r"<mailto:([^|>]+)\|[^>]+>", r"\1", text)
    text = re.sub(r"<(https?://[^|>]+)\|[^>]+>", r"\1", text)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    return text


def _parse_schedule_meeting_args(
    company_id: str,
    text: str,
    mgr_filter: str | None = None,
) -> dict[str, Any]:
    """Parse flexible Slack HR meeting command into intern, date, time, topic, meet_link, email."""
    clean = _unwrap_slack_tokens(text)
    clean_no_confirm = re.sub(r"\bconfirm\b", "", clean, flags=re.IGNORECASE).strip()

    interns = db.get_all_interns(company_id=company_id, manager_name=mgr_filter)
    meet_link = ""
    recipient_email = ""
    scheduled_date = ""
    scheduled_time = ""
    topic = ""
    intern: dict[str, Any] | None = None

    # Extract explicit URL and email first (careful not to confuse intern email if none matched yet)
    url_match = re.search(r"(https?://\S+)", clean_no_confirm, flags=re.IGNORECASE)
    if url_match:
        meet_link = url_match.group(1).rstrip(".,;)")

    # Split by pipe if HR used structured syntax: schedule meeting <intern> | <date> | <time> | <topic> | [link] | [email]
    raw_without_prefix = re.sub(
        r"^(?:please\s+)?(?:schedule|book|organize|set\s*up)\s+(?:a\s+)?(?:1[- ]?on[- ]?1\s+)?(?:check[- ]?in\s+)?meet(?:ing)?(?:\s+(?:for|with))?\s*",
        "",
        clean_no_confirm,
        flags=re.IGNORECASE,
    ).strip()

    if "|" in raw_without_prefix:
        parts = [p.strip() for p in raw_without_prefix.split("|") if p.strip()]
        remaining: list[str] = []
        for idx, part in enumerate(parts):
            if idx == 0:
                intern = _find_intern_by_query(company_id, part)
                if intern:
                    continue
            if re.match(r"^https?://", part, flags=re.IGNORECASE):
                meet_link = meet_link or part
                continue
            if re.match(r"^[\w.+-]+@[\w-]+\.[\w.-]+$", part):
                recipient_email = part
                continue
            if re.match(r"^(?:\d{4}-\d{2}-\d{2}|\d{2}-\d{2}-\d{4}|tomorrow|today)$", part, flags=re.IGNORECASE):
                scheduled_date = part.title() if part.lower() in {"tomorrow", "today"} else part
                continue
            if re.match(r"^\d{1,2}(?::\d{2})?\s*(?:am|pm)$|^(?:[01]?\d|2[0-3]):[0-5]\d$", part, flags=re.IGNORECASE):
                scheduled_time = part.upper()
                continue
            remaining.append(part)
        if not intern and remaining:
            for cand in list(remaining):
                found = _find_intern_by_query(company_id, cand)
                if found:
                    intern = found
                    remaining.remove(cand)
                    break
        if remaining:
            topic = " - ".join(remaining)
    else:
        body = raw_without_prefix
        if meet_link:
            body = body.replace(meet_link, " ")
        email_match = re.search(r"([\w.+-]+@[\w-]+\.[\w.-]+)", body)
        if email_match:
            candidate_email = email_match.group(1)
            by_email = _find_intern_by_query(company_id, candidate_email)
            if by_email and not intern:
                intern = by_email
            else:
                recipient_email = candidate_email
            body = body.replace(candidate_email, " ")

        date_match = re.search(r"\b(\d{4}-\d{2}-\d{2}|\d{2}-\d{2}-\d{4}|tomorrow|today)\b", body, flags=re.IGNORECASE)
        if date_match:
            raw_d = date_match.group(1)
            scheduled_date = raw_d.title() if raw_d.lower() in {"tomorrow", "today"} else raw_d
            body = body[:date_match.start()] + " " + body[date_match.end():]

        time_match = re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm)|(?:[01]?\d|2[0-3]):[0-5]\d)\b", body, flags=re.IGNORECASE)
        if time_match:
            scheduled_time = time_match.group(1).upper()
            body = body[:time_match.start()] + " " + body[time_match.end():]

        id_match = re.search(r"#?(\d+)\b", body)
        if not intern and id_match:
            intern = _find_intern_by_query(company_id, id_match.group(1))
            if intern:
                body = body[:id_match.start()] + " " + body[id_match.end():]

        if not intern:
            # Match longest intern name or first-name match present in command text
            body_lower = body.lower()
            for candidate in sorted(interns, key=lambda x: len(x["name"]), reverse=True):
                full_lower = candidate["name"].lower()
                first_lower = full_lower.split()[0]
                if full_lower in body_lower:
                    intern = candidate
                    body = re.sub(re.escape(candidate["name"]), " ", body, count=1, flags=re.IGNORECASE)
                    break
                if re.search(rf"\b{re.escape(first_lower)}\b", body_lower):
                    intern = candidate
                    body = re.sub(rf"\b{re.escape(first_lower)}\b", " ", body, count=1, flags=re.IGNORECASE)
                    break

        topic_clean = re.sub(r"^(?:about|for|topic|on|at|with|link)\s+", "", body.strip(), flags=re.IGNORECASE)
        topic_clean = re.sub(r"\s+", " ", topic_clean).strip(" -,:;")
        topic = topic_clean

    if intern and mgr_filter and intern.get("manager_name", "").lower() != mgr_filter.lower():
        intern = None

    return {
        "intern": intern,
        "scheduled_date": scheduled_date or "Tomorrow",
        "scheduled_time": scheduled_time or "11:00 AM",
        "topic": topic or "Onboarding 1-on-1 Check-in",
        "meet_link": meet_link,
        "recipient_email": recipient_email,
    }


def _handle_hr_message(
    platform: str,
    company_id: str,
    text: str,
    actor: dict[str, Any],
) -> dict[str, Any]:
    lower = text.lower().strip()
    source = f"{platform}_bot"
    is_manager = actor["role"] == "manager"
    mgr_filter = (actor.get("manager_name") or actor.get("name")) if is_manager else None
    is_confirmed = bool(re.search(r"\bconfirm\b", lower))

    if lower in {"help", "hi", "hello", "menu", "commands"}:
        lines = [
            f"👋 **OnboardBuddy {platform.title()} HR Assistant ({actor['role'].replace('_', ' ').title()})**",
            "You can run these commands right here:",
            "• `overview` — View interns & onboarding progress",
            "• `pending tickets` — List unresolved IT access tickets",
            "• `pending leaves` — List pending leave requests",
            "• `meetings` — List scheduled 1-on-1 Teams meetings",
            "• `schedule meeting <intern> | <date> | <time> | <topic> | <teams_link> | [email]` — Preview & email direct Teams link",
            "• `summary <intern_id or name>` — Manager progress report",
            "• `resolve ticket <id>` — Preview & resolve an IT ticket",
            "• `approve leave <id>` / `reject leave <id>` — Preview & decide leave",
        ]
        if not is_manager:
            lines.append("• `invite github <username>` — Preview & send GitHub org invite")
        return {"ok": True, "mode": "hr", "reply": "\n".join(lines), "tool": "help"}

    # 0. Schedule 1-on-1 Teams meeting (HR-only, direct Teams link email without .ics)
    if re.search(r"\b(?:schedule|book|organize|set\s*up)\b.*\b(?:meet|meeting|1[- ]?on[- ]?1|check[- ]?in)\b", lower):
        parsed = _parse_schedule_meeting_args(company_id, text, mgr_filter=mgr_filter)
        intern = parsed["intern"]
        if not intern:
            interns = db.get_all_interns(company_id=company_id, manager_name=mgr_filter)
            sample = ", ".join(f"`#{i['id']} {i['name']}`" for i in interns[:6]) or "No interns found"
            return {
                "ok": False,
                "mode": "hr",
                "tool": "schedule_checkin_meeting",
                "reply": (
                    "⚠️ Please specify which intern to schedule the 1-on-1 Teams meeting for.\n"
                    f"Interns: {sample}\n\n"
                    "Example:\n`schedule meeting 2 | 2026-12-22 | 11:00 AM | Week 1 Check-in | https://teams.microsoft.com/meet/...`"
                ),
            }

        res = tools.tool_schedule_checkin_meeting(
            intern_id=intern["id"],
            topic=parsed["topic"],
            scheduled_date=parsed["scheduled_date"],
            scheduled_time=parsed["scheduled_time"],
            meet_link=parsed["meet_link"],
            recipient_email=parsed["recipient_email"],
            confirm=is_confirmed,
            require_meet_link=True,
            company_id=company_id,
            actor_email=actor["email"],
            actor_role=actor["role"],
            source=source,
        )
        if not res.get("ok"):
            return {
                "ok": False,
                "mode": "hr",
                "tool": "schedule_checkin_meeting",
                "reply": f"⚠️ {res.get('error', 'Could not schedule meeting.')}",
                "data": res,
            }
        if res.get("preview"):
            cmd_parts = [
                f"confirm schedule meeting {intern['id']}",
                parsed["scheduled_date"],
                parsed["scheduled_time"],
                parsed["topic"],
            ]
            if parsed["meet_link"]:
                cmd_parts.append(parsed["meet_link"])
            if parsed["recipient_email"]:
                cmd_parts.append(parsed["recipient_email"])
            confirm_cmd = " | ".join(cmd_parts)
            return {
                "ok": True,
                "mode": "hr",
                "preview": True,
                "confirm_command": confirm_cmd,
                "tool": "schedule_checkin_meeting",
                "reply": (
                    f"👀 {res['message']}\n"
                    f"• **Teams Link:** {res.get('meet_link')}\n"
                    f"• **Recipient Email:** `{res.get('recipient_email')}`\n\n"
                    f"Click **Confirm & Execute Action** (or reply `{confirm_cmd}`) to email the link directly."
                ),
                "data": res,
            }
        email_info = res.get("email_notification") or {}
        email_note = (
            f"\n📧 Direct Teams link emailed to `{email_info.get('to')}` (no `.ics` file)."
            if email_info.get("sent")
            else f"\n⚠️ Email note: {email_info.get('error') or email_info.get('reason') or 'not configured'}"
        )
        teams_note = (
            "\n💬 Teams channel notified!"
            if (res.get("teams_notification") or {}).get("sent")
            else ""
        )
        mtg = res.get("meeting") or {}
        return {
            "ok": True,
            "mode": "hr",
            "tool": "schedule_checkin_meeting",
            "reply": (
                f"✅ **1-on-1 Teams Meeting Scheduled ({mtg.get('meeting_code')})**\n"
                f"• **Intern:** {intern['name']}\n"
                f"• **When:** {mtg.get('scheduled_date')} at {mtg.get('scheduled_time')}\n"
                f"• **Topic:** {mtg.get('topic')}\n"
                f"• **Teams Link:** {mtg.get('meet_link') or 'N/A'}"
                f"{email_note}{teams_note}"
            ),
            "data": res,
        }

    # 0b. List scheduled 1-on-1 meetings
    if re.search(r"\bmeetings?\b", lower):
        interns = db.get_all_interns(company_id=company_id, manager_name=mgr_filter)
        intern_map = {i["id"]: i for i in interns}
        meetings = [m for m in db.get_meetings(intern_id=None, company_id=company_id) if m["intern_id"] in intern_map]
        if not meetings:
            return {"ok": True, "mode": "hr", "reply": "📅 No 1-on-1 Teams meetings scheduled yet.", "tool": "list_meetings"}
        lines = [f"📅 **Scheduled 1-on-1 Teams Meetings ({len(meetings)}):**"]
        for m in meetings[:10]:
            iname = intern_map[m["intern_id"]]["name"]
            link_txt = m.get("meet_link") or "No link"
            lines.append(
                f"• **{m['meeting_code']}** — *{iname}*: {m['topic']} ({m['scheduled_date']} at {m['scheduled_time']}) → {link_txt}"
            )
        return {"ok": True, "mode": "hr", "reply": "\n".join(lines), "tool": "list_meetings", "data": {"meetings": meetings}}

    # 1. Resolve ticket: "resolve ticket 2" or "confirm resolve ticket 2"
    tkt_match = re.search(r"resolve\s+(?:it\s+)?ticket\s*#?(\d+)", lower)
    if tkt_match:
        ticket_id = int(tkt_match.group(1))
        res = tools.tool_resolve_ticket(
            ticket_id=ticket_id,
            confirm=is_confirmed,
            company_id=company_id,
            actor_email=actor["email"],
            actor_role=actor["role"],
            source=source,
        )
        if not res.get("ok"):
            return {"ok": False, "mode": "hr", "reply": f"⚠️ {res.get('error')}", "tool": "resolve_ticket", "data": res}
        if res.get("preview"):
            return {
                "ok": True,
                "mode": "hr",
                "preview": True,
                "confirm_command": f"confirm resolve ticket {ticket_id}",
                "reply": f"👀 {res['message']}\nReply `confirm resolve ticket {ticket_id}` to execute.",
                "tool": "resolve_ticket",
                "data": res,
            }
        return {"ok": True, "mode": "hr", "reply": f"✅ {res['message']}", "tool": "resolve_ticket", "data": res}

    # 2. Decide leave: "approve leave 3" / "reject leave 3"
    lve_match = re.search(r"(approve|reject)\s+leave\s*#?(\d+)", lower)
    if lve_match:
        approve = lve_match.group(1) == "approve"
        leave_id = int(lve_match.group(2))
        verb = "approve" if approve else "reject"
        res = tools.tool_decide_leave(
            leave_id=leave_id,
            approve=approve,
            confirm=is_confirmed,
            company_id=company_id,
            actor_email=actor["email"],
            actor_role=actor["role"],
            source=source,
        )
        if not res.get("ok"):
            return {"ok": False, "mode": "hr", "reply": f"⚠️ {res.get('error')}", "tool": "decide_leave", "data": res}
        if res.get("preview"):
            return {
                "ok": True,
                "mode": "hr",
                "preview": True,
                "confirm_command": f"confirm {verb} leave {leave_id}",
                "reply": f"👀 {res['message']}\nReply `confirm {verb} leave {leave_id}` to apply.",
                "tool": "decide_leave",
                "data": res,
            }
        return {"ok": True, "mode": "hr", "reply": f"✅ {res['message']}", "tool": "decide_leave", "data": res}

    # 3. GitHub org invite (HR Admin only)
    gh_match = re.search(r"invite\s+github\s+@?([a-z0-9-]+)", lower)
    if gh_match:
        if is_manager:
            return {"ok": False, "mode": "hr", "reply": "🔒 Only HR Admin can send GitHub org invites.", "tool": "invite_to_github_org"}
        username = gh_match.group(1)
        res = tools.tool_invite_to_github_org(
            github_username=username,
            confirm=is_confirmed,
            company_id=company_id,
            actor_email=actor["email"],
            actor_role=actor["role"],
            source=source,
        )
        if res.get("preview"):
            return {
                "ok": True,
                "mode": "hr",
                "preview": True,
                "confirm_command": f"confirm invite github {username}",
                "reply": f"👀 {res['message']}\nReply `confirm invite github {username}` to send.",
                "tool": "invite_to_github_org",
                "data": res,
            }
        msg = f"✅ Invited @{username} to {res.get('org', 'GitHub')}!" if res.get("ok") else f"⚠️ {res.get('error') or res.get('reason')}"
        return {"ok": bool(res.get("ok")), "mode": "hr", "reply": msg, "tool": "invite_to_github_org", "data": res}

    # 4. Pending tickets
    if "ticket" in lower:
        res = tools.tool_get_pending_tickets(company_id=company_id)
        tickets = res.get("tickets", [])
        if is_manager and mgr_filter:
            allowed_ids = {i["id"] for i in db.get_all_interns(company_id=company_id, manager_name=mgr_filter)}
            tickets = [t for t in tickets if t["intern_id"] in allowed_ids]
        if not tickets:
            return {"ok": True, "mode": "hr", "reply": "✅ No pending IT access tickets right now.", "tool": "get_pending_tickets"}
        lines = [f"🎫 **Pending IT Access Tickets ({len(tickets)}):**"]
        for t in tickets[:10]:
            lines.append(
                f"• **#{t['id']} ({t['ticket_code']})** — {t['system_name']} for *{t['intern_name']}* "
                f"[{t['priority']}] → run `resolve ticket {t['id']}`"
            )
        return {"ok": True, "mode": "hr", "reply": "\n".join(lines), "tool": "get_pending_tickets", "data": {"tickets": tickets}}

    # 5. Pending leaves
    if "leave" in lower and ("pending" in lower or "list" in lower or "show" in lower or lower == "leaves"):
        res = tools.tool_get_pending_leaves(company_id=company_id)
        leaves = res.get("leaves", [])
        if is_manager and mgr_filter:
            allowed_ids = {i["id"] for i in db.get_all_interns(company_id=company_id, manager_name=mgr_filter)}
            leaves = [l for l in leaves if l["intern_id"] in allowed_ids]
        if not leaves:
            return {"ok": True, "mode": "hr", "reply": "✅ No pending leave requests awaiting approval.", "tool": "get_pending_leaves"}
        lines = [f"🗓️ **Pending Leave Requests ({len(leaves)}):**"]
        for l in leaves[:10]:
            lines.append(
                f"• **#{l['id']} ({l['leave_code']})** — *{l['intern_name']}* ({l['leave_type']} on {l['leave_date']}: {l['reason']}) "
                f"→ `approve leave {l['id']}` / `reject leave {l['id']}`"
            )
        return {"ok": True, "mode": "hr", "reply": "\n".join(lines), "tool": "get_pending_leaves", "data": {"leaves": leaves}}

    # 6. Summary for specific intern
    if "summary" in lower:
        target_str = re.sub(r"^.*?\bsummary\b(?:\s+for)?\s*", "", lower).strip()
        intern = _find_intern_by_query(company_id, target_str) if target_str else None
        if not intern:
            interns = db.get_all_interns(company_id=company_id, manager_name=mgr_filter)
            intern = interns[0] if interns else None
        if not intern:
            return {"ok": False, "mode": "hr", "reply": "⚠️ No matching intern found in this company.", "tool": "get_manager_summary"}
        res = tools.tool_get_manager_summary(intern["id"], company_id=company_id)
        stats = res["completion_stats"]
        reply = (
            f"📊 **Manager Summary — {res['intern_name']} ({res['role']})**\n"
            f"• Manager: {res['manager_name']}\n"
            f"• Readiness: **{res['readiness_status']}**\n"
            f"• Checklist: **{stats['completed']}/{stats['total']} ({stats['percent']}%)**\n"
            f"• Open IT Blockers: **{len(res['open_tickets'])}**"
        )
        return {"ok": True, "mode": "hr", "reply": reply, "tool": "get_manager_summary", "data": res}

    # 7. Overview / list interns
    if any(k in lower for k in ("overview", "intern", "team", "status", "dashboard", "report")):
        res = tools.tool_list_interns_overview(company_id=company_id, manager_name=mgr_filter)
        interns = res.get("interns", [])
        if not interns:
            return {"ok": True, "mode": "hr", "reply": "No interns found yet in this workspace.", "tool": "list_interns_overview"}
        lines = [f"👥 **Intern Onboarding Overview ({len(interns)}):**"]
        for i in interns:
            st = i["checklist_stats"]
            lines.append(
                f"• **#{i['id']} {i['name']}** ({i['role']}, Mgr: {i['manager_name']}) — "
                f"**{st['percent']}%** ({st['completed']}/{st['total']}), "
                f"Tickets: {i['open_tickets_count']}, Leaves: {i['pending_leaves_count']}"
            )
        return {"ok": True, "mode": "hr", "reply": "\n".join(lines), "tool": "list_interns_overview", "data": res}

    # 8. Fallback: check handbook or show HR help
    faq = tools.tool_answer_company_faq(text, company_id=company_id)
    matches = faq.get("matches") or []
    if matches:
        top = matches[0]
        return {
            "ok": True,
            "mode": "hr",
            "reply": f"📘 **{top['title']}**\n{top['policy']}\n\n_Tip: Try `overview`, `pending tickets`, `pending leaves`, or `help`._",
            "tool": "answer_company_faq",
            "data": faq,
        }
    return {
        "ok": True,
        "mode": "hr",
        "reply": "Try `overview`, `pending tickets`, `pending leaves`, `resolve ticket 1`, `approve leave 1`, or `help`.",
        "tool": "help",
    }


def _handle_intern_message(
    platform: str,
    company_id: str,
    text: str,
    actor: dict[str, Any],
) -> dict[str, Any]:
    interns = db.get_all_interns(company_id=company_id)
    target_id = actor.get("intern_id")
    if target_id is None:
        target_id = interns[0]["id"] if interns else None
    if not target_id:
        return {
            "ok": False,
            "mode": "intern",
            "reply": "No intern profile found in this company yet. Ask HR to add your intern profile first.",
        }

    result = run_onboarding_agent(
        intern_id=int(target_id),
        user_message=text,
        company_id=company_id,
    )
    intern = db.get_intern(int(target_id), company_id=company_id)
    return {
        "ok": True,
        "mode": "intern",
        "intern": intern,
        "reply": result["reply"],
        "engine": result["engine"],
        "tool_calls": result.get("tool_calls", []),
        "checklist": result.get("checklist"),
        "tickets": result.get("tickets"),
    }


def to_slack_blocks(bot_result: dict[str, Any]) -> list[dict[str, Any]]:
    reply_mrkdwn = (bot_result.get("reply") or "").replace("**", "*")
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": reply_mrkdwn[:2900]}},
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"OnboardBuddy AI &middot; Mode: `{bot_result.get('mode', 'intern')}`",
                }
            ],
        },
    ]
    return blocks


def handle_bot_message(
    platform: str,
    text: str,
    company_id: str = "default",
    role: str | None = None,
    user_email: str | None = None,
    intern_id: int | None = None,
    manager_name: str | None = None,
    reply_channel: str | None = None,
    send_live: bool = False,
) -> dict[str, Any]:
    """Process an incoming Slack message for either an Intern or HR."""
    cleaned = strip_bot_mentions(text)
    if not cleaned:
        return {"ok": True, "ignored": "empty_text", "reply": ""}

    actor = _resolve_actor(
        company_id=company_id,
        role=role,
        user_email=user_email,
        intern_id=intern_id,
        manager_name=manager_name,
    )

    if actor["role"] in {"hr_admin", "manager"}:
        result = _handle_hr_message(platform, company_id, cleaned, actor)
    else:
        result = _handle_intern_message(platform, company_id, cleaned, actor)

    result["platform"] = platform
    result["actor"] = {"role": actor["role"], "email": actor["email"], "name": actor["name"]}
    result["slack_blocks"] = to_slack_blocks(result)

    if send_live and result.get("reply") and platform == "slack":
        result["delivery"] = slack_service.send_slack_message(
            channel=reply_channel or None,
            text=result["reply"].replace("**", "*"),
            company_id=company_id,
        )

    return result
