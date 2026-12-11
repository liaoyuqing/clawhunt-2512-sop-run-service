"""Fixed, purely fictional test fixtures. No real person or company data is used."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_A_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
SITE_B_ID = uuid.UUID("22222222-3333-4222-8222-222222222222")

EMPLOYEE_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
MANAGER_ID = uuid.UUID("44444444-4444-4444-8444-444444444444")
INTERN_ID = uuid.UUID("55555555-5555-4555-8555-555555555555")

OBJECT_A_ID = uuid.UUID("66666666-6666-4666-8666-666666666666")
OBJECT_B_ID = uuid.UUID("77777777-7777-4777-8777-777777777777")

BIZ_OBJECT_TYPE = "crm.account"
TEMPLATE_CODE = "sop.member_onboarding"

# Fictional secret used only by the test suite and the local evidence probe.
TEST_IDENTITY_SECRET = "test-identity-secret-2512"


def signed_headers(
    employee_id: uuid.UUID = EMPLOYEE_ID,
    *,
    method: str = "POST",
    path: str = "/api/sop/runs",
    timestamp: int | str | None = None,
    nonce: str | None = None,
    secret: str = TEST_IDENTITY_SECRET,
) -> dict[str, str]:
    """Build the gateway-style HMAC assertion for one request."""

    issued = str(int(time.time()) if timestamp is None else timestamp)
    used_nonce = nonce if nonce is not None else secrets.token_hex(16)
    canonical = f"{method.upper()}\n{path}\n{employee_id}\n{issued}\n{used_nonce}"
    signature = hmac.new(
        secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return {
        "X-Employee-Id": str(employee_id),
        "X-Identity-Timestamp": issued,
        "X-Identity-Nonce": used_nonce,
        "X-Identity-Signature": signature,
    }


def auth_headers(
    employee_id: uuid.UUID = EMPLOYEE_ID,
    *,
    method: str = "POST",
    path: str = "/api/sop/runs",
    timestamp: int | str | None = None,
    nonce: str | None = None,
    secret: str = TEST_IDENTITY_SECRET,
) -> dict[str, str]:
    """Backwards-compatible name used across the suite."""

    return signed_headers(
        employee_id,
        method=method,
        path=path,
        timestamp=timestamp,
        nonce=nonce,
        secret=secret,
    )
