"""Seed helpers. Every row is fictional fixture data."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models import (
    SopTemplate,
    SopTemplateStep,
    SopTemplateStepDependency,
    SopTemplateVersion,
    SopTemplateVersionSite,
)
from tests.constants import EMPLOYEE_ID, ORG_ID, SITE_A_ID, TEMPLATE_CODE

DEFAULT_STEPS: list[dict] = [
    {
        "key": "collect_docs",
        "name": "收集入会材料",
        "sequence": 1,
        "role": "sales",
        "due_hours": 24,
        "depends_on": [],
    },
    {
        "key": "review_docs",
        "name": "审核入会材料",
        "sequence": 2,
        "role": "ops",
        "due_hours": 48,
        "depends_on": ["collect_docs"],
    },
    {
        "key": "sign_contract",
        "name": "签署服务协议",
        "sequence": 3,
        "role": "sales",
        "due_hours": 72,
        "depends_on": ["review_docs"],
    },
    {
        "key": "provision_space",
        "name": "开通空间权限",
        "sequence": 4,
        "role": "ops",
        "due_hours": 12,
        "depends_on": ["sign_contract"],
    },
]


@dataclass
class SeededTemplate:
    template_id: uuid.UUID
    code: str
    versions: dict[int, uuid.UUID]
    step_ids: dict[int, dict[str, uuid.UUID]]


def seed_template(
    session: Session,
    *,
    code: str = TEMPLATE_CODE,
    name: str = "会员入驻 SOP",
    sites: tuple[uuid.UUID, ...] = (SITE_A_ID,),
    published: tuple[int, ...] = (2, 3),
    drafts: tuple[int, ...] = (4,),
    steps: list[dict] | None = None,
    status: str = "active",
) -> SeededTemplate:
    steps = steps if steps is not None else DEFAULT_STEPS
    template = SopTemplate(
        id=uuid.uuid4(),
        org_id=ORG_ID,
        site_id=sites[0] if sites else None,
        created_by=EMPLOYEE_ID,
        code=code,
        name=name,
        status=status,
    )
    session.add(template)
    session.flush()

    versions: dict[int, uuid.UUID] = {}
    step_ids: dict[int, dict[str, uuid.UUID]] = {}
    now = datetime.now(timezone.utc)
    for version_no in list(published) + list(drafts):
        is_published = version_no in published
        version = SopTemplateVersion(
            id=uuid.uuid4(),
            org_id=ORG_ID,
            site_id=sites[0] if sites else None,
            created_by=EMPLOYEE_ID,
            template_id=template.id,
            version_no=version_no,
            status="published" if is_published else "draft",
            published_at=now if is_published else None,
        )
        session.add(version)
        session.flush()
        versions[version_no] = version.id

        rows: dict[str, uuid.UUID] = {}
        for spec in steps:
            row = SopTemplateStep(
                id=uuid.uuid4(),
                org_id=ORG_ID,
                site_id=sites[0] if sites else None,
                created_by=EMPLOYEE_ID,
                version_id=version.id,
                step_key=spec["key"],
                name=spec["name"],
                sequence=spec["sequence"],
                role_key=spec["role"],
                due_hours=spec["due_hours"],
            )
            session.add(row)
            session.flush()
            rows[spec["key"]] = row.id
        for spec in steps:
            for dependency in spec["depends_on"]:
                session.add(
                    SopTemplateStepDependency(
                        id=uuid.uuid4(),
                        org_id=ORG_ID,
                        site_id=sites[0] if sites else None,
                        created_by=EMPLOYEE_ID,
                        version_id=version.id,
                        step_id=rows[spec["key"]],
                        depends_on_step_id=rows[dependency],
                    )
                )
        step_ids[version_no] = rows

        if is_published:
            for site in sites:
                session.add(
                    SopTemplateVersionSite(
                        id=uuid.uuid4(),
                        org_id=ORG_ID,
                        site_id=site,
                        created_by=EMPLOYEE_ID,
                        version_id=version.id,
                    )
                )
        session.flush()

    session.commit()
    return SeededTemplate(
        template_id=template.id, code=code, versions=versions, step_ids=step_ids
    )
