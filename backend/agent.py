"""ReAct Tool-Calling Agent Engine for OnboardBuddy AI."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
from openai import OpenAI

from backend import database as db
from backend.tools import INTERN_TOOL_SCHEMAS, execute_tool

MAX_AGENT_STEPS = 6

KNOWN_SYSTEMS = [
    ("GitHub", ["github", "git repo", "repository"]),
    ("Jira", ["jira"]),
    ("Figma", ["figma"]),
    ("AWS Staging", ["aws", "cloud"]),
    ("WireGuard VPN", ["vpn"]),
    ("Slack", ["slack"]),
    ("Analytics Warehouse", ["warehouse", "database", "analytics db", "sql"]),
    ("Company Email", ["email", "gmail", "outlook"]),
]


def detect_engine() -> str:
    mode = os.getenv("AGENT_MODE", "auto").strip().lower()
    has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
    has_openai = bool(os.getenv("OPENAI_API_KEY", "").strip())

    if mode == "local":
        return "local_demo"
    if mode == "gemini" and has_gemini:
        return "gemini"
    if mode == "openai" and has_openai:
        return "openai"
    if has_gemini:
        return "gemini"
    if has_openai:
        return "openai"
    return "local_demo"


def _build_system_prompt(intern: dict[str, Any]) -> str:
    return (
        f"You are OnboardBuddy AI, a friendly and reliable onboarding assistant for new interns and employees.\n"
        f"Current Intern Profile:\n"
        f"- intern_id: {intern['id']}\n"
        f"- name: {intern['name']}\n"
        f"- role: {intern['role']}\n"
        f"- reporting_manager: {intern['manager_name']}\n"
        f"- join_date: {intern['join_date']}\n\n"
        f"Operating Rules:\n"
        f"1. ALWAYS use your tools instead of guessing checklist items, ticket numbers, or company policies.\n"
        f"2. If the user asks what they need to do, call `get_onboarding_checklist` with intern_id={intern['id']}.\n"
        f"3. If the user asks about company policies, timings, WFH, leaves, stipend, VPN, or Git rules, call `answer_company_faq`.\n"
        f"4. If the user says they don't have access to a tool/system (e.g., GitHub, Jira, Figma, VPN, AWS), call `create_access_ticket`.\n"
        f"5. If the user says they completed or started a task, call `update_onboarding_progress`.\n"
        f"6. If the user asks for a progress report or manager update, call `get_manager_summary`.\n"
        f"7. Interns CANNOT organize or schedule 1-on-1 meetings themselves. Only HR schedules 1-on-1 Microsoft Teams meetings and emails the join link directly to the intern. If the user asks to book/schedule a meeting, politely explain that HR schedules 1-on-1 meetings and will send the Microsoft Teams link directly to their email.\n"
        f"8. If the user wants to apply for casual, sick, or exam leave, call `apply_intern_leave`.\n"
        f"9. If the user explicitly asks to send a Slack message (`send_slack_message`), invite someone to GitHub (`invite_to_github_org`), create a GitHub issue (`create_github_issue`), or check connected tools (`get_connected_integrations`), call those integration tools (with `confirm=true` only when the user explicitly asked to perform the action).\n"
        f"10. ALWAYS reply strictly in clear, professional English (never use Hinglish or Hindi, even if the user writes in Hinglish). Keep answers concise and actionable, and cite exact ticket, meeting, leave codes, or integration results returned by the tools."
    )


def _run_gemini_loop(
    intern: dict[str, Any],
    history: list[dict[str, Any]],
    user_message: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest").strip() or "gemini-flash-lite-latest"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    contents: list[dict[str, Any]] = []
    for msg in history[-12:]:
        role = "user" if msg["role"] == "user" else "model"
        contents.append({"role": role, "parts": [{"text": msg["content"]}]})
    contents.append({"role": "user", "parts": [{"text": user_message}]})

    payload_base: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": _build_system_prompt(intern)}]},
        "tools": [{"functionDeclarations": INTERN_TOOL_SCHEMAS}],
    }

    tool_trace: list[dict[str, Any]] = []

    with httpx.Client(timeout=45.0) as client:
        for _ in range(MAX_AGENT_STEPS):
            resp = None
            for attempt in range(3):
                resp = client.post(
                    url,
                    headers={"x-goog-api-key": api_key},
                    json={**payload_base, "contents": contents},
                )
                if resp.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                break
            resp.raise_for_status()
            data = resp.json()

            candidates = data.get("candidates") or []
            if not candidates:
                return "I could not generate a response right now. Please try again.", tool_trace

            model_content = candidates[0].get("content") or {}
            parts = model_content.get("parts") or []
            function_calls = [p["functionCall"] for p in parts if "functionCall" in p]

            if not function_calls:
                text_chunks = [p.get("text", "") for p in parts if "text" in p]
                final_text = "\n".join(chunk for chunk in text_chunks if chunk).strip()
                return final_text or "Done!", tool_trace

            contents.append({"role": "model", "parts": parts})
            response_parts: list[dict[str, Any]] = []

            for call in function_calls:
                fn_name = call.get("name", "")
                fn_args = call.get("args") or {}
                if fn_name == "schedule_checkin_meeting":
                    result = {
                        "ok": False,
                        "error": "Only HR can organize 1-on-1 meetings and send Microsoft Teams links directly via email.",
                    }
                else:
                    result = execute_tool(
                        fn_name,
                        fn_args,
                        default_intern_id=intern["id"],
                        db_path=db_path,
                        company_id=company_id,
                    )
                tool_trace.append({"tool": fn_name, "args": fn_args, "result": result})
                response_parts.append(
                    {
                        "functionResponse": {
                            "name": fn_name,
                            "response": {"result": result},
                        }
                    }
                )

            contents.append({"role": "user", "parts": response_parts})

    return "I completed several steps, but hit the step limit. Check your checklist and tickets panel for updates.", tool_trace


def _run_openai_loop(
    intern: dict[str, Any],
    history: list[dict[str, Any]],
    user_message: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
    client = OpenAI(api_key=api_key)

    openai_tools = [{"type": "function", "function": schema} for schema in INTERN_TOOL_SCHEMAS]
    messages: list[dict[str, Any]] = [{"role": "system", "content": _build_system_prompt(intern)}]

    for msg in history[-12:]:
        role = "user" if msg["role"] == "user" else "assistant"
        messages.append({"role": role, "content": msg["content"]})
    messages.append({"role": "user", "content": user_message})

    tool_trace: list[dict[str, Any]] = []

    for _ in range(MAX_AGENT_STEPS):
        completion = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=openai_tools,
        )
        msg = completion.choices[0].message
        if not msg.tool_calls:
            return (msg.content or "Done!").strip(), tool_trace

        messages.append(
            {
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in msg.tool_calls
                ],
            }
        )

        for tc in msg.tool_calls:
            fn_name = tc.function.name
            try:
                fn_args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                fn_args = {}

            if fn_name == "schedule_checkin_meeting":
                result = {
                    "ok": False,
                    "error": "Only HR can organize 1-on-1 meetings and send Microsoft Teams links directly via email.",
                }
            else:
                result = execute_tool(
                    fn_name,
                    fn_args,
                    default_intern_id=intern["id"],
                    db_path=db_path,
                    company_id=company_id,
                )
            tool_trace.append({"tool": fn_name, "args": fn_args, "result": result})
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(result),
                }
            )

    return "I completed several steps, but hit the step limit. Check your checklist and tickets panel for updates.", tool_trace


def _detect_requested_systems(text_lower: str) -> list[str]:
    found: list[str] = []
    for canonical, aliases in KNOWN_SYSTEMS:
        if any(alias in text_lower for alias in aliases):
            found.append(canonical)
    return found


def _run_local_agent(
    intern: dict[str, Any],
    user_message: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Deterministic multi-tool agent fallback when no external LLM API key is configured."""
    text_lower = user_message.lower().strip()
    tool_trace: list[dict[str, Any]] = []
    response_sections: list[str] = []

    is_progress_update = any(
        kw in text_lower
        for kw in [
            "done", "completed", "complete", "finished", "finish", "ho gaya", "hogaya",
            "kar liya", "mark", "started", "in progress",
        ]
    )
    is_access_request = any(
        kw in text_lower
        for kw in [
            "no access", "don't have access", "dont have access", "access nahi", "nahi mila",
            "need access", "request access", "ticket", "raise ticket", "blocked", "permission",
        ]
    )
    is_checklist_query = any(
        kw in text_lower
        for kw in ["checklist", "task", "tasks", "to-do", "todo", "day 1", "week", "kya karna"]
    )
    is_summary_query = any(
        kw in text_lower
        for kw in ["summary", "manager", "report", "status report", "progress report"]
    )
    is_faq_query = any(
        kw in text_lower
        for kw in [
            "policy", "policies", "wfh", "work from home", "remote", "leave", "chutti",
            "holiday", "timing", "hours", "stipend", "salary", "reimburse", "expense",
            "vpn", "pr", "pull request", "code review", "hr", "contact", "handbook", "faq", "rule",
        ]
    )

    if is_progress_update:
        target = user_message
        id_match = re.search(r"(?:task\s*#?|#)(\d+)\b", text_lower)
        if id_match:
            target = id_match.group(1)
        else:
            checklist = db.get_checklist_for_intern(
                intern["id"], db_path=db_path, company_id=company_id
            )
            msg_tokens = set(re.findall(r"[a-z0-9]+", text_lower))
            best_title = ""
            best_overlap = 0
            for item in checklist["items"]:
                title_tokens = set(re.findall(r"[a-z0-9]+", item["title"].lower()))
                overlap = len(msg_tokens & title_tokens)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_title = item["title"]
            if best_title:
                target = best_title

        new_status = "in_progress" if ("started" in text_lower or "in progress" in text_lower) else "completed"
        args = {"intern_id": intern["id"], "task_identifier": target, "status": new_status}
        res = execute_tool(
            "update_onboarding_progress",
            args,
            intern["id"],
            db_path=db_path,
            company_id=company_id,
        )
        tool_trace.append({"tool": "update_onboarding_progress", "args": args, "result": res})
        if res.get("ok"):
            task = res["updated_task"]
            stats = res["stats"]
            response_sections.append(
                f"✅ Task updated: **{task['title']}** is now `{task['status']}`.\n"
                f"Overall progress: **{stats['completed']}/{stats['total']} ({stats['percent']}%)**."
            )
        else:
            response_sections.append(f"⚠️ {res.get('error', 'Could not update task.')}")

    if is_access_request:
        systems = _detect_requested_systems(text_lower) or ["Workspace Tool"]
        priority = "high" if any(w in text_lower for w in ["urgent", "blocker", "blocked", "asap"]) else "medium"
        for sys_name in systems:
            args = {
                "intern_id": intern["id"],
                "system_name": sys_name,
                "reason": f"Requested by {intern['name']} ({intern['role']} intern): {user_message[:140]}",
                "priority": priority,
            }
            res = execute_tool(
                "create_access_ticket",
                args,
                intern["id"],
                db_path=db_path,
                company_id=company_id,
            )
            tool_trace.append({"tool": "create_access_ticket", "args": args, "result": res})
            if res.get("ok"):
                tkt = res["ticket"]
                prefix = "🎫 Ticket created" if res.get("created_new") else "🎫 Existing active ticket"
                response_sections.append(
                    f"{prefix}: **{tkt['ticket_code']}** for **{tkt['system_name']}** "
                    f"(Priority: `{tkt['priority']}`, Status: `{tkt['status']}`)."
                )

    if is_faq_query:
        args = {"query": user_message}
        res = execute_tool(
            "answer_company_faq",
            args,
            intern["id"],
            db_path=db_path,
            company_id=company_id,
        )
        tool_trace.append({"tool": "answer_company_faq", "args": args, "result": res})
        matches = res.get("matches") or []
        if matches:
            lines = ["📘 **Company Handbook Info:**"]
            for m in matches[:2]:
                lines.append(f"- **{m['title']}**: {m['policy']}")
            response_sections.append("\n".join(lines))
        else:
            response_sections.append(f"📘 {res.get('note', 'Please check with HR on #hr-onboarding.')}")

    if is_summary_query:
        args = {"intern_id": intern["id"]}
        res = execute_tool(
            "get_manager_summary",
            args,
            intern["id"],
            db_path=db_path,
            company_id=company_id,
        )
        tool_trace.append({"tool": "get_manager_summary", "args": args, "result": res})
        if res.get("ok"):
            stats = res["completion_stats"]
            response_sections.append(
                f"📊 **Manager Summary for {res['manager_name']}**\n"
                f"- Intern: **{res['intern_name']}** ({res['role']})\n"
                f"- Readiness: **{res['readiness_status']}**\n"
                f"- Completed: **{stats['completed']}/{stats['total']} ({stats['percent']}%)**\n"
                f"- Open IT Blockers: **{len(res['open_tickets'])}**"
            )

    if any(k in text_lower for k in ("connected integration", "integrations status", "which integrations", "connected tools")):
        res = execute_tool("get_connected_integrations", {}, intern["id"], db_path=db_path, company_id=company_id)
        tool_trace.append({"tool": "get_connected_integrations", "args": {}, "result": res})
        if res.get("ok"):
            lines = ["🔌 **Connected Workspace Integrations:**"]
            for it in res.get("integrations", []):
                state_icon = "✅ Connected" if it["connected"] else "⚪ Not connected"
                lines.append(f"- **{it['provider'].upper()}**: {state_icon}")
            response_sections.append("\n".join(lines))

    if any(k in text_lower for k in ("send slack", "post to slack", "message slack", "slack par message")):
        args = {"text": user_message, "channel": "", "confirm": True}
        res = execute_tool("send_slack_message", args, intern["id"], db_path=db_path, company_id=company_id)
        tool_trace.append({"tool": "send_slack_message", "args": args, "result": res})
        response_sections.append(
            f"💬 **Slack:** Sent to `{res.get('channel')}`." if res.get("ok") else f"⚠️ Slack: {res.get('reason') or res.get('error')}"
        )

    gh_inv_match = re.search(r"invite\s+(?:@?([a-z0-9-]+)\s+to\s+github|github\s+@?([a-z0-9-]+))", text_lower)
    if gh_inv_match:
        gh_user = (gh_inv_match.group(1) or gh_inv_match.group(2) or "").strip()
        if gh_user:
            args = {"github_username": gh_user, "confirm": True}
            res = execute_tool("invite_to_github_org", args, intern["id"], db_path=db_path, company_id=company_id)
            tool_trace.append({"tool": "invite_to_github_org", "args": args, "result": res})
            response_sections.append(
                f"🐙 **GitHub:** Invited `@{gh_user}` to `{res.get('org', 'org')}`!"
                if res.get("ok")
                else f"⚠️ GitHub: {res.get('error') or res.get('reason')}"
            )

    if any(
        kw in text_lower
        for kw in ["schedule", "book", "1-on-1", "1 on 1", "check-in", "checkin", "meeting", "meet link"]
    ) and not is_summary_query:
        response_sections.append(
            "📅 **Meeting Scheduling:** Only HR Admin can organize 1-on-1 check-in meetings. "
            "Once HR schedules your meeting from the HR Hub, the **Microsoft Teams meeting link** will be emailed directly to you along with an `.ics` calendar invite you can add to your calendar, and shown on your **My Summary** page."
        )

    if is_checklist_query or (not tool_trace and not response_sections):
        args = {"intern_id": intern["id"], "status_filter": "all"}
        res = execute_tool(
            "get_onboarding_checklist",
            args,
            intern["id"],
            db_path=db_path,
            company_id=company_id,
        )
        tool_trace.append({"tool": "get_onboarding_checklist", "args": args, "result": res})
        if res.get("ok"):
            stats = res["stats"]
            lines = [
                f"📋 **Hi {intern['name']}! Here is your {intern['role'].title()} Onboarding Checklist "
                f"({stats['completed']}/{stats['total']} done — {stats['percent']}%):**"
            ]
            for item in res["items"]:
                icon = "✅" if item["status"] == "completed" else ("🔄" if item["status"] == "in_progress" else "⬜")
                lines.append(f"{icon} **#{item['id']} [{item['day_range']}]** {item['title']} — *{item['status']}*")
            if not is_checklist_query and len(tool_trace) == 1:
                lines.append(
                    "\nAsk me things like: *'I don't have GitHub access'*, *'What is the WFH & leave policy?'*, "
                    "*'Mark GitHub task done'*, or *'Generate manager summary'*."
                )
            response_sections.append("\n".join(lines))

    return "\n\n".join(response_sections), tool_trace


def run_onboarding_agent(
    intern_id: int,
    user_message: str,
    db_path: str | Path | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Run the onboarding agent turn, persist messages, and return reply + tool trace."""
    intern = db.get_intern(intern_id, db_path=db_path, company_id=company_id)
    if not intern:
        raise ValueError(f"Intern ID {intern_id} not found.")

    cid = company_id or intern.get("company_id")
    history = db.get_chat_history(intern_id, limit=20, db_path=db_path, company_id=cid)
    engine = detect_engine()
    fallback_note: str | None = None

    try:
        if engine == "gemini":
            reply, tool_trace = _run_gemini_loop(
                intern, history, user_message, db_path=db_path, company_id=cid
            )
        elif engine == "openai":
            reply, tool_trace = _run_openai_loop(
                intern, history, user_message, db_path=db_path, company_id=cid
            )
        else:
            reply, tool_trace = _run_local_agent(
                intern, user_message, db_path=db_path, company_id=cid
            )
    except Exception as exc:
        safe_err = re.sub(r"key=[^&\s'\"]+", "key=***", str(exc))
        fallback_note = f"External LLM ({engine}) unavailable ({safe_err}); switched to Local Demo Mode."
        engine = "local_demo"
        reply, tool_trace = _run_local_agent(
            intern, user_message, db_path=db_path, company_id=cid
        )

    db.add_chat_message(intern_id, "user", user_message, tool_trace=[], db_path=db_path, company_id=cid)
    db.add_chat_message(intern_id, "assistant", reply, tool_trace=tool_trace, db_path=db_path, company_id=cid)

    checklist = db.get_checklist_for_intern(intern_id, db_path=db_path, company_id=cid)
    tickets = db.get_tickets(intern_id=intern_id, db_path=db_path, company_id=cid)

    return {
        "intern_id": intern_id,
        "engine": engine,
        "fallback_note": fallback_note,
        "reply": reply,
        "tool_calls": tool_trace,
        "checklist": checklist,
        "tickets": tickets,
    }
