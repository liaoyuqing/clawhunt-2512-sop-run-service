"""Request-scoped dependencies: database session and employee identity."""

from __future__ import annotations

import uuid
from typing import Iterator

from fastapi import Request
from sqlalchemy.orm import Session, sessionmaker

from app.identity import IdentityVerifier


def get_session(request: Request) -> Iterator[Session]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    session = factory()
    try:
        yield session
    finally:
        session.close()


def require_employee_id(request: Request) -> uuid.UUID:
    """Trust the employee id only after the gateway assertion signature verifies."""

    verifier: IdentityVerifier = request.app.state.identity_verifier
    return verifier.verify(
        method=request.method,
        path=request.url.path,
        employee_id=request.headers.get("X-Employee-Id"),
        timestamp=request.headers.get("X-Identity-Timestamp"),
        nonce=request.headers.get("X-Identity-Nonce"),
        signature=request.headers.get("X-Identity-Signature"),
    )
