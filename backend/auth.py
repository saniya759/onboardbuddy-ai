"""Authentication, password hashing (PBKDF2), JWT tokens, and RBAC guards for OnboardBuddy AI."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import Depends, HTTPException, Request, status

from backend import database as db
from backend import mongo_db
from backend.constants import DEFAULT_COMPANY_ID

logger = logging.getLogger("onboardbuddy.auth")

VALID_ROLES = {"hr_admin", "manager", "intern"}
JWT_ALGORITHM = "HS256"
TOKEN_TTL_HOURS = 24
_EPHEMERAL_SECRET: str | None = None


def _get_jwt_secret() -> str:
    global _EPHEMERAL_SECRET
    env_secret = (os.getenv("JWT_SECRET") or "").strip()
    if env_secret:
        return env_secret
    if _EPHEMERAL_SECRET is None:
        _EPHEMERAL_SECRET = secrets.token_urlsafe(48)
        logger.warning(
            "JWT_SECRET not set in .env; using ephemeral in-memory secret. "
            "Set JWT_SECRET in .env to keep login sessions valid across restarts."
        )
    return _EPHEMERAL_SECRET


def is_auth_required() -> bool:
    """Enforce JWT auth on MongoDB runtime; allow legacy SQLite test mode unless AUTH_REQUIRED=true."""
    raw = (os.getenv("AUTH_REQUIRED") or "").strip().lower()
    if raw in {"true", "1", "yes"}:
        return True
    if raw in {"false", "0", "no"}:
        return False
    return db.use_mongodb()


def hash_password(password: str, iterations: int = 120_000) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iter_str, salt_hex, expected_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
    except (ValueError, TypeError):
        return False
    computed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(computed, expected)


def create_access_token(user: dict[str, Any]) -> str:
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(user["id"]),
        "email": user["email"],
        "name": user["name"],
        "company_id": user["company_id"],
        "role": user["role"],
        "intern_id": user.get("intern_id"),
        "manager_name": user.get("manager_name"),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=TOKEN_TTL_HOURS)).timestamp()),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(token, _get_jwt_secret(), algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please sign in again.",
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
        ) from exc


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": user.get("id"),
        "company_id": user.get("company_id"),
        "name": user.get("name"),
        "email": user.get("email"),
        "role": user.get("role"),
        "intern_id": user.get("intern_id"),
        "manager_name": user.get("manager_name"),
        "created_at": user.get("created_at"),
    }


def _extract_bearer_token(request: Request) -> str | None:
    header = request.headers.get("Authorization") or ""
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        return token or None
    return None


def _legacy_dev_user() -> dict[str, Any]:
    return {
        "id": 0,
        "company_id": DEFAULT_COMPANY_ID,
        "name": "Local Dev Admin",
        "email": "dev@local",
        "role": "hr_admin",
        "intern_id": None,
        "manager_name": None,
        "is_legacy_bypass": True,
    }


def get_current_user(request: Request) -> dict[str, Any]:
    token = _extract_bearer_token(request)
    if not token:
        if is_auth_required():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required. Please sign in at /login.",
            )
        return _legacy_dev_user()

    claims = decode_access_token(token)
    user_id = int(claims["sub"]) if str(claims.get("sub", "")).isdigit() else None
    if db.use_mongodb() and user_id is not None:
        user_doc = mongo_db.get_user_by_id(user_id)
        if not user_doc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account no longer exists.",
            )
        return public_user(user_doc)

    return {
        "id": user_id,
        "company_id": claims.get("company_id", DEFAULT_COMPANY_ID),
        "name": claims.get("name", ""),
        "email": claims.get("email", ""),
        "role": claims.get("role", "intern"),
        "intern_id": claims.get("intern_id"),
        "manager_name": claims.get("manager_name"),
    }


def require_roles(*allowed_roles: str):
    allowed = set(allowed_roles)

    def _checker(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        if user.get("role") not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Required role: {', '.join(sorted(allowed))}.",
            )
        return user

    return _checker


def can_access_intern(user: dict[str, Any], intern: dict[str, Any]) -> bool:
    """Enforce company + role-level access to a specific intern record."""
    if intern.get("company_id") and intern["company_id"] != user.get("company_id"):
        return False
    role = user.get("role")
    if role == "hr_admin":
        return True
    if role == "intern":
        return int(user.get("intern_id") or -1) == int(intern["id"])
    if role == "manager":
        mgr = (user.get("manager_name") or user.get("name") or "").strip().lower()
        return bool(mgr) and (intern.get("manager_name") or "").strip().lower() == mgr
    return False


def assert_intern_access(user: dict[str, Any], intern_id: int) -> dict[str, Any]:
    intern = db.get_intern(intern_id, company_id=user["company_id"])
    if not intern:
        raise HTTPException(status_code=404, detail=f"Intern {intern_id} not found.")
    if not can_access_intern(user, intern):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access this intern's data.",
        )
    return intern


def seed_default_demo_users() -> None:
    """Seed local demo accounts for the default company so all 3 roles can be tested right away."""
    if not db.use_mongodb():
        return
    if (os.getenv("SEED_DEMO_USERS") or "true").strip().lower() in {"false", "0", "no"}:
        return
    if mongo_db.count_users(DEFAULT_COMPANY_ID) > 0:
        return

    interns = mongo_db.get_all_interns(company_id=DEFAULT_COMPANY_ID)
    first_intern_id = interns[0]["id"] if interns else None

    demo_accounts = [
        ("Saniya HR Admin", "hr@onboardbuddy.dev", "HrDemo@2026", "hr_admin", None, None),
        ("Riya Patel", "riya@onboardbuddy.dev", "InternDemo@2026", "intern", first_intern_id, None),
    ]
    for name, email, pw, role, intern_id, mgr_name in demo_accounts:
        if mongo_db.get_user_by_email(email):
            continue
        mongo_db.create_user(
            company_id=DEFAULT_COMPANY_ID,
            name=name,
            email=email,
            password_hash=hash_password(pw),
            role=role,
            intern_id=intern_id,
            manager_name=mgr_name,
        )
