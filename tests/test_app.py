"""Automated tests for OnboardBuddy AI backend, tools, and FastAPI endpoints."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend import database as db
from backend import tools
from backend.main import app


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_onboarding.db"
    monkeypatch.setenv("ONBOARDING_DB_PATH", str(db_file))
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("AGENT_MODE", "local")
    for var in ("IT_TEAM_EMAIL", "MANAGER_EMAIL", "SMTP_EMAIL", "SMTP_APP_PASSWORD", "SLACK_BOT_TOKEN"):
        monkeypatch.setenv(var, "")
    db.init_db(db_file)
    return db_file


def test_seed_and_checklist_tool(isolated_env: Path):
    interns = db.get_all_interns(isolated_env)
    assert len(interns) == 2
    assert all(i["name"] != "Aman Sharma" for i in interns)

    res = tools.tool_get_onboarding_checklist(intern_id=1, db_path=isolated_env)
    assert res["ok"] is True
    assert res["intern"]["name"] == "Riya Patel"
    assert res["intern"]["role"] == "frontend"
    assert res["stats"]["total"] == 6
    assert res["stats"]["completed"] == 1


def test_faq_search_tool(isolated_env: Path):
    res = tools.tool_answer_company_faq("What is the WFH and leave policy for interns?", db_path=isolated_env)
    assert res["ok"] is True
    titles = [m["title"] for m in res["matches"]]
    assert any("WFH" in t or "Leave" in t for t in titles)


def test_ticket_deduplication_and_progress_update(isolated_env: Path):
    first = tools.tool_create_access_ticket(
        intern_id=1,
        system_name="GitHub",
        reason="Need repo access",
        priority="high",
        db_path=isolated_env,
    )
    assert first["ok"] is True
    assert first["created_new"] is True
    code = first["ticket"]["ticket_code"]

    duplicate = tools.tool_create_access_ticket(
        intern_id=1,
        system_name="github",
        reason="Still waiting",
        priority="high",
        db_path=isolated_env,
    )
    assert duplicate["ok"] is True
    assert duplicate["created_new"] is False
    assert duplicate["ticket"]["ticket_code"] == code

    progress = tools.tool_update_onboarding_progress(
        intern_id=1,
        task_identifier="GitHub",
        status="completed",
        db_path=isolated_env,
    )
    assert progress["ok"] is True
    assert progress["updated_task"]["status"] == "completed"
    assert progress["stats"]["completed"] == 2


def test_fastapi_end_to_end_flow(isolated_env: Path):
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["engine"] == "local_demo"

        page = client.get("/")
        assert page.status_code == 200
        assert "OnboardBuddy AI" in page.text

        for route in ["/checklist", "/tickets", "/summary", "/interns", "/static/common.js", "/static/styles.css"]:
            r = client.get(route)
            assert r.status_code == 200, f"Expected 200 for {route}"

        created = client.post(
            "/api/interns",
            json={
                "name": "Sneha Kulkarni",
                "email": "sneha@company.dev",
                "role": "frontend",
                "manager_name": "Arjun Mehta",
            },
        )
        assert created.status_code == 201
        intern_id = created.json()["intern"]["id"]

        chat_res = client.post(
            "/api/chat",
            json={
                "intern_id": intern_id,
                "message": "Mujhe GitHub aur Figma ka access nahi mila hai aur WFH policy kya hai?",
            },
        )
        assert chat_res.status_code == 200
        body = chat_res.json()
        called_tools = [t["tool"] for t in body["tool_calls"]]
        assert "create_access_ticket" in called_tools
        assert "answer_company_faq" in called_tools
        assert len(body["tickets"]) == 2

        done_res = client.post(
            "/api/chat",
            json={
                "intern_id": intern_id,
                "message": "Maine Email setup complete kar liya hai",
            },
        )
        assert done_res.status_code == 200
        assert done_res.json()["checklist"]["stats"]["completed"] >= 1

        # Verify backend intern task matching for "Database walkthrough" works cleanly
        backend_created = client.post(
            "/api/interns",
            json={
                "name": "Dev Mehta",
                "email": "dev.mehta@company.dev",
                "role": "backend",
                "manager_name": "Priya Verma",
            },
        )
        assert backend_created.status_code == 201
        backend_id = backend_created.json()["intern"]["id"]

        db_done_res = client.post(
            "/api/chat",
            json={
                "intern_id": backend_id,
                "message": "Mera database architecture walkthrough complete ho gaya",
            },
        )
        assert db_done_res.status_code == 200
        completed_titles = [
            item["title"]
            for item in db_done_res.json()["checklist"]["items"]
            if item["status"] == "completed"
        ]
        assert "Database & API Architecture Walkthrough" in completed_titles

        summary_res = client.get(f"/api/summary/{intern_id}")
        assert summary_res.status_code == 200
        assert summary_res.json()["intern_name"] == "Sneha Kulkarni"

        mtg = tools.tool_schedule_checkin_meeting(
            intern_id=intern_id,
            topic="Week 1 Check-in",
            scheduled_date="2026-12-12",
            scheduled_time="11:00 AM",
            db_path=isolated_env,
        )
        assert mtg["ok"] is True
        assert mtg["meeting"]["meeting_code"].startswith("MTG-")

        lve = tools.tool_apply_intern_leave(
            intern_id=intern_id,
            leave_date="2026-12-18",
            leave_type="exam",
            reason="University semester exam",
            db_path=isolated_env,
        )
        assert lve["ok"] is True
        assert lve["leave"]["leave_code"].startswith("LVE-")

        assert len(client.get(f"/api/meetings/{intern_id}").json()["meetings"]) == 1
        assert len(client.get(f"/api/leaves/{intern_id}").json()["leaves"]) == 1


def test_build_ics_invite():
    from backend.calendar_service import build_ics_invite

    ics = build_ics_invite(
        summary="1-on-1 Check-in",
        description="Week 1 review",
        scheduled_date="2026-12-15",
        scheduled_time="11:00 AM",
        organizer_email="org@company.dev",
        attendee_email="mgr@company.dev",
    )
    assert "BEGIN:VCALENDAR" in ics
    assert "BEGIN:VEVENT" in ics
    assert "SUMMARY:1-on-1 Check-in" in ics
    assert "END:VCALENDAR" in ics
