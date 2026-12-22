# VF1-P1a missing-subject clarification

Status: implemented and published on `experiment/natural-conversation-demo` in the VF1-P1a commit containing this document, from HEAD `243508b98cae58b478ddf95677bfa44ddc79ce1b`. Pre-existing local changes in `app/llm/deterministic.py` and `app/llm/prompt_builder.py` and the untracked `recursos/` directory were preserved unchanged. No historical evaluation artifact, B3.2 corpus/seed/result/expectation, model, provider, migration, configuration or routing expansion was modified.

## Scope

When an existing pronoun, possessive or elliptical factual follow-up route is recognised but there is no valid dialogue subject, the protected flow emits the existing `clarify/missing_subject` contract instead of falling through to generic social copy.

Missing-subject detection, route reset, interpreter suppression and provisional-referent suppression apply only when `self._admission is not None`. Without admission, the legacy laboratory path keeps its exact historical behavior, including the provisional referent and prompt attachment.

The approved slice reuses only existing pieces:

- `IntentRouter.route_fact_follow_up`, `route_possessive_follow_up` and `route_pronoun_follow_up`.
- The existing `ConversationWindow` subject lookup (`last_fact_subject` / `last_resolved_person`) after protected window revalidation and `_authorized_person`.
- `AnswerContractBuildInput.missing_subject` and the existing renderer `clarify`/`missing_subject` copy (`¿De quién quieres saber ese dato?`).

No new structure, model, provider, migration, spell correction, general routing expansion or continuity-window expansion was added.

## Behavior

- In the protected flow (`self._admission is not None`), a recognised follow-up with no carried subject, an unauthorized/revoked subject, or only a provisional narrative referent no longer falls back to `Te escucho.` or a generic greeting. It emits one bounded missing-subject clarification with:
  - zero response sources,
  - zero candidate references,
  - no knowledge-gap creation,
  - no retrieval or entity resolution from the failed carry,
  - no interpreter override and no provisional-referent attachment.
- The historical route intent is preserved for the clarification turn (for these follow-up inputs the pre-existing route intent is `general_chat`), including the returned `ChatResult.intent` and persisted user/assistant message intents. The contract decision/reason is `clarify`/`missing_subject`.
- Higher-precedence behavior is unchanged by construction:
  - sensitive topics still produce the sensitive contract before missing-subject clarification,
  - pending ambiguity is not collapsed and ambiguous explicit lookups keep `ambiguous_person`,
  - explicit names continue to be routed by the normal router and are never stolen by the follow-up helpers,
  - revoked/unauthorized subjects are not recovered, including after an invalidation barrier,
  - provisional referents are never promoted to a dialogue subject.
- When a valid authorized dialogue subject exists, all three follow-up types keep their normal existing behavior (`fact_query` or `person_query`, subject sources and retrieval as before).

## Cases covered

Focused protected regression tests cover:

- `Cuéntame de su familia` after a record-level memory answer with no dialogue subject.
- `¿Y él?` after an unrelated topic change.
- `Háblame sobre su infancia.` after relationship/fact revocation invalidation.
- The same possessive, pronoun and elliptical factual requests when a valid subject exists.
- Next-turn explicit identification after the clarification (`Háblame de María`, `Háblame de Antonio`, `¿Quién es Javi?`).
- Pending ambiguity (`¿Quién era Paco?` followed by `¿Y él?`) with no candidate selection or leak.
- Sensitive-topic precedence (`Cuéntame de su familia` with a profile sensitive trigger matching `familia`).
- Provisional narrative referent boundary (`Marta, mi vecina...` followed by `Háblame sobre su infancia.`).
- Legacy admission-none baseline (`Marta, mi vecina...` followed by `Háblame sobre su infancia.` without `EvidenceAdmission`) keeps its exact historical provisional referent in context and prompt.
- Attempts to recover revoked data after the clarification remain fail-closed and leak neither values nor sources.
- No knowledge gaps are created by any missing-subject clarification.

## Implementation files

- `app/services/conversation.py` — under `self._admission is not None` only, detects a recognised follow-up route with no valid subject, clears route term/resolution metadata to prevent retrieval/gap side effects while preserving the historical intent, suppresses interpreter override and provisional attachment for that clarification, passes `missing_subject=True` to the existing contract builder, and keeps sensitive/ambiguity/explicit-name precedence. The admission-none legacy path bypasses all four changes.
- `tests/test_vf1_p1a_missing_subject_clarification.py` — focused protected regression tests plus the legacy admission-none provisional referent/prompt baseline test.
- `docs/vf1-p1a-missing-subject-clarification.md` — this document.

## Validation

- R1 pre-import gate: `.venv/bin/pytest --noconftest -o addopts="" -q tests/test_b4_2_isolation_r1.py` → **54 passed, 1 skipped** (opt-in disposable PostgreSQL unset).
- Focused pure/new tests (`test_vf1_p1a_missing_subject_clarification.py`, `test_intent_router.py`, `test_r3_2a_query_descriptor.py`, `test_r3_2a_normative_relevance.py`, `test_vf1_p0_temporal.py`) → **109 passed**.
- Protected focal tests (`test_conversation_contract_integration_r3_3c.py`, `test_conversation_contract_continuity_r3_4.py`, `test_authorized_admission_s3_3.py`, `test_fact_query.py`, `test_multiturn_conversation.py`, `test_conversation_lookup_boundary.py`) → **96 passed**.
- Legacy/protected admission-gating targeted run (`test_vf1_p1a_missing_subject_clarification.py`, `test_provisional_referent.py`, `test_conversation_contract_continuity_r3_4.py`, `test_conversation_contract_integration_r3_3c.py`) → **54 passed**.
- R1-gated contract suites run individually with `--noconftest -o addopts=""`:
  - `test_answer_contract_builder_r3.py` → **59 passed**
  - `test_answer_contract_r3_1c.py` → **43 passed**
  - `test_answer_contract_renderer_r3.py` → **58 passed**
  - `test_answer_contract_rewrite_r3.py` → **46 passed**
  - `test_memory_participant_projection_r3_1d.py` → **27 passed**
  - `test_memory_recall_r3_6.py` → **31 passed**
  - Total contract suites → **264 passed**.
- `test_conversation_continuity_port.py` → **21 passed, 1 failed**: `test_verifier_rejects_ungrounded_before_any_resolution` fails in the pre-existing base test double because `_RecordingResolver` lacks `resolve_with_records`; this is unrelated to VF1-P1a and was left untouched.
- Ruff check and Ruff format check passed on `app/services/conversation.py` and `tests/test_vf1_p1a_missing_subject_clarification.py`.
- `git diff --check` passed.

## VF1 isolated replay comparison

Replayed all 100 original VF1 interactions through the real isolated harness (`/tmp/opencode/p1a_vf1_eval.py`, disposable marker-bound pgvector PostgreSQL, `MEMO_R1_RUN_DISPOSABLE_PG=1`, zero responder calls, R1 pre-import gate passed, preloaded Memo/SQLAlchemy modules empty, temporary cwd/environment restored, container removed). Every returned source set matched persisted response sources.

Compared with the VF1-P0 raw baseline (`/tmp/opencode/vf1_final_raw.json`, HEAD `243508b`) after normalizing random run UUIDs, only three substantive turns changed (plus expected clock-minute variance in orientation answers):

| Turn | Message | Baseline | P1a replay |
|---|---|---|---|
| `conv1#8` | `Cuéntame de su familia` | social `Te escucho.` | `clarify/missing_subject` `¿De quién quieres saber ese dato?` |
| `conv2#15` | `¿Y él?` | social `Te escucho.` | `clarify/missing_subject` `¿De quién quieres saber ese dato?` |
| `conv5#8` | `Háblame sobre su infancia.` | social generic greeting | `clarify/missing_subject` `¿De quién quieres saber ese dato?` |

For all three changed turns: intent remains the historical `general_chat`; persisted intents are unchanged; sources remain zero; ambiguity remains absent; no gap is created; no revoked/unauthorized/provisional person or data appears. Continuity remains safe no-carry/barrier-blocked, and later explicit turns still establish or reuse their subjects normally. Naturalness improves from awkward non-responsive social fallback to a bounded clarification. Other turns, sources and continuity behavior are unchanged.

## B3.2 isolated comparison

Ran `scripts/b3_2_eval/run.py` in isolation with temporary outputs (`/tmp/opencode/p1a_b3_2_results.json`, `/tmp/opencode/p1a_b3_2.md`) and compared against the pre-P1a baseline (`/tmp/opencode/final_b3_2_results.json`).

- Corpus and seeds remain unchanged: `scripts/b3_2_eval/corpus.json` SHA-256 `cf394f8e86bc33cbde0d8111fc0ab3c6a20c025bebf196562141607e3e7ff37e`, `app/services/seed.py` SHA-256 `7e61b578888145113155a861c53e3db67cff389a41045de91c083b14ce8ca766`, `demo/natural_conversation/seed.py` SHA-256 `2bc43394c6c7f8bf6f5dcb6294b12e95f42643c791cf6110294e63c1bf6ee0f5`.
- Summary is unchanged: **20/32 scenarios passed, 52/67 turns passed**, identical non-passing scenario list, boundary checks passed.
- Only two substantive turns changed: `rf_continuity_revoke_hop` and `rf_continuity_revoke_fact` turn `Háblame sobre su infancia.` changed from generic greeting to `¿De quién quieres saber ese dato?`. Intent remains `general_chat`, so the frozen `intent_not: ["fact_query"]` expectation still passes; revoked names/values and sources remain absent. Historical corpus/results/docs were not modified.
- Expected clock-minute variance appears in `event_maria_sunday_then_orientation` orientation copy (`11:11` → `12:38`).
- No new deltas or scenario status changes were introduced.

## Limitations

- The behavior is implemented in the protected `ConversationService` contract path (`EvidenceAdmission`). Missing-subject detection/reset, interpreter suppression and provisional-referent suppression are explicitly gated on `self._admission is not None`; the legacy laboratory path without admission keeps its exact historical behavior, including provisional referent context/prompt attachment, as covered by regression.
- The clarification uses the existing generic renderer copy and does not attempt to answer from record-level memory participants or widen subject carry.
- Historical intent is preserved (for these inputs it remains `general_chat`); no historical B3.2/VF1 expectation or artifact was edited.

## Audit-ready status

- Scope audit: only `app/services/conversation.py`, the new focused test file and this document belong to VF1-P1a; pre-existing `app/llm/deterministic.py`, `app/llm/prompt_builder.py` and `recursos/` are preserved.
- No new structures/models/providers/migrations/spell correction/general routing/window expansion; published only in the VF1-P1a commit containing this document, with no deploy, PR or main change.
- Software Auditor checklist: PASS (scope containment, fail-closed missing-subject contract, no sources/candidates/gaps, precedence retained, no revoked/provisional recovery, admission-only gating preserving exact legacy admission-none provisional referent/prompt behavior, historical expectations/artifacts untouched, R1 isolation and evaluation evidence recorded).
