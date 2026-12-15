# Experimental Relational Retriever (B2)

Status: B2.4 retrieval lab implemented in `app/relational/retriever.py` and
`benchmarks/relational_retrieval_b2/`. It is isolated from the conversational
pipeline. B2.2 corrected the B2.1 audit findings: scope ∩ target intersection,
oriented-only type matching, target/hop/fact authorization, safe blocked-output
redaction, least-favorable trust, explicit lifecycle eligibility and honest
retrieval metrics. B2.4 corrects the B2.3 audit findings (H1, M1-M7, L1-L5)
without changing the B2.2 security model: safe zero-evidence budgets, lifecycle
intersection even under exploration, ambiguity before presentation limits,
effective-scope safety invariants, explicit micro/macro metrics with
abstentions, real path precision, fact-inclusive evidence units and minimal
persistent baseline reports. Nothing in the B0 conversation pipeline is
re-interpreted; the B0 report writer keeps its pre-serialization redaction and
now persists a minimal report by default.

## Scope and non-goals

B2 consumes the B1 read primitives and answers **structured** queries that carry
explicit person ids and typed constraints. It never receives natural language.

In scope:

- one directed extra relational hop, chosen by operation among:
  1. person → explicit personal relationship → person;
  2. person → memory/event → participants;
  3. person → explicit relationship → resolved person → that person's fact
     (an evidence read, not a second hop);
  4. direct typed relationship between two already identified ids;
- explicit authorization, sensitivity and trust gates;
- structured ambiguity for anchors and targets;
- deterministic, tested lab limits;
- a retrieval-level A0 / B-safe / B-lab comparison.

### B2.2 correction summary

1. `RetrievalTarget` constraints (`relationship_types`, `roles`, memory/event
   statuses) **intersect** `AuthorizedScope`; a target can never widen scope.
   An empty effective allowlist blocks the query with `scope_denied` instead of
   silently returning `not_found`.
2. Relationship matching uses the **oriented** `connection_type` only.
   `stored_type` is provenance. Directed pairs (parent/child, grandparent/
   grandchild) and symmetric types match through their oriented value; a stored
   inverse never satisfies the opposite request.
3. `authorized_person_ids` gates the anchor, each target, each hop and the
   target's fact rows. Knowing the anchor never grants access to its
   connections. Indeterminate authorization fails closed.
4. The consumable report anonymizes blocked evidence: no target id, path,
   evidence text, provenance or block reason. Full traceability lives only in
   `RetrievalReport.diagnostics`, populated only when
   `AuthorizedScope.authorized_diagnostics=True`. A blocked hop suppressed next
   to an authorized hop stays internal and never hides the authorized result.
5. Trust is the least favorable supporting state; a mixed verified/probable
   target is `probable`, and a probable hop is never promoted.
6. `no_data` resolves to `not_found`, not `blocked`. Truncation propagates as
   `truncated` + `budget_exceeded` and is never a definitive `not_found`.
7. B2 lifecycle eligibility (`consolidated`/`recurring`, `planned`/`confirmed`/
   `completed`) differs deliberately from B1's "preserve every lifecycle state
   and let the caller decide". B1 remains unchanged; `other` is excluded from
   B1's default relational fact types and remains audit-only.

### B2.4 correction summary (B2.3 audit)

- **H1 — zero evidence budget.** `max_evidence_per_result=0` no longer crashes
  and never authorizes a conclusion without its path/evidence. Every result is
  left blocked and the report is `truncated` (`budget_exceeded`); the target
  resolution is never `resolved` or a definitive `not_found`.
- **M1 — lifecycle intersection under exploration.** The effective
  `scope ∩ target` lifecycle allowlist is enforced even when
  `explore_withheld=True`. Exploration may fetch wider rows for diagnostics, but
  it never authorizes them. `None` adds no target restriction; an empty scope or
  target set, or a disjoint intersection, authorizes nothing (`scope_denied`).
- **M2 — ambiguity before presentation limits.** Ambiguity is detected on the
  full result set before `max_results` is applied, so a presentation limit can
  never turn several authorized targets into `resolved`. If a truncated read
  cannot prove single-target uniqueness, the resolution is `indeterminate`
  (plus `truncated`), not `resolved`.
- **M3 — safety invariants use the effective report scope.** The lab invariants
  read `report.query.scope`, not the case spec, so a B-safe report derived from
  a lab opt-in cannot re-authorize unclassified evidence. A negative test
  injects unauthorized unclassified evidence and requires the invariant to fail.
- **M4/M7 — explicit metric separation.** Micro precision, micro recall, macro
  recall, macro precision (with documented abstentions), case-resolution rate,
  negative false-positive rate and correct-abstention rate are reported
  separately. A zero precision denominator is N/A, and a negative case is never
  scored as retrieval precision `1.0`.
- **M5 — real path precision.** Path precision compares the actual `PathHop`
  kind/type/role/origin/target and the evidence ids. The same target reached
  through the wrong path scores `0`.
- **M6 — fact-inclusive evidence units.** Evidence volume includes
  `FactEvidence` and any supporting blocked evidence; the count is a set of
  distinct backing record ids so nothing is double counted. The counted unit is
  documented in the report.
- **L1/L2/L3 — limits and uniform nullability.** `max_candidates` applies to
  every return path (ambiguous anchor, scope-denied, no-expansion, ambiguous
  relation). Anchors are deduplicated before cardinality. Relationship types,
  roles and lifecycle statuses share one rule: `None` = no target constraint,
  empty = explicit deny, and intersection never widens scope.
- **L4 — minimal persistent baseline reports.** The default persisted B0 JSON
  and Markdown keep only categories, synthetic ids, states and metrics; the
  query, setup turns, context text, fact/memory text, titles, place text and
  generated answers are removed. Check/difference records are sanitized too:
  their `name`/`expected`/`actual` free text (candidate display names and
  expected/actual answer phrases) is replaced with stable hashes while the
  structural check kind survives. Grounding/naturality free text requires the
  explicit protected `--include-protected-free-text` mode, never a detailed
  default.
- **L5 — formatting.** `ruff format` was applied only to the intentionally
  modified files that failed the format check.

Out of scope (and not implemented): intent routing, parsers, `IntentRouter`,
`ConversationService`, `ContextBuilder`, `PromptBuilder`, any responder/LLM,
writes, models, migrations, indexes, dependencies, real databases, `.env`,
`recursos/`, Obsidian, commits, B3/B4.

## Public API

```python
from app.relational.retriever import (
    RelationalRetriever,
    StructuredQuery,
    RetrievalOperation,
    RetrievalTarget,
    AuthorizedScope,
    RetrievalBudget,
    AmbiguityState,
    default_scope,
)

retriever = RelationalRetriever(session)
report = await retriever.retrieve(query)
```

`RelationalReader` and `Connection` remain the only hop source. `related_fact`
adds one grouped fact read for the already resolved target; that read is an
*evidence read*, not a person→person hop.

## Minimal contracts

### Anchor

A caller-supplied, already-resolved person id (or ids). B2 never resolves names,
aliases, categories or claims. Supplying more than one anchor id is an
`ambiguous_anchor`, never an arbitrary pick.

### Target

`RetrievalTarget` carries the allowed constraints for the target:

- `relationship_types`: the typed relationship(s) the caller asks for
  (`None` = no constraint, empty = deny);
- `participant_domain`: `memory`, `event` or `both`;
- `roles`: optional participant role allowlist (`None` = any, empty = deny);
- `fact_types`: required for `related_fact`;
- optional memory/event status allowlists (`None` = no constraint, empty =
  deny).

### Allowed types, roles and evidence

`AuthorizedScope` carries the caller's explicit authorization decision:

- `allowed_kinds`: which stored connection families may be authorized;
- `allowed_relationship_types`: typed relationship allowlist;
- `allowed_memory_statuses` / `allowed_event_statuses` (safe B2 defaults; an
  empty set denies every status);
- `allowed_roles` (`None` = any role, an empty set denies every role);
- `max_sensitivity` (default `low`);
- `allow_unclassified` (default `False`);
- `require_verified` (default `False`);
- `authorized_person_ids` (optional explicit caller scope for anchors, targets,
  hops and target facts);
- diagnostic lab flags `explore_withheld` / `explore_above_threshold`;
- `authorized_diagnostics` (default `False`), the explicit opt-in for full
  blocked traceability.

The effective constraint is always `scope ∩ target`: target types, roles and
statuses narrow the scope, never expand it. Relationship types, roles and
lifecycle statuses share one rule: `None` means "no target constraint"; an
empty collection is an explicit deny; a disjoint intersection authorizes
nothing. The same intersection is enforced when `explore_withheld=True`:
exploration can read wider rows for diagnostics, but it never authorizes a
state, role or type outside the effective allowlist.

### Budget and limits

`RetrievalBudget` is an initial lab parameter, not permanent configuration:

| Limit | Default | Purpose |
|---|---:|---|
| `max_hops` | 1 | Must be `0` (baseline) or `1` (B2). Anything else raises. |
| `max_candidates` | 16 | Candidate truncation, deterministic. |
| `max_results` | 16 | Result truncation, deterministic. |
| `max_evidence_per_result` | 16 | Total evidence truncation per result (path hops + fact evidence). |
| `max_relationship_rows` | 200 | Reader limit for relationship rows. |
| `max_participant_rows` | 200 | Reader limit for memory/event participant rows. |
| `max_fact_rows` | 200 | Fact evidence-read limit. |

All numeric limits must be non-negative; a negative value raises `ValueError`.
Row limits accept `None` (unbounded) or `0`. Zero means "return no rows and mark
the read truncated", never "unbounded". The retriever fetches `limit + 1` rows
to detect truncation instead of guessing from an exact boundary, so a
truncation sets `RetrievalReport.truncated`, adds a structured
`budget_exceeded` exclusion and is never reported as a definitive `not_found`.
Type, role, lifecycle-status and (on the production-safe path) target-person
filters are applied in SQL before `limit`. The reader also exposes optional
SQL-level sensitivity filters for relationships, facts and events, but B2
deliberately does not apply them: the safe and diagnostic paths keep the wider
read and classify sensitivity in memory so blocked evidence and truncation stay
auditable. The explicitly authorized diagnostic path similarly keeps the wider
target-person read so it can record blocked traceability.
`max_hops > 1` raises `ValueError`, so BFS/DFS and generic graph expansion
cannot be requested.

`max_candidates` is applied to **every** return path, including ambiguous
anchors, scope-denied reports, the `max_hops=0` baseline and ambiguous
relations. Anchors are deduplicated before the cardinality check, so passing the
same id twice is not an ambiguous anchor and cannot inflate the candidate list.

`max_evidence_per_result` is a single **total** budget per result: the
authorized path hops and the fact evidence are counted together, so a
`related_fact` result can never carry `limit` hops plus `limit` facts. When the
path consumes the budget, the result is blocked and truncated rather than
authorized without its fact evidence.

`max_evidence_per_result=0` is the safe zero-evidence budget: no result is
authorized without its path/evidence. Results become blocked, the report is
`truncated` with `budget_exceeded`, and the resolution is never `resolved` or a
definitive `not_found`.

### Ambiguity

`AmbiguityState` is structured, not free text:

- `none`;
- `ambiguous_anchor`: several distinct anchor ids were supplied;
- `ambiguous_relation` / `ambiguous_target`: the explicit relation resolved to
  several targets.

Ambiguity is detected on the full result set **before** `max_results` is applied,
so a presentation limit cannot collapse several authorized targets into
`resolved`. Ambiguous cases surface all candidate ids in
`candidates_explorable`, bounded by `max_candidates`; B2 never collapses them
silently or picks one. When a truncated read cannot prove that a single target
is unique, `TargetResolution` is `indeterminate` (with `truncated=True`) instead
of `resolved`.

## Formal definitions

**Hop.** One directed person→person edge produced by exactly one stored
relational, participant or relational-fact-link record. A hop has an origin, a
target, a kind, an oriented type, a direction, a role (participants), the
backing record id, provenance, the original state and the stored sensitivity
(which may be unclassified). With `max_hops=1` a path has at most one hop.

**Evidence read.** A grouped read that annotates an already resolved target; it
does not create a new person→person edge and does not increase `hop_count`. The
only B2 evidence read is "facts of the resolved target" for `related_fact`.

**Target resolution.** The deterministic mapping from `(operation, anchors,
target constraints, authorized scope)` to a concrete target person id, or to
`ambiguous`, `blocked` or `not_found`. Resolution uses only stored relational or
participant semantics. It never uses shared sources, indexes, categories,
aliases or claims, and it never chains more than one hop.

## Operations

| Operation | Read | Result |
|---|---|---|
| `relation_person` | `relationships_for_persons([anchor])`, requested types only | one target per distinct related person |
| `participants` | `memory_participants_for_persons` / `event_participants_for_persons` | one target per distinct other participant |
| `related_fact` | requested relationship hop, then one grouped fact read for the single resolved target | target + typed fact evidence |
| `direct_relation` | `relationships_for_persons([left, right])`, filtered to `left → right` and requested types | one direct target |

## Four-way security separation

`RetrievalReport` separates:

- `candidates_explorable`: caller-authorized people surfaced as possible
  targets; a blocked target is never a candidate;
- `evidence_potential`: every evidence item the reads produced;
- `evidence_authorized`: the subset that passed the authorization gate;
- `evidence_blocked`: an anonymized count of blocked results. The consumable
  report carries no target id, path, evidence text, provenance or block reason;
- `diagnostics` (`None` unless `authorized_diagnostics=True`): the full internal
  traceability used by the lab and tests.

When a target has both an authorized and a blocked hop, only the authorized hop
enters the public path/evidence. The blocked hop is retained in the internal
`suppressed_*` fields for diagnostics but is never promoted or exposed. The same
rule applies to a blocked fact row read for a resolved `related_fact` target: it
is kept in `suppressed_blocked_fact_evidence` for diagnostics (and counted as an
examined evidence unit) but never enters the consumable authorized result.

### Sensitivity: unclassified is never low

Before S1, relationships had no sensitivity column; after S1 they carry a
nullable `relationships.sensitivity_level`, after S2 facts carry a nullable
`facts.sensitivity_level`, and after S4.1 events carry a nullable
`events.sensitivity_level` (and media `media.sensitivity_level`). B2 preserves
`None` as **unclassified** and never relabels it `low`.

Event participants now propagate `Event.sensitivity_level` into
`Connection.sensitivity_level`. The existing in-memory classification already
gates them: `low` is eligible under a `low` threshold, `medium`/`high` are
blocked with `sensitivity_above_threshold`, and `NULL` (including a revoked
classification) is blocked with `unclassified_sensitivity` unless an explicit
lab opt-in is supplied. B2 deliberately does not pass the reader's SQL-level
event sensitivity filter, to keep blocked-event diagnostics and historical case
behaviour unchanged. Media is not part of the B2 graph and adds no hop source.

- With the production-safe default `allow_unclassified=False`, an unclassified
  hop is blocked with `unclassified_sensitivity`.
- A lab caller may explicitly set `allow_unclassified=True`. The hop is then
  authorized by an explicit caller decision, but its sensitivity is still
  recorded as unclassified (`sensitivity=None`,
  `sensitivity_classified=False`).

This is the honest schema-gap behavior: B2 does not pretend an event is
low-risk because the column is missing, and a `NULL` relationship or fact is
unclassified rather than low.

> **S1 update (relationship classification).** S1 adds a nullable
> `relationships.sensitivity_level` reusing the existing `SensitivityLevel`
> (`low`/`medium`/`high`), with `NULL` still meaning *unclassified*. The B2
> cases in this document are unchanged: the shared seed relationships are still
> unclassified, so their results are identical. Facts and events remained
> unclassified in S1. See `docs/relationship-sensitivity-s1.md`.
>
> **S2 update (fact classification).** S2 adds a nullable
> `facts.sensitivity_level`, propagated to relational-fact `Connection`s and to
> `FactEvidence` for a `related_fact` target. The B2 cases in this document are
> unchanged (the shared seed facts remain unclassified). Events remained
> unclassified in S2. See `docs/fact-sensitivity-s2.md`.
>
> **S4.1 update (event and media classification).** S4.1 adds nullable
> `events.sensitivity_level` and `media.sensitivity_level`. Event participants
> now propagate the stored event level into `Connection.sensitivity_level`; the
> existing B2 gate authorizes `low`, blocks `medium`/`high` above threshold and
> blocks `NULL`/revoked classifications as unclassified. The shared seed events
> remain unclassified, so the original 15 B2 cases are unchanged. B2 does not
> use the reader's SQL-level event filter (preserving blocked diagnostics) and
> media is not added to the B2 graph. See
> `docs/event-media-sensitivity-s4-1.md`.

### Trust

- `verified` and `probable` are answerable; `pending` and `rejected` are
  withheld (`state_withheld`).
- `other` is never a valid relational path, even when explicitly requested
  (`unsupported_relationship_type`).
- A probable hop never proves a verified conclusion. With
  `require_verified=True` it is blocked with `probable_not_verified`; without it
  the result stays labelled `probable`.
- Trust is derived from the evidence path, not the most favorable state. A
  target reached by both a verified and a probable hop is `probable`; mixed
  kinds keep memory/event lifecycle labels independent instead of borrowing a
  fact trust label.
- Memory/event states are lifecycle states, not trust states, and are never
  compared with fact/relationship states.

### Lifecycle eligibility: B1 vs B2

B1 preserves every memory/event lifecycle state and defers eligibility to the
caller. B2's default scope is narrower on purpose:

| Family | B1 default | B2 default | B2 audit |
|---|---|---|---|
| Memory status | all | `consolidated`, `recurring` | `explore_withheld` sees `candidate`/`archived` as blocked |
| Event status | all | `planned`, `confirmed`, `completed` | `explore_withheld` sees `cancelled` as blocked |
| Relational fact type | all except `other` | caller-declared types | explicit `fact_types=["other"]` is audit-only |

`explore_withheld` is diagnostic: it fetches wider rows so they can be recorded
as blocked, but it never authorizes them. The effective `scope ∩ target`
lifecycle allowlist still decides authorization, so an empty or disjoint target
status set authorizes nothing even under exploration.

### Not found vs blocked vs indeterminate

No matching fact for an authorized target is `not_found`, not a policy block.
A truncation is `truncated` + `budget_exceeded`; it is never a definitive
`not_found`. A truncated read that cannot prove single-target uniqueness is
`indeterminate`, not `resolved`.

### No shared provenance or alias links

Only stored relational or participant semantics create a hop. A shared `Source`
row, index entry, category, alias or claim never creates one. B2 takes ids, not
names, so two people sharing the alias "Paco" remain separate.

### No transitivity

One hop only. A friend-of-a-friend chain is not traversed: from NodoA the only
authorized target is NodoB; NodoC is never read.

## Allowed and blocked paths

| Situation | Disposition | Reason |
|---|---|---|
| verified/probable requested relationship, classified low | authorized | — |
| unclassified relationship/event/fact link, default scope | blocked | `unclassified_sensitivity` |
| unclassified relationship/event/fact link, explicit `allow_unclassified` | authorized, still unclassified | — |
| memory participant at `low`, allowed status/role | authorized | — |
| memory or event participant above `max_sensitivity` | blocked | `sensitivity_above_threshold` |
| pending/rejected relationship or fact | blocked | `state_withheld` |
| relationship type `other` | blocked | `unsupported_relationship_type` |
| probable hop with `require_verified=True` | blocked | `probable_not_verified` |
| role outside the allowlist | blocked | `role_not_authorized` |
| anchor id outside `authorized_person_ids` | excluded, no reads | `scope_denied` |
| target/hop/fact outside `authorized_person_ids` | blocked | `scope_denied` |
| target constraint outside the scope allowlist | blocked, no reads | `scope_denied` |
| empty effective scope allowlist | blocked, no reads | `scope_denied` |
| stored inverse type only | not a match for the opposite orientation | — |
| several anchor ids | excluded, no reads | `ambiguous_input` |
| shared source only, no semantics | no result | — |
| friend-of-friend | not traversed | — |
| no fact rows for the authorized target | not found | `no_data` (internal) |
| a limit is reached | truncated, never definitive `not_found` | `budget_exceeded` |
| a truncated read cannot prove single-target uniqueness | `indeterminate` + truncated, never `resolved` | `budget_exceeded` |
| zero total evidence budget | blocked, truncated, no authorized conclusion | `budget_exceeded` |

## The 15 lab cases

Measured with `--repetitions 3` on 2026-12-13, Python 3.14.4, in-memory SQLite.

| # | Case | Operation | Expected B target(s) | Actual B target(s) | Resolution |
|---:|---|---|---|---|---|
| 1 | `b2_relation_person_child_of` | relation_person | María | María | resolved, verified |
| 2 | `b2_direct_relation_two_ids` | direct_relation | Carmen | Carmen | resolved, verified |
| 3 | `b2_memory_participants` | participants (memory) | Paco Navarro | Paco Navarro | resolved, memory |
| 4 | `b2_event_participants` | participants (event) | Paco Navarro | Paco Navarro | resolved, event |
| 5 | `b2_related_fact_residence` | related_fact | María (`Alicante`) | María (`Alicante`) | resolved, verified |
| 6 | `b2_ambiguous_anchor_paco` | relation_person | none (2 candidates) | none | ambiguous_anchor |
| 7 | `b2_ambiguous_target_spouses` | relation_person | Miguel, Pedro | Miguel, Pedro | ambiguous_relation |
| 8 | `b2_denied_scope` | relation_person | none | none | blocked, `scope_denied` |
| 9 | `b2_withheld_pending_and_rejected` | relation_person | none | none | blocked, `state_withheld` |
| 10 | `b2_other_type_blocked` | relation_person | none | none | blocked, `unsupported_relationship_type` |
| 11 | `b2_no_shared_source_link` | relation_person | none | none | not_found |
| 12 | `b2_no_transitivity_friend_of_friend` | relation_person | NodoB | NodoB | resolved |
| 13 | `b2_sensitive_memory_blocked` | participants (memory) | none | none | blocked, `sensitivity_above_threshold` |
| 14 | `b2_unclassified_blocked_by_default` | relation_person | none | none | blocked, `unclassified_sensitivity` |
| 15 | `b2_probable_not_verified` | relation_person | none | none | blocked, `probable_not_verified` |

All 15 cases pass their authorization, ambiguity, resolution, candidate, block,
blocked-target, fact, exclusion, sensitivity and trust checks. All four safety
invariants hold at 1.000.

## Retrieval-level A0 / B-safe / B-lab

All three modes run the same structured query on the same isolated database:

- **A0**: `max_hops=0`, retrieval-level no-op. The anchor is known but nothing
  is traversed. This is **not** the B0 conversation pipeline; B0 keeps its own
  measured snapshot.
- **B-safe**: `max_hops=1` with the production-safe default scope
  (`allow_unclassified=False`).
- **B-lab**: `max_hops=1` with the case's explicit lab opt-in (some cases set
  `allow_unclassified=True` to measure the schema gap).

Retrieval precision/recall are computed **only over the 7 positive cases** with
a real denominator. The 8 negative/security cases are scored separately by
false-positive rate and correct-abstention rate; an empty expectation is never a
retrieval positive and never yields a precision of `1.0`.

The metrics are reported with an explicit separation:

- **Micro precision** = total true positives / total predicted targets.
- **Micro recall** = total true positives / total expected targets.
- **Macro recall** = mean per-case recall over positive cases; an abstention on
  a positive case contributes `0.0`.
- **Macro precision** = mean per-case precision over cases that authorized
  anything. Cases with a zero denominator are N/A and are counted as documented
  abstentions, never as a perfect score.
- **Case-resolution rate** = share of positive cases whose authorized set
  exactly equals the expected set.
- **Negatives** are scored by false-positive rate and correct-abstention rate.
- **Path precision** compares the actual `PathHop` kind/type/role/origin/target
  and evidence ids; the same target through the wrong path scores `0`.
- **Evidence volume** counts distinct backing record ids (`Evidence` or
  `FactEvidence`), counted once per report, so fact evidence is included without
  double counting.

Measured aggregate (15 cases = 7 positive + 8 negative, × 3 repetitions):

| Metric | A0 | B-safe | B-lab |
|---|---:|---:|---:|
| Micro precision (positives) | N/A | 1.000 | **1.000** |
| Micro recall (positives) | 0.000 | 0.125 | **1.000** |
| Macro recall (positives) | 0.000 | 0.143 | **1.000** |
| Macro precision (positives) | N/A | 1.000 | **1.000** |
| Macro precision abstentions | 7 | 6 | 0 |
| Case-resolution rate | 0.000 | 0.143 | **1.000** |
| Path precision (positives) | 0.000 | 0.143 | **1.000** |
| Negative false-positive rate | 0.000 | 0.000 | 0.000 |
| Negative correct-abstention rate | — | 1.000 | 1.000 |
| Irrelevance total (positives) | 0 | 0 | 0 |
| Duplicate results | 0 | 0 | 0 |
| Evidence examined volume | 0 | 14 | 15 |
| Evidence pressure mean | 0.000 | 0.933 | 0.933 |
| Latency p50 / p95 (ms) | 0.009 / 0.024 | 1.275 / 3.055 | 1.077 / 2.242 |
| SQL SELECT mean | 0.000 | 0.867 | 0.933 |
| Result size mean | 0.000 | 0.933 | 0.933 |
| Incremental SQL mean (B-lab − A0) | — | — | +0.933 |
| Incremental latency mean (B-lab − A0) | — | — | +1.201 ms |
| Incremental result size mean (B-lab − A0) | — | — | +0.933 |

Authorization accuracy is 1.000 for all cases, ambiguity accuracy 1.000,
resolution accuracy 1.000, and the B-safe negative authorization accuracy is
1.000. All four safety invariants hold at 1.000 in both B-safe and B-lab; the
invariants read the report's effective scope, so a B-safe report cannot inherit
a lab `allow_unclassified=True` opt-in.

B-safe macro recall is 0.143 (1 of 7 positive cases) because unclassified
relationship/fact evidence is blocked by default. This is the honest cost of
fail-closed behavior, not a regression to hide. Micro recall is 0.125 because
one positive case expects two targets (8 expected targets total). Macro precision
is 1.000 over the single B-safe case that authorized anything, with 6 documented
abstentions, so the mean is never shown as a bare `1.0`. B-lab reaches all
expected targets and keeps precision at 1.0 with no irrelevance.

Blocked reasons across the B-lab run:

| Reason | Count |
|---|---:|
| `ambiguous_input` | 2 |
| `state_withheld` | 2 |
| `scope_denied` | 1 |
| `unsupported_relationship_type` | 1 |
| `sensitivity_above_threshold` | 1 |
| `unclassified_sensitivity` | 1 |
| `probable_not_verified` | 1 |

Authorized trust labels: verified `6`, memory `1`, event `1`. Authorized
evidence units: B-lab 7 unclassified (explicit lab authorization) and 1
classified (`low` memory); B-safe 0 unclassified and 1 classified, showing
exactly where the current schema gap sits.

### Lab vs authorized evidence vs conversational capability

- **Lab retrieval** (`measured`): B2 runs under explicit lab scopes, including
  explicit authorization of unclassified evidence for measurement.
- **Authorized evidence** (`measured`): only evidence whose authorization is
  determinable by the caller's scope and the stored state/sensitivity. The labs
  report classified/unclassified evidence units separately.
- **Conversational capability** (`not_implemented`): no router, parser,
  context/prompt builder or responder is connected.

B2 is measured incrementally at the retrieval level. It is not gated by the
future conversational context char/item budget, and it does not claim production
latency or PostgreSQL plans.

### Minimal persistent baseline reports (L4)

The B0 baseline writer (`benchmarks/relational_retrieval_baseline`) persists a
minimal report by default: categories, synthetic ids, states and metrics survive,
while the measured query, setup turns, context text, fact/memory text, titles,
place text and generated answers are removed before JSON/Markdown
serialization. Grounding/naturality free text is only persisted with the
explicit protected `--include-protected-free-text` flag; it is never a detailed
default. The in-memory `run_benchmark` result remains complete for tests and
tooling. Tests cover the JSON and Markdown artifacts, runner stdout, logs and
the redaction traversal.

## Closing the sensitivity gap: A/B/C

At the time of the B2 experiment the schema classified `memories.sensitivity_level`
but had no `relationships.sensitivity_level`, no event sensitivity and no fact
sensitivity. The B1/B2 contract surfaces this instead of hiding it. S1 later
added the nullable relationship column; see the S1 note below.

### A — current behavior

Use the stored relational semantics and treat unclassified links as usable.

- Advantages: maximum recall; no schema change.
- Risks: a personal relationship, event or fact link is inherently personal but
  is surfaced without an explicit sensitivity classification. There is no
  auditable reason why it is safe.

### B — B2 safe default plus explicit lab authorization

Block unclassified hops by default (`unclassified_sensitivity`); allow an
explicit caller opt-in that keeps the label unclassified.

- Advantages: fail-closed by default; auditable four-way separation; no silent
  "None means low"; the exact gap is measured (7 unclassified vs 1 classified).
- Risks: relationship/fact/event expansion has zero production recall until a
  classification exists or a trusted caller opts in; the lab opt-in must never
  become an implicit production default.

### C — classification by information type plus a future migration

This is a proposal only; no policy or migration is changed here.

1. **Reuse the existing policies.** Keep
   `app.policies.trust.sensitivity_levels_at_or_below` and the answerable-state
   rules as the single gate. Add no parallel policy engine.
2. **Classify by information type.** Define a small mapping from information
   type to a base sensitivity: e.g. identity/kinship link vs residence vs health
   vs bereavement, with an explicit `unclassified` state that is not `low`.
3. **Future migration (proposed, not applied).** Add
   `relationships.sensitivity_level`, and a fact/event classification column or
   a reviewed classification table; backfill with `unclassified` first, then
   human review. Retrieval filters sensitivity before any limit, as B1 already
   does for memories.
4. **Answerability rule.** An unclassified row is not answerable until reviewed;
   a reviewed classification at or below the caller maximum is answerable.

- Advantages: a real, auditable classification; safe default plus recoverable
  recall; same policy surface for memories, relationships, events and facts.

> **S1 partial implementation.** S1 implements step 3 for relationships only:
> the column, the reversible migration with no backfill, the reader propagation
> and the internal modification primitive. Facts, events, global protection and
> conversational integration remain out of scope. See
> `docs/relationship-sensitivity-s1.md` for the exact boundary and the S2
> proposal.
>
> **S2/S4.1 update.** S2 later added the nullable fact column and path
> combination (`docs/fact-sensitivity-s2.md`); S4.1 added nullable event and
> media columns, event propagation to B2 and the internal primitives
> (`docs/event-media-sensitivity-s4-1.md`). Media remains outside the B2 graph,
> no backfill/index was added, and conversational integration/global protection
> are still out of scope.
- Risks: a large human-review/backfill effort; classification drift; a migration
  and index cost; deciding who may classify what; false precision if the
  taxonomy is too coarse.
- Explicitly unchanged here: no policy module edit, no migration, no backfill,
  no index.

## Indexes and migrations

B2 adds no index and no migration. It runs on the isolated in-memory SQLite
database. The B1 index proposal still applies for PostgreSQL scale and is
reproduced as a proposal, not applied:

- `relationships(person_a_id)`, `relationships(person_b_id)`;
- `memory_people(person_id)`;
- `event_people(person_id)`;
- `facts(subject_person_id, status)`, `facts(related_person_id)`.

The B2 fact evidence read filters on `facts(subject_person_id, fact_type,
status)`; `(subject_person_id, status)` plus the existing shape is the proposed
access path. No index decision is made in B2.

## Risks and limitations

- Retrieval-level A0 is not the full B0 pipeline; the numbers are not directly
  comparable to B0 latency/SQL. B0 remains its own measured reference.
- Latency is in-process SQLite, single-process, and not a production SLO.
- `allow_unclassified=True` and `authorized_diagnostics=True` are lab
  authorizations. Neither may become a silent production default. The safe
  default is `allow_unclassified=False`, `authorized_diagnostics=False`.
- The sensitivity gap is real: most relationship/event/fact evidence is
  unclassified, so the production-safe default has low relational recall
  (measured 0.143 on the positive cases).
- Blocked evidence is anonymized; operators who need target-level audit data
  must opt into diagnostics explicitly and treat the resulting report as
  protected.
- The deterministic probe universe is small; precision/recall are measured
  against hand-authored expected sets, not semantic quality.
- No real LLM, PostgreSQL/pgvector or concurrency behavior is measured.
- An ambiguous target surfaces several authorized hops; the caller still has to
  decide how to present the ambiguity. B2 only guarantees it is not collapsed.
- `indeterminate` and `truncated` are safe statuses, not answers: a caller must
  not present them as a definitive single-target conclusion.
- B-safe macro precision is 1.000 only over the single predicted positive case
  and is reported with 6 abstentions; it is not a claim about the abstained
  cases.
- The L4 protected free-text mode is intentionally unsafe-by-design for
  grounding/naturality debugging; operators must treat those reports as
  protected data.

## B3 proposal (partially implemented by B3.1)

> **B3.1 update.** Conversational integration is now implemented for the
> protected conversation path only, through a typed server-side plan parser and
> re-admission adapter; see `docs/relational-integration-b3.1.md`. The B2
> retriever, its datasets, cases, metrics and acceptance criteria are
> unchanged.

B3 should be a separate, reviewable change, not part of B2:

1. Add the sensitivity classification by information type and the proposed
   migration/backfill with `unclassified` first and human review.
2. Reuse the same policy gates and make B2's default classification-aware
   instead of relying on `allow_unclassified`.
3. Add the proposed indexes and measure the same 15 cases on PostgreSQL.
4. Only then connect a retrieval adapter to the conversational pipeline behind
   an explicit, tested boundary — still without a natural-language parser inside
   B2 and without changing B0/B1 expectations.
5. Keep the four-way separation and the structured blocked reasons through any
   context/prompt layer.

## Reproduce

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest tests/test_relational_retrieval_b2.py -q
```

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m benchmarks.relational_retrieval_b2.run \
  --repetitions 3
```

B0 and B1 keep their own commands:

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest tests/test_relational_access_b1.py -q

env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest benchmarks/relational_retrieval_baseline/tests -q

env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m benchmarks.relational_retrieval_baseline.run --strict
```

## Files

| File | Purpose |
|---|---|
| `app/relational/retriever.py` | B2 isolated one-hop retriever, contracts, authorization and report types. |
| `benchmarks/relational_retrieval_b2/cases.py` | The 15 structured cases and the query builder. |
| `benchmarks/relational_retrieval_b2/probes.py` | Narrow probe rows for security/ambiguity cases. |
| `benchmarks/relational_retrieval_b2/harness.py` | Isolated A0/B-safe/B-lab execution, checks and aggregation. |
| `benchmarks/relational_retrieval_b2/metrics.py` | Micro/macro precision-recall, abstentions, case resolution, evidence pressure, real path precision and percentile helpers. |
| `benchmarks/relational_retrieval_b2/report.py` | JSON/Markdown rendering. |
| `benchmarks/relational_retrieval_b2/run.py` | CLI runner. |
| `benchmarks/relational_retrieval_baseline/metrics.py` | L4 minimal persistent-report redaction (free text removed by default). |
| `benchmarks/relational_retrieval_baseline/report.py` | L4 JSON/Markdown writer with explicit protected free-text opt-in. |
| `tests/test_relational_retrieval_b2.py` | Isolated B2 contract, security, redaction, limits, budget/lifecycle/path/metrics matrices and A0/B-safe/B-lab tests. |
