# S2 — explicit fact sensitivity and path combination

This document describes the narrow S2 slice: an explicit, nullable
`facts.sensitivity_level`, its reversible migration, the internal
create/read/update/revoke primitive, the propagation of fact sensitivity to
relational-fact connections and to related-fact evidence, and the combination of
all required path evidence.

S2 deliberately stops before conversational integration. The B2 lab, the
conversation pipeline, events, person-level sensitivity, policies, routing,
context, prompts, responders, RBAC and the original B0/B1/B2 case definitions
are unchanged.

## Scope and non-goals

In scope:

- nullable `facts.sensitivity_level` reusing the existing `SensitivityLevel`
  (`low`/`medium`/`high`);
- `NULL` means *unclassified*, never `low`; no fourth enum value, no backfill,
  no index;
- a reversible Alembic migration that never creates or drops the shared
  PostgreSQL `sensitivity_level` enum;
- ORM, Pydantic schema, repository create/read and an internal update/revoke
  primitive;
- propagation to the reader's relational-fact `Connection` and to the
  retriever's `FactEvidence`;
- full path combination through the existing `combine_sensitivity` contract;
- an isolated fictional evaluation profile compared with B2 original and S1;
- tests for NULL, levels, revoke, status preservation, withheld states, probable
  no-promotion, path authorization, filter order, ambiguity and truncation.

Out of scope: B2 conversation integration, event sensitivity, person-level
sensitivity, classification of memories or relationships beyond S1, policies
under `conversational/`, `routing/`, `context/`, `prompt/`, `responders/`, RBAC,
dependencies, indexes, public endpoints, real databases, commits and pushes.

## Schema and migration

`facts.sensitivity_level` is nullable and reuses the existing
`sensitivity_level` enum:

- `NULL` — unclassified. Historical rows keep `NULL`; there is no backfill.
- `low` / `medium` / `high` — the only accepted values.

The Alembic revision `c3f8a1d2e5b6` follows S1's `b7e1f2a3c4d5` and adds and
drops only the `facts.sensitivity_level` column. It declares the type as:

```python
postgresql.ENUM("low", "medium", "high", name="sensitivity_level", create_type=False)
```

`create_type=False` is the required safety property: the migration never emits
`CREATE TYPE` or `DROP TYPE` for the shared enum already created by the baseline
(and reused by S1 for relationships). On SQLite the same type renders as exactly
`VARCHAR(6)`, so upgrade and downgrade are reversible there too.

Migration verification:

- SQLite: covered by `tests/test_fact_sensitivity_migration.py`; upgrade,
  downgrade, NULL preservation and the absence of a backfill are asserted.
- PostgreSQL: **blocked** in this validation profile because
  `MEMO_TEST_DATABASE_URL` was unset/empty (no explicitly authorized safe test
  database). The offline SQL for both directions is rendered and asserted to
  never `CREATE TYPE` / `DROP TYPE` `sensitivity_level`. No ambient or production
  database was contacted. A live upgrade/downgrade must be run deliberately
  against an authorized safe test database.

## Create / read / update / revoke

- `FactCreate.sensitivity_level: SensitivityLevel | None = None`: omitting it
  stores `NULL` (historical/unclassified). An unknown or fourth value fails
  Pydantic validation.
- `FactRead.sensitivity_level: SensitivityLevel | None`: exposes the stored
  classification as `null` when unclassified.
- `FactSensitivityUpdate.sensitivity_level: SensitivityLevel | None` is
  **required but nullable**:
  - omitted -> validation error (never silently treated as `NULL`);
  - `null` -> explicit revoke back to unclassified;
  - `low`/`medium`/`high` -> set that exact level;
  - extra fields are rejected.
- `FactRepository.set_sensitivity_level(id, level)` is the internal modification
  primitive. The argument is required; omitting it is a `TypeError`, not a
  silent write. Passing `None` is the explicit revoke. No HTTP endpoint was
  added.

Among the domain attributes, the update changes only `sensitivity_level`. Trust
status, fact type, value columns, subject/related person, place, validity dates,
source/provenance, notes, row identity and `created_at` are preserved.
`updated_at` is the single exception: its `onupdate` refreshes it on every write,
so it is expected to move forward.

## Reader and retriever behavior

`RelationalReader.relational_facts_for_persons` now:

- selects `Fact.sensitivity_level` and propagates it to every relational-fact
  `Connection`;
- accepts an optional `sensitivity_levels` allowlist applied in SQL **before**
  `limit`, so an excluded row never consumes a result slot;
- excludes `NULL` rows unless `include_unclassified=True`; when no allowlist is
  given, the default is the previous unfiltered behavior.

`RelationalReader.connections_for_persons` exposes the same fact allowlist
through `fact_sensitivity_levels` / `fact_include_unclassified`.

The B2 retriever intentionally keeps reading the wider fact set and classifies
sensitivity in memory (`_classify_fact`) instead of filtering in SQL. This is the
same choice S1 made for relationships: the consumable report must still be able
to count blocked evidence and detect truncation. The SQL-level filter exists on
the reader primitive for future product callers that do not need blocked
diagnostics. `FactEvidence.sensitivity` now carries the stored level (or `None`).

## Path combination

`app/relational/sensitivity.py` keeps the two orthogonal facts independent:

| Evidence | `max_classified` | `has_unclassified` |
|---|---|---|
| `[low, high]` | `high` | `False` |
| `[high, NULL]` | `high` | `True` |
| `[NULL]` | `None` | `True` |
| `[]` | `None` | `False` |

The related-fact path requires **both** the relationship hop and the fact
evidence. S2 feeds the fact sensitivity into the existing `combine_sensitivity`
call, so:

- a `low` relationship never authorizes a `high` fact: the fact is blocked with
  `sensitivity_above_threshold` and the path stays blocked;
- `high` relationship plus `NULL` fact keeps `max_classified=high` **and**
  `has_unclassified=True`; it is not reported as fully classified `high`, and it
  is not collapsed to `None`;
- `pending` and `rejected` facts are withheld (`state_withheld`) and never
  promoted;
- `probable` facts are authorized only as `probable`; `require_verified=True`
  withholds them with `probable_not_verified` instead of promoting them.

`allow_unclassified` remains a **laboratory/test-only** switch. `NULL` is never
treated as `low`; without the opt-in, unclassified required evidence blocks the
path with `unclassified_sensitivity`.

## Evaluation profile (fictional, isolated)

`benchmarks/relational_sensitivity_s2/` defines one fictional family (Carmen,
Lucía, Nora, Tomás and Bruno) and three profiles over it:

- `b2_original`: every relationship and fact is `NULL` (the pre-S1/S2 lab state);
- `s1_classified_relations`: relationships classified, facts `NULL`;
- `s2_classified_relations_facts`: relationships and facts classified.

It runs the real read-only retriever for each relationship type and for the
explicit objective `related_fact` question **"Dónde vive la hija de Carmen"**:
`Carmen --parent_of--> Lucía --residence--> Villamar`. The original B0/B1/B2
cases are never imported or modified.

Run:

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= MEMO_CHAT_SESSION_SECRET= \
  MEMO_ENVIRONMENT=development PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m benchmarks.relational_sensitivity_s2.run
```

Results on the isolated SQLite profile:

| profile | max | allow_unclassified | authorized relations | blocked unclassified | blocked above | objective authorized | objective fact | objective sensitivity | objective classified |
|---|---|---|---|---|---|---|---|---|---|
| b2_original | low | false | — | 4 | 0 | false | — | — | false |
| b2_original | any | true | Bruno, Lucia, Nora, Tomás | 0 | 0 | true | Villamar | — | false |
| s1_classified_relations | low | false | Lucia | 1 | 2 | false | Villamar | low | false |
| s1_classified_relations | medium | false | Lucia, Nora | 1 | 1 | false | Villamar | low | false |
| s1_classified_relations | high | false | Lucia, Nora, Tomás | 1 | 0 | false | Villamar | low | false |
| s1_classified_relations | any | true | varies (+ Bruno) | 0 | varies | true | Villamar | low | false |
| s2_classified_relations_facts | low | false | Lucia | 1 | 2 | **true** | Villamar | low | **true** |
| s2_classified_relations_facts | medium | false | Lucia, Nora | 1 | 1 | **true** | Villamar | low | **true** |
| s2_classified_relations_facts | high | false | Lucia, Nora, Tomás | 1 | 0 | **true** | Villamar | low | **true** |

Interpretation:

- B2 original blocks both the relationship and the objective by default because
  everything is unclassified; with `allow_unclassified=True` it resolves but
  reports the path as unclassified, never `low`.
- S1 restores usable relationship recall but the objective stays blocked under
  the safe default because the required fact is still `NULL`; the diagnostic
  profile keeps the relationship's `low` plus `has_unclassified=True`.
- S2 closes the objective: with the fact classified `low`, the same
  `Carmen -> Lucía -> Villamar` question resolves under the safe default and the
  combined path is fully classified.

The residual `blocked_unclassified` count for relationships is the historical
`NULL` rows that S2 deliberately does not backfill.

## Limits and compatibility

- S2 is **experimental and isolated**: a data/primitive layer only. No
  conversational path, router, context builder, prompt builder, responder or
  public chat flow consults fact or relationship sensitivity.
- S2 is **not** a global protection mechanism. Classification is consulted only
  by the experimental relational reader/retriever when a caller supplies a
  sensitivity-scoped `AuthorizedScope`. Isolating per user/family, deciding who
  may classify facts, and wiring classification into conversation remain
  pending.
- Events and person-level data remain explicitly unclassified rather than
  implied `low`.
- No backfill and no index were added; historical facts stay `NULL` until a
  human classifies them deliberately.
- `allow_unclassified` is a lab/test switch, never a product default.

## Minimal S3 proposal

The smallest next step after S2:

1. Add per-profile (user/family) isolation at the query boundary.
2. Wire the classification gate into the conversational pipeline behind the
   already-authenticated admin surface for classification edits.
3. Only then consider event sensitivity and broader backfill.
