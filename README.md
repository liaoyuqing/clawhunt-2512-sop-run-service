# SOP Run Service (ticket 2512)

A small, production-shaped service that starts SOP (standard operating procedure)
instances for member-site business objects and exposes the manual trigger API.

Business rules implemented:

* A manual trigger picks the newest **published** template version that is
  **applicable to the site** of the business object.
* Triggering the same template for the same business object twice returns the
  **same running instance** instead of creating a second one.
* A new instance freezes a snapshot of the template plan, then creates todos
  **only for steps that have no prerequisites**. Later steps become todos when
  their dependencies complete.
* The caller must be allowed to see the business object (checked through the CRM
  boundary); otherwise the request is refused with 403.
* Starting a run appends a `启动 SOP` record to the object timeline through CRM.

## Stack

* Python 3.11+, FastAPI, SQLAlchemy 2 (typed ORM), Alembic, psycopg 3
* PostgreSQL 16 with the pgvector extension enabled (the migration runs
  `CREATE EXTENSION IF NOT EXISTS vector`)
* Redis 7 is part of the platform but deliberately **not on the hot path**:
  uniqueness of a running instance is enforced by a partial unique index in
  PostgreSQL, so no distributed lock is needed and the service stays correct
  when Redis is unavailable. Redis is only a candidate for caching in later
  tickets.

## Layout

```
app/
  api/            HTTP layer: dependency wiring and routes
  services/       domain logic: template resolution and run lifecycle
  models.py       ORM models (audit columns, soft delete, snapshot JSONB)
  crm.py          CRM boundary: protocol, in-process stub, HTTP adapter
  errors.py       error codes and the exception handler
  main.py         application factory
alembic/          real migrations (0001 schema, 0002 partial unique index)
scripts/          ac_probe.py: live acceptance-criteria evidence capture
tests/            pytest suite running against a real PostgreSQL 16 database
evidence/         captured command output referenced by this README
```

Every table carries the platform audit columns `id` (UUID), `org_id`, `site_id`,
`created_at`, `created_by`, `updated_at`, `deleted_at` (soft delete). No monetary
value is stored by this service.

## Install

```bash
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Pinned versions are in `requirements.txt` (FastAPI 0.115.6, SQLAlchemy 2.0.36,
Alembic 1.14.0, psycopg 3.2.3, pydantic 2.10.4, pytest 8.3.4, httpx 0.28.1,
uvicorn 0.34.0).

## Configure

All secrets and connection strings come from environment variables; nothing is
committed. `.env.example` lists the names.

| Variable | Required | Meaning |
| --- | --- | --- |
| `SOP_DATABASE_URL` | yes | SQLAlchemy URL, e.g. `postgresql+psycopg://sop_app:${SOP_DB_PASSWORD}@db.internal:5432/sop` |
| `SOP_CRM_MODE` | no (default `stub`) | `stub` for local work, `http` for the real CRM adapter |
| `SOP_CRM_BASE_URL` | in `http` mode | base URL of the S2-CRM internal API |
| `SOP_CRM_SERVICE_TOKEN` | in `http` mode | service token for the internal API |
| `SOP_CRM_TIMEOUT_SECONDS` | no (default 3) | outbound timeout |

The database role needs DDL rights for migrations and, for the very first
`upgrade`, the right to create the `vector` extension. On managed PostgreSQL the
extension is usually pre-created by the platform team.

## Migrate

```bash
python -m alembic upgrade head
```

Expected output (captured in `evidence/alembic-upgrade.log`):

```
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_sop_schema, initial SOP schema ...
INFO  [alembic.runtime.migration] Running upgrade 0001_sop_schema -> 0002_running_run_unique, ...
```

Check that the migrations fully describe the models:

```bash
python -m alembic check
# No new upgrade operations detected.
```

Downgrade and re-upgrade also work (`evidence/alembic-roundtrip.log`).

## Run

```bash
uvicorn app.main:create_app --factory --port 8000
```

Probes:

* `GET /healthz` -> `{"status":"ok"}` (process is up)
* `GET /readyz` -> `{"status":"ok","database":"ok"}` after a `SELECT 1`

## Manual trigger

```http
POST /api/sop/runs
X-Employee-Id: <employee uuid>
Content-Type: application/json

{"template_code":"sop.member_onboarding","biz_object_type":"crm.account","biz_object_id":"<uuid>"}
```

* `201` new instance, `200` replay of the existing running instance
  (`reused: true`). Body: `run_id`, `status`, `source`, `site_id`,
  `template_code`, `template_version`, `todo_count`, `todos`.
* `GET /api/sop/runs/{run_id}` returns the frozen plan and current todos.
* `POST /api/sop/runs/{run_id}/steps/{step_key}/complete` closes a todo and
  materializes the steps that just became ready.
* `X-Employee-Id` stands in for the identity that the API gateway injects after
  authentication; the service trusts it only from inside the trusted network.

### Error codes

| HTTP | code | when |
| --- | --- | --- |
| 401 | `employee_identity_required`, `employee_unknown` | missing/unusable identity header |
| 403 | `biz_object_access_denied` | caller cannot see the business object |
| 404 | `biz_object_not_found` | CRM does not know the object |
| 404 | `sop_template_not_found` | unknown template code |
| 409 | `no_published_version` | template exists but nothing is published |
| 422 | `template_not_applicable` | no published version applies to the object site |
| 422 | `template_graph_invalid` | dependency cycle or dangling step reference |
| 409 | `sop_run_not_running` | completing a step of a closed run |
| 404 | `sop_run_step_not_found` | unknown step key |
| 503 | `crm_unavailable` | CRM boundary unreachable |

## Tests

The suite needs an admin connection string so it can create and drop its own
throwaway database; it runs real Alembic migrations and real SQL on
PostgreSQL 16. Nothing is mocked at the database layer, and there is no SQLite
or fakeredis fallback. The CRM boundary is the in-process `StubCrm`.

```bash
export SOP_TEST_ADMIN_URL='postgresql+psycopg://postgres:${SOP_DB_PASSWORD}@db.internal:5432/postgres'
pytest -q
```

Expected: **23 passed** (about 35 s). A verbose run with every test name is in
`evidence/pytest.log`.

| Test file | What it covers |
| --- | --- |
| `tests/test_acceptance_criteria.py` | the four acceptance criteria plus the happy path for a manager |
| `tests/test_run_lifecycle.py` | version selection, snapshot immutability, timeline write, timeline outage, progressive materialization, concurrent triggers, 404/409/401/cycle handling |
| `tests/test_platform_baseline.py` | server is PostgreSQL 16, pgvector installed, Alembic head == models, partial unique index present |
| `tests/test_crm_http_adapter.py` | HTTP CRM adapter mapping and error translation (no empty mocks) |

## Acceptance criteria

Captured live against the migrated database with `python scripts/ac_probe.py`
(output: `evidence/ac-states.log`):

| AC | Request | Observed |
| --- | --- | --- |
| 1. repeat trigger returns the same instance id | two `POST /api/sop/runs` for the same template + object | first `201`, second `200` with the same `run_id`, `sop_runs` rows for the object = 1 |
| 2. template not applicable to the site -> 422 | trigger on an object on site B while the template only applies to site A | `422`, code `template_not_applicable` |
| 3. only dependency-free steps get todos | run with a 4-step chain | snapshot has 4 steps, `sop_run_steps` has exactly 1 row (`collect_docs`) |
| 4. employee without object access -> 403 | trigger with an employee id that is not a viewer | `403`, code `biz_object_access_denied` |

## Design notes

* **Idempotency is a database invariant, not a check-then-insert race.** A
  partial unique index on
  `(org_id, template_id, biz_object_type, biz_object_id) WHERE status = 'running' AND deleted_at IS NULL`
  makes a duplicate impossible; the insert uses
  `ON CONFLICT DO NOTHING ... RETURNING id` and reloads the winner when the
  index rejects the row. Two concurrent requests therefore produce one run
  (`tests/test_run_lifecycle.py::test_concurrent_triggers_create_exactly_one_run`).
* **Snapshot, not live template.** The instance stores template, version, steps
  and dependencies as JSONB at start time. Later edits to template versions do
  not move an in-flight run.
* **Timeline is best effort.** If CRM rejects the timeline write, the run is
  still created and a `timeline_write_failed` event is recorded; the response
  stays 201. Losing the audit line must not lose the run.
* **Check order protects information.** Identity (401), object existence (404),
  object visibility (403), template (404) and site applicability (422) are
  checked in that order, so an unauthorized caller cannot probe template data.

## CRM integration points (ticket S2-CRM)

The service depends on the CRM boundary through `app/crm.py`. The HTTP adapter
(`HttpCrmGateway`) expects these internal endpoints, authenticated with
`X-CRM-Service-Token` and `X-Org-Id`:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/internal/v1/employees/{employee_id}` | resolve org and display name |
| GET | `/internal/v1/biz-objects/{object_type}/{object_id}` | object exists, site, title |
| GET | `/internal/v1/biz-objects/{object_type}/{object_id}/permissions:check?employee_id=...` | may this employee see the object |
| POST | `/internal/v1/biz-objects/{object_type}/{object_id}/timeline` | append `启动 SOP` |

For local development and the test suite, `StubCrm` implements the same
protocol with explicit viewer sets and a `fail_timeline` switch. When S2-CRM
lands, only the adapter wiring changes; no domain code changes.

## Evidence

| File | Command |
| --- | --- |
| `evidence/pytest.log` | `pytest -v` |
| `evidence/ac-states.log` | `python scripts/ac_probe.py` |
| `evidence/alembic-upgrade.log` | `python -m alembic upgrade head` on an empty database |
| `evidence/alembic-check.log` | `python -m alembic check` |
| `evidence/alembic-roundtrip.log` | `downgrade base` then `upgrade head` |
| `evidence/db-tables.log` | table and pgvector version summary after migration |
