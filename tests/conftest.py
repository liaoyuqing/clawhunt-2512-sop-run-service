from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import Settings  # noqa: E402
from app.crm import BizObject, Employee, StubCrm  # noqa: E402
from app.db import create_session_factory  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.constants import (  # noqa: E402
    BIZ_OBJECT_TYPE,
    EMPLOYEE_ID,
    INTERN_ID,
    MANAGER_ID,
    OBJECT_A_ID,
    OBJECT_B_ID,
    ORG_ID,
    SITE_A_ID,
    SITE_B_ID,
    TEST_IDENTITY_SECRET,
)

TEST_DB_NAME = "sop2512_it"

TRUNCATE_SQL = (
    "TRUNCATE TABLE sop_identity_nonces, sop_run_events, sop_run_steps, sop_runs, "
    "sop_template_step_dependencies, sop_template_steps, "
    "sop_template_version_sites, sop_template_versions, sop_templates "
    "RESTART IDENTITY CASCADE"
)


def _admin_url() -> str:
    raw = (os.environ.get("SOP_TEST_ADMIN_URL") or "").strip()
    if not raw:
        pytest.exit(
            "SOP_TEST_ADMIN_URL is required (PostgreSQL 16 admin connection string); "
            "see README section 'Running the tests'",
            returncode=2,
        )
    return raw


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """Create a throwaway database, migrate it with Alembic, drop it afterwards."""

    admin = make_url(_admin_url())
    test_url = admin.set(database=TEST_DB_NAME)
    admin_conninfo = str(admin.set(drivername="postgresql").render_as_string(hide_password=False))
    test_dsn = test_url.render_as_string(hide_password=False)

    with psycopg.connect(admin_conninfo, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')

    env = {**os.environ, "SOP_DATABASE_URL": test_dsn}
    migration = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    if migration.returncode != 0:
        raise RuntimeError("alembic upgrade failed:\n" + migration.stderr)
    print("[conftest] alembic upgrade head (fresh database):\n" + migration.stderr)

    try:
        yield test_dsn
    finally:
        with psycopg.connect(admin_conninfo, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)')


@pytest.fixture(scope="session")
def engine(database_url: str):
    eng = create_engine(database_url, pool_pre_ping=True, future=True)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture(scope="session")
def session_factory(engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


@pytest.fixture(autouse=True)
def clean_db(engine) -> Iterator[None]:
    with engine.begin() as conn:
        conn.execute(text(TRUNCATE_SQL))
    yield


@pytest.fixture()
def db(session_factory) -> Iterator[Session]:
    with session_factory() as session:
        yield session


@pytest.fixture()
def crm() -> StubCrm:
    return StubCrm(
        employees=[
            Employee(id=EMPLOYEE_ID, org_id=ORG_ID, name="测试销售"),
            Employee(id=MANAGER_ID, org_id=ORG_ID, name="测试主管"),
            Employee(id=INTERN_ID, org_id=ORG_ID, name="无权限实习生"),
        ],
        objects=[
            BizObject(
                id=OBJECT_A_ID,
                org_id=ORG_ID,
                site_id=SITE_A_ID,
                object_type=BIZ_OBJECT_TYPE,
                title="虚构会员企业甲",
            ),
            BizObject(
                id=OBJECT_B_ID,
                org_id=ORG_ID,
                site_id=SITE_B_ID,
                object_type=BIZ_OBJECT_TYPE,
                title="虚构会员企业乙",
            ),
        ],
        viewers={
            OBJECT_A_ID: {EMPLOYEE_ID, MANAGER_ID},
            OBJECT_B_ID: {EMPLOYEE_ID, MANAGER_ID},
        },
    )


@pytest.fixture()
def seeded(db):
    from tests.factories import seed_template

    return seed_template(db)


@pytest.fixture()
def client(session_factory, engine, crm) -> Iterator[TestClient]:
    settings = Settings(
        database_url=str(engine.url),
        crm_mode="stub",
        identity_hmac_secret=TEST_IDENTITY_SECRET,
    )
    app = create_app(settings, crm=crm, engine=engine, session_factory=session_factory)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def client_without_identity_secret(session_factory, engine, crm) -> Iterator[TestClient]:
    """An app that was started without a verification secret: it must fail closed."""

    settings = Settings(database_url=str(engine.url), crm_mode="stub", identity_hmac_secret=None)
    app = create_app(settings, crm=crm, engine=engine, session_factory=session_factory)
    with TestClient(app) as test_client:
        yield test_client
