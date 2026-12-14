# Relational Access Contract (B1)

Status: B1 primitives implemented; conversational integration is intentionally
out of scope.

## Scope

`app/relational/` exposes reusable, read-only, single-hop access to the stored
relational graph:

- typed personal relationships in both directions, with ids, orientation and
  provenance;
- participants and roles for memories and events;
- facts that have `related_person_id` and a semantically relational
  `fact_type`;
- the provenance and sensitivity that each source row actually carries.

It does not route intents, parse text, resolve names or aliases, build context,
call a responder, write rows, expand recursively, or change any existing
policy, model, migration or dependency. Callers pass explicit person ids that
their own layer has already authorized.

## Public API

```python
from app.relational import (
    Connection,
    ConnectionDirection,
    ConnectionKind,
    ConnectionStateKind,
    RelationalReader,
    DEFAULT_RELATIONAL_FACT_TYPES,
    group_connections_by_origin,
)

reader = RelationalReader(session)

await reader.relationships_for_persons(
    person_ids, *, include_statuses=None, relationship_types=None, limit=None,
)
await reader.memory_participants_for_persons(
    person_ids, *, max_sensitivity=SensitivityLevel.low,
    include_memory_statuses=None, roles=None, limit=None,
)
await reader.event_participants_for_persons(
    person_ids, *, include_event_statuses=None, sensitivity_levels=None,
    include_unclassified=False, roles=None, limit=None,
)
await reader.relational_facts_for_persons(
    person_ids, *, fact_types=None, include_statuses=None, limit=None,
)
await reader.connections_for_persons(person_ids, ...)   # composes the four above
```

Every method accepts a batch of person ids. Each family is fetched with one
grouped `SELECT` regardless of how many ids are passed. `connections_for_persons`
therefore issues exactly four grouped reads and never re-feeds a target as a new
anchor, so it remains a single hop.

## Data model mapping

No new table or column is introduced. A `Connection` is a projection of an
existing row.

| `Connection.kind` | Backing model | Origin | Target | Type | State |
|---|---|---|---|---|---|
| `relationship` | `Relationship` | `person_a_id` (outgoing) or `person_b_id` (incoming) | the other endpoint | stored type, semantically inverted when incoming | `RelationshipStatus` |
| `memory_participant` | `Memory` + `MemoryPerson` | anchor `MemoryPerson.person_id` | another `MemoryPerson.person_id` in the same memory | `"participant"` | `MemoryStatus` |
| `event_participant` | `Event` + `EventPerson` | anchor `EventPerson.person_id` | another `EventPerson.person_id` in the same event | `"participant"` | `EventStatus` |
| `related_fact` | `Fact` | `subject_person_id` | `related_person_id` | `fact_type` (only relational types by default) | `FactStatus` |

`Connection` fields:

| Field | Meaning |
|---|---|
| `origin_person_id` | The anchor person the hop starts from. |
| `target_person_id` | The related person. |
| `kind` | `relationship` / `memory_participant` / `event_participant` / `related_fact`. |
| `connection_type` | Type oriented from the origin: stored relationship type (outgoing), inverse type (incoming), `"participant"`, or `fact_type`. |
| `stored_type` | The raw stored type (`relationship_type` / `fact_type`), or `None` for participant hops. Preserves the original orientation after inversion. |
| `direction` | `outgoing` when the origin is `person_a`/subject; `incoming` when the origin is `person_b` and the type was inverted. Participant hops are `outgoing`. |
| `role` | Optional `MemoryPerson.role` / `EventPerson.role`. |
| `state` | The row's own state value (never coerced). |
| `state_kind` | Which state machine `state` belongs to: `relationship`, `memory`, `event` or `fact`. |
| `backing_record_id` | The single stored row id (relationship, memory, event or fact). |
| `provenance_source_id` | `source_id` of the backing row, or `None`. |
| `provenance_source_type` | `Source.source_type` when a source exists, else `None`. |
| `sensitivity_level` | Stored sensitivity when the row has one; `None` means **unclassified**. |

`Connection.identity` is a stable key used to deduplicate repeated hops within a
call. `group_connections_by_origin` groups results by `origin_person_id`.

### Semantic inversion

A stored relationship describes `person_a` relative to `person_b`
(`María child_of Carmen`). When the anchor is `person_b`, the connection is
reported as `incoming` and its `connection_type` is the inverse from the
anchor's perspective (`Carmen parent_of María`), while `stored_type` keeps
`child_of`. Symmetric types (`sibling_of`, `spouse_of`, `partner_of`,
`friend_of`, `other`) invert to themselves. This is the only use of
`invert_relationship_type`; no recursive kinship inference is performed.

## Trust contract

### Answerable statuses (reused, not modified)

`verified` and `probable` are answerable. `pending` and `rejected` are withheld
by default. This reuses `app.policies.trust.is_answerable_relationship_status`
and `is_answerable_fact_status`; the policy module is not changed.

- Default relationship and related-fact reads return only answerable states.
- `include_statuses` is an explicit audit scope. It preserves the stored state
  and never relabels `pending`/`rejected` as `probable`.
- Memory and event states are lifecycle states, not trust states. They are
  preserved as-is through `state_kind`, and are never compared with fact
  statuses.
- B1 defaults return every memory/event lifecycle state; eligibility is the
  caller's decision. B2 deliberately narrows its own default scope (see
  `docs/relational-retrieval-b2.md`) without changing B1.
- `other` is excluded from `DEFAULT_RELATIONAL_FACT_TYPES`. It carries no
  falsifiable personal meaning; a caller that truly needs it must pass an
  explicit `fact_types=["other"]` audit scope.
- `relationship_types` and `roles` are optional filters applied in SQL before
  `limit`, so irrelevant rows never consume a slot. For relationships the SQL
  filter expands the requested **oriented** type to its stored inverse too; the
  caller still re-checks the oriented `connection_type`.

### Sensitivity

- Memories carry `sensitivity_level`. Participant reads filter it in SQL before
  `limit`, defaulting to `low` via
  `app.policies.trust.sensitivity_levels_at_or_below`. A protected memory cannot
  consume a result slot.
- Relationships carry a nullable `sensitivity_level` (S1). A stored `NULL`
  means *unclassified*, never `low`; every `Connection` carries the stored
  level. `relationships_for_persons` can filter the allowlisted levels in SQL
  before `limit`; unclassified rows are included only when the caller explicitly
  asks for them.
- Events carry a nullable `sensitivity_level` (S4.1). A stored `NULL` means
  *unclassified*, never `low`; the reader propagates the stored level to every
  event-participant `Connection`. `event_participants_for_persons` accepts an
  optional `sensitivity_levels` allowlist applied in SQL before `limit`, plus
  `include_unclassified=True` to explicitly include `NULL` rows.
  `connections_for_persons` exposes the same pair as
  `event_sensitivity_levels` / `event_include_unclassified`.
- Relational fact links carry a nullable `sensitivity_level` (S2). A stored
  `NULL` means *unclassified*, never `low`; the reader propagates the stored
  level to the `Connection` and can filter allowlisted levels in SQL before
  `limit`.
- Media rows also carry a nullable `sensitivity_level` (S4.1), but media is not
  part of the B1 relational graph and must not be added to it: there is no
  `ConnectionKind` for media and no media read in `RelationalReader`.

### Relationship sensitivity (S1)

Relationships are inherently personal data. S1 adds the nullable classification
without a backfill: historical rows stay `NULL` (*unclassified*). The primitive
never silently labels a relationship `low`:

- a classified level is propagated and can be filtered before limits;
- `NULL` is excluded from a classified allowlist unless explicitly included;
- the level is only a classification, not a global protection mechanism.
  Conversational integration and per-profile isolation remain pending (see
  `docs/relationship-sensitivity-s1.md`).

Relational fact links were classified in S2 (`docs/fact-sensitivity-s2.md`).
Events and media were classified in S4.1
(`docs/event-media-sensitivity-s4-1.md`); events now propagate their stored
level into `Connection.sensitivity_level`, while media stays outside the
relational graph.

### Provenance

Every connection carries the backing row's `source_id` and, when present, the
source type. A missing provenance is surfaced as `None`; it is never inferred
from a shared source, index entry or category. `B1-NO-SHARED-SOURCE-LINKS` holds:
only stored relational or participant semantics create a hop.

### Authorized scope and ambiguity

- The caller supplies explicit, already-authorized person ids. The reader does
  not resolve names or aliases.
- Two people sharing an alias remain separate origins; the reader never merges
  or picks one.
- `pending`/`rejected` rows and above-threshold memories are outside the default
  scope. Widening it is an explicit parameter.

### Recursion and bounds

- One hop per call. No BFS, DFS or recursive expansion.
- `limit` bounds the backing rows fetched per family; deterministic `ORDER BY`
  keeps truncation stable.
- Duplicate ids and duplicate projections are collapsed before return.

## Demonstrated index needs

B1 adds **no** index or migration. `EXPLAIN QUERY PLAN` on SQLite for the exact
query shapes shows full scans where a person-oriented index is missing:

| Query | Plan | Missing access path |
|---|---|---|
| relationships | `SCAN r` + temp B-tree | `relationships(person_a_id)`, `relationships(person_b_id)` |
| memory participants | `SCAN m`, then PK on `(memory_id, person_id)` | `memory_people(person_id)` |
| event participants | full index scan of `event_people` | `event_people(person_id)` |
| related facts | `SCAN f` + temp B-tree | `facts(subject_person_id, status)`, `facts(related_person_id)` |

The composite primary keys `(memory_id, person_id)` and `(event_id, person_id)`
serve the join from a memory/event but not a lookup by `person_id` alone. For
B2 and for PostgreSQL at scale, propose (not applied here):

- `relationships(person_a_id)` and `relationships(person_b_id)`;
- `memory_people(person_id)`;
- `event_people(person_id)`;
- `facts(subject_person_id, status)` and `facts(related_person_id)`.

On PostgreSQL the `OR` relationship predicate can use a bitmap OR of the two
relationship indexes. No index decision is made in B1 because migrations and
indexes are out of scope.

## Explicit non-goals (B1)

No BFS/recursive expansion, intent routing/parsers, `ContextBuilder` /
`PromptBuilder`, `ConversationService`, response generation, policy changes,
dependencies, migrations, indexes, real databases, `.env`, `recursos/`,
Obsidian, commits or pushes.

## B2 consumer (implemented separately)

B2 is implemented in `app/relational/retriever.py` and evaluated by
`benchmarks/relational_retrieval_b2/`; see `docs/relational-retrieval-b2.md`.
It consumes these primitives without changing them except for the additive,
optional `relationship_types`/`roles` filters and the `other` default exclusion
described above.

1. Resolve the anchor person and the explicit relation from the query (parser
   work, not part of B1).
2. Call `relationships_for_persons([anchor], relationship_types=...)` and keep
   only the requested oriented type; do not expand any target further.
3. For participant questions, call `memory_participants_for_persons` /
   `event_participants_for_persons` with the anchor and preserve the memory or
   event epistemic kind.
4. For related-fact questions, use the typed relationship hop to get the target
   person, then read that target's facts (an evidence read, not a second hop).
5. Apply deterministic, truncation-aware limits and deduplicate by
   `Connection.identity`.
6. Add the indexes above and a relationship-sensitivity classification
   (migration + policy) before relationships are surfaced as answerable data.
7. Compare A0 / B-safe / B-lab on the B2 lab cases and keep
   `B1-TRUST-PRESERVATION`, `B1-NO-CYCLES-DUPLICATES`,
   `B1-DEPTH-CANDIDATE-CONTEXT-LIMITS`, `B1-LATENCY-REGRESSION` and
   `B1-SQL-REGRESSION` in view.

## Running the B1 tests

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest tests/test_relational_access_b1.py -q
```

The B1 tests are separate from the B0 baseline under
`benchmarks/relational_retrieval_baseline/`; B0 is not modified.
