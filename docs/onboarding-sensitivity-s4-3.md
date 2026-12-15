# S4.3 — onboarding sensitivity, memory review decision, derived preview and instance binding

S4.3 extends the existing admin-led onboarding draft with the minimum fields
needed to carry the S1/S2 nullable sensitivity contracts and an explicit memory
review/consolidation decision through review, consent and activation. It adds a
read-only derived preview, embeds memories during onboarding materialization
only under the approved in-process deterministic policy, and binds a new
`InstanceIdentity` transactionally when the instance is still unbound. It does
not add tables, migrations,
dependencies, endpoints outside onboarding, conversational enforcement, B2
changes, events/media onboarding, RBAC, multi-tenancy or new onboarding flows.

## Quick path

1. Save an onboarding draft with optional `sensitivity_level` on people
   (relationships) and facts, and `memory_status` on memories.
2. Read the derived preview:
   `GET /api/v1/admin/onboarding/{id}/preview` or the
   `/admin/onboarding/{id}/preview` page / preview panel in the detail UI.
3. Record consent again whenever the fingerprint changed; legacy drafts whose
   stored fingerprint predates S4.3 require reconsent.
4. Activate with `POST /api/v1/admin/onboarding/{id}/activate`.

## Draft schema extension

| Draft field | Contract | Legacy default |
|---|---|---|
| `people[].sensitivity_level` | `SensitivityLevel \| None` for the relationship created from that person entry; `null` is unclassified, never `low`. | `null` |
| `facts[].sensitivity_level` | `SensitivityLevel \| None`; `null` is unclassified, never `low`. | `null` |
| `memories[].memory_status` | Explicit review/consolidation decision (`MemoryStatus`); activated memories keep the chosen status instead of always becoming `candidate`. | `candidate` |

The existing `memories[].sensitivity_level` stays non-null with its `low`
default. Invalid enum values and extra fields are rejected with `422` by the
existing strict onboarding schemas.

## Legacy compatibility and fingerprint/reconsent

- Legacy stored payloads without the new keys continue to parse through the
  defaults above (`null` relationship/fact sensitivity, `candidate` memory
  status, `low` memory sensitivity).
- The consent fingerprint is still the canonical SHA-256 of the normalized
  draft. Because normalization now includes the new fields, a pre-S4.3 stored
  fingerprint no longer matches; progress reports a consent mismatch and
  activation returns `409` until the operator records consent again.
- Saving any new sensitivity/status value also changes the fingerprint and
  clears the previous consent. The UI shows a reconsent form when a stored
  consent is stale instead of hiding it behind the recorded-consent message.

## Derived preview (no score)

The preview is computed at read time from the current draft and instance
binding state; it is never persisted and contains no scoring field.

- Relationship, fact and memory projections expose the status, provenance
  source key and sensitivity that would be materialized.
- Memories expose both policy eligibility (`embedding_eligible`: reviewed
  status plus `low` sensitivity) and current runtime outcome
  (`embedding_will_be_created`). The runtime outcome is true only when the
  memory is eligible, pgvector storage is available and the embedder
  implementation is authorized by the onboarding policy below; a preview
  never calls the embedder.
- The response also includes the current fingerprint, consent match, readiness,
  blockers, counts and whether instance identity is already bound or would be
  bound on activation. Readiness and blockers also reflect terminal activation
  and an existing/incompatible instance identity binding, so the preview does
  not report ready when activation would be rejected. `will_bind_instance_identity`
  is true only for a draft with no existing binding; a legacy activated session
  (pre-S4.3, no identity row) is terminal and reports it false.
- UI surfaces: the onboarding detail page includes a "Vista previa derivada"
  panel and `/admin/onboarding/{id}/preview` renders the same read-only view.

## Materialization behavior

Activation creates the package through the existing repositories in one
transaction and preserves:

- relationship `status` (certainty), `source_id` provenance and nullable
  `sensitivity_level`;
- fact `status`, `source_id` provenance and nullable `sensitivity_level`;
- memory `memory_status` (the explicit draft decision), `source_id` provenance
  and `sensitivity_level`;
- profile activation behavior, sensitive topics and `data_origin` unchanged.

## Onboarding embedding policy

Embedding processing during onboarding is restricted to the approved
non-external provider policy:

- The only authorized implementation is the exact in-process
  `DeterministicEmbedder`. Its implementation was reviewed/confirmed to make
  no external communication (`app/embeddings/deterministic.py` imports only
  standard-library hashing, math and regex modules). The authorization check
  matches the exact implementation type, so subclasses or wrappers that could
  alter behavior are not trusted.
- Every `openai_compatible` embedder is denied, regardless of whether its
  `base_url` points to localhost, a local IP/network endpoint or an external
  service. Base URLs, hostnames, IP addresses and provider names are never
  treated as proof of trust.
- Unknown, ambiguous or disabled/absent embedders are denied. No embedding is
  generated in those cases.
- Onboarding resolves its embedder through a dedicated optional dependency/helper
  that catches unknown, missing, ambiguous or otherwise invalid provider
  configuration from the global provider wiring and passes `None` to the
  service. Preview and activation therefore still succeed with `embedding = NULL`
  even when the global embedder settings cannot be constructed; the global
  provider wiring and configuration validation remain unchanged.
- Existing content restrictions remain: only memories with reviewed status
  (`consolidated`/`recurring`) **and** `low` sensitivity are eligible.
  Pending/history statuses (`candidate`, `archived`) and restricted
  sensitivities (`medium`, `high`) stay unembedded.
- Persistence still requires PostgreSQL/pgvector. On any denied condition the
  memory is materialized normally with `embedding = NULL`; the absence of an
  embedding never blocks materialization or activation. The preview reports
  the same authorization outcome through `embedding_will_be_created` and the
  embeddings count.

This policy only governs onboarding materialization; it does not change the
global embedder configuration, provider wiring, admin memory creation or
embedding backfill.

## Participant role limitation (`role=None`, S3.3 direct retrieval and B2)

Onboarding materializes `MemoryPerson` rows without assigning a participant
role, so those rows keep `role=None`. No automatic role inference or
assignment was added. The later S3.3 direct protected retrieval admission and
semantic SQL admit these unassigned (`NULL`) roles for authorized participants
when the memory otherwise satisfies the direct contract (reviewed
`consolidated`/`recurring`, low sensitivity, valid provenance); explicit
unknown roles remain blocked. Under the current productive S3.2 scope,
`AUTHORIZED_SCOPE_ROLES` is a closed allowlist of known canonical role values
and does not include `None`; B2 role-explicit participant hops are intentionally
unchanged and still deny onboarding memory participants lacking a role (the B1
reader's role SQL filter excludes `NULL` before classification, and the B2
classifier rejects any role outside the allowlist). B2 and the productive scope
were intentionally unchanged in S4.3 and remain unchanged. This limitation is
documented to be evaluated during B3.

## Transactional instance binding

- When no `InstanceIdentity` row exists, activation creates the singleton bound
  to the newly created subject person in the same transaction as the rest of
  the package. Any later failure rolls the binding back with the materialized
  rows and the draft-to-activated claim.
- If an instance identity already exists, activation rejects with `409`
  (`OnboardingInstanceIdentityConflictError`) and leaves the draft untouched
  and no package rows created. New onboarding never rebinds or overwrites an
  existing identity.
- Concurrent activations race on the database singleton constraint: the loser
  receives the conflict error and its transaction rolls back all materialized
  rows and the activation claim; only the winner binds and materializes once.

## UI and CSRF

The onboarding detail page captures relationship/fact sensitivity (including an
explicit "Sin clasificar" empty option) and the memory review/consolidation
decision in its existing per-section add forms, shows them in the tables and in
the derived preview, and renders the stale-consent reconsent form. Every admin
UI POST form, including the new/updated onboarding forms, includes the
per-session `csrf_token`; the global `require_admin_csrf` dependency remains
unchanged and GET preview requests are safe.

## Boundaries and non-goals

Out of scope and unchanged in this S4.3 slice (the later S3.3 direct admission
change is described above): S3.3, B2/retrieval, chat, voice, enforcement, RBAC,
multi-tenancy, events/media onboarding, new tables, migrations, dependencies,
`.env`, `recursos/`, Docker, commits and pushes. No global embeddings provider,
configuration or infrastructure was changed; no conversation/retrieval path
consumes the new onboarding fields in S4.3; no participant role was assigned
automatically; no automatic promotion, classification scoring or embedding
backfill behavior was added.

## Verification

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= MEMO_CHAT_SESSION_SECRET= \
  MEMO_ENVIRONMENT=development PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest \
  tests/test_onboarding_s4_3.py \
  tests/test_onboarding_api.py \
  tests/test_admin_onboarding_ui.py \
  tests/test_onboarding_validation_parity.py \
  tests/test_onboarding_repository.py \
  tests/test_instance_identity.py -q
```

## Checklist

- [x] Draft accepts nullable relationship/fact sensitivity and explicit memory status decision with legacy defaults.
- [x] Legacy payloads load; changed/new payloads invalidate consent and require reconsent.
- [x] Read-only derived preview (API and UI) without score, including binding and embedding outcome.
- [x] Materialization preserves status, provenance and sensitivity; skips embeddings for pending/restricted memories.
- [x] Embedding policy allows only the confirmed non-external deterministic implementation; every `openai_compatible` URL, unknown/ambiguous/disabled provider is persisted without embedding and without blocking activation.
- [x] Participant `role=None` is documented without assigning roles or changing B2; later S3.3 direct retrieval admits these participants while B2 role-explicit hops still deny them.
- [x] Activation transactionally binds an unbound instance identity and rejects existing/incompatible/race losers with rollback.
- [x] Admin UI forms and CSRF coverage extended; documentation and focused tests added.
