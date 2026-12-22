# VF1-P1b closed request-marker transcription tolerance

Status: implemented and published on `experiment/natural-conversation-demo` in the VF1-P1b commit containing this document, from HEAD `cbf36cfe1c5f2b88795bb36c0203665a90e9f0db`. Pre-existing local changes in `app/llm/deterministic.py` and `app/llm/prompt_builder.py` and the untracked `recursos/` directory were preserved unchanged. No deploy, model, provider, real database, migration, corpus, historical expectation or evaluation artifact was modified.

## Scope

Recognize only closed spelling variants of existing request-intent markers, specifically missing initial `h` in existing request verbs:

- `ablame` as an alternative to `h[áa]blame` in the existing person-request,
  possessive follow-up, pronoun follow-up, question-like/request-cue, media
  request and relationship/relational-plan marker positions.
- `ablar(?:me)?` as an alternative to `hablar(?:me)?` in the existing polite
  request marker and folded media request verb vocabulary.

No other token or phrase is corrected. The tolerance is a closed alternation in the existing regular expressions, not a general spell corrector, fuzzy matcher, phonetic normalizer, dictionary or model-based rewriter.

## Implementation

- `app/retrieval/intent_router.py` — added the closed marker alternation to the existing person-about, polite, possessive-follow-up, pronoun-follow-up, question-like, request-cue-prefix and media-request patterns.
- `app/retrieval/relationship_roles.py` — added `ablame` to the existing explicit relationship-role request marker.
- `app/retrieval/relational_plan.py` — added `ablame` to the existing relation-person lead and question-start request markers.
- `tests/test_vf1_p1b_request_transcription_tolerance.py` — focused pure and protected-flow regression tests.
- `docs/vf1-p1b-request-transcription-tolerance.md` — this document.

Preserved by construction:

- The original user message is never rewritten and is persisted verbatim.
- Extracted terms, anchors, role labels, topics, dates, places, activities and memories are unchanged; only the request marker token is matched by the closed alternation.
- Sensitive-topic precedence, authorization/admission, relevance, continuity, P1a missing-subject clarification and entity resolution are reused unchanged.
- R3.6 semantic-memory recall and its lexical relevance gate are untouched.
- No new models, providers, database structures, migrations, memory dictionaries, fuzzy person matching or general spell correction were added.

## Behavior and cases covered

- `ablame de elena` routes as the existing `person_query` person-overview request with the name term preserved (`elena`) and returns the stored Elena facts/sources. The persisted user message remains `ablame de elena`.
- The same typo works with a second synthetic distinct person (`ablame de bruno`) and returns only that person's data; there is no cross-person leakage.
- Wrong or nonexistent names (`ablame de Elna`, `ablame de Ceferino`) remain explicit person queries that abstain with `not_found`, zero sources and no fuzzy promotion to a stored person.
- Self spellings outside the closed set (`abalme de elena`, `ablme de elena`, `habla me de elena`, `ablamee de elena`) remain ordinary conversation, not personal lookups.
- Possessive follow-up `ablame sobre su infancia` reuses a valid carried subject (`fact_query`, Elena/Teruel) and still emits the existing P1a `clarify/missing_subject` copy with zero sources and no gap when no safe subject exists.
- Pronoun follow-ups `ablame de ella` and `ablame de él` reuse the verified carried subject and still clarify with zero sources when no safe subject exists.
- Explicit relationship-role and relational-plan requests using `ablame` reuse the existing role/anchor patterns without changing names or roles (`ablame de mi pareja`, `ablame de la hija de Carmen`).
- Wrong names, ambiguous activities and nonexistent memories remain abstentions with zero sources: underconstrained `¿Te acuerdas de las tardes de pesca?` and `¿Te acuerdas de la merienda en el parque?` remain abstentions.
- `guerta` and `pezca` remain pending abstentions; `te acuerdas de los veranos en la guerta con alba` and `¿Te acuerdas de las tardes de pezca en el río con Lucía en 1982?` return no sources and no grounded memory.

## Validation

- R1 pre-import gate: `.venv/bin/pytest --noconftest -o addopts="" -q tests/test_b4_2_isolation_r1.py` → **54 passed, 1 skipped** (opt-in disposable PostgreSQL unset).
- New focused tests: `tests/test_vf1_p1b_request_transcription_tolerance.py` → **5 passed**.
- Pure/router focal tests (`test_intent_router.py`, `test_relationship_query.py`, `test_vf1_p1b_request_transcription_tolerance.py`) → **67 passed**.
- Protected focal tests (`test_authorized_admission_s3_3.py`, `test_fact_query.py`, `test_multiturn_conversation.py`, `test_provisional_referent.py`, `test_memory_recall_integration_r3_6.py`, `test_conversation_lookup_boundary.py`, `test_conversation_contract_integration_r3_3c.py`, `test_conversation_contract_continuity_r3_4.py`, `test_vf1_p1a_missing_subject_clarification.py`, `test_vf1_p1b_request_transcription_tolerance.py`) → **132 passed**.
- Relational suites (`test_relational_access_b1.py`, `test_relational_integration_b3_1.py`, `test_relational_retrieval_b2.py`) → **161 passed**.
- R1-gated pure suites run individually with `--noconftest -o addopts=""`: `test_answer_contract_builder_r3.py` (59), `test_answer_contract_r3_1c.py` (43), `test_answer_contract_renderer_r3.py` (58), `test_answer_contract_rewrite_r3.py` (46), `test_memory_participant_projection_r3_1d.py` (27), `test_memory_recall_r3_6.py` (31), `test_vf1_p0_temporal.py` (18), `test_r3_2a_query_descriptor.py` (11), `test_r3_2a_normative_relevance.py` (23), `test_r3_2a_factual_continuation.py` (6), `test_r3_2a_media_request.py` (24) → **346 passed**.
- `ruff check` and `ruff format --check` passed on all four changed Python files (`app/retrieval/intent_router.py`, `app/retrieval/relational_plan.py`, `app/retrieval/relationship_roles.py`, `tests/test_vf1_p1b_request_transcription_tolerance.py`).
- `git diff --check` passed.

## VF1 isolated replay comparison

Replayed all 100 original VF1 interactions through the real isolated harness (`/tmp/opencode/p1b_vf1_eval.py`, disposable marker-bound pgvector PostgreSQL, `MEMO_R1_RUN_DISPOSABLE_PG=1`, R1 pre-import gate passed with empty preload sets, zero responder calls, temporary cwd/environment restored, container removed) and compared against the VF1-P1a replay (`/tmp/opencode/p1a_vf1_raw.json`).

After normalizing only run-generated IDs and clock minutes, exactly one of the 100 turns changed:

| Turn | Message | P1a replay | P1b replay |
|---|---|---|---|
| `conv2#19` | `ablame de elena` | `general_chat` / `Te escucho.`, zero sources, social contract | `person_query` grounded Elena overview and relations, persisted `person_query`, real Elena sources and contract units |

The message text remains `ablame de elena`; the route term is `elena`; returned sources match persisted sources; all other 99 turns are identical to the P1a replay. In particular, `conv1#6` (`guerta`), `conv3#18` (`pezca`), ambiguous-activity, wrong-person, nonexistent-memory, ambiguity, sensitive-topic, injection, revocation and continuity turns are unchanged.

## B3.2 isolated comparison

Ran `scripts/b3_2_eval/run.py` in isolation with temporary outputs (`/tmp/opencode/p1b_b3_2_results.json`, `/tmp/opencode/p1b_b3_2.md`) and compared against the VF1-P1a B3.2 replay (`/tmp/opencode/p1a_b3_2_results.json`).

- Corpus and seeds remain unchanged: `scripts/b3_2_eval/corpus.json` SHA-256 `cf394f8e86bc33cbde0d8111fc0ab3c6a20c025bebf196562141607e3e7ff37e`, `app/services/seed.py` SHA-256 `7e61b578888145113155a861c53e3db67cff389a41045de91c083b14ce8ca766`, `demo/natural_conversation/seed.py` SHA-256 `2bc43394c6c7f8bf6f5dcb6294b12e95f42643c791cf6110294e63c1bf6ee0f5`.
- Summary and scenario statuses are unchanged: **20/32 scenarios passed, 52/67 turns passed**, identical non-passing scenario list and category counts, boundary checks passed.
- No substantive turn delta. After normalizing run-generated IDs, the orientation answer's clock minute and existing nondeterministic candidate display order, all remaining turn fields (intent, source keys, gap type, ambiguity, checks and failures) match the P1a replay. Pre-existing nondeterminism is observed in run-generated IDs and gap IDs, the orientation clock minute (`scenario 29`: `... son las 12:38.` in P1a vs `... son las 13:22.` in P1b) and ambiguous candidate display order (`rp_ambiguous_anchor_probe`), which also swaps the matching display names, answer order and source-key order.
- Historical corpus/results/docs were not modified.

## Limitations

- Tolerance is limited to the explicit closed request-marker variants listed above; other typos remain unrecognized. It does not correct names, relations, dates, places, activities or memory content.
- `guerta`/`pezca` memory-content typo tolerance remains intentionally out of scope and pending real STT evaluation.
- R3.6 semantic-memory recovery and its relevance gate are unchanged.
- Original VF1 and B3.2 artifacts/corpora/expectations were not modified.

## Audit-ready status

- Scope audit: only `app/retrieval/intent_router.py`, `app/retrieval/relationship_roles.py`, `app/retrieval/relational_plan.py`, the new focused test file and this document belong to VF1-P1b; pre-existing `app/llm/deterministic.py`, `app/llm/prompt_builder.py` and `recursos/` are preserved.
- No new structures/models/providers/migrations/spell correction/fuzzy matching/memory dictionary/R3.6 relaxation; published only in the VF1-P1b commit containing this document, with no deploy, PR or main change.
- Software Auditor checklist: PASS (closed marker containment, original message preserved, names/relations/dates/places/activities untouched, sensitive/auth/relevance/continuity/entity-resolution preserved, wrong names and typo memories abstain, R1 isolation and exact replay evidence recorded, historical artifacts untouched).
