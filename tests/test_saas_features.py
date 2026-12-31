"""End-to-end tests for OnboardBuddy AI B2B SaaS features (MongoDB, Auth/RBAC, RAG, Encryption, Analytics, Audit)."""

from __future__ import annotations

import io
import sys
import uuid
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend import mongo_db
from backend.main import app


@pytest.fixture()
def mongo_test_env(monkeypatch: pytest.MonkeyPatch):
    test_db_name = f"onboardbuddy_pytest_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("DB_BACKEND", "mongodb")
    monkeypatch.setenv("MONGO_URI", "mongodb://127.0.0.1:27017")
    monkeypatch.setenv("MONGO_DB_NAME", test_db_name)
    monkeypatch.setenv("ONBOARDING_DB_PATH", "")
    monkeypatch.setenv("AGENT_MODE", "local")
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("JWT_SECRET", "pytest-jwt-secret-key-at-least-32-chars!!")
    monkeypatch.setenv("INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))
    monkeypatch.setenv("SEED_DEMO_USERS", "false")
    for var in (
        "GITHUB_TOKEN",
        "GITHUB_ORG",
        "SLACK_BOT_TOKEN",
        "SLACK_DEFAULT_CHANNEL",
        "SLACK_NOTIFICATIONS_ENABLED",
        "TEAMS_WEBHOOK_URL",
        "TEAMS_CHANNEL_NAME",
        "TEAMS_NOTIFICATIONS_ENABLED",
        "SMTP_EMAIL",
        "SMTP_APP_PASSWORD",
        "IT_TEAM_EMAIL",
        "MANAGER_EMAIL",
    ):
        monkeypatch.setenv(var, "")

    mongo_db.reset_client_cache()
    if not mongo_db.ping():
        pytest.skip("Local MongoDB server is not reachable on 127.0.0.1:27017")

    mongo_db.init_db(auto_migrate=False)
    yield test_db_name

    # Clean up temporary test database completely
    mongo_db.get_client().drop_database(test_db_name)
    mongo_db.reset_client_cache()


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_multitenant_isolation_and_rbac(mongo_test_env: str):
    with TestClient(app) as client:
        # New SaaS pages load cleanly
        for route in ["/login", "/hr", "/knowledge", "/integrations"]:
            assert client.get(route).status_code == 200

        # Unauthenticated API call blocked in strict SaaS mode
        assert client.get("/api/interns").status_code == 401
        assert client.get("/api/analytics").status_code == 401

        # Register Company A
        comp_a = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "Alpha Corp",
                "domain": "alpha.dev",
                "admin_name": "Alpha HR",
                "email": "hr@alpha.dev",
                "password": "Password123!",
            },
        )
        assert comp_a.status_code == 201
        token_a = comp_a.json()["token"]
        cid_a = comp_a.json()["company"]["company_id"]

        # Register Company B
        comp_b = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "Beta Labs",
                "domain": "beta.dev",
                "admin_name": "Beta HR",
                "email": "hr@beta.dev",
                "password": "Password123!",
            },
        )
        assert comp_b.status_code == 201
        token_b = comp_b.json()["token"]
        cid_b = comp_b.json()["company"]["company_id"]
        assert cid_a != cid_b

        # Company A creates 2 interns (different managers)
        int_a1 = client.post(
            "/api/interns",
            headers=_auth_header(token_a),
            json={
                "name": "Aarav Alpha",
                "email": "intern@shared.dev",
                "role": "backend",
                "manager_name": "Mgr One",
            },
        )
        assert int_a1.status_code == 201
        a1_id = int_a1.json()["intern"]["id"]

        int_a2 = client.post(
            "/api/interns",
            headers=_auth_header(token_a),
            json={
                "name": "Meera Alpha",
                "email": "meera@alpha.dev",
                "role": "frontend",
                "manager_name": "Mgr Two",
            },
        )
        assert int_a2.status_code == 201
        a2_id = int_a2.json()["intern"]["id"]

        # Company B can create an intern with the SAME email (tenant-scoped uniqueness!)
        int_b1 = client.post(
            "/api/interns",
            headers=_auth_header(token_b),
            json={
                "name": "Zoya Beta",
                "email": "intern@shared.dev",
                "role": "data",
                "manager_name": "Beta Lead",
            },
        )
        assert int_b1.status_code == 201
        b1_id = int_b1.json()["intern"]["id"]

        # Verify strict isolation: A cannot see B's intern even by guessing ID
        assert [i["id"] for i in client.get("/api/interns", headers=_auth_header(token_a)).json()["interns"]] == [a1_id, a2_id]
        assert [i["id"] for i in client.get("/api/interns", headers=_auth_header(token_b)).json()["interns"]] == [b1_id]
        assert client.get(f"/api/checklist/{b1_id}", headers=_auth_header(token_a)).status_code == 404
        assert client.get(f"/api/summary/{a1_id}", headers=_auth_header(token_b)).status_code == 404

        # Create manager + intern logins in Company A
        mgr_res = client.post(
            "/api/auth/register-user",
            headers=_auth_header(token_a),
            json={
                "name": "Mgr One",
                "email": "mgr1@alpha.dev",
                "password": "Password123!",
                "role": "manager",
                "manager_name": "Mgr One",
            },
        )
        assert mgr_res.status_code == 201
        int_user_res = client.post(
            "/api/auth/register-user",
            headers=_auth_header(token_a),
            json={
                "name": "Aarav Alpha",
                "email": "aarav@alpha.dev",
                "password": "Password123!",
                "role": "intern",
                "intern_id": a1_id,
            },
        )
        assert int_user_res.status_code == 201

        mgr_token = client.post("/api/auth/login", json={"email": "mgr1@alpha.dev", "password": "Password123!"}).json()["token"]
        int_token = client.post("/api/auth/login", json={"email": "aarav@alpha.dev", "password": "Password123!"}).json()["token"]

        # Manager sees only own team (Aarav, not Meera) and cannot view Integrations or Audit Logs
        mgr_interns = client.get("/api/interns", headers=_auth_header(mgr_token)).json()["interns"]
        assert [i["id"] for i in mgr_interns] == [a1_id]
        assert client.get(f"/api/checklist/{a2_id}", headers=_auth_header(mgr_token)).status_code == 403
        assert client.get("/api/integrations", headers=_auth_header(mgr_token)).status_code == 403
        assert client.get("/api/audit-logs", headers=_auth_header(mgr_token)).status_code == 403

        # Intern sees only self and cannot access analytics, other interns, or HR endpoints
        own_interns = client.get("/api/interns", headers=_auth_header(int_token)).json()["interns"]
        assert [i["id"] for i in own_interns] == [a1_id]
        assert client.get(f"/api/checklist/{a2_id}", headers=_auth_header(int_token)).status_code == 403
        assert client.get("/api/analytics", headers=_auth_header(int_token)).status_code == 403
        assert client.get("/api/handbook/upload", headers=_auth_header(int_token)).status_code in {403, 405}


def test_rag_handbook_upload_isolation_and_encrypted_integrations(mongo_test_env: str):
    with TestClient(app) as client:
        tok_a = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "RagOne",
                "admin_name": "HR A",
                "email": "a@ragone.dev",
                "password": "Password123!",
            },
        ).json()["token"]
        tok_b = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "RagTwo",
                "admin_name": "HR B",
                "email": "b@ragtwo.dev",
                "password": "Password123!",
            },
        ).json()["token"]
        cid_a = client.get("/api/auth/me", headers=_auth_header(tok_a)).json()["company"]["company_id"]

        # Upload custom handbook markdown to Company A
        md_content = b"# Alpha Special Policy\n\nInterns receive a monthly wellness stipend of INR 3500 and Fridays are Deep Work No-Meeting days."
        up = client.post(
            "/api/handbook/upload",
            headers=_auth_header(tok_a),
            data={"title": "Alpha Wellness Policy"},
            files={"file": ("wellness.md", io.BytesIO(md_content), "text/markdown")},
        )
        assert up.status_code == 201
        assert up.json()["document"]["chunks_count"] >= 1

        # Also test DOCX extraction & upload
        from docx import Document

        docx_buf = io.BytesIO()
        doc = Document()
        doc.add_paragraph("Reimbursement deadline is the 20th of every month via the Finance Portal.")
        doc.save(docx_buf)
        docx_up = client.post(
            "/api/handbook/upload",
            headers=_auth_header(tok_a),
            data={"title": "Finance Policy"},
            files={
                "file": (
                    "finance.docx",
                    io.BytesIO(docx_buf.getvalue()),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert docx_up.status_code == 201

        # Company A intern chat answers from Company A's uploaded handbook
        a_intern = client.post(
            "/api/interns",
            headers=_auth_header(tok_a),
            json={"name": "Dev A", "email": "dev@ragone.dev", "role": "backend", "manager_name": "Boss A"},
        ).json()["intern"]["id"]
        b_intern = client.post(
            "/api/interns",
            headers=_auth_header(tok_b),
            json={"name": "Dev B", "email": "dev@ragtwo.dev", "role": "backend", "manager_name": "Boss B"},
        ).json()["intern"]["id"]

        chat_a = client.post(
            "/api/chat",
            headers=_auth_header(tok_a),
            json={"intern_id": a_intern, "message": "What is our wellness stipend policy?"},
        ).json()
        assert "3500" in chat_a["reply"] or "Deep Work" in chat_a["reply"]

        # Company B does NOT see Company A's secret policy
        chat_b = client.post(
            "/api/chat",
            headers=_auth_header(tok_b),
            json={"intern_id": b_intern, "message": "What is our wellness stipend policy?"},
        ).json()
        assert "3500" not in chat_b["reply"]
        assert len(client.get("/api/handbook", headers=_auth_header(tok_b)).json()["documents"]) == 0

        # Encrypted integration storage: plaintext token must NOT appear in API response or raw Mongo doc
        fake_secret = "ghp_SUPER_SECRET_TEST_TOKEN_987654"
        save_res = client.put(
            "/api/integrations/github",
            headers=_auth_header(tok_a),
            json={"config": {"org": "ragone-org", "token": fake_secret}},
        )
        assert save_res.status_code == 200
        assert fake_secret not in str(save_res.json())
        assert save_res.json()["integration"]["connected"] is True

        raw_doc = mongo_db.get_db().integrations.find_one({"company_id": cid_a, "provider": "github"})
        assert raw_doc is not None
        assert fake_secret not in str(raw_doc["encrypted_config"])

        listed = client.get("/api/integrations", headers=_auth_header(tok_a)).json()["integrations"]
        assert fake_secret not in str(listed)

        # Updating org with blank token preserves existing encrypted secret
        upd = client.put(
            "/api/integrations/github",
            headers=_auth_header(tok_a),
            json={"config": {"org": "ragone-updated", "token": ""}},
        )
        assert upd.status_code == 200
        assert upd.json()["integration"]["connected"] is True
        assert upd.json()["integration"]["meta"]["org"] == "ragone-updated"

        # Preview->Confirm ticket resolution + Analytics + Audit Trail
        tkt = client.post(
            "/api/tickets",
            headers=_auth_header(tok_a),
            json={"intern_id": a_intern, "system_name": "Jira", "reason": "Sprint tracking", "priority": "high"},
        ).json()["ticket"]
        prev = client.post("/api/hr/actions/resolve-ticket", headers=_auth_header(tok_a), json={"ticket_id": tkt["id"], "confirm": False}).json()
        assert prev["preview"] is True
        done = client.post("/api/hr/actions/resolve-ticket", headers=_auth_header(tok_a), json={"ticket_id": tkt["id"], "confirm": True}).json()
        assert done["ticket"]["status"] == "resolved"

        analytics = client.get("/api/analytics", headers=_auth_header(tok_a)).json()
        assert analytics["kpis"]["active_interns"] == 1
        assert analytics["kpis"]["pending_tickets"] == 0

        logs = client.get("/api/audit-logs", headers=_auth_header(tok_a)).json()["logs"]
        actions = [l["action"] for l in logs]
        assert "resolve_ticket" in actions
        assert "upload_handbook" in actions
        assert "update_integration" in actions

        # Slack Events URL verification challenge works
        ch = client.post("/api/bot/slack/events", json={"type": "url_verification", "challenge": "abc123"})
        assert ch.status_code == 200
        assert ch.json() == {"challenge": "abc123"}


def test_slack_bot_for_hr_and_interns(mongo_test_env: str, monkeypatch: pytest.MonkeyPatch):
    from backend import slack_service

    with TestClient(app) as client:
        assert client.get("/bots").status_code == 200

        hr_reg = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "BotCo",
                "admin_name": "Bot HR",
                "email": "hr@botco.dev",
                "password": "Password123!",
            },
        ).json()
        hr_tok = hr_reg["token"]
        cid = hr_reg["company"]["company_id"]

        intern_obj = client.post(
            "/api/interns",
            headers=_auth_header(hr_tok),
            json={"name": "Kiran Bot", "email": "kiran@botco.dev", "role": "backend", "manager_name": "Boss"},
        ).json()["intern"]
        intern_id = intern_obj["id"]

        client.post(
            "/api/auth/register-user",
            headers=_auth_header(hr_tok),
            json={
                "name": "Kiran Bot",
                "email": "kiran@botco.dev",
                "password": "Password123!",
                "role": "intern",
                "intern_id": intern_id,
            },
        )
        intern_tok = client.post(
            "/api/auth/login", json={"email": "kiran@botco.dev", "password": "Password123!"}
        ).json()["token"]

        # Configure encrypted Slack bot and verify mocked notification fires on new ticket
        slack_save = client.put(
            "/api/integrations/slack",
            headers=_auth_header(hr_tok),
            json={
                "config": {
                    "bot_token": "xoxb-secret-test-slack-123",
                    "default_channel": "#hr-onboarding",
                    "notifications_enabled": True,
                }
            },
        )
        assert slack_save.status_code == 200
        assert slack_save.json()["integration"]["connected"] is True
        assert "xoxb-secret-test-slack-123" not in str(slack_save.json())

        posted_msgs: list[dict] = []

        class FakeSlackResp:
            status_code = 200

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"ok": True, "channel": "#hr-onboarding", "ts": "1234.56"}

        def fake_slack_post(url: str, headers: dict, json: dict, timeout: float):
            posted_msgs.append({"url": url, "json": json})
            return FakeSlackResp()

        monkeypatch.setattr(slack_service.httpx, "post", fake_slack_post)

        # 1. Intern talks via Slack bot -> raises Jira ticket + triggers Slack notification
        intern_slack = client.post(
            "/api/bot/simulate",
            headers=_auth_header(intern_tok),
            json={
                "platform": "slack",
                "message": "I don't have Jira access, please raise a ticket",
                "mode": "intern",
            },
        )
        assert intern_slack.status_code == 200
        assert "TKT-" in intern_slack.json()["reply"]
        assert len(posted_msgs) == 1
        assert "Jira" in str(posted_msgs[0]["json"])

        # Intern CANNOT run HR mode via bot simulator
        denied = client.post(
            "/api/bot/simulate",
            headers=_auth_header(intern_tok),
            json={"platform": "slack", "message": "pending tickets", "mode": "hr_admin"},
        )
        assert denied.status_code == 403

        # 2. HR lists pending tickets via Slack command & resolves with Preview -> Confirm
        hr_list = client.post(
            "/api/bot/simulate",
            headers=_auth_header(hr_tok),
            json={"platform": "slack", "message": "pending tickets", "mode": "hr_admin"},
        ).json()
        assert hr_list["mode"] == "hr"
        tickets = hr_list["data"]["tickets"]
        assert len(tickets) == 1
        tkt_id = tickets[0]["id"]

        hr_prev = client.post(
            "/api/bot/simulate",
            headers=_auth_header(hr_tok),
            json={"platform": "slack", "message": f"resolve ticket {tkt_id}", "mode": "hr_admin"},
        ).json()
        assert hr_prev["preview"] is True
        assert hr_prev["confirm_command"] == f"confirm resolve ticket {tkt_id}"

        hr_done = client.post(
            "/api/bot/simulate",
            headers=_auth_header(hr_tok),
            json={"platform": "slack", "message": hr_prev["confirm_command"], "mode": "hr_admin"},
        ).json()
        assert "resolved" in hr_done["reply"].lower()

        # Verify persistent audit log captured slack_bot source
        logs = client.get("/api/audit-logs", headers=_auth_header(hr_tok)).json()["logs"]
        assert any(l["action"] == "resolve_ticket" and l["source"] == "slack_bot" for l in logs)

        # 3. Direct Slack Slash Command & Events endpoints work cleanly
        slash = client.post(
            "/api/bot/slack/commands",
            data={"text": "overview", "company_id": cid, "role": "hr_admin"},
        )
        assert slash.status_code == 200
        assert "Kiran Bot" in slash.json()["text"]


def test_teams_notifications_on_ticket_and_leave(mongo_test_env: str, monkeypatch: pytest.MonkeyPatch):
    from backend import teams_service
    from backend.tools import tool_apply_intern_leave

    with TestClient(app) as client:
        hr_reg = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "TeamsCo",
                "admin_name": "Teams HR",
                "email": "hr@teamsco.dev",
                "password": "Password123!",
            },
        ).json()
        hr_tok = hr_reg["token"]
        cid = hr_reg["company"]["company_id"]

        intern_obj = client.post(
            "/api/interns",
            headers=_auth_header(hr_tok),
            json={"name": "Neha Teams", "email": "neha@teamsco.dev", "role": "frontend", "manager_name": "Lead"},
        ).json()["intern"]
        intern_id = intern_obj["id"]

        # Save encrypted Microsoft Teams Workflows webhook
        fake_webhook = "https://prod-01.westus.logic.azure.com:443/workflows/secret-123/triggers/manual/paths/invoke"
        save_res = client.put(
            "/api/integrations/teams",
            headers=_auth_header(hr_tok),
            json={
                "config": {
                    "channel_name": "HR Onboarding",
                    "webhook_url": fake_webhook,
                    "notifications_enabled": True,
                }
            },
        )
        assert save_res.status_code == 200
        assert save_res.json()["integration"]["connected"] is True
        assert fake_webhook not in str(save_res.json())

        teams_posts: list[dict] = []

        class FakeTeamsResp:
            status_code = 202

            def raise_for_status(self) -> None:
                return None

        def fake_teams_post(url: str, headers: dict, json: dict, timeout: float):
            teams_posts.append({"url": url, "json": json})
            return FakeTeamsResp()

        monkeypatch.setattr(teams_service.httpx, "post", fake_teams_post)

        # 1. Ticket creation fires Adaptive Card notification to Teams
        tkt_res = client.post(
            "/api/tickets",
            headers=_auth_header(hr_tok),
            json={
                "intern_id": intern_id,
                "system_name": "Figma",
                "reason": "UI wireframes",
                "priority": "high",
            },
        )
        assert tkt_res.status_code == 201
        assert tkt_res.json()["teams_notification"]["sent"] is True
        assert len(teams_posts) == 1
        assert teams_posts[0]["json"]["type"] == "message"
        assert "Figma" in str(teams_posts[0]["json"])

        # 2. Leave request also fires notification to Teams
        leave_res = tool_apply_intern_leave(
            intern_id=intern_id,
            leave_date="2026-12-20",
            leave_type="casual",
            reason="Family event",
            company_id=cid,
        )
        assert leave_res["ok"] is True
        assert leave_res["teams_notification"]["sent"] is True
        assert len(teams_posts) == 2
        assert "Family event" in str(teams_posts[1]["json"])


def test_hr_only_teams_meeting_and_direct_email_without_ics(
    mongo_test_env: str, monkeypatch: pytest.MonkeyPatch
):
    from backend import teams_service, tools

    with TestClient(app) as client:
        hr_reg = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "MeetCo",
                "admin_name": "Meet HR",
                "email": "hr@meetco.dev",
                "password": "Password123!",
            },
        ).json()
        hr_tok = hr_reg["token"]

        intern_obj = client.post(
            "/api/interns",
            headers=_auth_header(hr_tok),
            json={
                "name": "Kabir Meet",
                "email": "kabir@meetco.dev",
                "role": "backend",
                "manager_name": "Arjun",
            },
        ).json()["intern"]
        intern_id = intern_obj["id"]

        client.post(
            "/api/auth/register-user",
            headers=_auth_header(hr_tok),
            json={
                "name": "Kabir Meet",
                "email": "kabir@meetco.dev",
                "password": "Password123!",
                "role": "intern",
                "intern_id": intern_id,
            },
        )
        intern_tok = client.post(
            "/api/auth/login", json={"email": "kabir@meetco.dev", "password": "Password123!"}
        ).json()["token"]

        # 1. Intern CANNOT organize meetings via HR endpoint or AI Chat
        denied = client.post(
            "/api/hr/actions/schedule-meeting",
            headers=_auth_header(intern_tok),
            json={
                "intern_id": intern_id,
                "topic": "Self meeting",
                "scheduled_date": "2026-12-22",
                "scheduled_time": "11:00 AM",
                "meet_link": "https://teams.microsoft.com/meet/test",
                "confirm": True,
            },
        )
        assert denied.status_code == 403

        chat_res = client.post(
            "/api/chat",
            headers=_auth_header(intern_tok),
            json={"intern_id": intern_id, "message": "Schedule a 1-on-1 check-in meeting tomorrow"},
        )
        assert chat_res.status_code == 200
        assert not any(tc["tool"] == "schedule_checkin_meeting" for tc in chat_res.json()["tool_calls"])
        assert "hr" in chat_res.json()["reply"].lower()

        # 2. Configure Default Teams Meet Link + Webhook and Email SMTP
        client.put(
            "/api/integrations/teams",
            headers=_auth_header(hr_tok),
            json={
                "config": {
                    "channel_name": "alerts",
                    "webhook_url": "https://prod-01.westus.logic.azure.com/workflows/abc/triggers/manual/paths/invoke",
                    "default_meet_link": "https://teams.microsoft.com/meet/99887766",
                    "notifications_enabled": True,
                }
            },
        )

        sent_emails: list[dict] = []
        teams_posts: list[dict] = []

        def fake_send_email(**kwargs):
            sent_emails.append(kwargs)
            return {"sent": True, "to": kwargs["to_email"], "subject": kwargs["subject"]}

        class FakeTeamsResp:
            status_code = 202

            def raise_for_status(self) -> None:
                return None

        monkeypatch.setattr(tools, "send_email_notification", fake_send_email)
        monkeypatch.setattr(teams_service.httpx, "post", lambda url, headers, json, timeout: (teams_posts.append(json), FakeTeamsResp())[1])

        # Preview first
        prev = client.post(
            "/api/hr/actions/schedule-meeting",
            headers=_auth_header(hr_tok),
            json={
                "intern_id": intern_id,
                "topic": "Week 1 Check-in",
                "scheduled_date": "2026-12-22",
                "scheduled_time": "11:30 AM",
                "confirm": False,
            },
        ).json()
        assert prev["ok"] is True
        assert prev["preview"] is True
        assert prev["meet_link"] == "https://teams.microsoft.com/meet/99887766"

        # Confirm & execute -> direct Teams link email (NO .ics!)
        done = client.post(
            "/api/hr/actions/schedule-meeting",
            headers=_auth_header(hr_tok),
            json={
                "intern_id": intern_id,
                "topic": "Week 1 Check-in",
                "scheduled_date": "2026-12-22",
                "scheduled_time": "11:30 AM",
                "confirm": True,
            },
        ).json()
        assert done["ok"] is True
        assert done["meeting"]["meet_link"] == "https://teams.microsoft.com/meet/99887766"
        assert done["email_notification"]["sent"] is True
        assert len(sent_emails) == 1
        assert sent_emails[0]["to_email"] == "kabir@meetco.dev"
        assert sent_emails[0]["ics_content"] is None
        assert "https://teams.microsoft.com/meet/99887766" in sent_emails[0]["body"]
        assert "https://teams.microsoft.com/meet/99887766" in sent_emails[0]["html_body"]
        assert len(teams_posts) == 1

        # Intern can view scheduled meeting read-only with Teams link
        intern_mtgs = client.get(f"/api/meetings/{intern_id}", headers=_auth_header(intern_tok)).json()["meetings"]
        assert len(intern_mtgs) == 1
        assert intern_mtgs[0]["meet_link"] == "https://teams.microsoft.com/meet/99887766"

        # 3. HR can schedule 1-on-1 Teams meeting directly via Slack Bot (Preview -> Confirm -> Direct Email)
        slack_prev = client.post(
            "/api/bot/simulate",
            headers=_auth_header(hr_tok),
            json={
                "platform": "slack",
                "mode": "hr_admin",
                "message": (
                    f"schedule meeting {intern_id} | 2026-12-25 | 03:30 PM | "
                    "Code Review Sync | https://teams.microsoft.com/meet/slackbot123 | custom@meetco.dev"
                ),
            },
        ).json()
        assert slack_prev["ok"] is True
        assert slack_prev["preview"] is True
        assert slack_prev["confirm_command"].startswith("confirm schedule meeting")

        slack_exec = client.post(
            "/api/bot/simulate",
            headers=_auth_header(hr_tok),
            json={
                "platform": "slack",
                "mode": "hr_admin",
                "message": slack_prev["confirm_command"],
            },
        ).json()
        assert slack_exec["ok"] is True
        assert "1-on-1 Teams Meeting Scheduled" in slack_exec["reply"]
        assert sent_emails[-1]["to_email"] == "custom@meetco.dev"
        assert sent_emails[-1]["ics_content"] is None
        assert "https://teams.microsoft.com/meet/slackbot123" in sent_emails[-1]["body"]

        slack_list = client.post(
            "/api/bot/simulate",
            headers=_auth_header(hr_tok),
            json={"platform": "slack", "mode": "hr_admin", "message": "meetings"},
        ).json()
        assert len(slack_list["data"]["meetings"]) == 2

        hr_analytics = client.get("/api/analytics", headers=_auth_header(hr_tok)).json()
        assert hr_analytics["kpis"]["scheduled_meetings"] == 2
        assert hr_analytics["kpis"]["interns_pending_meeting"] == 0


def test_signup_with_role_hr_or_intern(mongo_test_env: str):
    with TestClient(app) as client:
        # 1. HR Admin creates company workspace
        hr_res = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "Hosho Digital",
                "admin_name": "Shivi",
                "email": "shivi@hosho.dev",
                "password": "Password123!",
                "role": "hr_admin",
            },
        )
        assert hr_res.status_code == 201
        hr_data = hr_res.json()
        assert hr_data["user"]["role"] == "hr_admin"
        cid = hr_data["company"]["company_id"]
        assert cid == "hosho-digital"

        # 2. Intern signs up with Role=intern for the same company -> gets intern_id + checklist!
        int_res = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "Hosho Digital",
                "admin_name": "Aanya Intern",
                "email": "aanya@hosho.dev",
                "password": "Password123!",
                "role": "intern",
                "intern_track": "frontend",
            },
        )
        assert int_res.status_code == 201
        int_data = int_res.json()
        assert int_data["company"]["company_id"] == cid
        assert int_data["user"]["role"] == "intern"
        assert int_data["user"]["intern_id"] is not None
        assert int_data["user"]["manager_name"] is None

        # Intern can immediately fetch own checklist and cannot access HR analytics
        int_tok = int_data["token"]
        cl = client.get(f"/api/checklist/{int_data['user']['intern_id']}", headers=_auth_header(int_tok))
        assert cl.status_code == 200
        assert len(cl.json()["items"]) >= 5
        assert client.get("/api/analytics", headers=_auth_header(int_tok)).status_code == 403

        # 3. DevOps department pill signup gets dedicated DevOps checklist
        devops_res = client.post(
            "/api/auth/register-company",
            json={
                "company_name": "hosho-digital",
                "admin_name": "Rohan DevOps",
                "email": "rohan@hosho.dev",
                "password": "Password123!",
                "role": "intern",
                "intern_track": "devops",
            },
        )
        assert devops_res.status_code == 201
        devops_id = devops_res.json()["user"]["intern_id"]
        devops_cl = client.get(
            f"/api/checklist/{devops_id}",
            headers=_auth_header(devops_res.json()["token"]),
        ).json()
        assert any("Docker" in item["title"] for item in devops_cl["items"])
