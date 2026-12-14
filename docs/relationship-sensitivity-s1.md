# S1 — explicit relationship sensitivity

This document describes the narrow S1 slice: an explicit, nullable
`relationships.sensitivity_level`, its reversible migration, the internal
create/read/update/revoke primitive, the reader propagation and the pure
sensitivity-combination contract.

S1 deliberately stops before conversational integration. The B2 lab, the
conversation pipeline and the existing B0/B1/B2 case definitions are unchanged.

## Scope and non-goals

In scope:

- nullable `relationships.sensitivity_level` reusing the existing
  `SensitivityLevel` (`low`/`medium`/`high`);
- `NULL` means *unclassified*, never `low`; no fourth enum value, no backfill,
  no index;
- a reversible Alembic migration that never creates or drops the shared
  PostgreSQL `sensitivity_level` enum;
- ORM, Pydantic schema, repository create/read and an internal
  update/revoke primitive;
- reader propagation and SQL filtering before result limits;
- a pure `max_classified` + `has_unclassified` combination contract;
- an isolated fictional evaluation profile compared with the B2 lab;
- tests for NULL, levels, revoke, status preservation and path authorization.

Out of scope: B2 conversation integration, fact/event/person sensitivity,
policies under `conversational/`, `routing/`, `context/`, `prompt/`,
`responders/`, RBAC, dependencies, indexes, public endpoints, real databases,
commits and pushes.

## Schema and migration

`relationships.sensitivity_level` is nullable and reuses the existing
`sensitivity_level` enum:

- `NULL` — unclassified. Historical rows keep `NULL`; there is no backfill.
- `low` / `medium` / `high` — the only accepted values.

The Alembic revision `b7e1f2a3c4d5` adds and drops only the column. It declares
the type as:

```python
postgresql.ENUM("low", "medium", "high", name="sensitivity_level", create_type=False)
```

`create_type=False` is the required safety property: the migration never emits
`CREATE TYPE` or `DROP TYPE` for the shared enum already created by the baseline
for `memories`. On SQLite the same type renders as exactly `VARCHAR(6)`, so
upgrade and downgrade are reversible there too.

Migration verification:

- SQLite: upgrade and downgrade were executed against an isolated temporary
  database created by `tests/test_relationship_sensitivity_migration.py`.
- PostgreSQL: **blocked** in this validation profile because
  `MEMO_TEST_DATABASE_URL` was unset/empty (no explicitly authorized safe test
  database). No ambient or production database was contacted. A live
  upgrade/downgrade must be run deliberately against an authorized safe test
  database.

## Create / read / update / revoke

- `RelationshipCreate.sensitivity_level: SensitivityLevel | None = None`:
  omitting it stores `NULL` (historical/unclassified). An unknown or fourth
  value fails Pydantic validation.
- `RelationshipRead.sensitivity_level: SensitivityLevel | None`: exposes the
  stored classification as `null` when unclassified.
- `RelationshipSensitivityUpdate.sensitivity_level: SensitivityLevel | None`
  is **required but nullable**:
  - omitted -> validation error (never silently treated as `NULL`);
  - `null` -> explicit revoke back to unclassified;
  - `low`/`medium`/`high` -> set that exact level.
- `RelationshipRepository.set_sensitivity_level(id, level)` is the internal
  modification primitive. The argument is required; omitting it is a
  `TypeError`, not a silent write. Passing `None` is the explicit revoke.

Among the domain attributes, the update changes only `sensitivity_level`. Trust
status, endpoints, relationship type/direction, source/provenance, validity
dates, person ids, row identity and `created_at` are preserved. `updated_at` is
the single exception: its `onupdate` refreshes it on every write, so it is
expected to move forward. No HTTP endpoint was added.

## Reader behavior

`RelationalReader.relationships_for_persons` now:

- selects `Relationship.sensitivity_level` and propagates it to every
  `Connection` (outgoing and incoming);
- accepts an optional `sensitivity_levels` allowlist applied in SQL **before**
  `limit`, so an excluded row never consumes a result slot;
- excludes `NULL` rows unless `include_unclassified=True`; when no allowlist is
  given, the default is the previous unfiltered behavior.

`NULL` is never coerced to `low`. The B2 lab keeps reading the wider set and
classifying in memory, because its consumable report must still count blocked
evidence; its behavior is therefore unchanged.

## Pure combination contract

`app/relational/sensitivity.py` defines:

```python
@dataclass(frozen=True, slots=True)
class SensitivityProfile:
    max_classified: SensitivityLevel | None
    has_unclassified: bool

    @property
    def fully_classified(self) -> bool: ...

def combine_sensitivity(
    levels: Iterable[SensitivityLevel | None],
) -> SensitivityProfile: ...
```

The two facts stay independent:

| Evidence | `max_classified` | `has_unclassified` |
|---|---|---|
| `[low, high]` | `high` | `False` |
| `[high, NULL]` | `high` | `True` |
| `[NULL]` | `None` | `True` |
| `[]` | `None` | `False` |

Path authorization considers every required evidence on the path. In
`related_fact`, the relationship hop **and** the fact evidence are both
required; a classified hop cannot promote a path whose fact evidence is still
unclassified. The blocked result preserves `max_classified=high` and
`has_unclassified=True` for diagnostics, rather than collapsing to `None`.

## Evaluation profile (fictional, isolated)

`benchmarks/relational_sensitivity_s1/` defines a fictional profile with
`low`, `medium`, `high` and `NULL` relationships and runs the real B2 retriever
against it. It also seeds the same shape with every relationship unclassified to
reproduce the pre-S1 B2 baseline. Nothing in the original B0/B1/B2 cases is
imported or modified.

Run:

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= MEMO_CHAT_SESSION_SECRET= \
  MEMO_ENVIRONMENT=development PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m benchmarks.relational_sensitivity_s1.run
```

Results on the isolated SQLite profile:

| profile | max | allow_unclassified | authorized | blocked unclassified | blocked above threshold |
|---|---|---|---|---|---|
| b2_unclassified_baseline | low | false | — | 6 | 0 |
| b2_unclassified_baseline | medium | false | — | 6 | 0 |
| b2_unclassified_baseline | high | false | — | 6 | 0 |
| b2_unclassified_baseline | any | true | 6 | 0 | 0 |
| s1_classified | low | false | Bruno, Fabio | 2 | 2 |
| s1_classified | medium | false | Bruno, Carla, Fabio | 2 | 1 |
| s1_classified | high | false | Bruno, Carla, Diego, Fabio | 2 | 0 |
| s1_classified | low | true | Bruno, Elena, Fabio, Gala | 0 | 2 |
| s1_classified | medium | true | Bruno, Carla, Elena, Fabio, Gala | 0 | 1 |
| s1_classified | high | true | 6 | 0 | 0 |

Interpretation: classification restores usable recall for relationships at or
below the caller's threshold while `NULL` stays blocked by default and the
above-threshold rows are blocked with an auditable reason. The residual
`blocked_unclassified` count is the remaining S2 gap.

## No global protection yet

S1 is a data/primitive layer only. It does **not** add a global protection
mechanism:

- `ConversationService`, the router, context builder, prompt builder, responder
  and the public chat flow are untouched;
- relationship sensitivity is not consulted by any conversational path yet;
- `allow_unclassified` remains a laboratory/test mechanism, never a product
  default;
- isolation per profile (per user/family) is still pending;
- target relational queries still need classified **facts** (S2) before they
  can be safely authorized end-to-end.

## Admin authentication for later access

No endpoint was added in S1. When a future admin surface exposes classification
updates, it must sit behind the existing authentication:

- server-rendered admin pages: `Depends(require_admin_ui)` (signed session
  cookie issued by `POST /admin/login`);
- JSON admin API: `Depends(require_admin_api)` (`Authorization: Bearer
  <MEMO_ADMIN_PASSWORD>`).

Both are fail-open only while `MEMO_ADMIN_PASSWORD` is unset, which is the
existing development behavior. S1 does not change that policy, does not add
RBAC and does not add a public endpoint.

## Minimal S2 proposal

The smallest next step that closes the remaining gap for target relational
queries:

1. Add a nullable, unclassified-first classification to the evidence that
   `related_fact` actually needs (facts), reusing `SensitivityLevel` and the
   same reversible/no-backfill migration pattern.
2. Reuse `combine_sensitivity` so a path requires every piece of evidence; do
   not introduce a second policy engine.
3. Add per-profile (user/family) isolation at the query boundary before wiring
   any conversational call site.
4. Only then integrate relationship/fact sensitivity into the conversational
   pipeline, behind the existing authenticated admin surface for classification
   edits.

Events and person-level sensitivity are not required for the first S2 slice and
should stay explicitly unclassified rather than implied `low`.
