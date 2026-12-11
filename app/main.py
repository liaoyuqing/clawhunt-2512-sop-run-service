"""Application factory.

Run with a factory so importing this module never needs database credentials:

    uvicorn app.main:create_app --factory --port 8000
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes import router
from app.config import Settings
from app.crm import CrmGateway, build_crm
from app.db import create_engine_from_settings, create_session_factory
from app.errors import SopError
from app.identity import IdentityVerifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    crm: CrmGateway | None = None,
    engine: Engine | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = engine or create_engine_from_settings(settings)
    session_factory = session_factory or create_session_factory(engine)
    crm = crm or build_crm(settings)

    app = FastAPI(
        title="SOP Run Service",
        version="1.0.0",
        description="SOP instance creation, idempotent manual trigger and dependency-aware todos.",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.crm = crm
    app.state.identity_verifier = IdentityVerifier(
        secret=settings.identity_hmac_secret,
        session_factory=session_factory,
        max_skew_seconds=settings.identity_max_skew_seconds,
    )

    @app.exception_handler(SopError)
    async def sop_error_handler(request: Request, exc: SopError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": {
                    "code": exc.code,
                    "message": exc.message,
                    "context": exc.context,
                }
            },
        )

    app.include_router(router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict:
        return {"status": "ok", "environment": settings.environment, "crm_mode": settings.crm_mode}

    @app.get("/readyz", tags=["ops"])
    def readyz() -> dict:
        with session_factory() as session:
            session.execute(text("select 1"))
        return {"status": "ready"}

    logger.info(
        "sop run service configured (crm_mode=%s, identity_verification=%s)",
        settings.crm_mode,
        "on" if app.state.identity_verifier.configured else "off (fail closed)",
    )
    return app
