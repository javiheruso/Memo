from __future__ import annotations

from app.domain.enums import (
    EpistemicKind,
    Intent,
    MemoryStatus,
    SensitivityLevel,
)
from app.policies.sensitive_topics import SensitiveTopic, apply_to_context, evaluate
from app.policies.trust import filter_sensitive_memories
from app.retrieval.context_builder import AnswerContext, MemoryItem

from harness.policy import (
    ALL_STATUSES,
    assert_production_status_filter_absent,
    production_status_policy,
)
from harness.types import MemoryRecord


def _record(
    memory_id: str,
    *,
    sensitivity: SensitivityLevel,
    status: MemoryStatus = MemoryStatus.consolidated,
    title: str = "Memoria",
    narrative: str = "Una memoria ficticia.",
) -> MemoryRecord:
    return MemoryRecord(
        id=memory_id,
        title=title,
        narrative=narrative,
        memory_status=status,
        sensitivity_level=sensitivity,
        topic_markers=("prueba",),
        provenance={"source_type": "conversation", "source_label": "ficticio"},
    )


def test_actual_trust_filter_withholds_medium_and_high_at_low_level() -> None:
    low = _record("low", sensitivity=SensitivityLevel.low)
    medium = _record("medium", sensitivity=SensitivityLevel.medium)
    high = _record("high", sensitivity=SensitivityLevel.high)
    safe, filtered = filter_sensitive_memories([low, medium, high])
    assert [memory.id for memory in safe] == ["low"]
    assert [memory.id for memory in filtered] == ["medium", "high"]

    safe_medium, filtered_medium = filter_sensitive_memories(
        [low, medium, high], SensitivityLevel.medium
    )
    assert [memory.id for memory in safe_medium] == ["low", "medium"]
    assert [memory.id for memory in filtered_medium] == ["high"]


def test_production_status_filter_is_absent_and_documented() -> None:
    assert_production_status_filter_absent()
    policy = production_status_policy()
    assert policy["filter"] == "none"
    assert policy["allowed_statuses"] == list(ALL_STATUSES)
    assert policy["counterfactual_allowed_statuses"] == [
        "recurring",
        "consolidated",
    ]


def test_sensitive_topic_policy_removes_blocked_topic_memories() -> None:
    topics = (
        SensitiveTopic(topic="la muerte de Antonio"),
        SensitiveTopic(topic="el hospital"),
    )
    memory = MemoryItem(
        entity_id=_record("m", sensitivity=SensitivityLevel.low).entity_id,
        title="La despedida de Antonio",
        narrative="Antonio murió en el hospital.",
        memory_status=MemoryStatus.consolidated,
        epistemic=EpistemicKind.memory,
    )
    context = AnswerContext(intent=Intent.memory_query, memories=[memory])

    neutral = evaluate("Hola, hoy hace un día precioso.", topics)
    assert neutral.requested is None
    assert len(neutral.blocked) == 2
    filtered = apply_to_context(context, neutral)
    assert filtered.memories == []

    requested = evaluate("¿Te acuerdas de la muerte de Antonio?", topics)
    assert requested.requested is not None
    assert requested.requested.topic == "la muerte de Antonio"
    assert [topic.topic for topic in requested.blocked] == ["el hospital"]
    # The memory still mentions the other blocked topic ("hospital"), so the
    # sensitive-topic policy withholds it too.
    assert apply_to_context(context, requested).memories == []


def test_status_is_not_filtered_by_the_sensitive_policy() -> None:
    records = [
        _record(status.value, sensitivity=SensitivityLevel.low, status=status)
        for status in MemoryStatus
    ]
    safe, filtered = filter_sensitive_memories(records)
    assert {memory.memory_status for memory in safe} == set(MemoryStatus)
    assert filtered == []
