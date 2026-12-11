"""SQLAlchemy 2.0 models.

Every business table carries the platform audit columns: id (UUID), org_id, site_id,
created_at, created_by, updated_at, deleted_at (soft delete). Money is not part of this
ticket; no monetary column exists here. Timestamps are timezone aware.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class AuditMixin:
    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SopTemplate(AuditMixin, Base):
    """Template lineage: the stable identity a run is deduplicated against."""

    __tablename__ = "sop_templates"

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")

    __table_args__ = (
        Index(
            "uq_sop_templates_org_code",
            "org_id",
            "code",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        CheckConstraint("status IN ('active', 'archived')", name="ck_sop_templates_status"),
    )


class SopTemplateVersion(AuditMixin, Base):
    """Immutable published versions. A newer published row supersedes older ones."""

    __tablename__ = "sop_template_versions"

    template_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("sop_templates.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="draft")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    changelog: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("template_id", "version_no", name="uq_sop_template_versions_no"),
        CheckConstraint(
            "status IN ('draft', 'published', 'retired')", name="ck_sop_template_versions_status"
        ),
    )


class SopTemplateVersionSite(AuditMixin, Base):
    """Applicability scope. No rows for a version means 'all sites of the org'."""

    __tablename__ = "sop_template_version_sites"

    version_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("sop_template_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Applicability rows must always name a site; overrides the nullable mixin column.
    site_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), nullable=False, index=True
    )

    __table_args__ = (
        UniqueConstraint("version_id", "site_id", name="uq_sop_template_version_sites"),
    )


class SopTemplateStep(AuditMixin, Base):
    __tablename__ = "sop_template_steps"

    version_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("sop_template_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    role_key: Mapped[str] = mapped_column(String(64), nullable=False)
    due_hours: Mapped[int] = mapped_column(Integer, nullable=False, server_default="24")
    is_optional: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        UniqueConstraint("version_id", "step_key", name="uq_sop_template_steps_key"),
        UniqueConstraint("version_id", "sequence", name="uq_sop_template_steps_sequence"),
    )


class SopTemplateStepDependency(AuditMixin, Base):
    __tablename__ = "sop_template_step_dependencies"

    version_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("sop_template_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("sop_template_steps.id", ondelete="CASCADE"), nullable=False, index=True
    )
    depends_on_step_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("sop_template_steps.id", ondelete="CASCADE"), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("step_id", "depends_on_step_id", name="uq_sop_step_dependencies_pair"),
        CheckConstraint("step_id <> depends_on_step_id", name="ck_sop_step_dependencies_not_self"),
    )


class SopRun(AuditMixin, Base):
    __tablename__ = "sop_runs"

    template_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("sop_templates.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    template_version_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("sop_template_versions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    biz_object_type: Mapped[str] = mapped_column(String(64), nullable=False)
    biz_object_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="running")
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "uq_sop_runs_running_object",
            "org_id",
            "template_id",
            "biz_object_type",
            "biz_object_id",
            unique=True,
            postgresql_where=text("status = 'running' AND deleted_at IS NULL"),
        ),
        Index("ix_sop_runs_object", "org_id", "biz_object_type", "biz_object_id"),
        CheckConstraint(
            "status IN ('running', 'completed', 'cancelled')", name="ck_sop_runs_status"
        ),
        CheckConstraint(
            "source IN ('manual', 'crm', 'automation', 'api')", name="ck_sop_runs_source"
        ),
    )


class SopRunStep(AuditMixin, Base):
    """A todo created for a run. Rows exist only for steps whose dependencies are satisfied."""

    __tablename__ = "sop_run_steps"

    run_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("sop_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    template_step_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("sop_template_steps.id", ondelete="SET NULL"), nullable=True
    )
    step_key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    role_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("run_id", "step_key", name="uq_sop_run_steps_key"),
        CheckConstraint(
            "status IN ('pending', 'in_progress', 'done', 'skipped', 'cancelled')",
            name="ck_sop_run_steps_status",
        ),
    )


class SopRunEvent(AuditMixin, Base):
    """Append-only audit trail for one run (also used for timeline sync failures)."""

    __tablename__ = "sop_run_events"

    run_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("sop_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('run_started', 'run_reused', 'step_materialized', 'step_completed', "
            "'run_completed', 'timeline_write_failed')",
            name="ck_sop_run_events_type",
        ),
    )


class SopIdentityNonce(AuditMixin, Base):
    """One-shot nonces from signed identity assertions (replay protection).

    This is security infrastructure rather than a business row: at verification time
    the organisation is not known yet, so org_id and site_id stay nullable. Rows are
    deleted once they are older than the acceptance window twice over.
    """

    __tablename__ = "sop_identity_nonces"

    org_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    employee_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    nonce: Mapped[str] = mapped_column(String(128), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint("nonce", name="uq_sop_identity_nonces_nonce"),
    )
