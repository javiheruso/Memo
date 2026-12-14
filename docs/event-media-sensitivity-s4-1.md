# S4.1 — explicit event and media sensitivity

S4.1 adds an explicit, nullable sensitivity classification to **events** and
**media** using the same pattern as S1/S2. Event sensitivity propagates through
the B1 reader into B2 participant connections, where the existing gate already
blocks unclassified and above-threshold events. Event and Media sensitivity are
persisted and exposed through the existing admin create/read schemas, but no
sensitivity edit endpoint or UI exists; media stays outside the relational and
B2 graph.

## Quick path

1. Review the schema and migration: `events.sensitivity_level` and
   `media.sensitivity_level` are nullable and reuse the existing
   `sensitivity_level` enum.
2. Use `EventRepository.set_sensitivity_level(id, level)` or
   `MediaRepository.set_sensitivity_level(id, level)` for internal edits; pass
   `None` to revoke.
3. Run the focused verification below; the live PostgreSQL migration was
   validated on an isolated temporary instance (PostgreSQL 16.15 + pgvector
   0.8.7).

## Scope and non-goals

In scope:

- nullable `events.sensitivity_level` and `media.sensitivity_level` reusing the
  existing `SensitivityLevel` (`low`/`medium`/`high`);
- `NULL` means *unclassified*, never `low`; no fourth enum value, no default,
  no backfill and no index;
- one linear reversible Alembic migration after `d4a1b2c3e4f5` that reuses the
  PostgreSQL enum with `create_type=False`;
- Event/Media ORM, Pydantic schemas, repository create/read and internal
  update/revoke primitive;
- event propagation in `event_participants_for_persons` and
  `connections_for_persons`, plus an optional SQL filter before `limit` with
  `include_unclassified`;
- B2 event classification through the existing gate (no B2 query change);
- an isolated fictional evaluation profile and focused tests.

Out of scope (not implemented): S4.2/S4.3/S3.3, onboarding, new admin
sensitivity-edit endpoints or UI, public endpoints or UI, conversational
integration, `StructuredRetriever` or `ContextBuilder` filtering, media in the
B2 graph, person sensitivity, dependencies, indexes, backfill, defaults, real or
production databases, `.env`, `recursos/`, product Docker, commits and pushes.
The isolated temporary PostgreSQL instance used only for migration validation is
not the product database or product Docker environment.

## Schema and migration

The single Alembic revision `e5b6c7d8f9a0` follows `d4a1b2c3e4f5` and adds or
drops only the two nullable columns:

```python
postgresql.ENUM("low", "medium", "high", name="sensitivity_level", create_type=False)
```

`create_type=False` guarantees the migration never emits `CREATE TYPE` or
`DROP TYPE` for the shared enum already created by the baseline migration. On
SQLite the same type renders as exactly `VARCHAR(6)`. There is no default,
backfill or index.

Migration verification:

- SQLite: `tests/test_event_media_sensitivity_migration.py` exercises upgrade,
  downgrade and historical `NULL` preservation against an isolated temporary
  database.
- PostgreSQL live: validated against an isolated temporary instance running
  PostgreSQL 16.15 + pgvector 0.8.7, exercising upgrade and downgrade. Offline
  SQL for both directions is also rendered and asserted to add or drop both
  columns without `CREATE TYPE` / `DROP TYPE`, `DEFAULT` or `CREATE INDEX`. No
  real or production database is contacted, and the product Docker environment
  is not touched.

## Create / read / update / revoke

| Surface | Decision |
|---|---|
| `EventCreate.sensitivity_level` / `MediaCreate.sensitivity_level` | `SensitivityLevel \| None = None`; omission stores `NULL` (unclassified). Unknown/fourth values fail validation. |
| `EventRead.sensitivity_level` / `MediaRead.sensitivity_level` | Exposes the stored level, or `null` when unclassified. |
| `EventSensitivityUpdate` / `MediaSensitivityUpdate` | Required-but-nullable `sensitivity_level` with `extra="forbid"`. Omitted fails validation; `null` revokes; a level sets it. |
| `EventRepository.set_sensitivity_level(id, level)` / `MediaRepository.set_sensitivity_level(id, level)` | Required positional argument; omitting raises `TypeError`; `None` is the explicit revoke; unknown id returns `None`. |

The update primitive changes only `sensitivity_level`. For Event, title,
description, start/end, status, source, people links, row identity and
`created_at` are preserved; `updated_at` refreshes through its existing ORM
`onupdate`. For Media, media type, storage path, title, description, approximate
date, place text, source, people links, row identity and `created_at` are
preserved; Media has no `updated_at`. No sensitivity edit endpoint or UI was
added. The existing admin create/read JSON endpoints for Event and Media reuse
`EventCreate`/`EventRead` and `MediaCreate`/`MediaRead`, so they expose
`sensitivity_level` on create and read; no admin edit endpoint or UI changes it.

## Reader and B2 event behavior

`RelationalReader.event_participants_for_persons` now selects and propagates
`Event.sensitivity_level` to each `Connection` and accepts:

- `sensitivity_levels`: optional SQL allowlist applied **before** `limit`, so
  excluded rows never consume a slot;
- `include_unclassified`: only includes stored `NULL` rows when explicitly
  `True`; with no allowlist the default is the previous unfiltered behaviour.

`connections_for_persons` forwards `event_sensitivity_levels` and
`event_include_unclassified`. `NULL` is never coerced to `low`.

`RelationalRetriever` (B2) receives the propagated event level on event
participant connections and uses its existing in-memory gate:

| Stored event level | Default B2 scope (`max_sensitivity=low`) | Result |
|---|---|---|
| `low` | eligible (subject to lifecycle/role checks) | authorized, sensitivity `low`, classified |
| `medium` / `high` | blocked | `sensitivity_above_threshold` |
| `NULL` or revoked | blocked | `unclassified_sensitivity`; stays unclassified under explicit `allow_unclassified=True` |

B2 deliberately does **not** pass the reader's SQL-level event sensitivity
filter: it keeps the wider read and classifies in memory so blocked-event
diagnostics and truncation are preserved, matching relationships and facts and
leaving the historical B0/B1/B2/S1/S2 cases unchanged. Lifecycle rules are
unchanged: `planned`/`confirmed`/`completed` are eligible, while `cancelled` is
withheld even when classified `low`. Media is not added to the B2 graph.

## Evaluation profile (fictional, isolated)

`benchmarks/relational_sensitivity_s4_1/` seeds a fictional family with four
events: `Blanca` (`low`), `Ciro` (`medium`), `Dalia` (`high`) and `Elsa`
(`NULL`), plus the same shape with every event unclassified. It runs the real
read-only B2 retriever; historical B0/B1/B2/S1/S2 benchmarks are untouched.

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= MEMO_CHAT_SESSION_SECRET= \
  MEMO_ENVIRONMENT=development PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m benchmarks.relational_sensitivity_s4_1.run
```

Results on the isolated SQLite profile:

| profile | max | allow_unclassified | authorized_events | blocked unclassified | blocked above threshold |
|---|---|---|---|---|---|
| b2_unclassified_events | low | false | — | 4 | 0 |
| b2_unclassified_events | medium | false | — | 4 | 0 |
| b2_unclassified_events | high | false | — | 4 | 0 |
| b2_unclassified_events | any | true | Blanca, Ciro, Dalia, Elsa | 0 | 0 |
| s4_1_classified_events | low | false | Blanca | 1 | 2 |
| s4_1_classified_events | medium | false | Blanca, Ciro | 1 | 1 |
| s4_1_classified_events | high | false | Blanca, Ciro, Dalia | 1 | 0 |
| s4_1_classified_events | low | true | Blanca, Elsa | 0 | 2 |
| s4_1_classified_events | medium | true | Blanca, Ciro, Elsa | 0 | 1 |
| s4_1_classified_events | high | true | Blanca, Ciro, Dalia, Elsa | 0 | 0 |

Interpretation: classification restores usable B2 recall for events at or
below the caller threshold, while `NULL` stays blocked by default and
above-threshold events remain auditable as blocked diagnostics. `Elsa` still
requires explicit `allow_unclassified=True` and is never reported as `low`.

## Compatibility and limits

- S1 relationship and S2 fact semantics are unchanged; event filtering does not
  alter relationship/fact reads or related-fact path combination.
- Media sensitivity is stored data only: it is not in the B1 relational graph
  or B2 retrieval, and no `StructuredRetriever`/`ContextBuilder`/conversational
  path consults it.
- Events and media historical rows stay `NULL` until a human classifies them;
  `allow_unclassified` remains a laboratory/test switch, never a product
  default.
- No admin sensitivity edit endpoint or UI was added yet; any future edit
  surface must use the existing authentication boundary. Existing admin
  create/read JSON endpoints for Event and Media expose `sensitivity_level`
  only because they reuse the updated create/read schemas.

## Verification

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= MEMO_CHAT_SESSION_SECRET= \
  MEMO_ENVIRONMENT=development PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest \
  tests/test_event_media_sensitivity.py \
  tests/test_event_media_sensitivity_migration.py \
  tests/test_relational_sensitivity_s4_1_profile.py -q
```

## Checklist

- [x] Events and media expose nullable `sensitivity_level`; `NULL` is unclassified.
- [x] Create/read/update/revoke semantics and attribute preservation are covered.
- [x] Migration is linear after `d4a1b2c3e4f5`, reversible and never creates/drops the shared enum.
- [x] Event reader propagation and SQL filter-before-limit are covered.
- [x] B2 blocks unclassified/above-threshold events, allows low and preserves diagnostics.
- [x] S1/S2 compatibility and media exclusion from B2 are covered.
- [x] No sensitivity edit endpoint or UI was added; existing admin create/read endpoints expose `sensitivity_level` via schema reuse.
- [x] Focused tests and benchmark pass on isolated SQLite.
- [x] Live PostgreSQL migration was validated on an isolated temporary PG 16.15 + pgvector 0.8.7 instance.
- [x] Conversational integration remains out of scope; S4.1 does not claim conversational protection.

## Next step

No further sensitivity slice is part of S4.1. Any conversational integration,
admin classification surface, media graph work or person-level sensitivity must
be a separate approved change.
