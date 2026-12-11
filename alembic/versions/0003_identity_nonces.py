"""identity assertion nonces (replay protection)

The service verifies an HMAC-signed identity assertion. Each assertion carries a
random nonce; a unique index makes a replay inside the acceptance window fail even
when several workers verify requests concurrently.

Revision ID: 0003_identity_nonces
Revises: 0002_running_run_unique
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_identity_nonces"
down_revision = "0002_running_run_unique"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sop_identity_nonces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("employee_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("nonce", sa.String(length=128), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("nonce", name="uq_sop_identity_nonces_nonce"),
    )
    op.create_index("ix_sop_identity_nonces_employee_id", "sop_identity_nonces", ["employee_id"])
    op.create_index("ix_sop_identity_nonces_expires_at", "sop_identity_nonces", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_sop_identity_nonces_expires_at", table_name="sop_identity_nonces")
    op.drop_index("ix_sop_identity_nonces_employee_id", table_name="sop_identity_nonces")
    op.drop_table("sop_identity_nonces")
