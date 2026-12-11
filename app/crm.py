"""CRM boundary.

The SOP service needs four facts from the CRM work package (S2-CRM):
employee identity, business-object existence, object visibility for an employee, and
timeline writes. Two adapters implement the same port:

* StubCrm  - in-process fake used by tests and local development.
* HttpCrmGateway - real adapter for the S2-CRM service; endpoint contract is documented
  in README.md ("CRM integration contract").

No CRM SDK is imported, and no data leaves the deployment boundary: the HTTP adapter
only talks to the operator-configured internal base URL.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

import httpx

from app.config import Settings
from app.errors import BizObjectNotFound, CrmUnavailable, EmployeeUnknown

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Employee:
    id: uuid.UUID
    org_id: uuid.UUID
    name: str


@dataclass(frozen=True)
class BizObject:
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    object_type: str
    title: str


@dataclass(frozen=True)
class TimelineEntry:
    entry_id: uuid.UUID
    org_id: uuid.UUID
    biz_object_id: uuid.UUID
    actor_id: uuid.UUID
    kind: str
    title: str
    body: str
    occurred_at: datetime


class CrmGateway(Protocol):
    def get_employee(self, employee_id: uuid.UUID) -> Employee: ...

    def get_object(self, *, org_id: uuid.UUID, object_type: str, object_id: uuid.UUID) -> BizObject: ...

    def can_view(self, *, employee_id: uuid.UUID, biz_object: BizObject) -> bool: ...

    def append_timeline(
        self,
        *,
        org_id: uuid.UUID,
        biz_object: BizObject,
        actor_id: uuid.UUID,
        kind: str,
        title: str,
        body: str,
        occurred_at: datetime | None = None,
    ) -> TimelineEntry: ...


class StubCrm:
    """Deterministic fake CRM. Visibility is explicit: an employee sees an object only
    when listed in that object's viewer set (deny by default)."""

    def __init__(
        self,
        *,
        employees: list[Employee] | None = None,
        objects: list[BizObject] | None = None,
        viewers: dict[uuid.UUID, set[uuid.UUID]] | None = None,
        fail_timeline: bool = False,
    ) -> None:
        self._employees = {e.id: e for e in employees or []}
        self._objects = {(o.object_type, o.id): o for o in objects or []}
        self._viewers = {k: set(v) for k, v in (viewers or {}).items()}
        self.timeline: list[TimelineEntry] = []
        self.fail_timeline = fail_timeline

    def get_employee(self, employee_id: uuid.UUID) -> Employee:
        try:
            return self._employees[employee_id]
        except KeyError as exc:
            raise EmployeeUnknown("employee is not known to CRM", employee_id=str(employee_id)) from exc

    def get_object(self, *, org_id: uuid.UUID, object_type: str, object_id: uuid.UUID) -> BizObject:
        obj = self._objects.get((object_type, object_id))
        if obj is None or obj.org_id != org_id:
            raise BizObjectNotFound(
                "business object is not visible to this organization",
                object_type=object_type,
                object_id=str(object_id),
            )
        return obj

    def can_view(self, *, employee_id: uuid.UUID, biz_object: BizObject) -> bool:
        return employee_id in self._viewers.get(biz_object.id, set())

    def append_timeline(
        self,
        *,
        org_id: uuid.UUID,
        biz_object: BizObject,
        actor_id: uuid.UUID,
        kind: str,
        title: str,
        body: str,
        occurred_at: datetime | None = None,
    ) -> TimelineEntry:
        if self.fail_timeline:
            raise CrmUnavailable("stub CRM configured to fail timeline writes")
        entry = TimelineEntry(
            entry_id=uuid.uuid4(),
            org_id=org_id,
            biz_object_id=biz_object.id,
            actor_id=actor_id,
            kind=kind,
            title=title,
            body=body,
            occurred_at=occurred_at or datetime.now(timezone.utc),
        )
        self.timeline.append(entry)
        return entry

    def timeline_for(self, object_id: uuid.UUID) -> list[TimelineEntry]:
        return [entry for entry in self.timeline if entry.biz_object_id == object_id]


class HttpCrmGateway:
    """Adapter for S2-CRM. Every call is scoped to an organization via X-Org-Id."""

    def __init__(
        self,
        *,
        base_url: str,
        service_token: str | None = None,
        timeout_seconds: float = 3.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._headers = {"Accept": "application/json", "X-CRM-Client": "sop-run-service"}
        if service_token:
            self._headers["X-CRM-Service-Token"] = service_token
        self._client = client or httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout_seconds, headers=self._headers
        )

    def _get(self, path: str, *, org_id: uuid.UUID) -> dict:
        try:
            response = self._client.get(
                path, headers={**self._headers, "X-Org-Id": str(org_id)}
            )
        except httpx.HTTPError as exc:  # pragma: no cover - network failure path
            raise CrmUnavailable("CRM request failed", path=path) from exc
        return self._decode(response, path)

    def _post(self, path: str, *, org_id: uuid.UUID, payload: dict) -> dict:
        try:
            response = self._client.post(
                path, json=payload, headers={**self._headers, "X-Org-Id": str(org_id)}
            )
        except httpx.HTTPError as exc:  # pragma: no cover - network failure path
            raise CrmUnavailable("CRM request failed", path=path) from exc
        return self._decode(response, path)

    @staticmethod
    def _decode(response: httpx.Response, path: str) -> dict:
        if response.status_code == 404:
            raise BizObjectNotFound("CRM object not found", path=path)
        if response.status_code >= 500:
            raise CrmUnavailable("CRM is unavailable", path=path, status=response.status_code)
        if response.status_code >= 400:
            raise CrmUnavailable("CRM rejected the request", path=path, status=response.status_code)
        try:
            return response.json()
        except ValueError as exc:
            raise CrmUnavailable("CRM returned a non-JSON body", path=path) from exc

    def get_employee(self, employee_id: uuid.UUID) -> Employee:
        try:
            response = self._client.get(
                f"/internal/v1/employees/{employee_id}", headers=dict(self._headers)
            )
        except httpx.HTTPError as exc:  # pragma: no cover - network failure path
            raise CrmUnavailable("CRM request failed") from exc
        if response.status_code == 404:
            raise EmployeeUnknown("employee is not known to CRM", employee_id=str(employee_id))
        data = self._decode(response, f"/employees/{employee_id}")
        return Employee(id=uuid.UUID(data["id"]), org_id=uuid.UUID(data["org_id"]), name=data["name"])

    def get_object(self, *, org_id: uuid.UUID, object_type: str, object_id: uuid.UUID) -> BizObject:
        data = self._get(f"/internal/v1/biz-objects/{object_type}/{object_id}", org_id=org_id)
        return BizObject(
            id=uuid.UUID(data["id"]),
            org_id=uuid.UUID(data["org_id"]),
            site_id=uuid.UUID(data["site_id"]),
            object_type=data["object_type"],
            title=data.get("title") or "",
        )

    def can_view(self, *, employee_id: uuid.UUID, biz_object: BizObject) -> bool:
        data = self._post(
            f"/internal/v1/biz-objects/{biz_object.object_type}/{biz_object.id}/permissions:check",
            org_id=biz_object.org_id,
            payload={"employee_id": str(employee_id)},
        )
        return bool(data.get("allowed"))

    def append_timeline(
        self,
        *,
        org_id: uuid.UUID,
        biz_object: BizObject,
        actor_id: uuid.UUID,
        kind: str,
        title: str,
        body: str,
        occurred_at: datetime | None = None,
    ) -> TimelineEntry:
        occurred = occurred_at or datetime.now(timezone.utc)
        data = self._post(
            f"/internal/v1/biz-objects/{biz_object.object_type}/{biz_object.id}/timeline",
            org_id=org_id,
            payload={
                "kind": kind,
                "title": title,
                "body": body,
                "actor_id": str(actor_id),
                "occurred_at": occurred.isoformat(),
            },
        )
        return TimelineEntry(
            entry_id=uuid.UUID(data["entry_id"]),
            org_id=org_id,
            biz_object_id=biz_object.id,
            actor_id=actor_id,
            kind=kind,
            title=title,
            body=body,
            occurred_at=occurred,
        )


def build_crm(settings: Settings) -> CrmGateway:
    if settings.crm_mode == "http":
        return HttpCrmGateway(
            base_url=settings.crm_base_url or "",
            service_token=settings.crm_service_token,
            timeout_seconds=settings.crm_timeout_seconds,
        )
    if settings.crm_stub_seed_path:
        return _load_stub_seed(settings.crm_stub_seed_path)
    return StubCrm()


def _load_stub_seed(path: str) -> StubCrm:
    """Seed file for local development only. Example shape is documented in README."""

    with open(path, encoding="utf-8") as handle:
        raw = json.load(handle)
    employees = [
        Employee(id=uuid.UUID(item["id"]), org_id=uuid.UUID(item["org_id"]), name=item["name"])
        for item in raw.get("employees", [])
    ]
    objects = [
        BizObject(
            id=uuid.UUID(item["id"]),
            org_id=uuid.UUID(item["org_id"]),
            site_id=uuid.UUID(item["site_id"]),
            object_type=item["object_type"],
            title=item.get("title") or "",
        )
        for item in raw.get("objects", [])
    ]
    viewers = {
        uuid.UUID(object_id): {uuid.UUID(employee_id) for employee_id in employee_ids}
        for object_id, employee_ids in raw.get("viewers", {}).items()
    }
    return StubCrm(employees=employees, objects=objects, viewers=viewers)
