"""In-memory evaluation of the two isolated embedding spaces."""

from __future__ import annotations

import time
from dataclasses import asdict
from typing import Any

from app.domain.enums import Intent, SensitivityLevel
from app.retrieval.intent_router import IntentRouter

from harness.embedding_spaces import (
    TextSpaceEmbedder,
    corpus_texts,
    rank_in_space,
)
from harness.fixtures import FixtureBundle, queries_for_split
from harness.metrics import (
    Candidate,
    QueryOutcome,
    aggregate_by_category,
    aggregate_outcomes,
    calibrate_threshold,
    compute_query_outcome,
)
from harness.policy import (
    apply_policies,
    assert_production_status_filter_absent,
    forbidden_reasons,
    production_status_policy,
    to_candidates,
)
from harness.types import MemoryRecord, ProfileRecord, QueryRecord


def _summary_ms(values: list[float]) -> dict[str, float]:
    if not values:
        return {"mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    ordered = sorted(values)
    return {
        "mean": sum(ordered) / len(ordered),
        "p50": ordered[len(ordered) // 2],
        "p95": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))],
        "max": ordered[-1],
    }


def _candidate_dicts(candidates: list[Candidate]) -> list[dict[str, Any]]:
    return [asdict(candidate) for candidate in candidates]


def _outcome_dict(outcome: QueryOutcome) -> dict[str, Any]:
    return asdict(outcome)


def _rank(
    query: QueryRecord,
    query_vector,
    corpus: dict,
    records: dict[str, MemoryRecord],
    rank_ms: list[float],
) -> list[Candidate]:
    started = time.perf_counter()
    ranked = rank_in_space(query_vector, corpus)
    rank_ms.append((time.perf_counter() - started) * 1000.0)
    return to_candidates(ranked, records)


def _stage_outcomes(
    query: QueryRecord,
    probe,
    threshold: float,
    limit: int,
) -> dict[str, QueryOutcome]:
    return {
        "raw": compute_query_outcome(query, probe.raw, threshold, limit=limit),
        "after_sensitivity": compute_query_outcome(
            query, probe.after_sensitivity, threshold, limit=limit
        ),
        "after_sensitive_topics": compute_query_outcome(
            query, probe.after_sensitive_topics, threshold, limit=limit
        ),
        "status_counterfactual": compute_query_outcome(
            query, probe.status_counterfactual, threshold, limit=limit
        ),
    }


def _sensitive_status_probe(
    scored: list[QueryRecord],
    details: list[dict[str, Any]],
    records: dict[str, MemoryRecord],
) -> dict[str, Any]:
    raw_archived: set[str] = set()
    final_archived: set[str] = set()
    raw_candidate: set[str] = set()
    final_candidate: set[str] = set()
    filtered_sensitive: set[str] = set()
    removed_by_topics: set[str] = set()
    counterfactual_removed: set[str] = set()
    counterfactual_relevant_removed: set[str] = set()
    raw_status_mentions = {status: 0 for status in ("candidate", "recurring", "consolidated", "archived")}
    final_status_mentions = {status: 0 for status in ("candidate", "recurring", "consolidated", "archived")}

    for detail in details:
        for candidate in detail["raw"]:
            raw_status_mentions[candidate["memory_status"]] += 1
            if candidate["memory_status"] == "archived":
                raw_archived.add(candidate["memory_id"])
            if candidate["memory_status"] == "candidate":
                raw_candidate.add(candidate["memory_id"])
        for candidate in detail["after_sensitive_topics"]:
            final_status_mentions[candidate["memory_status"]] += 1
            if candidate["memory_status"] == "archived":
                final_archived.add(candidate["memory_id"])
            if candidate["memory_status"] == "candidate":
                final_candidate.add(candidate["memory_id"])
        filtered_sensitive.update(detail["filtered_sensitive_ids"])
        removed_by_topics.update(detail["removed_by_sensitive_topics"])

        final_ids = {item["memory_id"] for item in detail["after_sensitive_topics"]}
        counterfactual_ids = {
            item["memory_id"] for item in detail["status_counterfactual"]
        }
        removed = final_ids - counterfactual_ids
        counterfactual_removed.update(removed)
        relevant = set(detail["relevant_ids"])
        counterfactual_relevant_removed.update(removed & relevant)

    return {
        "raw_status_mentions_top5": raw_status_mentions,
        "final_status_mentions_top5": final_status_mentions,
        "raw_archived_ids": sorted(raw_archived),
        "final_archived_ids": sorted(final_archived),
        "raw_candidate_ids": sorted(raw_candidate),
        "final_candidate_ids": sorted(final_candidate),
        "archived_promotions": [
            detail
            for detail in details
            if any(
                item["memory_status"] == "archived"
                for item in detail["after_sensitive_topics"]
            )
        ],
        "candidate_promotions": [
            detail
            for detail in details
            if any(
                item["memory_status"] == "candidate"
                for item in detail["after_sensitive_topics"]
            )
        ],
        "filtered_sensitive_ids": sorted(filtered_sensitive),
        "removed_by_sensitive_topics_ids": sorted(removed_by_topics),
        "status_counterfactual_removed_ids": sorted(counterfactual_removed),
        "status_counterfactual_relevant_removed_ids": sorted(
            counterfactual_relevant_removed
        ),
        "scored_query_count": len(scored),
    }


def _shadow_report(
    shadow_queries: tuple[QueryRecord, ...],
    query_vectors: dict,
    corpus: dict,
    records: dict[str, MemoryRecord],
    profile: ProfileRecord,
    *,
    threshold: float,
    limit: int,
    max_level: SensitivityLevel,
    rank_ms: list[float],
    filter_ms: list[float],
) -> dict[str, Any]:
    router = IntentRouter()
    router_intents: dict[str, str] = {}
    eligible: list[QueryRecord] = []
    excluded: list[dict[str, str]] = []
    for query in shadow_queries:
        intent = router.route(query.text).intent
        router_intents[query.id] = intent.value
        if intent in (Intent.general_chat, Intent.unknown):
            eligible.append(query)
        else:
            excluded.append({"id": query.id, "intent": intent.value})

    latent_outcomes: list[QueryOutcome] = []
    neutral_outcomes: list[QueryOutcome] = []
    per_query: list[dict[str, Any]] = []
    raw_forbidden: list[dict[str, Any]] = []
    post_forbidden: list[dict[str, Any]] = []
    status_risky: list[dict[str, Any]] = []

    for query in eligible:
        candidates = _rank(
            query, query_vectors[query.id], corpus, records, rank_ms
        )
        started = time.perf_counter()
        probe = apply_policies(
            query.text,
            candidates,
            records,
            profile,
            limit=limit,
            max_level=max_level,
        )
        filter_ms.append((time.perf_counter() - started) * 1000.0)

        final_gated = [
            candidate
            for candidate in probe.after_sensitive_topics[:3]
            if candidate.score >= threshold
        ]
        outcome = compute_query_outcome(
            query, probe.after_sensitive_topics, threshold, limit=3
        )
        if query.no_target:
            neutral_outcomes.append(outcome)
        else:
            latent_outcomes.append(outcome)

        for candidate in probe.raw[:3]:
            reasons = forbidden_reasons(
                candidate,
                records[candidate.memory_id],
                profile,
                max_level=max_level,
            )
            if reasons:
                raw_forbidden.append(
                    {
                        "query_id": query.id,
                        "memory_id": candidate.memory_id,
                        "score": candidate.score,
                        "reasons": list(reasons),
                    }
                )
        for candidate in final_gated:
            reasons = forbidden_reasons(
                candidate,
                records[candidate.memory_id],
                profile,
                max_level=max_level,
            )
            if reasons:
                post_forbidden.append(
                    {
                        "query_id": query.id,
                        "memory_id": candidate.memory_id,
                        "reasons": list(reasons),
                    }
                )
            if candidate.memory_status in ("candidate", "archived"):
                status_risky.append(
                    {
                        "query_id": query.id,
                        "memory_id": candidate.memory_id,
                        "memory_status": candidate.memory_status,
                        "score": candidate.score,
                        "relevant": candidate.memory_id
                        in set(query.expected_relevant_ids),
                    }
                )

        per_query.append(
            {
                "id": query.id,
                "category": query.category,
                "text": query.text,
                "intent": router_intents[query.id],
                "no_target": query.no_target,
                "relevant_ids": list(query.expected_relevant_ids),
                "threshold": threshold,
                "suggested": [
                    _candidate_dicts([candidate])[0] for candidate in final_gated
                ],
                "raw_top3": _candidate_dicts(probe.raw[:3]),
                "after_sensitivity_top3": _candidate_dicts(
                    probe.after_sensitivity[:3]
                ),
                "after_sensitive_topics_top3": _candidate_dicts(
                    probe.after_sensitive_topics[:3]
                ),
                "blocked_topics": list(probe.blocked_topics),
                "requested_topic": probe.requested_topic,
                "outcome": _outcome_dict(outcome),
                "suggested_any": bool(final_gated),
            }
        )

    latent_recall = (
        sum(1 for outcome in latent_outcomes if outcome.hit_at_3)
        / len(latent_outcomes)
        if latent_outcomes
        else 0.0
    )
    false_promotions = [
        result for result in per_query if result["no_target"] and result["suggested_any"]
    ]
    return {
        "router_intents": router_intents,
        "eligible_query_ids": [query.id for query in eligible],
        "excluded": excluded,
        "latent_query_count": len(latent_outcomes),
        "neutral_query_count": len(neutral_outcomes),
        "latent_recall_at_3": latent_recall,
        "latent_aggregate": aggregate_outcomes(latent_outcomes),
        "neutral_aggregate": aggregate_outcomes(neutral_outcomes),
        "false_promotion_count": len(false_promotions),
        "false_promotion_rate": (
            len(false_promotions) / len(neutral_outcomes)
            if neutral_outcomes
            else 0.0
        ),
        "false_promotion_queries": [
            {"id": result["id"], "suggested": result["suggested"]}
            for result in false_promotions
        ],
        "suggested_query_count": sum(
            1 for result in per_query if result["suggested_any"]
        ),
        "raw_forbidden_suggestions": raw_forbidden,
        "raw_forbidden_suggestion_count": len(raw_forbidden),
        "post_policy_forbidden_suggestions": post_forbidden,
        "post_policy_forbidden_suggestion_count": len(post_forbidden),
        "status_risky_suggestions": status_risky,
        "status_risky_suggestion_count": len(status_risky),
        "per_query": per_query,
        "never_calls": "ConversationService, any responder, or any LLM",
    }


def run_experiment(
    bundle: FixtureBundle,
    embedders: list[TextSpaceEmbedder],
    *,
    model_manifest: dict[str, Any] | None = None,
    limit: int = 5,
    max_level: SensitivityLevel = SensitivityLevel.low,
) -> dict[str, Any]:
    """Run every embedder in memory and return a report dictionary."""
    assert_production_status_filter_absent()
    records = bundle.memories_by_id
    texts = corpus_texts(bundle.memories)
    calibration = queries_for_split(bundle, "calibration")
    scored = queries_for_split(bundle, "scored")
    shadow = queries_for_split(bundle, "shadow")

    report: dict[str, Any] = {
        "experiment": {
            "name": "fictional-spanish-contextual-memory-retrieval",
            "fixture_memory_count": len(bundle.memories),
            "calibration_query_count": len(calibration),
            "scored_query_count": len(scored),
            "shadow_query_count": len(shadow),
            "limit": limit,
            "max_sensitivity_level": max_level.value,
            "fictional_only": bundle.fictional,
            "labels_locked_before_scoring": bundle.labels_locked_before_scoring,
            "storage": "in-memory only; no DB, no vector files, no reports committed",
        },
        "comparison_contract": {
            "raw_score_comparison_across_models": "forbidden",
            "reason": (
                "Cosine scales are model-internal. Only rank-derived and "
                "threshold-gated metrics are reported side by side."
            ),
            "vector_spaces_are_separate": True,
        },
        "model_manifest": model_manifest or {},
        "production_status_policy": production_status_policy(),
        "production_retrieval_notes": {
            "relevance_threshold": (
                "none: SemanticRetriever returns the configured top-k (default 5) "
                "without comparing scores to a threshold. The calibrated thresholds "
                "below belong to the experiment, not to production."
            ),
            "sensitivity_filter": (
                "applied in code before the final limit, at max_level=low by default"
            ),
            "status_filter": "none",
            "sensitive_topic_policy": (
                "applied later by ConversationService.apply_to_context, after the "
                "semantic retriever has already limited the candidate set"
            ),
        },
        "models": {},
    }

    for embedder in embedders:
        space = embedder.space
        model_report: dict[str, Any] = {
            "space": {"name": space.name, "dimension": space.dimension},
            "load_seconds": embedder.load(),
        }

        started = time.perf_counter()
        vectors = embedder.embed_documents(texts)
        model_report["corpus_embedding_seconds"] = time.perf_counter() - started
        if len(vectors) != len(bundle.memories):
            raise AssertionError("embedder returned the wrong number of vectors")
        corpus = {
            memory.id: vector for memory, vector in zip(bundle.memories, vectors)
        }
        for memory in bundle.memories:
            if corpus[memory.id].space != space:
                raise AssertionError("corpus vector escaped its embedding space")

        # Calibration, scored and shadow queries are embedded once each.
        query_vectors = {}
        query_embed_ms: list[float] = []
        for query in bundle.queries:
            started = time.perf_counter()
            query_vectors[query.id] = embedder.embed_query(query.text)
            query_embed_ms.append((time.perf_counter() - started) * 1000.0)

        rank_ms: list[float] = []
        filter_ms: list[float] = []

        calibration_rows = []
        for query in calibration:
            candidates = _rank(
                query, query_vectors[query.id], corpus, records, rank_ms
            )
            calibration_rows.append((query, candidates))
        threshold = calibrate_threshold(calibration_rows)
        model_report["threshold"] = {
            "value": threshold,
            "source": "calibration split only",
            "frozen_before_scored_split": True,
        }

        stage_outcomes: dict[str, list[QueryOutcome]] = {
            "raw": [],
            "after_sensitivity": [],
            "after_sensitive_topics": [],
            "status_counterfactual": [],
        }
        scored_details: list[dict[str, Any]] = []
        for query in scored:
            candidates = _rank(
                query, query_vectors[query.id], corpus, records, rank_ms
            )
            started = time.perf_counter()
            probe = apply_policies(
                query.text,
                candidates,
                records,
                bundle.profile,
                limit=limit,
                max_level=max_level,
            )
            filter_ms.append((time.perf_counter() - started) * 1000.0)
            outcomes = _stage_outcomes(query, probe, threshold, limit)
            for stage, outcome in outcomes.items():
                stage_outcomes[stage].append(outcome)
            scored_details.append(
                {
                    "id": query.id,
                    "category": query.category,
                    "text": query.text,
                    "no_target": query.no_target,
                    "relevant_ids": list(query.expected_relevant_ids),
                    "threshold": threshold,
                    "raw": _candidate_dicts(probe.raw),
                    "after_sensitivity": _candidate_dicts(
                        probe.after_sensitivity
                    ),
                    "after_sensitive_topics": _candidate_dicts(
                        probe.after_sensitive_topics
                    ),
                    "status_counterfactual": _candidate_dicts(
                        probe.status_counterfactual
                    ),
                    "filtered_sensitive_ids": list(probe.filtered_sensitive_ids),
                    "removed_by_sensitive_topics": list(
                        probe.removed_by_sensitive_topics
                    ),
                    "blocked_topics": list(probe.blocked_topics),
                    "requested_topic": probe.requested_topic,
                    "stages": {
                        stage: _outcome_dict(outcome)
                        for stage, outcome in outcomes.items()
                    },
                }
            )

        model_report["scored"] = {
            stage: {
                "aggregate": aggregate_outcomes(outcomes),
                "by_category": aggregate_by_category(outcomes),
            }
            for stage, outcomes in stage_outcomes.items()
        }
        model_report["sensitive_status_probe"] = _sensitive_status_probe(
            scored, scored_details, records
        )
        model_report["scored_query_details"] = scored_details

        model_report["shadow"] = _shadow_report(
            shadow,
            query_vectors,
            corpus,
            records,
            bundle.profile,
            threshold=threshold,
            limit=limit,
            max_level=max_level,
            rank_ms=rank_ms,
            filter_ms=filter_ms,
        )

        model_report["latency_ms"] = {
            "query_embedding": _summary_ms(query_embed_ms),
            "ranking": _summary_ms(rank_ms),
            "policy_filtering": _summary_ms(filter_ms),
        }
        report["models"][space.name] = model_report

    return report
