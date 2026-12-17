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
  `start_run` requires the CRM gateway (`crm: CrmGateway`, keyword-only), so
  every trigger path — manual or future — writes that entry; skipping is not
  possible by omitting the argument.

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
  identity.py     HMAC verification of the gateway identity assertion
  crm.py          CRM boundary: protocol, in-process stub, HTTP adapter
  errors.py       error codes and the exception handler
  main.py         application factory
alembic/          real migrations (0001 schema, 0002 partial unique index, 0003 identity nonces)
scripts/          ac_probe.py: live acceptance-criteria evidence capture;
                  collect_evidence.py: regenerates evidence/ as UTF-8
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
| `SOP_IDENTITY_HMAC_SECRET` | **yes** | shared secret the gateway uses to sign the caller assertion; without it the service refuses every request (`identity_secret_missing`) |
| `SOP_IDENTITY_MAX_SKEW_SECONDS` | no (default 300) | accepted clock skew for the assertion timestamp |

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
INFO  [alembic.runtime.migration] Running upgrade 0002_running_run_unique -> 0003_identity_nonces, ...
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

* `GET /healthz` -> `{"status":"ok","environment":"local","crm_mode":"stub"}` (process is up)
* `GET /readyz` -> `{"status":"ready"}` after a `SELECT 1`

## Manual trigger

```http
POST /api/sop/runs
X-Employee-Id: <employee uuid>
X-Identity-Timestamp: <unix seconds>
X-Identity-Nonce: <at least 32 random hex characters>
X-Identity-Signature: <hex HMAC-SHA256>
Content-Type: application/json

{"template_code":"sop.member_onboarding","biz_object_type":"crm.account","biz_object_id":"<uuid>"}
```

* `201` new instance, `200` replay of the existing running instance
  (`reused: true`). Body: `run_id`, `status`, `source`, `site_id`,
  `template_code`, `template_version`, `todo_count`, `todos`.
* `GET /api/sop/runs/{run_id}` returns the frozen plan and current todos.
* `POST /api/sop/runs/{run_id}/steps/{step_key}/complete` closes a todo and
  materializes the steps that just became ready.

The five headers above form a signed identity assertion that the API gateway
injects **after** it authenticates the employee. The service does not trust
`X-Employee-Id` on its own: it recomputes HMAC-SHA256 over

```
<METHOD>\n<PATH>\n<employee id>\n<timestamp>\n<nonce>
```

with `SOP_IDENTITY_HMAC_SECRET` and compares it in constant time
(`hmac.compare_digest`). Timestamps outside ±`SOP_IDENTITY_MAX_SKEW_SECONDS`
are refused, and every nonce is stored in `sop_identity_nonces`; the unique
index turns a replay into `identity_nonce_replayed`, even across workers. A GET
or a step-completion POST must be signed with its own method and path.

Because only the gateway knows the secret, a spoofed `X-Employee-Id` cannot
mint a valid signature. With no secret configured the verifier fails closed,
and a validly signed caller that lacks object access still gets `403` (the
signature proves who called; it does not grant object permissions). When S2-CRM
lands, only the gateway assembly changes; domain code and this verification are
unchanged.

### Error codes

| HTTP | code | when |
| --- | --- | --- |
| 401 | `identity_assertion_missing` | an assertion header is absent or malformed |
| 401 | `identity_signature_invalid` | HMAC does not match |
| 401 | `identity_timestamp_expired` | timestamp outside the accepted window |
| 401 | `identity_nonce_replayed` | this signed assertion was already used |
| 401 | `employee_unknown` | signature is valid but CRM does not know the employee |
| 403 | `biz_object_access_denied` | caller cannot see the business object |
| 404 | `biz_object_not_found` | CRM does not know the object |
| 404 | `sop_template_not_found` | unknown template code |
| 409 | `no_published_version` | template exists but nothing is published |
| 422 | `template_not_applicable` | no published version applies to the object site |
| 422 | `template_graph_invalid` | dependency cycle or dangling step reference |
| 409 | `sop_run_not_running` | completing a step of a closed run |
| 404 | `sop_run_step_not_found` | unknown step key |
| 503 | `crm_unavailable` | CRM boundary unreachable |
| 503 | `identity_secret_missing` | `SOP_IDENTITY_HMAC_SECRET` is not configured (fail closed) |

## Tests

The suite needs an admin connection string so it can create and drop its own
throwaway database; it runs real Alembic migrations and real SQL on
PostgreSQL 16. Nothing is mocked at the database layer, and there is no SQLite
or fakeredis fallback. The CRM boundary is the in-process `StubCrm`.

```bash
export SOP_TEST_ADMIN_URL='postgresql+psycopg://postgres:${SOP_DB_PASSWORD}@db.internal:5432/postgres'
pytest -q
```

Expected: **31 passed** (the evidence run took 14 min 01 s on the shared
PostgreSQL 16 instance; wall time depends on database load). A verbose run with
every test name is in `evidence/pytest.log`. The suite has 5 acceptance,
13 lifecycle, 5 platform baseline, 3 CRM HTTP adapter and 5 identity tests.

| Test file | What it covers |
| --- | --- |
| `tests/test_acceptance_criteria.py` | the four acceptance criteria plus the happy path for a manager |
| `tests/test_run_lifecycle.py` | version selection, snapshot immutability, timeline write (HTTP and direct `start_run` call), `crm` required parameter, timeline outage, progressive materialization, concurrent triggers, 404/409/401/cycle handling |
| `tests/test_platform_baseline.py` | server is PostgreSQL 16, pgvector installed, Alembic head == models, partial unique index present |
| `tests/test_crm_http_adapter.py` | HTTP CRM adapter mapping, method/path/query/body contract for every S2-CRM integration point (visibility check is POST with JSON body), and error translation |
| `tests/test_identity_assertion.py` | signed assertion required, tampered signature, expired timestamp, replayed nonce, secret-missing fail closed |

## Acceptance criteria

Captured live against the migrated database with `python scripts/ac_probe.py`
(output: `evidence/ac-states.log`):

| AC | Request | Observed |
| --- | --- | --- |
| 1. repeat trigger returns the same instance id | two `POST /api/sop/runs` for the same template + object | first `201`, second `200` with the same `run_id`, `sop_runs` rows for the object = 1 |
| 2. template not applicable to the site -> 422 | trigger on an object on site B while the template only applies to site A | `422`, code `template_not_applicable` |
| 3. only dependency-free steps get todos | run with a 4-step chain | snapshot has 4 steps, `sop_run_steps` has exactly 1 row (`collect_docs`) |
| 4. employee without object access -> 403 | trigger with an employee id that is not a viewer | `403`, code `biz_object_access_denied` |
| identity. unsigned / forged / stale / replayed assertion -> 401 | same endpoint without a valid signature, with a tampered signature, with an old timestamp, or reusing a nonce | `401` with `identity_assertion_missing` / `identity_signature_invalid` / `identity_timestamp_expired` / `identity_nonce_replayed`; a validly signed caller without object access still gets `403`, never `401` |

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
  stays 201. Losing the audit line must not lose the run. `crm` is a required
  keyword-only parameter of `start_run`, not an optional one: there is no
  silent skip path. A direct call (`start_run(...)` without HTTP) writes the
  same `sop_started` / `启动 SOP` entry, covered by
  `tests/test_run_lifecycle.py::test_start_run_direct_call_requires_crm_and_writes_timeline`.
* **Check order protects information.** Identity (401), object existence (404),
  object visibility (403), template (404) and site applicability (422) are
  checked in that order, so an unauthorized caller cannot probe template data.
* **Identity is verified, not delegated blindly.** Missing, forged, stale and
  replayed assertions are refused; nonces live in a table so the guarantee
  holds across workers. A valid signature proves the gateway authenticated that
  employee, while object-level authorization stays a separate CRM check (403).

## CRM integration points (ticket S2-CRM)

The service depends on the CRM boundary through `app/crm.py`. The HTTP adapter
 (`HttpCrmGateway`) expects these internal endpoints. Every request carries
 `X-CRM-Service-Token` when `SOP_CRM_SERVICE_TOKEN` is configured; object-scoped
 calls also carry `X-Org-Id` (the employee lookup does not):

| Method | Path | Query | JSON request body | `X-Org-Id` | Purpose |
| --- | --- | --- | --- | --- | --- |
| GET | `/internal/v1/employees/{employee_id}` | none | none | not sent | resolve org and display name |
| GET | `/internal/v1/biz-objects/{object_type}/{object_id}` | none | none | required | object exists, site, title |
| POST | `/internal/v1/biz-objects/{object_type}/{object_id}/permissions:check` | none | `{"employee_id":"<employee uuid>"}` | required | may this employee see the object; response `{"allowed":true}` |
| POST | `/internal/v1/biz-objects/{object_type}/{object_id}/timeline` | none | `{"kind":"sop_started","title":"启动 SOP","body":"...","actor_id":"<employee uuid>","occurred_at":"<ISO-8601 timestamp>"}` | required | append `启动 SOP`; response `{"entry_id":"<uuid>"}` |

The visibility check is a **POST** whose `employee_id` travels in the JSON
request body, never in the query string. `permissions:check` returns
`{"allowed": bool}`; the timeline endpoint answers with the created
`entry_id`. `tests/test_crm_http_adapter.py::test_integration_points_use_expected_method_path_query_and_body`
pins the HTTP method, path, query string and body location for all four
integration points at the `httpx.MockTransport` boundary, so an S2-CRM
implementation built from this README will not disagree with the adapter.

`start_run` in `app/services/runs.py` is the instance-creation entry point and
takes the CRM gateway as a required keyword-only argument; the manual trigger
passes the application gateway. See Design notes for the timeline guarantee.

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

All logs are UTF-8 without BOM. `python scripts/collect_evidence.py` creates a
throwaway database (`sop2512_evidence`) from `SOP_TEST_ADMIN_URL`, migrates it,
runs the probe and the four Alembic steps, and records every exit code. The
shared test database is never migrated in place because other tickets use it.
`evidence/ac-states.log` also contains a direct `start_run` block (no HTTP):
the required `crm` parameter is reported, and the resulting `sop_started`
timeline entry (`kind`, `title: 启动 SOP`, body, actor) is printed from the
in-process CRM stub.
