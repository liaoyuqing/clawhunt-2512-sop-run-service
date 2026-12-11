"""The four acceptance criteria of ticket 2512, one test each (plus assertions)."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select

from app.models import SopRun
from tests.constants import (
    BIZ_OBJECT_TYPE,
    EMPLOYEE_ID,
    INTERN_ID,
    OBJECT_A_ID,
    OBJECT_B_ID,
    TEMPLATE_CODE,
    auth_headers,
)


def _payload(object_id: uuid.UUID = OBJECT_A_ID, code: str = TEMPLATE_CODE) -> dict:
    return {
        "template_code": code,
        "biz_object_type": BIZ_OBJECT_TYPE,
        "biz_object_id": str(object_id),
    }


def test_ac1_repeat_trigger_returns_same_run_id(client, session_factory, seeded) -> None:
    """AC1: repeated trigger for the same template and object returns one instance id."""

    first = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    assert first.status_code == 201, first.text
    second = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    assert second.status_code == 200, second.text

    assert first.json()["run_id"] == second.json()["run_id"]
    assert first.json()["reused"] is False
    assert second.json()["reused"] is True
    assert second.json()["template_version"] == 3

    with session_factory() as session:
        assert session.execute(select(func.count(SopRun.id))).scalar_one() == 1


def test_ac2_template_not_applicable_returns_422(client, session_factory, seeded) -> None:
    """AC2: a template scoped to another site is rejected with 422."""

    response = client.post("/api/sop/runs", json=_payload(OBJECT_B_ID), headers=auth_headers())
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "template_not_applicable"
    assert detail["context"]["template_code"] == TEMPLATE_CODE

    with session_factory() as session:
        assert session.execute(select(func.count(SopRun.id))).scalar_one() == 0


def test_ac3_only_dependency_free_steps_get_todos(client, session_factory, seeded) -> None:
    """AC3: only steps without predecessors are materialized as todos on creation."""

    response = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["todo_count"] == 1
    assert [todo["step_key"] for todo in body["todos"]] == ["collect_docs"]

    run_id = uuid.UUID(body["run_id"])
    with session_factory() as session:
        from app.models import SopRunStep

        keys = session.scalars(
            select(SopRunStep.step_key)
            .where(SopRunStep.run_id == run_id)
            .order_by(SopRunStep.sequence)
        ).all()
    assert keys == ["collect_docs"]


def test_ac4_employee_without_object_access_gets_403(client, session_factory, seeded) -> None:
    """AC4: an employee who cannot see the business object is rejected with 403."""

    response = client.post("/api/sop/runs", json=_payload(), headers=auth_headers(INTERN_ID))
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "biz_object_access_denied"

    with session_factory() as session:
        assert session.execute(select(func.count(SopRun.id))).scalar_one() == 0


def test_ac4_manager_can_trigger_for_visible_object(client, seeded) -> None:
    """Control case: an employee listed as viewer is allowed (the check is not blanket-deny)."""

    response = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    assert response.status_code == 201, response.text
    assert response.json()["source"] == "manual"
    assert response.json()["biz_object_id"] == str(OBJECT_A_ID)
