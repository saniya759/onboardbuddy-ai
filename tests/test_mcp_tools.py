"""Tests for OnboardBuddy AI MCP server, HR tools, Slack/GitHub integrations, and safety guards."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import anyio
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend import database as db
from backend import github_service, mcp_server, slack_service, tools


@pytest.fixture()
def mcp_isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "mcp_test.db"
    monkeypatch.setenv("ONBOARDING_DB_PATH", str(db_file))
    for var in (
        "SLACK_BOT_TOKEN",
        "SLACK_DEFAULT_CHANNEL",
        "SLACK_NOTIFICATIONS_ENABLED",
        "GITHUB_TOKEN",
        "GITHUB_ORG",
        "MCP_ALLOWED_INTERNS",
        "SMTP_EMAIL",
        "SMTP_APP_PASSWORD",
        "IT_TEAM_EMAIL",
        "MANAGER_EMAIL",
    ):
        monkeypatch.setenv(var, "")
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    db.init_db(db_file)
    return db_file


def test_mcp_registration_resources_and_prompts(mcp_isolated_db: Path):
    tool_names = {t.name for t in anyio.run(mcp_server.mcp.list_tools)}
    expected_tools = {
        "get_onboarding_checklist",
        "answer_company_faq",
        "create_access_ticket",
        "update_onboarding_progress",
        "schedule_checkin_meeting",
        "apply_intern_leave",
        "get_manager_summary",
        "list_interns_overview",
        "get_pending_tickets",
        "get_pending_leaves",
        "resolve_ticket",
        "decide_leave",
        "send_slack_message",
        "invite_to_github_org",
        "create_github_issue",
    }
    assert expected_tools.issubset(tool_names)

    resources = {str(r.uri) for r in anyio.run(mcp_server.mcp.list_resources)}
    templates = {t.uri_template for t in anyio.run(mcp_server.mcp.list_resource_templates)}
    prompts = {p.name for p in anyio.run(mcp_server.mcp.list_prompts)}

    assert "handbook://docs" in resources
    assert "checklist://{intern_id}" in templates
    assert {"day1_plan", "weekly_manager_report", "access_request_helper"}.issubset(prompts)

    hb = anyio.run(mcp_server.mcp.read_resource, "handbook://docs")
    cl = anyio.run(mcp_server.mcp.read_resource, "checklist://1")
    assert "Office Timings" in hb[0].content
    assert "Riya Patel" in cl[0].content

    prompt_res = anyio.run(mcp_server.mcp.get_prompt, "day1_plan", {"role": "backend"})
    assert "backend" in prompt_res.messages[0].content.text.lower()


def test_hr_tools_and_confirm_preview_vs_execute(mcp_isolated_db: Path):
    overview = mcp_server.list_interns_overview()
    assert overview["ok"] is True
    assert overview["count"] == 2

    pending_tkt = mcp_server.get_pending_tickets()
    assert pending_tkt["ok"] is True
    assert pending_tkt["count"] == 1

    # Seed a leave request
    leave_res = mcp_server.apply_intern_leave(
        intern_id=1,
        leave_date="2026-12-22",
        leave_type="casual",
        reason="Family event",
    )
    assert leave_res["ok"] is True
    leave_id = leave_res["leave"]["id"]

    pending_lve = mcp_server.get_pending_leaves()
    assert pending_lve["count"] == 1

    # Preview must not mutate DB
    tkt_preview = mcp_server.resolve_ticket(ticket_id=1, confirm=False)
    assert tkt_preview["ok"] is True
    assert tkt_preview["preview"] is True
    assert db.get_ticket(1, db_path=mcp_isolated_db)["status"] == "approved"

    tkt_exec = mcp_server.resolve_ticket(ticket_id=1, confirm=True)
    assert tkt_exec["ok"] is True
    assert tkt_exec["ticket"]["status"] == "resolved"

    lve_preview = mcp_server.decide_leave(leave_id=leave_id, approve=True, confirm=False)
    assert lve_preview["ok"] is True
    assert lve_preview["preview"] is True
    assert db.get_leave(leave_id, db_path=mcp_isolated_db)["status"] == "pending_approval"

    lve_exec = mcp_server.decide_leave(leave_id=leave_id, approve=True, confirm=True)
    assert lve_exec["ok"] is True
    assert lve_exec["leave"]["status"] == "approved"

    # Non-existent IDs must fail cleanly
    assert mcp_server.resolve_ticket(ticket_id=9999, confirm=False)["ok"] is False
    assert mcp_server.decide_leave(leave_id=9999, approve=True, confirm=False)["ok"] is False


def test_slack_not_configured_preview_and_mocked_send(
    mcp_isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    # Preview without token still works and makes no HTTP call
    prev = mcp_server.send_slack_message(text="Hello HR", channel="#hr", confirm=False)
    assert prev["ok"] is True
    assert prev["preview"] is True

    # Missing token returns clean "not configured"
    not_conf = mcp_server.send_slack_message(text="Hello HR", channel="#hr", confirm=True)
    assert not_conf["ok"] is False
    assert not_conf["skipped"] is True
    assert "not configured" in not_conf["reason"].lower()

    # Mock Slack HTTP post
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test-token")
    monkeypatch.setenv("SLACK_DEFAULT_CHANNEL", "#hr")

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"ok": True, "channel": "C123", "ts": "1700000000.0001"}

    captured: dict[str, Any] = {}

    def fake_post(url: str, headers: dict[str, str], json: dict[str, Any], timeout: float):
        captured["url"] = url
        captured["json"] = json
        return FakeResponse()

    monkeypatch.setattr(slack_service.httpx, "post", fake_post)
    sent = mcp_server.send_slack_message(text="Welcome onboard!", channel="", confirm=True)
    assert sent["ok"] is True
    assert sent["sent"] is True
    assert captured["url"] == "https://slack.com/api/chat.postMessage"
    assert captured["json"] == {"channel": "#hr", "text": "Welcome onboard!"}


def test_github_not_configured_preview_and_mocked_calls(
    mcp_isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    inv_prev = mcp_server.invite_to_github_org(github_username="aarav-dev", confirm=False)
    iss_prev = mcp_server.create_github_issue(repo="onboarding", title="Task", body="Desc", confirm=False)
    assert inv_prev["preview"] is True
    assert iss_prev["preview"] is True

    inv_missing = mcp_server.invite_to_github_org(github_username="aarav-dev", confirm=True)
    iss_missing = mcp_server.create_github_issue(repo="onboarding", title="Task", confirm=True)
    assert inv_missing["skipped"] is True and "not configured" in inv_missing["reason"].lower()
    assert iss_missing["skipped"] is True and "not configured" in iss_missing["reason"].lower()

    monkeypatch.setenv("GITHUB_TOKEN", "ghp-test-token")
    monkeypatch.setenv("GITHUB_ORG", "acme-org")

    class FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]):
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    class FakeClient:
        responses: list[FakeResp] = []

        def __init__(self, *args: Any, **kwargs: Any):
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def get(self, url: str, headers: dict[str, str]) -> FakeResp:
            return FakeClient.responses.pop(0)

        def post(self, url: str, headers: dict[str, str], json: dict[str, Any]) -> FakeResp:
            return FakeClient.responses.pop(0)

    monkeypatch.setattr(github_service.httpx, "Client", FakeClient)

    # 1. Successful org invite
    FakeClient.responses = [
        FakeResp(200, {"id": 42, "login": "aarav-dev"}),
        FakeResp(201, {"id": 99, "role": "direct_member"}),
    ]
    ok_inv = mcp_server.invite_to_github_org("aarav-dev", confirm=True)
    assert ok_inv["ok"] is True
    assert ok_inv["invited"] is True

    # 2. User not found (404)
    FakeClient.responses = [FakeResp(404, {"message": "Not Found"})]
    missing_user = mcp_server.invite_to_github_org("ghost-user", confirm=True)
    assert missing_user["ok"] is False
    assert "not found" in missing_user["error"].lower()

    # 3. Already member (422)
    FakeClient.responses = [
        FakeResp(200, {"id": 42}),
        FakeResp(422, {"message": "Validation Failed", "errors": [{"message": "already a member"}]}),
    ]
    already = mcp_server.invite_to_github_org("aarav-dev", confirm=True)
    assert already["ok"] is False
    assert already.get("already_member") is True

    # 4. Forbidden (403)
    FakeClient.responses = [
        FakeResp(200, {"id": 42}),
        FakeResp(403, {"message": "Must have admin rights"}),
    ]
    forbidden = mcp_server.invite_to_github_org("aarav-dev", confirm=True)
    assert forbidden["ok"] is False
    assert "403" in forbidden["error"]

    # 5. Successful issue creation
    FakeClient.responses = [
        FakeResp(201, {"number": 7, "title": "Setup", "html_url": "https://github.com/acme-org/onboarding/issues/7"})
    ]
    issue = mcp_server.create_github_issue("onboarding", "Setup", "Details", confirm=True)
    assert issue["ok"] is True
    assert issue["issue_number"] == 7


def test_mcp_allowed_interns_guard(mcp_isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MCP_ALLOWED_INTERNS", "1")
    assert mcp_server.get_onboarding_checklist(1)["ok"] is True
    denied = mcp_server.get_onboarding_checklist(2)
    assert denied["ok"] is False
    assert "MCP_ALLOWED_INTERNS" in denied["error"]

    overview = mcp_server.list_interns_overview()
    assert overview["count"] == 1
    assert overview["interns"][0]["id"] == 1
