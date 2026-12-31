"""FastAPI backend server for OnboardBuddy AI (Multi-Tenant B2B SaaS Edition)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

from backend import auth
from backend import auth, bot_service
from backend import database as db
from backend import integrations_service, mongo_db, rag_service
from backend.agent import detect_engine, run_onboarding_agent
from backend.analytics_service import compute_company_analytics
from backend.tools import (
    HANDBOOK_DOCS,
    tool_create_access_ticket,
    tool_decide_leave,
    tool_get_manager_summary,
    tool_invite_to_github_org,
    tool_resolve_ticket,
    tool_schedule_checkin_meeting,
    tool_send_slack_message,
)

FRONTEND_DIR = PROJECT_ROOT / "frontend"


def _maybe_start_mcp_server() -> "subprocess.Popen | None":
    """Optionally auto-start the MCP HTTP server alongside the web app.

    Enabled via MCP_AUTOSTART=true in .env. The child process is terminated
    when the FastAPI lifespan shuts down.
    """
    if (os.getenv("MCP_AUTOSTART") or "").strip().lower() not in {"true", "1", "yes"}:
        return None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "backend.mcp_server"],
            cwd=str(PROJECT_ROOT),
        )
        print(f"[mcp] Auto-started MCP server (pid={proc.pid}) on MCP_HOST:MCP_PORT")
        return proc
    except Exception as exc:
        print(f"[mcp] Failed to auto-start MCP server: {exc}")
        return None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    auth.seed_default_demo_users()
    mcp_proc = _maybe_start_mcp_server()
    try:
        yield
    finally:
        if mcp_proc is not None and mcp_proc.poll() is None:
            mcp_proc.terminate()


app = FastAPI(
    title="OnboardBuddy AI",
    description="Multi-tenant B2B Onboarding Buddy Agent (MongoDB + Auth/RBAC + RAG + Encrypted Integrations + MCP)",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class RegisterCompanyRequest(BaseModel):
    company_name: str = Field(..., min_length=2, max_length=120)
    domain: str = Field(default="", max_length=120)
    admin_name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=150)
    password: str = Field(..., min_length=6, max_length=128)
    role: Literal["hr_admin", "intern"] = "hr_admin"
    intern_track: str = Field(default="backend", max_length=40)


class RegisterUserRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=150)
    password: str = Field(..., min_length=6, max_length=128)
    role: Literal["hr_admin", "manager", "intern"] = "intern"
    intern_id: int | None = None
    manager_name: str | None = None


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=4, max_length=150)
    password: str = Field(..., min_length=1, max_length=128)


class ChatRequest(BaseModel):
    intern_id: int
    message: str = Field(..., min_length=1, max_length=2000)


class CreateInternRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=4, max_length=150)
    role: str = Field(default="backend", min_length=2, max_length=40)
    manager_name: str = Field(..., min_length=2, max_length=100)
    join_date: str | None = None


class UpdateChecklistRequest(BaseModel):
    status: Literal["pending", "in_progress", "completed"]


class CreateTicketRequest(BaseModel):
    intern_id: int
    system_name: str = Field(..., min_length=2, max_length=100)
    reason: str = Field(..., min_length=3, max_length=500)
    priority: Literal["low", "medium", "high"] = "medium"


class UpdateTicketRequest(BaseModel):
    status: Literal["open", "approved", "resolved"]


class UpdateLeaveRequest(BaseModel):
    status: Literal["pending_approval", "approved", "rejected"]


class TemplateItemModel(BaseModel):
    day_range: str = Field(..., min_length=1, max_length=40)
    title: str = Field(..., min_length=2, max_length=120)
    description: str = Field(default="", max_length=400)


class SaveTemplateRequest(BaseModel):
    items: list[TemplateItemModel] = Field(..., min_length=1)


class ResolveTicketAction(BaseModel):
    ticket_id: int
    confirm: bool = False


class DecideLeaveAction(BaseModel):
    leave_id: int
    approve: bool
    confirm: bool = False


class GitHubInviteAction(BaseModel):
    github_username: str = Field(..., min_length=1, max_length=100)
    confirm: bool = False


class SlackMessageAction(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    channel: str = ""
    confirm: bool = False


class ScheduleMeetingAction(BaseModel):
    intern_id: int
    topic: str = Field(..., min_length=2, max_length=200)
    scheduled_date: str = Field(..., min_length=2, max_length=40)
    scheduled_time: str = Field(..., min_length=2, max_length=40)
    meet_link: str = Field(default="", max_length=500)
    recipient_email: str = Field(default="", max_length=150)
    confirm: bool = False


class BotSimulateRequest(BaseModel):
    platform: Literal["slack"] = "slack"
    message: str = Field(..., min_length=1, max_length=2000)
    mode: Literal["auto", "intern", "hr_admin", "manager"] = "auto"
    intern_id: int | None = None
    channel: str = ""
    send_live: bool = False


class IntegrationConfigRequest(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


def _audit(
    user: dict[str, Any],
    action: str,
    target: str = "",
    details: dict[str, Any] | None = None,
    source: str = "web",
) -> None:
    if not db.use_mongodb():
        return
    try:
        mongo_db.add_audit_log(
            company_id=user["company_id"],
            action=action,
            target=target,
            actor_email=user.get("email", "system"),
            actor_role=user.get("role", "system"),
            source=source,
            details=details,
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Health & Public Metadata
# ---------------------------------------------------------------------------


@app.get("/api/health")
def health_check():
    backend_name = db.get_active_backend()
    return {
        "status": "ok",
        "engine": detect_engine(),
        "database": backend_name,
        "auth_required": auth.is_auth_required(),
        "mongo_db": mongo_db.get_mongo_db_name() if backend_name == "mongodb" else None,
        "mongo_connected": mongo_db.ping() if backend_name == "mongodb" else None,
        "mcp_enabled": True,
    }


@app.get("/api/mcp/status")
def mcp_status(current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin"))):
    """Report MCP server configuration and whether the HTTP transport is reachable."""
    import socket

    host = (os.getenv("MCP_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(os.getenv("MCP_PORT") or "8001")
    except ValueError:
        port = 8001
    reachable = False
    try:
        with socket.create_connection((host, port), timeout=0.75):
            reachable = True
    except OSError:
        reachable = False
    return {
        "enabled": True,
        "transport_http": {"host": host, "port": port, "url": f"http://{host}:{port}/mcp"},
        "stdio": "python -m backend.mcp_server --stdio",
        "autostart": (os.getenv("MCP_AUTOSTART") or "").strip().lower() in {"true", "1", "yes"},
        "auth_required": bool((os.getenv("MCP_AUTH_TOKEN") or "").strip()),
        "company_id": (os.getenv("MCP_COMPANY_ID") or "").strip().lower() or "default",
        "allowed_interns": (os.getenv("MCP_ALLOWED_INTERNS") or "").strip() or None,
        "reachable": reachable,
    }


# ---------------------------------------------------------------------------
# Authentication & RBAC
# ---------------------------------------------------------------------------


@app.post("/api/auth/register-company", status_code=201)
def register_company(payload: RegisterCompanyRequest):
    if not db.use_mongodb():
        raise HTTPException(
            status_code=503,
            detail="Multi-company signup requires MongoDB backend (DB_BACKEND=mongodb).",
        )
    if mongo_db.get_user_by_email(payload.email):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    try:
        if payload.role == "intern":
            company = mongo_db.find_company_by_name_or_id(payload.company_name)
            if not company:
                company = mongo_db.create_company(name=payload.company_name, domain=payload.domain)
            existing_intern = mongo_db.get_intern_by_email(payload.email, company_id=company["company_id"])
            if existing_intern:
                intern = existing_intern
            else:
                intern = db.create_intern_with_checklist(
                    name=payload.admin_name,
                    email=payload.email,
                    role=payload.intern_track or "backend",
                    manager_name="HR Admin",
                    company_id=company["company_id"],
                )
            user = mongo_db.create_user(
                company_id=company["company_id"],
                name=payload.admin_name,
                email=payload.email,
                password_hash=auth.hash_password(payload.password),
                role="intern",
                intern_id=intern["id"],
                manager_name=None,
            )
        else:
            company = mongo_db.create_company(name=payload.company_name, domain=payload.domain)
            user = mongo_db.create_user(
                company_id=company["company_id"],
                name=payload.admin_name,
                email=payload.email,
                password_hash=auth.hash_password(payload.password),
                role="hr_admin",
            )
    except db.DuplicateRecordError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    token = auth.create_access_token(user)
    pub_user = auth.public_user(user)
    _audit(
        pub_user,
        "register_company" if payload.role == "hr_admin" else "register_intern",
        target=company["company_id"],
        details={"company_name": company["name"], "role": payload.role},
    )
    return {"token": token, "user": pub_user, "company": company}


@app.post("/api/auth/login")
def login(payload: LoginRequest):
    if not db.use_mongodb():
        raise HTTPException(
            status_code=503,
            detail="User login requires MongoDB backend (DB_BACKEND=mongodb).",
        )
    user = mongo_db.get_user_by_email(payload.email)
    if not user or not auth.verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    company = mongo_db.get_company(user["company_id"]) or {"company_id": user["company_id"], "name": user["company_id"]}
    token = auth.create_access_token(user)
    pub_user = auth.public_user(user)
    _audit(pub_user, "login", target=pub_user["email"])
    return {"token": token, "user": pub_user, "company": company}


@app.post("/api/auth/register-user", status_code=201)
def register_user(
    payload: RegisterUserRequest,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    if not db.use_mongodb():
        raise HTTPException(status_code=503, detail="User management requires MongoDB backend.")
    if payload.role == "intern" and payload.intern_id is not None:
        intern = db.get_intern(payload.intern_id, company_id=current_user["company_id"])
        if not intern:
            raise HTTPException(status_code=404, detail=f"Intern {payload.intern_id} not found in your company.")
    try:
        user = mongo_db.create_user(
            company_id=current_user["company_id"],
            name=payload.name,
            email=payload.email,
            password_hash=auth.hash_password(payload.password),
            role=payload.role,
            intern_id=payload.intern_id,
            manager_name=payload.manager_name,
        )
    except db.DuplicateRecordError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    pub = auth.public_user(user)
    _audit(current_user, "create_user", target=pub["email"], details={"role": pub["role"]})
    return {"user": pub}


@app.get("/api/auth/me")
def get_me(current_user: dict[str, Any] = Depends(auth.get_current_user)):
    company = None
    if db.use_mongodb():
        company = mongo_db.get_company(current_user["company_id"])
    return {
        "user": current_user,
        "company": company or {"company_id": current_user["company_id"], "name": "OnboardBuddy Demo Org"},
    }


@app.get("/api/users")
def list_company_users(current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin"))):
    if not db.use_mongodb():
        return {"users": []}
    return {"users": mongo_db.list_users(current_user["company_id"])}


# ---------------------------------------------------------------------------
# Interns, Chat, Checklists, Tickets, Summaries, Meetings, Leaves (Tenant-Scoped)
# ---------------------------------------------------------------------------


@app.get("/api/interns")
def list_interns(current_user: dict[str, Any] = Depends(auth.get_current_user)):
    cid = current_user["company_id"]
    role = current_user["role"]
    if role == "intern":
        intern_id = current_user.get("intern_id")
        if intern_id is None:
            return {"interns": []}
        intern = db.get_intern(int(intern_id), company_id=cid)
        return {"interns": [intern] if intern else []}
    if role == "manager":
        mgr = current_user.get("manager_name") or current_user.get("name")
        return {"interns": db.get_all_interns(company_id=cid, manager_name=mgr)}
    return {"interns": db.get_all_interns(company_id=cid)}


@app.post("/api/interns", status_code=201)
def create_intern(
    payload: CreateInternRequest,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin", "manager")),
):
    try:
        intern = db.create_intern_with_checklist(
            name=payload.name,
            email=payload.email,
            role=payload.role,
            manager_name=payload.manager_name,
            join_date=payload.join_date,
            company_id=current_user["company_id"],
        )
        _audit(current_user, "create_intern", target=intern["email"], details={"role": intern["role"]})
        return {"intern": intern}
    except (sqlite3.IntegrityError, db.DuplicateRecordError) as exc:
        raise HTTPException(status_code=409, detail="An intern with this email already exists.") from exc


@app.post("/api/chat")
def chat_with_agent(
    payload: ChatRequest,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    auth.assert_intern_access(current_user, payload.intern_id)
    message = payload.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    try:
        return run_onboarding_agent(
            intern_id=payload.intern_id,
            user_message=message,
            company_id=current_user["company_id"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/chat/{intern_id}")
def get_chat_history(
    intern_id: int,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    auth.assert_intern_access(current_user, intern_id)
    return {"messages": db.get_chat_history(intern_id, company_id=current_user["company_id"])}


@app.delete("/api/chat/{intern_id}")
def reset_chat_history(
    intern_id: int,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    auth.assert_intern_access(current_user, intern_id)
    db.clear_chat_history(intern_id, company_id=current_user["company_id"])
    return {"ok": True}


@app.get("/api/checklist/{intern_id}")
def get_checklist(
    intern_id: int,
    status: str = Query(default="all"),
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    auth.assert_intern_access(current_user, intern_id)
    return db.get_checklist_for_intern(
        intern_id, status_filter=status, company_id=current_user["company_id"]
    )


@app.patch("/api/checklist/{item_id}")
def update_checklist_item(
    item_id: int,
    payload: UpdateChecklistRequest,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    cid = current_user["company_id"]
    existing = db.get_checklist_item(item_id, company_id=cid)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Checklist item {item_id} not found.")
    auth.assert_intern_access(current_user, existing["intern_id"])
    updated = db.update_checklist_item_status(item_id, payload.status, company_id=cid)
    checklist = db.get_checklist_for_intern(updated["intern_id"], company_id=cid)
    return {"item": updated, "stats": checklist["stats"]}


@app.get("/api/tickets")
def list_tickets(
    intern_id: int | None = Query(default=None),
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    cid = current_user["company_id"]
    role = current_user["role"]
    if role == "intern":
        own_id = int(current_user.get("intern_id") or -1)
        if intern_id is not None and intern_id != own_id:
            raise HTTPException(status_code=403, detail="Interns can only view their own tickets.")
        return {"tickets": db.get_tickets(intern_id=own_id, company_id=cid)}
    if intern_id is not None:
        auth.assert_intern_access(current_user, intern_id)
        return {"tickets": db.get_tickets(intern_id=intern_id, company_id=cid)}
    tickets = db.get_tickets(intern_id=None, company_id=cid)
    if role == "manager":
        mgr = current_user.get("manager_name") or current_user.get("name")
        allowed_ids = {i["id"] for i in db.get_all_interns(company_id=cid, manager_name=mgr)}
        tickets = [t for t in tickets if t["intern_id"] in allowed_ids]
    return {"tickets": tickets}


@app.post("/api/tickets", status_code=201)
def create_ticket(
    payload: CreateTicketRequest,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    auth.assert_intern_access(current_user, payload.intern_id)
    res = tool_create_access_ticket(
        intern_id=payload.intern_id,
        system_name=payload.system_name,
        reason=payload.reason,
        priority=payload.priority,
        company_id=current_user["company_id"],
    )
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "Intern not found."))
    return {
        "ticket": res["ticket"],
        "created_new": res["created_new"],
        "slack_notification": res.get("slack_notification"),
        "teams_notification": res.get("teams_notification"),
        "email_notification": res.get("email_notification"),
    }


@app.patch("/api/tickets/{ticket_id}")
def update_ticket(
    ticket_id: int,
    payload: UpdateTicketRequest,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin", "manager")),
):
    cid = current_user["company_id"]
    existing = db.get_ticket(ticket_id, company_id=cid)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found.")
    auth.assert_intern_access(current_user, existing["intern_id"])
    updated = db.update_ticket_status(ticket_id, payload.status, company_id=cid)
    _audit(current_user, "update_ticket_status", target=updated["ticket_code"], details={"status": payload.status})
    return {"ticket": updated}


@app.get("/api/summary/{intern_id}")
def get_manager_summary(
    intern_id: int,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    auth.assert_intern_access(current_user, intern_id)
    summary = tool_get_manager_summary(intern_id, company_id=current_user["company_id"])
    if not summary.get("ok"):
        raise HTTPException(status_code=404, detail=summary.get("error", "Intern not found."))
    return summary


@app.get("/api/meetings")
def list_all_meetings(current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin", "manager"))):
    cid = current_user["company_id"]
    role = current_user["role"]
    mgr = (current_user.get("manager_name") or current_user.get("name")) if role == "manager" else None
    interns = db.get_all_interns(company_id=cid, manager_name=mgr)
    intern_map = {i["id"]: i for i in interns}
    meetings = db.get_meetings(intern_id=None, company_id=cid)
    enriched = []
    for m in meetings:
        if m["intern_id"] not in intern_map:
            continue
        intern = intern_map[m["intern_id"]]
        enriched.append(
            {
                **m,
                "intern_name": intern["name"],
                "intern_email": intern["email"],
            }
        )
    return {"meetings": enriched}


@app.get("/api/meetings/{intern_id}")
def list_meetings(
    intern_id: int,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    auth.assert_intern_access(current_user, intern_id)
    return {"meetings": db.get_meetings(intern_id, company_id=current_user["company_id"])}


@app.get("/api/leaves/{intern_id}")
def list_leaves(
    intern_id: int,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    auth.assert_intern_access(current_user, intern_id)
    return {"leaves": db.get_leaves(intern_id, company_id=current_user["company_id"])}


@app.patch("/api/leaves/{leave_id}")
def update_leave(
    leave_id: int,
    payload: UpdateLeaveRequest,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin", "manager")),
):
    cid = current_user["company_id"]
    existing = db.get_leave(leave_id, company_id=cid)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Leave request {leave_id} not found.")
    auth.assert_intern_access(current_user, existing["intern_id"])
    updated = db.update_leave_status(leave_id, payload.status, company_id=cid)
    _audit(current_user, "update_leave_status", target=updated["leave_code"], details={"status": payload.status})
    return {"leave": updated}


# ---------------------------------------------------------------------------
# Custom Company Handbook Upload (RAG) & Role Checklist Templates
# ---------------------------------------------------------------------------


@app.get("/api/handbook")
def list_handbook(current_user: dict[str, Any] = Depends(auth.get_current_user)):
    custom_docs = mongo_db.list_handbook_docs(current_user["company_id"]) if db.use_mongodb() else []
    return {"documents": custom_docs, "defaults_available": len(HANDBOOK_DOCS), "defaults": HANDBOOK_DOCS}


@app.post("/api/handbook/upload", status_code=201)
async def upload_handbook(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    raw_bytes = await file.read()
    try:
        saved = rag_service.ingest_handbook_file(
            company_id=current_user["company_id"],
            filename=file.filename or "handbook.txt",
            data=raw_bytes,
            title=title,
            uploaded_by=current_user.get("email", ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    _audit(
        current_user,
        "upload_handbook",
        target=saved["title"],
        details={"filename": saved["filename"], "chunks": saved["chunks_count"]},
    )
    return {"document": saved}


@app.delete("/api/handbook/{doc_id}")
def delete_handbook(
    doc_id: str,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    if not db.use_mongodb():
        raise HTTPException(status_code=503, detail="Handbook management requires MongoDB backend.")
    deleted = mongo_db.delete_handbook_doc(current_user["company_id"], doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
    _audit(current_user, "delete_handbook", target=doc_id)
    return {"ok": True, "doc_id": doc_id}


@app.get("/api/templates")
def get_templates(current_user: dict[str, Any] = Depends(auth.get_current_user)):
    if db.use_mongodb():
        return {"templates": mongo_db.get_checklist_templates(current_user["company_id"])}
    return {"templates": db.ROLE_CHECKLIST_TEMPLATES}


@app.put("/api/templates/{role}")
def update_template(
    role: str,
    payload: SaveTemplateRequest,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    if not db.use_mongodb():
        raise HTTPException(status_code=503, detail="Template customization requires MongoDB backend.")
    try:
        saved = mongo_db.save_checklist_template(
            role=role,
            items=[item.model_dump() for item in payload.items],
            company_id=current_user["company_id"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(current_user, "update_template", target=saved["role"], details={"items_count": len(saved["items"])})
    return {"template": saved}


# ---------------------------------------------------------------------------
# Per-Company Encrypted Integrations
# ---------------------------------------------------------------------------


@app.get("/api/integrations")
def list_integrations(current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin"))):
    return {"integrations": integrations_service.list_company_integrations(current_user["company_id"])}


@app.put("/api/integrations/{provider}")
def update_integration(
    provider: str,
    payload: IntegrationConfigRequest,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    try:
        saved = integrations_service.save_provider_config(
            company_id=current_user["company_id"],
            provider=provider,
            payload=payload.config,
            updated_by=current_user.get("email", ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    _audit(current_user, "update_integration", target=saved["provider"], details={"connected": saved["connected"]})
    return {"integration": saved}


@app.delete("/api/integrations/{provider}")
def disconnect_integration(
    provider: str,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    if not db.use_mongodb():
        raise HTTPException(status_code=503, detail="Integrations management requires MongoDB backend.")
    mongo_db.delete_integration(current_user["company_id"], provider)
    _audit(current_user, "disconnect_integration", target=provider)
    return {"ok": True, "provider": provider}


# ---------------------------------------------------------------------------
# HR Analytics, Audit Logs, Preview->Confirm Actions & Bot Webhook Adapters
# ---------------------------------------------------------------------------


@app.get("/api/analytics")
def get_analytics(current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin", "manager"))):
    mgr = None
    if current_user["role"] == "manager":
        mgr = current_user.get("manager_name") or current_user.get("name")
    return compute_company_analytics(current_user["company_id"], manager_name=mgr)


@app.get("/api/audit-logs")
def get_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    if not db.use_mongodb():
        return {"logs": []}
    return {"logs": mongo_db.list_audit_logs(current_user["company_id"], limit=limit)}


@app.post("/api/hr/actions/resolve-ticket")
def hr_resolve_ticket(
    payload: ResolveTicketAction,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin", "manager")),
):
    return tool_resolve_ticket(
        ticket_id=payload.ticket_id,
        confirm=payload.confirm,
        company_id=current_user["company_id"],
        actor_email=current_user.get("email", "hr"),
        actor_role=current_user.get("role", "hr_admin"),
        source="web_hr",
    )


@app.post("/api/hr/actions/decide-leave")
def hr_decide_leave(
    payload: DecideLeaveAction,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin", "manager")),
):
    return tool_decide_leave(
        leave_id=payload.leave_id,
        approve=payload.approve,
        confirm=payload.confirm,
        company_id=current_user["company_id"],
        actor_email=current_user.get("email", "hr"),
        actor_role=current_user.get("role", "hr_admin"),
        source="web_hr",
    )


@app.post("/api/hr/actions/github-invite")
def hr_github_invite(
    payload: GitHubInviteAction,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    return tool_invite_to_github_org(
        github_username=payload.github_username,
        confirm=payload.confirm,
        company_id=current_user["company_id"],
        actor_email=current_user.get("email", "hr"),
        actor_role=current_user.get("role", "hr_admin"),
        source="web_hr",
    )


@app.post("/api/hr/actions/slack-message")
def hr_slack_message(
    payload: SlackMessageAction,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin")),
):
    return tool_send_slack_message(
        text=payload.text,
        channel=payload.channel,
        confirm=payload.confirm,
        company_id=current_user["company_id"],
        actor_email=current_user.get("email", "hr"),
        actor_role=current_user.get("role", "hr_admin"),
        source="web_hr",
    )


@app.post("/api/hr/actions/schedule-meeting")
def hr_schedule_meeting(
    payload: ScheduleMeetingAction,
    current_user: dict[str, Any] = Depends(auth.require_roles("hr_admin", "manager")),
):
    auth.assert_intern_access(current_user, payload.intern_id)
    return tool_schedule_checkin_meeting(
        intern_id=payload.intern_id,
        topic=payload.topic,
        scheduled_date=payload.scheduled_date,
        scheduled_time=payload.scheduled_time,
        meet_link=payload.meet_link,
        recipient_email=payload.recipient_email,
        confirm=payload.confirm,
        require_meet_link=True,
        company_id=current_user["company_id"],
        actor_email=current_user.get("email", "hr"),
        actor_role=current_user.get("role", "hr_admin"),
        source="web_hr",
    )


@app.post("/api/bot/slack/events")
async def slack_events_adapter(request: Request):
    """Slack Events API endpoint: verifies challenge/signature, routes Intern or HR messages, and optionally replies to Slack."""
    raw_body = await request.body()
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc

    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}

    company_id = str(payload.get("company_id") or os.getenv("DEFAULT_COMPANY_ID") or "default").strip()
    if not bot_service.verify_slack_signature(
        raw_body,
        request.headers.get("X-Slack-Request-Timestamp"),
        request.headers.get("X-Slack-Signature"),
        company_id=company_id,
    ):
        raise HTTPException(status_code=401, detail="Invalid Slack request signature.")

    event = payload.get("event") or {}
    if event.get("bot_id") or event.get("subtype") == "bot_message":
        return {"ok": True, "ignored": "bot_message"}

    text = str(event.get("text") or payload.get("text") or "").strip()
    if not text:
        return {"ok": True, "ignored": "empty_text"}

    result = bot_service.handle_bot_message(
        platform="slack",
        text=text,
        company_id=company_id,
        role=payload.get("role"),
        user_email=payload.get("user_email") or event.get("user_email"),
        intern_id=payload.get("intern_id"),
        reply_channel=event.get("channel") or payload.get("channel"),
        send_live=bool(payload.get("send_live", bool(event.get("channel")))),
    )
    return {
        "ok": result.get("ok", True),
        "mode": result.get("mode"),
        "reply": result.get("reply", ""),
        "blocks": result.get("slack_blocks", []),
        "confirm_command": result.get("confirm_command"),
        "delivery": result.get("delivery"),
    }


@app.post("/api/bot/slack/commands")
def slack_slash_command(
    text: str = Form(default="help"),
    user_name: str = Form(default=""),
    channel_name: str = Form(default=""),
    company_id: str = Form(default="default"),
    role: str = Form(default=""),
):
    """Slack Slash Command (/onboardbuddy) form-encoded endpoint for Interns & HR."""
    result = bot_service.handle_bot_message(
        platform="slack",
        text=text,
        company_id=company_id or "default",
        role=role or None,
    )
    return {
        "response_type": "in_channel" if result.get("mode") == "hr" else "ephemeral",
        "text": result.get("reply", ""),
        "blocks": result.get("slack_blocks", []),
    }


@app.post("/api/bot/simulate")
def simulate_bot_chat(
    payload: BotSimulateRequest,
    current_user: dict[str, Any] = Depends(auth.get_current_user),
):
    """Authenticated live Slack bot workspace endpoint (enforces strict RBAC)."""
    user_role = current_user.get("role", "intern")
    if payload.mode in {"hr_admin", "manager"} and user_role not in {"hr_admin", "manager"}:
        raise HTTPException(
            status_code=403,
            detail="Only HR Admin or Manager can use HR Bot commands.",
        )

    effective_role = user_role if payload.mode == "auto" else payload.mode
    if user_role == "intern":
        effective_role = "intern"
        target_intern_id = current_user.get("intern_id")
    else:
        target_intern_id = payload.intern_id

    if effective_role == "intern" and target_intern_id is not None:
        auth.assert_intern_access(current_user, int(target_intern_id))

    return bot_service.handle_bot_message(
        platform=payload.platform,
        text=payload.message,
        company_id=current_user["company_id"],
        role=effective_role,
        user_email=current_user.get("email"),
        intern_id=target_intern_id,
        manager_name=current_user.get("manager_name") or current_user.get("name"),
        reply_channel=payload.channel or None,
        send_live=payload.send_live and user_role in {"hr_admin", "manager"},
    )


# ---------------------------------------------------------------------------
# Static Frontend Pages
# ---------------------------------------------------------------------------


def _serve_page(filename: str) -> FileResponse:
    page_file = FRONTEND_DIR / filename
    if not page_file.exists():
        raise HTTPException(status_code=404, detail=f"Frontend {filename} not found.")
    return FileResponse(str(page_file))


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def serve_chat_page():
    return _serve_page("index.html")


@app.get("/login")
def serve_login_page():
    return _serve_page("login.html")


@app.get("/hr")
def serve_hr_page():
    return _serve_page("hr.html")


@app.get("/knowledge")
def serve_knowledge_page():
    return _serve_page("knowledge.html")


@app.get("/integrations")
def serve_integrations_page():
    return _serve_page("integrations.html")


@app.get("/bots")
def serve_bots_page():
    return _serve_page("bots.html")


@app.get("/checklist")
def serve_checklist_page():
    return _serve_page("checklist.html")


@app.get("/tickets")
def serve_tickets_page():
    return _serve_page("tickets.html")


@app.get("/summary")
def serve_summary_page():
    return _serve_page("summary.html")


@app.get("/interns")
def serve_interns_page():
    return _serve_page("interns.html")
