# memo

Conversational companion with personal memory for older adults. Modular monolith
backend (Python / FastAPI / PostgreSQL), aligned with the project dossier.

## Quick path

1. Create the environment and install dependencies:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   ```

2. Configure the environment:

   ```bash
   cp .env.example .env
   ```

3. Run the API:

   ```bash
   uvicorn app.main:app --reload
   ```

4. Verify: open <http://localhost:8000/api/v1/health> or run the tests:

   ```bash
   pytest
   ```

## Layout

| Path | Purpose |
|------|---------|
| `app/main.py` | FastAPI entrypoint, router wiring |
| `app/core/` | Settings loaded from `MEMO_*` env vars |
| `app/api/` | HTTP layer: v1 router, health/admin/chat endpoints, dependencies |
| `app/web/` | Server-rendered UI: the public large-text chat page (`/chat`) and the admin UI (`/admin`), HTML templates + form handlers over the same services/repositories |
| `app/db/` | SQLAlchemy `Base`, async engine/session, migration target |
| `app/domain/` | Domain layer: enums for the Phase 1 status/type vocabulary |
| `app/models/` | SQLAlchemy ORM models for the Phase 1 tables |
| `app/services/` | Business logic: the conversation/query pipeline orchestrator |
| `app/importers/` | Explicit, opt-in importer entry points for demo data; never loaded at application startup |
| `app/claims/` | Claim ingestion seam: conservative deterministic extractor, grouper and contradiction detector, plus the provider registry |
| `app/repositories/` | Async data access for sources, persons, relationships, facts, memories, conversations, knowledge gaps, claims |
| `app/schemas/` | Pydantic request/response schemas for the admin and chat APIs |
| `app/retrieval/` | Query pipeline: intent router, entity resolver, structured retriever, semantic retriever, context builder |
| `app/policies/` | Trust-model rules enforced in code (no invention, no fact promotion, ambiguity handling, sensitive-memory filtering) |
| `app/embeddings/` | Replaceable embedder seam: deterministic placeholder sized to the schema's `vector(1536)` dimension, provider registry behind `MEMO_EMBEDDER`, and an OpenAI-compatible real embedder with dimension validation and fail-closed fallback |
| `app/llm/` | Replaceable responder interface, deterministic text responder, prompt builder and OpenAI-compatible real-LLM responder with fail-closed fallback |
| `app/voice/` | Replaceable optional STT/TTS seams: `SpeechToText` / `TextToSpeech` protocols, an OpenAI-compatible implementation for `/audio/transcriptions` and `/audio/speech`, a provider registry that resolves to `None` when unconfigured, and `VoiceService` running optional STT -> the conversation pipeline -> optional TTS |
| `migrations/` | Alembic setup, Phase 1 schema and follow-up revisions |

## Database

The app targets PostgreSQL and is prepared for pgvector usage (`pgvector`
is already a dependency). The default URL expects a local `memo` database:

```bash
createdb memo
alembic upgrade head
```

The initial migration enables the `vector` extension on the target database;
the server must have the `postgresql-vector` extension package installed.
`memory.embedding` and `media.embedding` are declared as `vector(1536)` and are
left unused until semantic retrieval is implemented.

The health endpoint and tests do not require a running database; connections
are created lazily when the first DB-backed endpoint is exercised. Tests use an
in-memory SQLite database (via `aiosqlite`) and a deterministic fictional
universe in `tests/fixtures/universe.py` (Carmen, Antonio, María, Javi,
Paco/Francisco, and two people sharing the alias "Paco" for ambiguity testing).

### Local PostgreSQL with pgvector (Docker Compose)

The recommended local setup is a Compose service that runs PostgreSQL with
pgvector pre-installed and provisions the two databases that match the app
defaults: `memo` (dev) and `memo_test` (postgres test profile).

Quick path:

1. `make db-up` — start the server (first start provisions `memo` + `memo_test`)
2. `make migrate` — apply Alembic migrations to `memo`
3. `make test-postgres` — run the whole suite, including the `postgres` smoke tests, against `memo_test`
4. `make db-down` — stop the server; data survives in a named volume

| Command | What it does |
|---------|--------------|
| `make db-up` | Start the PostgreSQL + pgvector container |
| `make db-down` | Stop the container; the data volume is kept |
| `make db-logs` | Tail the postgres container logs |
| `make db-shell` | Open a `psql` shell against `memo` |
| `make db-reset` | DESTRUCTIVE — drops all compose volumes (`memo` + `memo_test` and the Caddy local CA) and restarts postgres fresh |
| `make migrate` | Run `alembic upgrade head` against `memo` |
| `make test` | Default suite on in-memory SQLite (no database required) |
| `make test-postgres` | Full suite including the `postgres` smoke tests against `memo_test` |

`make db-reset` also clears Caddy's named volumes, including its local CA, so
re-export and re-import the root certificate after a reset.

The compose service uses the image `pgvector/pgvector:pg16`. `make db-up`
supplies a local-only default password (`memo`) and binds PostgreSQL to
`127.0.0.1` only, so it stays reachable from the host but not from other
interfaces. Override the values with `POSTGRES_USER`, `POSTGRES_PASSWORD`,
`POSTGRES_DB`, and `POSTGRES_PORT`, for example in `.env`. Plain
`docker compose` requires `POSTGRES_PASSWORD` explicitly and fails closed when
it is unset. The credentials must match what the app connects with, so when you
override them also update `MEMO_DATABASE_URL` and the `make test-postgres`
connection string.

> DANGER: the postgres test profile is destructive by design. It drops and
> recreates the schema in `memo_test` on every run and truncates all tables
> between tests. Never point `MEMO_TEST_DATABASE_URL` at your main dev database
> (`memo`) or at any database you care about — it will be wiped.

### PostgreSQL-backed test run

The whole suite can run against a real PostgreSQL server by pointing
`MEMO_TEST_DATABASE_URL` at it; the in-memory SQLite default stays untouched
when the variable is unset. The conftest creates the schema once, truncates all
tables between tests, and the `postgres`-marked smoke tests in
`tests/test_postgres_profile.py` run only under this profile.

The Compose setup creates `memo_test` for you; just run `make db-up` and then
`make test-postgres`. For a manual server, create the database and extension
yourself before running the profile:

```bash
createdb memo_test
psql -d memo_test -c 'CREATE EXTENSION IF NOT EXISTS vector'
MEMO_TEST_DATABASE_URL=postgresql+psycopg://memo:memo@localhost:5432/memo_test pytest
```

The `vector` extension must exist in `memo_test` before the profile runs: the
test conftest creates the schema with SQLAlchemy directly, which does not
enable extensions.

### Continuous integration

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main`,
and can also be started manually. It pins Python 3.12 (matching `Dockerfile`)
and uses the same `pgvector/pgvector:pg16` image as Compose. The workflow has
three independent jobs:

| Job | What it validates |
|-----|-------------------|
| `sqlite` | The full suite on in-memory SQLite (`python -m pytest`) |
| `postgres` | The full suite against PostgreSQL 16 with pgvector (`MEMO_TEST_DATABASE_URL`, including the `postgres` smoke tests) |
| `migrations` | `alembic upgrade head` against a fresh PostgreSQL service, then confirms the head revision is current |

To reproduce the database jobs locally, start the Compose service and run
`make test-postgres`; run `make migrate` to exercise the migration command.
The workflow uses only ephemeral, CI-local database credentials and does not
require repository secrets.

### Responder selection

The chat endpoint receives its responder from `app/llm/provider.py`, wired
through `app/api/deps.py` from the `MEMO_RESPONDER` setting. Two responders
are registered today:

- `deterministic` (default) — the conservative Spanish text responder. No
  network, no configuration.
- `openai_compatible` — a real LLM responder that calls any OpenAI-compatible
  `/chat/completions` endpoint.

A responder may expose a `from_settings` classmethod to receive its
configuration; the provider calls it with the loaded settings.

### Real LLM responder

Setting `MEMO_RESPONDER=openai_compatible` switches the chat pipeline to the
LLM-backed responder without touching routing, retrieval, or policies.

| Setting | Default | Purpose |
|---------|---------|---------|
| `MEMO_RESPONDER` | `deterministic` | `deterministic` or `openai_compatible` |
| `MEMO_EMBEDDER` | `deterministic` | Embedder used for semantic memory retrieval: `deterministic` or `openai_compatible` |
| `MEMO_EMBEDDER_BASE_URL` | *(empty)* | Base URL of the OpenAI-compatible embeddings server (e.g. `https://api.openai.com/v1`, `http://localhost:11434/v1`). Required when `openai_compatible` is selected. |
| `MEMO_EMBEDDER_API_KEY` | *(unset)* | Bearer token sent as `Authorization`. Leave unset for local backends that do not need one (Ollama, LM Studio). |
| `MEMO_EMBEDDER_MODEL` | `text-embedding-3-small` | Model name sent in the request body. Its output must match the schema dimension (1536). |
| `MEMO_EMBEDDER_TIMEOUT_SECONDS` | `30.0` | HTTP timeout for the embeddings call. |
| `MEMO_LLM_BASE_URL` | *(empty)* | Base URL of the OpenAI-compatible server (e.g. `https://api.openai.com/v1`, `http://localhost:11434/v1`). Required when `openai_compatible` is selected. |
| `MEMO_LLM_API_KEY` | *(unset)* | Bearer token sent as `Authorization`. Leave unset for local backends that do not need one (Ollama, LM Studio). |
| `MEMO_LLM_MODEL` | `gpt-4o-mini` | Model name sent in the request body. |
| `MEMO_LLM_TIMEOUT_SECONDS` | `30.0` | HTTP timeout for the chat completion call. |

How it stays within the trust model:

- The model only sees the `AnswerContext`: a flat, epistemically-tagged prompt
  built by `app/llm/prompt_builder.py`. No database handle, repository, or
  tool is ever exposed, so the model cannot query storage directly.
- Retrieval, policy decisions and ambiguity resolution stay in code upstream;
  the prompt only repeats them as instructions.
- The model must answer with a JSON object `{"answer": ..., "sources": [...]}`.
  The request uses Ollama/OpenAI structured outputs (`response_format` with a
  JSON schema) whose source enums are built from the current context, so an
  invalid UUID or an id outside the allowed set cannot be generated. When the
  context has no stored data, the schema caps `sources` at zero items. This
  request shape requires a server with JSON-schema `response_format` support;
  Ollama 0.40 was verified locally. An unsupported server fails closed like any
  other provider error.
- The responder still validates every returned id against the allowed set and
  derives the `usage_type` from the context item itself (subject, candidate,
  epistemic kind, event status), never from the model. It also requires the
  content the intent answers from (fact, event or memory) to be cited, keeps
  memory answers within the stored wording, rejects ambiguity answers that do
  not ask which candidate is meant, and rejects no-data memory claims.
- Fail closed: on any invalid output or provider/network problem the turn falls
  back to the deterministic responder. Fallback logs contain only a stable
  category (`invalid_json_or_schema`, `unallowed_source`,
  `unsupported_personal_content`, `positive_topic_or_repetition`,
  `timeout_or_transport`, `other_internal`), never prompts, model text, ids or
  credentials. A model mistake can degrade a turn but can never inject an
  invented source into `response_sources`.

The test suite exercises the provider through `httpx.MockTransport` and never
makes real network calls.

### Optional low-confidence interpreter

An optional routing interpreter can suggest a route when the deterministic
router and the carry-over rules leave a conversational turn as
`general_chat`/`unknown`. It is disabled by default and only runs when
explicitly enabled. It reuses the existing OpenAI-compatible endpoint and key
unless interpreter-specific values are configured.

| Setting | Default | Purpose |
|---------|---------|---------|
| `MEMO_INTERPRETER` | *(empty)* | `openai_compatible`, or unset/`none` to disable |
| `MEMO_INTERPRETER_BASE_URL` | *(empty)* | Falls back to `MEMO_LLM_BASE_URL` |
| `MEMO_INTERPRETER_API_KEY` | *(unset)* | Falls back to `MEMO_LLM_API_KEY` |
| `MEMO_INTERPRETER_MODEL` | *(empty)* | Falls back to `MEMO_LLM_MODEL` |
| `MEMO_INTERPRETER_TIMEOUT_SECONDS` | `10.0` | HTTP timeout for the interpreter call |
| `MEMO_INTERPRETER_HISTORY_TURNS` | `4` | Maximum prior turns sent as context |
| `MEMO_INTERPRETER_MAX_HISTORY_CHARS` | `1200` | Maximum total history characters |
| `MEMO_INTERPRETER_MAX_INPUT_CHARS` | `400` | Oversized messages skip the interpreter |

How it stays within the trust model:

- It is called at most once per turn, only after deterministic routing and
  carry-over fail to resolve the turn, and never for an explicitly requested
  sensitive topic, a resolved carry-over, an empty message, or oversized text.
- Recent history is current-conversation-only, bounded, re-filtered against the
  active sensitive-topic policy, and delimited as untrusted JSON. It never
  includes ids, response sources, embeddings, audio, or internal records.
- The response is validated with a strict Pydantic schema (`extra="forbid"`) and
  may only propose an intent, a person term, a `FactTopic`, and a bounded
  follow-up topic. Answers, source ids, person ids, confidence scores, and
  arbitrary fields are rejected.
- The suggested name is resolved through the existing `EntityResolver`. An
  unknown name is discarded without creating a knowledge gap or a source; an
  ambiguous name surfaces the existing candidate question and is never picked
  by the model.
- Any HTTP, timeout, schema, or verification failure cleanly falls back to the
  existing deterministic behavior. The network call happens before the turn's
  write transaction, and no interpreter text is logged.

The test suite mocks the interpreter endpoint through `httpx.MockTransport` and
never makes real network calls.

### Conversational continuity and responder context

Every chat and voice turn runs the same `ConversationService`. In addition to
the verified `AnswerContext`, the responder receives:

- the current user message;
- a bounded recent-conversation snapshot for the *current conversation only*;
- the active profile's `preferred_name`, `conversational_style`, and
  `positive_topics` as style guidance. Positive topics are optional bounded
  suggestions: at most one per conversation, only on a spontaneous turn with
  no topic of its own, and never after the person ignores, rejects, or changes
  topic. They never become facts, memories, projects, or sources, and the
  current message always wins.

The conversation snapshot is deliberately separate from the fact, memory,
event, media and source sections. It carries only `role` and `text`, is
re-filtered against the active sensitive-topic policy, and is serialized as
escaped untrusted JSON. A prior turn can therefore never become a fact or a
citable `response_sources` entry, and a prompt-injection attempt cannot spoof
the `<untrusted_...>` delimiter tags. The OpenAI-compatible responder still
validates every returned source id against the context's allowed set.

The deterministic responder now answers affirmations and first-person comments
with short, natural Spanish copy (`Vale.`, `Entiendo.`, `Gracias por
contármelo.`, `Te escucho.`, `Hasta luego.`). It only uses the generic
"Estoy aquí para conversar…" opener on a first conversational turn; with
history it continues without greeting or restarting. These replies never
mention storage, databases, or other system internals and never invent data.

Continuity rules are deterministic and intentionally narrow:

- Elliptical fact follow-ups ("¿Y de comer?", "¿Y dónde vivió?") carry the
  previous resolved `fact_query` subject.
- Possessive follow-ups ("Háblame sobre su infancia") carry the previous
  resolved person from a `person_query` or `fact_query`.
- Pronoun follow-ups ("¿Y ella?", "¿Qué sabes de él?", "Háblame de ese") carry
  the previous resolved person only when the immediately preceding assistant
  turn resolved one.
- A new conversation, an unrelated turn, an unresolved/ambiguous turn, or an
  explicit new subject resets the carried context. Ambiguity is never silently
  collapsed and a pronoun after candidates never picks one.

Bounds and call behavior (constants in `app/domain/conversation_context.py`):

| Bound | Value |
|-------|-------|
| Recent turns sent to a responder | at most `8` |
| Total responder history characters | at most `2000` |
| Interpreter history turns | `4` by default (`MEMO_INTERPRETER_HISTORY_TURNS`) |
| Total interpreter history characters | `1200` by default (`MEMO_INTERPRETER_MAX_HISTORY_CHARS`) |
| Interpreter input characters | `400` by default (`MEMO_INTERPRETER_MAX_INPUT_CHARS`) |

Call count per turn: the deterministic and OpenAI-compatible responders make at
most one responder call; provider calls are `0` for the deterministic responder
and `1` chat-completion call for the OpenAI-compatible responder. When the
optional interpreter is enabled and the deterministic route is unresolved, it
adds at most one more completion call (maximum `2` provider calls in a turn).
Resolved routes, pending ambiguity, explicit sensitive-topic requests, empty
messages, oversized messages, and resolved carry-overs skip the interpreter.
Tests use fake/mocked providers only and make no real network calls.

The history bounds are character-based, so token and monetary cost depend on
the configured provider and model. As a rough planning bound, `2000` characters
are approximately `500` tokens and `1200` interpreter-history characters are
approximately `300` tokens, before the fixed system prompt; no pricing is
asserted here because provider prices change.

Remaining limitations for this slice: continuity only follows the immediately
previous resolved turn and does not attempt semantic reference resolution; a
pronoun refers to the last resolved person, not necessarily the entity a human
would infer; a generic conversational turn clears pending ambiguity; history is
read from stored messages rather than a separate window table; and there is no
cross-conversation memory.

### Real embeddings provider

Setting `MEMO_EMBEDDER=openai_compatible` switches the semantic memory
retrieval path to an OpenAI-compatible `/embeddings` endpoint, wired the same
way as the responder (`app/embeddings/provider.py`, `MEMO_EMBEDDER` settings
table above). Fail closed:

- The provider validates the returned vector against the schema dimension
  (`vector(1536)`). A wrong-dimension response is rejected.
- On any invalid output or provider/network problem (HTTP error, timeout,
  connection failure) the call falls back to the deterministic embedder, so an
  endpoint mistake can degrade one embedding but can never inject a
  wrong-dimension vector into a pgvector column or crash retrieval.

The test suite exercises the provider through `httpx.MockTransport` and never
makes real network calls.

### Optional voice layer (STT/TTS)

Speech in and out is an optional, replaceable layer over the same text
pipeline. `POST /api/v1/chat/voice` accepts multipart `audio` and/or `text`
and runs: optional speech-to-text (when audio and an STT provider are
configured) -> the exact `ConversationService` behind `POST /chat` -> optional
text-to-speech (when a TTS provider is configured). The JSON response carries
the recognized `transcript`, the explicit `text`, the `answer`, the response
`sources`/`ambiguity`/`gap` fields and, when synthesized, the audio as base64
in `audio` (`audio_content_type` is `audio/mpeg`).

The public `/chat` page is the voice-first pilot surface. Manual single-turn
mode works with one **Hablar** tap: speak, and the browser stops recording after
a sustained pause, then sends the recording to the same-origin endpoint, shows
the transcript with the spoken answer and offers **Repetir**. A visible
**Detener** button stops immediately.

The page also exposes an explicit **Empezar conversación** hands-free session.
Only that direct user action starts the loop; neither a finished response, a
reload nor detected silence can enter it. While the session is active the
browser listens for one bounded turn, detects speech plus sustained local
silence, uploads that single blob, transcribes/responds/synthesizes, releases
the microphone while Memo speaks, and resumes listening only after playback
ends plus a short safe delay. **Pausar conversación** is always available during
an active session. Text entry remains available as a clearly secondary fallback
under a disclosure, and manual **Hablar** remains the fallback for browsers or
situations where a session cannot continue.

There is no wake word, no server-side VAD and no streaming: the silence detector
runs locally in the browser with a Web Audio `AnalyserNode`. On first use the
page asks for explicit consent before sending audio to the cloud STT/TTS
providers, and raw audio is never persisted: it lives in the browser only long
enough to upload it and the backend passes the bytes straight to the provider.

Audio uploads are bounded and validated at the application boundary. Accepted
media types are audio/webm, audio/ogg, audio/mp4, audio/mpeg, audio/wav,
audio/x-wav, audio/x-m4a and audio/mpga; MediaRecorder parameters such as
`audio/webm;codecs=opus` are normalized before validation and provider mapping.
Uploads over `MEMO_VOICE_MAX_AUDIO_BYTES` are rejected with `413`, unsupported
types with `415`, and empty audio with `400`.

Both features default to **disabled**, so the endpoint degrades to text-only
and no voice provider is required to run or test the companion. The providers
resolve to `None` when unconfigured (see `app/voice/provider.py`). Configure
both `MEMO_STT_*` and `MEMO_TTS_*` for the full spoken round trip; with only
STT the transcript and text answer still work.

| Setting | Default | Purpose |
|---------|---------|---------|
| `MEMO_STT` | *(empty)* | STT provider: `openai_compatible`, or unset to disable |
| `MEMO_STT_BASE_URL` | *(empty)* | Base URL of the OpenAI-compatible server (e.g. `https://api.openai.com/v1`). Required when `openai_compatible` is selected. |
| `MEMO_STT_API_KEY` | *(unset)* | Bearer token sent as `Authorization`. Leave unset for local backends that do not need one. |
| `MEMO_STT_MODEL` | `whisper-1` | Model name sent to `/audio/transcriptions`. |
| `MEMO_STT_LANGUAGE` | `es` | Language hint sent to `/audio/transcriptions`; Spanish is the pilot default. |
| `MEMO_STT_TIMEOUT_SECONDS` | `30.0` | HTTP timeout for the transcription call. |
| `MEMO_TTS` | *(empty)* | TTS provider: `openai_compatible`, or unset to disable |
| `MEMO_TTS_BASE_URL` | *(empty)* | Base URL of the OpenAI-compatible server. Required when `openai_compatible` is selected. |
| `MEMO_TTS_API_KEY` | *(unset)* | Bearer token sent as `Authorization`. Leave unset for local backends that do not need one. |
| `MEMO_TTS_MODEL` | `tts-1` | Model name sent to `/audio/speech`. |
| `MEMO_TTS_VOICE` | `alloy` | Voice name sent to `/audio/speech`. |
| `MEMO_TTS_TIMEOUT_SECONDS` | `30.0` | HTTP timeout for the speech call. |
| `MEMO_VOICE_MAX_AUDIO_BYTES` | `8388608` | Maximum accepted audio upload (8 MiB). |

Fail closed:

- STT (`app/voice/openai_compatible.py`, `/audio/transcriptions`) never invents
  or returns an empty transcript: a malformed/empty provider response raises,
  and `VoiceService` catches provider/network errors and degrades the turn to
  the explicit `text` when one is present. With no usable text the endpoint
  answers `400` instead of feeding silence into the conversation pipeline.
- TTS (`/audio/speech`) never fabricates audio: an empty audio body raises, and
  `VoiceService` catches provider/network errors and returns the text reply
  with no `audio` field. A voice provider failure can therefore never crash or
  block a text answer.

The test suite exercises the providers through `httpx.MockTransport` and the
service/endpoint through injected fakes; no test makes real network calls.

## Admin data-loading API

A minimal admin surface under `/api/v1/admin` creates and lists the Phase 1 core
entities: `sources`, `persons` (with nested aliases), `relationships`, `facts`,
`memories` (with linked people), and `media` (metadata only — no upload, no
image serving). `GET /persons/search?name=...` resolves
persons by name or alias, returning all candidates when a name is ambiguous.
A person's primary photograph (the one the photo hint tier cites) is set or
cleared with `PATCH /persons/{id}/primary-media` (`{"media_id": "<uuid>"}` or
`null` to clear); the media row must exist but needs no `media_people` link.
Trust-model defaults are conservative: new facts default to `pending` and new
memories to `candidate`; relationships default to `verified`.

An existing relationship can be promoted or reclassified in place with
`PATCH /relationships/{id}` and a strict body such as `{"status": "verified"}`.
Unknown ids return `404`, unknown status values return `422`, and unknown body
fields are rejected. The update changes only the status: provenance
(`source_id`), validity dates, relationship type and both endpoints are
preserved, and no duplicate relationship row is created. The protected admin UI
at `/admin/relationships` lists existing relationships and exposes the same
status change as one deliberate action instead of a create form.

Authenticated sensitivity administration (S4.2) reuses the existing strict
`*SensitivityUpdate` schemas and `set_sensitivity_level` primitives:

- `PATCH /relationships/{id}/sensitivity`, `/facts/{id}/sensitivity`,
  `/events/{id}/sensitivity` and `/media/{id}/sensitivity` accept
  `{"sensitivity_level": "low" | "medium" | "high" | null}`; omitted is `422`,
  explicit `null` revokes to unclassified and unknown ids are `404`.
- `GET /sensitivity/pending` lists only nullable entities with
  `sensitivity_level IS NULL` (not memories) with `kind`, `limit`, `offset`,
  deterministic order and per-kind `totals`.
- `POST /sensitivity/evaluate` is a strict read-only batch preview for explicit
  ids/kind/sensitivity; it returns `applied: false` and bulk application is
  postponed.
- `PATCH /memories/{id}/status` is the explicit human review transition for a
  candidate memory; it changes only `memory_status` and preserves sensitivity.
  No automatic promotion occurs.

The `/admin/sensitivity` page exposes inline classification forms (with Spanish
Baja/Media/Alta/Sin clasificar labels and explicit revocation), pending
counters/filters/pagination, the read-only batch preview and the independent
memory candidate review. It uses the same admin auth and per-session CSRF
protection as the rest of the admin surface. See
[`docs/admin-sensitivity-classification-s4-2.md`](docs/admin-sensitivity-classification-s4-2.md).

## Fictional onboarding-demo importer

The onboarding demo JSON (`recursos/Memo_onboarding_demo.zip`) is local demo
input and is not committed. Extract it somewhere outside the repository and run
the explicit importer against the database configured by `MEMO_DATABASE_URL`
(apply migrations first):

```bash
python -m app.importers.onboarding_demo /path/to/memo_familia_ficticia.json
```

The importer never runs at application startup and accepts the JSON path
explicitly. It creates sources, persons and aliases, relationships, facts,
memories and memory-person links through the existing repositories. Symbolic
JSON ids are resolved to deterministic UUIDv5 values, so rerunning the same
document skips rows that already exist instead of duplicating them. It is a
create-only importer: existing rows are reported, not updated. The whole
document is validated before any write, and all rows are committed in one
transaction, so an invalid or failing import leaves no partial data behind.

Trust and provenance behavior:

- The document must set `fictional=true` and `not_real_person=true`; anything
  else is refused.
- JSON `verified` facts and relationships are stored as `probable`. A
  "verification" inside the fiction is not real-world verification.
- Every imported fact note records the fictional-demo provenance and the
  downgrade, and every source stores `memo-onboarding-demo/<symbolic_id>` in
  `external_reference`.
- Year-only birth dates are stored as `NULL` because the schema has no date
  precision column; the report lists the affected persons and their declared
  precision.
- Sections without a safe relational model are skipped explicitly and counted
  in the report: conversational profile (including consent-review items),
  attributed testimonies/versions, unresolved questions, and media
  placeholders without a file path. Other unsupported fields are reported too.

The command prints a JSON report with created/existing counts, downgraded
statuses, dropped dates and skipped sections.

## Minimal admin authentication

Both the JSON admin API and the admin UI share one gate: a single admin
password (`MEMO_ADMIN_PASSWORD`). Outside `development` the password is
required: the process refuses to start when it is empty. In local development
with it unset the surface remains **fail-open** — no credentials are required,
which keeps the local workflow and the default test suite unchanged. Set it and
both surfaces require the same password:

| Surface | How you authenticate |
|---------|----------------------|
| `/api/v1/admin/*` | `Authorization: Bearer <password>` header |
| `/admin` UI | Browser login at `/admin/login`; HMAC-signed session cookie for 12 hours |

How it stays small:

- **One shared password** — no user accounts, no JWT, no database sessions.
- The cookie is an HMAC-SHA256-signed expiry timestamp keyed with the admin
  password (stdlib `hmac`); no new dependencies.
- The bearer token *is* the password, compared in constant time.
- Unsafe admin UI requests (any non-`GET`/`HEAD`/`OPTIONS`/`TRACE` method,
  including `POST /admin/logout`) require a per-session `csrf_token` hidden in
  every admin POST form. It is an HMAC-SHA256 over the signed session cookie
  with a separate domain separator, compared in constant time and bound to that
  exact session cookie. `/admin/login` is exempt because it runs before a
  session cookie exists and only establishes that cookie; the bearer JSON API
  is unchanged and does not use CSRF tokens.
- Auth is enforced through shared dependencies (`app/security.py`) mounted on
  both routers, so the two surfaces can never drift apart.
- Fail-open is limited to `MEMO_ENVIRONMENT=development`; any other
  environment fails at startup without a password.

Quick path:

1. `cp .env.example .env`, set `MEMO_ADMIN_PASSWORD` to a strong value.
2. Browser: open `/admin`, log in, then operate the UI.
3. API: send the password as the bearer token, e.g.
   `curl -H "Authorization: Bearer $MEMO_ADMIN_PASSWORD" http://localhost:8000/api/v1/admin/persons`
4. Log out from the UI button (or `POST /admin/logout`).

Accepted limitations for this slice:

- Cookies are HTTP-only and SameSite=Lax but not `Secure` (so the login works
  over plain `http` locally); use TLS in any real deployment.
- CSRF tokens protect unsafe admin UI requests when cookie auth is enabled.
  `/admin/login` stays exempt by design because it precedes the session cookie,
  and the bearer API does not use CSRF tokens. The surface is still a single
  shared password without per-user audit or login rate limiting — fine for a
  single-operator local tool, not a multi-user public deployment.
- The bearer token is the raw password, so it is only as safe as the transport
  and wherever you paste it.

### Public chat-session signing

The public `/chat` and JSON chat surfaces use a separate signed
`memo_chat_session` cookie to prove that a browser owns a conversation. This
cookie is signed with `MEMO_CHAT_SESSION_SECRET`, **never** with
`MEMO_ADMIN_PASSWORD`, so a public endpoint cannot be used to obtain HMACs for
the admin credential.

- Outside `development`, `MEMO_CHAT_SESSION_SECRET` is required and startup
  fails when it is empty. Development keeps a fixed local-only fallback when it
  is unset, and that fallback still does not use the admin password.
- Generate a strong random value with
  `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
- The cookie envelope is `<key-id>.<session-uuid>.<hmac>`. New cookies use
  `MEMO_CHAT_SESSION_KEY_ID` (default `v1`).
- To rotate, keep the old id and secret in `MEMO_CHAT_SESSION_PREVIOUS_KEYS`
  (a JSON object, e.g. `{"v1":"the-old-secret"}`) and set a new
  `MEMO_CHAT_SESSION_KEY_ID` plus `MEMO_CHAT_SESSION_SECRET`. Old cookies are
  accepted only while their key id is configured as a prior key; unknown,
  retired or invalid signatures mint a fresh anonymous session.

## Server-rendered admin UI

Open <http://localhost:8000/admin> to operate the backend workflows without
hand-calling endpoints. It is a plain FastAPI + Jinja2 surface (no frontend
toolchain) that reuses the same repositories, pydantic schemas and services as
the JSON admin API, so the existing guardrails are preserved. When
`MEMO_ADMIN_PASSWORD` is set the surface is gated by the browser login
(`/admin/login`); otherwise it is fail-open like the API.

| Page | Path | Purpose |
|------|------|---------|
| Dashboard | `/admin` | Counts and navigation |
| Onboarding | `/admin/onboarding`, `/admin/onboarding/{id}` | Resumable first-day package, progress checklist, consent and activation |
| Claim-group queue | `/admin/claim-groups`, `/admin/claim-groups/{id}` | Review, resolve/ignore, merge duplicates, materialize to fact/memory |
| Knowledge-gap queue | `/admin/knowledge-gaps`, `/admin/knowledge-gaps/{id}` | Review, resolve/ignore, materialize to fact/memory |
| Entities | `/admin/sources`, `/admin/persons`, `/admin/media`, `/admin/facts`, `/admin/memories` | Minimal create + list; the persons page also sets/clears each person's primary media |
| Sensitivity | `/admin/sensitivity` | Manual classification for relationships/facts/events/media, pending counters/filters/pagination, read-only batch preview and memory candidate status review |
| Embeddings | `/admin/embeddings` | One-click memory embedding backfill (PostgreSQL/pgvector only) |

Quick path:

1. `uvicorn app.main:app --reload`
2. Open <http://localhost:8000/admin>
3. Create a source and a person, then a fact/memory; review the claim-group and
   knowledge-gap queues; materialize a reviewed source into a fact or memory.

Every form posts back to the same router with `application/x-www-form-urlencoded`
and rebuilds the API's pydantic schemas, so the trust defaults (`pending` facts,
`candidate` memories), materialization guards (unknown/ignored/duplicate sources)
and append-only provenance behave identically to the JSON API. Failures flash an
error message on the target page; nothing is silently swallowed.

### Admin-led onboarding workflow

Onboarding is administered by a family reviewer through the protected admin UI
(`/admin/onboarding`); there is no public or self-service signup. A draft is
resumable and holds the minimum first-day package:

- identity, preferred name and language;
- the family reviewer and the permitted contributors;
- initial sensitive topics with explicit handling and optional triggers;
- provenance sources plus a small circle of people, facts and memories, each
  with its own status/certainty and source;
- nullable sensitivity classification on relationship and fact entries
  (`null` stays unclassified, never `low`), plus an explicit memory
  review/consolidation decision (`memory_status`, legacy default `candidate`);
- conversation preferences such as positive topics and "never do" rules.

Every section has its own save action, so the draft can stop and resume without
losing completed work. The page shows a per-step progress checklist, a
read-only derived preview (counts, status/provenance/sensitivity projection,
embedding outcome and instance-binding state, with no score) and the session
status (`draft` or `activated`). The preview is also available at
`GET /api/v1/admin/onboarding/{id}/preview`. Nothing authority-bearing is
written while the session is a draft: the payload lives in
`onboarding_sessions`.

Activation is a separate, consent-gated step. The operator must first record
who confirms and the consent scope (the UI also requires an explicit checkbox).
Consent is bound to a canonical fingerprint of the reviewed draft: saving any
different payload (including sensitivity or memory-status changes) invalidates
it, and activation also refuses a stored fingerprint that no longer matches.
Legacy drafts from before S4.3 still load with conservative defaults, but their
old fingerprint requires explicit reconsent in the UI or API.
`POST /api/v1/admin/onboarding/{id}/activate` then refuses with `409` until
consent exists, and with `422` listing missing package fields (including
case-insensitive duplicate sensitive topics) until the draft is complete.
Concurrent or repeated activation is guarded by a row lock and an atomic
draft-to-activated claim, so the package is materialized only once. On success
the service creates the person, sources, relationships, facts, memories and
conversational profile through the existing repositories in one transaction;
relationship/fact status, source provenance and sensitivity plus the memory
status decision are preserved. Onboarding embeddings are limited to the
confirmed in-process deterministic implementation and reviewed low-sensitivity
memories (`consolidated`/`recurring`); pending/restricted memories and every
`openai_compatible` provider (local or external URL), unknown, ambiguous or
disabled embedder are persisted without an embedding, and activation still
succeeds. Onboarding resolves its embedder through an optional
onboarding-specific dependency that catches invalid provider configuration and
passes `None`, leaving global embedder wiring/config untouched. Preview
reports `will_bind_instance_identity=false` for terminal (including legacy
activated) sessions. Onboarding memory participants keep `role=None`, so
current B2 participant hops under the productive role allowlist do not retrieve them (no
role is assigned automatically; revisit in B3). When the instance is unbound,
activation also creates the
`InstanceIdentity` bound to the new subject in the same transaction; an
existing or incompatible binding (or a concurrent race loser) returns `409`
and rolls the whole activation back. The profile is activated only after that
explicit confirmation. If another profile was active, the existing activation
rule deactivates it. Activated sessions are terminal: drafts, consent and
reactivation are rejected. See
[`docs/onboarding-sensitivity-s4-3.md`](docs/onboarding-sensitivity-s4-3.md).

The JSON admin API mirrors the UI under `/api/v1/admin/onboarding` (create,
list, read, replace draft, record consent, preview, activate). Tests cover
draft/resume, sensitivity and memory decision persistence, legacy/reconsent
fingerprints, derived preview, materialized provenance/embedding policy,
transactional instance binding/rollback and the resulting active-profile
sensitive-topic behavior.

Deferred for this slice: public authentication and accounts, full RBAC or
fine-grained contributor permissions, voice/media capture inside onboarding,
legal consent documents and workflow, and general consent revocation. The
contributor and reviewer records are workflow metadata for the protected admin
surface, not an authorization system.

## Public chat page

Open <http://localhost:8000/chat> to talk to the companion with no auth. It is
a plain FastAPI + Jinja2 surface with small vanilla JavaScript assets (no
frontend framework, no build step, no streaming) and a large-text layout sized
for the older-adult audience. The primary interaction is spoken conversation.
Every recorded turn is sent to `POST /api/v1/chat/voice` and runs the same
`ConversationService`, so intent routing, retrieval, trust policies, claim
ingestion and knowledge-gap persistence behave identically to the API.

There are two voice paths:

- **Hands-free conversation:** the user explicitly selects **Empezar
  conversación**. The client then repeats: local listen -> speech plus sustained
  silence -> one bounded upload -> transcript/answer/TTS -> microphone released
  while speaking -> playback ends plus a safe delay -> local listen again. The
  loop is client-side turn-taking, not streaming or barge-in. **Pausar
  conversación** stops it at any time.
- **Manual single turn:** **Hablar** records one turn and stops on local
  silence, exactly as before. It remains available when a session is paused or
  unavailable.

The text form is a secondary fallback inside a disclosure, for a browser
without `MediaRecorder` or a denied microphone permission. The public page does
not present writing as the main way to talk to Memo.

Quick path:

1. `uvicorn app.main:app --reload`
2. Configure `MEMO_STT_*` and `MEMO_TTS_*` (OpenAI-compatible) for the full
   spoken round trip.
3. Open <http://localhost:8000/chat>
4. Either select **Empezar conversación** for hands-free turn-taking, or tap
   **Hablar** for a single turn. Accept the first-use voice consent on the first
   attempt. After a short pause the turn is sent automatically; **Detener**
   stops the current recording immediately and **Pausar conversación** stops the
   whole session. The transcript and answer render below; **Repetir** replays
   the latest spoken answer.

Details:

| Concern | Decision |
|---------|----------|
| Multi-turn continuity | A signed ownership cookie (`memo_chat_session`) plus a `memo_chat_conversation` pointer cookie select the conversation; both the text fallback and the voice endpoint set them |
| Voice consent | Explicit first-use dialog before any audio leaves the browser; the choice is remembered locally, but a remembered consent never starts a session by itself |
| Raw audio | Never persisted server-side; bytes are passed straight to the configured STT provider and discarded. A session uploads one bounded blob per turn, never continuous audio |
| Hands-free consent boundary | Only **Empezar conversación** starts the loop. A finished answer, a reload or detected silence never does. A pause, hidden tab, navigation, provider/microphone failure, missing TTS or session limit requires an explicit restart |
| Microphone during playback | The stream is released before Memo speaks. Resume happens only after playback `ended` plus a 0.8 s safe delay; playback or autoplay failure pauses the session |
| Echo avoidance | Capture requests the standard `echoCancellation`, `noiseSuppression` and `autoGainControl` constraints when the browser supports them; non-supporting browsers ignore unknown constraints. This reduces, but does not eliminate, speaker echo |
| Tap-to-talk | One tap starts capture. Local silence detection stops it after speech plus a sustained pause; **Detener** is always available |
| Silence detection | Web Audio `AnalyserNode` RMS sampled every 100 ms, all in the browser; no audio is streamed or analyzed server-side |
| Grace and bounds | No auto-stop during the first 2.5 s of a recording; stop needs 1.6 s of sustained silence after speech; every recording is hard-stopped at 60 s; an active hands-free session is hard-stopped at 10 minutes |
| Client configuration | `window.MEMO_VOICE_CONFIG` may override the documented defaults (`maxRecordingMs`, `maxSessionMs`, `resumeDelayMs`, `initialGraceMs`, `silenceDurationMs`, `silenceRmsThreshold`, `analyserFftSize`, `pollIntervalMs`) before the voice scripts load |
| Fallback | Without `AudioContext`/`AnalyserNode` the page keeps working with manual **Detener**; without `MediaRecorder` the text form remains; manual **Hablar** remains available whenever the session is paused |
| Accessible states | `role="status"`/`aria-live` announcements and visible `is-listening`/`is-processing`/`is-speaking`/`is-waiting`/`is-paused` states for listening, thinking, speaking, waiting to resume, paused sessions, errors and microphone availability |
| Errors | STT failure, TTS failure, unsupported format and oversized audio produce safe user-facing messages; provider details and secrets are not exposed. A failed turn pauses the session instead of recording again |
| New conversation | The *Empezar otra conversación* button clears the pointer cookie (never deletes stored history) |
| Pipeline signals | A created gap ("unknown person") and an ambiguous person render as an inline notice; the assistant reply text is still shown as the turn |

Accepted limitations for this slice: silence detection is a simple loudness
threshold, not speaker-aware VAD, so a noisy room may require raising
`silenceRmsThreshold` and a very quiet speaker may need the manual **Detener**
button. Hands-free mode is client-side turn-taking, not streaming or barge-in:
you cannot interrupt Memo by speaking over it; use **Pausar conversación** or
stop playback first. Echo cancellation, noise suppression and auto gain are
requested browser constraints, not a guarantee: speaker output may still be
captured on some devices, so headphones reduce the risk in shared or noisy
spaces. If playback is blocked by the browser's autoplay policy, fails to start
or fails to decode, the session pauses instead of silently recording again. If
TTS is unconfigured or fails, the text answer is shown and the session pauses;
restarting requires **Empezar conversación**. Session state lives only in the
page: a reload never resumes hands-free mode, and the user must grant/accept
consent again if the browser no longer has it. Hidden-tab pausing depends on the
Page Visibility API; the 10-minute session ceiling and 60-second per-turn
ceiling still bound microphone use even when a visibility event is delayed.
Background-tab throttling can also delay the 100 ms sampler. The transcript
shows both sides of every stored turn for the current conversation but no
per-message timestamps, the cookie is HTTP-only and SameSite=Lax but not
`Secure` (use TLS in any real deployment), and the whole surface speaks to
whatever person is at the device (a conversation can be shared; the reset
button starts a clean thread). Browser audio capture depends on
`MediaRecorder`; iOS Safari may still choose a different container, which the
backend accepts when it normalizes to an allowed media type.

## Query pipeline ("Who was Paco?" / "¿Viene María hoy?")

`POST /api/v1/chat` runs the baseline query pipeline end to end in text mode:

1. intent routing (`general_chat`, `person_query`, `memory_query`, `event_query`,
   `orientation_query`, `unknown`);
2. entity resolution by name/alias with explicit ambiguity handling;
3. retrieval — structured data for person/event queries, semantic memory
   retrieval for `memory_query`;
4. trust-model context building (no invention, no memory-as-fact, no silent
   ambiguity collapse, sensitive memories filtered, event status preserved,
   configured sensitive topics withheld unless explicitly raised);
5. a replaceable responder — today a deterministic Spanish text responder,
   selected through the `MEMO_RESPONDER` setting;
6. one atomic persistence unit for the turn: the user message, assistant reply,
   `response_sources`, and a `knowledge_gap` when the person is unknown commit
   together, so an intermediate failure never leaves a misleading stored user
   message without its reply (or a reply without its sources). Conversational
   claim ingestion runs after that commit as an intentionally independent,
   fail-safe effect.

`event_query` resolves the person from phrasings like "¿Viene María hoy?" or
"¿Qué eventos tiene Antonio?" and renders upcoming events phrased by their own
status (`planned` / `confirmed`), never presenting them as already completed.

`person_query` answers with the first progressive hint that works (dossier
doc 01): verified relation, then probable relation, then stored facts, then a
stored photograph, then a shared memory, and only then an honest "no details"
reply. It also recognizes natural request phrasings around a proper name
("Háblame de Elena", "Cuéntame sobre Miguel", "Dime algo de Elena"), while
generic requests without a proper name stay in `general_chat`. Facts are quoted
exactly as stored and probable facts are marked
"probable"; the photo tier cites stored metadata (approximate year/place) and
never describes what the image shows — media rows in this slice carry metadata
only (`/api/v1/admin/media`), with no upload, serving, or content analysis.
A photo can be attached to a person either through the media row's `people`
link or directly through `persons.primary_media_id`; retrieval honors the
latter even when no `media_people` row exists, surfacing it first in the photo
tier.

`orientation_query` catches day/date/time phrasings ("¿Qué día es hoy?", "¿Qué
hora es?", "What's the date?"). The router precedence is `person_query` >
`memory_query` > `fact_query` > `event_query` > `orientation_query`, and the
orientation patterns are end-anchored so "¿Qué día viene María?" stays an
event query. The answer is built from a code-provided clock carried in
`AnswerContext.now` (UTC): the deterministic responder renders the weekday,
date and time from it, and the prompt builder hands that same trusted clock to
the LLM path, so a date/time statement is grounded in the application's clock,
never the model's own knowledge.

### Fact and preference queries

`fact_query` answers scoped questions about stored facts and preferences
("¿Qué le gusta a Elena?", "¿Qué aficiones tiene Elena?", "¿Cuál es la comida
favorita de Elena?", "¿Qué datos tienes de Elena?"). The router extracts a
proper-name subject and classifies the question into one small family
(`preference`, `food`, `place`, `occupation`, `belief`, `family`, `general`,
and related families) in `app/retrieval/fact_topics.py`. Retrieval resolves the
person with the existing resolver and then filters facts by `fact_type`, so a
food question cannot surface a hobby fact and a preference question cannot
surface a relationship fact. It deliberately does not fall through to
relations, memories, events or media.

Every fact item carries its status, `fact_type`, source id and source type into
the responder and the LLM prompt. Verified facts may be stated as confirmed;
probable facts are always labelled as probable and not confirmed, and the
deterministic reply names the stored source ("según un familiar", "según lo que
me contó la propia persona") when one exists. A question with no matching fact
gets an honest "no stored data about that" answer instead of a dump of unrelated
facts.

Elliptical follow-ups such as "¿Y de comer?" or "¿Y dónde vivió?" reuse the
subject of the immediately previous resolved fact answer. Continuity is
deliberately narrow and deterministic: the follow-up must start with an explicit
continuation marker ("¿Y ...?") and name a fact family without an explicit
subject; the previous assistant turn must itself be a resolved `fact_query` with
exactly one `subject` person source. A new conversation, an unrelated turn, an
ambiguous fact answer with `candidate` sources, or an explicit subject in the
follow-up all reset the carried context, so the router never guesses a person.
Status and provenance rendering are the same as a fresh question because the
follow-up runs through the same scoped fact retriever and responder.

Possessive follow-ups such as "Háblame sobre su infancia" or "cuentame de su
familia" reuse the person established by the immediately previous resolved
person or fact answer. They are recognized from the request shape plus a
possessive and a known fact topic, so lowercase or accentless speech
transcripts work. When no verified or probable fact answers the topic, the
reply is natural and names the person without exposing storage or system
internals ("No sé nada de la infancia de Elena todavía."). Pronoun follow-ups
such as "¿Y ella?", "¿Qué sabes de él?" or "Háblame de ese" reuse the same
immediately previous resolved person when one exists. The same narrow
continuity rules apply: a new conversation, an unrelated turn, or an ambiguous
answer never carries the person forward, and a pronoun after ambiguity never
selects a candidate.

The active sensitive-topic policy runs before and after this path unchanged:
blocked-topic facts are withheld from the context, an explicit sensitive
question keeps the cautious no-invention redirect, and the output guard still
replaces a responder that mentions a blocked topic. Deferred for this slice:
semantic fact matching, multi-fact temporal reasoning, and a broader profile or
onboarding UI.

### Conversational profiles and sensitive topics

A person's conversational profile is stored in `conversation_profiles` with its
configured topics in `conversation_profile_sensitive_topics`. At most one
profile is active; the chat pipeline reads it on every turn. Profiles can be
created and activated through the admin API (`POST /api/v1/admin/profiles`,
`GET /api/v1/admin/profiles`, `GET /api/v1/admin/profiles/active`,
`POST /api/v1/admin/profiles/{id}/activate`) or imported from the fictional
onboarding demo. The imported profile is marked `is_fictional=true`, keeps the
source provenance resolved from the document, stores consent-review flags, and
is activated only when no other profile is already active.

The policy is enforced in the conversation path, not in a UI flag:

- **No spontaneous initiation.** Each turn is evaluated deterministically
  against the active profile. When the person did not explicitly raise a
  configured topic, memories, facts, events and media metadata that match that
  topic are withheld from the responder context. A final output guard also
  checks the responder's text: if a blocked topic still appears (for example,
  an LLM ignores the prompt), the answer is replaced with a safe generic reply
  and its sources are dropped.
- **Explicit questions are handled carefully.** A topic is explicit when the
  person names its phrase, all of its significant words, or a configured/theme
  trigger. The turn is marked as requested, the prompt instructs the responder
  not to invent details and to redirect gently, and the deterministic responder
  uses a cautious template that cites no stored details and offers a configured
  positive topic instead. No stored detail is fabricated to fill the gap.
- **Existing safeguards still run first.** High-sensitivity memory filtering,
  provenance, epistemic tags, uncertainty handling and event-status rules are
  unchanged and are never relaxed for an explicit sensitive-topic question.

The importer treats the demo profile as fictional data, not verified
real-world information. The admin-led onboarding workflow above creates real
(non-fictional) profiles with explicit consent and provenance. Deferred for
this slice: consent revocation, roles/auth for profile management, media, and
broader profile feature sets.

### Memory queries and the semantic retrieval seam

`memory_query` catches recollection phrasings ("¿Te acuerdas de cuando íbamos a
bailar?", "Do you remember when we went dancing?"). The pipeline embeds the
full user text and ranks memories by similarity:

- `app/embeddings/deterministic.py` — the default deterministic embedder. It
  produces stable L2-normalized bag-of-token vectors sized to the schema's
  `vector(1536)` dimension, so shared words rank memories deterministically.
- `app/embeddings/openai_compatible.py` — a real embeddings endpoint, selected
  via `MEMO_EMBEDDER=openai_compatible`, with dimension validation and
  fail-closed fallback to the deterministic embedder (see "Real embeddings
  provider" above).
- `MemoryRepository.similarity_search` — the PostgreSQL/pgvector path
  (`embedding <=> query`, cosine distance, relevance `1 - distance`). It only
  matches memories that carry a stored embedding with positive relevance.
- SQLite fallback — the default test path. When the dialect is not PostgreSQL,
  `SemanticRetriever` scores the corpus in Python, embedding memories whose
  `embedding` is `NULL` on the fly from their title and narrative, so no
  vector-capable database is needed to run the suite.

Query and candidate vectors are validated as finite, non-zero and within
pgvector's `float4` (IEEE-754 float32) range before PostgreSQL binding or
SQLite scoring, including on-the-fly fallback embeddings. Wrong-dimension,
malformed, non-finite and out-of-range values (for example `1e39`) are treated
as non-relevant instead of failing retrieval.

Trust stays strict on this path: the sensitivity filter is applied *before*
the requested limit on both engines (a SQL predicate on pgvector, a filter over
the full ranked list on the SQLite fallback), so protected memories can never
consume the result slots or reach the context. Every hit is tagged with the
`memory` epistemic kind (never a fact), and a query with no meaningful match
gets an honest "I don't have that memory stored" answer with no sources and no
invention.

### Embedding persistence and backfill

Narrative memories are the vectorizable content (dossier doc 03); relationships,
facts, events and trust state stay structured and are never embedded. The admin
API persists embeddings when the database can store pgvector values (PostgreSQL
only):

- `POST /api/v1/admin/memories` embeds the new memory (title + narrative) when
  the bound dialect is PostgreSQL and stores it in `memory.embedding`.
- `POST /api/v1/admin/memories/backfill` embeds memories whose `embedding` is
  `NULL` and returns the number processed. It is idempotent: a second call
  with nothing pending returns `0`.

Both paths assemble the embedded text through the same helper as the retrieval
fallback (`app/embeddings/memory_text.py`), so a stored vector and an
on-the-fly vector for the same memory always agree. On a non-PostgreSQL dialect
(the default SQLite test path) no vector is ever written: create leaves
`embedding` `NULL`, and backfill fails safely with a `400` "requires a
PostgreSQL dialect" response. `MemoryRepository` refuses embedding writes on
non-PostgreSQL dialects, and the PostgreSQL-profile smoke tests prove the
create/list/update/backfill paths against a real server.

The response includes the intent, the answer, the exact entities used as
sources, ambiguity candidates when applicable, and the created/updated gap.
Each retrieved item carries an explicit epistemic kind
(`verified_fact`, `probable_fact`, `memory`), so a memory can never be
presented as a verified fact. The deterministic responder is the default; an
optional real-LLM responder (`MEMO_RESPONDER=openai_compatible`) can render
the same context with fail-closed fallback, still reporting truthful sources.
Speech is intentionally not part of this foundation slice.

## Candidate claims from conversation

On conversational turns (`general_chat`, `unknown`), the pipeline extracts
candidate claims from the user message and persists them append-only into the
`claims` table through a replaceable extractor seam:

- `app/claims/deterministic.py` — the conservative deterministic default. It
  only accepts declarative statements with a first-person past-tense signal
  (imperfect/preterite verb forms and strong narrative phrases like "recuerdo
  que" / "me acuerdo"), and skips questions, greetings, requests/imperatives and
  generic chat. It prefers false negatives over noise.
- `app/claims/grouping.py` — the conservative deterministic default grouper. Two
  candidates share a group only when their normalized claim text (case, accents,
  punctuation and whitespace folded) is identical; paraphrases do NOT merge in
  this baseline. A semantic grouper can be swapped in later behind the same seam.
- `app/claims/provider.py` — registered as `deterministic` and selected via
  `MEMO_CLAIM_EXTRACTOR` / `MEMO_CLAIM_GROUPER`, mirroring the responder/embedder
  wiring, so a real LLM-backed extractor or semantic grouper can be swapped in
  later without touching the pipeline.
- `app/repositories/claim.py` — `ClaimRepository.add_many` persists verbatim
  `original_text` tied to its `conversation_id` and `message_id`, with
  `first_seen_at` and a `candidate` status. The canonical
  subject/predicate/object triplet stays `NULL`: canonicalization belongs to a
  later phase and is out of scope.
- `app/repositories/claim_group.py` and `app/services/claim_ingestion.py` —
  `ClaimIngestionService` routes each persisted claim into a `claim_groups` row
  (via the `claim_group_members` link) and refreshes the denormalized recurrence
  counters: `total_mentions`, `distinct_conversations`, `distinct_days`,
  `first_seen_at` and `last_seen_at`. No promotion or family-review logic lives
  here.
- `app/claims/contradiction.py` and `app/repositories/claim_group_contradiction.py`
  — the conservative contradiction-signal baseline. The deterministic detector
  flags a claim group against a verified fact only when the claim carries an
  explicit negation marker and repeats every content token of the fact surface
  (`value_text`/`place_text`); a semantic detector can be swapped in later via
  `MEMO_CLAIM_CONTRADICTION_DETECTOR`. Detection runs after claims and groups are
  committed, records `claim_group_contradictions` evidence append-only
  (repeated detections refresh `detection_count` instead of duplicating rows),
  and lifts the `needs_review` flag on the group. It is a pure signal: it never
  promotes, rejects, or edits claims or facts.

Trust boundaries are preserved: claims are never promoted to facts or memories,
retrieval intents (`person_query`, `memory_query`, `event_query`,
`orientation_query`) never produce claims, and ingestion is fail-safe — any
extractor, persistence, grouping or contradiction-detection error is caught and
logged so it can never change the response behavior. A grouping failure leaves
the claims persisted but ungrouped; a detection failure leaves the claims and
groups persisted but without contradiction signals.

### Inspecting claims, groups and contradictions

The admin surface exposes listing for the claim baseline: `GET /api/v1/admin/claims`
lists recent claims (each with its `claim_group_id` when grouped),
`GET /api/v1/admin/claim-groups` lists groups with their recurrence counters,
`needs_review` flag and manual `status` (`active` / `resolved` / `ignored`,
filter with `?needs_review=true|false` or `?status=active`),
`GET /api/v1/admin/claim-groups/{id}` returns a group with its member claims and
contradiction signals — each member claim also carries its originating
`message` (`text` and `speaker`), so a reviewer sees the full utterance a claim
was extracted from without opening the conversation, and
`GET /api/v1/admin/claim-contradictions` lists recent
signals with the affected group (`canonical_text`, `needs_review`, `status`) and
the referenced verified fact.

Manual resolution is a write path:
`PATCH /api/v1/admin/claim-groups/{id}` with `{"status": "resolved"}` (or
`"ignored"`) and an optional `resolution_note` takes a group out of the review
queue: `needs_review` is cleared and `resolved_at` is stamped. Resolved/ignored
groups are skipped by contradiction detection, so a later contradicting claim
never re-flags them immediately; reopening with `"status": "active"` puts them
back. This never promotes, rejects or edits member claims, and contradiction
evidence rows stay append-only. There is no other admin write path for claims,
groups or contradictions; claims only enter through conversation ingestion.

### Knowledge gaps admin surface

`GET /api/v1/admin/knowledge-gaps` lists knowledge gaps (filter with
`?status=observed|recurrent|family_review|resolved|ignored`), and
`PATCH /api/v1/admin/knowledge-gaps/{id}` applies a manual status transition
using the existing `knowledge_gap_status` model. Resolving may link the gap to
the person or fact that closed it via `resolved_person_id` / `resolved_fact_id`
(only valid with `status: "resolved"`). The write only changes the gap's own
status — it never promotes anything.

### Explicit materialization (reviewed evidence -> facts / memories)

The only promotion-like write in the system is explicit, human-initiated and
audited. Four admin endpoints materialize a reviewed claim group or knowledge
gap into a fact or a memory:

- `POST /api/v1/admin/claim-groups/{id}/materialize-fact`
- `POST /api/v1/admin/claim-groups/{id}/materialize-memory`
- `POST /api/v1/admin/knowledge-gaps/{id}/materialize-fact`
- `POST /api/v1/admin/knowledge-gaps/{id}/materialize-memory`

Each call creates the target row, appends one provenance row to the new
append-only `materializations` table, and transitions the source out of the
review queue (claim group or gap to `resolved`, with the created fact/memory
linked in the resolution audit). Guards:

- unknown claim group / gap id -> `404`;
- `ignored` sources are refused -> `409`;
- a source materialized into the same target kind twice is refused -> `409`
  (a claim group can become one fact and one memory, but never two of the same);
- unknown `source_id` in the payload -> `422`.

Defaults stay trust-safe: facts default to `pending` and memories to `candidate`
(overridable per call), and `value_text` / `narrative` / `title` default to the
source's canonical text. Memory materialization reuses the embedding path of the
manual memory creation (`app/embeddings/memory_text.py` + pgvector on
PostgreSQL), so on SQLite the embedding stays `NULL`. Member claims, gap
occurrences and contradiction evidence are never modified, and the target
row + provenance row + source transition commit together.

The admin UI forms pre-fill `value_text` / `title` / `narrative` with the
group's first-seen member wording (verbatim `original_text`, falling back to the
canonical text when there are no members), so the human default is the real
sentence the person said instead of the lowercased grouping key. The JSON API
defaults are intentionally unchanged: service-side materialization still falls
back to the canonical text when the field is omitted.

### Human canonical merge of duplicate claim groups

Conservative deterministic grouping keeps paraphrases in separate groups, so
the review queue can accumulate duplicate claim groups that only differ in
wording. The human canonical merge folds one active group into another active
survivor explicitly — never automatically and never with a semantic/LLM engine:

- `POST /api/v1/admin/claim-groups/{group_id}/merge` with
  `{"target_group_id": ..., "confirm_opposite_polarity": bool}` absorbs
  `group_id` into the surviving `target_group_id` and returns the survivor.
- `GET /api/v1/admin/claim-groups/{group_id}/merge-suggestions` ranks the other
  active groups by shared content tokens (deterministic, stopword-filtered), so
  the UI presents the most plausible duplicates first.

How the merge stays evidence-preserving:

- Member claims move to the survivor **unchanged** (never mutated); the
  survivor's recurrence counters are recomputed from its new member set.
- Contradiction evidence rows transfer to the survivor. When the survivor
  already holds a signal for the same `(fact, detector)`, the rows **fold**
  (min `first_detected_at`, max `last_detected_at`, summed `detection_count`)
  instead of duplicating or dropping evidence.
- A new `claim_group_remembered_keys` row records the absorbed group's
  canonical text pointing at the survivor, and any remembered keys that pointed
  at the absorbed group re-point to the survivor. Future claims whose wording
  normalizes to an absorbed text therefore attach to the survivor (resolved in
  `ClaimGroupRepository.attach`) instead of recreating the deleted group.
- Only after those moves does the service delete the absorbed group row, and
  the whole unit commits once. If the absorbed group was flagged
  (`needs_review`), the survivor inherits the flag.

Guards: unknown group ids `404`; self-merge, `ignored` or otherwise non-`active`
endpoints, groups that already produced a materialization (their provenance row
would dangle), and opposite-polarity merges without an explicit
`confirm_opposite_polarity=true` are refused with `409`. Opposite-polarity means
exactly one of the two canonical texts carries a negation marker; folding a
negated wording into a non-negated survivor (or vice versa) must always be a
conscious, confirmed human choice.

The UI offers the same workflow on the claim-group detail page (`/admin/claim-groups/{id}`):
an "active" group shows a *Merge into another group* form with the deterministic
suggestions ranked by shared words, an opposite-polarity confirmation checkbox,
and error flash messages identical to the API guards.

## Status

The MVP is feature-complete against the dossier. Implemented and verified:

- **Query pipeline** — intent routing (`person_query`, `memory_query`,
  `fact_query`, `event_query`, `orientation_query`, `general_chat`), entity
  resolution with explicit ambiguity handling, structured retrieval
  (relationships, facts, events), topic-scoped fact/preference retrieval with
  provenance, semantic memory retrieval (pgvector on PostgreSQL, in-memory
  fallback on SQLite), and trust-model context building.
- **Trust model** — rules enforced in code: no invention, memories never
  presented as verified facts, planned/confirmed events never phrased as
  completed, sensitive memories filtered, ambiguity never collapsed.
- **Claims lifecycle** — append-only ingestion, deterministic grouping with
  remembered keys, recurrence counters, contradiction signals, manual review,
  human merge, and explicit admin-only materialization into facts/memories with
  append-only provenance.
- **Knowledge gaps** — auto-created on unknown persons, manual resolution.
- **Progressive hints** — person answers follow relation → facts → photo →
  memory, plus a metadata-only media slice with primary-media management.
- **Voice (STT/TTS)** — replaceable OpenAI-compatible seams, voice-first public
  page with explicit first-use consent, manual single-turn capture, an explicit
  hands-free session with local silence turns, spoken answers and graceful
  text-only degradation.
- **Interfaces** — JSON API, server-rendered admin UI (`/admin`) with minimal
  shared-password auth, and a public conversational chat page (`/chat`).

Verification:

- 464 tests pass on the default in-memory SQLite suite.
- The same suite runs against real PostgreSQL + pgvector with `make test-postgres`.
- Alembic migrations apply cleanly (head `a1b2c3d4e5f6`), 25 tables.

## Checklist

- [x] `alembic upgrade head` applies cleanly against PostgreSQL
- [x] `pytest` passes (SQLite and PostgreSQL profiles)
- [ ] `cp .env.example .env` and set secrets before deploying

## Roadmap

Deferred by design (dossier phases) and not required for the MVP:

- Semantic/paraphrase claim grouping and `claim_metrics` (consolidation phase).
- Automated promotion and full family-review notification flows — manual
  materialization is the current authority.
- Real STT/TTS/embedder/LLM providers — configure `MEMO_STT_*`, `MEMO_TTS_*`,
  `MEMO_EMBEDDER_*`, `MEMO_LLM_*` against your OpenAI-compatible backend.
- Dedicated tablet/touch client (the `/chat` page is the current pilot surface).
- Streaming voice, wake-word/server-side VAD and barge-in; this slice uses
  local silence detection in an explicit client-side hands-free session and
  sends one complete bounded recording per turn.
- Media image serving/upload (currently metadata-only).

## Deploying

### Docker Compose (whole stack)

`compose.yaml` builds the app (`Dockerfile`) and runs it next to the
`pgvector/pgvector:pg16` database:

```bash
POSTGRES_PASSWORD='a-strong-db-password' \
MEMO_ADMIN_PASSWORD='a-strong-admin-password' \
MEMO_CHAT_SESSION_SECRET='a-strong-chat-session-secret' \
docker compose up -d --build
```

The app image runs `docker/entrypoint.sh` on startup. Because `compose.yaml`
sets `MEMO_AUTO_MIGRATE=true`, the wrapper applies pending Alembic migrations
once and then disables the in-app lifespan migration before handing off to
Uvicorn, so migrations are never applied twice. To run migrations manually
instead, use `docker compose run --rm app alembic upgrade head`; an explicit
command bypasses the wrapper's default migration step.

The stack includes a Caddy reverse proxy that terminates local HTTPS on
<https://memo.localhost:8443> (chat at `/chat`, admin at `/admin`, docs at
`/docs`). The app also stays reachable directly on <http://localhost:8000> for
local debugging; both ports are published on `127.0.0.1` only.

Compose fails closed when `POSTGRES_PASSWORD` or `MEMO_CHAT_SESSION_SECRET` is
unset, and the app refuses to start in production when `MEMO_ADMIN_PASSWORD` or
`MEMO_CHAT_SESSION_SECRET` is empty. The PostgreSQL, app, and Caddy ports are
published on `127.0.0.1` only by default; set `POSTGRES_PORT`, `APP_PORT`, or
`CADDY_HTTPS_PORT` to change the host port. Expose any service on other
interfaces only by editing `compose.yaml` deliberately.

The database host inside the compose network is the service name (`postgres`);
`compose.yaml` sets `MEMO_DATABASE_URL` accordingly. Data persists in the named
`postgres_data` volume.

#### Local HTTPS with Caddy

Caddy listens on container port `8443` and proxies to `app:8000`. Because the
site name is under `.localhost`, Caddy uses its internal CA (`tls internal`) and
never contacts a public ACME server. `memo.localhost` resolves to loopback per
RFC 6761, so no hosts-file entry is needed. The host port defaults to `8443` and
can be changed with `CADDY_HTTPS_PORT`; the container port stays `8443`.

Caddy's CA, certificate, and config data persist in the `caddy_data` and
`caddy_config` named volumes, so recreating the container keeps the same local
root certificate. Export the root certificate and trust it before opening the
HTTPS URL:

```bash
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt /tmp/memo-caddy-root.crt
```

- **Linux host:** trust it system-wide with
  `sudo cp /tmp/memo-caddy-root.crt /usr/local/share/ca-certificates/memo-caddy-local.crt && sudo update-ca-certificates`,
  or pass `--cacert /tmp/memo-caddy-root.crt` to `curl`.
- **Windows or WSL:** copy the certificate to a Windows path, for example
  `docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt /mnt/c/Users/<you>/Downloads/memo-caddy-root.crt`,
  then import it into the current-user root store from PowerShell:

  ```powershell
  certutil -addstore -user Root "$env:USERPROFILE\Downloads\memo-caddy-root.crt"
  ```

  This does not require administrator rights and affects only your user
  account. Restart the browser after importing. Remove the certificate from
  `certmgr.msc` when you no longer need the local stack. Firefox keeps its own
  trust store; if it still warns, import the same file under Settings →
  Privacy & Security → Certificates, or use Chrome/Edge.
- **WSL networking:** with Docker Desktop or WSL2 localhost forwarding, Windows
  reaches the loopback-published port as `https://memo.localhost:8443`. If the
  name does not resolve, add `127.0.0.1 memo.localhost` to the Windows hosts
  file or use the WSL-side browser.

Do not commit the exported certificate. The CA is local validation material,
not an application secret.

### Railway

1. Create a Railway project and add a **PostgreSQL + pgvector** database from
   the template at <https://railway.com/deploy/pgvector> (image
   `pgvector/pgvector:pg18`).
2. Add a **GitHub repo** service pointing at this repository. Railway detects
   the `Dockerfile` automatically and serves the app on the injected `$PORT`.
   Set the healthcheck path to `/api/v1/health`.
3. On the app service, set these variables (Railway resolves `${{...}}`
   references):

   | Variable | Value |
   |----------|-------|
   | `MEMO_ENVIRONMENT` | `production` |
   | `MEMO_ADMIN_PASSWORD` | a strong password |
   | `MEMO_CHAT_SESSION_SECRET` | a different strong random secret |
   | `MEMO_DATABASE_URL` | `${{pgvector.DATABASE_URL_PRIVATE}}` |
   | `MEMO_AUTO_MIGRATE` | `true` |

   The bare `postgresql://` URL is normalized to `postgresql+psycopg://` at
   startup automatically. With `MEMO_AUTO_MIGRATE=true`, the image entrypoint
   applies pending migrations before Uvicorn starts (no shell command needed),
   then disables the lifespan migration so it does not run twice.
4. Enable the extension once in the database (Railway CLI or the database
   service's shell):

   ```sql
   CREATE EXTENSION IF NOT EXISTS vector;
   ```

5. Optionally add the provider variables (`MEMO_LLM_*`, `MEMO_EMBEDDER_*`,
   `MEMO_STT_*`, `MEMO_TTS_*`); text mode works without them.

### Render

Render builds the `Dockerfile` and runs the image's default command. The
repository-owned entrypoint handles migrations and port binding, so Render does
not need a compound Docker Command:

1. Create a **Web Service** from this repository and set **Language** to
   **Docker**. Leave **Docker Command** empty so Render uses the image's
   `CMD ["serve"]`.
2. Attach a PostgreSQL database where `CREATE EXTENSION vector` is available
   (for example a Render Postgres instance with pgvector enabled, or an
   external pgvector provider) and enable the extension once:

   ```sql
   CREATE EXTENSION IF NOT EXISTS vector;
   ```

3. Set these environment variables:

   | Variable | Value |
   |----------|-------|
   | `MEMO_ENVIRONMENT` | `production` |
   | `MEMO_ADMIN_PASSWORD` | a strong password |
   | `MEMO_CHAT_SESSION_SECRET` | a different strong random secret |
   | `MEMO_DATABASE_URL` | the database's internal connection URL |
   | `MEMO_AUTO_MIGRATE` | `true` |

   Render injects `$PORT`; do not set it yourself. The entrypoint binds Uvicorn
   to `0.0.0.0:$PORT`, falling back to `8000` outside Render.
4. Set the health check path to `/api/v1/health`.
5. Optionally add the provider variables (`MEMO_LLM_*`, `MEMO_EMBEDDER_*`,
   `MEMO_STT_*`, `MEMO_TTS_*`); text mode works without them.

### Minimal deployment checklist

1. Set `MEMO_ENVIRONMENT=production`, a strong `MEMO_ADMIN_PASSWORD`, and a
   separate `MEMO_CHAT_SESSION_SECRET`.
2. Put the app behind TLS (HTTPS); session cookies are `Secure`-flagged in
   non-development environments.
3. Configure the optional providers you want to use — `MEMO_LLM_*`,
   `MEMO_EMBEDDER_*`, `MEMO_STT_*`, `MEMO_TTS_*` (OpenAI-compatible). Without
   them the deterministic defaults keep text mode fully functional.
4. Apply migrations before serving: set `MEMO_AUTO_MIGRATE=true` for the
   container entrypoint, or run `alembic upgrade head` against the target
   database. Both paths must complete successfully before traffic arrives.
5. Keep `/chat` public (the companion) and `/admin` protected by the shared
   password; do not expose the admin password in plaintext or commit it.

### Production safety notes

- Admin auth fails closed outside `development`: production startup requires
  `MEMO_ADMIN_PASSWORD` and a separate `MEMO_CHAT_SESSION_SECRET`, and Compose
  requires `POSTGRES_PASSWORD` explicitly.
- The admin credential is a single shared password with no per-user audit
  and no login rate limiting; the signed-cookie admin UI adds per-session CSRF
  tokens for unsafe requests, but this remains adequate for a local/single
  operator, not a multi-user public service.
- Public chat-session signing uses its own key, so a public endpoint can never
  produce admin-credential HMACs. Rotate it with
  `MEMO_CHAT_SESSION_KEY_ID`/`MEMO_CHAT_SESSION_PREVIOUS_KEYS`.
- Secret values (`MEMO_ADMIN_PASSWORD`, `MEMO_CHAT_SESSION_SECRET`, API keys)
  belong in the environment or a secrets manager, never in the repository.
- The container entrypoint only migrates when `MEMO_AUTO_MIGRATE=true`, aborts
  startup if migrations fail, and `exec`s Uvicorn so it receives container
  signals directly.