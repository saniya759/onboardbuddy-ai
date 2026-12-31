"""Unified multi-tenant database layer: MongoDB (Compass-ready) with SQLite fallback for isolated tests."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend import mongo_db
from backend.constants import DEFAULT_COMPANY_ID, ROLE_CHECKLIST_TEMPLATES
from backend.mongo_db import DuplicateRecordError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "onboarding.db"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def use_mongodb(db_path: str | Path | None = None) -> bool:
    """Use MongoDB by default at runtime; use SQLite when an explicit db_path or ONBOARDING_DB_PATH is provided."""
    if db_path is not None:
        return False
    backend = (os.getenv("DB_BACKEND") or "").strip().lower()
    if backend == "sqlite":
        return False
    if backend == "mongodb":
        return True
    if (os.getenv("ONBOARDING_DB_PATH") or "").strip():
        return False
    return True


def get_active_backend(db_path: str | Path | None = None) -> str:
    return "mongodb" if use_mongodb(db_path) else "sqlite"


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_path = (os.getenv("ONBOARDING_DB_PATH") or "").strip()
    if not env_path:
        return DEFAULT_DB_PATH
    candidate = Path(env_path)
    return candidate if candidate.is_absolute() else (PROJECT_ROOT / candidate)


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: str | Path | None = None) -> None:
    """Initialize active database (MongoDB multi-tenant or SQLite)."""
    if use_mongodb(db_path):
        mongo_db.init_db(auto_migrate=True)
        return

    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS interns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL,
                manager_name TEXT NOT NULL,
                join_date TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS checklist_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                intern_id INTEGER NOT NULL,
                day_range TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (intern_id) REFERENCES interns(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS access_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_code TEXT NOT NULL UNIQUE,
                intern_id INTEGER NOT NULL,
                system_name TEXT NOT NULL,
                reason TEXT NOT NULL,
                priority TEXT NOT NULL DEFAULT 'medium',
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                FOREIGN KEY (intern_id) REFERENCES interns(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                intern_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                tool_trace_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (intern_id) REFERENCES interns(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS meetings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_code TEXT NOT NULL UNIQUE,
                intern_id INTEGER NOT NULL,
                manager_name TEXT NOT NULL,
                topic TEXT NOT NULL,
                scheduled_date TEXT NOT NULL,
                scheduled_time TEXT NOT NULL,
                meet_link TEXT NOT NULL DEFAULT '',
                recipient_email TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'scheduled',
                created_at TEXT NOT NULL,
                FOREIGN KEY (intern_id) REFERENCES interns(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS leave_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                leave_code TEXT NOT NULL UNIQUE,
                intern_id INTEGER NOT NULL,
                leave_date TEXT NOT NULL,
                leave_type TEXT NOT NULL DEFAULT 'casual',
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending_approval',
                created_at TEXT NOT NULL,
                FOREIGN KEY (intern_id) REFERENCES interns(id) ON DELETE CASCADE
            );
            """
        )

        existing_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(meetings)").fetchall()
        }
        if "meet_link" not in existing_cols:
            conn.execute("ALTER TABLE meetings ADD COLUMN meet_link TEXT NOT NULL DEFAULT ''")
        if "recipient_email" not in existing_cols:
            conn.execute("ALTER TABLE meetings ADD COLUMN recipient_email TEXT NOT NULL DEFAULT ''")

        count = conn.execute("SELECT COUNT(*) FROM interns").fetchone()[0]
        if count == 0:
            _seed_sample_data(conn)
        conn.commit()
    finally:
        conn.close()


def _seed_sample_data(conn: sqlite3.Connection) -> None:
    now = _utc_now()
    sample_interns = [
        ("Riya Patel", "riya.patel@company.dev", "frontend", "Arjun Mehta", "2026-12-10"),
        ("Kabir Verma", "kabir.verma@company.dev", "data", "Neha Gupta", "2026-12-08"),
    ]

    for name, email, role, manager_name, join_date in sample_interns:
        cur = conn.execute(
            """
            INSERT INTO interns (name, email, role, manager_name, join_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (name, email, role, manager_name, join_date, now),
        )
        intern_id = cur.lastrowid
        template = ROLE_CHECKLIST_TEMPLATES.get(role, ROLE_CHECKLIST_TEMPLATES["general"])
        for idx, item in enumerate(template):
            initial_status = "completed" if (role == "frontend" and idx == 0) else "pending"
            conn.execute(
                """
                INSERT INTO checklist_items (intern_id, day_range, title, description, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (intern_id, item["day_range"], item["title"], item["description"], initial_status, now),
            )

    conn.execute(
        """
        INSERT INTO access_tickets (ticket_code, intern_id, system_name, reason, priority, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "TKT-101",
            1,
            "Figma Team Workspace",
            "Needed to review UI component library and design tokens.",
            "low",
            "approved",
            now,
        ),
    )


def get_all_interns(
    db_path: str | Path | None = None,
    company_id: str | None = None,
    manager_name: str | None = None,
) -> list[dict[str, Any]]:
    if use_mongodb(db_path):
        return mongo_db.get_all_interns(company_id=company_id, manager_name=manager_name)

    conn = get_connection(db_path)
    try:
        if manager_name:
            rows = conn.execute(
                "SELECT * FROM interns WHERE LOWER(manager_name) = LOWER(?) ORDER BY id ASC",
                (manager_name.strip(),),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM interns ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_intern(
    intern_id: int,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    if use_mongodb(db_path):
        return mongo_db.get_intern(intern_id, company_id=company_id)

    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM interns WHERE id = ?", (intern_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def create_intern_with_checklist(
    name: str,
    email: str,
    role: str,
    manager_name: str,
    join_date: str | None = None,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    if use_mongodb(db_path):
        return mongo_db.create_intern_with_checklist(
            name=name,
            email=email,
            role=role,
            manager_name=manager_name,
            join_date=join_date,
            company_id=company_id,
        )

    normalized_role = role.strip().lower()
    if normalized_role not in ROLE_CHECKLIST_TEMPLATES:
        normalized_role = "general"

    now = _utc_now()
    effective_join = join_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO interns (name, email, role, manager_name, join_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (name.strip(), email.strip(), normalized_role, manager_name.strip(), effective_join, now),
        )
        intern_id = cur.lastrowid
        for item in ROLE_CHECKLIST_TEMPLATES[normalized_role]:
            conn.execute(
                """
                INSERT INTO checklist_items (intern_id, day_range, title, description, status, updated_at)
                VALUES (?, ?, ?, ?, 'pending', ?)
                """,
                (intern_id, item["day_range"], item["title"], item["description"], now),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM interns WHERE id = ?", (intern_id,)).fetchone()
        return dict(row)
    except sqlite3.IntegrityError as exc:
        raise DuplicateRecordError("An intern with this email already exists.") from exc
    finally:
        conn.close()


def get_checklist_for_intern(
    intern_id: int,
    status_filter: str = "all",
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    if use_mongodb(db_path):
        return mongo_db.get_checklist_for_intern(
            intern_id, status_filter=status_filter, company_id=company_id
        )

    conn = get_connection(db_path)
    try:
        all_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM checklist_items WHERE intern_id = ? ORDER BY id ASC",
                (intern_id,),
            ).fetchall()
        ]
        total = len(all_rows)
        completed = sum(1 for item in all_rows if item["status"] == "completed")
        in_progress = sum(1 for item in all_rows if item["status"] == "in_progress")
        pending = sum(1 for item in all_rows if item["status"] == "pending")
        percent = round((completed / total) * 100) if total else 0

        if status_filter and status_filter != "all":
            items = [item for item in all_rows if item["status"] == status_filter]
        else:
            items = all_rows

        return {
            "items": items,
            "stats": {
                "total": total,
                "completed": completed,
                "in_progress": in_progress,
                "pending": pending,
                "percent": percent,
            },
        }
    finally:
        conn.close()


def get_checklist_item(
    item_id: int,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    if use_mongodb(db_path):
        return mongo_db.get_checklist_item(item_id, company_id=company_id)
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM checklist_items WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_checklist_item_status(
    item_id: int,
    status: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    if use_mongodb(db_path):
        return mongo_db.update_checklist_item_status(item_id, status, company_id=company_id)

    valid_statuses = {"pending", "in_progress", "completed"}
    if status not in valid_statuses:
        raise ValueError(f"Invalid status '{status}'. Must be one of {sorted(valid_statuses)}.")

    now = _utc_now()
    conn = get_connection(db_path)
    try:
        conn.execute(
            "UPDATE checklist_items SET status = ?, updated_at = ? WHERE id = ?",
            (status, now, item_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM checklist_items WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_ticket(
    ticket_id: int,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    if use_mongodb(db_path):
        return mongo_db.get_ticket(ticket_id, company_id=company_id)

    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM access_tickets WHERE id = ?", (ticket_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_tickets(
    intern_id: int | None = None,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> list[dict[str, Any]]:
    if use_mongodb(db_path):
        return mongo_db.get_tickets(intern_id=intern_id, company_id=company_id)

    conn = get_connection(db_path)
    try:
        if intern_id is not None:
            rows = conn.execute(
                "SELECT * FROM access_tickets WHERE intern_id = ? ORDER BY id DESC",
                (intern_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM access_tickets ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_ticket_record(
    intern_id: int,
    system_name: str,
    reason: str,
    priority: str = "medium",
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Create a ticket or return an existing active ticket for the same system."""
    if use_mongodb(db_path):
        return mongo_db.create_ticket_record(
            intern_id=intern_id,
            system_name=system_name,
            reason=reason,
            priority=priority,
            company_id=company_id,
        )

    normalized_priority = priority.lower().strip()
    if normalized_priority not in {"low", "medium", "high"}:
        normalized_priority = "medium"

    conn = get_connection(db_path)
    try:
        existing = conn.execute(
            """
            SELECT * FROM access_tickets
            WHERE intern_id = ? AND LOWER(system_name) = LOWER(?) AND status IN ('open', 'approved')
            ORDER BY id DESC LIMIT 1
            """,
            (intern_id, system_name.strip()),
        ).fetchone()
        if existing:
            return dict(existing), False

        max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM access_tickets").fetchone()[0]
        ticket_code = f"TKT-{101 + max_id}"
        now = _utc_now()

        cur = conn.execute(
            """
            INSERT INTO access_tickets (ticket_code, intern_id, system_name, reason, priority, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'open', ?)
            """,
            (ticket_code, intern_id, system_name.strip(), reason.strip(), normalized_priority, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM access_tickets WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row), True
    finally:
        conn.close()


def update_ticket_status(
    ticket_id: int,
    status: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    if use_mongodb(db_path):
        return mongo_db.update_ticket_status(ticket_id, status, company_id=company_id)

    valid_statuses = {"open", "approved", "resolved"}
    if status not in valid_statuses:
        raise ValueError(f"Invalid ticket status '{status}'. Must be one of {sorted(valid_statuses)}.")

    conn = get_connection(db_path)
    try:
        conn.execute("UPDATE access_tickets SET status = ? WHERE id = ?", (status, ticket_id))
        conn.commit()
        row = conn.execute("SELECT * FROM access_tickets WHERE id = ?", (ticket_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_chat_history(
    intern_id: int,
    limit: int = 30,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> list[dict[str, Any]]:
    if use_mongodb(db_path):
        return mongo_db.get_chat_history(intern_id, limit=limit, company_id=company_id)

    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM chat_messages WHERE intern_id = ? ORDER BY id DESC LIMIT ?
            ) sub ORDER BY id ASC
            """,
            (intern_id, limit),
        ).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            try:
                item["tool_trace"] = json.loads(item.pop("tool_trace_json", "[]"))
            except json.JSONDecodeError:
                item["tool_trace"] = []
            results.append(item)
        return results
    finally:
        conn.close()


def add_chat_message(
    intern_id: int,
    role: str,
    content: str,
    tool_trace: list[dict[str, Any]] | None = None,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    if use_mongodb(db_path):
        return mongo_db.add_chat_message(
            intern_id=intern_id,
            role=role,
            content=content,
            tool_trace=tool_trace,
            company_id=company_id,
        )

    now = _utc_now()
    trace_json = json.dumps(tool_trace or [])
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO chat_messages (intern_id, role, content, tool_trace_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (intern_id, role, content, trace_json, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM chat_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        item = dict(row)
        item["tool_trace"] = tool_trace or []
        item.pop("tool_trace_json", None)
        return item
    finally:
        conn.close()


def clear_chat_history(
    intern_id: int,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> None:
    if use_mongodb(db_path):
        mongo_db.clear_chat_history(intern_id, company_id=company_id)
        return

    conn = get_connection(db_path)
    try:
        conn.execute("DELETE FROM chat_messages WHERE intern_id = ?", (intern_id,))
        conn.commit()
    finally:
        conn.close()


def create_meeting_record(
    intern_id: int,
    manager_name: str,
    topic: str,
    scheduled_date: str,
    scheduled_time: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
    meet_link: str = "",
    recipient_email: str = "",
) -> dict[str, Any]:
    if use_mongodb(db_path):
        return mongo_db.create_meeting_record(
            intern_id=intern_id,
            manager_name=manager_name,
            topic=topic,
            scheduled_date=scheduled_date,
            scheduled_time=scheduled_time,
            company_id=company_id,
            meet_link=meet_link,
            recipient_email=recipient_email,
        )

    now = _utc_now()
    conn = get_connection(db_path)
    try:
        max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM meetings").fetchone()[0]
        meeting_code = f"MTG-{101 + max_id}"
        cur = conn.execute(
            """
            INSERT INTO meetings (meeting_code, intern_id, manager_name, topic, scheduled_date, scheduled_time, meet_link, recipient_email, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?)
            """,
            (
                meeting_code,
                intern_id,
                manager_name.strip(),
                topic.strip(),
                scheduled_date.strip(),
                scheduled_time.strip(),
                meet_link.strip(),
                recipient_email.strip(),
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM meetings WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def get_meetings(
    intern_id: int | None = None,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> list[dict[str, Any]]:
    if use_mongodb(db_path):
        return mongo_db.get_meetings(intern_id, company_id=company_id)

    conn = get_connection(db_path)
    try:
        if intern_id is None:
            rows = conn.execute("SELECT * FROM meetings ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM meetings WHERE intern_id = ? ORDER BY id DESC",
                (intern_id,),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_leave_record(
    intern_id: int,
    leave_date: str,
    leave_type: str,
    reason: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    if use_mongodb(db_path):
        return mongo_db.create_leave_record(
            intern_id=intern_id,
            leave_date=leave_date,
            leave_type=leave_type,
            reason=reason,
            company_id=company_id,
        )

    normalized_type = leave_type.strip().lower()
    if normalized_type not in {"casual", "sick", "exam"}:
        normalized_type = "casual"

    now = _utc_now()
    conn = get_connection(db_path)
    try:
        max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM leave_requests").fetchone()[0]
        leave_code = f"LVE-{101 + max_id}"
        cur = conn.execute(
            """
            INSERT INTO leave_requests (leave_code, intern_id, leave_date, leave_type, reason, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending_approval', ?)
            """,
            (leave_code, intern_id, leave_date.strip(), normalized_type, reason.strip(), now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM leave_requests WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def get_leave(
    leave_id: int,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    if use_mongodb(db_path):
        return mongo_db.get_leave(leave_id, company_id=company_id)

    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM leave_requests WHERE id = ?", (leave_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_leaves(
    intern_id: int | None = None,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> list[dict[str, Any]]:
    if use_mongodb(db_path):
        return mongo_db.get_leaves(intern_id=intern_id, company_id=company_id)

    conn = get_connection(db_path)
    try:
        if intern_id is not None:
            rows = conn.execute(
                "SELECT * FROM leave_requests WHERE intern_id = ? ORDER BY id DESC",
                (intern_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM leave_requests ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_leave_status(
    leave_id: int,
    status: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    if use_mongodb(db_path):
        return mongo_db.update_leave_status(leave_id, status, company_id=company_id)

    if status not in {"pending_approval", "approved", "rejected"}:
        raise ValueError(f"Invalid leave status '{status}'.")
    conn = get_connection(db_path)
    try:
        conn.execute("UPDATE leave_requests SET status = ? WHERE id = ?", (status, leave_id))
        conn.commit()
        row = conn.execute("SELECT * FROM leave_requests WHERE id = ?", (leave_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()
