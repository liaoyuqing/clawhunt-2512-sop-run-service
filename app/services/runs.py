"""SOP run orchestration.

start_run(lineage, biz_object, site_id, source, actor_id, crm) is the single entry point for creating
instances. The crm gateway is required so that a started run always writes its
「启动 SOP」timeline entry. Concurrency safety does not depend on a Redis lock: a partial unique index
(uq_sop_runs_running_object) plus INSERT ... ON CONFLICT DO NOTHING guarantees that two
simultaneous triggers for the same template and object can only create one running row.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.crm import BizObject, CrmGateway
from app.errors import (
    BizObjectAccessDenied,
    CrmUnavailable,
    EmployeeUnknown,
    RunNotFound,
    RunNotRunning,
    RunStepNotFound,
    SiteMismatch,
)
from app.models import SopRun, SopRunEvent, SopRunStep
from app.services.templates import (
    ResolvedTemplate,
    TemplateLineage,
    build_snapshot,
    load_lineage,
    resolve_published_version,
)

ACTIVE_STEP_STATUSES = ("pending", "in_progress")
CLOSED_STEP_STATUSES = ("done", "skipped", "cancelled")


@dataclass(frozen=True)
class StartRunResult:
    run: SopRun
    reused: bool
    todos: list[SopRunStep]


@dataclass(frozen=True)
class CompleteStepResult:
    run: SopRun
    completed_step: SopRunStep
    materialized: list[SopRunStep]
    already_completed: bool
    pending_count: int


def trigger_manual_run(
    session: Session,
    *,
    crm: CrmGateway,
    employee_id: uuid.UUID,
    template_code: str,
    biz_object_type: str,
    biz_object_id: uuid.UUID,
) -> StartRunResult:
    """Manual trigger used by POST /api/sop/runs.

    Order matters: object existence (404) -> visibility (403) -> template (404) ->
    site applicability (422). A caller without access must never learn template state.
    """

    try:
        employee = crm.get_employee(employee_id)
    except EmployeeUnknown:
        raise

    biz_object = crm.get_object(
        org_id=employee.org_id, object_type=biz_object_type, object_id=biz_object_id
    )
    if not crm.can_view(employee_id=employee_id, biz_object=biz_object):
        raise BizObjectAccessDenied(
            "employee cannot access this business object",
            biz_object_type=biz_object_type,
            biz_object_id=str(biz_object_id),
        )

    lineage = load_lineage(session, org_id=employee.org_id, code=template_code)
    return start_run(
        session,
        lineage=lineage,
        biz_object=biz_object,
        site_id=biz_object.site_id,
        source="manual",
        actor_id=employee_id,
        crm=crm,
    )


def start_run(
    session: Session,
    *,
    lineage: TemplateLineage,
    biz_object: BizObject,
    site_id: uuid.UUID,
    source: str,
    actor_id: uuid.UUID,
    crm: CrmGateway,
) -> StartRunResult:
    """Create (or reuse) a run and append the 「启动 SOP」 timeline record.

    crm is a required keyword argument: every trigger path must provide the CRM
    gateway, so no caller can silently skip the object timeline write.
    """
    if biz_object.org_id != lineage.org_id:
        raise BizObjectAccessDenied(
            "business object belongs to another organization",
            biz_object_id=str(biz_object.id),
        )
    if biz_object.site_id != site_id:
        raise SiteMismatch(
            "business object does not belong to the requested site",
            site_id=str(site_id),
            object_site_id=str(biz_object.site_id),
        )

    existing = _find_running(
        session,
        org_id=lineage.org_id,
        template_id=lineage.id,
        object_type=biz_object.object_type,
        object_id=biz_object.id,
    )
    if existing is not None:
        _record_event(
            session,
            existing,
            "run_reused",
            {
                "reason": "running_instance_exists",
                "template_code": lineage.code,
                "biz_object_id": str(biz_object.id),
            },
            actor_id,
        )
        session.flush()
        return StartRunResult(run=existing, reused=True, todos=load_todos(session, existing.id))

    resolved = resolve_published_version(session, lineage=lineage, site_id=site_id)
    snapshot = build_snapshot(resolved, site_id=site_id, source=source)
    run_id = _insert_running_run(
        session,
        lineage=lineage,
        resolved=resolved,
        biz_object=biz_object,
        site_id=site_id,
        source=source,
        snapshot=snapshot,
        actor_id=actor_id,
    )
    if run_id is None:
        # Another transaction won the race between the existence check and the insert.
        existing = _find_running(
            session,
            org_id=lineage.org_id,
            template_id=lineage.id,
            object_type=biz_object.object_type,
            object_id=biz_object.id,
        )
        if existing is None:  # pragma: no cover - defensive
            raise RuntimeError("conflicting run is not visible after ON CONFLICT")
        _record_event(
            session,
            existing,
            "run_reused",
            {"reason": "concurrent_insert_conflict", "template_code": lineage.code},
            actor_id,
        )
        session.flush()
        return StartRunResult(run=existing, reused=True, todos=load_todos(session, existing.id))

    run = session.get(SopRun, run_id)
    if run is None:  # pragma: no cover - defensive
        raise RuntimeError("inserted run cannot be reloaded")

    materialized = _materialize_ready_steps(session, run=run, actor_id=actor_id)
    _record_event(
        session,
        run,
        "run_started",
        {
            "template_version": resolved.version_no,
            "source": source,
            "root_steps": list(resolved.root_keys),
            "materialized": [row.step_key for row in materialized],
        },
        actor_id,
    )
    session.flush()

    try:
        crm.append_timeline(
            org_id=run.org_id,
            biz_object=biz_object,
            actor_id=actor_id,
            kind="sop_started",
            title="启动 SOP",
            body=f"启动 SOP：{lineage.name}（模板版本 v{resolved.version_no}）",
        )
    except CrmUnavailable as exc:
        # The run is durable even when CRM is down; the failure is auditable and the
        # caller can retry the timeline sync. Losing an SOP instance is worse.
        _record_event(
            session,
            run,
            "timeline_write_failed",
            {"error": str(exc), "kind": "sop_started"},
            actor_id,
        )
        session.flush()

    return StartRunResult(run=run, reused=False, todos=load_todos(session, run.id))


def _insert_running_run(
    session: Session,
    *,
    lineage: TemplateLineage,
    resolved: ResolvedTemplate,
    biz_object: BizObject,
    site_id: uuid.UUID,
    source: str,
    snapshot: dict,
    actor_id: uuid.UUID,
) -> uuid.UUID | None:
    statement = (
        pg_insert(SopRun)
        .values(
            id=uuid.uuid4(),
            org_id=lineage.org_id,
            site_id=site_id,
            created_by=actor_id,
            template_id=lineage.id,
            template_version_id=resolved.version_id,
            biz_object_type=biz_object.object_type,
            biz_object_id=biz_object.id,
            status="running",
            source=source,
            snapshot=snapshot,
            started_at=datetime.now(timezone.utc),
        )
        .on_conflict_do_nothing(
            index_elements=["org_id", "template_id", "biz_object_type", "biz_object_id"],
            index_where=text("status = 'running' AND deleted_at IS NULL"),
        )
        .returning(SopRun.id)
    )
    return session.execute(statement).scalar_one_or_none()


def _find_running(
    session: Session,
    *,
    org_id: uuid.UUID,
    template_id: uuid.UUID,
    object_type: str,
    object_id: uuid.UUID,
) -> SopRun | None:
    return session.scalars(
        select(SopRun)
        .where(
            SopRun.org_id == org_id,
            SopRun.template_id == template_id,
            SopRun.biz_object_type == object_type,
            SopRun.biz_object_id == object_id,
            SopRun.status == "running",
            SopRun.deleted_at.is_(None),
        )
        .order_by(SopRun.started_at.desc())
        .limit(1)
    ).one_or_none()


def load_todos(session: Session, run_id: uuid.UUID) -> list[SopRunStep]:
    return list(
        session.scalars(
            select(SopRunStep)
            .where(SopRunStep.run_id == run_id, SopRunStep.deleted_at.is_(None))
            .order_by(SopRunStep.sequence)
        ).all()
    )


def _materialize_ready_steps(
    session: Session, *, run: SopRun, actor_id: uuid.UUID
) -> list[SopRunStep]:
    """Create todos only for steps whose dependencies are all closed.

    The snapshot - not the mutable template tables - decides the graph, so a run keeps
    its original plan even after the template publishes a new version.
    """

    snapshot_steps: list[dict] = list(run.snapshot.get("steps", []))
    existing = {
        row.step_key: row
        for row in session.scalars(
            select(SopRunStep).where(
                SopRunStep.run_id == run.id, SopRunStep.deleted_at.is_(None)
            )
        )
    }
    closed = {
        key for key, row in existing.items() if row.status in CLOSED_STEP_STATUSES
    }
    now = datetime.now(timezone.utc)
    created: list[SopRunStep] = []

    for spec in snapshot_steps:
        key = spec["step_key"]
        if key in existing:
            continue
        depends_on = list(spec.get("depends_on") or [])
        if not all(dependency in closed for dependency in depends_on):
            continue
        due_hours = int(spec.get("due_hours") or 0)
        row = SopRunStep(
            id=uuid.uuid4(),
            org_id=run.org_id,
            site_id=run.site_id,
            created_by=actor_id,
            run_id=run.id,
            template_step_id=uuid.UUID(spec["step_id"]) if spec.get("step_id") else None,
            step_key=key,
            name=spec["name"],
            sequence=int(spec["sequence"]),
            role_key=spec["role_key"],
            status="pending",
            due_at=now + timedelta(hours=due_hours) if due_hours > 0 else None,
        )
        session.add(row)
        created.append(row)
        _record_event(
            session,
            run,
            "step_materialized",
            {"step_key": key, "depends_on": depends_on},
            actor_id,
        )

    session.flush()
    return created


def _record_event(
    session: Session,
    run: SopRun,
    event_type: str,
    payload: dict,
    actor_id: uuid.UUID | None,
) -> None:
    session.add(
        SopRunEvent(
            id=uuid.uuid4(),
            org_id=run.org_id,
            site_id=run.site_id,
            created_by=actor_id,
            run_id=run.id,
            event_type=event_type,
            payload=payload,
            actor_id=actor_id,
        )
    )


def get_run(session: Session, *, run_id: uuid.UUID, org_id: uuid.UUID) -> SopRun:
    run = session.get(SopRun, run_id)
    if run is None or run.deleted_at is not None or run.org_id != org_id:
        raise RunNotFound("SOP run not found", run_id=str(run_id))
    return run


def complete_run_step(
    session: Session,
    *,
    crm: CrmGateway,
    employee_id: uuid.UUID,
    run_id: uuid.UUID,
    step_key: str,
) -> CompleteStepResult:
    employee = crm.get_employee(employee_id)
    run = get_run(session, run_id=run_id, org_id=employee.org_id)
    biz_object = crm.get_object(
        org_id=run.org_id, object_type=run.biz_object_type, object_id=run.biz_object_id
    )
    if not crm.can_view(employee_id=employee_id, biz_object=biz_object):
        raise BizObjectAccessDenied(
            "employee cannot access this business object",
            biz_object_type=run.biz_object_type,
            biz_object_id=str(run.biz_object_id),
        )
    if run.status != "running":
        raise RunNotRunning("SOP run is not running", run_id=str(run_id), status=run.status)

    step = session.scalars(
        select(SopRunStep).where(
            SopRunStep.run_id == run.id,
            SopRunStep.step_key == step_key,
            SopRunStep.deleted_at.is_(None),
        )
    ).one_or_none()
    if step is None:
        raise RunStepNotFound(
            "step has not been materialized for this run", run_id=str(run_id), step_key=step_key
        )

    already_completed = step.status in CLOSED_STEP_STATUSES
    materialized: list[SopRunStep] = []
    if not already_completed:
        now = datetime.now(timezone.utc)
        step.status = "done"
        step.completed_at = now
        step.completed_by = employee_id
        session.flush()
        _record_event(session, run, "step_completed", {"step_key": step_key}, employee_id)
        materialized = _materialize_ready_steps(session, run=run, actor_id=employee_id)

        closed_keys = set(
            session.scalars(
                select(SopRunStep.step_key).where(
                    SopRunStep.run_id == run.id,
                    SopRunStep.status.in_(CLOSED_STEP_STATUSES),
                )
            ).all()
        )
        snapshot_keys = [spec["step_key"] for spec in run.snapshot.get("steps", [])]
        if snapshot_keys and set(snapshot_keys).issubset(closed_keys):
            run.status = "completed"
            run.completed_at = now
            _record_event(session, run, "run_completed", {"steps": len(snapshot_keys)}, employee_id)
        session.flush()

    pending_count = session.execute(
        select(func.count(SopRunStep.id)).where(
            SopRunStep.run_id == run.id,
            SopRunStep.status.in_(ACTIVE_STEP_STATUSES),
            SopRunStep.deleted_at.is_(None),
        )
    ).scalar_one()

    return CompleteStepResult(
        run=run,
        completed_step=step,
        materialized=materialized,
        already_completed=already_completed,
        pending_count=pending_count,
    )
