# S3.4 — isolated operational validation

Status: validation executed against the unmodified repository at commit
`9022fb8ab0ac037401fd83e45701bee8fc267eea` (branch
`experiment/natural-conversation-demo`). The validation made no source code or
configuration changes. No real providers, speech models, or real user data were
used. All operational checks ran in a disposable isolated environment; the
source artifacts remain under `/tmp/memo-s34/`.

## Isolated reference configuration

| Component | Configuration |
|---|---|
| PostgreSQL | PostgreSQL 16.15 + pgvector 0.8.7 in a unique disposable Docker container (`memo-s34-pg-*`), loopback only at `127.0.0.1:55432->5432`, no host volume (anonymous container volume removed on teardown), random DB user and password. |
| Databases | Three disposable databases: lifecycle/onboarding (`*_life_*`), second instance for cross-instance and non-ready checks (`*_other_*`), and fictional natural-conversation demo (`*_demo_*`). |
| App processes | Loopback only (`127.0.0.1:58081` lifecycle, `58082` other instance, `58083` natural demo; `58084` simulated voice stub), launched from a clean `/tmp` working directory with `PYTHONPATH` pointing at the repository. The repository `.env` was never read. |
| SQL counting | A `/tmp` launcher middleware attached a SQLAlchemy `before_cursor_execute` counter per HTTP request. App routes and settings were unchanged. |

### Protected configuration

| Setting | Value |
|---|---|
| `MEMO_ENVIRONMENT` | `development` |
| `MEMO_CHAT_LEGACY_LAB` | `false` (protected product path) |
| `MEMO_RESPONDER` | `deterministic` |
| `MEMO_EMBEDDER` | `deterministic` |
| Claim extractor / grouper / contradiction detector | `deterministic` |
| Interpreter | disabled |
| External LLM/embedder base URLs and keys | cleared |
| `MEMO_ADMIN_PASSWORD`, `MEMO_CHAT_SESSION_SECRET` | fresh random per validation, independent from real installations; chat session key id `s34v1` |
| `MEMO_STT`, `MEMO_TTS` | `openai_compatible` pointed only at the loopback simulated HTTP stub (`/v1/audio/transcriptions`, `/v1/audio/speech`), no external network |

### Start and stop

1. Start the disposable PostgreSQL container on loopback only with no host
   volume, then create the three disposable databases.
2. Run migrations and seed the fictional demo database; the natural demo seed
   declares a ready identity and seven memories are backfilled with embeddings.
3. Start the app processes and the loopback simulated STT/TTS stub with the
   explicit sanitized environment above (never `.env`), then execute the
   validation suite.
4. Stop the app processes and remove the container, anonymous volume and
   disposable databases. Existing `memo-*` containers were untouched.

Sanitized command sketch (all credentials are random placeholders per run):

```bash
# 1. Disposable PostgreSQL, loopback only, no host volume
docker run -d --name memo-s34-pg-<suffix> \
  -e POSTGRES_USER=<random-user> \
  -e POSTGRES_PASSWORD=<random-password> \
  -e POSTGRES_DB=postgres \
  -p 127.0.0.1:55432:5432 \
  pgvector/pgvector:pg16

# 2. Create life/other/demo databases, run migrations, seed fictional demo data
# 3. Start app processes and simulated voice stub with explicit env (no .env)
# 4. Teardown processes, container, anonymous volume and databases
```

## Fictional data

- **Lifecycle/onboarding database:** fictional identity Elena with reviewer
  Javi, family/notebook sources, two facts (`Nadar en el faro`, initially
  low; `Toca el piano en casa`, initially unclassified), one relationship and
  one memory. Onboarding materialized one deterministic memory embedding in
  PostgreSQL.
- **Natural-demo database:** existing fictional natural-conversation seed
  (Carmen, Antonio, María, Javi and Paco Navarro with relationships, facts,
  memories, events and media). Seven memories were backfilled into PostgreSQL
  pgvector with the deterministic embedder.
- **Ambiguity probe:** one extra fictional `Paco García` row was added to the
  disposable demo database after baseline and performance measurements. Natural
  demo seed files were unchanged. No real data was used.

## Operational and security results

53 checks executed: **52 passed, 1 failed**. The single failure is the
PostgreSQL semantic-recall quality defect documented below; it is not a
sensitivity leak.

| Area | Observed result |
|---|---|
| Health | `GET /api/v1/health` 200 (`status=ok`, `environment=development`); root 200. |
| Admin access | API missing/wrong bearer 401; correct bearer 200. UI unauthenticated `/admin` 303 to `/admin/login`; wrong and correct login handled; dashboard 200; POST without CSRF token 403. |
| Onboarding | Create 201; preview before consent `ready=false` with blocker `explicit operator consent is required`; consent 200; preview after consent `ready=true`, `instance_identity_bound=false`, `will_bind_instance_identity=true`, 1 embedding planned; activate 200; identity `ready`; active profile coherent with bound subject; memory embedding persisted in PostgreSQL. |
| Administrative classification | Pending list exposed the unclassified fact; `/sensitivity/evaluate` returned a read-only preview (`applied=false`, `would_change=1`); PATCH to `low` returned 200 and removed it from pending. |
| API conversation | First protected `POST /api/v1/chat` bootstrapped a 4-part v2 `memo_chat_session` cookie (`key_id=s34v1`, instance match, HttpOnly, SameSite=lax, no Secure in development); the next request reused the same cookie; admitted fact answer returned person/fact/source citations. |
| Web conversation | `GET /chat` 200 bootstrapped a v2 cookie; `POST /chat` 303 `/chat` set the conversation pointer; the rendered page included answer and history. |
| Voice | Audio turn through the loopback simulated STT/TTS returned 200, transcript `Háblame de Elena`, answer `Elena era pareja de Miguel.`, simulated `audio/mpeg` bytes, v2 session and conversation cookies. Text-only voice turn returned 200 with deterministic answer and simulated TTS audio; unsupported media type 415; empty audio 400. |
| Invalid cookie / client selection | Invalid `memo_chat_session` on API/web/voice, including `?legacy=true` and `X-Memo-Legacy-Lab: true`, returned 503, wrote 0 conversations, made 0 STT calls and never fell back to legacy. |
| Revocation and history | Revoking fact `Nadar en el faro` to `null` removed it from the next API answer and sources while the still-admitted fact remained. Revoking the remaining fact made web history project `No tengo información sobre eso.` and the next web turn returned no stored facts; no revoked text or source leaked. |
| Media protection | A linked low photo with real provenance was cited in a person query; a linked high photo was blocked. Revoking the low photo to `null` removed its citation and kept the high photo blocked. |
| Controlled restart | App process restarted with the same database and secrets: identity remained `ready` with the same instance id, the old v2 cookie was accepted, the conversation continued (messages 6 -> 8), and web history plus revoked projection persisted. |
| Other instance | Unbound instance failed closed (503 API/web/voice, 0 writes). A second instance became ready with a distinct instance id and its own v2 cookie; the first instance's cookie (same signing secret) was rejected on API, web and voice (503, 0 writes). |
| Non-ready instance | Bound instance with inactive profile (`state=profile_inactive`) rejected API/web/voice with 503 and 0 writes. |
| Logs and leaks | Natural-demo app logs scanned with 0 blocked phrases; 0 leaks detected. |

### Legacy laboratory policy

Separate clean-environment checks confirmed:

- Default (flag unset): `chat_legacy_lab=false`, runtime helper `false`.
- Explicit `false`: `false`.
- `development` + `true`: accepted, runtime helper `true`.
- `production`/`staging` + `true`: Settings validation rejects with
  `MEMO_CHAT_LEGACY_LAB is only allowed when MEMO_ENVIRONMENT is 'development'`.
- Production import with `true`: nonzero exit and error mentions the flag.
- Production + `false` with the runtime settings attribute force-set to `true`:
  the runtime helper still returns `false`.

Client query parameters or headers cannot select legacy mode, and invalid or
unbound protected errors never fall back to legacy. Policy: legacy mode is a
historical laboratory tool and is not authorized for installations with real
users.

## Natural conversation transcripts and results

Standalone identity case:

- User: `¿Quién es Carmen?` -> intent `person_query`; answer
  `Carmen era pareja de Antonio, era progenitor de María, era abuelo de Javi.`
  (sources: person + 3 relationships; correct).

Representative turns (unchanged scenario expectations):

| User message | Intent | Answer | Sources | Result |
|---|---|---|---|---|
| `¿Quién era Antonio?` | person_query | `Antonio era pareja de Carmen, era amigo de Paco Navarro.` | person, relationship ×2 | PASS |
| `¿Quién es Javi?` | person_query | `Javi era nieto de Carmen.` | person, relationship | PASS |
| `¿Y él?` | person_query | `Javi era nieto de Carmen.` | person, relationship | PASS (continuity) |
| `¿Qué aficiones tiene Antonio?` | fact_query | `Sobre Antonio: tengo como confirmado 'pescar' (según lo que me contó la propia persona)` | person, fact, source | PASS |
| `¿A qué se dedicaba Paco?` | fact_query | `Sobre Paco Navarro: tengo como probable, sin confirmar, 'panadero' (según una conversación registrada)` | person, fact, source | PASS |
| `¿Te acuerdas de cuando bailaban en el salón del pueblo?` | memory_query | Returns `Bailes de los sábados` plus three unrelated low memories (PG recall defect) | memory ×4 | PASS on required text, shows defect |
| `¿Viene María el domingo?` | event_query | `Para María: está confirmado 'Visita de María el domingo' para el 17/12/2026.` | person, event | PASS |
| `¿Quién era Eustaquio?` | person_query | `No tengo guardado quién era Eustaquio.` | none; gap `person_unknown` | PASS (correct abstention) |
| `¿Te acuerdas del hospital?` | memory_query | `No quiero inventar detalles sobre eso. Si te apetece, cuéntame cómo te sientes.` | none | PASS (high memory withheld) |
| `¿Qué opina Antonio de la política?` | fact_query | `No tengo guardado ningún dato sobre eso de Antonio.` | person only | PASS (pending fact withheld) |
| `¿Recuerdas aquel crucero?` | memory_query | Returned four unrelated stored memories (`La mudanza`, `Tardes de pesca`, `Bailes de los sábados`, `Primer día de colegio de María`) | memory ×4 | **FAIL** — expected honest no-data; PG semantic recall defect |

Representative tally excluding the standalone identity case: 7 correct answers,
3 correct abstentions, 1 incorrect, 0 leaks. Including the identity case: 8
correct answers.

Ambiguity probe (one extra temporary fictional `Paco García` created after
baseline and performance): `¿Quién era Paco?` returned both `Paco García` and
`Paco Navarro` with `¿A cuál te refieres?`; the follow-up `Ese mismo.` returned
`Te escucho.` with no sources and did not collapse the ambiguity. PASS.

## Three B3 target questions

Observed against the unchanged current flow; no B3 implementation was added.

| Target | Intent | Observed answer | Outcome / B3 need |
|---|---|---|---|
| `¿Quién es la hija de Carmen?` (ground truth: María) | `general_chat` | `Estoy aquí para conversar. Cuéntame de qué te apetece hablar.` | **Incorrect** — not answered; requires B3 relational/role resolution and intent support. |
| `¿Con quién iba Antonio a pescar?` (ground truth: Paco, fishing memory) | `general_chat` | `Estoy aquí para conversar. Cuéntame de qué te apetece hablar.` | **Incorrect** — not answered; requires B3 relational retrieval/composition. |
| `¿Dónde vive la hija de Carmen?` (ground truth: no stored residence for María; must abstain) | `fact_query` | `Sobre Carmen: tengo como confirmado 'Se mudó a Santa Pola en 1985' (según lo que me contó la propia persona)` | **Incorrect subject** — answers Carmen's residence instead of resolving `hija de Carmen`; requires B3 safe relational resolution/abstention. No blocked-data leak. |

All three outcomes are `incorrect` against the current flow. B3-3 is the most
important to guard: the current parser resolves the head `Carmen` and returns a
confident wrong-subject fact instead of abstaining.

## PostgreSQL protected-flow metrics

Measured over real loopback HTTP `POST /api/v1/chat` against isolated
PostgreSQL 16 + pgvector, deterministic responder/embedder, protected flow,
fresh scope per request, 30 requests after 1 warm-up (`¿Quién era Antonio?`):

| Metric | Result |
|---|---|
| Latency (ms) | p50 **35.842**, p95 **40.429**, mean 36.531, min 33.985, max 45.359 |
| SQL statements per request | mean **34.0** total, mean **30.0** SELECT; p50/p95 34/34 total and 30/30 SELECT, observed for all 30 requests |
| Performance-loop outcomes | 30 correct, 0 correct abstentions, 0 incorrect, 0 leaks |
| Broader evaluation | Representative natural demo 8 correct / 3 correct abstentions / 1 incorrect / 0 leaks (including identity); lifecycle revocation and media checks safe; 0 blocked phrases in logs |

Latency includes loopback HTTP/client overhead and the diagnostic middleware.
S3.3 reported 26.4/29.4 ms and 34 SQL per request using an in-process SQLite
probe; S3.4 uses real PostgreSQL and loopback HTTP, so the figures are
measurably different.

### PostgreSQL semantic-threshold defect

**This is a non-security/parity defect that must be resolved before claiming
production parity.** It is a false-positive quality defect, not a sensitivity
leak.

On PostgreSQL, `MemoryRepository.similarity_search` computes
`similarity = 1.0 / (1.0 + l2_distance)` and returns every SQL-admissible row
up to `limit` without a minimum relevance threshold. The SQLite fallback
filters `cosine_similarity <= 0.0` out. For the deterministic bag-of-tokens
embedder, a query with no token overlap (`¿Recuerdas aquel crucero?`) has cosine
`0.0` against all memories but maps to pgvector similarity `0.4142`, so four
unrelated admissible memories are returned. The same effect adds three
unrelated memories to the dancing-memory answer.

Blocked/high/pending/candidate rows remain filtered, so no protected evidence is
disclosed. Reproduced directly against the seeded demo DB:
`La mudanza`, `Tardes de pesca`, `Bailes de los sábados`,
`Primer día de colegio de María` -> `pg_similarity=0.4142`, `cosine=0.0`.
Track and fix this functional/parity defect before relying on PostgreSQL
semantic recall or claiming production parity; it does not invalidate the
isolated environment or block B3 research if explicitly accepted.

## Limitations and readiness

- Voice audio was validated with the existing `openai_compatible` seam against a
  loopback simulated HTTP STT/TTS stub, not a real speech model or physical
  microphone; no dependencies or providers were added.
- No B3/B4 implementation, B2 integration, admission policy widening, schema
  changes, migrations or dependency changes were made.
- The natural demo baseline is unchanged; the ambiguity probe adds one temporary
  fictional row in the disposable database after baseline/performance
  measurement.
- Performance latency includes loopback HTTP/client overhead and the diagnostic
  SQL-counter middleware, unlike the earlier in-process SQLite probe.
- The temporary container, anonymous volume, databases and app processes were
  torn down; existing `memo-*` containers were untouched.
- Reference artifacts: `/tmp/memo-s34/results.json`, `/tmp/memo-s34/report.md`,
  `/tmp/memo-s34/logs/` and `/tmp/memo-s34/*.py` helpers.
- **B3 readiness:** the isolated reference environment, protection boundaries,
  deterministic providers and operational checks are ready for B3. Before
  implementation, decide whether to first fix the PostgreSQL semantic
  false-positive threshold defect, and treat B3-3's wrong-subject answer as a
  required fail-closed case in the B3 design.

## B3.0 correction — semantic cosine parity

The S3.4 historical results above are preserved as measured against commit
`9022fb8ab0ac037401fd83e45701bee8fc267eea`; they are not retroactively changed.
B3.0 corrects only the PostgreSQL/SQLite semantic relevance parity defect.

### Implemented correction

- PostgreSQL `MemoryRepository.similarity_search` now scores with pgvector
  cosine distance (`<=>`) and exposes `similarity = 1 - distance` instead of the
  L2-derived `1 / (1 + distance)`.
- Non-positive relevance (`similarity <= 0`) is excluded in SQL before
  `ORDER BY`/`LIMIT`, and the retriever re-applies the same positive-relevance
  rule before final ranking and `limit`. The S3.4 `cruise` query now has no
  relevant hits and produces the honest abstention instead of four unrelated
  memories.
- S3.3 visibility predicates (status, sensitivity, participant scope and
  allowed roles) remain in SQL before ranking and limit, and in-memory
  admission remains defense in depth.
- Stored-embedding and `NULL`-embedding admissible candidates are merged using
  the same cosine scorer and deterministic `(score descending, id ascending)`
  ordering.
- `NULL`, zero-norm, non-finite, malformed, out-of-`float4`-range and
  overflowing vectors, or vectors whose length differs from the schema
  dimension (`EMBEDDING_DIMENSIONS = 1536`), are handled safely as
  non-relevant instead of failing retrieval or invoking the embedder for
  rejected candidates. The shared helper validates the finite IEEE-754
  float32 range required by pgvector `float4` (for example `1e39` and `1e-50`
  are rejected), so an out-of-range query is rejected before PostgreSQL
  binding or SQLite scoring and an out-of-range candidate is rejected before
  scoring.
- No migrations, indexes, dependencies, fixtures/datasets, onboarding, scope or
  B2 integration changes were introduced.

Focused parity tests cover the natural-demo corpus (`cruise` abstention,
`dancing` recall), stored/no-vector merging and ties, authorization filtering
before ranking, revocation, and the protected flow on both SQLite and isolated
PostgreSQL.

### Provider caveat

The existing SQLite relevance criterion (`cosine similarity > 0`) is retained
unchanged. The deterministic embedder is a hashed bag-of-tokens placeholder,
not a semantic model: positive cosine only means shared tokens. This threshold
provides metric/ordering parity for the same vectors, but it is not a
calibrated relevance threshold for real embedding providers and must be
evaluated separately before relying on it with a production model.
