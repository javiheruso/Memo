# R1 experimental isolation closure

Status: closed. This closure covers only the B4.2 experimental-harness database isolation change. No product code, real database, service, `.env`, model, or historical evaluation result was modified.

## Read-only restoration confirmation

A read-only check of the local system PostgreSQL at `127.0.0.1:5432/memo` was performed with explicit `psql` `READ ONLY` transactions, without importing Memo/Alembic, reading `.env`, running migrations, or writing data. It confirmed:

- PostgreSQL 18.7, user and database `memo`.
- `alembic_version` contains exactly one row: `f2a1b3c4d5e6`.
- `public` schema has 24 tables (`alembic_version` plus 23 application tables); all application tables are empty.
- Extensions `plpgsql 1.0` and `vector 0.8.1` are present.
- The active compose database on `127.0.0.1:5433` was out of scope and was not rechecked.

This confirms the restoration recorded in `docs/b4.2-isolation-incident.md` without further database or service actions.

## Isolation mechanisms

Implemented in `scripts/b4_2_eval/db_env.py` and `scripts/b4_2_eval/main.py`:

- Explicit `DisposableTarget` identity: harness-owned container name/ID, `pgvector/pgvector:pg16` image, loopback host/port, database, user, exclusive random password, and a per-run random marker.
- Harness-owned container startup: marker-bound container name, user, and database; random credentials; labels `memo.r1.role=disposable-db` and `memo.r1.marker=<marker>`; environment `MEMO_R1_MARKER`; database setting `memo.r1_marker`; and a non-ambient loopback port (5432/5433 refused).
- Fail-closed URL and target validation: rejects non-loopback hosts, ambient/default ports and database/user names, weak or shared credentials, implicit port or credentials, query/fragment components, non-PostgreSQL schemes, and mismatches against the expected target or marker.
- Pre-import guard: `assert_no_premature_state()` rejects `app`, `alembic`, and `migrations` imports and initialized SQLAlchemy engine/connection/session objects before configuration.
- Isolated process configuration: `configure_app_process()` requires an explicit target and matching URL, uses a clean temporary working directory outside the repository (no repository `.env`), sets isolated deterministic evaluation settings, clears `MEMO_TEST_DATABASE_URL` and proxy variables, and validates the effective Memo settings and separated secrets.
- Live identity verification: `verify_disposable_container()` checks container ID, name, running state, image, labels, environment, and loopback port binding via `docker inspect`. `preflight_effective_target()` checks the engine URL, effective `current_database()`, `current_user`, and `current_setting('memo.r1_marker', true)`, and re-verifies container identity. It runs before migrations, after migrations, before scenario preparation, and before boundary checks.
- Fail-closed CLI: `main.py` rejects `--database-url` and always uses a harness-managed disposable target, with container and temporary-directory cleanup in `finally`.

Any discrepancy raises `EvaluationBlocker`; there is no ambient or alternate fallback.

## Validation

- Negative tests (`tests/test_b4_2_isolation_r1.py`): **54 passed**, 1 skipped in the default run. They cover wrong destinations/ports/databases/users/credentials/schemes/query-fragments, target mismatches, invalid container and marker identities, ambient settings/environment/repository cwd/`.env`, premature Memo or Alembic imports, premature initialized SQLAlchemy connections, replaced/deleted/non-running/wrong-image/label/environment/port containers, invalid effective database/user/marker identity, wrong engine URLs, missing active targets, and fail-closed `--database-url`.
- Opt-in skip reason: `test_positive_disposable_postgres_identity_validation` is skipped by default because it is an opt-in live validation requiring `MEMO_R1_RUN_DISPOSABLE_PG=1` (`opt-in live disposable PostgreSQL validation; requires MEMO_R1_RUN_DISPOSABLE_PG=1`). The default suite does not start containers, connect to databases, run migrations, or call models.
- Live disposable PostgreSQL validation: **PASS**. With `MEMO_R1_RUN_DISPOSABLE_PG=1`, a minimal disposable `pgvector/pgvector:pg16` container was started with a per-run marker; preflight matched effective database, user, and marker identity; teardown reported `removed=true` and `still_exists=false`.
- Independent audit: **PASS**.

## Residual risks

- Import-time global `app.core.config.settings` remains a sharp edge for any script or harness that imports Memo/Alembic before configuring environment and working directory; R1 enforces the guard in the B4.2 harness, not globally.
- The isolation checks are harness code, not infrastructure policy; new harnesses or direct SQL/`psql` usage can bypass them unless they adopt the same preflight.
- Container identity is checked before and after preflight, but a race between preflight and a later mutation is not fully eliminated without runtime ownership/locking guarantees.
- The local PostgreSQL restoration confirmation is point-in-time and read-only; the active compose database on port 5433 was not rechecked.
- Live validation depends on Docker and a local `pgvector/pgvector:pg16` image and fails closed if either is unavailable.
- R1 addresses experimental database isolation only; B4.2 model/grounding findings and R3 implementation remain out of scope.

## Mandatory requirement for future experimental harnesses

Before any Memo/Alembic import, and before any database connection or mutation, every future experimental harness MUST:

1. Create or select an explicitly harness-owned disposable database target with a unique per-run marker, exclusive credentials, loopback-only access, and non-ambient port/database/user; never fall back to ambient or default configuration.
2. Configure the isolated environment and temporary working directory before importing Memo/Alembic modules, rejecting premature imports or initialized SQLAlchemy objects.
3. Verify container identity and the effective connection (`current_database()`, `current_user`, per-run marker) before migrations, truncation, seeding, fixtures, or scenario execution, aborting on any mismatch.
4. Verify cleanup and record non-secret target evidence; never use ambient/default databases or external `--database-url` targets.
