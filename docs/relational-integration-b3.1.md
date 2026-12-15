# B3.1 — Authorized relational integration in protected conversations

Status: implemented in the protected conversation flow only. B3.1 connects the
existing B2 `RelationalRetriever` to `ConversationService` through a typed
server-side plan parser for three explicit Spanish query families:
`relation_person`, memory participant activity, and `related_fact`.

Out of scope and unchanged:

- B0/B1/B2 datasets, benchmark cases, metrics and acceptance criteria;
- migrations, indexes, dependencies, onboarding and scope construction;
- `Allow_unclassified`, diagnostic flags or the productive `AuthorizedScope`;
- legacy laboratory conversation behavior (the parser/executor runs only when a
  productive `EvidenceAdmission` is present).

## Delivery and commit deviation

The B3.1 delivery is consolidated across two commits. `501a767`
(`chore(lint): remove duplicate literal in claim grounding`) already landed
with mixed hunks in `app/llm/claim_grounding.py`: three lint/formatter-only
hunks (the duplicate `"el"` stopword and two line-wrapping hunks) plus four
B3.1-scope hunks:

1. import `EpistemicKind`;
2. include `context.related_people` as subject support units;
3. route unresolved, non-stored relational patterns to the deterministic
   responder;
4. route probable relations or non-verified facts in `fact_query` to the
   deterministic responder.

The four B3.1 hunks are scope-only (no unrelated feature behavior) and are
covered by the provider-path regressions in
`tests/test_relational_integration_b3_1.py`
(`test_provider_unresolved_relational_plans_abstain_honestly`,
`test_provider_probable_related_fact_falls_back_to_uncertain_reply`,
`test_provider_related_fact_forces_hop_and_fact_dependency_sources`) and the
deterministic probable-relation coverage. The follow-up commit
`feat(conversation): integrate authorized relational retrieval` contains only
the remaining B3.1 files/hunks, excludes formatter-only noise and unrelated
files, and does not touch `app/llm/claim_grounding.py`. Together with
`501a767`, it forms the B3.1 delivery over `df214d8`.

## Server-side relational plan

`app/retrieval/relational_plan.py` parses explicit Spanish questions into a
typed `RelationalPlan`. It never resolves names, reads storage or accepts ids
from the client. The service resolves the anchor name server-side through the
existing admitted resolver.

| Pattern | Spanish examples | B2 operation |
|---|---|---|
| `relation_person` | `¿Quién es la hija de Carmen?`, `¿Quién era el hijo de María?`, `¿Cómo se llama la madre de Antonio?`, `¿Quién es la pareja de Carmen?` | `relation_person` |
| `memory_participant_activity` | `¿Con quién iba Antonio a pescar?`, `¿Con quién compartía Antonio las tardes de pesca?`, `¿Con quién solía pescar Antonio?` | `participants` (`memory` domain only) |
| `related_fact` | `¿Dónde vive la hija de Carmen?`, `¿A qué se dedica el hijo de María?`, `¿Qué aficiones tiene la mujer de Antonio?`, `¿Dónde trabaja la hija de Carmen?` | `related_fact` |

Directions are explicit: asking for a daughter maps the target-relative
`child_of` relation and queries the anchor with `parent_of`; the inverse is used
for a mother/father. Accent/case folding and lowercase STT forms are supported.
The parser is narrow and fail-closed: unsupported phrasings return `None`.

The service only parses/executes plans when the protected admission exists. It
uses the operation's fresh `EvidenceAdmission.scope` and a finite
`RetrievalBudget(max_hops=1)` (all default limits finite) with no diagnostics
opt-in. It never reads `report.diagnostics`.

## Re-admission and post-B2 participant adapter

All B2 results are converted back to ORM rows and re-admitted before an
`AnswerContext` is built:

- relation hops reload `Relationship` rows and require
  `EvidenceAdmission.admit_relationship` plus source provenance admission;
- `related_fact` reloads both the relationship hop and every fact row, checks
  the fact subject is the resolved target and admits the fact and provenance;
- memory participants reload each backing `Memory` row, re-admit the memory and
  its provenance source, and check the memory really contains the anchor and
  target participants.

`app/services/relational_adapter.py` implements the memory-only post-B2
participant adapter:

- only `memory_participant` evidence is accepted (events are never read);
- the query activity is folded, tokenized and lightly stemmed (for example
  `pescar` matches the stored `pesca` in `Tardes de pesca`) and every normalized
  activity token must appear in the authorized backing memory's title or
  narrative;
- the anchor is excluded, duplicate targets are merged while preserving all
  backing memory evidence, and a `role=None` participant (or one outside the
  productive role allowlist) is rejected even if a report is supplied directly;
- a truncated, indeterminate, blocked/ambiguous, empty or lexically irrelevant
  result abstains with no generic fallback.

## Conversation context, sources and continuity

`AnswerContext` has three minimal B3.1 fields: `related_people`,
`relational_pattern` and `relation_label`.

- `relation_person` keeps the anchor as the subject, attaches the target as a
  related person, exposes the admitted relationship in the existing
  verified/probable relation lists with the target-relative type and confidence,
  and cites `person.subject`, `person.related`, the relationship with its
  epistemic confidence and its provenance source when present.
- `memory_participant_activity` keeps the anchor as the subject, attaches the
  deduplicated target participant(s) as related people and attaches only the
  relevant re-admitted memories. Items remain `memory`, never verified/probable
  facts, and the responder quotes the stored memory as a memory.
- `related_fact` makes the **target person the subject** (`context.person`), the
  anchor a related person, the target's facts the facts, and the relationship
  hop the supporting relation. A probable relationship path downgrades the
  fact confidence so the answer is phrased as uncertain. Persisted response
  sources include the target subject, anchor related person, fact/provenance
  and relationship hop/provenance. The service validates and forces those
  fact/relation dependency sources even when a generative responder cites only
  a subset, so revocation of either the relationship hop (for example setting
  its sensitivity to `NULL`) or the fact always invalidates the stored turn and
  its continuity on the next protected operation.
- Mixed verified/probable relation targets are all surfaced: verified targets
  are stated as confirmed, probable ones as uncertain, and every relationship
  row keeps its own epistemic usage in the sources.
- The B2 query scope is defensively constrained server-side on every relational
  query: `allow_unclassified`, `explore_withheld`, `explore_above_threshold`
  and `authorized_diagnostics` are disabled even if a caller supplied a
  laboratory scope.

Only `related_fact` promotes the target into the continuity subject with
relationship and fact dependencies. `relation_person` does not promote its
related target as the continuity subject, and memory participant activity uses
`memory_query`, which is not a person/fact continuity intent — no new
continuity is added for those patterns.

## Wrong-anchor and generic fallback prevention

A typed `related_fact` plan is intercepted before generic fact routing. If the
anchor is unknown/ambiguous, the relationship/target is blocked/ambiguous or
truncated, or the target has no authorized relevant fact, the turn abstains
with no generic fallback to resolving the anchor and answering the anchor's own
fact. The B3-3 case (`¿Dónde vive la hija de Carmen?` with no stored target
residence) therefore never returns Carmen's move fact.

## Context/prompt/responder and allowed sources

- `prompt_builder.allowed_sources` maps related people to `person.related`,
  relation rows to their epistemic confidence, and relation provenance to
  `source.provenance`.
- The prompt renders related people, relational answer instructions, the
  relation with target-relative type/confidence for `relation_person`, the
  supporting path for `related_fact`, and still fails closed on untrusted
  history.
- `DeterministicResponder` answers the two new relational shapes explicitly and
  extends fact sources with the related anchor and supporting relation. A
  probable relation is stated as uncertain and never promoted to verified.
- `OpenAICompatibleResponder` keeps the existing source allowlist, grounding
  checks and deterministic fallback for these contexts. Probable relational
  paths/facts and unresolved relational plans are routed to the deterministic
  responder so a provider can never promote probable data to verified or
  improvise an answer where the plan abstains.

## Tests

`tests/test_relational_integration_b3_1.py` covers:

- parser variants and negative/narrative rejection;
- activity normalization and title/narrative lexical matching;
- participant adapter truncated/indeterminate/no-relevant abstention;
- protected `relation_person` verified/probable/blocked/ambiguous cases;
- protected memory participant activity, Spanish variants, role `None`
  exclusion, memory-only event exclusion, dedupe preserving all memory evidence;
- protected `related_fact` target-subject answer, wrong-anchor abstention,
  probable confidence downgrade, and continuity invalidation after revoking the
  relationship hop or the fact;
- mixed verified/probable relation targets and provider-path regressions for
  forced dependency citations, probable fallback, honest unresolved
  abstention and server-side scope flag constraints;
- protected API, web and voice surfaces for the new relational patterns.

Run focused checks:

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest tests/test_relational_integration_b3_1.py -q

env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest \
  tests/test_authorized_admission_s3_3.py \
  tests/test_authorized_scope_s3_2.py \
  tests/test_relational_retrieval_b2.py \
  tests/test_prompt_builder.py \
  tests/test_intent_router.py -q
```
