"""Gmail SMTP notification helper for OnboardBuddy AI."""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def send_email_notification(
    to_email: str,
    subject: str,
    body: str,
    ics_content: str | None = None,
    ics_filename: str = "invite.ics",
    smtp_email_override: str | None = None,
    smtp_password_override: str | None = None,
    company_id: str | None = None,
    html_body: str | None = None,
) -> dict[str, Any]:
    """Send an email via Gmail SMTP when configured; otherwise skip gracefully."""
    smtp_email = (smtp_email_override or "").strip()
    smtp_password = "".join((smtp_password_override or "").split())
    cid = (company_id or "").strip() or ("default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else "")
    if not (smtp_email and smtp_password) and cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("email", company_id=cid)
        smtp_email = smtp_email or str(cfg.get("smtp_email") or "").strip()
        smtp_password = smtp_password or "".join(str(cfg.get("smtp_app_password") or "").split())
    if not (smtp_email and smtp_password) and (not company_id or company_id == "default"):
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        smtp_email = smtp_email or os.getenv("SMTP_EMAIL", "").strip()
        smtp_password = smtp_password or "".join(os.getenv("SMTP_APP_PASSWORD", "").split())
    recipient = to_email.strip()

    if not smtp_email or not smtp_password or not recipient:
        return {
            "sent": False,
            "skipped": True,
            "reason": "Email SMTP is not configured (connect Email in Settings or set SMTP_EMAIL/SMTP_APP_PASSWORD in .env).",
        }

    msg = EmailMessage()
    msg["From"] = smtp_email
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    if ics_content:
        msg.add_attachment(
            ics_content.encode("utf-8"),
            maintype="text",
            subtype="calendar",
            filename=ics_filename,
        )

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(smtp_email, smtp_password)
            server.send_message(msg)
        return {"sent": True, "to": recipient, "subject": subject}
    except Exception as exc:
        return {"sent": False, "skipped": False, "error": str(exc)}
