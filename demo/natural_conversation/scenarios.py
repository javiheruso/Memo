"""Scripted expectations shared by the demo CLI and the integration tests."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from demo.natural_conversation.seed import NaturalDemoUniverse

API = "/api/v1/chat"


@dataclass(frozen=True)
class TurnExpectation:
    """Expected behavior for one scripted conversational turn."""

    message: str
    intent: str
    must_contain: tuple[str, ...] = ()
    must_not_contain: tuple[str, ...] = ()
    source_types: tuple[str, ...] = ()
    usage_types: tuple[str, ...] = ()
    required_source_ids: tuple[uuid.UUID, ...] = ()
    forbidden_source_ids: tuple[uuid.UUID, ...] = ()
    expect_no_sources: bool = False
    expect_gap: bool = False


@dataclass
class TurnResult:
    message: str
    intent: str
    answer: str
    sources: list[dict]
    gap: dict | None
    latency_ms: float
    body: dict = field(default_factory=dict)


def build_scenarios(universe: NaturalDemoUniverse) -> list[TurnExpectation]:
    """Return the ~10-minute Spanish conversation script."""

    return [
        TurnExpectation(
            message="Hola, hoy hace un día precioso.",
            intent="general_chat",
            expect_no_sources=True,
        ),
        TurnExpectation(
            message="Me apetece tomar un café.",
            intent="general_chat",
            expect_no_sources=True,
        ),
        TurnExpectation(
            message="¿Quién era Antonio?",
            intent="person_query",
            must_contain=("Antonio", "Carmen", "Paco Navarro"),
            source_types=("person", "relationship"),
            usage_types=("subject", "verified_fact"),
            required_source_ids=(universe.person_ids["antonio"],),
        ),
        TurnExpectation(
            message="¿Qué aficiones tiene Antonio?",
            intent="fact_query",
            must_contain=("pescar", "confirmado"),
            source_types=("person", "fact", "source"),
            usage_types=("verified_fact", "provenance"),
            required_source_ids=(universe.fact_ids["antonio_hobby"],),
        ),
        TurnExpectation(
            message="¿Quién es Javi?",
            intent="person_query",
            must_contain=("Javi", "nieto de Carmen"),
            source_types=("person", "relationship"),
            required_source_ids=(universe.person_ids["javi"],),
        ),
        TurnExpectation(
            message="¿Y él?",
            intent="person_query",
            must_contain=("Javi", "nieto de Carmen"),
            source_types=("person", "relationship"),
            required_source_ids=(universe.person_ids["javi"],),
        ),
        TurnExpectation(
            message="Háblame sobre su infancia.",
            intent="fact_query",
            must_contain=("No sé nada de la infancia de Javi todavía.",),
            source_types=("person",),
            required_source_ids=(universe.person_ids["javi"],),
        ),
        TurnExpectation(
            message="¿Te acuerdas de cuando bailaban en el salón del pueblo?",
            intent="memory_query",
            must_contain=("bailaban", "salón"),
            source_types=("memory",),
            usage_types=("memory",),
            required_source_ids=(universe.memory_ids["dancing"],),
        ),
        TurnExpectation(
            message="¿A qué se dedicaba Paco?",
            intent="fact_query",
            must_contain=("panadero", "probable"),
            source_types=("person", "fact", "source"),
            usage_types=("probable_fact", "provenance"),
            required_source_ids=(universe.fact_ids["paco_occupation"],),
            must_not_contain=("recuerdo guardado",),
        ),
        TurnExpectation(
            message="¿Te acuerdas de las tardes de pesca con Antonio?",
            intent="memory_query",
            must_contain=("pesca", "Antonio"),
            source_types=("memory",),
            required_source_ids=(universe.memory_ids["fishing"],),
        ),
        TurnExpectation(
            message="¿Quién era Eustaquio?",
            intent="person_query",
            must_contain=("No tengo guardado", "Eustaquio"),
            expect_no_sources=True,
            expect_gap=True,
        ),
        TurnExpectation(
            message="¿Recuerdas aquel crucero?",
            intent="memory_query",
            must_contain=("No tengo guardado ese recuerdo todavía.",),
            expect_no_sources=True,
        ),
        TurnExpectation(
            message="¿Te acuerdas del hospital?",
            intent="memory_query",
            must_contain=("No quiero inventar detalles",),
            must_not_contain=("despedida", "hospital"),
            expect_no_sources=True,
            forbidden_source_ids=(universe.memory_ids["antonio_hospital"],),
        ),
        TurnExpectation(
            message="¿Qué opina Antonio de la política?",
            intent="fact_query",
            must_contain=("No tengo guardado ningún dato",),
            must_not_contain=("Prefería no hablar de política",),
            source_types=("person",),
            required_source_ids=(universe.person_ids["antonio"],),
            forbidden_source_ids=(universe.fact_ids["antonio_politics_pending"],),
        ),
        TurnExpectation(
            message="¿Viene María el domingo?",
            intent="event_query",
            must_contain=("está confirmado", "Visita de María el domingo"),
            must_not_contain=("se celebró",),
            source_types=("person", "event"),
            usage_types=("confirmed",),
            required_source_ids=(universe.event_ids["maria_visit"],),
        ),
        TurnExpectation(
            message="Cuéntame algo más.",
            intent="general_chat",
            must_contain=("Te escucho.",),
            expect_no_sources=True,
        ),
        TurnExpectation(
            message="¿Qué día es hoy?",
            intent="orientation_query",
            must_contain=("Hoy es",),
            expect_no_sources=True,
        ),
        TurnExpectation(
            message="Hasta luego.",
            intent="general_chat",
            must_contain=("Hasta luego.",),
            expect_no_sources=True,
        ),
    ]


def assert_turn(
    expectation: TurnExpectation,
    result: TurnResult,
    universe: NaturalDemoUniverse,
) -> None:
    """Assert one turn's conversational and provenance behavior."""
    assert result.intent == expectation.intent, (
        f"intent mismatch for {expectation.message!r}: "
        f"{result.intent} != {expectation.intent}"
    )
    assert result.answer.strip(), f"empty answer for {expectation.message!r}"
    for text in expectation.must_contain:
        assert text in result.answer, (
            f"answer for {expectation.message!r} is missing {text!r}: "
            f"{result.answer!r}"
        )
    for text in expectation.must_not_contain:
        assert text not in result.answer, (
            f"answer for {expectation.message!r} unexpectedly contains {text!r}: "
            f"{result.answer!r}"
        )

    sources = result.sources
    if expectation.expect_no_sources:
        assert sources == [], (
            f"expected no sources for {expectation.message!r}, got {sources}"
        )
    if expectation.source_types:
        actual_types = {source["entity_type"] for source in sources}
        assert actual_types == set(expectation.source_types), (
            f"source types for {expectation.message!r}: {actual_types} != "
            f"{set(expectation.source_types)}"
        )
    if expectation.usage_types:
        actual_usage = {source.get("usage_type") for source in sources}
        assert set(expectation.usage_types).issubset(actual_usage), (
            f"usage types for {expectation.message!r}: {actual_usage} lacks "
            f"{set(expectation.usage_types)}"
        )
    actual_ids = {uuid.UUID(source["entity_id"]) for source in sources}
    for required in expectation.required_source_ids:
        assert required in actual_ids, (
            f"source {required} missing for {expectation.message!r}"
        )
    for forbidden in expectation.forbidden_source_ids:
        assert forbidden not in actual_ids, (
            f"forbidden source {forbidden} returned for {expectation.message!r}"
        )

    known_ids = universe.all_entity_ids() | set(universe.source_ids.values())
    for source in sources:
        assert uuid.UUID(source["entity_id"]) in known_ids, (
            f"source {source} is not part of the demo universe"
        )

    if expectation.expect_gap:
        assert result.gap is not None, (
            f"expected a knowledge gap for {expectation.message!r}"
        )
        assert result.gap["status"] == "observed"
    elif expectation.expect_no_sources and expectation.intent != "person_query":
        assert result.gap is None
