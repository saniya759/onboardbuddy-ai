"""GitHub REST API helper for OnboardBuddy AI.

Uses official GitHub REST API v2022-11-28 endpoints:
- GET  /users/{username}           -> resolve user ID
- POST /orgs/{org}/invitations     -> requires Org Members:write (fine-grained) or admin:org (classic)
- POST /repos/{owner}/{repo}/issues -> requires Repo Issues:write (fine-grained) or repo/public_repo (classic)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GITHUB_API_BASE = "https://api.github.com"


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "OnboardBuddy-AI",
    }


def _safe_json(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def invite_to_github_org(
    github_username: str,
    token_override: str | None = None,
    org_override: str | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Invite a GitHub user to GITHUB_ORG via POST /orgs/{org}/invitations."""
    token = (token_override or "").strip()
    org = (org_override or "").strip()
    cid = (company_id or "").strip() or ("default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else "")
    if not (token and org) and cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("github", company_id=cid)
        token = token or str(cfg.get("token") or "").strip()
        org = org or str(cfg.get("org") or "").strip()
    if not (token and org) and (not company_id or company_id == "default"):
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        token = token or (os.getenv("GITHUB_TOKEN") or "").strip()
        org = org or (os.getenv("GITHUB_ORG") or "").strip()

    if not token or not org:
        return {
            "ok": False,
            "invited": False,
            "skipped": True,
            "reason": "GitHub is not configured (connect GitHub in Settings or set GITHUB_TOKEN/GITHUB_ORG in .env).",
        }

    username = (github_username or "").strip().lstrip("@")
    if not username:
        return {"ok": False, "invited": False, "error": "github_username cannot be empty."}

    headers = _github_headers(token)
    try:
        with httpx.Client(timeout=15.0) as client:
            user_resp = client.get(f"{GITHUB_API_BASE}/users/{username}", headers=headers)
            if user_resp.status_code == 404:
                return {"ok": False, "invited": False, "error": f"GitHub user '{username}' not found."}
            if user_resp.status_code == 401:
                return {"ok": False, "invited": False, "error": "GitHub authentication failed (401). Check GITHUB_TOKEN."}
            if user_resp.status_code == 403:
                return {
                    "ok": False,
                    "invited": False,
                    "error": "GitHub API access denied (403) while looking up user. Check token or rate limit.",
                }
            if user_resp.status_code >= 400:
                msg = _safe_json(user_resp).get("message", f"HTTP {user_resp.status_code}")
                return {"ok": False, "invited": False, "error": f"GitHub user lookup failed: {msg}"}

            user_id = _safe_json(user_resp).get("id")
            if not user_id:
                return {"ok": False, "invited": False, "error": f"Could not resolve numeric ID for '{username}'."}

            inv_resp = client.post(
                f"{GITHUB_API_BASE}/orgs/{org}/invitations",
                headers=headers,
                json={"invitee_id": user_id, "role": "direct_member"},
            )
    except Exception as exc:
        return {"ok": False, "invited": False, "error": f"GitHub API request failed: {exc}"}

    data = _safe_json(inv_resp)
    if inv_resp.status_code == 201:
        return {
            "ok": True,
            "invited": True,
            "org": org,
            "username": username,
            "invitation_id": data.get("id"),
            "role": data.get("role", "direct_member"),
        }
    if inv_resp.status_code == 422:
        detail = str(data.get("message", "")) + " " + str(data.get("errors", ""))
        if "member" in detail.lower() or "invit" in detail.lower() or "already" in detail.lower():
            return {
                "ok": False,
                "invited": False,
                "already_member": True,
                "error": f"User '{username}' is already a member of '{org}' or already has a pending invitation.",
            }
        return {"ok": False, "invited": False, "error": f"GitHub validation failed (422): {data.get('message', 'Unprocessable entity')}"}
    if inv_resp.status_code == 403:
        return {
            "ok": False,
            "invited": False,
            "error": (
                f"Permission denied (403) inviting '{username}' to '{org}'. "
                "GITHUB_TOKEN needs org 'Members: write' (fine-grained) or 'admin:org' (classic), "
                "and the token owner must be an organization owner."
            ),
        }
    if inv_resp.status_code == 404:
        return {"ok": False, "invited": False, "error": f"GitHub organization '{org}' not found or token lacks access."}
    if inv_resp.status_code == 401:
        return {"ok": False, "invited": False, "error": "GitHub authentication failed (401). Check GITHUB_TOKEN."}

    return {
        "ok": False,
        "invited": False,
        "error": f"GitHub invitation failed ({inv_resp.status_code}): {data.get('message', 'Unknown error')}",
    }


def create_github_issue(
    repo: str,
    title: str,
    body: str = "",
    token_override: str | None = None,
    org_override: str | None = None,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Create a GitHub issue via POST /repos/{owner}/{repo}/issues."""
    token = (token_override or "").strip()
    org = (org_override or "").strip()
    cid = (company_id or "").strip() or ("default" if os.getenv("DB_BACKEND", "mongodb").lower() != "sqlite" else "")
    if not (token and org) and cid:
        from backend.integrations_service import get_provider_config

        cfg = get_provider_config("github", company_id=cid)
        token = token or str(cfg.get("token") or "").strip()
        org = org or str(cfg.get("org") or "").strip()
    if not (token and org) and (not company_id or company_id == "default"):
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        token = token or (os.getenv("GITHUB_TOKEN") or "").strip()
        org = org or (os.getenv("GITHUB_ORG") or "").strip()

    if not token:
        return {
            "ok": False,
            "created": False,
            "skipped": True,
            "reason": "GitHub is not configured (connect GitHub in Settings or set GITHUB_TOKEN in .env).",
        }

    clean_repo = (repo or "").strip()
    if not clean_repo:
        return {"ok": False, "created": False, "error": "Repository name cannot be empty."}

    if "/" in clean_repo:
        owner, repo_name = clean_repo.split("/", 1)
        owner, repo_name = owner.strip(), repo_name.strip()
    else:
        if not org:
            return {
                "ok": False,
                "created": False,
                "skipped": True,
                "reason": "GITHUB_ORG is not configured in .env (pass 'owner/repo' or set GITHUB_ORG).",
            }
        owner, repo_name = org, clean_repo

    clean_title = (title or "").strip()
    if not clean_title:
        return {"ok": False, "created": False, "error": "Issue title cannot be empty."}

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo_name}/issues",
                headers=_github_headers(token),
                json={"title": clean_title, "body": (body or "").strip()},
            )
    except Exception as exc:
        return {"ok": False, "created": False, "error": f"GitHub API request failed: {exc}"}

    data = _safe_json(resp)
    if resp.status_code == 201:
        return {
            "ok": True,
            "created": True,
            "repo": f"{owner}/{repo_name}",
            "issue_number": data.get("number"),
            "title": data.get("title"),
            "html_url": data.get("html_url"),
        }
    if resp.status_code == 404:
        return {"ok": False, "created": False, "error": f"Repository '{owner}/{repo_name}' not found or token lacks access."}
    if resp.status_code in {403, 410}:
        return {
            "ok": False,
            "created": False,
            "error": (
                f"Permission denied ({resp.status_code}) on '{owner}/{repo_name}'. "
                "GITHUB_TOKEN needs 'Issues: write' (fine-grained) or 'repo'/'public_repo' scope (classic)."
            ),
        }
    if resp.status_code == 401:
        return {"ok": False, "created": False, "error": "GitHub authentication failed (401). Check GITHUB_TOKEN."}

    return {
        "ok": False,
        "created": False,
        "error": f"GitHub issue creation failed ({resp.status_code}): {data.get('message', 'Unknown error')}",
    }
