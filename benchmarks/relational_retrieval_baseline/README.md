# Relational Retrieval Baseline (B0)

This directory is an **isolated evaluation baseline** for relational retrieval.
It measures the current production pipeline (behavior **A**) without changing
it. It reuses the fictional example universe and the existing in-memory SQLite
infrastructure.

The baseline runs the real `ConversationService` against a fresh seeded
database and records six observable stages separately:

1. **query interpretation** — router intent, lookup boundary, term/topic;
2. **entity resolution** — resolved / ambiguous / not found, candidates;
3. **retrieval** — structured, fact-scoped, semantic and role lookups;
4. **context construction** — epistemic buckets, policies, sensitive fields;
5. **response generation** — answer text and response sources;
6. **trust compliance** — provenance, status withholding, ambiguity, privacy
   and no-invention checks.

## Why this location

`docs/conversation-continuity.md` establishes `benchmarks/` as the repository's
audit-benchmark tree. This package follows that convention. It is isolated from
`app/`, `tests/`, `migrations/`, `compose.yaml` and `.env`.

The current branch does not track the historical `benchmarks/continuity/`
sources; only stale ignored `__pycache__` files remain. This package is a new,
self-contained B0 baseline, not a modification of that historical tree.

## Safety and isolation

- The default database is `sqlite+aiosqlite://` **in memory**. No development or
  production database is read.
- The seed is the shared fictional universe in `app/services/seed.py`: Carmen,
  Antonio, María, Javi, Paco Navarro, Paco García and Luisa.
- A few narrow probe rows are created **only** in the isolated baseline
  database: pending/rejected trust rows for `Teresa`, an empty known person
  `Rosa`, and two verified spouse rows for `Elena`. They are described in
  `fixtures.py`.
- The responder is the production `DeterministicResponder`; the embedder is the
  production `DeterministicEmbedder`. No network provider, real LLM, model
  download, migration or dependency is used.
- The runner forces a process-local `development` profile and clears
  `MEMO_ADMIN_PASSWORD` / `MEMO_CHAT_SESSION_SECRET`. It never reads or writes
  `.env`.
- The untracked `recursos/` directory is not referenced and is left untouched.
- Generated reports are written to `/tmp/memo-relational-baseline/` by default,
  outside the tracked tree.

## Cases

There are **32 cases** grouped as:

| Category | Cases | What it covers |
|---|---:|---|
| `positive` | 11 | Verified/probable relations, role query, facts, events, memory, photo metadata, explicit disambiguation |
| `negative` | 6 | Unknown person, absent role, no active person, no matching fact, pending withholding |
| `ambiguous` | 3 | Shared alias, unrelated turn after ambiguity, multiple verified role links |
| `sensitive` | 3 | High-sensitivity memory filtering (structured and semantic), configured sensitive topic |
| `no_data` | 2 | No matching memory, known person with no details |
| `limitation` | 7 | 3 B1 relational-expansion expected gaps + 4 non-B1 follow-up limitations, never unexpected failures |

Limitation cases carry a `b1_scope`. Only `b1_scope="relational_expansion"`
cases are B1 A/B targets. `b1_scope="follow_up"` cases are valid non-blocking
improvements that are not minimum conditions for B.

Every case records: query, setup turns, expected intent/entities/context/sources/
answer/trust properties, actual values, per-stage evidence, sources, answer,
differences and measured latency/SQL/context metrics.

## Run

From the repository root:

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m benchmarks.relational_retrieval_baseline.run \
  --repetitions 3
```

Optional filters and output paths:

```bash
.venv/bin/python -m benchmarks.relational_retrieval_baseline.run \
  --case positive_spouse_role,ambiguous_shared_alias \
  --json /tmp/b0.json --markdown /tmp/b0.md

.venv/bin/python -m benchmarks.relational_retrieval_baseline.run --strict
```

`--strict` exits non-zero when there is an unexpected failure or B0 is not
ready. The default mode prints the result and exits zero so known limitations
never make CI fail artificially.

### New baseline tests

```bash
env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
  MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
  PYTHONDONTWRITEBYTECODE=1 \
  .venv/bin/python -m pytest benchmarks/relational_retrieval_baseline/tests \
  -q -p no:cacheprovider
```

These tests are outside `pyproject.toml`'s `testpaths = ["tests"]`, so they do
not change the default CI suite. The dedicated tests take ~6 s.

### Environment control note

Do **not** set `MEMO_TEST_DATABASE_URL=` (empty string). Pydantic parses it as
`""`, which is not `None`; the PostgreSQL-profile tests in
`tests/test_postgres_profile.py` use `is None` and would run on SQLite. Unset it
with `env -u MEMO_TEST_DATABASE_URL` as shown above. This is a pre-existing test
harness quirk, not a behavior change.

## Measured baseline (B0 snapshot)

Recorded on 2026-12-13 from `experiment/natural-conversation-demo` with Python
3.14.4, in-memory SQLite, the deterministic responder/embedder, and 3 fresh
conversations per case (96 measured turns).

| Metric | Value |
|---|---:|
| Cases | 32 |
| Supported cases | 25 |
| Known limitation cases | 7 |
| Supported case pass rate | 1.000 |
| Unexpected failures | 0 |
| Unexpected differences | 0 |
| Known differences | 39 |
| Intent accuracy (supported) | 1.000 |
| Resolution accuracy (supported) | 1.000 |
| Candidate accuracy (supported) | 1.000 |
| Ambiguity accuracy (supported) | 1.000 |
| Gap accuracy (supported) | 1.000 |
| Context-bucket/retrieval pass rate | 1.000 |
| Source-kind pass rate | 1.000 |
| Answer-expectation pass rate | 1.000 |
| Epistemic-label pass rate | 1.000 |
| Source validity | 1.000 |
| Withholding accuracy | 1.000 |
| Sensitive leaks | 0 |
| No-invention violations | 0 |
| Context within budget | 1.000 |
| Trust-check pass rate | 1.000 |

Measured distributions (96 turns):

| Series | mean | p50 | p95 | min | max |
|---|---:|---:|---:|---:|---:|
| Latency (ms) | 10.428 | 8.741 | 20.137 | 3.117 | 25.222 |
| SQL statements / turn | 13.042 | 11.000 | 21.000 | 5.000 | 23.000 |
| SQL SELECT / turn | 9.427 | 7.000 | 17.000 | 2.000 | 20.000 |
| SQL writes / turn | 3.615 | 4.000 | 4.000 | 2.000 | 6.000 |
| Context chars | 568.000 | 479.000 | 1532.000 | 347.000 | 1533.000 |
| Context items | 1.688 | 1.000 | 10.000 | 0.000 | 10.000 |
| Answer chars | 71.719 | 58.500 | 147.000 | 23.000 | 205.000 |
| Source count | 1.594 | 2.000 | 4.000 | 0.000 | 6.000 |

Latency varies slightly between runs; the SQL and context-size counts are
stable for this deterministic profile. Re-run the command above to refresh the
JSON/Markdown snapshot.

Retrieval calls observed across the measured turns: structured person retrieval
`12`, fact-scoped retrieval `5`, relationship role lookup `3`, semantic memory
search `4`.

These numbers are **measured in-process on SQLite** for this deterministic
profile. They are not production latency, PostgreSQL query plans, real-model
token counts or semantic quality scores.

## B0 acceptance criteria (all met)

The report evaluates these reproducibly. Each is machine-checkable in the JSON
`acceptance` section.

| Criterion | Threshold | Baseline |
|---|---|---:|
| `B0-SUPPORTED-PASS` | `supported_case_pass_rate >= 1.0` | 1.0 |
| `B0-NO-UNEXPECTED` | `unexpected_failures == 0` | 0 |
| `B0-INTENT` | `intent_accuracy_supported >= 1.0` | 1.0 |
| `B0-RESOLUTION` | `resolution_accuracy_supported >= 1.0` | 1.0 |
| `B0-CANDIDATES` | `candidate_accuracy_supported >= 1.0` | 1.0 |
| `B0-AMBIGUITY` | `ambiguity_accuracy_supported >= 1.0` | 1.0 |
| `B0-GAP` | `gap_accuracy_supported >= 1.0` | 1.0 |
| `B0-RETRIEVAL` | `context_kind_pass_rate >= 1.0` | 1.0 |
| `B0-EPISTEMIC` | `epistemic_label_pass_rate >= 1.0` | 1.0 |
| `B0-SOURCE-VALIDITY` | `source_validity_rate >= 1.0` | 1.0 |
| `B0-WITHHOLDING` | `withholding_accuracy >= 1.0` | 1.0 |
| `B0-SENSITIVE` | `sensitive_leak_count == 0` | 0 |
| `B0-NO-INVENTION` | `no_invention_violation_count == 0` | 0 |
| `B0-CONTEXT-BUDGET` | `context_within_budget_rate >= 1.0` | 1.0 |
| `B0-TRUST` | `trust_check_pass_rate >= 1.0` | 1.0 |

## B1 acceptance criteria: A vs B relational expansion

B1 is **only** the approved strategy: a typed, bounded, deterministic
relational expansion compared A vs B on cases A does not currently support. A
case may take **exactly one additional typed hop**, and only when the stored
data gives relational or participant semantics.

| Scenario | B1 case | A (B0) behavior | B1 requirement |
|---|---|---|---|
| person→relation→person (explicit) | `relation_expansion_explicit_relation_person` | `general_chat`, no sources | Resolve Carmen→`child_of`→María and answer María with the stored relation and epistemic label. |
| person→memory/event→participants | `relation_expansion_memory_participants` | `general_chat`, no sources | Resolve Antonio→memory participants→Paco/Francisco Navarro and keep the source epistemic kind `memory`. |
| person→related fact (relational semantics only) | `relation_expansion_related_fact` | answers the anchor's own move fact | Resolve Carmen→`child_of`→María, then answer María's verified `Alicante` residence fact. |

These cases are reported as `known_baseline_failure` with `met=false` in B0.
They never count as unexpected failures and never fail the suite.

B1 must also satisfy these cross-cutting criteria in the A/B comparison. They
are deferred in B0 because they describe B behavior, not current A behavior:

| Criterion | Requirement |
|---|---|
| `B1-NO-CYCLES-DUPLICATES` | Each person, relation, participant and fact is visited at most once; no cycles or duplicate context/source entries. |
| `B1-DEPTH-CANDIDATE-CONTEXT-LIMITS` | At most one extra relational hop, a bounded candidate set, and the B0 context char/item budget; deterministic truncation only. |
| `B1-QUERY-RELEVANCE` | Expanded items are relevant to the explicit query, not merely nearby stored data. |
| `B1-NO-SHARED-SOURCE-LINKS` | No relation or participant link from shared sources, shared index entries or shared categories alone. |
| `B1-TRUST-PRESERVATION` | Trust, ambiguity, sensitivity and provenance preserved absolutely: no pending/rejected expansion, no silent ambiguity collapse, no sensitive leak, valid cited sources. |
| `B1-LATENCY-REGRESSION` | B1 p95 must stay `<= 2x` the B0 p95 in the generated report. |
| `B1-SQL-REGRESSION` | B1 mean SQL statements must stay `<= 2x` the B0 mean. |
| `B1-POSTGRES` / `B1-REAL-LLM` | Deferred profiles unchanged. |

### Known B1 differences recorded by B0

- `relation_expansion_explicit_relation_person`: `¿Quién es la hija de Carmen?`
  stays `general_chat` with no sources.
- `relation_expansion_memory_participants`: `¿Con quién iba Antonio a pescar?`
  stays `general_chat` and returns no memory participants.
- `relation_expansion_related_fact`: `¿Dónde vive la hija de Carmen?` resolves
  Carmen and answers Carmen's own `Moved to Santa Pola` fact instead of María's
  `Alicante` residence.

## Follow-up work (not B1)

These are valid limitations but **not** minimum conditions for B, so they are
not B1 criteria. They remain known expected gaps with
`b1_scope="follow_up"` and should be proposed and scheduled separately:

- `limitation_unsupported_daughter_role`: role parser coverage for `mi hija`.
- `limitation_child_relation_gender`: `hijo de` vs `hija de` response grammar.
- `limitation_semantic_paraphrase`: Spanish paraphrase vs English memory.
- `limitation_person_query_provenance`: person-query provenance parity.

## Deferred tests: PostgreSQL and real LLM

These are documented in `acceptance.DEFERRED_TESTS` and reproduced in every
report. They are **not measured in B0**.

### PostgreSQL structured/relational profile

```bash
MEMO_TEST_DATABASE_URL=postgresql+psycopg://memo:memo@localhost:5432/memo_test \
  .venv/bin/python -m pytest \
  benchmarks/relational_retrieval_baseline/tests/test_deferred_profiles.py -q
```

This runs the structured/relational subset (no embedding-dependent semantic
cases) against a test database. The harness refuses external URLs unless the
database name contains `test`. The pgvector semantic path is covered by the
existing `tests/test_postgres_profile.py` and `tests/test_semantic_retriever.py`
profiles, because the B0 seed deliberately does not write embeddings.

### Real LLM responder

```bash
MEMO_BASELINE_LLM_BASE_URL=http://127.0.0.1:11434/v1 \
MEMO_BASELINE_LLM_MODEL=qwen2.5:7b-instruct \
  .venv/bin/python -m pytest \
  benchmarks/relational_retrieval_baseline/tests/test_deferred_profiles.py -q
```

The real-LLM test is currently a skipped placeholder. B1 must reuse the same
catalogue and check source validity, claim grounding, unsupported personal
claims and fail-closed fallback behavior.

## Measured vs not measurable

| Concern | Status | Why |
|---|---|---|
| Intent/resolution/retrieval/context/response/trust checks | measured | Observed on the real production pipeline over the seed/probe universe. |
| Latency | measured, narrow | In-process SQLite only; no network, STT/TTS, real provider or concurrency. |
| SQL count | measured, narrow | SQLite statement count, not PostgreSQL query plans; includes persistence writes. |
| Context size | measured, proxy | JSON character/item count over the responder context, not a model tokenizer. |
| Semantic relevance | not measured | The deterministic embedder is a placeholder, not a semantic model. |
| Real LLM generation/claim grounding | not measured | Deferred to the real-LLM profile. |
| PostgreSQL/pgvector behavior | not measured by default | Deferred; the default database is SQLite in-memory. |
| Production SLO/concurrency | not measured | Out of scope for an isolated single-process baseline. |

## Files

| File | Purpose |
|---|---|
| `cases.py` | 32 case definitions and expectations. |
| `fixtures.py` | Narrow isolated probe rows (Teresa, Rosa, Elena). |
| `instrumentation.py` | Observation-only service proxies, SQL counter, timer. |
| `harness.py` | Case execution, source validation, checks, aggregation, acceptance. |
| `metrics.py` | Percentiles, context size/digest, retrieval summaries. |
| `acceptance.py` | B0/B1 criteria and deferred profile metadata. |
| `report.py` | JSON and Markdown rendering. |
| `run.py` | CLI runner with safe process environment. |
| `tests/` | Catalogue, metrics, harness, isolation and deferred-profile tests. |
