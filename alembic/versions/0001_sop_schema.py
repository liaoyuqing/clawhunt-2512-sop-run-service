"""initial SOP schema (templates, versions, steps, runs, todos, audit events)

Revision ID: 0001_sop_schema
Revises:
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_sop_schema"
down_revision = None
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def audit_columns() -> list[sa.Column]:
    return [
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    # pgvector is part of the platform baseline; knowledge retrieval ships in another
    # ticket, this service only guarantees the extension is present.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "sop_templates",
        *audit_columns(),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_sop_templates_status"),
    )
    op.create_index("ix_sop_templates_org_id", "sop_templates", ["org_id"])
    op.create_index("ix_sop_templates_site_id", "sop_templates", ["site_id"])
    op.create_index(
        "uq_sop_templates_org_code",
        "sop_templates",
        ["org_id", "code"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "sop_template_versions",
        *audit_columns(),
        sa.Column("template_id", UUID, nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="draft", nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("changelog", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["template_id"], ["sop_templates.id"], name="fk_sop_template_versions_template", ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("template_id", "version_no", name="uq_sop_template_versions_no"),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'retired')", name="ck_sop_template_versions_status"
        ),
    )
    op.create_index("ix_sop_template_versions_org_id", "sop_template_versions", ["org_id"])
    op.create_index("ix_sop_template_versions_site_id", "sop_template_versions", ["site_id"])
    op.create_index("ix_sop_template_versions_template_id", "sop_template_versions", ["template_id"])

    op.create_table(
        "sop_template_version_sites",
        *audit_columns(),
        sa.Column("version_id", UUID, nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["sop_template_versions.id"],
            name="fk_sop_template_version_sites_version",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("version_id", "site_id", name="uq_sop_template_version_sites"),
    )
    op.alter_column(
        "sop_template_version_sites",
        "site_id",
        existing_type=UUID,
        nullable=False,
    )
    op.create_index("ix_sop_template_version_sites_org_id", "sop_template_version_sites", ["org_id"])
    op.create_index("ix_sop_template_version_sites_site_id", "sop_template_version_sites", ["site_id"])
    op.create_index(
        "ix_sop_template_version_sites_version_id", "sop_template_version_sites", ["version_id"]
    )

    op.create_table(
        "sop_template_steps",
        *audit_columns(),
        sa.Column("version_id", UUID, nullable=False),
        sa.Column("step_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("role_key", sa.String(length=64), nullable=False),
        sa.Column("due_hours", sa.Integer(), server_default="24", nullable=False),
        sa.Column("is_optional", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["sop_template_versions.id"],
            name="fk_sop_template_steps_version",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("version_id", "step_key", name="uq_sop_template_steps_key"),
        sa.UniqueConstraint("version_id", "sequence", name="uq_sop_template_steps_sequence"),
    )
    op.create_index("ix_sop_template_steps_org_id", "sop_template_steps", ["org_id"])
    op.create_index("ix_sop_template_steps_site_id", "sop_template_steps", ["site_id"])
    op.create_index("ix_sop_template_steps_version_id", "sop_template_steps", ["version_id"])

    op.create_table(
        "sop_template_step_dependencies",
        *audit_columns(),
        sa.Column("version_id", UUID, nullable=False),
        sa.Column("step_id", UUID, nullable=False),
        sa.Column("depends_on_step_id", UUID, nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["sop_template_versions.id"],
            name="fk_sop_step_dependencies_version",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["step_id"], ["sop_template_steps.id"], name="fk_sop_step_dependencies_step", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["depends_on_step_id"],
            ["sop_template_steps.id"],
            name="fk_sop_step_dependencies_depends_on",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "step_id", "depends_on_step_id", name="uq_sop_step_dependencies_pair"
        ),
        sa.CheckConstraint(
            "step_id <> depends_on_step_id", name="ck_sop_step_dependencies_not_self"
        ),
    )
    op.create_index("ix_sop_template_step_dependencies_org_id", "sop_template_step_dependencies", ["org_id"])
    op.create_index("ix_sop_template_step_dependencies_site_id", "sop_template_step_dependencies", ["site_id"])
    op.create_index(
        "ix_sop_template_step_dependencies_version_id", "sop_template_step_dependencies", ["version_id"]
    )
    op.create_index("ix_sop_template_step_dependencies_step_id", "sop_template_step_dependencies", ["step_id"])

    op.create_table(
        "sop_runs",
        *audit_columns(),
        sa.Column("template_id", UUID, nullable=False),
        sa.Column("template_version_id", UUID, nullable=False),
        sa.Column("biz_object_type", sa.String(length=64), nullable=False),
        sa.Column("biz_object_id", UUID, nullable=False),
        sa.Column("status", sa.String(length=16), server_default="running", nullable=False),
        sa.Column("source", sa.String(length=16), server_default="manual", nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["template_id"], ["sop_templates.id"], name="fk_sop_runs_template", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["template_version_id"],
            ["sop_template_versions.id"],
            name="fk_sop_runs_template_version",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'cancelled')", name="ck_sop_runs_status"
        ),
        sa.CheckConstraint(
            "source IN ('manual', 'crm', 'automation', 'api')", name="ck_sop_runs_source"
        ),
    )
    op.create_index("ix_sop_runs_org_id", "sop_runs", ["org_id"])
    op.create_index("ix_sop_runs_site_id", "sop_runs", ["site_id"])
    op.create_index("ix_sop_runs_template_id", "sop_runs", ["template_id"])
    op.create_index("ix_sop_runs_template_version_id", "sop_runs", ["template_version_id"])
    op.create_index(
        "ix_sop_runs_object", "sop_runs", ["org_id", "biz_object_type", "biz_object_id"]
    )

    op.create_table(
        "sop_run_steps",
        *audit_columns(),
        sa.Column("run_id", UUID, nullable=False),
        sa.Column("template_step_id", UUID, nullable=True),
        sa.Column("step_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("role_key", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_by", UUID, nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id"], ["sop_runs.id"], name="fk_sop_run_steps_run", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["template_step_id"],
            ["sop_template_steps.id"],
            name="fk_sop_run_steps_template_step",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("run_id", "step_key", name="uq_sop_run_steps_key"),
        sa.CheckConstraint(
            "status IN ('pending', 'in_progress', 'done', 'skipped', 'cancelled')",
            name="ck_sop_run_steps_status",
        ),
    )
    op.create_index("ix_sop_run_steps_org_id", "sop_run_steps", ["org_id"])
    op.create_index("ix_sop_run_steps_site_id", "sop_run_steps", ["site_id"])
    op.create_index("ix_sop_run_steps_run_id", "sop_run_steps", ["run_id"])

    op.create_table(
        "sop_run_events",
        *audit_columns(),
        sa.Column("run_id", UUID, nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("actor_id", UUID, nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id"], ["sop_runs.id"], name="fk_sop_run_events_run", ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "event_type IN ('run_started', 'run_reused', 'step_materialized', 'step_completed', "
            "'run_completed', 'timeline_write_failed')",
            name="ck_sop_run_events_type",
        ),
    )
    op.create_index("ix_sop_run_events_org_id", "sop_run_events", ["org_id"])
    op.create_index("ix_sop_run_events_site_id", "sop_run_events", ["site_id"])
    op.create_index("ix_sop_run_events_run_id", "sop_run_events", ["run_id"])


def downgrade() -> None:
    op.drop_table("sop_run_events")
    op.drop_table("sop_run_steps")
    op.drop_table("sop_runs")
    op.drop_table("sop_template_step_dependencies")
    op.drop_table("sop_template_steps")
    op.drop_table("sop_template_version_sites")
    op.drop_table("sop_template_versions")
    op.drop_table("sop_templates")
