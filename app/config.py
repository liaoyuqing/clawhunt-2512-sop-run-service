"""Configuration is read from environment variables only (no secrets in code)."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    crm_mode: str = "stub"
    crm_base_url: str | None = None
    crm_service_token: str | None = None
    crm_timeout_seconds: float = 3.0
    crm_stub_seed_path: str | None = None
    environment: str = "local"
    identity_hmac_secret: str | None = None
    identity_max_skew_seconds: int = 300

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = (os.environ.get("SOP_DATABASE_URL") or "").strip()
        if not database_url:
            raise RuntimeError(
                "SOP_DATABASE_URL is required, e.g. postgresql+psycopg://user:<password>@<host>:5432/db"
            )
        crm_mode = (os.environ.get("SOP_CRM_MODE") or "stub").strip().lower()
        if crm_mode not in {"stub", "http"}:
            raise RuntimeError("SOP_CRM_MODE must be 'stub' or 'http'")
        base_url = (os.environ.get("SOP_CRM_BASE_URL") or "").strip() or None
        if crm_mode == "http" and not base_url:
            raise RuntimeError("SOP_CRM_BASE_URL is required when SOP_CRM_MODE=http")
        return cls(
            database_url=database_url,
            crm_mode=crm_mode,
            crm_base_url=base_url,
            crm_service_token=(os.environ.get("SOP_CRM_SERVICE_TOKEN") or "").strip() or None,
            crm_timeout_seconds=float(os.environ.get("SOP_CRM_TIMEOUT_SECONDS") or 3.0),
            crm_stub_seed_path=(os.environ.get("SOP_CRM_STUB_SEED_PATH") or "").strip() or None,
            environment=(os.environ.get("SOP_ENVIRONMENT") or "local").strip(),
            identity_hmac_secret=(os.environ.get("SOP_IDENTITY_HMAC_SECRET") or "").strip() or None,
            identity_max_skew_seconds=int(os.environ.get("SOP_IDENTITY_MAX_SKEW_SECONDS") or 300),
        )
