"""one running instance per template and business object

The dedupe guarantee must survive concurrent triggers, so it is enforced by the database
rather than by a read-then-write check in application code.

Revision ID: 0002_running_run_unique
Revises: 0001_sop_schema
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_running_run_unique"
down_revision = "0001_sop_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_sop_runs_running_object",
        "sop_runs",
        ["org_id", "template_id", "biz_object_type", "biz_object_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running' AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_sop_runs_running_object", table_name="sop_runs")
