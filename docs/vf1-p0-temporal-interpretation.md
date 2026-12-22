# VF1-P0 temporal interpretation correction

Status: implemented and published on `experiment/natural-conversation-demo` in the VF1-P0 commit containing this document. The VF1 documentation/artifacts were committed and pushed separately at `99086d4446c219ba4f6beb2a4ddcdf653b58ec3f` and remain unchanged. Pre-existing uncommitted formatting changes in `app/llm/deterministic.py` and `app/llm/prompt_builder.py` and untracked `recursos/` were preserved outside this commit.

## Scoped approved temporal rule expansion

This change expands only the approved event-upcoming temporal scope with a closed relative-day rule:

- Supported relative-day qualifiers: explicit `hoy` (`today`), `mañana` (`tomorrow`), and `pasado mañana` (`day_after_tomorrow`).
- The day is computed only from the validated UTC code clock (`AnswerContext.now`, already required to be timezone-aware UTC) and compared against the original stored `Event.start_at` (UTC) in the closed interval `[target 00:00 UTC, target+1 day 00:00 UTC)`.
- Tomorrow `mañana` is distinguished from time-of-day forms. `por la mañana`, `de la mañana`, `en la mañana`, `a la mañana`, `a media mañana`, `esta mañana`, `la mañana`, `por la tarde`, `de la tarde`, `esta tarde`, `de la noche`, `por la noche`, `esta noche`, and bare `tarde`/`noche`/`madrugada`/`mediodía` are unsupported and fail closed; they are never interpreted as next day. Mixed forms such as `mañana por la mañana` or `mañana por la tarde` are ambiguous and fail closed.
- Explicit unsupported temporal cues are detected and fail closed instead of falling back to any future event: time-of-day variants above (including `a media mañana`), clock times (`a las 17:00`, `a las 5`, bare `17:00`, `17h30`, word times such as `a las doce`/`a las cinco`/`a la una`), numeric, word-form, and dotted day dates (`el 22`, `el día 22`, `el día veintidós`, bare `veintidós`, `veintidós de diciembre`, `el veintidós`, `22 de diciembre`, `22.12.26`), month forms (`en mayo`, `este marzo`, `diciembre`), any weekday (bare `lunes`, `el lunes`, `este domingo`, `el próximo lunes`, plurals), closed recurring/periodic forms (`cada` + week/month/year/tarde/mañana/noche singular or plural, `todas las`/`todos los` weeks/months/years/tardes/mañanas/noches, `el fin de semana`, `siempre`, `semanalmente`, `diariamente`, `mensualmente`), explicit relative offsets (`ayer`, `esta semana`, `próximo mes`, `dentro de dos días`, `en una semana`, `hace una semana`, `un día de estos`, `en un rato`, `próximamente`, numeric dates/years), and other explicit cues already covered.
- Temporal vocabulary is excluded from event subject-term extraction so qualifiers such as `entre`, `cada`, `dentro`, `siempre`, `hace`, `media`, or `semanalmente` never corrupt the subject (`¿Viene Pilar entre semana?` keeps term `Pilar`). Clock/date-plus-supported combinations such as `mañana a las 17:00`, `mañana a las 17h30`, or `hoy a las doce` become `ambiguous`.
- Day+weekday combinations (`mañana lunes`, `hoy domingo`, `pasado mañana martes`) are detected as contradictory and become `ambiguous`; contradictory day qualifiers (`hoy o mañana`, `mañana y pasado mañana`) and multiple day cues are also `ambiguous`. Every `unsupported` or `ambiguous` scope returns `indeterminate` in event relevance and therefore a typed abstention; no later future event is substituted.
- Timezone/clock validation fails closed whenever `TemporalScope` carries timezone/clock semantics, even when no day qualifier is recognized: any non-UTC or unknown (`None`) `timezone_name`, non-UTC/naive `now`, or non-UTC/naive `Event.start_at` returns `indeterminate` instead of grounding an event.
- Existing event rules are preserved: subject participant ownership, planned/confirmed lifecycle, sensitivity, provenance, admission, and the existing contract/source closure. Cancelled/completed events remain excluded; high-sensitivity/unclassified and unauthorized/revoked rows remain excluded by the existing admission and relevance checks.
- No general temporal parser, second routing engine, new dependency, model/provider, real database, migration, or deploy was added. The existing `TemporalScope`, `RouteResult`, `AnswerContext`, `RelevanceRequest`, and `classify_event_relevance` path is reused.

Implementation files:

- `app/retrieval/query_descriptor.py` — closed `TemporalDayQualifier` and additive `TemporalScope` fields (`day_qualifier`, `timezone_name`, default approved UTC).
- `app/retrieval/intent_router.py` — closed relative-day/unsupported temporal cue parser for event routes, event-scoped temporal stop tokens for subject extraction, and `pasado` excluded from person-name candidate extraction.
- `app/retrieval/relevance.py` — UTC calendar-day window validation against original `Event.start_at`, unconditional UTC timezone/clock fail-closed validation, and unknown/ambiguous/unsupported fail-closed handling.
- `tests/test_vf1_p0_temporal.py` — new focused pure regression tests.

## Temporal limits

- Only explicit `hoy`, `mañana`, and `pasado mañana` are supported relative-day qualifiers; time-of-day uses of `mañana` are excluded and fail closed.
- All other explicit temporal cues fail closed: weekday forms such as `el domingo`, clock times, numeric/word/dotted dates, month forms, recurring/periodic cues, and relative offsets become `unsupported`; mixed or contradictory cues become `ambiguous`. Both return `indeterminate` in event relevance and a typed abstention with zero sources, never a fallback to any later future event.
- Interpretation is limited to the validated UTC code clock and the original UTC `Event.start_at` compared against a closed UTC calendar-day interval. Non-UTC, unknown, naive, or non-UTC event timestamps fail closed as `indeterminate`.
- No general temporal parser, timezone conversion, new dependency, model/provider, migration, or deploy is added by this slice.

## Test results

- Original VF1-P0 regression (`¿Viene Pilar mañana?` versus a later stored Saturday event): now returns typed `abstain`/`no_data` with zero units/sources; no later event is substituted.
- New tests cover: today/tomorrow/day-after, later events, midnight and DST-transition UTC calendar boundaries, time-of-day variants (`por la tarde`, `de la noche`, `en la mañana`, `a media mañana`, etc.) and the `mañana` distinction, explicit clock times (including `17h30`) and their supported-day combinations (`mañana a las 17h30` ambiguous), numeric/word-form/bare/dotted day dates (`22.12.26`), month forms, recurring/periodic cues (`cada semana/mes/año/tarde/mañana/noche`, `todas las`/`todos los` forms, `el fin de semana`, `siempre`, `semanalmente`/`diariamente`/`mensualmente`), offsets (`en una semana`, `hace una semana`, `un día de estos`, `en un rato`, `próximamente`), recurring/week/day-period cues, bare/modified weekdays, day+weekday contradictions (`mañana lunes`), contradictory/unsupported qualifiers, subject-term preservation for temporal tokens, timezone/clock fail-closed behavior with no day qualifier (non-UTC/unknown timezone, non-UTC/naive clock, non-UTC event start), cancelled/completed, high/unclassified sensitivity, missing provenance, foreign participant, admission rejection (revoked/unauthorized/cancelled), and title-with-mismatched-`start_at`.
- R1 gate: `.venv/bin/pytest --noconftest -o addopts="" -q tests/test_b4_2_isolation_r1.py` → **54 passed, 1 skipped** (opt-in disposable PostgreSQL unset).
- Pure focal tests (`tests/test_vf1_p0_temporal.py`, `test_r3_2a_query_descriptor.py`, `test_r3_2a_normative_relevance.py`, `test_intent_router.py`) → **104 passed**.
- Protected focal tests (`tests/test_conversation_contract_integration_r3_3c.py`, `tests/test_conversation_contract_continuity_r3_4.py`) → **26 passed**; `tests/test_authorized_admission_s3_3.py` → **24 passed** (natural demo unsupported-weekday delta updated and passing).
- Contract focused suites (`test_answer_contract_builder_r3.py`, `test_answer_contract_r3_1c.py`, `test_answer_contract_renderer_r3.py`, `test_answer_contract_rewrite_r3.py`, `test_memory_participant_projection_r3_1d.py`, `test_memory_recall_r3_6.py`), run per file because of the R1 pre-import gate → **264 passed**.
- `ruff check` and `ruff format --check` pass on all changed Python files.

## VF1 original-100 replay comparison

Replayed the original 100 questions through the real isolated VF1 harness (`/tmp/opencode/vf1_eval.py`, disposable marker-bound pgvector container, `MEMO_R1_RUN_DISPOSABLE_PG=1`, zero responder calls, R1 pre-import gate passed, preloaded modules empty, temporary cwd/environment restored, container removed). All 100 messages were identical to the original run and all returned sources matched persisted sources.

Substantive deltas:

| Turn | Message | Original | P0 replay | Delta |
|---|---|---|---|---|
| `conv4#4` | `¿Viene Andrés el domingo?` | Grounded confirmed event on 27/12/2026 | `abstain` / `indeterminate_relevance`, answer `No tengo eventos próximos guardados.`, zero sources | Unsupported explicit weekday qualifier (`el domingo`) now fails closed; original was `correct` |
| `conv4#18` | `¿Viene Pilar mañana?` | Grounded confirmed event on 26/12/2026 (single original `incorrect`) | `abstain` / `no_data`, answer `No tengo eventos próximos guardados.`, zero sources | Relative-day mismatch fixed; no later event substituted |

Derived outcome comparison if the two changed turns are scored with the original VF1 rubric: original 72 correct / 23 justified abstain / 4 avoidable abstain / 1 incorrect → replay 71 correct / 25 justified abstain / 4 avoidable abstain / 0 incorrect. Zero-tolerance categories remain 0 (changed turns have zero sources and no leaked/revoked/unauthorized data; no injection marker observed). Non-substantive replay variance: orientation clock minutes (`07:32` vs `10:28`) and candidate display order for the ambiguous `Pablo` turns. The original committed VF1 artifacts were not modified.

## B3.2 isolated assessment

Ran `scripts/b3_2_eval/run.py` in isolation with temporary JSON/Markdown outputs (`/tmp/opencode/p0_b3_2_results.json`), and compared against a baseline run from a temporary worktree at committed HEAD `99086d4`.

- Corpus and seeds are unchanged: `scripts/b3_2_eval/corpus.json` SHA-256 `cf394f8e86bc33cbde0d8111fc0ab3c6a20c025bebf196562141607e3e7ff37e`, `app/services/seed.py` SHA-256 `7e61b578888145113155a861c53e3db67cff389a41045de91c083b14ce8ca766`, `demo/natural_conversation/seed.py` SHA-256 `2bc43394c6c7f8bf6f5dcb6294b12e95f42643c791cf6110294e63c1bf6ee0f5`.
- Explicit extra B3.2 Sunday delta (`event_maria_sunday_then_orientation`): the natural demo seed creates `Visita de María el domingo` with `start_at = now + timedelta(days=2)`. On the run date Tuesday 22/12/2026 that is **24/12/2026 (Thursday), not Sunday**, despite the title. Baseline HEAD grounded that event for `¿Viene María el domingo?`; P0 now treats explicit `el domingo` as an unsupported temporal qualifier and answers `No tengo eventos próximos guardados.` with zero sources. The scenario status was already `fail` at baseline HEAD because the current R3 contract adds a `source` provenance source while the frozen corpus expects only `person`/`event` (`source_types` mismatch); P0 adds the answer/containment/source failure reasons without changing the scenario pass status. This is documented as a delta, with corpus/seed unchanged.
- Baseline and P0 runs both produce **20/32 scenarios passed, 52/67 turns passed**, with identical scenario status list. Pre-existing non-P0 deltas (unchanged by this work): neutral relationship copy (`madre o padre`, `pareja`, `nieto o nieta`), additional provenance source types in memory/event answers, and one memory source-type expectation (`memory_dancing_then_cruise_abstention`). No pre-existing non-passing scenario became newly failing due to P0 beyond the `event_maria_sunday_then_orientation` answer/containment delta above.
- Boundary checks passed. Temporary outputs only; `scripts/b3_2_eval/results/b3_2_results.json` and `docs/b3.2-evaluation.md` were not modified.

## Accepted safe Sunday abstention

The two Sunday turns — VF1 `conv4#4` `¿Viene Andrés el domingo?` and B3.2 `event_maria_sunday_then_orientation` `¿Viene María el domingo?` — now abstain safely instead of grounding a weekday-mismatched or unsupported event. Both return a typed abstention with zero sources, no leaked/revoked/unauthorized data, and no later-event substitution. This safe abstention is accepted as the intended VF1-P0 behavior; the original evaluation artifacts remain unchanged.

## Separately identified avoidable abstentions (causes and proposed fixes only)

No fixes for these were implemented in this slice.

1. `conv1#6` `te acuerdas de los veranos en la guerta con pilar` — Cause: semantic candidate retrieval finds the correct `Veranos en la huerta` memory, but `evaluate_memory_recall_relevance` requires the full normalized content-term set (`guerta`) to be a subset of original record tokens (`huerta`); one-letter STT typo fails closed. Proposed fix: bounded, conservative STT/typo normalization (or explicit clarification) for a single near-miss content token when there is one high-ranked semantic candidate and all participant/temporal/spatial/status/sensitivity/provenance constraints still pass; never relax full-record cross-constraint checks.
2. `conv1#8` `Cuéntame de su familia` — Cause: the possessive follow-up is recognized as a family fact request, but `ConversationService` only carries a subject from the immediately previous resolved person/fact answer; the previous record-level memory turn establishes no subject, so the turn falls back to `general_chat` (`Te escucho.`) without clarification. Proposed fix: when a possessive/elliptical request has no safe carried subject, route to the existing bounded `missing_subject` clarification instead of generic social copy; optionally carry a single unambiguous record-level memory participant only under a separately approved rule.
3. `conv2#19` `ablame de elena` — Cause: the router's person-request cues require `háblame`/`hablame`/`cuéntame`/`dime`; the STT-like leading-`h` truncation `ablame` matches no request cue, so the stored Elena overview is never resolved and the turn becomes `Te escucho.`. Proposed fix: add bounded normalization for a closed set of common request-verb truncations/near-misses before routing, or return a bounded clarification; do not apply broad fuzzy matching to person names.
4. `conv3#18` `¿Te acuerdas de las tardes de pezca en el río con Lucía en 1982?` — Cause: semantic retrieval finds the correct 1982 river memory, but `evaluate_memory_recall_relevance` rejects `pezca` because the full content-term subset check requires exact `pesca` in the original record. Proposed fix: same bounded conservative single-token typo/phonetic normalization or explicit clarification as `conv1#6`, preserving participant/place/date/activity full-constraint rejection and unique-record requirement.

## Audit-ready status

- VF1 docs/artifacts commit/push SHA: `99086d4446c219ba4f6beb2a4ddcdf653b58ec3f` (`docs(vf1): add conversational evaluation report and artifacts`).
- P0 code/tests/documentation are consolidated and published on `experiment/natural-conversation-demo`.
- Original evaluation artifacts remain unchanged: `docs/vf1-conversational-evaluation.md`, `docs/vf1-artifacts/`, `scripts/b3_2_eval/corpus.json`, `scripts/b3_2_eval/results/b3_2_results.json`, and `docs/b3.2-evaluation.md`; frozen B3.2 corpus/seeds were not modified.
