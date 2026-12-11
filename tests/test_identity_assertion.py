"""Signed identity assertion: unsigned, forged, stale and replayed calls are refused."""

from __future__ import annotations

import time

from sqlalchemy import func, select

from app.models import SopIdentityNonce
from tests.constants import (
    BIZ_OBJECT_TYPE,
    OBJECT_A_ID,
    TEMPLATE_CODE,
    auth_headers,
)


def _payload() -> dict:
    return {
        "template_code": TEMPLATE_CODE,
        "biz_object_type": BIZ_OBJECT_TYPE,
        "biz_object_id": str(OBJECT_A_ID),
    }


def test_identity_signature_required(client, seeded) -> None:
    """No signature header: the employee id is ignored and the call is refused."""

    headers = auth_headers()
    headers.pop("X-Identity-Signature")
    response = client.post("/api/sop/runs", json=_payload(), headers=headers)
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "identity_assertion_missing"


def test_identity_signature_invalid(client, seeded) -> None:
    """A tampered signature is rejected even when every header looks plausible."""

    headers = auth_headers()
    original = headers["X-Identity-Signature"]
    headers["X-Identity-Signature"] = ("0" if original[0] != "0" else "1") + original[1:]
    response = client.post("/api/sop/runs", json=_payload(), headers=headers)
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "identity_signature_invalid"


def test_identity_timestamp_expired(client, seeded) -> None:
    """An assertion outside the acceptance window is rejected even if signed."""

    headers = auth_headers(timestamp=int(time.time()) - 3600)
    response = client.post("/api/sop/runs", json=_payload(), headers=headers)
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "identity_timestamp_expired"


def test_identity_nonce_replayed(client, seeded, session_factory) -> None:
    """The same signed assertion cannot be used twice."""

    headers = auth_headers()
    first = client.post("/api/sop/runs", json=_payload(), headers=headers)
    assert first.status_code == 201, first.text
    second = client.post("/api/sop/runs", json=_payload(), headers=headers)
    assert second.status_code == 401, second.text
    assert second.json()["detail"]["code"] == "identity_nonce_replayed"

    with session_factory() as session:
        stored = session.execute(select(func.count(SopIdentityNonce.id))).scalar_one()
    assert stored == 1


def test_identity_secret_missing_fail_closed(client_without_identity_secret, seeded) -> None:
    """Without SOP_IDENTITY_HMAC_SECRET nothing is accepted, not even a signed call."""

    response = client_without_identity_secret.post(
        "/api/sop/runs", json=_payload(), headers=auth_headers()
    )
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "identity_secret_missing"
