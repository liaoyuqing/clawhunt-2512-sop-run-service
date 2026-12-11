"""Request-scoped dependencies: database session and employee identity."""

from __future__ import annotations

import uuid
from typing import Annotated, Iterator

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session, sessionmaker

from app.errors import EmployeeIdentityRequired


def get_session(request: Request) -> Iterator[Session]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    session = factory()
    try:
        yield session
    finally:
        session.close()


def require_employee_id(
    x_employee_id: Annotated[str | None, Header(alias="X-Employee-Id")] = None,
) -> uuid.UUID:
    if not x_employee_id:
        raise EmployeeIdentityRequired(
            "X-Employee-Id header is required (delegated identity from the platform gateway)"
        )
    try:
        return uuid.UUID(x_employee_id)
    except ValueError as exc:
        raise EmployeeIdentityRequired("X-Employee-Id must be a UUID") from exc
