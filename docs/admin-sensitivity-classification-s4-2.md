# S4.2 — authenticated sensitivity administration and knowledge review

S4.2 adds the authenticated admin surface needed to classify the four nullable
sensitivity entities (`relationship`, `fact`, `event`, `media`), preview a
batch classification change without writing it, and explicitly review
`candidate` memories through their own status transition. It reuses the
existing S1/S2/S4.1 update schemas and repository primitives and leaves
conversation, retrieval, enforcement and onboarding behavior unchanged.

## Quick path

1. Call the individual admin JSON endpoints with the bearer password:
   `PATCH /api/v1/admin/{relationships|facts|events|media}/{id}/sensitivity`
   with `{"sensitivity_level": "low"|"medium"|"high"|null}`.
2. Read the derived pending queue:
   `GET /api/v1/admin/sensitivity/pending?kind=fact&limit=50&offset=0`.
3. Preview a batch with `POST /api/v1/admin/sensitivity/evaluate`; nothing is
   written and batch application is intentionally postponed.
4. Review a candidate memory with
   `PATCH /api/v1/admin/memories/{id}/status` and `{"status": "consolidated"}`
   (also `recurring` or `archived`).
5. Open `/admin/sensitivity` in the admin UI for counters, kind/state filters,
   deterministic pagination, inline forms, the read-only batch preview and the
   independent memory candidate review controls.

## Behavior summary

| Surface | Decision |
|---|---|
| Individual sensitivity PATCH | Reuses `RelationshipSensitivityUpdate`, `FactSensitivityUpdate`, `EventSensitivityUpdate`, `MediaSensitivityUpdate` and each repository's `set_sensitivity_level`. |
| Omitted vs explicit null | Omitted `sensitivity_level` is a `422` validation error; explicit `null` is the revoke to `NULL` (unclassified); `low`/`medium`/`high` set that exact level. |
| Extra/invalid fields | Rejected with `422` by the existing strict schemas (`extra="forbid"`). |
| Unknown id | Returns `404` for every individual PATCH, the memory status PATCH and batch evaluation ids. |
| Pending queue | Only nullable-sensitivity entities: `relationship`, `fact`, `event`, `media` with `sensitivity_level IS NULL`. Memory has a non-nullable contract and is never included. |
| Pending response | `items`, canonical `kind`, `limit`, `offset`, filtered `total`, and per-kind `totals` (`relationship`, `fact`, `event`, `media`, `total`). Ordering is deterministic by `(created_at, kind, id)` when kinds are combined (`(created_at, id)` per kind). |
| Batch evaluation | Strict read-only preview for explicit `kind`/`ids`/`sensitivity_level` (or an explicit `items` list). Returns current/proposed/would-change with `applied: false`; it never calls a writer or commit. |
| Batch application | Not implemented in this slice. No batch writer endpoint, schema or service method exists; bulk application is postponed to a separate approved slice. |
| Memory status review | Minimal primitive `MemoryRepository.set_memory_status(id, status)` plus strict required `MemoryStatusUpdate.status`. Explicit human transition only; preserves sensitivity and all other attributes; no auto-promotion. |
| Media/event coverage | Events and media are first-class pending/classification kinds; no event CRUD page was added. |

## Admin JSON API

All routes sit under the existing authenticated admin router
(`require_admin_api`; bearer password when `MEMO_ADMIN_PASSWORD` is set):

| Method and path | Body / query | Result |
|---|---|---|
| `PATCH /api/v1/admin/relationships/{id}/sensitivity` | `RelationshipSensitivityUpdate` | Updated relationship read model. |
| `PATCH /api/v1/admin/facts/{id}/sensitivity` | `FactSensitivityUpdate` | Updated fact read model. |
| `PATCH /api/v1/admin/events/{id}/sensitivity` | `EventSensitivityUpdate` | Updated event read model. |
| `PATCH /api/v1/admin/media/{id}/sensitivity` | `MediaSensitivityUpdate` | Updated media read model. |
| `PATCH /api/v1/admin/memories/{id}/status` | `{"status": "consolidated"\|"recurring"\|"archived"\|"candidate"}` | Updated memory read model; sensitivity untouched. |
| `GET /api/v1/admin/sensitivity/pending` | `kind` (singular or plural, optional), `limit` (1–200), `offset` (>=0) | `PendingSensitivityList` with deterministic items, filtered total and per-kind totals. Invalid kinds are `422`. |
| `POST /api/v1/admin/sensitivity/evaluate` | Flat `{kind, ids, sensitivity_level}` or `{items: [{kind, id, sensitivity_level}]}` | Read-only preview with `applied: false`. `sensitivity_level` is required but nullable; omitted is `422`, explicit null previews revocation. |

Classification-only guarantee: the individual PATCH routes call the existing
`set_sensitivity_level` methods and change only `sensitivity_level` (plus the
model's existing `updated_at` behavior). Trust status, lifecycle, provenance,
people links, notes and epistemic state are not modified. Memory status review
changes only `memory_status`.

## Admin UI

`/admin/sensitivity` extends the existing server-rendered panel and navigation:

- **Counters**: pending null-sensitivity totals per kind, total pending, and
  candidate memory count.
- **Filters and pagination**: filter by `kind` and classification `state`
  (`pending` / `classified`), with deterministic `limit`/`offset` links.
- **Inline individual forms**: one form per row for relationships, facts,
  events and media with Spanish labels `Baja`, `Media`, `Alta` and
  `Sin clasificar (revocar)`. Submitting the explicit unclassified option
  revokes to `NULL`; a missing field is rejected rather than treated as revoke.
  Classified rows remain visible (for example with the classified filter) so
  revocation is an actual UI action.
- **Batch preview**: explicit kind, comma/newline separated ids and proposed
  sensitivity; renders the preview table and never writes.
- **Memory candidate review**: separate section for `candidate` memories with a
  status-only form (`recurring`, `consolidated`, `archived`). Sensitivity is
  shown read-only and is not part of the form, so status review and
  classification are not blended. The candidate list shows its total and
  prev/next pagination links reusing the page `limit`/`offset` query params
  while preserving the current `kind`/`state` filter. No automatic promotion
  occurs.
- **Dashboard**: shows the pending sensitivity count with a link to
  `/admin/sensitivity`.

The UI uses the same repository/service/schema paths as the JSON API and the
existing authentication (`require_admin_ui`). Admin UI unsafe requests,
including `POST /admin/logout`, also require the per-session CSRF token that
`_ctx` injects into every admin POST form; `/admin/login` is exempt because it
runs before the session cookie the token is bound to, and the bearer JSON API
is unchanged. When `MEMO_ADMIN_PASSWORD` is unset, admin UI auth and CSRF stay
fail-open.

## Boundaries and non-goals

In scope: S4.2 admin API/UI classification, pending derived queries,
read-only batch evaluation preview, and explicit memory status review.

Out of scope and unchanged: S4.3, S3.3, onboarding, chat, voice,
`ConversationService`, B2/retrieval, enforcement, RBAC, new identities,
migrations, dependencies, backfill, `.env`, `recursos/`, Docker, automatic
memory promotion, Memory sensitivity contract changes, materialization,
claims, and bulk sensitivity application.

## Verification

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= MEMO_CHAT_SESSION_SECRET= \
  MEMO_ENVIRONMENT=development PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest tests/test_admin_sensitivity_s4_2.py -q
```

Focused admin auth/API/UI, S4.1, relational B0/B1/B2/S1/S2/S3 tests and Ruff
on touched files are run separately.

## Checklist

- [x] Individual authenticated PATCH routes reuse S1/S2/S4.1 schemas and `set_sensitivity_level`.
- [x] `404` missing ids, `422` omitted/invalid/extra and explicit `null` revoke.
- [x] Pending queries include only nullable entities with deterministic pagination and totals.
- [x] Batch evaluation previews explicit ids/kind/sensitivity with no writes; bulk apply postponed and documented.
- [x] Explicit memory status primitive/schema preserves sensitivity and never auto-promotes.
- [x] `/admin/sensitivity` UI, navigation, counters, filters, pagination, inline forms, batch preview, memory review and dashboard count/link.
- [x] Tests cover auth, API, UI, memory isolation and no chat writes.
- [x] Admin UI POST forms carry the per-session CSRF token; logout requires it and login remains exempt and documented.
- [x] No models, migrations, S1/S2/S4.1 contracts, chat, onboarding, retrieval or enforcement changed.

## Next step

Bulk sensitivity application and any conversational enforcement remain
separate, explicitly approved changes.
