"""Behaviour beyond the four ACs: version selection, snapshot, timeline, concurrency."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
import inspect

from sqlalchemy import func, select

from app.models import SopRun, SopRunEvent, SopRunStep, SopTemplateStep
from app.services.runs import start_run, trigger_manual_run
from app.services.templates import load_lineage
from tests.constants import (
    BIZ_OBJECT_TYPE,
    EMPLOYEE_ID,
    OBJECT_A_ID,
    ORG_ID,
    TEMPLATE_CODE,
    auth_headers,
)
from tests.factories import seed_template


def _payload(code: str = TEMPLATE_CODE) -> dict:
    return {
        "template_code": code,
        "biz_object_type": BIZ_OBJECT_TYPE,
        "biz_object_id": str(OBJECT_A_ID),
    }


def _todo_names(client, run_id: str) -> list[str]:
    detail = client.get(
        f"/api/sop/runs/{run_id}",
        headers=auth_headers(method="GET", path=f"/api/sop/runs/{run_id}"),
    )
    assert detail.status_code == 200, detail.text
    return [todo["step_key"] for todo in detail.json()["todos"]]


def test_latest_published_version_is_selected(client, seeded) -> None:
    response = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    assert response.status_code == 201, response.text
    assert response.json()["template_version"] == 3


def test_snapshot_freezes_plan_after_template_edit(client, session_factory, seeded) -> None:
    run = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    run_id = run.json()["run_id"]

    with session_factory() as session:
        step = session.scalars(
            select(SopTemplateStep).where(
                SopTemplateStep.version_id == seeded.versions[3],
                SopTemplateStep.step_key == "collect_docs",
            )
        ).one()
        step.name = "改名后的步骤"
        session.commit()

    detail = client.get(
        f"/api/sop/runs/{run_id}",
        headers=auth_headers(method="GET", path=f"/api/sop/runs/{run_id}"),
    )
    plan = {item["step_key"]: item["name"] for item in detail.json()["plan"]}
    assert plan["collect_docs"] == "收集入会材料"

    completed = client.post(
        f"/api/sop/runs/{run_id}/steps/collect_docs/complete",
        headers=auth_headers(
            method="POST", path=f"/api/sop/runs/{run_id}/steps/collect_docs/complete"
        ),
    )
    assert completed.status_code == 200, completed.text
    assert [todo["name"] for todo in completed.json()["materialized"]] == ["审核入会材料"]


def test_start_run_writes_timeline_entry(client, crm, seeded) -> None:
    client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    entries = crm.timeline_for(OBJECT_A_ID)
    assert len(entries) == 1
    assert entries[0].kind == "sop_started"
    assert "启动 SOP" in entries[0].title
    assert entries[0].actor_id == EMPLOYEE_ID


def test_start_run_direct_call_requires_crm_and_writes_timeline(crm, seeded, session_factory) -> None:
    """Calling the instance-creation entry point directly still writes 「启动 SOP」."""

    # crm is a required keyword-only parameter: a trigger path cannot omit it.
    parameter = inspect.signature(start_run).parameters["crm"]
    assert parameter.default is inspect.Parameter.empty
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY

    with session_factory() as session:
        with session.begin():
            biz_object = crm.get_object(
                org_id=ORG_ID, object_type=BIZ_OBJECT_TYPE, object_id=OBJECT_A_ID
            )
            lineage = load_lineage(session, org_id=ORG_ID, code=TEMPLATE_CODE)
            result = start_run(
                session,
                lineage=lineage,
                biz_object=biz_object,
                site_id=biz_object.site_id,
                source="api",
                actor_id=EMPLOYEE_ID,
                crm=crm,
            )
            assert result.reused is False
            assert result.run.source == "api"

    entries = crm.timeline_for(OBJECT_A_ID)
    assert len(entries) == 1
    assert entries[0].kind == "sop_started"
    assert entries[0].title == "启动 SOP"
    assert entries[0].actor_id == EMPLOYEE_ID


def test_timeline_outage_does_not_lose_the_run(client, crm, session_factory, seeded) -> None:
    crm.fail_timeline = True
    response = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    assert response.status_code == 201, response.text
    run_id = uuid.UUID(response.json()["run_id"])

    with session_factory() as session:
        events = session.scalars(
            select(SopRunEvent.event_type).where(SopRunEvent.run_id == run_id)
        ).all()
    assert "run_started" in events
    assert "timeline_write_failed" in events


def test_dependency_chain_materializes_progressively(client, session_factory, seeded) -> None:
    run = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    run_id = run.json()["run_id"]
    assert _todo_names(client, run_id) == ["collect_docs"]

    first = client.post(
        f"/api/sop/runs/{run_id}/steps/collect_docs/complete",
        headers=auth_headers(
            method="POST", path=f"/api/sop/runs/{run_id}/steps/collect_docs/complete"
        ),
    )
    assert [todo["step_key"] for todo in first.json()["materialized"]] == ["review_docs"]
    assert first.json()["pending_count"] == 1

    second = client.post(
        f"/api/sop/runs/{run_id}/steps/review_docs/complete",
        headers=auth_headers(
            method="POST", path=f"/api/sop/runs/{run_id}/steps/review_docs/complete"
        ),
    )
    assert [todo["step_key"] for todo in second.json()["materialized"]] == ["sign_contract"]

    third = client.post(
        f"/api/sop/runs/{run_id}/steps/sign_contract/complete",
        headers=auth_headers(
            method="POST", path=f"/api/sop/runs/{run_id}/steps/sign_contract/complete"
        ),
    )
    assert [todo["step_key"] for todo in third.json()["materialized"]] == ["provision_space"]

    last = client.post(
        f"/api/sop/runs/{run_id}/steps/provision_space/complete",
        headers=auth_headers(
            method="POST", path=f"/api/sop/runs/{run_id}/steps/provision_space/complete"
        ),
    )
    assert last.json()["run_status"] == "completed"
    assert last.json()["pending_count"] == 0

    with session_factory() as session:
        assert session.execute(select(func.count(SopRunStep.id))).scalar_one() == 4


def test_completing_a_step_twice_is_idempotent(client, seeded) -> None:
    run_id = client.post("/api/sop/runs", json=_payload(), headers=auth_headers()).json()["run_id"]
    first = client.post(
        f"/api/sop/runs/{run_id}/steps/collect_docs/complete",
        headers=auth_headers(
            method="POST", path=f"/api/sop/runs/{run_id}/steps/collect_docs/complete"
        ),
    )
    assert first.json()["already_completed"] is False
    second = client.post(
        f"/api/sop/runs/{run_id}/steps/collect_docs/complete",
        headers=auth_headers(
            method="POST", path=f"/api/sop/runs/{run_id}/steps/collect_docs/complete"
        ),
    )
    assert second.status_code == 200, second.text
    assert second.json()["already_completed"] is True
    assert second.json()["materialized"] == []


def test_concurrent_triggers_create_exactly_one_run(session_factory, crm, seeded) -> None:
    def worker(_: int) -> uuid.UUID:
        with session_factory() as session:
            with session.begin():
                result = trigger_manual_run(
                    session,
                    crm=crm,
                    employee_id=EMPLOYEE_ID,
                    template_code=TEMPLATE_CODE,
                    biz_object_type=BIZ_OBJECT_TYPE,
                    biz_object_id=OBJECT_A_ID,
                )
                return result.run.id

    with ThreadPoolExecutor(max_workers=6) as pool:
        run_ids = list(pool.map(worker, range(6)))

    assert len(set(run_ids)) == 1
    with session_factory() as session:
        assert session.execute(select(func.count(SopRun.id))).scalar_one() == 1


def test_unknown_template_returns_404(client, seeded) -> None:
    response = client.post("/api/sop/runs", json=_payload("sop.does_not_exist"), headers=auth_headers())
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "sop_template_not_found"


def test_template_without_published_version_returns_409(client, db) -> None:
    seed_template(db, published=(), drafts=(1,))
    response = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "no_published_version"


def test_unknown_business_object_returns_404(client, seeded) -> None:
    payload = _payload()
    payload["biz_object_id"] = str(uuid.uuid4())
    response = client.post("/api/sop/runs", json=payload, headers=auth_headers())
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "biz_object_not_found"


def test_missing_identity_assertion_returns_401(client, seeded) -> None:
    response = client.post("/api/sop/runs", json=_payload())
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "identity_assertion_missing"


def test_dependency_cycle_is_rejected_before_any_run_is_created(client, db) -> None:
    cyclic = [
        {"key": "a", "name": "A", "sequence": 1, "role": "sales", "due_hours": 1, "depends_on": ["b"]},
        {"key": "b", "name": "B", "sequence": 2, "role": "ops", "due_hours": 1, "depends_on": ["a"]},
    ]
    seed_template(db, published=(1,), drafts=(), steps=cyclic)
    response = client.post("/api/sop/runs", json=_payload(), headers=auth_headers())
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "template_graph_invalid"
