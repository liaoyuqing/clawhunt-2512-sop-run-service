"""Cryptographic verification of the caller identity assertion.

The platform gateway signs a short-lived assertion for the authenticated employee.
The service never trusts `X-Employee-Id` on its own: it accepts the employee id
only after the HMAC-SHA256 signature over the canonical request fields verifies.
Assertions are one-shot: a nonce is stored in `sop_identity_nonces` and a replay
inside the acceptance window is rejected by a unique constraint.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.errors import (
    IdentityAssertionMissing,
    IdentityNonceReplayed,
    IdentitySecretMissing,
    IdentitySignatureInvalid,
    IdentityTimestampExpired,
)
from app.models import SopIdentityNonce

logger = logging.getLogger(__name__)

DEFAULT_MAX_SKEW_SECONDS = 300
MIN_NONCE_HEX_CHARS = 32  # 16 random bytes
MAX_NONCE_HEX_CHARS = 128


class IdentityVerifier:
    """Verifies the signed identity assertion that the gateway injects.

    The constructor receives the secret from configuration. With no secret the
    verifier fails closed: every request is refused with `identity_secret_missing`.
    """

    def __init__(
        self,
        *,
        secret: str | None,
        session_factory: sessionmaker[Session],
        max_skew_seconds: int = DEFAULT_MAX_SKEW_SECONDS,
    ) -> None:
        cleaned = (secret or "").strip()
        self._secret: bytes | None = cleaned.encode("utf-8") if cleaned else None
        self._session_factory = session_factory
        self._max_skew_seconds = max(1, int(max_skew_seconds))
        if self._secret is None:
            logger.error(
                "SOP_IDENTITY_HMAC_SECRET is not configured; identity assertions "
                "cannot be verified and every request will be refused"
            )

    @property
    def configured(self) -> bool:
        return self._secret is not None

    def canonical_string(
        self,
        *,
        method: str,
        path: str,
        employee_id: uuid.UUID,
        timestamp: str,
        nonce: str,
    ) -> str:
        """The exact bytes the gateway signs: method, path, employee, time, nonce."""

        return f"{method.upper()}\n{path}\n{employee_id}\n{timestamp}\n{nonce}"

    def sign(
        self,
        *,
        method: str,
        path: str,
        employee_id: uuid.UUID,
        timestamp: str,
        nonce: str,
    ) -> str:
        """Used by tests and local tooling; the production signer is the gateway."""

        if self._secret is None:
            raise IdentitySecretMissing("identity signing is not configured")
        message = self.canonical_string(
            method=method, path=path, employee_id=employee_id, timestamp=timestamp, nonce=nonce
        ).encode("utf-8")
        return hmac.new(self._secret, message, hashlib.sha256).hexdigest()

    def verify(
        self,
        *,
        method: str,
        path: str,
        employee_id: str | None,
        timestamp: str | None,
        nonce: str | None,
        signature: str | None,
    ) -> uuid.UUID:
        """Return the verified employee id or raise a domain error.

        Order: configuration (503) -> well-formed assertion (401) -> freshness
        (401) -> signature (401) -> nonce replay (401). The business checks run
        later, in the route, so a malformed or forged assertion never reaches
        template or CRM lookups.
        """

        if self._secret is None:
            raise IdentitySecretMissing(
                "identity verification is not configured (SOP_IDENTITY_HMAC_SECRET)"
            )

        raw_employee = (employee_id or "").strip()
        raw_timestamp = (timestamp or "").strip()
        raw_nonce = (nonce or "").strip()
        raw_signature = (signature or "").strip()
        if not (raw_employee and raw_timestamp and raw_nonce and raw_signature):
            raise IdentityAssertionMissing(
                "X-Employee-Id, X-Identity-Timestamp, X-Identity-Nonce and "
                "X-Identity-Signature are all required"
            )

        try:
            parsed_employee = uuid.UUID(raw_employee)
        except ValueError as exc:
            raise IdentityAssertionMissing("X-Employee-Id must be a UUID") from exc
        try:
            issued_at_epoch = int(raw_timestamp)
        except ValueError as exc:
            raise IdentityAssertionMissing("X-Identity-Timestamp must be Unix seconds") from exc
        if not (MIN_NONCE_HEX_CHARS <= len(raw_nonce) <= MAX_NONCE_HEX_CHARS):
            raise IdentityAssertionMissing(
                f"X-Identity-Nonce must be {MIN_NONCE_HEX_CHARS}..{MAX_NONCE_HEX_CHARS} hex characters"
            )
        try:
            bytes.fromhex(raw_nonce)
        except ValueError as exc:
            raise IdentityAssertionMissing("X-Identity-Nonce must be hexadecimal") from exc

        now = datetime.now(timezone.utc)
        skew = abs(now.timestamp() - issued_at_epoch)
        if skew > self._max_skew_seconds:
            raise IdentityTimestampExpired(
                "identity assertion is outside the accepted time window",
                max_skew_seconds=self._max_skew_seconds,
            )

        expected = self.sign(
            method=method,
            path=path,
            employee_id=parsed_employee,
            timestamp=raw_timestamp,
            nonce=raw_nonce,
        )
        if not hmac.compare_digest(expected, raw_signature.lower()):
            raise IdentitySignatureInvalid("identity assertion signature does not match")

        self._consume_nonce(parsed_employee, raw_nonce, issued_at_epoch=issued_at_epoch)
        return parsed_employee

    def _consume_nonce(self, employee_id: uuid.UUID, nonce: str, *, issued_at_epoch: int) -> None:
        """Record the nonce; a conflicting insert means the assertion was replayed."""

        now = datetime.now(timezone.utc)
        issued_at = datetime.fromtimestamp(issued_at_epoch, tz=timezone.utc)
        expires_at = now + timedelta(seconds=self._max_skew_seconds * 2)
        with self._session_factory() as session:
            session.execute(delete(SopIdentityNonce).where(SopIdentityNonce.expires_at < now))
            statement = (
                pg_insert(SopIdentityNonce)
                .values(
                    id=uuid.uuid4(),
                    org_id=None,
                    site_id=None,
                    created_by=employee_id,
                    employee_id=employee_id,
                    nonce=nonce,
                    issued_at=issued_at,
                    expires_at=expires_at,
                )
                .on_conflict_do_nothing(index_elements=["nonce"])
                .returning(SopIdentityNonce.id)
            )
            inserted = session.execute(statement).scalar_one_or_none()
            session.commit()
        if inserted is None:
            raise IdentityNonceReplayed("identity assertion nonce has already been used")
