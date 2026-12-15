# S3.3 — Authorized admission and protected conversational continuity

Status: implemented in the protected chat, web-chat and voice boundaries.
B2 relational expansion was later integrated by B3.1 in the protected
`ConversationService` only (see `docs/relational-integration-b3.1.md`).
B0/B1/B2 datasets and acceptance criteria are unchanged.

## Goals and non-goals

S3.3 wires the productive S3.2 `AuthorizedScope` into a reusable fail-closed
admission gate that runs before an `AnswerContext` is built. It also protects
conversation continuity, offers, stored response sources and reused history.
The protected flow requires a strictly `ready` S3.1 instance in every
environment, including development, and builds a fresh scope for each
operation.

Out of scope and unchanged:

- B0/B1/B2 datasets, cases, metrics and acceptance thresholds (`app/services/seed.py`
  is untouched);
- B2 retriever integration in `ConversationService`;
- migrations, indexes, dependencies, embedding policy, backfills or real data;
- administrative sensitivity/review surfaces, onboarding, claims and profiles;
- global protection outside the conversation admission path or a new RBAC.

## Surface map

| Surface | Ready instance (including dev) | v2 session | Fresh scope per operation | Admission boundary |
|---|---|---|---|---|
| `POST /api/v1/chat` | strict, non-ready → 503 | absent cookie bootstrap; presented invalid cookie → 503 | yes, built at the HTTP boundary | protected `ConversationService` |
| `POST /api/v1/chat/voice` | strict, before audio/STT/TTS/persistence | same | yes | protected `ConversationService` through `VoiceService` |
| `GET /chat` | strict, non-ready → 503 unavailable page | same; bootstrap sets cookie | yes | scope is built before reading the UI transcript |
| `POST /chat` | strict, non-ready → 503 unavailable page | same | yes | protected `ConversationService` |
| `POST /chat/reset` | not blocked (deletes only the conversation pointer cookie) | n/a | n/a | n/a |
| Admin, onboarding, health | not blocked by the chat guard | n/a | n/a | n/a |

### Conversation evidence paths covered

1. **Direct structured retrieval**: `StructuredRetriever.retrieve` and
   `retrieve_facts` for persons, relationships, facts, memories, events and
   media. The returned `PersonData` is admitted before
   `ContextBuilder.build_from_person_data`.
2. **Relationship-role lookup**: `RelationshipRepository.for_person` rows are
   admitted before `ContextBuilder.build_from_relationship_query`.
3. **Semantic memory retrieval**: PostgreSQL pgvector SQL and the SQLite
   fallback apply status, sensitivity, participant-person and participant-role
   filters before scoring/rank limits. In-memory admission re-checks every hit.
4. **Resolution and ambiguity**: `Resolution` candidates/persons are filtered
   against the scope before ambiguity or subject context is built.
5. **Continuity follow-ups**: elliptical fact, possessive and pronoun
   follow-ups only use an authorized person loaded from stored subject sources.
6. **Offers and accepted continuations**: offer turns are validated as part of
   the window; every memory/fact/person source is revalidated with the current
   scope and admission before continuation context is built.
7. **History snapshots**: responder and interpreter history are built from a
   revalidated window. Assistant turns with a missing or now-blocked source are
   dropped together with their paired user turn, so blocked stored content
   cannot re-enter a provider prompt.
8. **Profile/style**: the active profile must be authorized and match the
   resolved subject/profile id before preferred name, style, sensitive topics
   or positive topics are used.
9. **Responder output**: protected response sources are checked against the
   admitted context's allowed source ids; unauthorized citations fail closed
   to a safe unavailable reply with no sources.
10. **Providers and logs**: no blocked stored text or id is placed in a prompt,
    response source, responder/interpreter input or log line. Failure logs
    record categories/counts only, never content or ids.

## Admission contract

`app/services/admission.py` defines `EvidenceAdmission`, created from one fresh
`AuthorizedScope`. It fails closed if the scope is missing, empty or widened
(`authorized_person_ids` / `allowed_roles` empty, `other` allowed, lifecycle
allowlists empty). It never accepts HTTP parameters, lab flags, LLM output or
persisted continuity as authority.

| Evidence kind | Allowed | Blocked before `AnswerContext` |
|---|---|---|
| Person scope | every referenced person and participant id in `authorized_person_ids` | any out-of-scope person in a relationship, fact link, memory/event participant or media link |
| Relationship | answerable `verified`/`probable`, low sensitivity (≤ scope max), type in allowlist and not `other`, both endpoints in scope | pending/rejected, non-answerable states, `NULL` unclassified, medium/high, `other`, out-of-scope endpoint |
| Fact | answerable `verified`/`probable`, low sensitivity, type not `other`, subject and related person in scope | pending/rejected, `NULL`, medium/high, `other`, out-of-scope subject/related person |
| Memory | `consolidated`/`recurring`, sensitivity ≤ low, non-empty participants, every participant in scope, and every participant role either unassigned (`NULL`, as produced by onboarding) or in the explicit role allowlist | `candidate`, `archived`, medium/high, `NULL`/missing classification, missing participant, explicit unknown role, out-of-scope participant |
| Event | `planned`/`confirmed`/`completed`, sensitivity ≤ low, non-empty participants, every participant in scope and every role in the explicit role allowlist | `cancelled`, `NULL`, medium/high, missing participant, unknown/`NULL` role, out-of-scope participant |
| Media | sensitivity ≤ low; linked participants all in scope; a primary media fallback for the authorized subject is allowed only for that subject | `NULL`, medium/high, out-of-scope linked participant |
| Provenance source | source row exists and belongs to an authorized person (or has no person owner) | missing source or foreign-person source |

There is no allow-all fallback. `NULL` sensitivity is never authorized by the
reusable gate, even if a non-product scope carried `allow_unclassified=True`.
Product scope construction (`app/services/authorized_scope.py`) is unchanged:
`max_sensitivity=low`, `allow_unclassified=False`, exploration/diagnostic flags
off, `other` excluded and explicit non-empty role/status allowlists.

### Semantic filter ordering

`MemoryRepository` builds one set of visibility predicates (statuses,
sensitivity levels, all-participants-in-scope, at-least-one-participant, and
participant roles either `NULL` or inside the allowlist). An unassigned `NULL`
participant role (onboarding materializes `MemoryPerson.role=None`) is
admissible; an explicit role outside the allowlist still denies the memory. The
PostgreSQL `similarity_search` query applies every predicate in `WHERE` before
`ORDER BY distance ... LIMIT`. The SQLite fallback uses `list_admissible` with
the same predicates before scoring and the final rank `limit`, so blocked rows
cannot consume allowed slots. Semantic results are admitted again in memory as
defense in depth.

### Continuity and history revalidation

For a protected operation, `ConversationService` revalidates the loaded
`ConversationWindow` with the operation's fresh scope. Each assistant source
(`person`, `relationship`, `fact`, `memory`, `event`, `media`, `source`) is
looked up and admitted. A turn with any missing or blocked source is removed
from the window with its paired user turn. This window feeds pending
candidates, fact/possessive/pronoun follow-ups, offer detection, accepted-offer
continuation, responder history and interpreter history. Accepted continuations
also re-admit each loaded row before building context. Pending continuations
with no valid evidence use the existing honest no-stored-data reply without a
provider call.

### Safe unavailable projection

- Non-ready instance, invalid/stale session cookie, or scope-build failure at
  the protected boundary returns HTTP `503` (`Conversation service unavailable`
  or the Spanish unavailable page) before any conversation write, provider
  call or STT/TTS call.
- A protected service profile authorization failure raises a typed
  `AdmissionUnavailableError` before provider/persistence work; the endpoints
  project it as the same `503` unavailable response.
- A blocked/unauthorized responder citation is replaced by a fixed safe
  unavailable text with no sources; no blocked id/text is logged.
- A resolved person/data row outside the scope yields a no-data context (no
  person, candidates or evidence) rather than partial personal disclosure.

## Legacy laboratory path

The product path is protected by default (`MEMO_CHAT_LEGACY_LAB` unset/false).
For historical endpoint comparison only, `MEMO_CHAT_LEGACY_LAB=true` may
select the previous, unadmitted conversation flow on the server side while
`MEMO_ENVIRONMENT=development`. Settings validation rejects the switch outside
development, and the runtime guard ignores it outside development. Direct
`ConversationService` construction without `authorized_scope` remains the
explicit code-level laboratory path used by B0 and historical unit tests.

The protected branch never catches an identity, session, scope or admission
error to fall back to the legacy branch. There is no client-controlled flag,
query parameter or header that selects legacy.

## Fixtures and preservation

- `app/services/seed.py` and the B0/B1/B2 datasets are untouched.
- `demo/natural_conversation/seed.py` (the disposable natural-conversation
  fixture, not a B0/B1/B2 dataset) now declares explicit `low` sensitivity for
  eligible relationships/facts/media/events, keeps deliberate negative cases
  (`candidate` memories, pending/rejected facts/relationships, cancelled/NULL
  event, high memory, unknown/revoked cases in tests), and binds a singleton
  identity to Carmen so it can exercise the protected flow.
- `tests/conftest.py` keeps only the known historical endpoint-test modules on
  the explicit development lab legacy flow; new/unlisted modules and modules
  marked `protected_chat` use the default protected flow.
- No fixture assigns `low` indiscriminately; S3.3 tests include explicit
  `NULL`, medium/high, candidate/archived, cancelled, `other`, pending/rejected,
  unknown-role, out-of-scope, unbound, invalid-session and revoked-source cases.

## Limits

- The product person universe is still every `Person.id` in the instance
  database (S3.1/S3.2 decision). Scoped-person denial is exercised by
  `EvidenceAdmission` and semantic filters with a narrower scope, but there is
  no row-level ACL or multi-tenancy in this slice.
- Admission runs on rows fetched by the existing structured repositories and
  before `AnswerContext`; it does not add SQL indexes or change B1/B2 reader
  queries. Semantic memory visibility is pushed into SQL; structured reads keep
  the existing repository query shapes and filter in the admission layer.
- Events/media without any participant are blocked by the strict participant
  rule, except a subject's `primary_media_id` fallback row.
- Direct memory admission and semantic SQL treat an unassigned `NULL`
  participant role (onboarding leaves `MemoryPerson.role` unset) as admissible
  metadata for an already authorized participant, while an explicit unknown
  role still blocks that memory. Event direct admission remains role-strict: a
  stored `NULL`/unknown event role blocks that event until reviewed.
- B2 role-explicit relational hops are unchanged: the productive scope's closed
  `allowed_roles` excludes `NULL`, and the B1 reader role filter plus the B2
  classifier still deny onboarding memory participants without a role.
- Protected `/chat` transcript rendering revalidates each stored assistant
  response source with the current admission; turns whose sources cannot
  authorize are projected as a safe unavailable message. Provider history,
  continuity, offers and returned sources use the same source revalidation.
- PostgreSQL execution is covered by the focused protected tests against an
  isolated disposable PostgreSQL + pgvector test database; the default suite
  still runs on in-memory SQLite.
- The historical legacy laboratory switch is temporary and development-only.

## Evaluation

Focused S3.3 tests (`tests/test_authorized_admission_s3_3.py`) cover:

- dev unbound and non-ready fail closed on API, web and voice surfaces;
- first-session v2 cookie issuance/validation and fresh scope per operation;
- invalid cookie fail closed and no legacy fallback;
- explicit development-only legacy selection and production refusal;
- admission matrix across relationships, facts, memories, events, media,
  `NULL`/medium/high, `other`, pending/rejected, candidate/archived, cancelled,
  explicit unknown roles and out-of-scope people;
- onboarding-produced low/consolidated valid-provenance memories with
  authorized `role=None` participants admitted by direct structured and semantic
  retrieval, while the same participants remain denied by B2 role-explicit
  relational hops;
- semantic SQL filtering before rank limits (SQLite path and shared predicate
  builder used by PostgreSQL);
- admitted provenance source authorization and media source revalidation;
- primary-media authorization only for the authorized subject and no unlinked
  media source bypass;
- protected `/chat` projection of historical assistant content whose stored
  sources no longer authorize;
- low-only admission even under a wide laboratory scope;
- safe unavailable mapping for admission construction failures;
- revoked profile authorization terminating voice before STT;
- revoked fact/memory source revalidation for history, follow-ups and offers;
- provider/prompt/source/log isolation, including a malicious responder;
- invalid profile authorization failing closed without writes/provider calls;
- the disposable natural-conversation dataset running end to end under the
  protected flow.

Run focused checks:

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest tests/test_authorized_admission_s3_3.py -q

env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest \
  tests/test_instance_identity.py \
  tests/test_authorized_scope_s3_2.py \
  tests/test_chat_session_security.py \
  tests/test_chat_api.py tests/test_chat_ui.py tests/test_voice_api.py \
  tests/test_natural_conversation_demo.py -q
```

Measured focused results in this environment:

- `tests/test_authorized_admission_s3_3.py`: 24 passed.
- Relevant onboarding + S3.3 + semantic SQLite tests: 178 passed.
- Full SQLite suite: 1347 passed, 12 skipped (PostgreSQL-only profile tests).
- Focused protected tests on isolated PostgreSQL + pgvector (S3.3, onboarding
  S4.3 and authorized scope S3.2): 96 passed.
- Protected chat performance probe (30 protected requests, in-memory SQLite,
  fresh S3.2 scope per request): 34 SQL statements (30 SELECT) per request;
  p50 26.4 ms, p95 29.4 ms; 0 false positives, 0 false negatives and 0 leaks.
- B0 strict: 15/15 criteria, 0 unexpected failures, 0 sensitive leaks.
- B2 lab: all 15 cases, 0 failed case checks and 0 failed safety invariants;
  B-safe micro recall 0.125 / macro precision 1.000 (6 abstentions), B-lab
  micro recall/precision 1.000, as documented in `docs/relational-retrieval-b2.md`.

B0/B1/B2 keep their own reference commands and unchanged expectations; see
`docs/relational-retrieval-b2.md`.

## Files

| File | Change |
|---|---|
| `app/services/admission.py` | New reusable fail-closed admission gate and memory filter contract. |
| `app/api/instance_guard.py` | Strict ready guard, first-session v2 session boundary, fresh scope build, development-only explicit legacy guard. |
| `app/api/v1/endpoints/chat.py` | Protected branch; single-session bootstrap; fail-closed 503; no legacy fallback. |
| `app/api/v1/endpoints/voice.py` | Protected branch before audio/STT/TTS/persistence; scope passed to `VoiceService`. |
| `app/web/chat.py` | Protected GET/POST branch, session bootstrap cookie and safe unavailable page. |
| `app/voice/service.py` | Passes protected authorization inputs to `ConversationService`. |
| `app/services/conversation.py` | Admission before `AnswerContext`, window/source/continuity/offer revalidation, semantic filtered search, response-source fail-closed validation. |
| `app/repositories/memory.py` | Shared SQL visibility predicates, filtered pgvector search and SQLite candidate query before limits. |
| `app/retrieval/semantic_retriever.py` | Propagates admission filters on PostgreSQL and SQLite paths. |
| `app/core/config.py` | Development-only explicit `chat_legacy_lab` setting and validation. |
| `demo/natural_conversation/seed.py` | Explicit low sensitivity for eligible demo rows and ready instance binding. |
| `tests/conftest.py` | Explicit lab legacy default marker handling for historical tests. |
| `tests/test_authorized_admission_s3_3.py` | New S3.3 contract, admission, continuity, isolation and evaluation tests. |
| `tests/test_authorized_scope_s3_2.py` | Updated direct boundary expectation for removed dev/unbound protected fallback. |
| `docs/authorized-admission-s3.3.md` | This map, contract, limits and evaluation document. |
