# S3.2 — productive AuthorizedScope and typed signed session

S3.2 adds a productive, fail-closed `AuthorizedScope` constructor and an
additive typed validator for the signed v2 chat-session cookie. It consumes an
already-`ready` S3.1 `InstanceResolution` plus a `ValidatedChatSession`, always
re-resolves and compares the persisted instance identity, verifies the session
proof, and returns a fixed server-owned scope over the current database's
person ids.
S3.2 itself introduces only this builder and typed validator. Its protected
consumption by `ConversationService`, `ContextBuilder`, retrieval and the
chat/web/voice boundaries was added later in S3.3; see
`docs/authorized-admission-s3.3.md` for that map and admission contract.

## Quick path

1. Resolve readiness with the S3.1 `InstanceIdentityService`; only `ready`
   proceeds.
2. At the boundary, pass the raw cookie and the resolved instance id to
   `validate_chat_session_cookie`; it returns a `ValidatedChatSession` carrying
   an opaque server-issued proof or `None`.
3. Build the scope per operation with
   `await build_authorized_scope(session, resolution, validated_session)` or
   `AuthorizedScopeBuilder(session).build(...)`. The builder re-resolves the
   persisted identity and strictly compares it with the supplied resolution.
4. Any non-ready state, stale/fabricated resolution, incoherent resolution,
   wrong-instance/invalid/tampered session, empty person universe or missing
   subject raises a typed fail-closed error.

## Approved operational decision

| Topic | Decision |
|---|---|
| Unit of isolation | One Memo instance database per assisted person, as established by S3.1. |
| Product universe | Every `Person.id` in the current database. There is no row-level ACL or tenant model in this slice. |
| Authorization input | Only a `ready` S3.1 resolution matching the persisted identity and a validated v2 session with a valid server proof. |
| Laboratory API | Not exposed by S3.2. No lab flags, target constraints, HTTP parameters, raw cookies, `Request` or session-id strings are accepted by the builder. |
| Scope lifetime | Built fresh for each operation; no process or persistent cache. |
| Fail-closed rule | Any ambiguity, missing object, persisted mismatch, invalid session proof, empty universe or non-ready state denies scope construction. |

## Public API

| Module | Symbol | Purpose |
|---|---|---|
| `app/services/chat_session.py` | `ValidatedChatSession(instance_id, session_id, key_id, proof)` | Frozen typed result of a successful v2 cookie validation; `proof` is opaque, non-secret and hidden from `repr`. |
| `app/services/chat_session.py` | `validate_chat_session_cookie(cookie_value, instance_id)` | Reuses `app.security.read_chat_session_id`, emits the server-side session proof and returns a typed session or `None`. |
| `app/services/chat_session.py` | `verify_chat_session_proof(chat_session)` | Constant-time (`compare_digest`) check of the proof against the active or previous signing key. |
| `app/services/authorized_scope.py` | `AuthorizedScopeBuilder(session).build(resolution, chat_session)` | Async productive scope factory, one fresh build per call. |
| `app/services/authorized_scope.py` | `build_authorized_scope(session, resolution, chat_session)` | Convenience wrapper around one builder build. |
| `app/services/authorized_scope.py` | `AuthorizedScopeError` hierarchy | Typed fail-closed errors for invalid inputs and inconsistent state. |
| `app/repositories/person.py` | `PersonRepository.list_ids()` | Read-only `SELECT Person.id` returning an immutable `frozenset[uuid.UUID]`. |

## Origin of each scope parameter

Every value is server-owned; none is supplied by HTTP input, a request target
or a laboratory caller.

| `AuthorizedScope` field | Product value | Origin |
|---|---|---|
| `authorized_person_ids` | `frozenset` of all current `persons.id` | `PersonRepository.list_ids()`, re-queried every build; must be non-empty and contain the resolved subject. |
| `max_sensitivity` | `SensitivityLevel.low` | Fixed server-side product threshold. |
| `allow_unclassified` | `False` | Fixed; `NULL` stays unclassified and is never treated as `low`. |
| `authorized_diagnostics` | `False` | Fixed; no blocked target ids, paths or reasons are exposed. |
| `explore_withheld` | `False` | Fixed; withheld states are not read into the report. |
| `explore_above_threshold` | `False` | Fixed; above-threshold rows are not explored. |
| `require_verified` | `False` | Preserves the existing policy where `verified` and `probable` are answerable; `pending`/`rejected` stay withheld. |
| `allowed_kinds` | All `ConnectionKind` members | Explicit server-side non-empty frozenset. |
| `allowed_relationship_types` | All `RelationshipType` values except `other` | Explicit server-side enum-derived allowlist; `other` is never authorized. |
| `allowed_memory_statuses` | `consolidated`, `recurring` | Explicit server-side policy allowlist. |
| `allowed_event_statuses` | `planned`, `confirmed`, `completed` | Explicit server-side policy allowlist. |
| `allowed_roles` | Explicit closed frozenset of current known participant roles, including the Spanish vocabulary used by `demo/natural_conversation/seed.py` and the English vocabulary in `app/services/seed.py` | Server-side canonical constants; unknown roles are denied rather than falling back to any-role. |

There is no allow-all fallback: `authorized_person_ids` is never `None`,
`allowed_roles` is never `None`, and every allowlist is explicit and non-empty.
Existing policies under `app/policies/` and the B2 retriever are unchanged.

## Fail-closed validation order

1. **Resolution input and persisted readiness.** A non-`InstanceResolution`
   input raises `InvalidResolutionError`. The builder then always calls
   `InstanceIdentityService(session).resolve()` on the current database. A
   persisted state that is not a valid `InstanceReadiness` enum member raises
   `InvalidResolutionError`. A valid enum state other than `ready` raises
   `InstanceNotReadyError` with that persisted state, including `unbound`,
   `profile_missing` and the development unbound fallback. A supplied resolution
   with a non-enum state raises `InvalidResolutionError`; a supplied valid enum
   non-ready resolution raises `InstanceNotReadyError`.
2. **Deep coherence and strict singleton key.** Missing `identity`,
   `subject_person` or `profile`, a singleton key that is not strictly
   `type(value) is int and value == 1` (booleans and floats are rejected), a
   sentinel UUID zero instance id, invalid UUID fields, an identity subject
   that differs from the resolved person, a profile belonging to another person,
   or an inactive profile all raise `IncoherentResolutionError`.
3. **Persisted match.** The supplied resolution must match the freshly resolved
   persisted one on `instance_id`, `subject_person_id`, subject person id,
   profile id, profile `person_id` and profile `is_active`. Any mismatch raises
   `IncoherentResolutionError`; the scope is then derived only from the
   persisted resolution.
4. **Typed session and proof.** `None`, a raw cookie string, a bare UUID
   (including one newly minted by `resolve_chat_session_id`), a mapping/object or
   any other non-`ValidatedChatSession` value raises `InvalidChatSessionError`.
   The builder verifies the session proof in constant time against the active
   or previous configured key; a fabricated dataclass, altered field, unknown
   or retired key, or mismatched proof raises `InvalidChatSessionError`. A
   validly signed session whose `instance_id` differs from the persisted
   instance raises `ChatSessionInstanceMismatchError`.
5. **Current person universe.** The builder queries `PersonRepository.list_ids()`
   for the current database. Empty results raise `EmptyPersonUniverseError`; a
   subject absent from the universe raises
   `SubjectOutsidePersonUniverseError`.
6. **Scope construction.** The fixed product scope is built and returned. If an
   internal allowlist invariant were ever empty or included `other`, the builder
   fails closed with `IncoherentResolutionError` instead of returning a scope.

### Error map

| Error | Trigger |
|---|---|
| `InvalidResolutionError` | Input is not an S3.1 `InstanceResolution`, or a persisted/supplied readiness state is not a valid `InstanceReadiness` enum member. |
| `InstanceNotReadyError` | Persisted or supplied valid `InstanceReadiness` enum state other than `ready`; exposes `.state`. |
| `IncoherentResolutionError` | Missing/mismatched ready objects, persisted resolution mismatch, non-strict singleton key, sentinel UUID zero, invalid identity/profile coherence, or unsafe scope invariant. |
| `InvalidChatSessionError` | Missing, raw, string, bare UUID, non-typed session input, fabricated dataclass, missing/mismatched proof or unknown/retired key id. |
| `ChatSessionInstanceMismatchError` | Validly signed session bound to another instance. |
| `EmptyPersonUniverseError` | Current database has no person ids. |
| `SubjectOutsidePersonUniverseError` | Resolved subject id is not in the current person universe. |

## Signed session validation

`validate_chat_session_cookie(cookie_value, instance_id)` delegates signature,
domain-separation, key-rotation and instance-binding checks to the existing
`app.security.read_chat_session_id` and only then produces
`ValidatedChatSession(instance_id, session_id, key_id, proof)`. The proof is an
HMAC issued server-side from the configured active or previous key over a v2
proof domain and the key id, instance id and session id. It is opaque, never
contains or exposes the secret, and is excluded from `repr` and errors. The
builder recomputes it with `hmac.compare_digest` and rejects unknown or retired
key ids.

| Cookie input | Result |
|---|---|
| Valid v2 cookie for this instance and active/previous configured key | `ValidatedChatSession` with matching `key_id` and valid server proof. |
| Absent, empty or non-string value | `None`. |
| Legacy v1 three-part cookie | `None`. |
| Tampered payload/signature, wrong domain, malformed UUID or extra part | `None`. |
| Cookie signed for another instance | `None` at validation; a typed session with the wrong `instance_id` raises a mismatch error in the builder. |
| Unknown or retired key id | `None`. |
| Fresh UUID minted by `resolve_chat_session_id` when no valid cookie exists | Never a `ValidatedChatSession`; the builder rejects the bare UUID. |
| Fabricated `ValidatedChatSession` or altered instance/session/key/proof | Proof verification fails; the builder raises `InvalidChatSessionError`. |

## Authorized universe and cost

The universe is the complete set of `persons.id` values in the current
instance database. S3.1 already enforces one assisted person per database, so
this slice adds no ACL, tenant filter or per-row permission model.

`PersonRepository.list_ids()` runs only `SELECT Person.id`; it does not load
person content, aliases or related rows. Its cost is `O(n)` over the persons
table using the existing primary key. It returns an explicit immutable
`frozenset`, is recomputed for each scope build and keeps no persistent cache.
Adding a person is visible to the next build; a previously returned scope is
not mutated.

## Product versus laboratory behavior

| Aspect | B2 laboratory `default_scope` | S3.2 product builder |
|---|---|---|
| Caller inputs | Explicit flags, targets, optional `authorized_person_ids` | Only a ready S3.1 resolution and typed validated session |
| Person scope | Optional; `None` means allow-all in the lab | Explicit non-empty frozenset; never `None` |
| `allow_unclassified` | Test opt-in allowed | Always `False` |
| Diagnostic/exploration flags | Test opt-in allowed | Always `False` |
| Allowlists | Caller-overridable or implicit defaults | Fixed server-side explicit non-empty values |
| Lifetime | Caller-owned query scope | Fresh per operation |

The B2 retriever itself is unchanged and remains read-only. S3.2 only builds a
scope value compatible with the existing `AuthorizedScope` contract. Under a
server-built scope, `low` classified evidence is eligible, `medium`/`high` and
`NULL` unclassified evidence are blocked, `verified`/`probable` trust states are
preserved without promotion, `pending`/`rejected` remain withheld, and
relationship type `other` is excluded.

## Multi-instance and rotation behavior

- A v2 cookie is bound to the instance id in its signature. Two fictitious
  installations with coincident subject, profile and session UUIDs still reject
  each other's session in the builder because their instance ids differ.
- Passing a resolution from another database is also rejected even when the
  subject person id is identical, because each build compares it against the
  persisted identity and profile of the current database.
- Key rotation keeps previous-key v2 cookies and their proofs valid while the
  previous key is configured; removing the previous key rejects them
  immediately.
- Each scope is scoped to the current database's person universe; there is no
  shared mutable cache between installations.

## Explicitly out of scope and limits

- **S3.3 was implemented in a later change.** The protected chat/web/voice
  boundary consumes this scope; see `docs/authorized-admission-s3.3.md` for the
  admission map, contract, limits and evaluation.
- **No global conversational protection beyond the protected boundary is
  claimed.** B2 remains isolated from `ConversationService`.
- S3.2 itself did not modify `app/relational/retriever.py`, `app/security.py`,
  `app/policies/`, `ConversationService`, retrieval/context building, endpoints
  or routes. S3.3 later wired the protected boundary and admission; see
  `docs/authorized-admission-s3.3.md`.
- No migration, index, dependency, configuration, `.env`, `recursos/`, Docker
  or real PostgreSQL database change was made. S3.2 validation used isolated
  SQLite only; the later S3.3 protected tests are also verified against an
  isolated disposable PostgreSQL + pgvector test database.
- No person-level sensitivity, event sensitivity, role catalog, RBAC or
  multi-tenancy was added. The closed role allowlist uses canonical constants
  covering the current stored product roles, including the demo/natural
  conversation vocabulary, and fails closed for unknown future roles.
- The development unbound fallback remains an edge convenience for S3.1 only;
  it cannot build a productive scope.

## S3.3 handoff map

S3.3 later wired this boundary in a separate reviewable change, completing
these steps:

1. Resolve readiness and validate the cookie at each protected boundary.
2. Call `build_authorized_scope` per operation, never cache the scope.
3. Pass the built scope into the protected conversation/retrieval admission
   without widening its allowlists or flags.
4. Add endpoint/conversation tests proving denied states and blocked evidence
   never reach context, prompts or responses.
5. Verify the scoped path against an isolated PostgreSQL test database when
   the authorized test environment is available.

## Verification

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest tests/test_authorized_scope_s3_2.py -q
```

Focused S3.1, B0/B1/B2/S1/S2, session-security and Ruff checks are run
separately without modifying their expectations.

## Files

| File | Change |
|---|---|
| `app/services/authorized_scope.py` | New productive fail-closed scope builder with persisted identity revalidation, canonical role constants and typed exceptions. |
| `app/services/chat_session.py` | New additive typed v2 cookie validation result, server-side proof issuance and proof verification. |
| `app/repositories/person.py` | Added only `PersonRepository.list_ids()`. |
| `tests/test_authorized_scope_s3_2.py` | New S3.2 contract, security, coherence, session and installation tests. |
| `docs/authorized-scope-s3.2.md` | This design and boundary document. |
