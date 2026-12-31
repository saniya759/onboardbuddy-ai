"""MCP (Model Context Protocol) server exposing OnboardBuddy AI tools, resources, and prompts."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, TypeVar

from dotenv import load_dotenv
from mcp.server import MCPServer

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / ".env")

from backend import database as db
from backend import tools
from backend.constants import DEFAULT_COMPANY_ID

# Always log to stderr so stdout remains clean for JSON-RPC messages in --stdio mode.
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    force=True,
)
logger = logging.getLogger("onboardbuddy.mcp")

F = TypeVar("F", bound=Callable[..., Any])


def _mcp_company_id() -> str:
    """Company scope for this MCP server instance (one tenant per server)."""
    return (os.getenv("MCP_COMPANY_ID") or "").strip().lower() or DEFAULT_COMPANY_ID


def _safe_error(exc: Exception) -> str:
    """Sanitize exception text before returning it to MCP clients (mask secrets)."""
    msg = re.sub(r"(key|token|secret|password|api_key)=[^&\s'\"]+", r"\1=***", str(exc))
    return msg[:500]


def _invoke(fn: F, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """Call a tool/db function and convert any exception into a clean MCP error result."""
    try:
        result = fn(*args, **kwargs)
        if isinstance(result, dict):
            return result
        return {"ok": True, "result": result}
    except Exception as exc:  # noqa: BLE001 - MCP boundary must never crash the session
        logger.exception("MCP tool invocation failed: %s", fn)
        return {"ok": False, "error": f"{type(exc).__name__}: {_safe_error(exc)}"}


def _parse_allowed_interns() -> set[int] | None:
    raw = (os.getenv("MCP_ALLOWED_INTERNS") or "").strip()
    if not raw:
        return None
    allowed: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned.isdigit():
            allowed.add(int(cleaned))
    return allowed


def _check_allowed_intern(intern_id: int) -> dict[str, Any] | None:
    allowed = _parse_allowed_interns()
    if allowed is not None and intern_id not in allowed:
        return {
            "ok": False,
            "error": f"Access denied: intern_id={intern_id} is not permitted by MCP_ALLOWED_INTERNS.",
        }
    return None


def _audit_log(tool_name: str, **args: Any) -> None:
    """Write a non-sensitive audit line to stderr for every MCP tool invocation."""
    safe_args: dict[str, Any] = {}
    for key, val in args.items():
        if any(s in key.lower() for s in ("token", "secret", "password", "key")):
            safe_args[key] = "***"
        elif isinstance(val, str) and len(val) > 80:
            safe_args[key] = f"{val[:77]}..."
        else:
            safe_args[key] = val
    logger.info("AUDIT tool=%s args=%s", tool_name, json.dumps(safe_args, default=str))
    if db.use_mongodb():
        try:
            from backend import mongo_db

            mongo_db.add_audit_log(
                company_id=_mcp_company_id(),
                action=f"mcp:{tool_name}",
                target=str(safe_args.get("ticket_id") or safe_args.get("leave_id") or safe_args.get("intern_id") or ""),
                actor_email="mcp-client",
                actor_role="hr_admin",
                source="mcp",
                details=safe_args,
            )
        except Exception:
            pass


mcp = MCPServer(
    name="OnboardBuddy",
    instructions=(
        "OnboardBuddy AI helps interns and HR manage onboarding checklists, company handbook "
        "policies, IT access tickets, 1-on-1 check-in meetings, leave requests, and manager summaries."
    ),
)


# ---------------------------------------------------------------------------
# Tools (thin wrappers around backend/tools.py)
# ---------------------------------------------------------------------------


@mcp.tool()
def get_onboarding_checklist(intern_id: int, status_filter: str = "all") -> dict[str, Any]:
    """Fetch the role-based Day-1 to Week-2 onboarding checklist and progress for an intern."""
    _audit_log("get_onboarding_checklist", intern_id=intern_id, status_filter=status_filter)
    if denied := _check_allowed_intern(intern_id):
        return denied
    return _invoke(
        tools.tool_get_onboarding_checklist,
        intern_id=intern_id,
        status_filter=status_filter,
        company_id=_mcp_company_id(),
    )


@mcp.tool()
def answer_company_faq(query: str) -> dict[str, Any]:
    """Search the official company handbook for timings, WFH, leaves, stipend, VPN, or Git rules."""
    _audit_log("answer_company_faq", query=query)
    return _invoke(tools.tool_answer_company_faq, query=query, company_id=_mcp_company_id())


@mcp.tool()
def create_access_ticket(
    intern_id: int,
    system_name: str,
    reason: str,
    priority: str = "medium",
) -> dict[str, Any]:
    """Create an IT access request ticket (with duplicate protection and email/Slack/Teams alerts)."""
    _audit_log(
        "create_access_ticket",
        intern_id=intern_id,
        system_name=system_name,
        priority=priority,
    )
    if denied := _check_allowed_intern(intern_id):
        return denied
    return _invoke(
        tools.tool_create_access_ticket,
        intern_id=intern_id,
        system_name=system_name,
        reason=reason,
        priority=priority,
        company_id=_mcp_company_id(),
    )


@mcp.tool()
def update_onboarding_progress(
    intern_id: int,
    task_identifier: str,
    status: str = "completed",
) -> dict[str, Any]:
    """Update an intern's checklist item status ('pending', 'in_progress', or 'completed')."""
    _audit_log(
        "update_onboarding_progress",
        intern_id=intern_id,
        task_identifier=task_identifier,
        status=status,
    )
    if denied := _check_allowed_intern(intern_id):
        return denied
    return _invoke(
        tools.tool_update_onboarding_progress,
        intern_id=intern_id,
        task_identifier=task_identifier,
        status=status,
        company_id=_mcp_company_id(),
    )


@mcp.tool()
def schedule_checkin_meeting(
    intern_id: int,
    topic: str,
    scheduled_date: str,
    scheduled_time: str,
    meet_link: str = "",
    recipient_email: str = "",
) -> dict[str, Any]:
    """HR-only: Schedule a 1-on-1 Microsoft Teams check-in meeting and email the Teams link directly (no .ics)."""
    _audit_log(
        "schedule_checkin_meeting",
        intern_id=intern_id,
        topic=topic,
        scheduled_date=scheduled_date,
        scheduled_time=scheduled_time,
    )
    if denied := _check_allowed_intern(intern_id):
        return denied
    return _invoke(
        tools.tool_schedule_checkin_meeting,
        intern_id=intern_id,
        topic=topic,
        scheduled_date=scheduled_date,
        scheduled_time=scheduled_time,
        meet_link=meet_link,
        recipient_email=recipient_email,
        company_id=_mcp_company_id(),
        source="mcp",
    )


@mcp.tool()
def apply_intern_leave(
    intern_id: int,
    leave_date: str,
    leave_type: str,
    reason: str,
) -> dict[str, Any]:
    """Submit a casual, sick, or exam leave request for an intern and notify the manager."""
    _audit_log(
        "apply_intern_leave",
        intern_id=intern_id,
        leave_date=leave_date,
        leave_type=leave_type,
    )
    if denied := _check_allowed_intern(intern_id):
        return denied
    return _invoke(
        tools.tool_apply_intern_leave,
        intern_id=intern_id,
        leave_date=leave_date,
        leave_type=leave_type,
        reason=reason,
        company_id=_mcp_company_id(),
    )


@mcp.tool()
def get_manager_summary(intern_id: int) -> dict[str, Any]:
    """Generate a structured onboarding progress summary and open IT blockers for the manager."""
    _audit_log("get_manager_summary", intern_id=intern_id)
    if denied := _check_allowed_intern(intern_id):
        return denied
    return _invoke(
        tools.tool_get_manager_summary,
        intern_id=intern_id,
        company_id=_mcp_company_id(),
    )


@mcp.tool()
def list_interns_overview() -> dict[str, Any]:
    """List all onboarded interns with checklist progress, open tickets, and pending leaves."""
    _audit_log("list_interns_overview")
    res = _invoke(tools.tool_list_interns_overview, company_id=_mcp_company_id())
    allowed = _parse_allowed_interns()
    if allowed is not None and res.get("ok"):
        res["interns"] = [i for i in res.get("interns", []) if i["id"] in allowed]
        res["count"] = len(res["interns"])
    return res


@mcp.tool()
def get_pending_tickets() -> dict[str, Any]:
    """List all unresolved IT access tickets across all interns."""
    _audit_log("get_pending_tickets")
    res = _invoke(tools.tool_get_pending_tickets, company_id=_mcp_company_id())
    allowed = _parse_allowed_interns()
    if allowed is not None and res.get("ok"):
        res["tickets"] = [t for t in res.get("tickets", []) if t["intern_id"] in allowed]
        res["count"] = len(res["tickets"])
    return res


@mcp.tool()
def get_pending_leaves() -> dict[str, Any]:
    """List all leave requests currently awaiting HR/manager approval."""
    _audit_log("get_pending_leaves")
    res = _invoke(tools.tool_get_pending_leaves, company_id=_mcp_company_id())
    allowed = _parse_allowed_interns()
    if allowed is not None and res.get("ok"):
        res["leaves"] = [l for l in res.get("leaves", []) if l["intern_id"] in allowed]
        res["count"] = len(res["leaves"])
    return res


def _find_by_code(items: list[dict[str, Any]], ref: Any, code_field: str) -> dict[str, Any] | None:
    """Find a record by its human code (e.g. 'LVE-107', 'TKT-042'), case-insensitive."""
    code = str(ref or "").strip().upper()
    if not code:
        return None
    for item in items:
        if str(item.get(code_field) or "").strip().upper() == code:
            return item
    return None


def _resolve_leave(ref: Any) -> dict[str, Any] | None:
    """Resolve a leave reference — accepts numeric id (7) or leave_code ('LVE-107')."""
    cid = _mcp_company_id()
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        leave = _invoke(db.get_leave, leave_id=int(ref), company_id=cid)
        if isinstance(leave, dict) and leave.get("id"):
            return leave
    leaves = _invoke(db.get_leaves, intern_id=None, company_id=cid)
    items = leaves.get("result") if isinstance(leaves, dict) and "result" in leaves else leaves
    return _find_by_code(items if isinstance(items, list) else [], ref, "leave_code")


def _resolve_ticket(ref: Any) -> dict[str, Any] | None:
    """Resolve a ticket reference — accepts numeric id (3) or ticket_code ('TKT-042')."""
    cid = _mcp_company_id()
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        ticket = _invoke(db.get_ticket, ticket_id=int(ref), company_id=cid)
        if isinstance(ticket, dict) and ticket.get("id"):
            return ticket
    tickets = _invoke(db.get_tickets, intern_id=None, company_id=cid)
    items = tickets.get("result") if isinstance(tickets, dict) and "result" in tickets else tickets
    return _find_by_code(items if isinstance(items, list) else [], ref, "ticket_code")


@mcp.tool()
def resolve_ticket(ticket_id: "int | str", confirm: bool = False) -> dict[str, Any]:
    """Mark an IT access ticket as resolved. Accepts ticket id (3) or code ('TKT-042'). confirm=False returns preview; confirm=True executes."""
    _audit_log("resolve_ticket", ticket_id=ticket_id, confirm=confirm)
    ticket = _resolve_ticket(ticket_id)
    if not ticket:
        return {"ok": False, "error": f"Ticket '{ticket_id}' not found (tried id and ticket_code)."}
    if denied := _check_allowed_intern(ticket["intern_id"]):
        return denied
    return _invoke(
        tools.tool_resolve_ticket,
        ticket_id=int(ticket["id"]),
        confirm=confirm,
        company_id=_mcp_company_id(),
        source="mcp",
    )


@mcp.tool()
def decide_leave(leave_id: "int | str", approve: bool, confirm: bool = False) -> dict[str, Any]:
    """Approve/reject a leave request. Accepts leave id (7) or code ('LVE-107'). confirm=False returns preview; confirm=True executes."""
    _audit_log("decide_leave", leave_id=leave_id, approve=approve, confirm=confirm)
    leave = _resolve_leave(leave_id)
    if not leave:
        return {"ok": False, "error": f"Leave request '{leave_id}' not found (tried id and leave_code)."}
    if denied := _check_allowed_intern(leave["intern_id"]):
        return denied
    return _invoke(
        tools.tool_decide_leave,
        leave_id=int(leave["id"]),
        approve=approve,
        confirm=confirm,
        company_id=_mcp_company_id(),
        source="mcp",
    )


@mcp.tool()
def send_slack_message(text: str, channel: str = "", confirm: bool = False) -> dict[str, Any]:
    """Post a message to Slack (confirm=False returns preview; confirm=True sends)."""
    _audit_log("send_slack_message", channel=channel or "(default)", confirm=confirm, text_len=len(text or ""))
    return _invoke(
        tools.tool_send_slack_message,
        text=text,
        channel=channel,
        confirm=confirm,
        company_id=_mcp_company_id(),
        source="mcp",
    )


@mcp.tool()
def send_teams_message(text: str, title: str = "OnboardBuddy AI", confirm: bool = False) -> dict[str, Any]:
    """Post a notification card to Microsoft Teams (confirm=False returns preview; confirm=True sends)."""
    _audit_log("send_teams_message", title=title, confirm=confirm, text_len=len(text or ""))
    return _invoke(
        tools.tool_send_teams_message,
        text=text,
        title=title,
        confirm=confirm,
        company_id=_mcp_company_id(),
        source="mcp",
    )


@mcp.tool()
def invite_to_github_org(github_username: str, confirm: bool = False) -> dict[str, Any]:
    """Invite a GitHub user to GITHUB_ORG (confirm=False returns preview; confirm=True sends invite)."""
    _audit_log("invite_to_github_org", github_username=github_username, confirm=confirm)
    return _invoke(
        tools.tool_invite_to_github_org,
        github_username=github_username,
        confirm=confirm,
        company_id=_mcp_company_id(),
        source="mcp",
    )


@mcp.tool()
def create_github_issue(repo: str, title: str, body: str = "", confirm: bool = False) -> dict[str, Any]:
    """Create a GitHub issue (confirm=False returns preview; confirm=True creates issue)."""
    _audit_log("create_github_issue", repo=repo, title=title, confirm=confirm)
    return _invoke(
        tools.tool_create_github_issue,
        repo=repo,
        title=title,
        body=body,
        confirm=confirm,
        company_id=_mcp_company_id(),
        source="mcp",
    )


@mcp.tool()
def get_connected_integrations() -> dict[str, Any]:
    """Return masked connection status for GitHub, Slack, Gmail Email, Google Calendar, and Teams."""
    _audit_log("get_connected_integrations")
    return _invoke(tools.tool_get_connected_integrations, company_id=_mcp_company_id())


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------


@mcp.resource(
    "handbook://docs",
    name="company_handbook",
    description="Official OnboardBuddy AI company handbook policies and escalation contacts.",
    mime_type="application/json",
)
def handbook_docs_resource() -> str:
    """Expose uploaded MongoDB handbook docs (if any) or default HANDBOOK_DOCS."""
    cid = _mcp_company_id()
    if db.use_mongodb():
        try:
            from backend import mongo_db

            docs = _invoke(mongo_db.list_handbook_docs, cid)
            if isinstance(docs, list) and docs:
                return json.dumps(
                    {"source": "mongodb_custom_handbook", "documents": docs, "defaults": tools.HANDBOOK_DOCS},
                    indent=2,
                )
        except Exception:
            pass
    return json.dumps(tools.HANDBOOK_DOCS, indent=2)


@mcp.resource(
    "checklist://{intern_id}",
    name="intern_checklist",
    description="Live Day-1 to Week-2 onboarding checklist and progress stats for an intern.",
    mime_type="application/json",
)
def intern_checklist_resource(intern_id: str) -> str:
    """Expose an intern's live onboarding checklist."""
    try:
        parsed_id = int(str(intern_id).strip())
    except ValueError:
        return json.dumps(
            {"ok": False, "error": f"Invalid intern_id '{intern_id}'; expected an integer."},
            indent=2,
        )
    if denied := _check_allowed_intern(parsed_id):
        return json.dumps(denied, indent=2)
    return json.dumps(
        _invoke(
            tools.tool_get_onboarding_checklist,
            intern_id=parsed_id,
            company_id=_mcp_company_id(),
        ),
        indent=2,
    )


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------


@mcp.prompt()
def day1_plan(role: str = "backend") -> str:
    """Generate a structured Day-1 onboarding plan tailored to the intern's role."""
    normalized = role.strip().lower() or "backend"
    return (
        f"Create a clear, step-by-step Day-1 onboarding plan for a new {normalized} intern.\n"
        f"1. Read `handbook://docs` (or call `answer_company_faq`) to include office timings, 2FA/VPN rules, "
        f"and HR/IT contacts.\n"
        f"2. If an intern_id is available, call `get_onboarding_checklist` to highlight their actual Day 1 tasks.\n"
        f"3. Identify any missing tool access and offer to raise IT tickets via `create_access_ticket`."
    )


@mcp.prompt()
def weekly_manager_report(intern_id: str) -> str:
    """Draft a weekly onboarding progress update for an intern's reporting manager."""
    return (
        f"Generate a concise weekly onboarding status report for intern_id={intern_id}.\n"
        f"1. Call `get_manager_summary` with intern_id={intern_id}.\n"
        f"2. Call `get_onboarding_checklist` with intern_id={intern_id} if task-level breakdown is needed.\n"
        f"3. Summarize readiness status, completed milestones, remaining tasks, and any open IT ticket blockers."
    )


@mcp.prompt()
def access_request_helper(system: str) -> str:
    """Guide raising a clear, duplicate-free IT access ticket for a specific tool or system."""
    return (
        f"Help the user request onboarding access to `{system}`.\n"
        f"1. Check `answer_company_faq` for any security or VPN prerequisites related to `{system}`.\n"
        f"2. Confirm the `intern_id`, business reason, and priority (`low`, `medium`, or `high`).\n"
        f"3. Call `create_access_ticket` and report the resulting ticket code (`TKT-...`)."
    )


# ---------------------------------------------------------------------------
# HTTP transport with optional Bearer-token authentication
# ---------------------------------------------------------------------------


def _bearer_token() -> str:
    return (os.getenv("MCP_AUTH_TOKEN") or "").strip()


class _BearerAuthMiddleware:
    """Minimal ASGI middleware: require `Authorization: Bearer <MCP_AUTH_TOKEN>` on HTTP requests.

    When MCP_AUTH_TOKEN is unset the middleware is not installed (localhost trust);
    bind to 127.0.0.1 in that case. When set, every request must carry the token.
    """

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = token.encode("utf-8")

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        authorized = False
        for name, value in scope.get("headers") or []:
            if name.lower() == b"authorization" and value == b"Bearer " + self.token:
                authorized = True
                break

        if not authorized:
            body = json.dumps(
                {"ok": False, "error": "Unauthorized: provide 'Authorization: Bearer <MCP_AUTH_TOKEN>'."}
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"www-authenticate", b'Bearer realm="onboardbuddy-mcp"'),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


def _run_http_server(host: str, port: int) -> None:
    import uvicorn

    starlette_app = mcp.streamable_http_app(host=host)
    token = _bearer_token()
    if token:
        logger.info("MCP HTTP auth enabled (Bearer token required).")
        starlette_app = _BearerAuthMiddleware(starlette_app, token)  # type: ignore[assignment]
    else:
        logger.warning(
            "MCP_AUTH_TOKEN is not set; HTTP transport is unauthenticated. "
            "Keep MCP_HOST=127.0.0.1 or set MCP_AUTH_TOKEN."
        )
    uvicorn.run(starlette_app, host=host, port=port, log_level="warning")


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the OnboardBuddy AI MCP server.")
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="Run over stdio transport (for Claude Desktop and local MCP clients).",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("MCP_HOST", "127.0.0.1"),
        help="Host to bind in Streamable HTTP mode (default: MCP_HOST or 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("MCP_PORT", "8001")),
        help="Port to bind in Streamable HTTP mode (default: MCP_PORT or 8001).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    db.init_db()

    if args.stdio:
        logger.info("Starting OnboardBuddy MCP server (transport=stdio)")
        mcp.run(transport="stdio")
    else:
        logger.info(
            "Starting OnboardBuddy MCP server (transport=streamable-http, host=%s, port=%s)",
            args.host,
            args.port,
        )
        _run_http_server(args.host, args.port)


if __name__ == "__main__":
    main()
