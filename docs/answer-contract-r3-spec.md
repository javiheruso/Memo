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
