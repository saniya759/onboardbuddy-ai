"""Microsoft Teams Webhook notification helper for OnboardBuddy AI."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def is_teams_notifications_enabled(company_id: str | None = None) -> bool:
    """Return True only when Microsoft Teams notifications are enabled and webhook URL is set."""
    cid = (company_id or "").strip() or (
        "default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else ""
    )
    if cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("teams", company_id=cid)
        if cfg:
            return bool(cfg.get("notifications_enabled")) and bool(cfg.get("webhook_url"))
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    flag = (os.getenv("TEAMS_NOTIFICATIONS_ENABLED") or "false").strip().lower()
    url = (os.getenv("TEAMS_WEBHOOK_URL") or "").strip()
    return flag in {"1", "true", "yes", "on"} and bool(url)


def _is_workflow_webhook(webhook_url: str) -> bool:
    """Detect newer Microsoft Teams Workflows / Power Automate webhook URLs."""
    lower = webhook_url.lower()
    return (
        "powerplatform.com" in lower
        or "logic.azure.com" in lower
        or "flow.microsoft.com" in lower
        or "/triggers/manual/paths/invoke" in lower
    )


def _build_payload(
    title: str,
    text: str,
    facts: list[tuple[str, str]] | None,
    webhook_url: str,
) -> dict[str, Any]:
    """Build Adaptive Card for Teams Workflows or MessageCard for classic Office 365 Connectors."""
    clean_title = (title or "OnboardBuddy AI").strip()
    clean_text = (text or "").strip()

    if _is_workflow_webhook(webhook_url):
        body_blocks: list[dict[str, Any]] = [
            {
                "type": "TextBlock",
                "text": clean_title,
                "weight": "Bolder",
                "size": "Medium",
                "wrap": True,
            },
            {
                "type": "TextBlock",
                "text": clean_text,
                "wrap": True,
            },
        ]
        if facts:
            body_blocks.append(
                {
                    "type": "FactSet",
                    "facts": [{"title": str(k), "value": str(v)} for k, v in facts],
                }
            )
        return {
            "type": "message",
            "attachments": [
                {
                    "contentType": "application/vnd.microsoft.card.adaptive",
                    "contentUrl": None,
                    "content": {
                        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                        "type": "AdaptiveCard",
                        "version": "1.4",
                        "body": body_blocks,
                    },
                }
            ],
        }

    section: dict[str, Any] = {"activityTitle": clean_title, "text": clean_text}
    if facts:
        section["facts"] = [{"name": str(k), "value": str(v)} for k, v in facts]
    return {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": "4F46E5",
        "summary": clean_title,
        "sections": [section],
    }


def send_teams_message(
    text: str,
    title: str = "OnboardBuddy AI",
    facts: list[tuple[str, str]] | None = None,
    webhook_url_override: str | None = None,
    channel_name_override: str | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Post a notification card to Microsoft Teams via Incoming/Workflow Webhook."""
    webhook_url = (webhook_url_override or "").strip()
    channel_name = (channel_name_override or "").strip()
    cid = (company_id or "").strip() or (
        "default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else ""
    )
    if not webhook_url and cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("teams", company_id=cid)
        webhook_url = str(cfg.get("webhook_url") or "").strip()
        channel_name = channel_name or str(cfg.get("channel_name") or "").strip()
    if not webhook_url and (not company_id or company_id == "default"):
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        webhook_url = (os.getenv("TEAMS_WEBHOOK_URL") or "").strip()
        channel_name = channel_name or (os.getenv("TEAMS_CHANNEL_NAME") or "Teams Channel").strip()

    if not webhook_url:
        return {
            "ok": False,
            "sent": False,
            "skipped": True,
            "reason": "Microsoft Teams is not configured (add Webhook URL in Integrations or set TEAMS_WEBHOOK_URL in .env).",
        }

    clean_text = (text or "").strip()
    if not clean_text:
        return {"ok": False, "sent": False, "error": "Microsoft Teams message text cannot be empty."}

    payload = _build_payload(title=title, text=clean_text, facts=facts, webhook_url=webhook_url)

    try:
        resp = httpx.post(
            webhook_url,
            headers={"Content-Type": "application/json; charset=utf-8"},
            json=payload,
            timeout=15.0,
        )
        resp.raise_for_status()
    except Exception as exc:
        return {"ok": False, "sent": False, "error": f"Microsoft Teams webhook failed: {exc}"}

    return {
        "ok": True,
        "sent": True,
        "channel": channel_name or "Teams Channel",
        "status_code": resp.status_code,
    }


def notify_teams_new_ticket(
    ticket: dict[str, Any],
    intern: dict[str, Any],
    company_id: str | None = None,
) -> dict[str, Any] | None:
    """Optionally notify Microsoft Teams when a new IT access ticket is created."""
    cid = company_id or intern.get("company_id")
    if not is_teams_notifications_enabled(company_id=cid):
        return None
    title = f"New IT Access Ticket {ticket['ticket_code']} ({ticket['priority'].upper()})"
    text = f"{intern['name']} requested access to {ticket['system_name']}."
    facts = [
        ("Intern", f"{intern['name']} ({intern['role']})"),
        ("System", str(ticket["system_name"])),
        ("Priority", str(ticket["priority"]).upper()),
        ("Reason", str(ticket["reason"])),
    ]
    return send_teams_message(text=text, title=title, facts=facts, company_id=cid)


def notify_teams_new_leave(
    leave: dict[str, Any],
    intern: dict[str, Any],
    company_id: str | None = None,
) -> dict[str, Any] | None:
    """Optionally notify Microsoft Teams when an intern submits a leave request."""
    cid = company_id or intern.get("company_id")
    if not is_teams_notifications_enabled(company_id=cid):
        return None
    title = f"New Leave Request {leave['leave_code']} ({leave['leave_type']})"
    text = f"{intern['name']} submitted a {leave['leave_type']} leave request."
    facts = [
        ("Intern", f"{intern['name']} (Manager: {intern['manager_name']})"),
        ("Date", str(leave["leave_date"])),
        ("Type", str(leave["leave_type"]).capitalize()),
        ("Reason", str(leave["reason"])),
    ]
    return send_teams_message(text=text, title=title, facts=facts, company_id=cid)


def _parse_meeting_window(scheduled_date: str, scheduled_time: str) -> tuple[str, str]:
    base_date = datetime.now().date() + timedelta(days=1)
    clean_date = (scheduled_date or "").strip()
    if clean_date and clean_date.lower() != "tomorrow":
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                base_date = datetime.strptime(clean_date, fmt).date()
                break
            except ValueError:
                continue

    parsed_time = datetime.strptime("11:00 AM", "%I:%M %p").time()
    clean_time = (scheduled_time or "").strip().upper()
    for fmt in ("%I:%M %p", "%H:%M", "%I %p"):
        try:
            parsed_time = datetime.strptime(clean_time, fmt).time()
            break
        except ValueError:
            continue

    start_dt = datetime.combine(base_date, parsed_time)
    end_dt = start_dt + timedelta(minutes=30)
    return start_dt.strftime("%Y-%m-%dT%H:%M:%S+05:30"), end_dt.strftime("%Y-%m-%dT%H:%M:%S+05:30")


def create_teams_online_meeting(
    subject: str,
    scheduled_date: str,
    scheduled_time: str,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Create a unique Microsoft Teams online meeting via Microsoft Graph API if configured."""
    cid = (company_id or "").strip() or (
        "default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else ""
    )
    cfg: dict[str, Any] = {}
    if cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("teams", company_id=cid)
    if not cfg and (not company_id or company_id == "default"):
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        cfg = {
            "graph_tenant_id": os.getenv("TEAMS_GRAPH_TENANT_ID", "").strip(),
            "graph_client_id": os.getenv("TEAMS_GRAPH_CLIENT_ID", "").strip(),
            "graph_client_secret": os.getenv("TEAMS_GRAPH_CLIENT_SECRET", "").strip(),
            "graph_organizer_email": os.getenv("TEAMS_GRAPH_ORGANIZER_EMAIL", "").strip(),
        }

    tenant_id = str(cfg.get("graph_tenant_id") or "").strip()
    client_id = str(cfg.get("graph_client_id") or "").strip()
    client_secret = str(cfg.get("graph_client_secret") or "").strip()
    organizer = str(cfg.get("graph_organizer_email") or "").strip()

    if not (tenant_id and client_id and client_secret and organizer):
        return {
            "created": False,
            "skipped": True,
            "reason": "Microsoft Graph onlineMeetings credentials are not configured.",
        }

    start_iso, end_iso = _parse_meeting_window(scheduled_date, scheduled_time)
    try:
        token_resp = httpx.post(
            f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
            timeout=15.0,
        )
        token_resp.raise_for_status()
        access_token = token_resp.json().get("access_token", "")
        if not access_token:
            return {"created": False, "skipped": False, "error": "Failed to obtain Microsoft Graph access token."}

        meet_resp = httpx.post(
            f"https://graph.microsoft.com/v1.0/users/{organizer}/onlineMeetings",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            json={
                "startDateTime": start_iso,
                "endDateTime": end_iso,
                "subject": subject or "OnboardBuddy 1-on-1 Check-in",
            },
            timeout=15.0,
        )
        meet_resp.raise_for_status()
        data = meet_resp.json()
        join_url = str(data.get("joinWebUrl") or "").strip()
        if not join_url:
            return {"created": False, "skipped": False, "error": "Microsoft Graph did not return a joinWebUrl."}
        return {
            "created": True,
            "source": "microsoft_graph",
            "meet_link": join_url,
            "meeting_id": data.get("id", ""),
        }
    except Exception as exc:
        return {"created": False, "skipped": False, "error": f"Microsoft Graph API error: {exc}"}


def is_valid_teams_meet_link(url: str) -> bool:
    """Return True if url looks like a real Teams meeting URL (not an empty placeholder like .../meet/)."""
    clean = (url or "").strip()
    if not clean or not clean.lower().startswith(("https://", "http://")):
        return False
    if "..." in clean or "<" in clean or ">" in clean:
        return False
    stripped = clean.rstrip("/")
    lower = stripped.lower()
    if lower in {
        "https://teams.microsoft.com",
        "https://teams.microsoft.com/meet",
        "https://teams.microsoft.com/l/meetup-join",
        "https://teams.live.com",
        "https://teams.live.com/meet",
    }:
        return False
    return True


def resolve_teams_meeting_link(
    subject: str,
    scheduled_date: str,
    scheduled_time: str,
    explicit_link: str = "",
    company_id: str | None = None,
) -> dict[str, Any]:
    """Resolve a Teams meeting URL from explicit link -> Microsoft Graph -> saved Default Teams Link."""
    clean_explicit = (explicit_link or "").strip()
    if clean_explicit:
        if not is_valid_teams_meet_link(clean_explicit):
            return {
                "created": False,
                "source": "invalid_link",
                "meet_link": "",
                "reason": (
                    "Invalid/incomplete Teams meeting link. Please paste a real meeting link from "
                    "Microsoft Teams (Calendar -> Meet now -> Get a link to share)."
                ),
            }
        return {"created": True, "source": "custom_link", "meet_link": clean_explicit}

    graph_res = create_teams_online_meeting(
        subject=subject,
        scheduled_date=scheduled_date,
        scheduled_time=scheduled_time,
        company_id=company_id,
    )
    if graph_res.get("created") and graph_res.get("meet_link"):
        return graph_res

    cid = (company_id or "").strip() or (
        "default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else ""
    )
    default_link = ""
    if cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("teams", company_id=cid)
        default_link = str(cfg.get("default_meet_link") or "").strip()
    if not default_link and (not company_id or company_id == "default"):
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        default_link = (os.getenv("TEAMS_DEFAULT_MEET_LINK") or "").strip()

    if default_link:
        return {"created": True, "source": "default_meet_link", "meet_link": default_link}

    return {
        "created": False,
        "source": "none",
        "meet_link": "",
        "reason": graph_res.get("error")
        or "No Teams meeting link provided (paste a Teams link or configure Default Teams Meeting Link / Microsoft Graph in Integrations).",
    }


def notify_teams_new_meeting(
    meeting: dict[str, Any],
    intern: dict[str, Any],
    company_id: str | None = None,
) -> dict[str, Any] | None:
    """Optionally notify Microsoft Teams channel when HR schedules a 1-on-1 meeting."""
    cid = company_id or intern.get("company_id")
    if not is_teams_notifications_enabled(company_id=cid):
        return None
    title = f"1-on-1 Teams Meeting Scheduled ({meeting['meeting_code']})"
    text = f"HR scheduled a 1-on-1 check-in with {intern['name']}."
    facts = [
        ("Intern", f"{intern['name']} ({intern['role']})"),
        ("Manager", str(meeting["manager_name"])),
        ("Topic", str(meeting["topic"])),
        ("When", f"{meeting['scheduled_date']} at {meeting['scheduled_time']}"),
    ]
    if meeting.get("meet_link"):
        facts.append(("Teams Link", str(meeting["meet_link"])))
    return send_teams_message(text=text, title=title, facts=facts, company_id=cid)
