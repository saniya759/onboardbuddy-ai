"""Multi-tenant MongoDB database layer for OnboardBuddy AI (MongoDB Compass compatible)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from backend.constants import (
    DEFAULT_COMPANY_ID,
    DEFAULT_COMPANY_NAME,
    DEFAULT_COMPANY_SLUG,
    ROLE_CHECKLIST_TEMPLATES,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SQLITE_PATH = PROJECT_ROOT / "onboarding.db"

_CLIENTS: dict[str, MongoClient] = {}
_INDEXED_DBS: set[tuple[str, str]] = set()


class DuplicateRecordError(ValueError):
    """Raised when inserting a record violates a unique constraint."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_company_id(company_id: str | None) -> str:
    cid = (company_id or "").strip().lower()
    return cid or DEFAULT_COMPANY_ID


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return slug or "company"


def get_mongo_uri() -> str:
    return (os.getenv("MONGO_URI") or "").strip() or "mongodb://127.0.0.1:27017"


def get_mongo_db_name() -> str:
    return (os.getenv("MONGO_DB_NAME") or "").strip() or "onboardbuddy"


def get_client(uri: str | None = None) -> MongoClient:
    target_uri = uri or get_mongo_uri()
    if target_uri not in _CLIENTS:
        _CLIENTS[target_uri] = MongoClient(target_uri, serverSelectionTimeoutMS=5000)
    return _CLIENTS[target_uri]


def get_db(db_name: str | None = None, uri: str | None = None) -> Database:
    target_uri = uri or get_mongo_uri()
    target_name = db_name or get_mongo_db_name()
    client = get_client(target_uri)
    database = client[target_name]
    cache_key = (target_uri, target_name)
    if cache_key not in _INDEXED_DBS:
        ensure_indexes(database)
        _INDEXED_DBS.add(cache_key)
    return database


def reset_client_cache() -> None:
    """Clear cached MongoDB clients/index markers (useful for tests)."""
    _CLIENTS.clear()
    _INDEXED_DBS.clear()


def ping(db_name: str | None = None, uri: str | None = None) -> bool:
    try:
        client = get_client(uri or get_mongo_uri())
        client.admin.command("ping")
        if db_name:
            _ = client[db_name].list_collection_names()
        return True
    except Exception:
        return False


def ensure_indexes(database: Database) -> None:
    """Create tenant-scoped indexes across all OnboardBuddy SaaS collections."""
    database.companies.create_index([("company_id", ASCENDING)], unique=True)
    database.companies.create_index([("slug", ASCENDING)], unique=True)

    database.users.create_index([("id", ASCENDING)], unique=True)
    database.users.create_index([("email", ASCENDING)], unique=True)
    database.users.create_index([("company_id", ASCENDING)])

    database.interns.create_index([("id", ASCENDING)], unique=True)
    database.interns.create_index(
        [("company_id", ASCENDING), ("email", ASCENDING)], unique=True
    )
    database.interns.create_index([("company_id", ASCENDING), ("id", ASCENDING)])

    database.checklist_items.create_index([("id", ASCENDING)], unique=True)
    database.checklist_items.create_index(
        [("company_id", ASCENDING), ("intern_id", ASCENDING), ("id", ASCENDING)]
    )

    database.checklist_templates.create_index(
        [("company_id", ASCENDING), ("role", ASCENDING)], unique=True
    )

    database.access_tickets.create_index([("id", ASCENDING)], unique=True)
    database.access_tickets.create_index(
        [("company_id", ASCENDING), ("ticket_code", ASCENDING)], unique=True
    )
    database.access_tickets.create_index(
        [("company_id", ASCENDING), ("intern_id", ASCENDING)]
    )

    database.chat_messages.create_index([("id", ASCENDING)], unique=True)
    database.chat_messages.create_index(
        [("company_id", ASCENDING), ("intern_id", ASCENDING), ("id", ASCENDING)]
    )

    database.meetings.create_index([("id", ASCENDING)], unique=True)
    database.meetings.create_index(
        [("company_id", ASCENDING), ("meeting_code", ASCENDING)], unique=True
    )
    database.meetings.create_index(
        [("company_id", ASCENDING), ("intern_id", ASCENDING)]
    )

    database.leave_requests.create_index([("id", ASCENDING)], unique=True)
    database.leave_requests.create_index(
        [("company_id", ASCENDING), ("leave_code", ASCENDING)], unique=True
    )
    database.leave_requests.create_index(
        [("company_id", ASCENDING), ("intern_id", ASCENDING)]
    )

    database.handbook_docs.create_index([("id", ASCENDING)], unique=True)
    database.handbook_docs.create_index(
        [("company_id", ASCENDING), ("doc_id", ASCENDING)], unique=True
    )

    database.handbook_chunks.create_index([("id", ASCENDING)], unique=True)
    database.handbook_chunks.create_index(
        [("company_id", ASCENDING), ("doc_id", ASCENDING)]
    )

    database.integrations.create_index(
        [("company_id", ASCENDING), ("provider", ASCENDING)], unique=True
    )

    database.audit_logs.create_index([("id", ASCENDING)], unique=True)
    database.audit_logs.create_index(
        [("company_id", ASCENDING), ("created_at", DESCENDING)]
    )


def _next_id(database: Database, counter_name: str) -> int:
    doc = database.counters.find_one_and_update(
        {"_id": counter_name},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int(doc["seq"])


def _sync_counter(database: Database, counter_name: str, min_value: int) -> None:
    if min_value <= 0:
        return
    database.counters.update_one(
        {"_id": counter_name},
        {"$max": {"seq": int(min_value)}},
        upsert=True,
    )


def _clean(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    out = dict(doc)
    out.pop("_id", None)
    return out


# ---------------------------------------------------------------------------
# Companies & Checklist Templates
# ---------------------------------------------------------------------------


def ensure_default_company(database: Database | None = None) -> dict[str, Any]:
    db = database if database is not None else get_db()
    now = _utc_now()
    db.companies.update_one(
        {"company_id": DEFAULT_COMPANY_ID},
        {
            "$setOnInsert": {
                "company_id": DEFAULT_COMPANY_ID,
                "name": DEFAULT_COMPANY_NAME,
                "slug": DEFAULT_COMPANY_SLUG,
                "domain": "company.dev",
                "plan": "growth",
                "created_at": now,
            }
        },
        upsert=True,
    )
    ensure_default_templates(DEFAULT_COMPANY_ID, database=db)
    return _clean(db.companies.find_one({"company_id": DEFAULT_COMPANY_ID})) or {}


def create_company(
    name: str,
    domain: str = "",
    company_id: str | None = None,
    plan: str = "growth",
) -> dict[str, Any]:
    db = get_db()
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Company name is required.")
    base_slug = _slugify(company_id or clean_name)
    slug = base_slug
    suffix = 1
    while db.companies.find_one({"$or": [{"company_id": slug}, {"slug": slug}]}):
        suffix += 1
        slug = f"{base_slug}-{suffix}"

    now = _utc_now()
    doc = {
        "company_id": slug,
        "name": clean_name,
        "slug": slug,
        "domain": domain.strip().lower(),
        "plan": plan,
        "created_at": now,
    }
    try:
        db.companies.insert_one(doc)
    except DuplicateKeyError as exc:
        raise DuplicateRecordError(f"Company '{slug}' already exists.") from exc
    ensure_default_templates(slug, database=db)
    return _clean(doc) or {}


def get_company(company_id: str) -> dict[str, Any] | None:
    db = get_db()
    return _clean(db.companies.find_one({"company_id": _normalize_company_id(company_id)}))


def find_company_by_name_or_id(company_name_or_id: str) -> dict[str, Any] | None:
    db = get_db()
    raw = (company_name_or_id or "").strip()
    if not raw:
        return None
    slug = _slugify(raw)
    doc = db.companies.find_one(
        {
            "$or": [
                {"company_id": raw},
                {"company_id": slug},
                {"slug": slug},
                {"name": {"$regex": f"^{re.escape(raw)}$", "$options": "i"}},
            ]
        }
    )
    return _clean(doc)


def list_companies() -> list[dict[str, Any]]:
    db = get_db()
    return [
        _clean(doc)
        for doc in db.companies.find({}, {"_id": 0}).sort("created_at", ASCENDING)
        if doc
    ]


def ensure_default_templates(
    company_id: str | None = None, database: Database | None = None
) -> None:
    db = database if database is not None else get_db()
    cid = _normalize_company_id(company_id)
    now = _utc_now()
    for role, items in ROLE_CHECKLIST_TEMPLATES.items():
        db.checklist_templates.update_one(
            {"company_id": cid, "role": role},
            {
                "$setOnInsert": {
                    "company_id": cid,
                    "role": role,
                    "items": items,
                    "updated_at": now,
                }
            },
            upsert=True,
        )


def get_checklist_templates(company_id: str | None = None) -> dict[str, list[dict[str, str]]]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    ensure_default_templates(cid, database=db)
    rows = db.checklist_templates.find({"company_id": cid}, {"_id": 0})
    templates = {r["role"]: r["items"] for r in rows}
    for role, default_items in ROLE_CHECKLIST_TEMPLATES.items():
        templates.setdefault(role, default_items)
    return templates


def save_checklist_template(
    role: str,
    items: list[dict[str, str]],
    company_id: str | None = None,
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    normalized_role = role.strip().lower() or "general"
    clean_items = [
        {
            "day_range": str(i.get("day_range") or "Day 1").strip(),
            "title": str(i.get("title") or "").strip(),
            "description": str(i.get("description") or "").strip(),
        }
        for i in items
        if str(i.get("title") or "").strip()
    ]
    if not clean_items:
        raise ValueError("Template must include at least one checklist item with a title.")
    now = _utc_now()
    db.checklist_templates.update_one(
        {"company_id": cid, "role": normalized_role},
        {"$set": {"items": clean_items, "updated_at": now}},
        upsert=True,
    )
    return {
        "company_id": cid,
        "role": normalized_role,
        "items": clean_items,
        "updated_at": now,
    }


# ---------------------------------------------------------------------------
# Init & SQLite -> MongoDB Migration (idempotent)
# ---------------------------------------------------------------------------


def _seed_sample_data(database: Database, company_id: str = DEFAULT_COMPANY_ID) -> None:
    now = _utc_now()
    cid = _normalize_company_id(company_id)
    templates = get_checklist_templates(cid)
    sample_interns = [
        ("Riya Patel", "riya.patel@company.dev", "frontend", "Arjun Mehta", "2026-12-10"),
        ("Kabir Verma", "kabir.verma@company.dev", "data", "Neha Gupta", "2026-12-08"),
    ]
    first_intern_id: int | None = None
    for name, email, role, manager_name, join_date in sample_interns:
        intern_id = _next_id(database, "interns")
        if first_intern_id is None:
            first_intern_id = intern_id
        database.interns.insert_one(
            {
                "id": intern_id,
                "company_id": cid,
                "name": name,
                "email": email,
                "role": role,
                "manager_name": manager_name,
                "join_date": join_date,
                "created_at": now,
            }
        )
        template = templates.get(role, ROLE_CHECKLIST_TEMPLATES["general"])
        for idx, item in enumerate(template):
            initial_status = "completed" if (role == "frontend" and idx == 0) else "pending"
            database.checklist_items.insert_one(
                {
                    "id": _next_id(database, "checklist_items"),
                    "company_id": cid,
                    "intern_id": intern_id,
                    "day_range": item["day_range"],
                    "title": item["title"],
                    "description": item["description"],
                    "status": initial_status,
                    "updated_at": now,
                }
            )

    if first_intern_id is not None:
        ticket_id = _next_id(database, "access_tickets")
        database.access_tickets.insert_one(
            {
                "id": ticket_id,
                "company_id": cid,
                "ticket_code": "TKT-101",
                "intern_id": first_intern_id,
                "system_name": "Figma Team Workspace",
                "reason": "Needed to review UI component library and design tokens.",
                "priority": "low",
                "status": "approved",
                "created_at": now,
                "resolved_at": None,
            }
        )


def migrate_sqlite_to_mongo(
    sqlite_path: str | Path | None = None,
    company_id: str = DEFAULT_COMPANY_ID,
) -> dict[str, Any]:
    """Idempotently import existing SQLite onboarding.db rows into MongoDB."""
    source_path = Path(sqlite_path) if sqlite_path is not None else DEFAULT_SQLITE_PATH
    if not source_path.exists():
        return {"ok": False, "reason": f"SQLite file not found: {source_path}", "inserted": {}}

    db = get_db()
    cid = _normalize_company_id(company_id)
    ensure_default_company(database=db)

    conn = sqlite3.connect(str(source_path))
    conn.row_factory = sqlite3.Row
    inserted: dict[str, int] = {}
    skipped: dict[str, int] = {}
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        def _migrate_table(
            table_name: str,
            collection_name: str,
            transform: Any,
        ) -> None:
            if table_name not in tables:
                inserted[collection_name] = 0
                skipped[collection_name] = 0
                return
            rows = conn.execute(f"SELECT * FROM {table_name} ORDER BY id ASC").fetchall()
            max_id = 0
            ins_count = 0
            skip_count = 0
            col = db[collection_name]
            for row in rows:
                doc = transform(dict(row), cid)
                max_id = max(max_id, int(doc["id"]))
                res = col.update_one({"id": doc["id"]}, {"$setOnInsert": doc}, upsert=True)
                if res.upserted_id is not None:
                    ins_count += 1
                else:
                    skip_count += 1
            _sync_counter(db, collection_name, max_id)
            inserted[collection_name] = ins_count
            skipped[collection_name] = skip_count

        _migrate_table(
            "interns",
            "interns",
            lambda r, c: {
                "id": int(r["id"]),
                "company_id": c,
                "name": r["name"],
                "email": r["email"],
                "role": r["role"],
                "manager_name": r["manager_name"],
                "join_date": r["join_date"],
                "created_at": r["created_at"],
            },
        )
        _migrate_table(
            "checklist_items",
            "checklist_items",
            lambda r, c: {
                "id": int(r["id"]),
                "company_id": c,
                "intern_id": int(r["intern_id"]),
                "day_range": r["day_range"],
                "title": r["title"],
                "description": r["description"],
                "status": r["status"],
                "updated_at": r["updated_at"],
            },
        )
        _migrate_table(
            "access_tickets",
            "access_tickets",
            lambda r, c: {
                "id": int(r["id"]),
                "company_id": c,
                "ticket_code": r["ticket_code"],
                "intern_id": int(r["intern_id"]),
                "system_name": r["system_name"],
                "reason": r["reason"],
                "priority": r["priority"],
                "status": r["status"],
                "created_at": r["created_at"],
                "resolved_at": r["created_at"] if r["status"] == "resolved" else None,
            },
        )

        def _tx_chat(r: dict[str, Any], c: str) -> dict[str, Any]:
            try:
                trace = json.loads(r.get("tool_trace_json") or "[]")
            except json.JSONDecodeError:
                trace = []
            return {
                "id": int(r["id"]),
                "company_id": c,
                "intern_id": int(r["intern_id"]),
                "role": r["role"],
                "content": r["content"],
                "tool_trace": trace,
                "created_at": r["created_at"],
            }

        _migrate_table("chat_messages", "chat_messages", _tx_chat)
        _migrate_table(
            "meetings",
            "meetings",
            lambda r, c: {
                "id": int(r["id"]),
                "company_id": c,
                "meeting_code": r["meeting_code"],
                "intern_id": int(r["intern_id"]),
                "manager_name": r["manager_name"],
                "topic": r["topic"],
                "scheduled_date": r["scheduled_date"],
                "scheduled_time": r["scheduled_time"],
                "status": r["status"],
                "created_at": r["created_at"],
            },
        )
        _migrate_table(
            "leave_requests",
            "leave_requests",
            lambda r, c: {
                "id": int(r["id"]),
                "company_id": c,
                "leave_code": r["leave_code"],
                "intern_id": int(r["intern_id"]),
                "leave_date": r["leave_date"],
                "leave_type": r["leave_type"],
                "reason": r["reason"],
                "status": r["status"],
                "created_at": r["created_at"],
                "decided_at": r["created_at"] if r["status"] != "pending_approval" else None,
            },
        )
    finally:
        conn.close()

    return {
        "ok": True,
        "source": str(source_path),
        "company_id": cid,
        "db_name": db.name,
        "inserted": inserted,
        "skipped": skipped,
    }


def init_db(auto_migrate: bool = True) -> None:
    """Ensure indexes, default company/templates, and migrate or seed sample data."""
    db = get_db()
    ensure_default_company(database=db)
    if db.interns.count_documents({"company_id": DEFAULT_COMPANY_ID}) == 0:
        if auto_migrate and DEFAULT_SQLITE_PATH.exists():
            migrate_sqlite_to_mongo(DEFAULT_SQLITE_PATH, company_id=DEFAULT_COMPANY_ID)
        if db.interns.count_documents({"company_id": DEFAULT_COMPANY_ID}) == 0:
            _seed_sample_data(db, company_id=DEFAULT_COMPANY_ID)


# ---------------------------------------------------------------------------
# Interns
# ---------------------------------------------------------------------------


def get_all_interns(
    company_id: str | None = None,
    manager_name: str | None = None,
) -> list[dict[str, Any]]:
    db = get_db()
    query: dict[str, Any] = {"company_id": _normalize_company_id(company_id)}
    if manager_name:
        query["manager_name"] = {"$regex": f"^{re.escape(manager_name.strip())}$", "$options": "i"}
    return [
        doc for doc in db.interns.find(query, {"_id": 0}).sort("id", ASCENDING)
    ]


def get_intern(intern_id: int, company_id: str | None = None) -> dict[str, Any] | None:
    db = get_db()
    query: dict[str, Any] = {"id": int(intern_id), "company_id": _normalize_company_id(company_id)}
    return _clean(db.interns.find_one(query))


def get_intern_by_email(email: str, company_id: str | None = None) -> dict[str, Any] | None:
    db = get_db()
    clean_email = (email or "").strip()
    if not clean_email:
        return None
    query: dict[str, Any] = {
        "company_id": _normalize_company_id(company_id),
        "email": {"$regex": f"^{re.escape(clean_email)}$", "$options": "i"},
    }
    return _clean(db.interns.find_one(query))


def create_intern_with_checklist(
    name: str,
    email: str,
    role: str,
    manager_name: str,
    join_date: str | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    templates = get_checklist_templates(cid)
    normalized_role = role.strip().lower()
    if normalized_role not in templates:
        normalized_role = "general"

    now = _utc_now()
    effective_join = join_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    intern_id = _next_id(db, "interns")
    doc = {
        "id": intern_id,
        "company_id": cid,
        "name": name.strip(),
        "email": email.strip(),
        "role": normalized_role,
        "manager_name": manager_name.strip(),
        "join_date": effective_join,
        "created_at": now,
    }
    try:
        db.interns.insert_one(doc)
    except DuplicateKeyError as exc:
        raise DuplicateRecordError("An intern with this email already exists.") from exc

    for item in templates.get(normalized_role, ROLE_CHECKLIST_TEMPLATES["general"]):
        db.checklist_items.insert_one(
            {
                "id": _next_id(db, "checklist_items"),
                "company_id": cid,
                "intern_id": intern_id,
                "day_range": item["day_range"],
                "title": item["title"],
                "description": item["description"],
                "status": "pending",
                "updated_at": now,
            }
        )
    return _clean(doc) or {}


# ---------------------------------------------------------------------------
# Checklists
# ---------------------------------------------------------------------------


def get_checklist_for_intern(
    intern_id: int,
    status_filter: str = "all",
    company_id: str | None = None,
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    all_rows = list(
        db.checklist_items.find(
            {"company_id": cid, "intern_id": int(intern_id)}, {"_id": 0}
        ).sort("id", ASCENDING)
    )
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


def get_checklist_item(
    item_id: int,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return _clean(db.checklist_items.find_one({"id": int(item_id), "company_id": cid}))


def update_checklist_item_status(
    item_id: int,
    status: str,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    valid_statuses = {"pending", "in_progress", "completed"}
    if status not in valid_statuses:
        raise ValueError(f"Invalid status '{status}'. Must be one of {sorted(valid_statuses)}.")

    db = get_db()
    cid = _normalize_company_id(company_id)
    now = _utc_now()
    doc = db.checklist_items.find_one_and_update(
        {"id": int(item_id), "company_id": cid},
        {"$set": {"status": status, "updated_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    return _clean(doc)


# ---------------------------------------------------------------------------
# IT Access Tickets
# ---------------------------------------------------------------------------


def get_ticket(ticket_id: int, company_id: str | None = None) -> dict[str, Any] | None:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return _clean(db.access_tickets.find_one({"id": int(ticket_id), "company_id": cid}))


def get_tickets(
    intern_id: int | None = None,
    company_id: str | None = None,
) -> list[dict[str, Any]]:
    db = get_db()
    query: dict[str, Any] = {"company_id": _normalize_company_id(company_id)}
    if intern_id is not None:
        query["intern_id"] = int(intern_id)
    return list(db.access_tickets.find(query, {"_id": 0}).sort("id", DESCENDING))


def create_ticket_record(
    intern_id: int,
    system_name: str,
    reason: str,
    priority: str = "medium",
    company_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    normalized_priority = priority.lower().strip()
    if normalized_priority not in {"low", "medium", "high"}:
        normalized_priority = "medium"

    clean_system = system_name.strip()
    existing = db.access_tickets.find_one(
        {
            "company_id": cid,
            "intern_id": int(intern_id),
            "system_name": {"$regex": f"^{re.escape(clean_system)}$", "$options": "i"},
            "status": {"$in": ["open", "approved"]},
        },
        {"_id": 0},
        sort=[("id", DESCENDING)],
    )
    if existing:
        return existing, False

    last_ticket = db.access_tickets.find_one(
        {"company_id": cid}, {"id": 1}, sort=[("id", DESCENDING)]
    )
    seq_offset = db.access_tickets.count_documents({"company_id": cid})
    next_ticket_id = _next_id(db, "access_tickets")
    code_num = max(101 + seq_offset, 101 + (int(last_ticket["id"]) if last_ticket else 0))
    ticket_code = f"TKT-{code_num}"
    while db.access_tickets.find_one({"company_id": cid, "ticket_code": ticket_code}):
        code_num += 1
        ticket_code = f"TKT-{code_num}"

    doc = {
        "id": next_ticket_id,
        "company_id": cid,
        "ticket_code": ticket_code,
        "intern_id": int(intern_id),
        "system_name": clean_system,
        "reason": reason.strip(),
        "priority": normalized_priority,
        "status": "open",
        "created_at": _utc_now(),
        "resolved_at": None,
    }
    db.access_tickets.insert_one(doc)
    return _clean(doc) or {}, True


def update_ticket_status(
    ticket_id: int,
    status: str,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    valid_statuses = {"open", "approved", "resolved"}
    if status not in valid_statuses:
        raise ValueError(f"Invalid ticket status '{status}'. Must be one of {sorted(valid_statuses)}.")

    db = get_db()
    cid = _normalize_company_id(company_id)
    updates: dict[str, Any] = {"status": status}
    if status == "resolved":
        updates["resolved_at"] = _utc_now()
    doc = db.access_tickets.find_one_and_update(
        {"id": int(ticket_id), "company_id": cid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    return _clean(doc)


# ---------------------------------------------------------------------------
# Chat History
# ---------------------------------------------------------------------------


def get_chat_history(
    intern_id: int,
    limit: int = 30,
    company_id: str | None = None,
) -> list[dict[str, Any]]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    docs = list(
        db.chat_messages.find(
            {"company_id": cid, "intern_id": int(intern_id)}, {"_id": 0}
        )
        .sort("id", DESCENDING)
        .limit(int(limit))
    )
    docs.reverse()
    for d in docs:
        d.setdefault("tool_trace", [])
    return docs


def add_chat_message(
    intern_id: int,
    role: str,
    content: str,
    tool_trace: list[dict[str, Any]] | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    doc = {
        "id": _next_id(db, "chat_messages"),
        "company_id": cid,
        "intern_id": int(intern_id),
        "role": role,
        "content": content,
        "tool_trace": tool_trace or [],
        "created_at": _utc_now(),
    }
    db.chat_messages.insert_one(doc)
    return _clean(doc) or {}


def clear_chat_history(intern_id: int, company_id: str | None = None) -> None:
    db = get_db()
    cid = _normalize_company_id(company_id)
    db.chat_messages.delete_many({"company_id": cid, "intern_id": int(intern_id)})


# ---------------------------------------------------------------------------
# Meetings
# ---------------------------------------------------------------------------


def create_meeting_record(
    intern_id: int,
    manager_name: str,
    topic: str,
    scheduled_date: str,
    scheduled_time: str,
    company_id: str | None = None,
    meet_link: str = "",
    recipient_email: str = "",
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    seq_offset = db.meetings.count_documents({"company_id": cid})
    code_num = 101 + seq_offset
    meeting_code = f"MTG-{code_num}"
    while db.meetings.find_one({"company_id": cid, "meeting_code": meeting_code}):
        code_num += 1
        meeting_code = f"MTG-{code_num}"
    doc = {
        "id": _next_id(db, "meetings"),
        "company_id": cid,
        "meeting_code": meeting_code,
        "intern_id": int(intern_id),
        "manager_name": manager_name.strip(),
        "topic": topic.strip(),
        "scheduled_date": scheduled_date.strip(),
        "scheduled_time": scheduled_time.strip(),
        "meet_link": (meet_link or "").strip(),
        "recipient_email": (recipient_email or "").strip(),
        "status": "scheduled",
        "created_at": _utc_now(),
    }
    db.meetings.insert_one(doc)
    return _clean(doc) or {}


def get_meetings(intern_id: int | None = None, company_id: str | None = None) -> list[dict[str, Any]]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    query: dict[str, Any] = {"company_id": cid}
    if intern_id is not None:
        query["intern_id"] = int(intern_id)
    return list(
        db.meetings.find(query, {"_id": 0}).sort("id", DESCENDING)
    )


# ---------------------------------------------------------------------------
# Leave Requests
# ---------------------------------------------------------------------------


def create_leave_record(
    intern_id: int,
    leave_date: str,
    leave_type: str,
    reason: str,
    company_id: str | None = None,
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    normalized_type = leave_type.strip().lower()
    if normalized_type not in {"casual", "sick", "exam"}:
        normalized_type = "casual"
    seq_offset = db.leave_requests.count_documents({"company_id": cid})
    code_num = 101 + seq_offset
    leave_code = f"LVE-{code_num}"
    while db.leave_requests.find_one({"company_id": cid, "leave_code": leave_code}):
        code_num += 1
        leave_code = f"LVE-{code_num}"
    doc = {
        "id": _next_id(db, "leave_requests"),
        "company_id": cid,
        "leave_code": leave_code,
        "intern_id": int(intern_id),
        "leave_date": leave_date.strip(),
        "leave_type": normalized_type,
        "reason": reason.strip(),
        "status": "pending_approval",
        "created_at": _utc_now(),
        "decided_at": None,
    }
    db.leave_requests.insert_one(doc)
    return _clean(doc) or {}


def get_leave(leave_id: int, company_id: str | None = None) -> dict[str, Any] | None:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return _clean(db.leave_requests.find_one({"id": int(leave_id), "company_id": cid}))


def get_leaves(
    intern_id: int | None = None,
    company_id: str | None = None,
) -> list[dict[str, Any]]:
    db = get_db()
    query: dict[str, Any] = {"company_id": _normalize_company_id(company_id)}
    if intern_id is not None:
        query["intern_id"] = int(intern_id)
    return list(db.leave_requests.find(query, {"_id": 0}).sort("id", DESCENDING))


def update_leave_status(
    leave_id: int,
    status: str,
    company_id: str | None = None,
) -> dict[str, Any] | None:
    if status not in {"pending_approval", "approved", "rejected"}:
        raise ValueError(f"Invalid leave status '{status}'.")
    db = get_db()
    cid = _normalize_company_id(company_id)
    updates: dict[str, Any] = {"status": status}
    if status != "pending_approval":
        updates["decided_at"] = _utc_now()
    doc = db.leave_requests.find_one_and_update(
        {"id": int(leave_id), "company_id": cid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    return _clean(doc)


# ---------------------------------------------------------------------------
# Users (Auth + RBAC)
# ---------------------------------------------------------------------------


def create_user(
    company_id: str,
    name: str,
    email: str,
    password_hash: str,
    role: str = "intern",
    intern_id: int | None = None,
    manager_name: str | None = None,
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    normalized_role = role.strip().lower()
    if normalized_role not in {"hr_admin", "manager", "intern"}:
        raise ValueError(f"Invalid role '{role}'.")
    doc = {
        "id": _next_id(db, "users"),
        "company_id": cid,
        "name": name.strip(),
        "email": email.strip().lower(),
        "password_hash": password_hash,
        "role": normalized_role,
        "intern_id": int(intern_id) if intern_id is not None else None,
        "manager_name": (manager_name or "").strip() or None,
        "created_at": _utc_now(),
    }
    try:
        db.users.insert_one(doc)
    except DuplicateKeyError as exc:
        raise DuplicateRecordError("An account with this email already exists.") from exc
    return _clean(doc) or {}


def get_user_by_email(email: str) -> dict[str, Any] | None:
    db = get_db()
    return _clean(db.users.find_one({"email": (email or "").strip().lower()}))


def get_user_by_id(user_id: int) -> dict[str, Any] | None:
    db = get_db()
    return _clean(db.users.find_one({"id": int(user_id)}))


def list_users(company_id: str) -> list[dict[str, Any]]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return list(
        db.users.find({"company_id": cid}, {"_id": 0, "password_hash": 0}).sort("id", ASCENDING)
    )


def count_users(company_id: str | None = None) -> int:
    db = get_db()
    flt = {"company_id": _normalize_company_id(company_id)} if company_id else {}
    return int(db.users.count_documents(flt))


# ---------------------------------------------------------------------------
# Custom Company Handbook Docs & Chunks (RAG)
# ---------------------------------------------------------------------------


def save_handbook_document(
    company_id: str,
    doc_id: str,
    title: str,
    filename: str,
    file_type: str,
    chunks: list[dict[str, Any]],
    uploaded_by: str = "",
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    now = _utc_now()
    db.handbook_docs.delete_many({"company_id": cid, "doc_id": doc_id})
    db.handbook_chunks.delete_many({"company_id": cid, "doc_id": doc_id})

    doc = {
        "id": _next_id(db, "handbook_docs"),
        "company_id": cid,
        "doc_id": doc_id,
        "title": title.strip() or filename,
        "filename": filename,
        "file_type": file_type.lower(),
        "chunks_count": len(chunks),
        "uploaded_by": uploaded_by,
        "created_at": now,
    }
    db.handbook_docs.insert_one(doc)

    for idx, ch in enumerate(chunks):
        db.handbook_chunks.insert_one(
            {
                "id": _next_id(db, "handbook_chunks"),
                "company_id": cid,
                "doc_id": doc_id,
                "title": doc["title"],
                "chunk_index": idx,
                "text": str(ch.get("text", "")),
                "keywords": list(ch.get("keywords", [])),
                "created_at": now,
            }
        )
    return _clean(doc) or {}


def list_handbook_docs(company_id: str) -> list[dict[str, Any]]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return list(
        db.handbook_docs.find({"company_id": cid}, {"_id": 0}).sort("id", DESCENDING)
    )


def get_handbook_chunks(company_id: str) -> list[dict[str, Any]]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return list(
        db.handbook_chunks.find({"company_id": cid}, {"_id": 0}).sort(
            [("doc_id", ASCENDING), ("chunk_index", ASCENDING)]
        )
    )


def delete_handbook_doc(company_id: str, doc_id: str) -> bool:
    db = get_db()
    cid = _normalize_company_id(company_id)
    res = db.handbook_docs.delete_one({"company_id": cid, "doc_id": doc_id})
    db.handbook_chunks.delete_many({"company_id": cid, "doc_id": doc_id})
    return res.deleted_count > 0


# ---------------------------------------------------------------------------
# Per-Company Encrypted Integrations
# ---------------------------------------------------------------------------


def upsert_integration(
    company_id: str,
    provider: str,
    encrypted_config: str,
    meta: dict[str, Any] | None = None,
    updated_by: str = "",
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    prov = provider.strip().lower()
    now = _utc_now()
    db.integrations.update_one(
        {"company_id": cid, "provider": prov},
        {
            "$set": {
                "encrypted_config": encrypted_config,
                "meta": meta or {},
                "updated_by": updated_by,
                "updated_at": now,
            }
        },
        upsert=True,
    )
    return {
        "company_id": cid,
        "provider": prov,
        "meta": meta or {},
        "updated_by": updated_by,
        "updated_at": now,
    }


def get_integration(company_id: str, provider: str) -> dict[str, Any] | None:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return _clean(db.integrations.find_one({"company_id": cid, "provider": provider.strip().lower()}))


def list_integrations(company_id: str) -> list[dict[str, Any]]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return list(
        db.integrations.find({"company_id": cid}, {"_id": 0, "encrypted_config": 0}).sort(
            "provider", ASCENDING
        )
    )


def delete_integration(company_id: str, provider: str) -> bool:
    db = get_db()
    cid = _normalize_company_id(company_id)
    res = db.integrations.delete_one({"company_id": cid, "provider": provider.strip().lower()})
    return res.deleted_count > 0


# ---------------------------------------------------------------------------
# Persistent Enterprise Audit Logs
# ---------------------------------------------------------------------------


def add_audit_log(
    company_id: str,
    action: str,
    target: str = "",
    actor_email: str = "system",
    actor_role: str = "system",
    source: str = "web",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    safe_details: dict[str, Any] = {}
    for k, v in (details or {}).items():
        if any(s in k.lower() for s in ("token", "secret", "password", "key")):
            safe_details[k] = "***"
        else:
            safe_details[k] = v
    doc = {
        "id": _next_id(db, "audit_logs"),
        "company_id": cid,
        "actor_email": actor_email,
        "actor_role": actor_role,
        "source": source,
        "action": action,
        "target": target,
        "details": safe_details,
        "created_at": _utc_now(),
    }
    db.audit_logs.insert_one(doc)
    return _clean(doc) or {}


def list_audit_logs(company_id: str, limit: int = 50) -> list[dict[str, Any]]:
    db = get_db()
    cid = _normalize_company_id(company_id)
    return list(
        db.audit_logs.find({"company_id": cid}, {"_id": 0})
        .sort("id", DESCENDING)
        .limit(max(1, min(int(limit), 200)))
    )


def get_collection_counts(company_id: str | None = None) -> dict[str, int]:
    """Return document counts for MongoDB Compass / health verification."""
    db = get_db()
    flt = {"company_id": _normalize_company_id(company_id)} if company_id else {}
    collections = [
        "companies",
        "users",
        "interns",
        "checklist_items",
        "checklist_templates",
        "access_tickets",
        "chat_messages",
        "meetings",
        "leave_requests",
        "handbook_docs",
        "handbook_chunks",
        "integrations",
        "audit_logs",
    ]
    return {name: db[name].count_documents(flt) for name in collections}


if __name__ == "__main__":
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="OnboardBuddy AI MongoDB utilities")
    parser.add_argument("--migrate", action="store_true", help="Migrate onboarding.db into MongoDB")
    parser.add_argument("--status", action="store_true", help="Print MongoDB collection counts")
    args = parser.parse_args()

    if args.migrate:
        result = migrate_sqlite_to_mongo()
        print(json.dumps(result, indent=2))
    if args.status or not args.migrate:
        print(json.dumps({"uri": get_mongo_uri(), "db": get_mongo_db_name(), "counts": get_collection_counts()}, indent=2))
