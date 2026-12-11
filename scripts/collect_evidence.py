"""Regenerate evidence/ against a real PostgreSQL 16 instance.

The script creates a throwaway database, runs the test suite, the four Alembic
steps and the acceptance probe, and writes every log as UTF-8 without BOM with
the exit code of the command. Nothing is written into a shared database.

Usage:
    SOP_TEST_ADMIN_URL=postgresql+psycopg://... python scripts/collect_evidence.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "evidence"
ADMIN_URL = (os.environ.get("SOP_TEST_ADMIN_URL") or "").strip()
DB_NAME = "sop2512_evidence"


def _psycopg_url(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)


def _admin_connection() -> psycopg.Connection:
    return psycopg.connect(_psycopg_url(ADMIN_URL), autocommit=True)


def _reset_database() -> str:
    with _admin_connection() as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{DB_NAME}"')
    return ADMIN_URL.rsplit("/", 1)[0] + "/" + DB_NAME


def _write(name: str, title: str, body: str, exit_code: int) -> None:
    EVIDENCE.mkdir(exist_ok=True)
    text = f"$ {title}\n{body.rstrip()}\n\nEXIT: {exit_code}\n"
    (EVIDENCE / name).write_text(text, encoding="utf-8")


def _run(name: str, argv: list[str], env: dict[str, str]) -> int:
    completed = subprocess.run(
        argv, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    combined = completed.stdout + completed.stderr
    _write(name, " ".join(argv), combined, completed.returncode)
    print(f"{name}: EXIT {completed.returncode}")
    return completed.returncode


def main() -> int:
    if not ADMIN_URL:
        print("SOP_TEST_ADMIN_URL is required", file=sys.stderr)
        return 2
    database_url = _reset_database()
    env = dict(os.environ)
    env["SOP_DATABASE_URL"] = database_url
    env["SOP_TEST_ADMIN_URL"] = ADMIN_URL
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONIOENCODING"] = "utf-8"

    failures = 0
    failures += int(_run("pytest.log", [sys.executable, "-m", "pytest", "-v"], env) != 0)
    failures += int(_run("alembic-upgrade.log", [sys.executable, "-m", "alembic", "upgrade", "head"], env) != 0)
    failures += int(_run("alembic-check.log", [sys.executable, "-m", "alembic", "check"], env) != 0)

    roundtrip = ""
    roundtrip_exit = 0
    for step in (["downgrade", "base"], ["upgrade", "head"]):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", *step],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        roundtrip += completed.stdout + completed.stderr
        roundtrip_exit = roundtrip_exit or completed.returncode
    _write("alembic-roundtrip.log", "alembic downgrade base && alembic upgrade head", roundtrip, roundtrip_exit)
    print(f"alembic-roundtrip.log: EXIT {roundtrip_exit}")
    failures += int(roundtrip_exit != 0)

    failures += int(_run("ac-states.log", [sys.executable, "scripts/ac_probe.py"], env) != 0)

    with psycopg.connect(_psycopg_url(database_url)) as conn:
        version = conn.execute("select version()").fetchone()[0]
        vector = conn.execute(
            "select extversion from pg_extension where extname = 'vector'"
        ).fetchone()
        tables = [row[0] for row in conn.execute(
            "select tablename from pg_tables where schemaname = 'public' order by tablename"
        ).fetchall()]
        revision = conn.execute("select version_num from alembic_version").fetchone()[0]
    summary = (
        f"server: {version}\n"
        f"pgvector: {vector[0] if vector else 'missing'}\n"
        f"alembic_version: {revision}\n"
        "tables:\n" + "\n".join(f"- {name}" for name in tables)
    )
    _write("db-tables.log", "database version, extension and table summary", summary, 0)
    print("db-tables.log: EXIT 0")

    with _admin_connection() as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)')
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
