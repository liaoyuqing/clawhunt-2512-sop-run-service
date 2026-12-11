"""Template lineage resolution: latest published, site-applicable version only."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import (
    NoPublishedVersion,
    TemplateGraphInvalid,
    TemplateNotApplicable,
    TemplateNotFound,
)
from app.models import (
    SopTemplate,
    SopTemplateStep,
    SopTemplateStepDependency,
    SopTemplateVersion,
    SopTemplateVersionSite,
)


@dataclass(frozen=True)
class TemplateLineage:
    id: uuid.UUID
    org_id: uuid.UUID
    code: str
    name: str


@dataclass(frozen=True)
class StepSpec:
    step_id: uuid.UUID
    step_key: str
    name: str
    sequence: int
    role_key: str
    due_hours: int
    depends_on: tuple[str, ...]


@dataclass(frozen=True)
class ResolvedTemplate:
    lineage: TemplateLineage
    version_id: uuid.UUID
    version_no: int
    published_at: datetime | None
    steps: tuple[StepSpec, ...]

    @property
    def root_keys(self) -> tuple[str, ...]:
        return tuple(step.step_key for step in self.steps if not step.depends_on)


def load_lineage(session: Session, *, org_id: uuid.UUID, code: str) -> TemplateLineage:
    with session.no_autoflush:
        template = session.scalars(
            select(SopTemplate).where(
                SopTemplate.org_id == org_id,
                SopTemplate.code == code,
                SopTemplate.deleted_at.is_(None),
            )
        ).one_or_none()
    if template is None or template.status != "active":
        raise TemplateNotFound("no active SOP template with this code", template_code=code)
    return TemplateLineage(
        id=template.id, org_id=template.org_id, code=template.code, name=template.name
    )


def resolve_published_version(
    session: Session, *, lineage: TemplateLineage, site_id: uuid.UUID
) -> ResolvedTemplate:
    versions = session.scalars(
        select(SopTemplateVersion)
        .where(
            SopTemplateVersion.template_id == lineage.id,
            SopTemplateVersion.status == "published",
            SopTemplateVersion.deleted_at.is_(None),
        )
        .order_by(SopTemplateVersion.version_no.desc())
    ).all()
    if not versions:
        raise NoPublishedVersion(
            "template has no published version yet", template_code=lineage.code
        )

    version_ids = [version.id for version in versions]
    scope_rows = session.execute(
        select(SopTemplateVersionSite.version_id, SopTemplateVersionSite.site_id).where(
            SopTemplateVersionSite.version_id.in_(version_ids),
            SopTemplateVersionSite.deleted_at.is_(None),
        )
    ).all()
    scopes: dict[uuid.UUID, set[uuid.UUID]] = {version_id: set() for version_id in version_ids}
    for version_id, scope_site_id in scope_rows:
        scopes[version_id].add(scope_site_id)

    chosen = next(
        (
            version
            for version in versions
            if not scopes[version.id] or site_id in scopes[version.id]
        ),
        None,
    )
    if chosen is None:
        raise TemplateNotApplicable(
            "the newest published versions do not apply to this site",
            template_code=lineage.code,
            site_id=str(site_id),
            published_versions=[version.version_no for version in versions],
        )

    step_rows = session.scalars(
        select(SopTemplateStep)
        .where(SopTemplateStep.version_id == chosen.id, SopTemplateStep.deleted_at.is_(None))
        .order_by(SopTemplateStep.sequence)
    ).all()
    dependency_rows = session.execute(
        select(
            SopTemplateStepDependency.step_id, SopTemplateStepDependency.depends_on_step_id
        ).where(
            SopTemplateStepDependency.version_id == chosen.id,
            SopTemplateStepDependency.deleted_at.is_(None),
        )
    ).all()

    key_by_id = {row.id: row.step_key for row in step_rows}
    dependencies: dict[uuid.UUID, list[str]] = {}
    for step_id, depends_on_id in dependency_rows:
        if step_id not in key_by_id or depends_on_id not in key_by_id:
            raise TemplateGraphInvalid(
                "dependency references a step outside this version",
                version_no=chosen.version_no,
            )
        dependencies.setdefault(step_id, []).append(key_by_id[depends_on_id])

    steps = tuple(
        StepSpec(
            step_id=row.id,
            step_key=row.step_key,
            name=row.name,
            sequence=row.sequence,
            role_key=row.role_key,
            due_hours=row.due_hours,
            depends_on=tuple(sorted(dependencies.get(row.id, ()))),
        )
        for row in step_rows
    )
    _validate_graph(steps)
    return ResolvedTemplate(
        lineage=lineage,
        version_id=chosen.id,
        version_no=chosen.version_no,
        published_at=chosen.published_at,
        steps=steps,
    )


def _validate_graph(steps: tuple[StepSpec, ...]) -> None:
    keys = {step.step_key for step in steps}
    graph = {step.step_key: step.depends_on for step in steps}
    for key, depends_on in graph.items():
        for dependency in depends_on:
            if dependency not in keys:
                raise TemplateGraphInvalid(
                    "step depends on an unknown step", step_key=key, depends_on=dependency
                )

    visiting: set[str] = set()
    finished: set[str] = set()

    def visit(node: str, path: list[str]) -> None:
        if node in finished:
            return
        if node in visiting:
            raise TemplateGraphInvalid(
                "dependency cycle detected", cycle=path + [node]
            )
        visiting.add(node)
        for dependency in graph[node]:
            visit(dependency, path + [node])
        visiting.discard(node)
        finished.add(node)

    for key in graph:
        visit(key, [])


def build_snapshot(
    resolved: ResolvedTemplate,
    *,
    site_id: uuid.UUID,
    source: str,
    captured_at: datetime | None = None,
) -> dict:
    """Freeze everything the run needs, so later template edits cannot move the run."""

    captured = captured_at or datetime.now(timezone.utc)
    return {
        "schema_version": 1,
        "template": {
            "id": str(resolved.lineage.id),
            "code": resolved.lineage.code,
            "name": resolved.lineage.name,
        },
        "version": {
            "id": str(resolved.version_id),
            "version_no": resolved.version_no,
            "published_at": resolved.published_at.isoformat() if resolved.published_at else None,
        },
        "site_id": str(site_id),
        "source": source,
        "captured_at": captured.isoformat(),
        "steps": [
            {
                "step_id": str(step.step_id),
                "step_key": step.step_key,
                "name": step.name,
                "sequence": step.sequence,
                "role_key": step.role_key,
                "due_hours": step.due_hours,
                "depends_on": list(step.depends_on),
            }
            for step in resolved.steps
        ],
    }
