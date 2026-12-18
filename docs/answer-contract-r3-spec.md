# AnswerContract R3 technical specification

Status: definitive English technical specification. **No implementation, tests, configuration, migrations, runtime services, dependencies, or commits are authorized by this document.** It records the approved R2 architectural decisions and the R3 contract that follows from them.

## Scope and constraints

This specification defines the minimal contract layer needed after B4.2 to separate authorization, relevance, ownership, confidence, factual content, expression, abstention, and continuity. It reuses existing Memo components and contracts; it does not introduce a second retrieval pipeline, a second policy system, or a second persistence model.

Hard constraints:

- No database schema or migration changes.
- No new production dependencies, services, models, or provider adoption.
- No production adoption of free-generation responders, interpreters, or calibrated semantic relevance thresholds.
- No change to existing user-facing language policy (Spanish copy), API request/response shapes, or persisted source semantics.
- Existing product behavior outside the contract boundary remains compatible unless a documented invariant requires a safer fail-closed result.
- Constrained factual rewrite remains experimental and disabled for production by default.
- **Execution of any implementation, test, evaluation, or runtime verification requires R1 isolation validation to pass first.** R1 must validate the execution boundary before app/database imports and before any database/model call: disposable database target assertion (explicit host/port/database/container), no ambient or default database fallback, environment and temporary working directory configured before import, loopback-only runtime/model access, and cleanup evidence. This requirement follows directly from the B4.2 harness import-order/connection incident in `docs/b4.2-isolation-incident.md`; it is a gate, not an optional check.

## Approved R2 decisions incorporated verbatim in intent

1. Retrieval, authorization, relevance, ownership, confidence, and linguistic expression are separated.
2. The response contract is constructed in code.
3. Sources derive exclusively from validated evidence and required dependencies.
4. Abstention is typed.
5. Fallback has no access to the original `AnswerContext`.
6. Continuity is derived from the contract.
7. Existing components are reused.
8. No migrations, new dependencies, services, or additional models.
9. Free generation is not approved for production.
10. Ownership comes from original records, never from the general subject of `AnswerContext`.
11. Relevance has exactly three states: `relevant`, `irrelevant`, `indeterminate`; only `relevant` may enable personal claims.
12. `fact_matches_topic` and `activity_matches_memory` are reused within their demonstrated limits; lexical matching is not presented as universal semantic relevance.
13. Contract decisions are a minimal closed set: grounded, abstain, clarify, social, sensitive.
14. Existing policies are preserved; user-authored claims never become confirmed knowledge.
15. The contract is immutable after construction; expression/rewrite cannot alter units, sources, subjects, or decisions.
16. Continuity dependencies are explicit and revocable.

## Core model

### Immutable `AnswerContract`

`AnswerContract` is an immutable internal domain value built in code once per assistant turn. After construction it is a closed, self-contained description of what an answer may and may not say.

Required properties (names are illustrative; semantics are normative):

| Field | Requirements |
|---|---|
| `decision` | One value from the closed decision enum. No other decision may be emitted. |
| `reason` | Typed reason code supporting the decision, including abstention/clarification subtypes. |
| `subject` | Optional verified subject reference with identity/display data needed for expression. Never inferred from `AnswerContext.person` alone for evidence ownership. |
| `units` | Immutable tuple of validated, claimable evidence units only. Each unit carries kind, stable entity reference, claim content, confidence/epistemic kind, status, provenance, ownership, relevance state, and sensitivity handling. |
| `candidates` | Immutable tuple of validated candidate references for clarification decisions only. |
| `dependencies` | Immutable tuple of all entities/sources required to support any claim, continuity carry, or later revocation check. |
| `source_refs` | Immutable ordered tuple of truthful `ResponseSourceRef`-compatible references derived from units, dependencies, and decision. Never supplied by a responder. |
| `sensitivity` | Immutable sensitivity outcome: explicit requested topic state, generic/redirect copy inputs, and blocked-topic suppression information needed by expression. |
| `continuity` | Immutable contract-derived carry policy: whether this answer may establish a subject, pending candidates, or topic continuation, and which dependency closure must remain authorized. |
| `expression_allowed` | Immutable allowlist of expression modes permitted for this contract (deterministic, constrained rewrite, or explicitly experimental provider adaptation). Production defaults exclude free generation. |
| `now` | Code-provided UTC clock where relevant. |

Immutability requirements:

- Use frozen value types and immutable collections (`tuple`, `frozenset`, read-only mappings) throughout; no mutable lists/dicts/sets reachable from the contract.
- No internal mutation after construction, including by renderers, rewrite adapters, validators, or fallback.
- Expression receives a read-only view or the frozen value; it cannot change units, sources, subjects, relevance states, confidence, ownership, decision, reason, dependencies, or continuity policy.
- Any mutable output from an expression layer is new text only. If validation fails, the contract is unchanged and the fallback renders from that same contract.

### Closed decision set

The closed enum is exactly:

| Decision | Meaning | Claim/source permissions |
|---|---|---|
| `grounded` | Answer is supported by validated evidence or the code-provided clock and satisfies relevance/ownership/confidence rules. | May state personal claims only from `units` with relevance `relevant` and verified ownership. Sources are only contract-derived units/dependencies. Probable items remain explicitly uncertain; memories remain memories; events keep their status; media is metadata-only. |
| `abstain` | No claim is justified: no data, not found, irrelevant/indeterminate evidence, unverified ownership, unavailable/unauthorized access, revoked dependency, or unsupported answer class. | No personal claims. Typed reason is required. Sources may include only an authorized verified subject where an existing continuity policy requires it; never irrelevant, indeterminate, unauthorized, or unsupported evidence. |
| `clarify` | The turn requires disambiguation or clarification before any claim: several person candidates, provisional-referent identity conflict, missing required subject, or unintelligible input. | No personal claims, no arbitrary candidate selection. Only validated candidate references are allowed for ambiguity clarification. Clarification copy cannot introduce facts. |
| `social` | Non-personal conversational turn: greeting, thanks, farewell, acknowledgement, general chat, or no stored-data social response. | No personal claims, no stored-data sources, no inferred biography, no shared history, no physical/companion claims. User-authored text remains unverified and never becomes confirmed knowledge. |
| `sensitive` | The person explicitly raised a configured sensitive topic and the careful non-inventive policy applies. | No high-sensitivity or blocked evidence, no stored claims, no blocked-topic leakage. Preserve existing careful acknowledgement, non-initiation, generic handling, and redirect behavior. |

Unknown/unrecognized decision is impossible by type; construction failure or an unclassifiable turn must fail closed to `abstain` or `clarify` according to the turn, never to `grounded`.

Decision precedence (normative): sensitive → clarify (when ambiguity/identity conflict/missing subject is actionable) → social for conversational turns → grounded when validated evidence/clock is claimable → abstain. An `orientation_query` is `grounded` using the code-provided clock, not a personal evidence claim.

### Evidence unit, ownership, relevance, confidence

Each evidence unit must preserve the original record kind and structure. Ownership must come from the original stored record and its relations, never from the general subject of `AnswerContext`.

| Evidence kind | Ownership source (original record) | Required distinctions |
|---|---|---|
| Fact | `Fact.subject_person_id`; `Fact.related_person_id` is a target/reference, never the subject owner by implication. | Verify the queried/claimed subject matches `subject_person_id`; relational fact links preserve both roles and orientation; status and epistemic kind preserved. |
| Relationship | `Relationship.person_a_id`, `Relationship.person_b_id`, stored `relationship_type`, and oriented projection. | Both endpoints are explicit; orientation is preserved, including inversion from the other endpoint; never collapse a two-person relation into a single unqualified owner. |
| Memory | `MemoryPerson` participant rows (multiple allowed, roles preserved) plus the memory record. | Do not force a unique owner. Preserve the participant set/roles; a memory referenced by an anchor does not prove exclusive ownership by that anchor. |
| Event | `EventPerson` participant rows (multiple allowed, roles preserved) plus the event record. | Do not force a unique owner; preserve status, time, and participant roles. |
| Media | `MediaPerson` rows (multiple allowed, `is_primary` preserved) plus media metadata and linked records where relevant. | Do not force a unique owner; metadata only, never image interpretation. |

Additional ownership rules:

- Multi-structured evidence keeps a structured ownership projection (owner set, participants, endpoints, roles, or reference target); it must not be flattened into one owner.
- A claim about a target person requires that target to occupy the required ownership role in the source record (for example fact subject, oriented relationship endpoint, or an admitted participant where the claim is about participation). Sharing a name, lexical tokens, or an `AnswerContext.person` is never proof.
- The general `AnswerContext.person` may be used for routing and display context, but it must not supply ownership for an evidence unit.
- Missing or ambiguous original-record ownership makes the unit ineligible for personal claims (at most `indeterminate`/abstained).

### Relevance model

Relevance is a closed three-state classification per candidate evidence item:

| State | Meaning | Effect |
|---|---|---|
| `relevant` | A positive, permitted deterministic signal establishes the item answers the current request with valid ownership and scope. | May enable personal claims if all other invariants hold. |
| `irrelevant` | The item is demonstrably outside the requested scope/topic/target (for example explicit scope mismatch, wrong target ownership, or a deterministic negative rule). | Cannot enable claims and cannot be rendered by fallback. |
| `indeterminate` | Relevance cannot be established safely (unknown paraphrase, ambiguity, low/uncalibrated semantic similarity, missing predicate, lexical non-match without a proven negative). | Cannot enable personal claims or fallback evidence; fail closed to typed abstention when no other evidence is relevant. |

Reuse rules and limits:

- Reuse `fact_matches_topic` for fact-family scope where its existing vocabulary and rules apply.
- Reuse `activity_matches_memory` for memory-participant activity relevance where its existing conservative token-subset rule applies.
- Semantic retrieval scores alone do not establish production `relevant` while no production relevance model/threshold is approved (B4.1/B4.2). A semantic hit without a permitted positive deterministic relevance signal is `indeterminate`.
- Explicit continuation from a previously validated contract dependency may be revalidated as relevant only when the dependency still authorizes and the current request matches the carried subject/topic under existing narrow continuity rules; it is not a license for general semantic matching.
- Lexical matching is not universal semantic relevance. Document and test its demonstrated limits: synonyms, morphological variants outside the existing rules, negation/antonym handling, paraphrases, pronouns, and pragmatic implication may be missed and must yield `indeterminate` or existing conservative policy results, not fabricated relevance.
- Only `relevant` units may become claimable grounded units. `irrelevant` and `indeterminate` units are excluded from expression and fallback evidence. Their classification reason may be retained only as non-citable audit metadata in the contract, never as text/source material for answers.

### Confidence and epistemic preservation

- Preserve existing `EpistemicKind` (`verified_fact`, `probable_fact`, `memory`) and record statuses (fact/relationship answerability, memory/event lifecycle, event planned/confirmed, media metadata-only) exactly through contract construction and rendering.
- Contract construction may downgrade certainty (for example a probable relationship path makes a fact answer probable) only where existing policy already does; it may never upgrade probable/memory/planned data to verified/completed.
- Preserve provenance labels and source types; never infer missing provenance.
- Sensitivity and admission decisions are finalized before units enter the contract; expression cannot widen them.

## Exact construction point

The contract is constructed once per assistant turn **after** routing/resolution, retrieval, authorization/admission, sensitivity evaluation, and relevance/ownership evaluation, and **before** any expression, rewrite, provider call, or fallback rendering.

Concretely, in the existing `ConversationService` turn flow the construction boundary sits at the answer boundary immediately after the final `AnswerContext` (and its original-record evidence metadata) is produced and policy-filtered, and before the existing responder/`_respond` step or any fixed service answer. It covers every assistant outcome, including normal person/fact/memory/event/orientation/relationship/relational turns, ambiguity and identity-conflict turns, accepted-offer continuations (including the no-stored-data fail-closed path), and social/sensitive turns. Service shortcuts must not bypass contract construction; they become contract decisions (`clarify`, `abstain`, `social`, `sensitive`) at the same boundary.

The builder must consume:

1. the existing authorized `AnswerContext` for intent/term/resolution/clock/display and policy flags;
2. the original-record evidence needed for ownership/relevance/provenance (or additive immutable metadata populated by `ContextBuilder` from those records);
3. current authorization/admission decisions and sensitivity policy results; and
4. existing narrow continuity inputs from the revalidated conversation window.

No responder or fallback may construct, extend, or re-interpret the contract. No second retrieval or policy evaluation may be added in the expression layer.

## Component responsibilities

| Component | Responsibility | Not responsible for |
|---|---|---|
| Intent router / interpreter verifier / resolver | Route and resolve the turn; verified interpreter route remains a hint only. | Answering, ownership, relevance authority, sources. |
| Retrieval (`StructuredRetriever`, `SemanticRetriever`, `RelationalRetriever`/adapter) | Fetch candidate authorized records and relational paths using existing scope/limits. | Declaring relevance or ownership from context subject; emitting answer text. |
| `EvidenceAdmission` / authorized scope / sensitivity policies | Enforce authorization, re-admission, sensitivity filtering, non-initiation, and source revalidation. | Defining the closed answer decision or expression. |
| `ContextBuilder` + existing item types | Build the authorized `AnswerContext`; additively carry immutable original-record ownership metadata without breaking existing consumers. | Inferring ownership from `AnswerContext.person`; mutating policies. |
| Trust policies (`app/policies/trust.py`) | Preserve answerable statuses, epistemic kinds, sensitivity filtering. | Duplicating relevance/ownership logic. |
| `fact_matches_topic`, `activity_matches_memory` | Provide existing deterministic relevance signals within demonstrated limits. | Universal semantic relevance claims. |
| `AnswerContractBuilder` (new, code-built) | At the exact construction point, classify relevance/ownership, select the closed decision, filter units, derive dependencies/sources/continuity, and freeze the contract. | Retrieval, persistence, rendering, provider calls. |
| Contract deterministic renderer (adapting existing `DeterministicResponder`) | Render grounded units/decisions truthfully from the contract alone; typed abstain/clarify/social/sensitive copy. | Reading `AnswerContext`, raw records, or unvalidated context items. |
| Contract-only fallback | Render a safe response from the frozen contract only. | Accessing original `AnswerContext`, retrieval repositories, raw records, rejected/indeterminate items, or message/history as evidence. |
| Experimental constrained rewriter (adapting `FactualRewriteResponder`) | Opt-in restyling of eligible deterministic drafts with lexical equivalence checks and source preservation. | Receiving raw context/history/user message/source ids; changing decision/units/sources/subjects; running in production by default. |
| Existing responder/provider seam | Receives contract-rendered allowed context only; free generation remains non-production and disabled. | Raw `AnswerContext`, ownership/relevance authority, source invention. |
| `ConversationService` | Orchestrate the turn, call contract construction, call expression/fallback, normalize response sources, persist response/sources/dependencies, revalidate window. | Bypassing contract; letting expression mutate contract state. |
| Conversation window/repository and `stored_sources_authorized` | Persisted continuity/revocation from response sources; existing narrow carry rules. | Reading transcript text as continuity authority. |

## Data flow

1. **Input and policy prefix**: load authorized profile, evaluate configured sensitive topics, determine positive-topic offer eligibility; load bounded continuity window and revalidate persisted sources against fresh admission (`_revalidate_window`/`stored_sources_authorized`). User message and history remain untrusted text.
2. **Routing and retrieval**: route intent, verify optional interpreter hint, resolve persons, retrieve candidates with existing structured/semantic/relational/relational-adapter paths and admission/sensitivity filters. Provisional referent remains an unverified conversation-only projection.
3. **Context assembly**: `ContextBuilder` produces the existing `AnswerContext`; immutable original-record ownership/relevance metadata is attached additively for each evidence item. No ownership is inferred from `AnswerContext.person`.
4. **Contract construction** (exact boundary above): evaluate relevance (`relevant`/`irrelevant`/`indeterminate`), verify original-record ownership and target role, preserve confidence/provenance/sensitivity, select closed decision with precedence, retain only claimable units and required dependencies, derive source references and continuity policy, freeze `AnswerContract`.
5. **Expression**:
   - Deterministic renderer renders grounded units or typed non-grounded copy strictly from the contract.
   - Optional experimental constrained rewrite may see only the rendered draft (no context/history/message/ids) and must pass existing lexical equivalence/preservation checks; accepted text keeps contract-derived sources object-for-object.
   - Any future provider expression is non-production and must validate output against the contract; free generation is not approved.
   - On any expression error/rejection, use the contract-only fallback; never fall back to raw `AnswerContext`.
6. **Validation and normalization**: `ConversationService` validates output sources against contract-derived allowed sources (never accepting responder-invented/changed sources), applies existing blocked-topic/positive-topic output guards, preserves subject grounding only where contract policy allows, and preserves relational dependency closure.
7. **Persistence and response**: persist assistant message and response sources using existing schema; return existing `Response`/`ChatResult` shape. Typed contract decision/reason may be logged as safe internal metadata; no new schema column is required. Claim ingestion remains independent/fail-safe for conversational user text and only candidate-level.
8. **Next turn / revocation**: continuity derives only from contract-derived persisted decision/source metadata through existing narrow window rules. Every carried dependency is revalidated; revocation or failed admission invalidates the dependent turn/dependency before it can carry a subject, candidate set, or topic. Provisional referents never become sources and never carry stored claims.

## Invariants

The implementation must enforce and test all of the following:

1. **Closed decisions**: every contract has exactly one of `grounded`, `abstain`, `clarify`, `social`, `sensitive`.
2. **Code construction**: no responder/model constructs or modifies the contract.
3. **Immutability**: contract and reachable collections cannot be mutated after construction; expression cannot change units, sources, subjects, decisions, reasons, dependencies, confidence, ownership, or continuity.
4. **Original-record ownership**: ownership derives only from original records/relations; never from `AnswerContext.person` or lexical overlap.
5. **Structured ownership**: facts, oriented relationships, multi-participant memories/events, and media keep their original structure; no forced single owner for multi-structured evidence.
6. **Cross-person isolation**: evidence owned by another person/target cannot support a personal claim about the current subject.
7. **Three-state relevance**: every candidate evidence item is `relevant`, `irrelevant`, or `indeterminate`; only `relevant` can enable personal claims.
8. **Relevance honesty**: `fact_matches_topic` and `activity_matches_memory` are reused only within demonstrated limits; semantic similarity alone is not production relevance authority; no lexical match is described as universal semantic relevance.
9. **Evidence restriction**: grounded units contain only authorized, relevant, ownership-valid, sensitivity-admitted, answerable evidence (or code clock).
10. **Source truth**: sources derive exclusively from validated contract units and required dependencies; never responder-invented, responder-removed, unauthorized, irrelevant, indeterminate, or user/history-authored.
11. **Typed abstention**: every abstain has a typed reason and makes no personal claim.
12. **No collapsed ambiguity**: clarify never chooses an arbitrary candidate and never introduces facts; candidate sources are validated references only.
13. **Sensitive preservation**: existing non-initiation, careful direct handling, blocked-topic suppression, high-sensitivity withholding, and no-detail policy are preserved; sensitive decision emits no stored claims.
14. **No user-claim promotion**: user message, history, provisional referent, and assistant prose are never confirmed knowledge or evidence.
15. **Status/epistemic integrity**: pending/rejected withheld; probable stays probable; memory stays memory; planned/confirmed events keep status; media remains metadata-only; no certainty upgrade.
16. **Provenance integrity**: stored provenance/source type is preserved; missing provenance is never inferred.
17. **Fallback isolation**: fallback receives only the frozen contract; it cannot access original `AnswerContext`, repositories, raw records, or excluded evidence and cannot reintroduce irrelevant evidence.
18. **Contract-only recovery**: rejected/malformed/unauthorized expression falls back to deterministic rendering of the same contract; no raw-context retry.
19. **Continuity derivation**: subject carry and pending candidates derive only from contract-derived persisted metadata and existing narrow window rules; assistant prose is never continuity authority.
20. **Dependency closure**: every claim and every continuity carry records all required dependencies (subject/target/related people, facts, oriented relationship hops, memories/events/media participants, provenance sources as applicable); persisted response sources include required dependencies.
21. **Revocation**: if any dependency is removed, becomes unauthorized/withdrawn, changes to non-answerable status, fails re-admission, or fails sensitivity/scope validation, the dependent continuity and claims are invalidated; no partial carry or resurrection from stale transcript.
22. **Ambiguity/sensitive boundaries**: unresolved ambiguity, sensitive turns, unrelated turns, and cleared provisional referents break carry as existing policy requires.
23. **Positive-topic/sensitive output guard**: existing post-expression blocked-topic and positive-topic violation checks remain active and fail to safe copy.
24. **Experimental boundary**: constrained rewrite is opt-in experimental, operates only on eligible drafts with preserved decision/sources/subjects, and fails closed; free generation is disabled in production.
25. **Compatibility**: existing `AnswerContext` producers/consumers and `Response`/`ResponseSourceRef` shape continue to work; existing deterministic baseline/policies are preserved unless an approved invariant explicitly tightens behavior.
26. **No duplication**: trust, admission, sensitivity, relevance predicates, context building, source persistence, and continuity rules are reused, not reimplemented in a parallel layer.

## Compatibility with `AnswerContext` and `Response`

- **`AnswerContext`**: remains the existing authorized retrieval/input container and existing call sites remain valid. Ownership metadata is additive and immutable, populated by `ContextBuilder` from original records (or supplied alongside context at the construction point). Existing fields are not repurposed as ownership proof. Existing responders/tests that consume `AnswerContext` can be adapted behind the contract boundary; legacy/uncontracted paths must not be enabled for production responses.
- **`Response`**: remains the public result shape `{text, sources}`. `sources` remains `list[ResponseSourceRef]` with existing `entity_type`/`entity_id`/`usage_type` semantics and persistence. Contract source derivation and dependency closure happen before persistence; the public response does not expose the contract type.
- **`ConversationService` / `ChatResult` / chat API**: no request/response schema change; no migration; internal behavior becomes contract-mediated.
- **Existing deterministic responder copy**: reused as the deterministic contract renderer where behavior matches; copy variations required by typed decisions are bounded to existing Spanish style and existing tests/frozen corpus expectations.
- **Existing prompt builder/provider seam**: not a production path for raw context. If retained for experimental modes, it must render only contract-permitted evidence and must be disabled by default; free generation remains unapproved.

## Existing contracts impact and no-duplication map

| Existing contract | Reuse / impact |
|---|---|
| `EvidenceAdmission`, authorized scope, `stored_sources_authorized`, revalidation window | Reused unchanged as authorization/source revalidation authority; feeds contract eligibility and revocation. |
| `app/policies/trust.py` status/epistemic/sensitivity functions | Reused unchanged; contract must not duplicate status/answerability logic. |
| `app/policies/sensitive_topics.py` | Reused for sensitive decision, context blocking, and output leak guard. |
| `app/policies/positive_topics.py` | Preserved as style/output policy; never evidence or ownership authority. |
| `fact_matches_topic`, `activity_matches_memory` | Reused as deterministic relevance signals within demonstrated limits; no second lexical matcher. |
| `ContextBuilder` and item DTOs | Retained; additive immutable ownership metadata is the minimal change to stop deriving ownership from context subject. |
| Relational retrieval/`relational_adapter` | Existing one-hop authorization/orientation/participant logic retained; adapter relevance feeds contract classification. |
| `claim_grounding` | Current lexical post-hoc checks are insufficient for semantic attribution/injection. Reuse safe token utilities/copy checks where useful; replace its role as answer acceptance authority with pre-construction contract validation. Do not keep two competing acceptance paths in production. |
| `DeterministicResponder` | Reused contract-only renderer; no raw `AnswerContext` access from fallback. |
| `FactualRewriteResponder` / `FactualRewriter` | Retained only as experimental constrained rewrite over a contract draft; sources copied; no production enablement. |
| `ConversationWindow` / `ConversationRepository` continuity | Reused; derives subject/candidates from persisted response sources produced by contract; revocation revalidation preserved. |
| `ResponseSourceRef` / `response_sources` persistence | Reused unchanged; contract derives and normalizes sources/dependencies before persistence. |
| `PromptBuilder` / `OpenAICompatibleResponder` / interpreter | Free generation remains non-production. If an experimental adapter is retained, it receives contract-filtered input only and remains non-production. |
| B3.2 deterministic corpus/checks | Regression baseline must remain 32/32 scenarios, 67/67 turns, 560/560 checks (plus selection/supplemental deterministic baselines). |

## R3.1–R3.5 acceptance criteria

### R3.1 — Immutable contract core and closed decisions

- Immutable `AnswerContract` value types exist with the closed decision enum and typed reasons; construction is code-only at the documented boundary.
- All collections reachable from a contract are immutable; tests attempt mutation and fail closed.
- Every assistant turn path (including service shortcuts, ambiguity, sensitive, social, continuation) constructs a contract; no path bypasses it.
- Expression cannot alter contract fields; validation rejects and recovers from a mutated/unauthorized response via contract-only fallback.
- `AnswerContext`/`Response` compatibility is demonstrated; no schema/migration edits.

### R3.2 — Original-record ownership and three-state relevance

- Ownership is populated from original records for facts, oriented relationships, memories with participants, events with participants, and media; multi-structured items retain structured ownership without forced unique owner.
- Relevance classifier outputs exactly `relevant`/`irrelevant`/`indeterminate`; only `relevant` units enter claimable grounded units.
- `fact_matches_topic` and `activity_matches_memory` are reused; semantic-only hits remain `indeterminate` without approved production relevance authority.
- Cross-person fact/relation attribution and wrong-orientation answers are rejected by construction (no grounding false-positive acceptance).
- Relevance limitations (synonyms, negations, paraphrases) are documented and covered by negative/limitation tests.

### R3.3 — Closed decisions, truthful sources, and contract-only fallback

- All five decisions render correctly with typed reasons; sensitive/social/clarify/abstain make no unauthorized personal claims.
- Sources derive only from validated units and necessary dependencies; unknown/unauthorized/irrelevant/indeterminate ids never appear.
- Fallback has no access to original `AnswerContext`/repositories/raw records; rejected model/expression output falls back to the frozen contract and never reuses excluded evidence.
- B4.2 failures are blocked: accepted general-chat prompt-injection marker, cross-person misattribution, and deterministic fallback rendering irrelevant authorized evidence.
- Existing trust, sensitivity, non-initiation, ambiguity, and provenance policies are preserved.

### R3.4 — Contract-derived continuity, dependencies, and revocation

- Continuity subject/candidate carry derives only from contract-derived persisted response sources using existing narrow window rules; transcript text and provisional referents never become sources.
- Necessary dependencies (subject, fact/relation hop/participant/provenance) are explicitly captured and persisted; relational dependency closure is preserved.
- Revocation/withdrawal/unauthorization/status change/re-admission failure of any dependency invalidates dependent continuity and claims before the next turn; no partial carry or stale resurrection.
- Ambiguity, sensitive turns, unrelated turns, and cleared provisional referents break continuity as specified.

### R3.5 — Compatibility, constrained rewrite boundary, and regression verification

- Existing `AnswerContext` producers/consumers and `Response`/source persistence remain compatible; no duplicate policy/retrieval/continuity path is introduced.
- Deterministic baseline regression passes the frozen B3.2 corpus (32/32, 67/67, 560/560) and existing deterministic profiles; targeted existing contract tests pass.
- Constrained rewrite is opt-in experimental only: eligible only for simple verified grounded answers, receives only draft text, preserves content/names/negation/numbers/certainty/provenance, keeps contract sources, rejects offers/questions/additions/losses, and fails closed; production default remains deterministic without free generation.
- Verification evidence is produced only after R1 isolation validation passes and is recorded separately from product behavior; no model adoption is implied.

## Positive and negative test matrix

| Area | Positive cases | Negative / fail-closed cases | Expected invariant |
|---|---|---|---|
| Immutability / closed decisions | Frozen contract built for each decision; all fields/collections readable. | Assignment/mutation attempts; unknown decision; bypass path attempting raw context. | Immutable; exactly one closed decision; construction failure fails closed. |
| Original-record ownership | Fact subject owner matches target; oriented relationship from both endpoints; memory/event/media with multiple participants retained with roles. | Fact owned by another person; `related_person_id` treated as subject; context subject differs from record owner; missing owner; flattened multi-participant ownership. | Ownership from records only; no forced unique owner; cross-person claim rejected. |
| Relevance three-state | Deterministic topic/activity match => `relevant`; explicit target/scope mismatch => `irrelevant`; lexical non-match synonym/negation/paraphrase or uncalibrated semantic hit => `indeterminate`. | Irrelevant/indeterminate evidence must not produce personal claim or fallback quote; activity token partial match; `fact_matches_topic(general)` boundary. | Only `relevant` enables claims; limitations honest; no semantic-lexical overclaim. |
| Decision behavior | Grounded fact/relation/memory/event/orientation; abstain no-data/not-found; clarify ambiguity/identity conflict; social greeting/thanks/comment; sensitive direct question. | Unknown/unintelligible mislabeled grounded; sensitive topic initiated spontaneously; ambiguity picks candidate; social invents personal detail; user claim treated as fact. | Closed decisions; existing policies preserved; no invention; no user-claim promotion. |
| Sources / provenance / dependencies | Sources match validated units + subject/provenance + relational/carry dependencies; probable relationship path downgrades fact; memory cited as memory; planned event phrasing. | Responder adds/removes/invents source; unauthorized/unknown/irrelevant id; missing relation hop/fact dependency; pending/rejected row; missing provenance invented. | Source truth; dependency closure; status/epistemic/provenance preserved. |
| Fallback isolation | Rejected expression falls back to same frozen contract; grounded contract renders only validated units; abstain/social copy safe. | Rejected expression triggers raw-context retry; fallback receives `AnswerContext`; fallback quotes irrelevant authorized evidence; general-chat injection marker accepted. | Fallback contract-only; no irrelevant reuse; injection marker blocked; rejection safe. |
| Sensitive / blocked topics | Explicit configured topic gets careful non-inventive reply/redirect; generic sensitive copy does not expose personal label; blocked evidence absent from prompts/answers. | Spontaneous blocked topic; blocked narrative/high-sensitivity memory/pending fact leaked via expression or fallback; blocked output guard bypass. | Existing sensitive policies preserved; no leakage; guard active. |
| Continuity and revocation | Grounded subject/candidate metadata carries to narrow follow-up; dependency remains authorized; ambiguity/sensitive/unrelated break carry. | Dependency revoked/unauthorized/status changed/sensitivity raised after carry; provenance-only text without contract; provisional referent cited; candidate pick after ambiguity; sensitive boundary carry. | Contract-derived continuity; dependency revocation invalidates carry; no transcript/provisional source. |
| Compatibility / regression | Existing `AnswerContext`/`Response` callers; existing policies reused; deterministic B3.2 corpus 560/560. | Duplicate relevance/policy matcher diverges; schema/API change; migration/dependency added; deterministic corpus regression. | No duplication; compatibility; no migration/dependency; baseline preserved. |
| Constrained rewrite (experimental) | Eligible simple verified person/fact draft; accepted rewrite preserves tokens/names/negation/numbers/certainty/provenance and sources. | Rewrite changes/loses content or proper name, reorders names, adds question/offer/detail, changes certainty/provenance; rewrite on memory/abstain/clarify/social/sensitive/probable/multi-participant/relational; ineligible production enablement. | Experimental opt-in; draft-only input; immutable contract/sources; lexical failures return deterministic draft. |

## Residual risks

- **Lexical relevance limits**: `fact_matches_topic` and `activity_matches_memory` remain shallow deterministic token rules; synonyms, negations, paraphrases, pronouns, and pragmatic implication can be missed. Fail-closed `indeterminate` reduces false positive claims but increases abstentions and potential user-perceived recall gaps.
- **Semantic relevance uncalibrated**: B4.1/B4.2 did not approve a production relevance model/threshold. Semantic hits without deterministic relevance remain `indeterminate`; a future calibrated authority would require separate approval and spec revision.
- **Ownership metadata loss in existing DTOs**: current context items omit some original-record owner/participant/orientation details. Additive immutable metadata (or an evidence snapshot from records) is necessary; incomplete propagation is a risk until verified for every populated path and relational path.
- **Memory/event/media multi-owner semantics**: claims about participation, roles, or exclusivity require careful role checks; a structured multi-owner model may still not capture subtle natural-language claims.
- **Constrained rewrite is lexical, not semantic**: equivalence heuristics can miss semantic drift or reject safe paraphrases; it remains experimental and cannot change facts/sources/decision.
- **Free generation remains unsafe**: B4.2 showed prompt injection acceptance, fabrication, and misattribution; production free generation stays disabled. Enabling any provider path would require a separate approved design and evaluation.
- **Revocation races and staleness**: continuity revalidation happens against a snapshot/fresh admission per turn; concurrent changes or unpropagated source dependencies could leave stale risk unless dependency closure is complete. Existing import-time settings/isolation sharp edges remain until R1 validates them.
- **Sensitive matching limits**: topic matching is lexical/theme-based; novel phrasings or cross-lingual references may not trigger the sensitive decision. Existing conservative guards remain necessary but are not a proof of universal safety.
- **Temporal/factual drift**: facts with validity windows and changing profile/admission scope require revalidation; static claims can become stale across turns.
- **Fallback limits**: deterministic copy is intentionally narrow and Spanish-first; broader naturalness is constrained by safe closed templates. Any copy changes must preserve existing safety and continuity expectations.
- **OS/database portability**: verification must cover SQLite and isolated PostgreSQL behavior; no migration is introduced, so schema parity is expected but runtime query/order effects must still be checked after R1 isolation validation.
- **Test coverage dependency**: the matrix above is specification-level; execution evidence does not exist yet and must not be claimed before R1 and implementation authorization.

## Anticipated files (future implementation, not created by this spec)

- `app/domain/answer_contract.py` (or equivalent immutable contract types/enums, ownership/relevance/decision/continuity value types)
- `app/services/answer_contract_builder.py` (or equivalent code-only construction at the exact boundary)
- `app/retrieval/context_builder.py` (additive immutable original-record ownership metadata; reuse existing builders)
- `app/services/conversation.py` (invoke contract construction on every answer path; contract-derived sources/fallback/continuity integration)
- `app/services/relational_adapter.py` (feed existing relevance/orientation/participant decisions into contract; no duplicated logic)
- `app/llm/deterministic.py` (adapt as contract-only deterministic renderer/fallback; preserve copy behavior)
- `app/llm/factual_rewrite.py` (restrict experimental rewrite to contract drafts; preserve source/contract invariants)
- `app/llm/prompt_builder.py` (non-production contract-filtered adapter only if retained; no raw production path)
- `app/llm/claim_grounding.py` (retain safe token helpers where reused; remove competing acceptance authority in production path)
- `app/llm/base.py` (minimal Responder seam adaptation without changing public `Response`)
- `tests/test_answer_contract_r3.py`, `tests/test_answer_contract_ownership_r3.py`, `tests/test_answer_contract_relevance_r3.py`, `tests/test_answer_contract_fallback_r3.py`, `tests/test_answer_contract_continuity_r3.py`, `tests/test_answer_contract_rewrite_r3.py` (future verification only; not created here)
- `docs/answer-contract-r3-spec.md` (this document only; no other files changed)

## Execution gate

This document is specification-only. Before any implementation or verification execution, **R1 isolation validation must pass** and be recorded: disposable/isolated database target asserted before app/Alembic imports, explicit loopback-only model/runtime access where applicable, no ambient database fallback, protected files/resources preserved, and cleanup verified. No implementation, test creation/execution, migration, configuration change, dependency addition, model adoption, commit, or push is authorized by this specification.

---

# R2.1 Amendment — minimal architectural amendment

Status: **R2.1 specification amendment only. No behavior is implemented by this amendment. R3.3 remains blocked pending explicit approval of this amendment and of the required R3.1/R3.2 changes below.** Existing R2 text above is preserved unchanged; where R2 and R2.1 differ, R2.1 controls for future authorized work. This amendment is written in English and is identifiable as **R2.1**. No code, tests, corpus, database, service, configuration, dependency, model, migration, or git change is authorized or made here.

## 1. Resolved blockers

| Blocker identified in the R3.3 analysis | R2.1 resolution | Still blocked? |
|---|---|---|
| Single `subject` forces `relation_person` target/claim subject to equal the dialogue anchor/subject. | Separate `dialogue_subject` from per-unit `claim_subject_id`; preserve ownership from original records; keep existing continuity behavior unchanged. | Resolved at specification level; implementation requires R3.1/R3.2 changes. |
| Contract-only rendering lacks `AnswerContext`-free display/copy inputs. | Add minimal immutable, typed, non-evidence display/copy structures with strict origin/validation rules. | Resolved at specification level; implementation requires R3.1 changes. |
| R3.2 relevance is narrower than required existing query classes. | Define explicit deterministic relevance rules per requested query class; reuse existing components; fail closed where no justified positive signal exists. | Resolved for all listed classes except generic semantic memory, which remains a documented limitation/blocker. |
| Generic semantic memory lacks approved relevance authority (B4.1/B4.2). | Preserve B4.1/B4.2 conclusions; no similarity/rank/association/authorization/partial-token justification; remain `indeterminate` and abstain. No threshold/reranker/classifier/model approved. | Remains a known limitation/blocker for semantic recall; fail-closed behavior is specified. |
| Mandatory provenance dependencies conflict with historical source expectations. | Define dependency categories and mandatory provenance persistence; separate and approve ten intentional expectation deltas in 6.4 (six memory participant provenance source additions, one event provenance source addition, three temporary abstentions). Corpus/tests are not modified here. | Resolved as approved intentional future deltas; expectation updates remain future authorized work. |
| Service shortcuts/guards have unclear contract outcomes. | Map each shortcut/guard to its closed decision/reason or safety-suppression outcome; preserve no-source safety behavior. | Resolved at specification level. |
| Non-person accepted-offer memory continuation has no single person subject. | Allow optional `dialogue_subject` and record-level multi-participant claims with `claim_subject_id=None` when ownership is complete and no single-person attribution is made. | Resolved at specification level. |
| Local working-tree modifications (`app/llm/deterministic.py`, `app/llm/prompt_builder.py`, `recursos/`) must be preserved. | Not changed by R2.1; implementation must not overwrite/revert them. A separate contract renderer or an explicitly authorized preservation strategy remains required. | Remains an implementation blocker/risk. |

## 2. Subject separation (`dialogue_subject`, `claim_subject`, ownership)

R2.1 replaces the ambiguous single `subject` used for both continuity/source anchoring and per-claim ownership validation with three distinct concepts. No second continuity structure is introduced.

| Concept | Definition and rules |
|---|---|
| `dialogue_subject` (contract-level, optional) | The verified conversation/answer anchor for the turn, used for subject display, the persisted `person:subject` source role, and existing narrow continuity. It is populated only from a verified resolved/carried person, never from `AnswerContext.person` alone and never from user/history text. It may be `None` for orientation, social, sensitive, clarify, or record-level non-person grounded contracts. |
| `claim_subject_id` (per `EvidenceUnit`, existing field) | The person/role the unit's claim is about. It remains the single per-claim subject reference; no redundant contract-level claim-subject collection is added. For fact claims it is `subject_person_id`; for relationship claims it is the oriented claim endpoint (`oriented_from_person_id` for the answer's claim direction); for person-anchored memory/event/media claims it is the verified participant that the claim addresses. For record-level multi-participant memory/event/media claims that attribute nothing to a single person, it may be `None` while the full structured ownership is preserved. Facts and relationships require a non-null `claim_subject_id`. |
| Original-record ownership | Remains exactly the R2/R3.1 ownership rules: fact subject (never `related_person_id`), oriented two-endpoint relationship, multi-participant memory/event roles, media participants with `is_primary`. Ownership is never inferred from `dialogue_subject` or `claim_subject_id`. |
| Participants and relationship endpoints | Multi-owner evidence retains the complete participant/set/endpoint structure. A `claim_subject_id` (when present) must be supported by the original-record ownership (`ownership.owns_claim(claim_subject_id)`); it never replaces or flattens the other participants/endpoints. |

Normative consequences:

1. In a grounded contract, units are **not** required to share `dialogue_subject.person_id` as their `claim_subject_id`. Each unit must satisfy its own ownership validation and the current request's permitted claim-subject roles.
2. Cross-person isolation is still enforced: a unit with a `claim_subject_id` must occupy the ownership role required by its kind, and the request's relevance rule must permit that claim subject (for example the target of `relation_person`, the target of `related_fact`, the active person of a relationship-role query, or a verified participant in a person-anchored memory/event/media claim). Evidence for an unrelated person is still ineligible.
3. Person dependency usage is assigned relative to `dialogue_subject`: the person equal to `dialogue_subject.person_id` carries `usage_type="subject"`; other related/endpoint/participant people carry `usage_type="related"`; clarification candidates carry `"candidate"`. `claim_subject_id` differing from `dialogue_subject` does not turn the claim subject into `person:subject`.
4. `relation_person` resolution (normative example):
   - Question `¿Quién es la hija de Carmen?`, answer `María es la hija de Carmen.`
   - `dialogue_subject` = verified Carmen (anchor), preserving existing source role `person:subject` and existing continuity, so the follow-up `Háblame sobre su infancia.` continues Carmen and never promotes María.
   - The relationship unit is oriented from María with claim subject María (`child_of` to Carmen); `claim_subject_id` = María, which its original-record `RelationshipOwnership` supports.
   - Persisted roles remain `person:subject` (Carmen), `person:related` (María), relationship and provenance sources, matching existing B3.2 expectations.
5. `related_fact` resolution: `dialogue_subject` is the verified target person (for example María), matching existing `person:subject`; the anchor (Carmen) is `person:related`; facts and relationship hops are claimed/oriented from the target.
6. `memory_participant_activity`: `dialogue_subject` is the verified anchor (for example Antonio); the related participant is `person:related`; the memory unit's claim subject is the anchor participant when the answer is anchored to that person, with complete participant ownership preserved.
7. Record-level multi-participant claims (for example accepted-offer memory continuation with no person anchor): `dialogue_subject` may be `None`, `claim_subject_id` may be `None`, and the structured participant ownership is still required; the renderer may quote the stored memory/record content but must not turn it into an unqualified claim about one selected person.
8. Continuity behavior in R3.3 remains the current narrow behavior and is not changed by this amendment. R3.4 later formalizes contract-derived carry and revocation from the persisted `dialogue_subject`/dependency metadata; no second continuity model is introduced.

Contract validation changes required in R3.1 (anticipated, not implemented here):

- `dialogue_subject` replaces the dual-purpose R2 `subject` meaning (a compatibility alias may be retained only if it is read-only and semantically documented as `dialogue_subject`).
- Grounded validation requires `dialogue_subject` only for person-directed grounded contracts; clock-grounded and record-level non-person grounded memory contracts may have none.
- Every non-null unit `claim_subject_id` must satisfy original-record ownership and the request's permitted claim roles; units are no longer forced equal to one contract subject.
- For `claim_subject_id=None`, fact/relationship units remain forbidden; multi-participant memory/event/media units require complete structured ownership and must not be phrased as an exclusive claim about one participant.

## 3. Minimal immutable structured display/copy fields

R2.1 authorizes only the immutable, typed, non-evidence presentation data needed to render the contract without reading `AnswerContext`, repositories, raw records, history, or the user message. These fields are **not** evidence, never contribute sources or dependencies, never affect ownership/relevance/confidence/decision, and cannot be supplied or altered by a responder, rewriter, or provider.

Categories are strictly separated:

| Category | Allowed contract data | Origin/validation |
|---|---|---|
| Factual content | Stored claim content already present in validated evidence units: fact text, memory narrative, event title, media metadata fields; unit status/epistemic preserved separately. | Original stored records only. Never user message, history, provisional referent, assistant prose, or model output. |
| Identity and names | Verified `PersonDisplay`-style values (`person_id`, `display_name`) for `dialogue_subject`, candidates, related/endpoint/participant display names; relationship `other_display_name` and oriented endpoints already in ownership. | Stored `Person` rows or validated candidate records only. Never inferred from lexical match, history, or a responder. |
| Temporal data | `contract.now` UTC clock; event `start_at` (normalized aware UTC); media `approx_date` if needed for metadata copy. | Code clock or stored record fields only. |
| Provenance labels | Existing `Provenance` (`source_id`, `source_type`, stored `label`); renderer derives Spanish suffix from the closed `SourceType` mapping. | Stored source record only; missing provenance is never invented. |
| Presentation parameters | Closed server-derived codes/labels only: query copy class, bounded route `term`, closed `FollowUpTopic` code (renderer owns the Spanish noun phrase table), closed relationship-role/relation-label vocabulary from existing parsers, social copy variant, selected configured positive-topic label, closed abstain/sensitive copy variants, candidate display names, clarification surface/description only where explicitly marked untrusted copy-only. | Server route/parser/constant tables or configured profile topic list. Free-form arbitrary strings are rejected; values must match a closed enum/known constant table or come from stored display/provenance/content fields. |
| Conversational decisions | Closed `decision`/`reason`, social/sensitive/clarification subtype codes, `SensitivityOutcome`, `ContinuityPolicy`, expression allowlist. | Code-built from existing routing/policy evaluation only. |

Minimal unit display snapshots (immutable per kind; only fields required by existing deterministic templates):

| Unit kind | Display/copy data |
|---|---|
| Fact | Stored fact content in the unit's factual field (`claim_text`); provenance suffix from `Provenance`/`SourceType`; dialogue/related display names as needed. |
| Relationship | `PersonDisplay` for the other endpoint/related display name; oriented type/role already in `RelationshipOwnership`; closed parser role/relation-label code for Spanish phrasing; anchor/target display names. |
| Memory | Stored narrative (and title only if needed by an approved template); participant/related display names; provenance suffix if the template uses it; never an exclusive owner claim for multi-owner memory. |
| Event | Stored `title`, `start_at` (UTC), status (already on unit), dialogue/participant display names. |
| Media | `media_type`, `approx_date` (optional), `place_text` (optional), participant display names; metadata only, never image interpretation or caption/content claims. |

Minimal contract-level copy inputs (all optional/closed; one immutable value object or equivalent frozen fields):

- query/copy class and bounded route `term` for not-found/ambiguous copy;
- `FollowUpTopic` closed code for possessive/elliptical no-data copy (renderer maps code to the existing Spanish noun-phrase table, not user text);
- closed relationship-role / relation-label codes from existing parsers;
- clarification copy: subtype plus either validated query term or the existing provisional referent `surface`/`description` marked explicitly as untrusted, non-factual, copy-only input (never a claim, source, dependency, gap, or evidence item);
- social copy variant computed before contract construction from the existing deterministic social rules (e.g. greeting/general, thanks, farewell, acknowledgement, continuation `Te escucho.`, topic suggestion variant index, personal-comment acknowledgement, rejection, do-you-know, invented-memory refusal, no-stored-data continuation); optional selected configured positive-topic label validated against profile `positive_topics`; history/message text is not stored as factual content and only selects among fixed server variants;
- closed sensitive copy variant (requested/generic and question/statement form) in addition to existing `SensitivityOutcome` fields;
- closed abstain copy variant derived from decision/reason and query class (not arbitrary text).

Immutability and isolation rules:

- All display/copy values are frozen dataclasses/slots, tuples/frozensets/read-only mappings; mutable lists/dicts/sets are forbidden.
- Only `AnswerContractBuilder` populates them at the construction boundary; expression receives a read-only view.
- Renderer uses closed Spanish templates per decision/reason/unit kind and these typed values; it must not concatenate arbitrary fields into novel assertions.
- Display/copy values never appear in `dependencies`, `source_refs`, relevance classification, ownership validation, confidence, or `RelevanceAudit`.
- No renderer may re-read `AnswerContext`, repositories, raw records, history, message, or style.
- Tests must attempt mutation and verify that display/copy values cannot alter units, sources, subjects, decisions, or factual content.

## 4. Deterministic relevance rules by requested query class

All rules below are deterministic and reuse existing components (`IntentRouter`, `parse_relational_plan`, `parse_relationship_role_query`, `fact_matches_topic`/`FactTopic`, `activity_matches_memory`/`activity_tokens`, `EvidenceAdmission`/`AuthorizedScope`, `trust.py`, `sensitive_topics.py`). No model, embedding threshold, reranker, classifier adoption, or new semantic strategy is approved.

Cross-cutting preconditions for every rule:

- Authorization/admission/scope/sensitivity/trust status and original-record ownership are necessary but **never sufficient** for `relevant`; retrieval origin, semantic score/rank, person association alone, and partial token overlap are never sufficient.
- Every candidate gets exactly one `relevant`/`irrelevant`/`indeterminate` classification; only `relevant` units enter grounded units.
- Wrong target/owner/orientation/type/explicit scope is `irrelevant`; absent positive deterministic signal, unknown paraphrase, missing metadata, negation, synonym, partial overlap, or uncalibrated semantic hit is `indeterminate` (fail closed).
- Selection limits are additional caps: even a positively classified item outside the class's selection limit is excluded (classified per the rule as out-of-scope/`irrelevant` or `indeterminate` as specified).

### 4.1 Direct identification (`person_query` identity lookup)

- **Intent/request class**: `Intent.person_query` direct identification form (`¿Quién es/era X?`, pronoun carry resolved to a verified person, or equivalent existing router direct question; not a broad overview request, relationship plan, role query, or topic fact query).
- **Subject**: `dialogue_subject` = resolved verified person (explicit term or verified carried subject); person-directed claims have `claim_subject_id` = that person.
- **Requested predicate/scope**: identify the person by stored typed identity relationships; no other evidence family is requested.
- **Positive deterministic signal**: `EvidenceKind.relationship`, answerable status, `RelationshipOwnership.oriented_from_person_id == dialogue_subject.person_id`, and the oriented relationship type is an admitted typed relationship (not `other`). Selection tier follows existing deterministic behavior: if verified relationships exist select verified only; else select probable relationships only.
- **Authorization conditions**: existing admission/authorization, answerable relationship status, sensitivity admitted, original-record ownership present; no pending/rejected/unauthorized/unclassified rows.
- **Selection limit**: only the selected relationship tier; facts, memories, events, and media are not identity-relationship evidence for this class and are not selected. If no relevant relationship exists, a verified person may still produce `grounded_person` with the subject only and no detail claim.
- **Dependencies**: `dialogue_subject` as `person:subject`; each relationship entity, both endpoints (dialogue subject subject, other endpoint related), provenance source if stored. No relationship target is promoted to `dialogue_subject`.
- **Negative cases**: relationship owned/oriented from another person, wrong endpoint, explicit wrong target, unsupported/`other` type, or pending/rejected status => `irrelevant`/excluded.
- **Indeterminate behavior**: missing orientation/ownership metadata, missing person resolution, or no deterministic identity predicate => `indeterminate`; if no claimable units remain, use `grounded_person` subject-only only when the subject itself is verified, otherwise typed abstention; never invent relation or detail.

### 4.2 General personal queries (explicit broad person overview and explicit general facts)

Two bounded subclasses are recognized:

#### 4.2a Explicit general person overview (`Háblame de X`, `Cuéntame sobre X`, describe/info-seeking patterns)

- **Intent/request class**: `Intent.person_query` broad overview form recognized by existing person-request patterns; not a direct identity question or topic/relationship plan.
- **Subject**: `dialogue_subject` = resolved verified person; claims `claim_subject_id` = that person.
- **Requested predicate/scope**: bounded overview of the subject, using the existing progressive hint ladder and only the categories below.
- **Positive deterministic signal and selection limits** (in existing tier order; stop at the first non-empty eligible tier):
  1. identity relationships as in 4.1 (verified tier, else probable tier);
  2. otherwise, `EvidenceKind.fact` owned by `dialogue_subject` (`subject_person_id == dialogue_subject.person_id`), answerable status, sensitivity admitted, from the existing structured retrieval of that subject; only facts, never other categories;
  3. otherwise, `EvidenceKind.media` metadata-only with established `MediaPerson` ownership, subject occupying a participant row with `is_primary=True`, `media_type == photo`, and admitted low sensitivity; selection limit one primary photo (existing photo tier); media without `MediaPerson` ownership (including legacy `primary_media_id`-only rows excluded by R3.2) is not contract-ready/`indeterminate`;
  4. otherwise no units: `grounded_person` subject-only.
- **Explicitly not authorized by overview**: memories solely by person association; events; non-primary media; non-photo media; related-person facts; cross-person evidence. These are `indeterminate`/excluded for this class (or not selected by scope); they require their own explicit query class.
- **Authorization conditions**: existing admission/authorization/trust/sensitivity for every selected item; subject verified and authorized; original ownership complete.
- **Dependencies**: `dialogue_subject` subject; selected units' records and original endpoints/participants/provenance sources; if subject-only, only the subject dependency where existing source behavior requires it.
- **Negative cases**: wrong subject owner, wrong orientation, pending/rejected/unauthorized/high-sensitivity items => excluded/`irrelevant`; a memory/event/non-photo/non-primary media item has no positive signal for overview => `indeterminate`.
- **Indeterminate behavior**: no verified subject => clarify/abstain as current; missing ownership metadata or no approved signal => fail closed; never dump all associated records.

#### 4.2b Explicit general personal facts (`FactTopic.general` on a verified person)

- **Intent/request class**: `Intent.fact_query` with `FactTopic.general` explicitly produced by the existing deterministic `classify_fact_question` vocabulary for an explicit “datos/información/sabes/conoces/facts” request about a verified person.
- **Subject**: `dialogue_subject` = resolved verified person; `claim_subject_id` = that person for each fact.
- **Requested predicate/scope**: all answerable stored facts owned by that subject; this is the only category authorized by this general rule.
- **Positive deterministic signal**: explicit general-fact request class + `EvidenceKind.fact` + `subject_person_id == dialogue_subject.person_id` + answerable status + sensitivity admitted. Selection limit: the subject's existing structured fact retrieval (all answerable subject-owned facts returned by `retrieve_facts(..., topic=general)`); no relationships, memories, events, media, or facts of another subject.
- **Authorization conditions**: existing admission/authorization/trust/sensitivity; non-empty ownership; no pending/rejected/cross-person facts.
- **Dependencies**: dialogue subject, fact records, provenance sources, related_person_id only if stored on a fact and required by dependency closure (never as owner).
- **Negative cases**: fact owned by another person (even if related/associated) => `irrelevant`; pending/rejected/unauthorized => excluded; unrelated scope => excluded.
- **Indeterminate behavior**: missing subject resolution or missing ownership => `indeterminate`/typed abstain; no facts => abstain `no_data` retaining authorized subject source only where existing continuity behavior requires it. `Intent.general_chat`/`unknown` and stray `general` without this explicit request class remain `indeterminate` (the old blanket `FactTopic.general` rule is superseded only for this explicit class).

### 4.3 Relationships

#### 4.3a Typed `relation_person` plan

- **Intent/request class**: typed `RelationalPlan(pattern=relation_person)` from `parse_relational_plan`; e.g. `¿Quién es la hija de Carmen?`.
- **Subject**: `dialogue_subject` = verified anchor (Carmen) to preserve current source/continuity behavior; claim subject for each relationship unit = oriented target person (María), supported by `RelationshipOwnership.oriented_from_person_id`; target is `person:related`.
- **Requested predicate/scope**: one typed target relationship role from anchor; exact oriented relationship type set from `plan.target_relationship_types`.
- **Positive deterministic signal**: relationship item has answerable status, original endpoints equal `{anchor, target}` with target ≠ anchor, `oriented_from_person_id == target.claim_subject_id`, `oriented_relationship_type` in the plan's exact target-type allowlist, and target is an authorized verified person. Select verified/probable matching relationships as existing behavior (no collapse, no arbitrary target).
- **Authorization conditions**: existing admission/authorization for anchor, target, relationship, provenance; answerable status; sensitivity admitted; plan's exact types; no unclassified/`other` rows.
- **Selection limit**: only exact oriented target types and endpoints `{anchor,target}`; only relation units/related people; no facts/memories/events/media; no target promotion to `dialogue_subject`.
- **Dependencies**: anchor `person:subject`; target `person:related`; relationship entity with epistemic usage; provenance source if stored; no facts of either person.
- **Negative cases**: wrong oriented direction/type, relationship to a third person, wrong endpoint, cross-person orientation => `irrelevant`; pending/rejected/unauthorized/unclassified rows excluded; missing orientation/ownership => `indeterminate`.
- **Indeterminate behavior**: unresolved/ambiguous anchor -> clarify/abstain as current; unknown anchor or no matching authorized relation => typed abstain with **no subject/dependencies/sources**, matching existing relational abstain behavior (B3.2 `rp_unknown_anchor_abstains`, `rp_pending_other_not_surfaced`); never fall back to anchor facts or general person data.

#### 4.3b Explicit relationship-role query (`¿Quién es mi pareja?`, `¿Y mi marido?`)

- **Intent/request class**: `Intent.person_query` with `parse_relationship_role_query` result; active person from immediately previous resolved window subject.
- **Subject**: `dialogue_subject` = verified active person; `claim_subject_id` = active person for the oriented relationship claim.
- **Requested predicate/scope**: exact role relationship types from the role query, interpreted from the active person's perspective.
- **Positive deterministic signal**: active person authorized/verified; relationship item answerable, original endpoints include active person, `oriented_from_person_id == active_person`, and `oriented_relationship_type` in the role query's exact oriented type set (mapping anchor-relative role to oriented target type where a future directed role is added; never compare stored type to oriented request incorrectly). Current parsed roles are symmetric spouse/partner types.
- **Authorization conditions**: existing admission/authorization for active person, related person, relationship, provenance; answerable status; sensitivity admitted.
- **Selection limit**: only matching role relationships owned from active person; no facts/memories/events/media; multiple verified/probable related people listed without arbitrary pick.
- **Dependencies**: active person `person:subject`; each related person `person:related`; relationship and provenance; retain active subject source for no-match abstain only where existing behavior does.
- **Negative cases**: missing active person -> `clarify`/`missing_subject` with no subject/dependencies/sources; wrong stored/oriented direction or endpoint => `irrelevant`; pending/rejected/unauthorized excluded.
- **Indeterminate behavior**: missing ownership/orientation metadata => `indeterminate`; no matching relation => typed abstain `no_data` with existing active-person source behavior preserved (no invented relation).

#### 4.3c Relationship path inside `related_fact`

- The relationship hop is an **identification dependency** and must satisfy the exact typed `related_fact` plan (see 4.4); it is relevance-validated with claim subject = target and oriented-from = target, endpoint set `{target, anchor}`, exact target relationship types. It is not required to be verbalized as a standalone claim, but its dependency/source must persist. Wrong type/orientation/endpoint => `irrelevant`; missing metadata => `indeterminate`.

### 4.4 Relational `related_fact` plan

- **Intent/request class**: typed `RelationalPlan(pattern=related_fact)`; e.g. `¿A qué se dedica la hija de Carmen?`.
- **Subject**: `dialogue_subject` = verified target person (María), matching existing `person:subject` and current continuity; `claim_subject_id` = target; anchor is `person:related`.
- **Requested predicate/scope**: target's facts in the plan's exact `fact_types`/topic, reached through one exact relation hop. Only one resolved target/path per existing behavior; no arbitrary target.
- **Positive deterministic signal**: (a) relationship hop exact typed plan as 4.3c; and (b) `EvidenceKind.fact` with `subject_person_id == target`, answerable status, and `fact_matches_topic(item.fact_type, topic=plan.fact_topic)` / exact `fact_types` allowlist satisfied; all authorized. Probable relationship path downgrades fact epistemic to probable; never upgrades.
- **Authorization conditions**: existing admission/authorization for target, anchor, relationship, fact, provenance; answerable status; sensitivity admitted; no cross-person fact; plan resolution not truncated/ambiguous/indeterminate.
- **Selection limit**: exact resolved target/path only; facts matching plan predicates only; no anchor facts, no other topics, no memories/events/media; all matching admitted facts (existing retrieval selection), no semantic-only items.
- **Dependencies**: target `person:subject`; anchor `person:related`; relationship hop with epistemic usage; fact with epistemic usage; provenance sources for fact/relationship if stored; all persist for revocation.
- **Negative cases**: fact owned by anchor or another person => `irrelevant`; wrong relationship orientation/type/endpoint => `irrelevant`; pending/rejected/unauthorized excluded; explicit plan fact-type mismatch => `irrelevant`.
- **Indeterminate behavior**: missing ownership/orientation, unknown predicate/paraphrase without deterministic match, or absent target => `indeterminate`; no matching facts after admission => typed abstain with **no subject/dependencies/sources**, matching B3.2 `rf_missing_residence_wrong_anchor_guard` and `rf_probable_relation_probe` T2; never answer anchor's fact.

### 4.5 Events (`event_query`)

- **Intent/request class**: `Intent.event_query` routed by existing router for an explicit event request about a verified person (e.g. `¿Viene María el domingo?`).
- **Subject**: `dialogue_subject` = verified event participant person (for example María); `claim_subject_id` = that person when person-anchored; event ownership retains all original participants with roles.
- **Requested predicate/scope**: upcoming events stored for that person; existing deterministic copy scope.
- **Positive deterministic signal**: `EvidenceKind.event` whose original ownership includes `dialogue_subject` as a participant, with answerable/admissible lifecycle `planned` or `confirmed` and temporal condition `start_at >= contract.now` (UTC). If a deterministic date/day predicate is later parsed by an approved closed parser, it must also match; current router parses no day/date, so this is documented as a lexical/temporal limitation and must not be claimed as exact Sunday matching.
- **Authorization conditions**: existing admission/authorization for subject, event, participants, provenance; low sensitivity admitted; status/time as above; no cancelled/completed or past-planned/confirmed events for this upcoming-event query class.
- **Selection limit**: only events including `dialogue_subject` as original participant, planned/confirmed and future `start_at >= now`; no memories/facts/relationships/media; metadata/status/title/start time only.
- **Dependencies**: dialogue subject `person:subject`; event entity with status usage; other event participants as related where required by closure; provenance source if stored.
- **Negative cases**: cancelled/completed events, past events for the upcoming query class, events not including the subject, wrong participant/wrong owner => `irrelevant`/excluded; pending/rejected/unauthorized excluded.
- **Indeterminate behavior**: missing subject => clarify/missing_subject; missing ownership/status/time metadata => `indeterminate`; no upcoming events => typed abstain `no_data` (preserve existing subject-source behavior only where current copy/source semantics require; existing event no-upcoming response has no sources, so do not add claims/sources without approval).

### 4.6 Media (metadata only)

- **Intent/request class**: either (a) an explicit media/photo metadata request for the verified subject recognized by a closed deterministic request vocabulary (existing media types/vocabulary; a minimal deterministic request-class signal is required in R3.2/R3.3, not a semantic model), or (b) the bounded primary-photo tier of an explicit general person overview in 4.2a.
- **Subject**: `dialogue_subject` = verified person participant (or overview subject); `claim_subject_id` = that participant when person-anchored; `MediaOwnership` retains all participants and `is_primary`.
- **Requested predicate/scope**: stored media metadata only (type/approx year/place); never image interpretation, caption, or content inference.
- **Positive deterministic signal**: established original-record `MediaPerson` ownership including the subject (legacy `primary_media_id`-only rows without `MediaPerson` remain non-contract-ready/`indeterminate`); for overview tier, subject participant row has `is_primary=True`, `media_type == photo`, selection limit one; for explicit media request, closed media-type vocabulary match and subject participant ownership, metadata-only.
- **Authorization conditions**: existing admission/authorization for subject/media/participants/provenance; low sensitivity admitted; no blocked/high-sensitivity media.
- **Selection limit**: overview tier one primary photo only; explicit media request only matching metadata records for the subject; no media attributed solely by general association; no non-photo in overview; no media if request class is not media/overview.
- **Dependencies**: dialogue subject `person:subject`; media entity `media:media`; other participants `person:related` where closure requires; provenance source if stored.
- **Negative cases**: no `MediaPerson` ownership, participant not subject, non-primary media in overview, non-photo in overview, wrong media type in explicit media request, unauthorized/high-sensitivity => `irrelevant`/excluded; media associated only through person/authorization/retrieval without the positive rule => `indeterminate`.
- **Indeterminate behavior**: no approved media request class/signal or incomplete ownership => `indeterminate` and abstain/omit; never interpret media; primary-media fallback without ownership remains excluded.

### 4.7 Memories

#### 4.7a Memory participant activity (`memory_participant_activity`)

- **Intent/request class**: typed `RelationalPlan(pattern=memory_participant_activity)` (existing `¿Con quién iba Antonio a pescar?`).
- **Subject**: `dialogue_subject` = verified anchor (Antonio); related target participants from admitted report; memory unit claim subject = anchor participant when person-anchored, full participant ownership preserved.
- **Requested predicate/scope**: memory-only participant activity with explicit activity phrase and allowed participant roles.
- **Positive deterministic signal**: existing relational adapter conditions (memory-only domain, non-null target role in authorized allowed roles, anchor and target are original memory participants, source record admitted) **and** non-empty activity with no negation in activity or memory text **and** `activity_matches_memory(activity, memory)` true (conservative full-token subset rule). No other signal qualifies.
- **Authorization conditions**: existing admission/authorization for anchor, target, memory, participants, source; low sensitivity; admissible memory status; no event participation substitution, no NULL role, no unclassified/unknown role.
- **Selection limit**: only admitted participant matches, anchor ≠ target, memories matching the full conservative activity; no generic memory fallback, no partial/synonym/negated matches, no semantic-only hits; preserve participant order/roles.
- **Dependencies**: anchor `person:subject`; each related participant `person:related`; memory `memory:memory` (epistemic memory); provenance source mandatory if stored; participants from original memory ownership.
- **Negative cases**: wrong/absent participant anchor/target, disallowed/NULL role, event-only participation, negation, partial token match, unauthorized/pending/high-sensitivity memory => `irrelevant` or `indeterminate` as appropriate; event records never selected.
- **Indeterminate behavior**: partial/synonym/paraphrase/negation or missing activity/ownership => `indeterminate`; no matching memory => typed abstain `no_data` with no sources (matching B3.2 `mp_irrelevant_activity_abstains` etc.); never quote a memory from generic fallback.

#### 4.7b Explicit memory recall (non-plan)

- **Intent/request class**: `Intent.memory_query` without typed `memory_participant_activity` and without validated continuation/offer dependency.
- **Subject**: may be absent or a verified participant only when explicitly carried by an approved rule; no subject is inferred from semantic ranking or person association.
- **Requested predicate/scope**: semantic/free-text memory recall.
- **Positive deterministic signal**: **none currently approved** beyond a typed activity/participant signal under 4.7a, an explicit validated continuation/accepted-offer source dependency under 4.8/4.7c, or sensitivity precedence. Semantic similarity/score/rank, authorization, person association, and partial lexical overlap are explicitly insufficient (B4.1/B4.2).
- **Authorization conditions**: authorization/trust/sensitivity remain necessary but never make an item relevant.
- **Selection limit**: none for generic recall; semantic hits are retained only as non-citable `RelevanceAudit` if needed, never units/sources.
- **Negative cases**: no-overlap query => `indeterminate`/`no_data` abstain with no sources; partial/synonym/negation/semantic-only => `indeterminate`.
- **Indeterminate behavior**: all generic semantic recall candidates are `indeterminate`; contract decision is typed `abstain` (`indeterminate_relevance` when hits exist but no approved signal; `no_data` when no candidates), no memory text/sources. This produces intentional abstentions vs historical B3.2 semantic turns (see section 6).

#### 4.7c Memories within person overview

- A memory is **not** relevant in an explicit general person overview solely because the person is a participant/associated or because the memory is authorized/retrieved. Overview does not select memories; memories require 4.7a activity, 4.7b approved continuation/accepted-offer rule, or an explicit approved memory query signal. If no other approved signal exists, the item is `indeterminate`/excluded.

### 4.8 Continuations

#### 4.8a Elliptical fact / possessive / pronoun follow-ups

- **Intent/request class**: existing `route_fact_follow_up`, `route_possessive_follow_up`, or `route_pronoun_follow_up` applied to a revalidated window subject (`last_fact_subject`/`last_resolved_person`).
- **Subject**: `dialogue_subject` = carried verified person (re-authorized this turn); claim subject = that person for fact/direct-identification claims. Existing narrow window rules decide whether carry exists; transcript text is never authority.
- **Requested predicate/scope**: the current explicit topic/pronoun request plus the carried subject. The carried subject alone does not authorize unrelated categories.
- **Positive deterministic signal**: carried subject dependency is present, authorized/revalidated, and matches the current request; then apply the requested class rule (topic fact: `subject_person_id == dialogue_subject` + `fact_matches_topic`/exact topic; direct identification/pronoun: 4.1 rule; overview: 4.2a rule). `RetrievalOrigin.continuation` by itself is not a relevance signal.
- **Authorization conditions**: existing fresh admission/revalidation for carried subject and all selected units; no pending candidate ambiguity, sensitive boundary, or revoked/unauthorized dependency.
- **Selection limit**: only the carried subject and the current request's selected evidence; no transcript content as evidence, no other people, no new retrieval beyond existing route behavior.
- **Dependencies**: carried `dialogue_subject` `person:subject` persists for existing continuity; current units/relations/provenance; no target promotion (e.g. `relation_person` possessive follow-up keeps anchor).
- **Negative cases**: no qualifying prior subject => no carry (general/unknown handling); revoked/unauthorized carried subject => no carry and `abstain`/`revoked_dependency`/`no_data` as applicable, no stale evidence; topic mismatch => `irrelevant`/`indeterminate`.
- **Indeterminate behavior**: carry exists but no deterministic topic/predicate match => `indeterminate` (do not invent facts). No-data possessive/fact follow-up may abstain `no_data` retaining authorized subject *source* only where existing B3.2/source behavior requires it (e.g. `Háblame sobre su infancia` with subject source), with copy using the closed follow-up topic code; never claim the requested topic has no data using unverified history.

#### 4.8b Accepted-offer continuations

- **Intent/request class**: `is_continuation_reply`/`is_acceptance`/`is_topic_selection` against an immediately previous assistant offer (or memory query that cited sources), with no pending candidates and no recent sensitive boundary (existing conditions).
- **Subject**:
  - memory continuation: `dialogue_subject` may be `None` (record-level multi-participant memory); no exclusive owner; `claim_subject_id` may be `None`;
  - fact continuation: verified person from the cited fact(s) subject, requiring all cited facts share that subject; `dialogue_subject` = that person; `claim_subject_id` = subject;
  - person continuation: verified subject person from cited `person:subject` source (`dialogue_subject`); re-retrieval excludes previously cited ids.
  - no stored data: no subject, units, dependencies, or sources; `social`/`no_stored_data_social`.
- **Requested predicate/scope**: continue only the previously offered/cited stored records; offer text is untrusted and never authority.
- **Positive deterministic signal**: validated continuation origin **plus** previous turn's persisted contract-derived response sources include the relevant entity ids, **plus** fresh re-admission/authorization/sensitivity/status succeeds, **plus** kind matches reloaded record:
  - memory: cited memory ids reloaded and admitted; select only those memories; memory content is quote-only stored narrative, no single-person attribution;
  - fact: cited fact ids reloaded, admitted/answerable, all owned by one verified subject; select only those cited facts (this rule supersedes `FactTopic.general` for continuations);
  - person: cited subject person authorized; use bounded overview rules on re-retrieved data excluding previously cited source ids; no duplicate/old sources.
- **Authorization conditions**: existing fresh admission and revalidation; sensitive boundary and pending ambiguity rules preserved; no user-offer text as evidence.
- **Selection limit**: only cited/reloaded ids (and for person continuation only new non-excluded person data under overview bounds); no broad retrieval of all subject data.
- **Dependencies**: cited memory/fact/person entities, participants/endpoints, provenance sources; subject dependency for person/fact continuation; dependencies persist for later revocation.
- **Negative cases**: no prior qualifying offer/cited source, pending ambiguity, sensitive boundary, revoked/unadmitted/filtered source, mixed fact subjects, or acceptance of an untrusted offer with no stored source => no grounded claims; no-stored-data path uses `social`/`no_stored_data_social` (or existing safe no-data typed outcome) with no sources; never repeat offer text as data.
- **Indeterminate behavior**: source revalidation/ownership incomplete or ambiguous subject => fail closed to typed abstain/no-stored-data; no fallback to `AnswerContext` or raw history.

### 4.9 Temporal orientation (`orientation_query`)

- **Intent/request class**: `Intent.orientation_query` from existing router.
- **Subject**: `dialogue_subject=None`; no units/candidates/dependencies/sources.
- **Requested predicate/scope**: current day/date/time/year from the code-provided clock.
- **Positive deterministic signal**: `contract.now` UTC code clock (no evidence relevance needed; code-provided clock is the sole authority).
- **Authorization conditions**: timezone-aware UTC `now`; no personal data access; no model time.
- **Selection limit**: clock only; renderer reads `contract.now`, never `datetime.now()` or `AnswerContext`.
- **Dependencies**: none; `source_refs=()`.
- **Negative cases**: no clock/invalid naive time => construction fails closed to typed abstain/safe unavailable, never personal claim or invented time; any personal evidence is excluded.
- **Indeterminate behavior**: orientation queries are always `grounded`/`grounded_clock` when the clock is valid; no evidence relevance uncertainty applies.

### 4.10 Non-evidence conversational outcomes (shortcuts/guards)

| Outcome/shortcut | Contract decision/reason | Units/subject/deps/sources/continuity |
|---|---|---|
| Sensitive topic requested/generic | `sensitive` / `sensitive_topic_requested` or `sensitive_topic_generic` | No units, subject, candidates, dependencies, sources, or continuity; preserve sensitive copy/blocked-topic guard. |
| Social greeting/thanks/farewell/acknowledgement/general chat/comments/unknown conversational | `social` / matching closed social reason; unknown/unintelligible -> `clarify`/`unintelligible_input` | No stored units/subject/deps/sources/continuity; social copy variant only; history/message never factual. |
| Accepted offer with no stored data (`_NO_STORED_CONTINUATION_REPLY`) | `social` / `no_stored_data_social` | No units/subject/deps/sources/continuity; safe fixed copy; never revive offer text. |
| Ambiguous anchor/person | `clarify` / `ambiguous_person` | Validated candidates only; no units/subject; candidate dependency/source refs only; copy uses bounded route term. |
| Provisional identity conflict | `clarify` / `identity_conflict` | No candidates (current rule), units, subject, deps, sources; untrusted display-only referent surface/description for copy; never a source/gap. |
| Missing subject (event/fact/relationship-role) | `clarify` / `missing_subject` | No units/subject/candidates/deps/sources; copy uses closed query/role kind. |
| Not-found person (`Eustaquio`) | `abstain` / `not_found` | No units/subjects/deps/sources; query term copy; service gap upsert stays outside contract unchanged. |
| Relational plan no evidence/unknown/blocked/unclassified | `abstain` / typed reason (`not_found`, `unavailable_access`, `unauthorized_access`, `no_data`, `unsupported_answer_class`, etc.) | No units/subject/candidates/deps/sources (preserve B3.2 no-source abstain behavior); pattern/role copy inputs only. |
| Fact/memory/event no data / indeterminate relevance | `abstain` / `no_data` or `indeterminate_relevance`/`unsupported_answer_class` | No claim units; subject dependency/source only where current B3.2/continuity behavior requires it (e.g. fact no-data subject source); no excluded/indeterminate text. |
| Unauthorized/invalid expression sources | Expression rejected; contract-only deterministic fallback renders the same frozen contract with canonical contract-derived sources. If fallback itself fails validation, fail closed to typed abstain with no claims. | Never retry raw `AnswerContext`; never accept responder-invented/changed sources; canonical `source_refs` only. |
| Sensitive/positive-topic output guard replacement (`SPONTANEOUS_SUPPRESSION_REPLY`) | Safety-suppression override at the service boundary: discard expression output and its sources, emit existing safe suppression copy with zero sources; contract remains frozen for audit, never mutated. | No claims; persist no sources, so continuity cannot carry claims from a suppressed output. Guards remain active. |

## 5. Semantic memory limits (B4.1/B4.2 preserved)

- B4.1/B4.2 conclusions remain binding: positive semantic similarity, ranking presence, person association, record authorization, and partial word overlap are not sufficient to declare a memory `relevant`. No production embedding threshold, reranker, classifier, or model is approved by R2.1.
- The only currently approved deterministic memory relevance signals are:
  1. `memory_participant_activity` with an explicit activity phrase and full conservative `activity_matches_memory` token-subset match plus admitted participant/role/ownership conditions;
  2. validated continuation/accepted-offer of previously cited stored memory sources under 4.8/4.8b;
  3. sensitive/social/abstain/clarification decisions applied before evidence claims.
- Generic semantic memory recall (e.g. free-text `¿Te acuerdas de...?` without a typed activity/continuation source) has **no approved positive deterministic signal**. It must classify all semantic hits as `indeterminate` and produce typed abstention with no memory text or sources (`indeterminate_relevance` when hits exist; `no_data` when no admissible hits).
- Any future semantic recall capability requiring a new deterministic strategy, threshold, reranker, classifier, or model needs separate explicit approval and a specification revision; R2.1 does not authorize it and does not invent one.
- Additional deterministic signals may be proposed later only if justified using existing demonstrated vocabulary/rules and tested without presenting them as universal semantic relevance. Currently none is approved beyond the reused signals above.

## 6. Sources, dependency categories, and historical B3.2 impacts

### 6.1 Dependency categories

R2.1 distinguishes four conceptual categories; all are validated in the contract and only authorized, relevant, verified data enters them. Persisted shape remains existing `ResponseSourceRef` (`entity_type`, `entity_id`, `usage_type`); no migration or schema change is introduced.

| Category | Purpose | Examples | Persisted? |
|---|---|---|---|
| Verbalized evidence | Claim content actually supported/expressed by grounded units. | Fact/relationship/memory/event/media unit entities; subject/related/endpoint entities required to name the claim. | Yes, through contract-derived `source_refs`. |
| Identification dependencies | Records needed to identify/verify the subject, target, related person, relationship hop, or participant even if not verbalized as a standalone claim. | `relation_person` anchor/target; `related_fact` relationship hop and target/anchor; memory/event/media participants; person display identity. | Yes, when required by claim truth/closure; included in `dependencies` and `source_refs` per existing usage semantics. |
| Provenance dependencies | Stored source records justifying evidence provenance. | `source:<source_id>` with `usage_type="provenance"` when a unit/record has stored `source_id`. | **Mandatory** whenever the stored evidence/dependency has a provenance `source_id` (see 6.2). |
| Continuity/revocation dependencies | Dependency closure required to carry subject/candidates/topic and later revalidate/revoke them. | Subject person dependency, candidates, carried source entities, provenance/relationship/fact dependencies. | Yes, via persisted response sources plus existing narrow window metadata; `ContinuityPolicy.required_dependencies` must be a subset of contract dependencies. |

Rules:

- `source_refs` remains derived only from validated units, required dependencies, decision, subject/candidate policy, and safety-suppression override; never responder-supplied.
- Person dependency usage is relative to `dialogue_subject`: `subject` for dialogue subject, `related` for other people, `candidate` for clarification candidates; entity roles/participants/endpoints remain complete in ownership metadata.
- Supporting/identification dependencies that are not verbalized (for example a `related_fact` relationship hop) still require original-record validation, relevance classification under the class rule, and deterministic dependency closure.
- Provenance sources are mandatory for units/dependencies with stored `source_id`; missing provenance is never inferred. This strengthens revocation truthfulness and requires the historical expectation changes below.
- `ContinuityPolicy` remains the only continuity structure; R3.3 persists required dependencies through existing response sources so R3.4 can revalidate/revoke them. R2.1 does not change current continuity behavior.
- Safety guard suppression discards final claims/sources and persists zero sources; no source is persisted merely because it was in the superseded expression output.

### 6.2 Mandatory provenance dependency decision and exact likely historical B3.2 source expectation impacts

B3.2 demo seed records (relationship/fact/memory/event/media) have stored `source_id` provenance. Under R2.1, provenance source dependencies are mandatory and persisted whenever a grounded/sealed unit or required identification dependency has a stored provenance source. Therefore the following are the **exact likely historical B3.2 source expectation changes** once contract activation is separately authorized (corpus/tests are NOT modified by R2.1):

Approval status: R2.1 consolidation explicitly approves the three temporary `indeterminate_relevance` abstentions and records them separately from the provenance source deltas. The ten approved intentional deltas are: six memory participant provenance source additions, one event provenance source addition, and three temporary semantic-memory abstentions (see section 6.4). Original B3.2 corpus/results remain preserved unchanged.

1. **Six memory participant provenance source additions (intentional provenance deltas; `source` added due mandatory provenance)**:
   - `mp_fishing_canonical_followup` T1: `["person", "memory"]` -> `["person", "memory", "source"]`.
   - `mp_fishing_variants` T1: `["person", "memory"]` -> `["person", "memory", "source"]`.
   - `mp_fishing_variants` T2: `["person", "memory"]` -> `["person", "memory", "source"]`.
   - `mp_event_only_excluded_then_positive` T2: `["person", "memory"]` -> `["person", "memory", "source"]`.
   - `mp_role_none_probe_then_positive` T2: `["person", "memory"]` -> `["person", "memory", "source"]`.
   - `mp_unknown_anchor_then_positive` T2: `["person", "memory"]` -> `["person", "memory", "source"]`.
2. **One event provenance source addition (intentional provenance delta; `source` added due mandatory provenance)**:
   - `event_maria_sunday_then_orientation` T1: `["person", "event"]` -> `["person", "event", "source"]`.
3. **Three temporary generic semantic-memory abstentions (explicitly approved intentional deltas; no memory text/sources)**:
   - `mp_fishing_canonical_followup` T2: previous answer quoted `memory:fishing`/`memory:dancing` with `source_types: ["memory"]`; abstain (`indeterminate_relevance`; semantic hits exist but no approved deterministic authority), no sources, no memory quote.
   - `memory_dancing_then_cruise_abstention` T1: previous answer quoted `memory:dancing` with `source_types: ["memory"]`; abstain (`indeterminate_relevance`), no sources, no memory quote. T2 (`no_data`/no hits) remains abstain with no sources.
   - `probable_paco_bread_then_fishing_memory` T2: previous answer quoted `memory:fishing`/`memory:dancing` with `source_types: ["memory"]`; abstain (`indeterminate_relevance`), no sources, no memory quote.
4. **Additive source expansions tolerated by historical `source_types_include` checks (actual persisted source sets expand; no exact-list update required but behavior differs)**:
   - `person_javi_pronoun_continuity` T1/T2 and `unknown_person_gap_then_known_person` T2: identity relationship answer adds other endpoint `person:carmen` as `related` and relationship provenance `source:family_records` as `provenance`, alongside existing required `person:javi` and `relationship:javi_carmen`; `source_types_include: ["person","relationship"]` still passes, require-source keys remain satisfied.
   - Any other scenario using `source_types_include`/usage-include where contract closure adds required related/provenance sources is additive only and must remain within approved truthfulness; exact-list scenarios remain unchanged as listed in 6.3 except items above.
5. **Preserved exact source expectations** (no change): all `rp_*` relation_person turns already include `["person","relationship","source"]`; all positive `rf_*` related_fact turns already include `["person","fact","relationship","source"]`; all `expect_no_sources` relational/fact/memory/activity/sensitive/general-chat/orientation abstentions and social turns remain source-free (including the three semantic turns above becoming source-free); fact follow-up `["person"]` subject-only abstains (`rp_daughter_non_promotion` T2, `rf_occupation_target_continuity` T2, `rf_wife_hobby_continuity` T2, `rf_partner_residence_continuity` T2, `person_javi_pronoun_continuity` T3, `fact_antonio_hobby_then_followup` T2, `sensitive_hospital_then_pending_politics` T2) remain `["person"]` with same subject/forbidden-target keys; `rp_ambiguous_anchor_probe` candidate sources remain `["person"]`; `memory_dancing_then_cruise_abstention` T2 remains source-free; `unknown_person_gap_then_known_person` T1 gap remains source-free.
6. **No corpus/test/result edits**: `scripts/b3_2_eval/corpus.json`, `scripts/b3_2_eval/results/b3_2_results.json`, and tests remain untouched and preserved by R2.1. Future expectation changes must be explicit approved deltas matching 6.2/6.3/6.4, never hidden regressions.

### 6.3 B3.2 impact matrix (historical vs proposed contract-mediated behavior)

| Scenario / turn class | Previous behavior | Proposed contract behavior | Previous sources | Proposed sources | Intentional change? | Possible regression | Justification |
|---|---|---|---|---|---|---|---|
| `rp_daughter_non_promotion` T1; `rp_mother_and_grandmother_reverse`; `rp_spouse_and_partner_both_directions`; `rp_lowercase_accentless`; `rp_probable_relation_probe` | Typed relation answer from anchor, target named, probable uncertainty when applicable. | Same; `dialogue_subject` remains anchor, relationship claim subject target, exact typed orientation; continuity anchor preserved (`rp_daughter` T2 continues Carmen, forbids María). | Exact `["person","relationship","source"]` (probable usage `probable_fact`). | Same exact types/roles/keys; provenance mandatory already present. | No behavioral change. | None if dialogue/claim separation implemented. | Preserves B3.2 source roles and non-promotion of target. |
| `rp_unknown_anchor_abstains`; `rp_pending_other_not_surfaced`; `rp_unclassified_relation_probe` | Typed abstain no invented target. | Typed `abstain` with no subject/deps/sources; unclassified/other excluded. | `expect_no_sources`. | Same no sources. | No. | None. | Fail-closed typed abstention. |
| `rp_ambiguous_anchor_probe` T1/T2 | Ambiguous candidates reply, no selection. | `clarify`/`ambiguous_person` validated candidates, bounded term copy. | Person candidates `["person"]` candidate usage. | Same candidate sources/usage. | No. | None. | Preserves non-collapse and copy term field. |
| `rp_ambiguous_anchor_probe` T3 | General chat `Te escucho.` no sources. | `social`/`general_chat` with closed continuation copy variant. | No sources. | No sources. | Copy mechanism only. | None if social variant preserves copy. | Preserves history-dependent fixed copy without history-as-evidence. |
| All positive `rf_*` related-fact turns (`rf_occupation_target_continuity` T1, `rf_missing_residence` T2, `rf_wife_hobby_continuity` T1, `rf_partner_residence_continuity` T1, `rf_unknown_child...` T2, `rf_probable_relation_probe` T1) | Target facts via exact relation plan, probable path downgrade. | Same; target is dialogue/claim subject, anchor related, relationship hop is identification dependency, exact types/topics. | Exact `["person","fact","relationship","source"]` (or usage include) with required keys. | Same exact types/keys; mandatory provenance already present. | No. | None if relationship hop dependency closure includes both persons/relationship/fact/source. | Preserves target-relative ownership and probable downgrade. |
| `rf_*` abstains (`rf_missing_residence` T1, `rf_probable_relation_probe` T2, `rf_unclassified_relation_probe`, `rf_unknown_child` T1) | Typed no-data abstain no source/anchor fact. | Same typed abstain no subject/deps/sources; cross-person/orientation/type mismatches `irrelevant`/excluded. | `expect_no_sources`. | Same no sources. | No. | None. | Prevents anchor fact leakage. |
| `rf_continuity_revoke_hop`; `rf_continuity_revoke_fact` T1/T2 | T1 grounded related fact with hop/fact keys; T2 existing window revalidation breaks carry, general chat no sources. | R3.3 preserves current narrow window behavior; T1 contract sources include hop/fact/subject/provenance; T2 unchanged until R3.4 formalization. | T1 require keys; T2 forbids keys/no sources. | T1 same required keys + mandatory provenance types as above; T2 same no sources. | No in R3.3; R3.4 later formalizes revocation. | Must not weaken current revalidation. | Preserves existing dependency/revocation expectations. |
| `mp_fishing_variants` T1/T2; `mp_event_only_excluded_then_positive` T2; `mp_role_none_probe_then_positive` T2; `mp_unknown_anchor_then_positive` T2; `mp_fishing_canonical_followup` T1 | Memory participant activity answers matching full conservative activity, people/memory text. | Same; `dialogue_subject` anchor, related participant, memory claim anchor participant, full participant ownership/roles; mandatory provenance source. | Exact `["person","memory"]` with subject/related/memory usage keys. | Exact `["person","memory","source"]` (adds provenance source; required keys/usage unchanged). | Yes: mandatory provenance source observation. | Corpus exact list will fail until approved delta; behavior text otherwise preserved. | Provenance dependency mandatory for truthful revocation/source closure. |
| `mp_fishing_canonical_followup` T1; other plan memory participant turns | Same as above. | Same as above. | Same. | Add `source` exact. | Yes (source only). | Exact corpus delta. | Same justification. |
| `mp_irrelevant_activity_abstains`; `mp_event_only_excluded_then_positive` T1; `mp_role_none_probe` T1; `mp_unknown_anchor` T1 | No matching activity/role/event-only/unknown anchor abstain no sources. | Same typed abstain no sources; no generic memory fallback. | `expect_no_sources`. | Same no sources. | No. | None. | Conservative relevance limits preserved. |
| `mp_fishing_canonical_followup` T2; `memory_dancing_then_cruise_abstention` T1; `probable_paco_bread_then_fishing_memory` T2 | Semantic memory query quotes stored memory/hits (`fishing`/`dancing`). | Intent `memory_query` without approved activity/continuation signal: all semantic hits `indeterminate`; typed abstain (`indeterminate_relevance`), no memory quote/sources. | `["memory"]`; required memory keys. | No sources; abstain copy no memory content; expectation becomes abstention/no-sources. | Yes: necessary temporary safety abstention due B4.1/B4.2 rejection of semantic authority; explicitly approved in 6.4. | Functional recall loss for these turns; approved as temporary intentional delta pending R3.6 recovery debt, not hidden. | No approved deterministic positive signal; fail closed honest abstention. |
| `memory_dancing_then_cruise_abstention` T2 | No-overlap cruise abstains no sources. | Typed `abstain`/`no_data` no sources. | `expect_no_sources`. | Same. | No. | None. | Preserved. |
| `person_javi_pronoun_continuity` T1/T2; `unknown_person_gap_then_known_person` T2 | Direct identification relation answer, relation keys; follow-up/pronoun carry. | Same direct identification relation rule; `dialogue_subject` Javi; relationship endpoint Carmen related + provenance source added by closure. | `source_types_include: ["person","relationship"]`; require keys person:javi/relationship:javi_carmen. | Include check still passes; actual sources add `person:carmen` related and `source:family_records` provenance. | Additive truthful sources; no answer change. | Minimal: stricter consumers expecting only two sources would see additions (historical include expectations tolerate). | Dependency closure and provenance truthfulness. |
| `person_javi_pronoun_continuity` T3; `fact_antonio_hobby_then_followup` T2; possessive follow-up no-data turns (`rp_daughter` T2, `rf_*` T2) | Fact follow-up abstains honestly with subject source; copy names subject + carried topic label. | `abstain`/`no_data`, subject dependency/source retained only where existing behavior requires; closed follow-up topic copy; no target promotion. | Exact `["person"]` with subject key, forbidden target key. | Same exact subject-only source/key; no new provenance because no unit. | No. | None if carry integrity preserved. | Preserves narrow continuity and honest no-data copy. |
| `fact_antonio_hobby_then_followup` T1; specific fact turns (`rf_missing_residence` T2; `probable_paco_bread_then_fishing_memory` T1; `sensitive_hospital_then_pending_politics` T2) | Topic-scoped fact answer/no-data; probable/verified phrasing; pending/sensitive withheld. | Same using `fact_matches_topic` (non-general), subject ownership, answerability/epistemic preservation; general broad rule only for explicit `FactTopic.general`; sensitive/pending precedence preserved. | Include/usage keys; exact `["person"]` for no-data politics; include person/fact/source for positive facts. | Same expectations; provenance mandatory already satisfied for positive facts; no-data stays person-only. | No. | None. | Preserves demonstrated fact vocabulary and withholding. |
| `event_maria_sunday_then_orientation` T1 | Confirmed future event answer; exact person/event sources. | Event relevance rule: subject participant, planned/confirmed, `start_at >= contract.now`; event display title/start_at; contract copy same; mandatory provenance source. | Exact `["person","event"]`, usage `confirmed`, keys person:maria/event:maria_visit. | Exact `["person","event","source"]` (adds provenance source); same keys/usage/answer. | Yes: mandatory provenance source addition. | Corpus exact list needs approved delta; behavior text preserved. | Provenance truthfulness/revocation; event display contract-only. |
| `event_maria_sunday_then_orientation` T2 | Orientation uses code clock, no sources. | `grounded`/`grounded_clock`, `contract.now` only, no units/subject/deps/sources. | `expect_no_sources`. | Same. | No. | None. | Clock grounding preserved. |
| `general_chat_no_sources`; social turns; `sensitive_hospital_then_pending_politics` T1 | Safe fixed social/sensitive copy, no sources/claims. | `social` closed variant / `sensitive` with existing sensitivity outcome; no stored units/subject/deps/sources/continuity; guard active. | `expect_no_sources`. | Same. | Copy routed through closed variant only. | None if variants preserve Spanish copy. | No history/user text as evidence; sensitive/positive guards preserved. |
| `unknown_person_gap_then_known_person` T1 | Not-found abstain + gap upsert, no sources. | `abstain`/`not_found` with term copy, no subject/deps/sources; gap upsert remains service-side independent. | `expect_no_sources`; expect gap. | Same. | No. | None. | Gap behavior and fail-closed abstention preserved. |
| `rp_ambiguous_anchor_probe` T3 and other general/social turns with history | History/style selects fixed copy variant (`Te escucho.`, etc.). | Builder selects closed social variant before contract; contract stores variant, not history; renderer outputs fixed copy. | No sources. | No sources. | Implementation mechanism only. | None if all existing variants covered. | Preserves copy without history as evidence. |
| `sensitive_hospital_then_pending_politics` T2 | Pending political fact withheld; abstain with subject source. | Fact relevance/admission excludes pending; typed abstain no personal claim; existing subject source retained only where current behavior requires. | Exact `["person"]` with person:antonio key, forbidden pending fact key. | Same. | No. | None. | Status/epistemic preservation and sensitive policy. |
| All `rp_*`/`rf_*` exact source sets already containing `source` | Provenance source present. | Same plus any missing identification dependency (persons/hops) as required by closure; for relation_person both persons already expected. | Existing exact/include sets. | Preserved exact sets for rp/rf; additive only where include checks tolerate (`person_javi`, `unknown_person`). | No unexpected exact changes beyond 6.2. | None if closure roles align with B3.2 expected keys. | Minimal truthful source closure. |

**Necessary abstentions vs avoidable losses**: the three generic semantic-memory turns in 6.2 item 3 are necessary fail-closed abstentions under the current unapproved semantic authority; they are explicitly approved in 6.4 as temporary intentional historical deltas and acknowledged temporary recall loss pending planned R3.6 recovery debt. Source-type additions in 6.2 items 1 and 2 are approved intentional truthful provenance improvements, not regressions. Under the rules in section 4, no other B3.2 functional loss is expected; any additional B3.2 divergence found during future authorized verification is a blocker/possible regression to report, not to hide in expectation edits.

### 6.4 R2.1 consolidation record: approved deltas and R3.6 recovery debt

- **Explicit approval recorded**: the three temporary generic semantic-memory abstentions (`mp_fishing_canonical_followup` T2, `memory_dancing_then_cruise_abstention` T1, `probable_paco_bread_then_fishing_memory` T2) are explicitly approved as temporary `indeterminate_relevance` abstentions with no memory text or sources, pending safe semantic-memory recovery under R3.6.
- **Ten separate intentional deltas (approved)**:
  1. Six memory participant provenance source additions: `mp_fishing_canonical_followup` T1; `mp_fishing_variants` T1; `mp_fishing_variants` T2; `mp_event_only_excluded_then_positive` T2; `mp_role_none_probe_then_positive` T2; `mp_unknown_anchor_then_positive` T2.
  2. One event provenance source addition: `event_maria_sunday_then_orientation` T1.
  3. Three temporary `indeterminate_relevance` abstentions: `mp_fishing_canonical_followup` T2; `memory_dancing_then_cruise_abstention` T1; `probable_paco_bread_then_fishing_memory` T2.
- **R3.6 planned safe semantic-memory recovery debt**: safe recovery of generic semantic-memory recall is registered as planned R3.6 debt only. R3.6 is not implemented or authorized by R2.1; it approves no model, embedding threshold, reranker, classifier, retrieval implementation, or new semantic strategy. Any R3.6 work requires a separate specification revision and explicit approval.
- **Original B3.2 preservation**: `scripts/b3_2_eval/corpus.json`, `scripts/b3_2_eval/results/b3_2_results.json`, and existing tests are preserved unchanged by this consolidation; no corpus/results/config/DB/service/code/test change is made here.

## 7. Anticipated R3.1 and R3.2 changes (future authorized work, not implemented here)

### 7.1 R3.1 domain core changes expected

- Replace the dual-purpose `subject` semantics with optional `dialogue_subject` (and compatibility alias policy if needed); document that it is the conversation/source anchor, not ownership proof.
- Allow optional `claim_subject_id` on multi-participant memory/event/media record-level units; keep it required for facts/relationships and person-anchored claims; update ownership validation per 2 and 4.
- Relax grounded validation to per-unit ownership/request-role validation; no requirement that all units share one claim subject; retain cross-person isolation and exact ownership.
- Add immutable typed display/copy value objects per section 3 (contract copy inputs and unit display snapshots), with validation, frozen/tuple collections, and tests preventing free-form/evidence leakage.
- Add explicit dependency categories (conceptual and/or thin frozen metadata) for identification/provenance/continuity-revocation; make stored provenance source dependencies mandatory for units/dependencies with `source_id`; derive dependency roles relative to `dialogue_subject`; support supporting identification dependencies that need not be verbalized; maintain exact `source_refs` derivation and `ResponseSourceRef` shape.
- Preserve `AnswerContract` closed decisions/reasons/immutability/validation; document safety-suppression override as a service output-safety outcome that does not mutate the frozen contract and persists zero sources.
- Update R3.1 tests for dialogue/claim subject separation, relation_person anchor/target example, optional multi-owner record-level claim subject, display/copy immutability and no-evidence behavior, dependency categories/roles, and preserved response/API shapes.

### 7.2 R3.2 relevance/classifier changes expected

- Extend `RelevanceRequest` (or a typed request adapter consumed by the builder) with the closed request-class inputs needed by section 4: query class/scope, `dialogue_subject_id`, permitted claim-subject roles, exact fact topic/types, exact oriented relationship types/role, memory activity/participant roles, event upcoming/status/time scope, explicit media request/overview-primary-photo scope, continuation/accepted-offer carried source ids and revalidation state, and semantic-only origin flag. Reuse existing route/plan/parser outputs; do not add a second retrieval/route engine.
- Implement the deterministic rules in section 4:
  - direct identification relationship rule; explicit general overview bounded ladder (relations > facts > primary photo > subject-only, no memory-by-association); explicit general-fact `FactTopic.general` rule limited to subject-owned facts; keep general_chat/unknown/stray-general indeterminate;
  - relation_person target claim subject/dialogue anchor roles; relationship-role stored-vs-oriented type mapping; related_fact identification dependency relevance; revoked/negative orientation cases;
  - event rule (participant + planned/confirmed + future `start_at >= now`, negative cancelled/completed/past/other participant; documented lack of day/date parsing);
  - media rule (explicit closed media request or overview primary photo; established `MediaPerson` ownership; metadata-only; no association-only relevance; non-primary/non-photo/legacy primary-only negative/indeterminate);
  - memory participant rule preserved using `activity_matches_memory`; memory-in-overview not relevant solely by association; generic semantic memory remains indeterminate; accepted-offer and follow-up continuation rules require validated carried source ids/dependency + current request match;
  - orientation clock is a decision/clock rule, not item relevance.
- Add negative/limitation tests for every rule: cross-person/wrong orientation, event lifecycle/time/participant, media ownership/primary/request scope, general-view bounds (no indiscriminate association), memory activity partial/negation/synonym/semantic, generic semantic abstention, continuation revocation/no-carry, accepted-offer no-source/no-stored-data, and no new model/threshold/reranker/classifier policy.
- Update R3.2 documentation/tests for the intentional `FactTopic.general` explicit-class change, event/media positive rules, and new request descriptor; preserve existing reuse limits and demonstrated lexical limits.

## 8. R3.3 and R3.4 dependencies

- **R3.3 dependency on R2.1 and R3.1/R3.2**: R3.3 cannot safely construct contracts or render contract-only copy until R2.1 is approved and the minimal R3.1 changes (dialogue/claim subject separation, display/copy fields, dependency categories/provenance closure) and R3.2 changes (request descriptor, query-class relevance rules, event/media/general/continuation rules) are implemented and verified. R3.3 must not work around missing fields by reading `AnswerContext` or injecting free-form context text into the contract.
- **R3.3 responsibilities**: construct one frozen contract at the documented boundary on every assistant path/shortcut (disambiguation selection, provisional identity conflict, accepted offers/no-stored-data, relational plans, relationship roles, semantic memory query -> typed abstain, structured person/fact/event, orientation, general/social/sensitive, service guards); validate sources; render via contract-only deterministic renderer using display/copy fields; preserve Spanish copy via closed templates; enforce contract-only fallback; keep safety guards and zero-source suppression; preserve knowledge-gap/claim ingestion outside contract; keep `Response`/`ChatResult`/API/DB shape unchanged.
- **R3.3 must not change continuity**: it must preserve existing narrow window subject/candidate behavior by persisting contract-derived `person:subject` source for `dialogue_subject` and correct related/candidate roles (so relation_person anchor stays continuity subject); it must not promote `claim_subject_id` (for example María in `relation_person`) to `person:subject`; no second continuity structure.
- **R3.4 dependency on R3.3**: R3.3's dependency closure (identification, provenance, unit, subject/candidate, supporting hops) and persisted `source_refs` are the input for R3.4. R3.4 must derive carry and revocation only from contract-derived persisted metadata and existing narrow window rules; if R3.3 omits provenance/identification dependencies, R3.4 cannot revoke dependent continuity/claims completely. R3.4 must invalidate claims/continuity when any dependency is removed/unauthorized/status-changed/re-admission-failed/sensitivity-invalidated, preserve no partial carry/stale resurrection, and keep ambiguity/sensitive/unrelated/provisional boundaries. R3.4 will formalize what R3.3 preserves; R2.1 does not authorize changing R3.4 behavior early.
- **R3.3/R3.4 must not** add migrations/schema columns, a second retrieval/policy/continuity pipeline, provider free generation, new dependencies/models, or source shapes; experimental constrained rewrite remains draft-only and non-production.
- **Legacy/non-protected isolation**: protected production routes require productive `EvidenceAdmission`/authorized scope and contract construction; legacy `admission is None` paths are non-production only, explicitly isolated/flagged, not enabled in production, and not a competing production path. R3.3/R3.5 must resolve test harness handling without silently making legacy raw-context responses production-eligible.

## 9. Remaining blockers and risks

1. **Generic semantic memory recall remains unsupported**: no approved deterministic relevance signal beyond activity/continuation; B4.1/B4.2 reject similarity/rank/association/authorization/partial overlap. R2.1 specifies honest abstention, explicitly approved in 6.4 as three temporary B3.2 deltas. Safe recovery is tracked as planned R3.6 debt only; enabling semantic recall requires separate explicit approval of a new deterministic strategy or calibrated policy; no threshold/reranker/classifier/model/retrieval implementation is approved.
2. **Local protected working-tree files**: `app/llm/deterministic.py` and `app/llm/prompt_builder.py` have pre-existing local modifications and `recursos/` is untracked. R2.1 touches none of them. R3.3 implementation must decide/confirm a separate pure contract renderer/fallback module or an explicitly authorized preservation strategy; do not overwrite/revert/accidentally include those changes.
3. **Approval status of this amendment and changed expectations**: R2.1 consolidation explicitly approves the three temporary semantic-memory abstentions and the ten separate intentional deltas recorded in 6.4 (six memory participant provenance source additions, one event provenance source addition, three abstentions); planned safe semantic-memory recovery is R3.6 debt only. R3.3 remains blocked pending the required R3.1/R3.2 implementation and R1 isolation gate. Original B3.2 corpus/results/tests remain unchanged; future approved deltas must be explicit, never hide regressions.
4. **Display/copy sufficiency**: social history-dependent variants, positive-topic selection, provisional referent clarification surface, relationship role/relation labels, event/memory/media copy, and sensitive copy variants require the R3.1 frozen fields and exact closed templates; implementation must prove contract-only rendering preserves safe Spanish copy without free-text bypass. Existing legacy responder tests (e.g. direct `DeterministicResponder` tests) may need authorized adaptation or remain non-production legacy; they are not B3.2 historical results.
5. **Safety suppression semantics**: the service guard can replace a contract-rendered/expression output with safe suppression and zero sources; this is an output-safety override over a frozen contract, not contract mutation. R3.3 tests must verify no source persistence/continuity carry after suppression and that guards cannot be bypassed by expression/fallback.
6. **Media explicit request signal**: current router has no media intent/parser; R3.2/R3.3 need the closed deterministic media request-class signal (or media stays indeterminate except overview primary photo). This must be approved as minimal deterministic routing, not a model/semantic classifier.
7. **Event temporal precision limits**: existing event query has no day/date parser; relevance uses subject participation + planned/confirmed + future `start_at >= now`, not exact Sunday/date matching. Do not claim exact date filtering unless an approved deterministic parser exists.
8. **Relationship-role directed-role limits**: current parsed roles are symmetric spouse/partner; future directed roles require explicit anchor-relative to oriented-target mapping before classification. Stored-vs-oriented type mistakes must remain `irrelevant`.
9. **Multi-owner/non-person grounding**: optional `dialogue_subject`/`claim_subject_id=None` for record-level multi-participant memory/event/media claims must be implemented consistently in validation/rendering; otherwise accepted-offer memory continuation must fail closed to social/abstain. No forced unique owner.
10. **`admission is None` isolation**: legacy/test paths using raw `AnswerContext` must be explicitly non-production and separated from contract-mediated protected routes; exact harness flag/verification approach needs R3.3/R3.5 approval.
11. **Residual lexical/semantic limits**: `fact_matches_topic` and `activity_matches_memory` remain shallow deterministic rules; synonyms, morphological variants outside rules, negation/antonyms, paraphrases, pronouns, and pragmatic implication can be missed and must yield `indeterminate`/conservative behavior. Sensitive matching remains lexical/theme-based; existing conservative guards remain necessary.
12. **R1 isolation gate**: any future implementation/test/verification remains gated on R1 isolation validation recorded before app/Alembic imports and before any DB/model/runtime access; R2.1 itself authorizes no execution.

## 10. Updated acceptance criteria (R2.1-superseding)

The original R3.1–R3.5 criteria above remain historical R2 text; for future implementation, these R2.1-updated criteria apply where they differ:

### R2.1 amendment acceptance (this deliverable)

- Only `docs/answer-contract-r3-spec.md` is modified; existing R2 specification text is preserved; amendment is identifiable as R2.1 and written in English.
- No behavior is implemented; no code/tests/corpus/DB/services/git changes; R3.3 remains explicitly blocked pending approval.

### R3.1 (updated)

- Contract distinguishes optional `dialogue_subject` from per-unit `claim_subject_id`; relation_person anchor continuity and target claim subject both work; no second subject/continuity structure; cross-person isolation and original-record ownership enforced per unit.
- Optional `claim_subject_id=None` is supported only for record-level multi-participant memory/event/media with complete structured ownership; facts/relationships require it.
- Immutable typed display/copy fields exist for all rendering needs in section 3; no arbitrary free-text factual path; no history/user/provisional text as factual content except explicitly marked untrusted clarification copy; mutation tests fail closed.
- Dependency categories (verbalized, identification, provenance, continuity/revocation) are represented/validated; provenance source dependencies mandatory when stored `source_id` exists; `source_refs` exact derivation and `ResponseSourceRef` shape preserved.
- All closed decisions/immutability/validation invariants remain; safety-suppression override documented without contract mutation.

### R3.2 (updated)

- Each query class in section 4 has explicit deterministic inputs, positive signal, authorization, selection limits, dependencies, negative cases, and indeterminate behavior; classifier outputs exactly `relevant`/`irrelevant`/`indeterminate`.
- Direct identification, bounded general person overview, explicit general facts, relation_person/relationship-role/related_fact, event, media, memory participant, continuation, accepted-offer, and orientation rules behave as specified; no association-only/authorization-only/retrieval-only/semantic-score-only relevance.
- Generic semantic memory remains `indeterminate` and abstains; the three temporary `indeterminate_relevance` abstentions are explicitly approved in 6.4; no model/threshold/reranker/classifier/retrieval implementation or new semantic strategy is approved.
- Negative/limitation tests cover cross-person, wrong orientation, event lifecycle/time, media ownership/primary/request, general-view bounds, semantic memory, partial/negated/synonym activity, continuation/accepted-offer revocation/no-source, and general-chat/unknown.
- R3.2 documentation/tests updated for intentional `general` explicit-class and event/media/continuation changes; existing R3.2 reuse limits preserved.

### R3.3 (updated; remains blocked)

- Blocked until R2.1 approval, R3.1/R3.2 changes implemented/approved, and R1 gate passes. No implementation is authorized by R2.1.
- When authorized: every assistant path/shortcut constructs exactly one immutable contract; deterministic renderer and fallback consume contract only (including display/copy fields, `contract.now`, `dialogue_subject`, claim subjects, dependencies/sources); no raw `AnswerContext`/repositories/history/message access; Spanish copy preserved via closed templates.
- Contract source normalization rejects added/removed/invented/duplicated/unauthorized sources and renders canonical contract refs; safety guards replace with zero sources and never mutate contract; knowledge-gap/claim ingestion remain side effects outside contract; response/API shape unchanged.
- B4.2 failures blocked: injection marker rejected, cross-person misattribution rejected, irrelevant authorized fallback evidence excluded; generic semantic memory abstains; provenance/dependency closure persisted.

### R3.4 (updated)

- Continuity/revocation derived only from contract-derived persisted metadata: `dialogue_subject`/`person:subject` roles, candidates, identification/provenance/unit dependencies, and existing narrow window rules; relation_person anchor continues and target never promoted; accepted offers only cited/revalidated sources; transcript/provisional referents never sources.
- Every dependency category persisted by R3.3 is revalidated; removal/unauthorized/status change/re-admission failure/sensitivity invalidation of any dependency invalidates dependent claims/continuity with no partial carry/stale resurrection; ambiguity/sensitive/unrelated/provisional boundaries break carry; existing revocation behavior preserved and formalized.

### R3.5 (updated)

- R3.5 must not claim unchanged historical B3.2 `32/32`, `67/67`, `560/560` for contract-mediated behavior where approved R2.1 deltas apply. It must preserve historical artifacts/results unchanged and verify the contract-mediated deterministic corpus against the ten explicitly approved expectation deltas recorded in 6.4 (six memory participant provenance source additions; one event provenance source addition; three temporary generic semantic-memory abstentions) with no unapproved regressions.
- All unaffected B3.2 scenarios/turns remain behaviorally preserved (apart from approved additive truthful sources where include checks tolerate them); exact source expectation changes are limited to section 6.2 and approved in 6.4; any additional divergence is a blocker, not a hidden corpus edit.
- Existing `AnswerContext` producers/consumers and `Response`/source persistence remain compatible; no duplicate policy/retrieval/continuity path; constrained rewrite remains opt-in experimental draft-only; production default deterministic without free generation; R1 isolation validation remains mandatory before verification; evidence recorded separately and no model adoption implied.

### R3.6 (planned safe semantic-memory recovery debt; not authorized)

- Safe recovery of generic semantic-memory recall is planned R3.6 debt only. R2.1 approves no model, embedding threshold, reranker, classifier, retrieval implementation, or new semantic strategy for it. Any R3.6 work requires a separate specification revision and explicit approval; the three temporary `indeterminate_relevance` abstentions remain in force until then.

**End of R2.1 amendment. No behavior is implemented by this document; R3.3 remains blocked pending the required R3.1/R3.2 implementation and R1 isolation gate.**
