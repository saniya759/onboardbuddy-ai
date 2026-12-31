"""Google Calendar integration helper for OnboardBuddy AI."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CREDENTIALS_PATH = PROJECT_ROOT / "credentials.json"
TOKEN_PATH = PROJECT_ROOT / "token.json"
SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


def _parse_start_datetime(scheduled_date: str, scheduled_time: str) -> datetime:
    base_date = datetime.now().date() + timedelta(days=1)
    if scheduled_date and scheduled_date.lower() != "tomorrow":
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d"):
            try:
                base_date = datetime.strptime(scheduled_date.strip(), fmt).date()
                break
            except ValueError:
                continue

    parsed_time = datetime.strptime("11:00 AM", "%I:%M %p").time()
    for fmt in ("%I:%M %p", "%H:%M", "%I %p"):
        try:
            parsed_time = datetime.strptime(scheduled_time.strip().upper(), fmt).time()
            break
        except ValueError:
            continue

    return datetime.combine(base_date, parsed_time)


def build_ics_invite(
    summary: str,
    description: str,
    scheduled_date: str,
    scheduled_time: str,
    organizer_email: str = "",
    attendee_email: str = "",
) -> str:
    """Build a standard iCalendar (.ics) invite payload compatible with Google Calendar & Outlook."""
    start_dt = _parse_start_datetime(scheduled_date, scheduled_time)
    end_dt = start_dt + timedelta(minutes=30)
    dt_fmt = "%Y%m%dT%H%M%S"
    uid = f"{uuid.uuid4()}@onboardbuddy.local"

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//OnboardBuddy AI//Onboarding Calendar//EN",
        "METHOD:REQUEST",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{datetime.utcnow().strftime(dt_fmt)}Z",
        f"DTSTART;TZID=Asia/Kolkata:{start_dt.strftime(dt_fmt)}",
        f"DTEND;TZID=Asia/Kolkata:{end_dt.strftime(dt_fmt)}",
        f"SUMMARY:{summary}",
        f"DESCRIPTION:{description}",
    ]
    if organizer_email:
        lines.append(f"ORGANIZER:mailto:{organizer_email}")
    if attendee_email:
        lines.append(f"ATTENDEE;RSVP=TRUE:mailto:{attendee_email}")
    lines.extend(["END:VEVENT", "END:VCALENDAR"])
    return "\r\n".join(lines) + "\r\n"


def create_calendar_event(
    summary: str,
    description: str,
    scheduled_date: str,
    scheduled_time: str,
    attendee_email: str | None = None,
    calendar_id: str = "primary",
) -> dict[str, Any]:
    """Create a Google Calendar event with Meet link if credentials.json is configured."""
    if not CREDENTIALS_PATH.exists():
        return {
            "created": False,
            "skipped": True,
            "reason": "credentials.json not found in project root; saved locally in SQLite.",
        }

    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError:
        return {
            "created": False,
            "skipped": True,
            "reason": "google-api-python-client / google-auth-oauthlib not installed.",
        }

    try:
        creds = None
        if TOKEN_PATH.exists():
            creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), SCOPES)
                creds = flow.run_local_server(port=0)
            TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")

        start_dt = _parse_start_datetime(scheduled_date, scheduled_time)
        end_dt = start_dt + timedelta(minutes=30)

        event_body: dict[str, Any] = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": start_dt.isoformat(), "timeZone": "Asia/Kolkata"},
            "end": {"dateTime": end_dt.isoformat(), "timeZone": "Asia/Kolkata"},
            "conferenceData": {
                "createRequest": {
                    "requestId": str(uuid.uuid4()),
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            },
        }
        if attendee_email:
            event_body["attendees"] = [{"email": attendee_email}]

        service = build("calendar", "v3", credentials=creds)
        created = (
            service.events()
            .insert(calendarId=calendar_id or "primary", body=event_body, conferenceDataVersion=1)
            .execute()
        )
        return {
            "created": True,
            "event_id": created.get("id"),
            "html_link": created.get("htmlLink"),
            "meet_link": created.get("hangoutLink"),
        }
    except Exception as exc:
        return {"created": False, "skipped": False, "error": str(exc)}
