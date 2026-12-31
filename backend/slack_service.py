"""Slack Web API helper for OnboardBuddy AI (uses chat.postMessage with chat:write scope)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"


def is_slack_notifications_enabled(company_id: str | None = None) -> bool:
    """Return True only when Slack notifications are explicitly enabled for the company or env."""
    cid = (company_id or "").strip() or ("default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else "")
    if cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("slack", company_id=cid)
        if cfg:
            return bool(cfg.get("notifications_enabled")) and bool(cfg.get("bot_token"))
    flag = (os.getenv("SLACK_NOTIFICATIONS_ENABLED") or "false").strip().lower()
    return flag in {"1", "true", "yes", "on"}


def send_slack_message(
    channel: str | None,
    text: str,
    token_override: str | None = None,
    default_channel_override: str | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Post a message to Slack via chat.postMessage; skip gracefully if not configured."""
    token = (token_override or "").strip()
    default_ch = (default_channel_override or "").strip()
    cid = (company_id or "").strip() or ("default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else "")
    if not token and cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("slack", company_id=cid)
        token = str(cfg.get("bot_token") or "").strip()
        default_ch = default_ch or str(cfg.get("default_channel") or "").strip()
    if not token and (not company_id or company_id == "default"):
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        token = (os.getenv("SLACK_BOT_TOKEN") or "").strip()
        default_ch = default_ch or (os.getenv("SLACK_DEFAULT_CHANNEL") or "").strip()
    if not token:
        return {
            "ok": False,
            "sent": False,
            "skipped": True,
            "reason": "Slack is not configured (connect Slack in Settings or set SLACK_BOT_TOKEN in .env).",
        }

    target_channel = (channel or "").strip() or default_ch
    if not target_channel:
        return {
            "ok": False,
            "sent": False,
            "skipped": True,
            "reason": "No Slack channel specified and default channel is not configured.",
        }

    clean_text = (text or "").strip()
    if not clean_text:
        return {"ok": False, "sent": False, "error": "Slack message text cannot be empty."}

    try:
        resp = httpx.post(
            SLACK_POST_MESSAGE_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
            },
            json={"channel": target_channel, "text": clean_text},
            timeout=15.0,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        return {"ok": False, "sent": False, "error": f"Slack API request failed: {exc}"}

    if not data.get("ok"):
        return {
            "ok": False,
            "sent": False,
            "channel": target_channel,
            "error": f"Slack API error: {data.get('error', 'unknown_error')}",
        }

    return {
        "ok": True,
        "sent": True,
        "channel": data.get("channel", target_channel),
        "ts": data.get("ts"),
    }


def notify_slack_new_ticket(
    ticket: dict[str, Any],
    intern: dict[str, Any],
    company_id: str | None = None,
) -> dict[str, Any] | None:
    """Optionally notify Slack when a new IT access ticket is created."""
    cid = company_id or intern.get("company_id")
    if not is_slack_notifications_enabled(company_id=cid):
        return None
    text = (
        f"New IT Access Ticket *{ticket['ticket_code']}* ({ticket['priority'].upper()})\n"
        f"• Intern: {intern['name']} ({intern['role']})\n"
        f"• System: {ticket['system_name']}\n"
        f"• Reason: {ticket['reason']}"
    )
    return send_slack_message(channel=None, text=text, company_id=cid)


def notify_slack_new_leave(
    leave: dict[str, Any],
    intern: dict[str, Any],
    company_id: str | None = None,
) -> dict[str, Any] | None:
    """Optionally notify Slack when an intern submits a leave request."""
    cid = company_id or intern.get("company_id")
    if not is_slack_notifications_enabled(company_id=cid):
        return None
    text = (
        f"New Leave Request *{leave['leave_code']}* ({leave['leave_type']})\n"
        f"• Intern: {intern['name']} (Manager: {intern['manager_name']})\n"
        f"• Date: {leave['leave_date']}\n"
        f"• Reason: {leave['reason']}"
    )
    return send_slack_message(channel=None, text=text, company_id=cid)
