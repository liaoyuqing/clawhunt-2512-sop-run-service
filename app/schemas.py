"""Request and response models for the public HTTP contract."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class StartRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    template_code: str = Field(min_length=1, max_length=64, examples=["sop.member_onboarding"])
    biz_object_type: str = Field(min_length=1, max_length=64, examples=["crm.account"])
    biz_object_id: uuid.UUID


class TodoOut(BaseModel):
    step_key: str
    name: str
    sequence: int
    role_key: str
    status: str
    due_at: datetime | None = None


class RunResponse(BaseModel):
    run_id: uuid.UUID
    status: str
    reused: bool = Field(description="True when a running instance already existed for this template and object")
    source: str
    site_id: uuid.UUID
    template_code: str
    template_version: int
    biz_object_type: str
    biz_object_id: uuid.UUID
    todo_count: int
    todos: list[TodoOut]
    created_at: datetime


class PlanStepOut(BaseModel):
    step_key: str
    name: str
    sequence: int
    role_key: str
    depends_on: list[str]
    due_hours: int


class RunDetailResponse(RunResponse):
    plan: list[PlanStepOut]


class CompleteStepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompleteStepResponse(BaseModel):
    run_id: uuid.UUID
    run_status: str
    completed_step_key: str
    already_completed: bool
    materialized: list[TodoOut]
    pending_count: int
