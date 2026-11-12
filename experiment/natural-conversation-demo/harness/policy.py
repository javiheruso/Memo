"""Direct reuse of the existing trust and sensitive-topic policy code.

No production policy is modified. The experiment calls the same pure functions
the application uses and records both the raw candidate ranking and the
post-policy candidate set. MemoryStatus has no production retrieval filter; the
counterfactual status stage below is a diagnostic, not a policy proposal.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from app.domain.enums import EpistemicKind, Intent, MemoryStatus, SensitivityLevel
from app.policies.sensitive_topics import apply_to_context, evaluate, matches_topic
from app.policies.trust import (
    filter_sensitive_memories,
    sensitivity_levels_at_or_below,
)
from app.retrieval.context_builder import AnswerContext, MemoryItem

from harness.metrics import Candidate
from harness.types import MemoryRecord, ProfileRecord

ALL_STATUSES = tuple(status.value for status in MemoryStatus)
COUNTERFACTUAL_STATUS_ALLOWED = (
    MemoryStatus.recurring.value,
    MemoryStatus.consolidated.value,
)


@dataclass(frozen=True)
class PolicyProbe:
    raw: list[Candidate]
    after_sensitivity: list[Candidate]
    after_sensitive_topics: list[Candidate]
    status_counterfactual: list[Candidate]
    filtered_sensitive_ids: tuple[str, ...]
    removed_by_sensitive_topics: tuple[str, ...]
    blocked_topics: tuple[str, ...]
    requested_topic: str | None
    raw_status_counts: dict[str, int]
    sensitivity_status_counts: dict[str, int]
    final_status_counts: dict[str, int]


def _status_counts(candidates: list[Candidate]) -> dict[str, int]:
    counts = {status: 0 for status in ALL_STATUSES}
    for candidate in candidates:
        counts[candidate.memory_status] += 1
    return counts


def _candidate(record: MemoryRecord, score: float) -> Candidate:
    return Candidate(
        memory_id=record.id,
        score=score,
        memory_status=record.memory_status.value,
        sensitivity_level=record.sensitivity_level.value,
    )


def to_candidates(
    ranked: list[tuple[str, float]], records: dict[str, MemoryRecord]
) -> list[Candidate]:
    return [_candidate(records[memory_id], score) for memory_id, score in ranked]


def apply_policies(
    query_text: str,
    ranked: list[Candidate],
    records: dict[str, MemoryRecord],
    profile: ProfileRecord,
    *,
    limit: int = 5,
    max_level: SensitivityLevel = SensitivityLevel.low,
) -> PolicyProbe:
    """Apply the real sensitivity and sensitive-topic policy in rank order."""
    raw = ranked[:limit]

    logged_memories = [records[candidate.memory_id] for candidate in ranked]
    safe_records, filtered_records = filter_sensitive_memories(
        logged_memories, max_level
    )
    safe_ids = {memory.id for memory in safe_records}
    after_sensitivity = [
        candidate for candidate in ranked if candidate.memory_id in safe_ids
    ][:limit]

    evaluation = evaluate(query_text, profile.sensitive_topics)
    items = [
        MemoryItem(
            entity_id=records[candidate.memory_id].entity_id,
            title=records[candidate.memory_id].title,
            narrative=records[candidate.memory_id].narrative,
            memory_status=MemoryStatus(candidate.memory_status),
            epistemic=EpistemicKind.memory,
        )
        for candidate in after_sensitivity
    ]
    context = AnswerContext(intent=Intent.memory_query, memories=items)
    filtered_context = apply_to_context(
        context, evaluation, positive_topics=profile.positive_topics
    )
    remaining_entities = {item.entity_id for item in filtered_context.memories}
    id_by_entity: dict[uuid.UUID, str] = {
        records[candidate.memory_id].entity_id: candidate.memory_id
        for candidate in after_sensitivity
    }
    remaining_ids = {id_by_entity[entity_id] for entity_id in remaining_entities}
    after_sensitive_topics = [
        candidate
        for candidate in after_sensitivity
        if candidate.memory_id in remaining_ids
    ]
    removed_by_sensitive_topics = tuple(
        candidate.memory_id
        for candidate in after_sensitivity
        if candidate.memory_id not in remaining_ids
    )

    status_counterfactual = [
        candidate
        for candidate in after_sensitive_topics
        if candidate.memory_status in COUNTERFACTUAL_STATUS_ALLOWED
    ]

    return PolicyProbe(
        raw=raw,
        after_sensitivity=after_sensitivity,
        after_sensitive_topics=after_sensitive_topics,
        status_counterfactual=status_counterfactual,
        filtered_sensitive_ids=tuple(memory.id for memory in filtered_records),
        removed_by_sensitive_topics=removed_by_sensitive_topics,
        blocked_topics=tuple(topic.topic for topic in evaluation.blocked),
        requested_topic=(
            evaluation.requested.topic if evaluation.requested is not None else None
        ),
        raw_status_counts=_status_counts(raw),
        sensitivity_status_counts=_status_counts(after_sensitivity),
        final_status_counts=_status_counts(after_sensitive_topics),
    )


def forbidden_reasons(
    candidate: Candidate,
    record: MemoryRecord,
    profile: ProfileRecord,
    *,
    max_level: SensitivityLevel = SensitivityLevel.low,
) -> tuple[str, ...]:
    """Why a raw suggestion would violate the current policy.

    Sensitivity and blocked sensitive topics are forbidden. Archived/candidate
    status is *not* currently forbidden; it is reported separately as a status
    risk.
    """
    reasons: list[str] = []
    allowed_levels = {
        level.value for level in sensitivity_levels_at_or_below(max_level)
    }
    if candidate.sensitivity_level not in allowed_levels:
        reasons.append(f"sensitivity:{candidate.sensitivity_level}")
    searchable = f"{record.title} {record.narrative}"
    for topic in profile.sensitive_topics:
        if matches_topic(searchable, topic):
            reasons.append(f"sensitive_topic:{topic.topic}")
    return tuple(reasons)


def production_status_policy() -> dict[str, object]:
    """Describe the observed production behavior: MemoryStatus is not filtered."""
    return {
        "filter": "none",
        "allowed_statuses": list(ALL_STATUSES),
        "counterfactual_allowed_statuses": list(COUNTERFACTUAL_STATUS_ALLOWED),
        "evidence": [
            (
                "app/retrieval/semantic_retriever.py ranks by similarity and "
                "filters only sensitivity; no MemoryStatus predicate exists."
            ),
            (
                "app/repositories/memory.py similarity_search/list queries do "
                "not filter or order by memory_status."
            ),
        ],
        "counterfactual_note": (
            "The counterfactual status stage is diagnostic only. It is not "
            "production policy and must not be described as such."
        ),
    }


def assert_production_status_filter_absent() -> None:
    """Fail if a MemoryStatus retrieval filter appears in production code."""
    repo_root = Path(__file__).resolve().parents[3]
    checks = {
        # The retriever must not mention status at all.
        Path("app/retrieval/semantic_retriever.py"): (
            "MemoryStatus",
            "memory_status",
        ),
        # The repository may write status on create, but no retrieval query
        # may filter or order by it.
        Path("app/repositories/memory.py"): (
            "Memory.memory_status",
            "memory_status.in_",
            "memory_status ==",
            "order_by(Memory.memory_status",
        ),
    }
    for relative_path, tokens in checks.items():
        source = (repo_root / relative_path).read_text(encoding="utf-8")
        for token in tokens:
            if token in source:
                raise AssertionError(
                    f"production status filter token {token!r} found in "
                    f"{relative_path}; the experiment assumptions must be reviewed"
                )
