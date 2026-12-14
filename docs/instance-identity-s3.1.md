# S3.1 — persistent instance identity and authorized profile readiness

S3.1 makes each Memo database represent exactly one assisted person. A
database-local `InstanceIdentity` binds the instance to that person once, a
strict resolver classifies whether the instance has one authorized active
profile, and public chat/voice boundaries fail closed with HTTP 503 unless the
instance is ready. This slice does not implement S3.2 or production
`AuthorizedScope`.

## Quick path

1. Run migrations so `instance_identity` exists.
2. Create the assisted `Person` and its conversational profile.
3. As an authenticated admin, bind the instance once through
   `POST /api/v1/admin/identity` or the `/admin/identity/bind` page.
4. Activate exactly that person's profile; the admin identity page should show
   `ready`.
5. Public chat and voice now run; any other readiness state returns `503`.

## Approved operational decision

| Topic | Decision |
|---|---|
| Deployment model | Subscription service hosted on infrastructure managed by us. |
| Unit of isolation | One Memo instance per assisted person: database, media, secrets and sessions are independent. |
| AI providers | Potentially shared across instances, with request isolation. |
| Tenancy model | No row-level multi-tenancy and no complex RBAC. |
| Binding stability | An instance cannot accidentally change its assisted person. |
| Profile invariant | Exactly one conversational profile is active globally, and it must belong to the bound person. |

## Persistent identity contract

`instance_identity` is a singleton table stored in the instance database:

| Column | Contract |
|---|---|
| `singleton_key` | Primary key fixed to `1`; `CheckConstraint("singleton_key = 1")` makes the single-row invariant effective on SQLite and PostgreSQL. |
| `instance_id` | Persistent, unique UUID generated once at bind time. |
| `subject_person_id` | Non-null foreign key to `persons.id`. |
| `created_at` | UTC creation timestamp. |

The row stores **no secrets, credentials or connection URLs**. It is immutable:
there is no update/rebind path, the repository only inserts once, and ORM
update/delete events reject mutation. Race losers get
`InstanceAlreadyBoundError`; the insert runs inside a savepoint so the database
`IntegrityError` is contained and the winning row is never overwritten.

Migration `d4a1b2c3e4f5` follows S2 revision `c3f8a1d2e5b6`, creates only this
table (with check, unique, primary-key and foreign-key constraints), and drops
it on downgrade. There is no backfill, no explicit index and no S1/S2 change.

## Initial binding

Binding is admin-only, authenticated through the existing admin mechanisms:

| Surface | Route | Behavior |
|---|---|---|
| Admin API read | `GET /api/v1/admin/identity` | Returns readiness `state`, and when bound `instance_id`, `subject_person_id` and `created_at`. Unbound state returns `200` with null fields. |
| Admin API bind | `POST /api/v1/admin/identity` | Body `{"subject_person_id": "<uuid>"}`. Validates the person exists (`404` otherwise), creates once, returns `201`; an existing binding returns `409`. |
| Admin UI status | `GET /admin/identity` | Shows state, binding data and corrective guidance in Spanish. |
| Admin UI bind | `GET /admin/identity/bind` | Lists people and displays the explicit irreversible-binding warning. |
| Admin UI bind action | `POST /admin/identity/bind` | Requires the confirmation checkbox, validates the person and returns a clear error if already bound. |

There is no bind surface on chat, voice or public endpoints. The confirmation
checkbox and warning are aligned with the permanent server-side create-once
behavior; an existing binding is never updated.

## Strict resolver states

The resolver is read-only and never repairs data:

| State | Condition |
|---|---|
| `unbound` | No singleton identity row exists. |
| `identity_corrupt` | An identity row exists but is malformed or its subject person no longer exists. |
| `profile_missing` | The bound subject has no conversational profile and no active profile exists. |
| `profile_inactive` | The bound subject has a profile, but it is inactive and no active profile exists. |
| `profile_conflict` | More than one profile is active globally, or the single active profile belongs to another person. |
| `ready` | Exactly one active profile exists globally and belongs to the bound subject. |

The repository adds only `ConversationProfileRepository.list_active()` to read
all active rows without collapsing duplicates. Existing `activate()` and
`get_active()` behavior is unchanged.

## Chat cookie v2 and key rotation

The public `memo_chat_session` cookie moves to v2:

```text
<key-id>.<instance-uuid>.<session-uuid>.<hmac-hex>
```

- Signature payload uses the domain separator
  `memo-chat-session|v2|<key-id>|<instance-uuid>|<session-uuid>`.
- The `instance-uuid` must equal the current instance's `instance_id`.
- Legacy three-part v1 cookies, malformed values, invalid UUIDs, key ids that
  are unknown or retired, invalid signatures and cookies for another instance
  are rejected.
- Previous configured keys validate only v2 cookies; removing a previous key
  invalidates its cookies.
- Public cookies never use `MEMO_ADMIN_PASSWORD`.
- Rotating `MEMO_CHAT_SESSION_KEY_ID` / `MEMO_CHAT_SESSION_SECRET` keeps
  unexpired previous-key v2 cookies working until those keys are removed.
- Development-only fallback: when the environment is `development` and there is
  no identity row, the request is allowed and the cookie uses the fixed nil-UUID
  sentinel as its instance component. This preserves local/B0 flows without
  reusing legacy cookies. Production/non-development unbound requests fail
  closed, and an existing identity that is not ready fails closed in every
  environment.

## Active HTTP guards

| Boundary | Status |
|---|---|
| `POST /api/v1/chat` | Guard resolves readiness before `ConversationService`; non-ready returns `503` with a safe generic detail. |
| `POST /api/v1/chat/voice` | Guard resolves readiness before audio processing, STT/TTS and persistence; non-ready returns `503`. |
| `GET /chat` and `POST /chat` | Guard resolves readiness before loading history or calling `ConversationService`; non-ready returns a Spanish `503` page. |
| `POST /chat/reset` | Not blocked; still deletes only the conversation pointer cookie. |
| Admin, onboarding and health | Not blocked by the chat guard. |

When the guard passes, the cookie is minted/read with the resolved instance id.
No conversation row, message, STT call or TTS call occurs on a blocked request.

## Explicitly out of scope and pending

- **S3.2 / production `AuthorizedScope` is not implemented.** No productive
  authorization scope, retrieval gating or sensitivity policy change is wired.
- **`ConversationService` is unchanged** and still reads the active profile
  through its existing path; it does not yet consume the S3.1 resolution or an
  `AuthorizedScope`.
- No conversational/policy sensitivity integration, classification admin UI,
  RBAC, row-level multi-tenancy, event sensitivity, real database deployment,
  `.env`, `recursos/`, Docker or commits were added by this slice.
- The database still enforces singleton identity, not a global single-active
  profile constraint; S3.1 detects multiple active profiles at resolution time.
- The resolver cannot distinguish a cloned database that intentionally copied
  the same `instance_id`; clone/copy procedures must treat the identity row and
  signing secrets as instance-bound operational data.
- Development fallback is intentionally limited to `MEMO_ENVIRONMENT=development`
  with no identity row and is not a production path.

## Checklist

- [ ] `tests/test_instance_identity.py` passes.
- [ ] `tests/test_instance_identity_migration.py` passes on isolated SQLite
      and offline PostgreSQL SQL.
- [ ] `tests/test_chat_session_security.py` shows v2 instance binding, rotation
      and v1 rejection.
- [ ] Public chat/voice return `503` when identity exists and is not ready, or
      when production is unbound.
- [ ] Admin identity API/UI remain protected by existing admin auth.

## Next step

Implement S3.2 `AuthorizedScope` in a separate change, consuming this strict
resolver at the conversation/retrieval boundary without weakening the S3.1
fail-closed checks.
