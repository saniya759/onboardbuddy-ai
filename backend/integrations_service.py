"""Per-company encrypted integrations manager (GitHub, Slack, MS Teams, Gmail SMTP, Calendar)."""

from __future__ import annotations

import os
from typing import Any

from backend import database as db
from backend import mongo_db
from backend.crypto_utils import decrypt_dict, encrypt_dict, mask_secret

PROVIDERS: dict[str, list[str]] = {
    "github": ["token", "org"],
    "slack": ["bot_token", "default_channel", "notifications_enabled", "signing_secret"],
    "teams": [
        "webhook_url",
        "channel_name",
        "notifications_enabled",
        "default_meet_link",
        "graph_tenant_id",
        "graph_client_id",
        "graph_client_secret",
        "graph_organizer_email",
    ],
    "email": ["smtp_email", "smtp_app_password", "it_team_email", "manager_email"],
    "calendar": ["calendar_id", "enabled"],
}

SECRET_FIELDS = {"token", "bot_token", "signing_secret", "smtp_app_password", "webhook_url", "graph_client_secret"}


def _env_fallback_config(prov: str) -> dict[str, Any]:
    if prov == "github":
        return {
            "token": (os.getenv("GITHUB_TOKEN") or "").strip(),
            "org": (os.getenv("GITHUB_ORG") or "").strip(),
        }
    if prov == "slack":
        return {
            "bot_token": (os.getenv("SLACK_BOT_TOKEN") or "").strip(),
            "default_channel": (os.getenv("SLACK_DEFAULT_CHANNEL") or "").strip(),
            "notifications_enabled": (os.getenv("SLACK_NOTIFICATIONS_ENABLED") or "false").strip().lower()
            in {"1", "true", "yes", "on"},
            "signing_secret": (os.getenv("SLACK_SIGNING_SECRET") or "").strip(),
        }
    if prov == "teams":
        return {
            "webhook_url": (os.getenv("TEAMS_WEBHOOK_URL") or "").strip(),
            "channel_name": (os.getenv("TEAMS_CHANNEL_NAME") or "General").strip(),
            "notifications_enabled": (os.getenv("TEAMS_NOTIFICATIONS_ENABLED") or "false").strip().lower()
            in {"1", "true", "yes", "on"},
            "default_meet_link": (os.getenv("TEAMS_DEFAULT_MEET_LINK") or "").strip(),
            "graph_tenant_id": (os.getenv("TEAMS_GRAPH_TENANT_ID") or "").strip(),
            "graph_client_id": (os.getenv("TEAMS_GRAPH_CLIENT_ID") or "").strip(),
            "graph_client_secret": (os.getenv("TEAMS_GRAPH_CLIENT_SECRET") or "").strip(),
            "graph_organizer_email": (os.getenv("TEAMS_GRAPH_ORGANIZER_EMAIL") or "").strip(),
        }
    if prov == "email":
        return {
            "smtp_email": (os.getenv("SMTP_EMAIL") or "").strip(),
            "smtp_app_password": "".join((os.getenv("SMTP_APP_PASSWORD") or "").split()),
            "it_team_email": (os.getenv("IT_TEAM_EMAIL") or "").strip(),
            "manager_email": (os.getenv("MANAGER_EMAIL") or "").strip(),
        }
    if prov == "calendar":
        return {
            "calendar_id": (os.getenv("GOOGLE_CALENDAR_ID") or "primary").strip(),
            "enabled": bool((os.getenv("GOOGLE_CALENDAR_ID") or "").strip()),
        }
    return {}


def get_provider_config(
    provider: str,
    company_id: str | None = None,
    allow_env_fallback: bool = True,
) -> dict[str, Any]:
    """Return decrypted provider config for a company, merging .env secrets for default when blank in DB."""
    prov = provider.strip().lower()
    cid = (company_id or "").strip() or "default"

    db_cfg: dict[str, Any] = {}
    if db.use_mongodb():
        record = mongo_db.get_integration(cid, prov)
        if record and record.get("encrypted_config"):
            db_cfg = decrypt_dict(record["encrypted_config"])

    env_cfg = _env_fallback_config(prov) if (allow_env_fallback and cid == "default") else {}
    if not db_cfg:
        return env_cfg

    merged = dict(env_cfg)
    for k, v in db_cfg.items():
        if isinstance(v, bool):
            merged[k] = v
        elif v is not None and str(v).strip() != "":
            merged[k] = v
    return merged


def save_provider_config(
    company_id: str,
    provider: str,
    payload: dict[str, Any],
    updated_by: str = "",
) -> dict[str, Any]:
    if not db.use_mongodb():
        raise RuntimeError("Per-company integrations require MongoDB backend.")
    prov = provider.strip().lower()
    if prov not in PROVIDERS:
        raise ValueError(f"Unsupported provider '{prov}'. Expected one of {sorted(PROVIDERS)}.")

    existing_record = mongo_db.get_integration(company_id, prov)
    existing = decrypt_dict(existing_record["encrypted_config"]) if existing_record else {}

    merged: dict[str, Any] = {}
    for field in PROVIDERS[prov]:
        if field in payload and payload[field] is not None:
            val = payload[field]
            if isinstance(val, str):
                cleaned = val.strip()
                if field == "smtp_app_password":
                    cleaned = "".join(cleaned.split())
                # Keep existing secret if blank field was sent during UI update
                if field in SECRET_FIELDS and not cleaned and existing.get(field):
                    merged[field] = existing[field]
                else:
                    merged[field] = cleaned
            else:
                merged[field] = val
        elif field in existing:
            merged[field] = existing[field]

    meta: dict[str, Any] = {}
    if prov == "github":
        meta = {
            "org": merged.get("org", ""),
            "has_token": bool(merged.get("token")),
            "token_preview": mask_secret(merged.get("token")),
        }
    elif prov == "slack":
        meta = {
            "default_channel": merged.get("default_channel", ""),
            "notifications_enabled": bool(merged.get("notifications_enabled")),
            "has_token": bool(merged.get("bot_token")),
            "token_preview": mask_secret(merged.get("bot_token")),
            "has_signing_secret": bool(merged.get("signing_secret")),
        }
    elif prov == "teams":
        meta = _build_meta("teams", merged)
    elif prov == "email":
        meta = {
            "smtp_email": merged.get("smtp_email", ""),
            "it_team_email": merged.get("it_team_email", ""),
            "manager_email": merged.get("manager_email", ""),
            "has_password": bool(merged.get("smtp_app_password")),
            "password_preview": mask_secret(merged.get("smtp_app_password")),
        }
    elif prov == "calendar":
        meta = {
            "calendar_id": merged.get("calendar_id", "primary"),
            "enabled": bool(merged.get("enabled")),
        }

    encrypted = encrypt_dict(merged)
    saved = mongo_db.upsert_integration(
        company_id=company_id,
        provider=prov,
        encrypted_config=encrypted,
        meta=meta,
        updated_by=updated_by,
    )
    return {
        "provider": prov,
        "connected": _is_connected(prov, merged),
        "source": "database_encrypted",
        "meta": meta,
        "updated_by": saved["updated_by"],
        "updated_at": saved["updated_at"],
    }


def _is_connected(provider: str, cfg: dict[str, Any]) -> bool:
    if provider == "github":
        return bool(cfg.get("token") and cfg.get("org"))
    if provider == "slack":
        return bool(cfg.get("bot_token"))
    if provider == "teams":
        has_graph = bool(cfg.get("graph_tenant_id") and cfg.get("graph_client_id") and cfg.get("graph_client_secret"))
        return bool(cfg.get("webhook_url") or cfg.get("default_meet_link") or has_graph)
    if provider == "email":
        return bool(cfg.get("smtp_email") and cfg.get("smtp_app_password"))
    if provider == "calendar":
        return bool(cfg.get("enabled"))
    return False


def _build_meta(prov: str, cfg: dict[str, Any]) -> dict[str, Any]:
    if prov == "github":
        return {
            "org": cfg.get("org", ""),
            "has_token": bool(cfg.get("token")),
            "token_preview": mask_secret(cfg.get("token")),
        }
    if prov == "slack":
        return {
            "default_channel": cfg.get("default_channel", ""),
            "notifications_enabled": bool(cfg.get("notifications_enabled")),
            "has_token": bool(cfg.get("bot_token")),
            "token_preview": mask_secret(cfg.get("bot_token")),
            "has_signing_secret": bool(cfg.get("signing_secret")),
        }
    if prov == "teams":
        has_graph = bool(
            cfg.get("graph_tenant_id")
            and cfg.get("graph_client_id")
            and cfg.get("graph_client_secret")
            and cfg.get("graph_organizer_email")
        )
        return {
            "channel_name": cfg.get("channel_name", ""),
            "notifications_enabled": bool(cfg.get("notifications_enabled")),
            "has_webhook": bool(cfg.get("webhook_url")),
            "webhook_preview": mask_secret(cfg.get("webhook_url")),
            "default_meet_link": cfg.get("default_meet_link", ""),
            "graph_tenant_id": cfg.get("graph_tenant_id", ""),
            "graph_client_id": cfg.get("graph_client_id", ""),
            "graph_organizer_email": cfg.get("graph_organizer_email", ""),
            "has_graph_secret": bool(cfg.get("graph_client_secret")),
            "graph_configured": has_graph,
        }
    if prov == "email":
        return {
            "smtp_email": cfg.get("smtp_email", ""),
            "it_team_email": cfg.get("it_team_email", ""),
            "manager_email": cfg.get("manager_email", ""),
            "has_password": bool(cfg.get("smtp_app_password")),
            "password_preview": mask_secret(cfg.get("smtp_app_password")),
        }
    if prov == "calendar":
        return {
            "calendar_id": cfg.get("calendar_id", "primary"),
            "enabled": bool(cfg.get("enabled")),
        }
    return {}


def list_company_integrations(company_id: str) -> list[dict[str, Any]]:
    """Return masked status for all providers (never returns plaintext secrets)."""
    db_records = {}
    if db.use_mongodb():
        for rec in mongo_db.list_integrations(company_id):
            db_records[rec["provider"]] = rec

    items: list[dict[str, Any]] = []
    for prov in ("github", "slack", "teams", "email", "calendar"):
        rec = db_records.get(prov)
        cfg = get_provider_config(prov, company_id=company_id, allow_env_fallback=True)
        connected = _is_connected(prov, cfg)
        meta = _build_meta(prov, cfg)
        source = "database_encrypted" if rec else ("env_fallback" if connected else "not_configured")
        items.append(
            {
                "provider": prov,
                "connected": connected,
                "source": source,
                "meta": meta,
                "updated_by": rec.get("updated_by", "") if rec else "",
                "updated_at": rec.get("updated_at") if rec else None,
            }
        )
    return items
