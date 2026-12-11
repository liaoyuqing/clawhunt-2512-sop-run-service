"""Prove the tests ran on PostgreSQL 16 with pgvector and the real migrations."""

from __future__ import annotations

from sqlalchemy import text


def test_database_is_postgres_16(engine) -> None:
    with engine.connect() as conn:
        version = conn.execute(text("select version()")).scalar_one()
    assert version.startswith("PostgreSQL 16"), version


def test_pgvector_extension_is_installed(engine) -> None:
    with engine.connect() as conn:
        extension = conn.execute(
            text("select extversion from pg_extension where extname = 'vector'")
        ).scalar_one()
    assert extension.startswith("0.8"), extension


def test_alembic_head_matches_models(engine) -> None:
    with engine.connect() as conn:
        revision = conn.execute(text("select version_num from alembic_version")).scalar_one()
    assert revision == "0003_identity_nonces"


def test_partial_unique_index_protects_dedupe(engine) -> None:
    with engine.connect() as conn:
        definition = conn.execute(
            text("select indexdef from pg_indexes where indexname = 'uq_sop_runs_running_object'")
        ).scalar_one()
    assert "CREATE UNIQUE INDEX" in definition
    assert "'running'" in definition
    assert "deleted_at IS NULL" in definition


def test_identity_nonce_unique_index_exists(engine) -> None:
    with engine.connect() as conn:
        definition = conn.execute(
            text(
                "select indexdef from pg_indexes "
                "where indexname = 'uq_sop_identity_nonces_nonce'"
            )
        ).scalar_one()
    assert "CREATE UNIQUE INDEX" in definition
    assert "(nonce)" in definition
