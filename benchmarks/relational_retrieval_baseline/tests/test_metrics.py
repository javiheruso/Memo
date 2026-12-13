"""Pure metric helper tests."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

from app.domain.enums import (
    EpistemicKind,
    EventStatus,
    FactStatus,
    Intent,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
)
from app.retrieval.context_builder import (
    AnswerContext,
    FactItem,
    MediaItem,
    MemoryItem,
    RelationshipItem,
)
from benchmarks.relational_retrieval_baseline.metrics import (
    contains_all,
    context_counts,
    context_size,
    excludes_all,
    percentile,
    rate,
    source_kind,
    source_kinds,
    stats,
)


def test_percentile_known_values() -> None:
    assert percentile([], 50) is None
    assert percentile([10], 95) == 10
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([1, 2, 3, 4], 0) == 1
    assert percentile([1, 2, 3, 4], 100) == 4
    assert round(percentile([1, 2, 3, 4], 95), 3) == 3.85


def test_stats_and_rate() -> None:
    result = stats([1.0, 2.0, 3.0])
    assert result["n"] == 3
    assert result["mean"] == 2.0
    assert result["p50"] == 2.0
    assert result["min"] == 1.0
    assert result["max"] == 3.0
    assert stats([])["n"] == 0
    assert rate([True, False, True]) == 2 / 3
    assert rate([]) is None


def test_contains_and_excludes_are_case_insensitive() -> None:
    assert contains_all("Hola Mundo", ("hola", "MUNDO"))
    assert not contains_all("Hola Mundo", ("adios",))
    assert excludes_all("Hola Mundo", ("adios", "nada"))
    assert not excludes_all("Hola Mundo", ("mundo",))


def _context(now: datetime) -> AnswerContext:
    return AnswerContext(
        intent=Intent.person_query,
        term="Elena",
        resolution=None,
        verified_relations=[
            RelationshipItem(
                entity_id=uuid.uuid4(),
                other_display_name="Miguel",
                relationship_type=RelationshipType.spouse_of,
                status=RelationshipStatus.verified,
                epistemic=EpistemicKind.verified_fact,
                source_type="family_member",
            )
        ],
        facts=[
            FactItem(
                entity_id=uuid.uuid4(),
                text="Vive en Alicante",
                status=FactStatus.verified.value,
                epistemic=EpistemicKind.verified_fact,
                fact_type="residence",
            )
        ],
        memories=[
            MemoryItem(
                entity_id=uuid.uuid4(),
                title="Bailes",
                narrative="Bailaban los sábados.",
                memory_status=MemoryStatus.consolidated,
                epistemic=EpistemicKind.memory,
            )
        ],
        media=[
            MediaItem(
                entity_id=uuid.uuid4(),
                media_type="photo",
                title="Foto",
                description=None,
                approx_date=date(1965, 7, 1),
                place_text="Santa Pola",
            )
        ],
        policies=["do_not_invent: no stored data"],
        now=now,
    )


def test_context_counts_and_size_are_stable() -> None:
    first = _context(datetime(2026, 1, 1, tzinfo=UTC))
    second = _context(datetime(2026, 6, 1, tzinfo=UTC))

    counts = context_counts(first)
    assert counts == {
        "candidates": 0,
        "verified_relations": 1,
        "probable_relations": 0,
        "facts": 1,
        "memories": 1,
        "events": 0,
        "media": 1,
    }
    size = context_size(first)
    assert size["items"] == 4
    assert size["chars"] > 0
    assert size["policies"] == 1
    # ``now`` is deliberately excluded so the digest is reproducible.
    assert size["digest_sha256"] == context_size(second)["digest_sha256"]


def test_context_digest_changes_with_content() -> None:
    first = _context(datetime(2026, 1, 1, tzinfo=UTC))
    second = _context(datetime(2026, 1, 1, tzinfo=UTC))
    second = second.__class__(
        **{
            **second.__dict__,
            "memories": [
                MemoryItem(
                    entity_id=uuid.uuid4(),
                    title="Otro",
                    narrative="Otra narrativa.",
                    memory_status=MemoryStatus.candidate,
                    epistemic=EpistemicKind.memory,
                )
            ],
        }
    )
    assert context_size(first)["digest_sha256"] != context_size(second)["digest_sha256"]


def test_source_kind_helpers() -> None:
    source = SimpleNamespace(entity_type="person", usage_type="subject")
    other = SimpleNamespace(entity_type="person", usage_type="subject")
    third = SimpleNamespace(entity_type="event", usage_type=EventStatus.planned.value)
    assert source_kind(source) == "person.subject"
    assert source_kinds([source, other, third]) == [
        "event.planned",
        "person.subject",
    ]
