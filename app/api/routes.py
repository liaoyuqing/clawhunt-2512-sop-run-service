"""Public SOP endpoints. Only the manual trigger and its run lifecycle are exposed."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import get_session, require_employee_id
from app.crm import CrmGateway
from app.errors import BizObjectAccessDenied
from app.models import SopRun, SopRunStep
from app.schemas import (
    CompleteStepResponse,
    PlanStepOut,
    RunDetailResponse,
    RunResponse,
    StartRunRequest,
    TodoOut,
)
from app.services.runs import complete_run_step, get_run, load_todos, trigger_manual_run

router = APIRouter(prefix="/api/sop", tags=["sop"])


def _todo_out(row: SopRunStep) -> TodoOut:
    return TodoOut(
        step_key=row.step_key,
        name=row.name,
        sequence=row.sequence,
        role_key=row.role_key,
        status=row.status,
        due_at=row.due_at,
    )


def _run_out(
    run: SopRun, *, todos: list[SopRunStep], reused: bool
) -> RunResponse:
    snapshot = run.snapshot or {}
    return RunResponse(
        run_id=run.id,
        status=run.status,
        reused=reused,
        source=run.source,
        site_id=run.site_id,
        template_code=snapshot.get("template", {}).get("code", ""),
        template_version=int(snapshot.get("version", {}).get("version_no", 0)),
        biz_object_type=run.biz_object_type,
        biz_object_id=run.biz_object_id,
        todo_count=len(todos),
        todos=[_todo_out(row) for row in todos],
        created_at=run.created_at,
    )


@router.post("/runs", status_code=201, response_model=RunResponse)
def create_sop_run(
    payload: StartRunRequest,
    response: Response,
    request: Request,
    session: Session = Depends(get_session),
    employee_id: uuid.UUID = Depends(require_employee_id),
) -> RunResponse:
    """Manual trigger: start a SOP run for one business object.

    201 with a new instance, 200 with the existing running instance (idempotent replay).
    """

    crm: CrmGateway = request.app.state.crm
    with session.begin():
        result = trigger_manual_run(
            session,
            crm=crm,
            employee_id=employee_id,
            template_code=payload.template_code,
            biz_object_type=payload.biz_object_type,
            biz_object_id=payload.biz_object_id,
        )
    if result.reused:
        response.status_code = 200
    return _run_out(result.run, todos=result.todos, reused=result.reused)


@router.get("/runs/{run_id}", response_model=RunDetailResponse)
def read_sop_run(
    run_id: uuid.UUID,
    request: Request,
    session: Session = Depends(get_session),
    employee_id: uuid.UUID = Depends(require_employee_id),
) -> RunDetailResponse:
    crm: CrmGateway = request.app.state.crm
    employee = crm.get_employee(employee_id)
    run = get_run(session, run_id=run_id, org_id=employee.org_id)
    biz_object = crm.get_object(
        org_id=run.org_id, object_type=run.biz_object_type, object_id=run.biz_object_id
    )
    if not crm.can_view(employee_id=employee_id, biz_object=biz_object):
        raise BizObjectAccessDenied(
            "employee cannot access this business object", run_id=str(run_id)
        )
    todos = load_todos(session, run.id)
    base = _run_out(run, todos=todos, reused=False)
    plan = [
        PlanStepOut(
            step_key=spec["step_key"],
            name=spec["name"],
            sequence=int(spec["sequence"]),
            role_key=spec["role_key"],
            depends_on=list(spec.get("depends_on") or []),
            due_hours=int(spec.get("due_hours") or 0),
        )
        for spec in (run.snapshot or {}).get("steps", [])
    ]
    return RunDetailResponse(**base.model_dump(), plan=plan)


@router.post(
    "/runs/{run_id}/steps/{step_key}/complete",
    response_model=CompleteStepResponse,
)
def complete_step_endpoint(
    run_id: uuid.UUID,
    step_key: str,
    request: Request,
    session: Session = Depends(get_session),
    employee_id: uuid.UUID = Depends(require_employee_id),
) -> CompleteStepResponse:
    crm: CrmGateway = request.app.state.crm
    with session.begin():
        result = complete_run_step(
            session, crm=crm, employee_id=employee_id, run_id=run_id, step_key=step_key
        )
    return CompleteStepResponse(
        run_id=result.run.id,
        run_status=result.run.status,
        completed_step_key=result.completed_step.step_key,
        already_completed=result.already_completed,
        materialized=[_todo_out(row) for row in result.materialized],
        pending_count=result.pending_count,
    )
