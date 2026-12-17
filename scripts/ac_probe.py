"""Live acceptance-criteria probe against a real PostgreSQL 16 database.

Prints one block per acceptance criterion: the request that was sent, the
HTTP status, the response body and the rows that landed in PostgreSQL.
Intended for evidence capture (see README "Acceptance criteria"):

    python scripts/ac_probe.py > evidence/ac-states.log

The target database is SOP_DATABASE_URL, which must already be migrated to
alembic head. The script truncates the SOP tables it owns before seeding, so
never point it at a database that holds real data.
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import Settings
from app.crm import BizObject, Employee, StubCrm
from app.db import create_session_factory
from app.main import create_app
from app.services.runs import start_run
from app.services.templates import load_lineage
from tests.constants import (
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
    TEMPLATE_CODE,
    auth_headers,
)
from tests.factories import DEFAULT_STEPS, seed_template


def show(title: str, payload: dict) -> None:
    print("=" * 72)
    print(title)
    print("=" * 72)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    print()


def main() -> int:
    database_url = (os.environ.get("SOP_DATABASE_URL") or "").strip()
    if not database_url:
        print("SOP_DATABASE_URL is required", file=sys.stderr)
        return 2

    engine = create_engine(database_url, pool_pre_ping=True, future=True)
    session_factory = create_session_factory(engine)
    crm = StubCrm(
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
    identity_secret = (os.environ.get("SOP_IDENTITY_HMAC_SECRET") or "").strip() or TEST_IDENTITY_SECRET
    settings = Settings(
        database_url=database_url, crm_mode="stub", identity_hmac_secret=identity_secret
    )
    app = create_app(settings, crm=crm, engine=engine, session_factory=session_factory)

    with engine.connect() as conn:
        pg_version = conn.execute(text("SELECT version()")).scalar_one()
        vector_version = conn.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one_or_none()
    print(f"PostgreSQL: {pg_version}")
    print(f"pgvector: {vector_version}")
    print()

    with engine.begin() as conn:
        conn.execute(text(
            "TRUNCATE TABLE sop_run_events, sop_run_steps, sop_runs, "
            "sop_template_step_dependencies, sop_template_steps, "
            "sop_template_version_sites, sop_template_versions, sop_templates "
            "RESTART IDENTITY CASCADE"
        ))

    with session_factory() as session:
        seed_template(session)

    with TestClient(app) as client:
        payload = {
            "template_code": TEMPLATE_CODE,
            "biz_object_type": BIZ_OBJECT_TYPE,
            "biz_object_id": str(OBJECT_A_ID),
        }

        # AC1: two manual triggers, same template and same object.
        run_path = "/api/sop/runs"
        first = client.post(
            run_path, json=payload, headers=auth_headers(EMPLOYEE_ID, method="POST", path=run_path)
        )
        second = client.post(
            run_path, json=payload, headers=auth_headers(EMPLOYEE_ID, method="POST", path=run_path)
        )
        with engine.connect() as conn:
            run_rows = conn.execute(text(
                "SELECT count(*) FROM sop_runs WHERE template_id = "
                "(SELECT id FROM sop_templates WHERE code = :code) AND biz_object_id = :obj"
            ), {"code": TEMPLATE_CODE, "obj": OBJECT_A_ID}).scalar_one()
        show("AC1 repeat trigger returns the same run id", {
            "first_status": first.status_code,
            "first_run_id": first.json().get("run_id"),
            "first_reused": first.json().get("reused"),
            "second_status": second.status_code,
            "second_run_id": second.json().get("run_id"),
            "second_reused": second.json().get("reused"),
            "same_id": first.json().get("run_id") == second.json().get("run_id"),
            "sop_runs_rows_for_object": run_rows,
        })

        # AC2: the template is only applicable to site A; object B lives on site B.
        not_applicable = client.post(
            "/api/sop/runs",
            json={**payload, "biz_object_id": str(OBJECT_B_ID)},
            headers=auth_headers(EMPLOYEE_ID, method="POST", path=run_path),
        )
        show("AC2 template not applicable to the site returns 422", {
            "status": not_applicable.status_code,
            "body": not_applicable.json(),
        })

        # AC3: only steps without prerequisites get todos.
        run_id = first.json()["run_id"]
        detail_path = f"/api/sop/runs/{run_id}"
        detail = client.get(
            detail_path, headers=auth_headers(EMPLOYEE_ID, method="GET", path=detail_path)
        )
        plan = detail.json()["plan"]
        dependency_free = [step["step_key"] for step in plan if not step["depends_on"]]
        with engine.connect() as conn:
            todo_count = conn.execute(
                text("SELECT count(*) FROM sop_run_steps WHERE run_id = :rid"),
                {"rid": run_id},
            ).scalar_one()
            todo_keys = conn.execute(
                text("SELECT step_key FROM sop_run_steps WHERE run_id = :rid ORDER BY sequence"),
                {"rid": run_id},
            ).scalars().all()
        show("AC3 only dependency-free steps get todos", {
            "run_id": run_id,
            "snapshot_step_count": len(plan),
            "plan": [
                {"step_key": s["step_key"], "depends_on": s["depends_on"]} for s in plan
            ],
            "dependency_free_steps": dependency_free,
            "rows_in_sop_run_steps": todo_count,
            "todo_step_keys": todo_keys,
        })

        # AC4: an employee without access to the object is refused.
        denied = client.post(
            run_path, json=payload, headers=auth_headers(INTERN_ID, method="POST", path=run_path)
        )
        show("AC4 employee without object access gets 403", {
            "status": denied.status_code,
            "body": denied.json(),
        })

        # Identity assertion: unsigned, tampered and replayed calls are refused.
        unsigned = client.post(
            run_path, json=payload, headers={"X-Employee-Id": str(EMPLOYEE_ID)}
        )
        tampered_headers = auth_headers(EMPLOYEE_ID, method="POST", path=run_path)
        tampered_signature = tampered_headers["X-Identity-Signature"]
        tampered_headers["X-Identity-Signature"] = (
            "0" if tampered_signature[0] != "0" else "1"
        ) + tampered_signature[1:]
        tampered = client.post(run_path, json=payload, headers=tampered_headers)
        replay_headers = auth_headers(EMPLOYEE_ID, method="POST", path=run_path)
        replay_first = client.post(run_path, json=payload, headers=replay_headers)
        replay_second = client.post(run_path, json=payload, headers=replay_headers)
        show("Identity assertion: unsigned / tampered / replayed", {
            "unsigned_status": unsigned.status_code,
            "unsigned_code": unsigned.json().get("detail", {}).get("code"),
            "tampered_status": tampered.status_code,
            "tampered_code": tampered.json().get("detail", {}).get("code"),
            "replay_first_status": replay_first.status_code,
            "replay_second_status": replay_second.status_code,
            "replay_second_code": replay_second.json().get("detail", {}).get("code"),
        })

    # Direct start_run call (no HTTP): the required crm gateway writes the 「启动 SOP」
    # timeline entry. A second template lineage is used so this creates a new run
    # without touching the still-running AC1 instance on the default template.
    direct_code = "sop.direct_call_probe"
    with session_factory() as session:
        seed_template(session, code=direct_code, name="直接调用验证 SOP")
    direct_crm = StubCrm(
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
        ],
        viewers={OBJECT_A_ID: {EMPLOYEE_ID, MANAGER_ID}},
    )
    with session_factory() as session:
        with session.begin():
            lineage = load_lineage(session, org_id=ORG_ID, code=direct_code)
            biz_object = direct_crm.get_object(
                org_id=ORG_ID, object_type=BIZ_OBJECT_TYPE, object_id=OBJECT_A_ID
            )
            direct_result = start_run(
                session,
                lineage=lineage,
                biz_object=biz_object,
                site_id=biz_object.site_id,
                source="automation",
                actor_id=EMPLOYEE_ID,
                crm=direct_crm,
            )
            direct_reused = direct_result.reused
            direct_run_id = str(direct_result.run.id)
            direct_todo_keys = [todo.step_key for todo in direct_result.todos]
    crm_parameter = inspect.signature(start_run).parameters["crm"]
    direct_entries = direct_crm.timeline_for(OBJECT_A_ID)
    show("Direct start_run call (no HTTP): required crm writes the 启动 SOP timeline", {
        "crm_parameter_required": crm_parameter.default is inspect.Parameter.empty,
        "crm_parameter_kind": str(crm_parameter.kind),
        "source": "automation",
        "run_id": direct_run_id,
        "reused": direct_reused,
        "todo_step_keys": direct_todo_keys,
        "timeline_entry_count": len(direct_entries),
        "timeline": [
            {
                "entry_id": str(entry.entry_id),
                "org_id": str(entry.org_id),
                "biz_object_id": str(entry.biz_object_id),
                "actor_id": str(entry.actor_id),
                "kind": entry.kind,
                "title": entry.title,
                "body": entry.body,
            }
            for entry in direct_entries
        ],
    })

    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
