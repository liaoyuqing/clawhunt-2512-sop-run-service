"""Contract test for the real CRM adapter (S2-CRM integration point)."""

from __future__ import annotations

import uuid

import httpx
import pytest

from app.crm import HttpCrmGateway
from app.errors import BizObjectNotFound
from tests.constants import (
    BIZ_OBJECT_TYPE,
    EMPLOYEE_ID,
    OBJECT_A_ID,
    ORG_ID,
    SITE_A_ID,
)

SERVICE_TOKEN = "fixture-service-token"


def _handler(seen: list[httpx.Request]):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == f"/internal/v1/employees/{EMPLOYEE_ID}":
            return httpx.Response(
                200, json={"id": str(EMPLOYEE_ID), "org_id": str(ORG_ID), "name": "测试销售"}
            )
        if path == f"/internal/v1/biz-objects/{BIZ_OBJECT_TYPE}/{OBJECT_A_ID}":
            return httpx.Response(
                200,
                json={
                    "id": str(OBJECT_A_ID),
                    "org_id": str(ORG_ID),
                    "site_id": str(SITE_A_ID),
                    "object_type": BIZ_OBJECT_TYPE,
                    "title": "虚构会员企业甲",
                },
            )
        if path.endswith("/permissions:check"):
            return httpx.Response(200, json={"allowed": True})
        if path.endswith("/timeline"):
            return httpx.Response(201, json={"entry_id": str(uuid.uuid4())})
        return httpx.Response(404, json={"error": "not found"})

    return handle


@pytest.fixture()
def gateway() -> tuple[HttpCrmGateway, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    client = httpx.Client(
        transport=httpx.MockTransport(_handler(seen)), base_url="https://crm.internal.example"
    )
    return (
        HttpCrmGateway(
            base_url="https://crm.internal.example",
            service_token=SERVICE_TOKEN,
            client=client,
        ),
        seen,
    )


def test_adapter_reads_employee_and_object(gateway) -> None:
    adapter, seen = gateway
    employee = adapter.get_employee(EMPLOYEE_ID)
    assert employee.org_id == ORG_ID

    biz_object = adapter.get_object(
        org_id=ORG_ID, object_type=BIZ_OBJECT_TYPE, object_id=OBJECT_A_ID
    )
    assert biz_object.site_id == SITE_A_ID

    assert adapter.can_view(employee_id=EMPLOYEE_ID, biz_object=biz_object) is True
    entry = adapter.append_timeline(
        org_id=ORG_ID,
        biz_object=biz_object,
        actor_id=EMPLOYEE_ID,
        kind="sop_started",
        title="启动 SOP",
        body="启动 SOP：会员入驻 SOP（模板版本 v3）",
    )
    assert entry.kind == "sop_started"

    for request in seen:
        assert request.headers["X-CRM-Service-Token"] == SERVICE_TOKEN
    org_scoped = [request for request in seen if "/biz-objects/" in request.url.path]
    assert org_scoped
    assert all(request.headers["X-Org-Id"] == str(ORG_ID) for request in org_scoped)


def test_adapter_maps_missing_object_to_domain_error(gateway) -> None:
    adapter, _ = gateway
    with pytest.raises(BizObjectNotFound):
        adapter.get_object(
            org_id=ORG_ID, object_type=BIZ_OBJECT_TYPE, object_id=uuid.uuid4()
        )
