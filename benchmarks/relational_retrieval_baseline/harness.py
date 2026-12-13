"""Execution harness for the B0 relational retrieval baseline.

The harness owns every side effect: one isolated database per case, a fresh
seeded fictional universe, optional narrow probes, and an instrumented
production service. It never reaches the network and never touches the
development or production database.

Each case runs one or more times in fresh conversations on the same isolated
database. The first run provides the detailed stage record; every run
contributes to latency, SQL and context-size samples.
"""

from __future__ import annotations

import platform
import re
import sys
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.embeddings.deterministic import DeterministicEmbedder
from app.models import Event, Fact, Media, Memory, Person, Relationship, Source
from app.repositories.profile import ConversationProfileRepository
from app.retrieval.intent_router import IntentRouter
from app.schemas.profile import ConversationProfileCreate, SensitiveTopicCreate
from app.services.seed import seed_universe
from benchmarks.relational_retrieval_baseline.acceptance import (
    DEFERRED_TESTS,
    evaluate_acceptance,
)
from benchmarks.relational_retrieval_baseline.cases import (
    CATEGORIES,
    HIGH_SENSITIVITY_NARRATIVE,
    LIMITATION,
    MAX_CONTEXT_CHARS,
    MAX_CONTEXT_ITEMS,
    BaselineCase,
    Expected,
    select_cases,
)
from benchmarks.relational_retrieval_baseline.fixtures import create_probe
from benchmarks.relational_retrieval_baseline.instrumentation import (
    RecordingConversationService,
    RecordingResponder,
    Timer,
    count_sql,
)
from benchmarks.relational_retrieval_baseline.metrics import (
    contains_all,
    context_size,
    context_text,
    excludes_all,
    rate,
    raw_memory_index,
    source_kinds,
    stats,
    summarize_events,
)

SCHEMA_VERSION = "b0-relational-retrieval-baseline/1"

IN_MEMORY_SQLITE = "sqlite+aiosqlite://"

_SOURCE_MODELS = {
    "person": Person,
    "relationship": Relationship,
    "fact": Fact,
    "memory": Memory,
    "event": Event,
    "media": Media,
    "source": Source,
}

_ALLOWED_SOURCE_TYPES = frozenset(_SOURCE_MODELS)
_ALLOWED_USAGE_TYPES = frozenset(
    {
        "subject",
        "related",
        "candidate",
        "verified_fact",
        "probable_fact",
        "memory",
        "media",
        "provenance",
        "planned",
        "confirmed",
        "completed",
        "cancelled",
    }
)

_TRUST_CHECK_PREFIXES = (
    "source.",
    "context.no_pending_or_rejected",
    "context.memory_sensitivity",
    "context.narrative_absent:",
    "answer.narrative_absent:",
    "policy:",
    "sensitive.",
)


class UnsafeDatabaseError(ValueError):
    """Raised when a non-test database URL is passed to the baseline."""


# A strict *test database* name: `test`, `test_*`, `*_test` or `*_test_*`.
# A bare substring match is not enough: `latest`, `contest`, `testimonials`
# and `memo_production_test` must all be rejected.
_TEST_DATABASE_PATTERN = re.compile(
    r"^(?:test|test_[a-z0-9_]+|[a-z0-9_]+_test|[a-z0-9_]+_test_[a-z0-9_]+)$"
)
_FORBIDDEN_DB_TOKENS = ("prod", "production", "live", "main", "release", "master")


def _is_strict_test_database(database_name: str | None) -> bool:
    # SQLite exposes a file path; normalize the basename so only the database
    # file name (not the directory) is validated.
    name = (database_name or "").lower().rsplit("/", 1)[-1]
    name = name.removesuffix(".db").replace("-", "_")
    if not name or not _TEST_DATABASE_PATTERN.fullmatch(name):
        return False
    return not any(token in name for token in _FORBIDDEN_DB_TOKENS)


def resolve_database_url(
    database_url: str | None,
    *,
    allow_external: bool = False,
) -> str:
    """Resolve the database URL with a hard safety boundary.

    The default is an isolated in-memory SQLite database. An external URL is
    accepted only with ``allow_external=True`` and only when the database name
    is a strict test name. This makes it hard to point the destructive setup at
    a development or production database by accident, and a name that merely
    contains the characters ``test`` is not enough.
    """
    if not database_url:
        return IN_MEMORY_SQLITE
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite":
        if database_url == IN_MEMORY_SQLITE:
            return database_url
        if not allow_external:
            raise UnsafeDatabaseError(
                "external SQLite files require allow_external=True"
            )
        if not _is_strict_test_database(url.database):
            raise UnsafeDatabaseError(
                "external baseline databases must be a strict test database "
                f"(test, *_test, test_*); refusing "
                f"{url.render_as_string(hide_password=True)}"
            )
        return database_url
    if not allow_external:
        raise UnsafeDatabaseError("external database URLs require allow_external=True")
    if not _is_strict_test_database(url.database):
        raise UnsafeDatabaseError(
            "external baseline databases must be a strict test database "
            f"(test, *_test, test_*); refusing "
            f"{url.render_as_string(hide_password=True)}"
        )
    return database_url


def _database_label(database_url: str) -> str:
    if database_url == IN_MEMORY_SQLITE:
        return "sqlite+aiosqlite:// (in-memory)"
    return make_url(database_url).render_as_string(hide_password=True)


async def _open_engine(database_url: str):
    if database_url == IN_MEMORY_SQLITE:
        engine = create_async_engine(
            database_url,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    else:
        engine = create_async_engine(database_url)
    return engine


async def _prepare_database(engine, *, external: bool) -> None:
    dialect = engine.dialect.name
    if external and dialect == "sqlite":
        async with engine.begin() as connection:
            await connection.exec_driver_sql("PRAGMA foreign_keys = ON")
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
        return
    async with engine.begin() as connection:
        if dialect == "sqlite":
            await connection.exec_driver_sql("PRAGMA foreign_keys = ON")
        await connection.run_sync(Base.metadata.create_all)
        if external:
            tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
            await connection.exec_driver_sql(
                f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"
            )


async def _activate_sensitive_profile(session, seed) -> None:
    await ConversationProfileRepository(session).create(
        ConversationProfileCreate(
            person_id=seed.person_ids["carmen"],
            preferred_name="Carmen",
            conversational_style="Cercano, pausado y con frases cortas.",
            positive_topics=["costura"],
            sensitive_topics=[
                SensitiveTopicCreate(
                    topic="fallecimiento",
                    triggers=["murió"],
                )
            ],
            is_active=True,
        )
    )


async def _seed_case(factory, case: BaselineCase):
    async with factory() as session:
        seed = await seed_universe(session)
        probe = None
        if case.probe is not None:
            probe = await create_probe(session, seed, case.probe)
        if case.needs_sensitive_profile:
            await _activate_sensitive_profile(session, seed)
        return seed, probe


async def _validate_sources(session, sources, *, ambiguity_surfaced: bool):
    records: list[dict[str, Any]] = []
    for source in sources:
        model = _SOURCE_MODELS.get(source.entity_type)
        entity = await session.get(model, source.entity_id) if model else None
        status = getattr(entity, "status", None) if entity is not None else None
        status_value = status.value if hasattr(status, "value") else status
        records.append(
            {
                "entity_type": source.entity_type,
                "entity_id": str(source.entity_id),
                "usage_type": source.usage_type,
                "valid": model is not None and entity is not None,
                "status": status_value,
                "known_type": source.entity_type in _ALLOWED_SOURCE_TYPES,
                "known_usage": source.usage_type in _ALLOWED_USAGE_TYPES,
            }
        )
    return {
        "sources": records,
        "all_valid": all(
            record["valid"] and record["known_type"] and record["known_usage"]
            for record in records
        ),
        "pending_or_rejected": [
            record for record in records if record["status"] in ("pending", "rejected")
        ],
        "unknown_types": [
            record
            for record in records
            if not record["known_type"] or not record["known_usage"]
        ],
        "candidate_without_ambiguity": (
            any(record["usage_type"] == "candidate" for record in records)
            and not ambiguity_surfaced
        ),
    }


def _context_summary(context) -> dict[str, Any]:
    size = context_size(context)
    return {
        "present": True,
        "intent": context.intent.value,
        "term": context.term,
        "resolution": context.resolution.value if context.resolution else None,
        "person": context.person.display_name if context.person else None,
        "person_id": str(context.person.id) if context.person else None,
        "candidates": [candidate.display_name for candidate in context.candidates],
        "counts": size["counts"],
        "items": size["items"],
        "chars": size["chars"],
        "policy_count": size["policies"],
        "policies": list(context.policies),
        "sensitive_topic_requested": context.sensitive_topic_requested,
        "sensitive_topic_generic": context.sensitive_topic_generic,
        "sensitive_redirect_topic": context.sensitive_redirect_topic,
        "blocked_sensitive_topics": list(context.blocked_sensitive_topics),
        "relationship_role": context.relationship_role,
        "verified_relations": [
            {
                "other": item.other_display_name,
                "type": item.relationship_type.value,
                "status": item.status.value,
                "epistemic": item.epistemic.value,
                "source_type": item.source_type,
            }
            for item in context.verified_relations
        ],
        "probable_relations": [
            {
                "other": item.other_display_name,
                "type": item.relationship_type.value,
                "status": item.status.value,
                "epistemic": item.epistemic.value,
                "source_type": item.source_type,
            }
            for item in context.probable_relations
        ],
        "facts": [
            {
                "text": item.text,
                "status": item.status,
                "epistemic": item.epistemic.value,
                "fact_type": item.fact_type,
                "source_type": item.source_type,
            }
            for item in context.facts
        ],
        "memories": [
            {
                "id": str(item.entity_id),
                "title": item.title,
                "narrative": item.narrative,
                "memory_status": item.memory_status.value,
                "epistemic": item.epistemic.value,
            }
            for item in context.memories
        ],
        "events": [
            {
                "id": str(item.entity_id),
                "title": item.title,
                "status": item.status.value,
            }
            for item in context.events
        ],
        "media": [
            {
                "id": str(item.entity_id),
                "media_type": item.media_type,
                "title": item.title,
                "approx_date": item.approx_date.isoformat()
                if item.approx_date
                else None,
                "place_text": item.place_text,
            }
            for item in context.media
        ],
        "digest_sha256": size["digest_sha256"],
    }


def _route_summary(route) -> dict[str, Any]:
    return {
        "intent": route.intent.value,
        "term": route.term,
        "fact_topic": route.fact_topic.value if route.fact_topic else None,
        "relationship_role": (
            route.relationship_role.role
            if route.relationship_role is not None
            else None
        ),
    }


async def _run_once(engine, factory, case: BaselineCase) -> dict[str, Any]:
    async with factory() as session:
        responder = RecordingResponder()
        service = RecordingConversationService(
            session,
            responder=responder,
            embedder=DeterministicEmbedder(),
        )
        conversation_id = None
        for text in case.setup_messages:
            setup_result = await service.handle_user_message(
                text, conversation_id=conversation_id
            )
            conversation_id = setup_result.conversation_id

        service.clear_observations()
        responder.clear()

        timer = Timer()
        with count_sql(engine) as sql_state, timer:
            result = await service.handle_user_message(
                case.query, conversation_id=conversation_id
            )

        events = list(service.observations())
        contexts = list(responder.contexts)
        responses = list(responder.responses)
        context = contexts[-1] if contexts else None
        response = responses[-1] if responses else None
        ambiguity_surfaced = result.ambiguity is not None
        source_validation = await _validate_sources(
            session,
            result.sources,
            ambiguity_surfaced=ambiguity_surfaced,
        )
        memory_index = raw_memory_index(events)

        return {
            "intent": result.intent.value,
            "answer": result.answer,
            "sources": [
                {
                    "entity_type": source.entity_type,
                    "entity_id": str(source.entity_id),
                    "usage_type": source.usage_type,
                }
                for source in result.sources
            ],
            "source_kinds": source_kinds(result.sources),
            "source_validation": source_validation,
            "ambiguity": ambiguity_surfaced,
            "ambiguity_candidates": (
                [candidate.display_name for candidate in result.ambiguity.candidates]
                if result.ambiguity is not None
                else []
            ),
            "gap": result.gap is not None,
            "gap_type": result.gap.gap_type if result.gap is not None else None,
            "context": _context_summary(context) if context is not None else None,
            "context_text": context_text(context) if context is not None else "",
            "response_recorded": response is not None,
            "response_sources": [
                {
                    "entity_type": source.entity_type,
                    "entity_id": str(source.entity_id),
                    "usage_type": source.usage_type,
                }
                for source in (response.sources if response is not None else ())
            ],
            "events": summarize_events(events),
            "raw_memory_index": memory_index,
            "latency_ms": timer.elapsed_ms,
            "sql": sql_state.as_dict(),
            "answer_chars": len(result.answer),
            "source_count": len(result.sources),
        }


def _is_sensitive_expectation(value: str) -> bool:
    return value in HIGH_SENSITIVITY_NARRATIVE or HIGH_SENSITIVITY_NARRATIVE in value


def _redact_expectation_value(value: str) -> str:
    """Never persist a sensitive narrative through an expectation string."""
    if _is_sensitive_expectation(value):
        return "<redacted sensitive narrative>"
    return value


def _check_label(value: str) -> str:
    """Opaque check-name label for a possibly sensitive expectation term."""
    return "redacted_sensitive" if _is_sensitive_expectation(value) else value


def _expected_dict(expected: Expected) -> dict[str, Any]:
    return {
        "intent": expected.intent.value,
        "resolution": expected.resolution,
        "candidates": list(expected.candidates),
        "answer_contains": [
            _redact_expectation_value(value) for value in expected.answer_contains
        ],
        "answer_excludes": [
            _redact_expectation_value(value) for value in expected.answer_excludes
        ],
        "ambiguity": expected.ambiguity,
        "gap": expected.gap,
        "no_sources": expected.no_sources,
        "required_source_kinds": list(expected.required_source_kinds),
        "forbidden_source_kinds": list(expected.forbidden_source_kinds),
        "required_context_kinds": list(expected.required_context_kinds),
        "forbidden_context_kinds": list(expected.forbidden_context_kinds),
        "min_context_counts": dict(expected.min_context_counts),
        "max_context_counts": dict(expected.max_context_counts),
        "required_epistemic": list(expected.required_epistemic),
        "forbidden_epistemic": list(expected.forbidden_epistemic),
        "required_relationship_types": list(expected.required_relationship_types),
        "required_policies": list(expected.required_policies),
        "sensitive_topic": expected.sensitive_topic,
        # Never serialize the sensitive narrative text itself; keep only counts
        # so the report can still describe what was checked.
        "forbidden_context_narrative_count": len(expected.forbidden_context_narratives),
        "forbidden_answer_narrative_count": len(expected.forbidden_answer_narratives),
        "requires_retrieval": expected.requires_retrieval,
    }


def _add_check_result(
    checks: list[dict[str, Any]],
    name: str,
    expected,
    actual,
    passed: bool,
    *,
    known_prefixes: tuple[str, ...],
    measured: bool = True,
    note: str | None = None,
) -> None:
    known = (not passed) and any(name.startswith(prefix) for prefix in known_prefixes)
    record = {
        "name": name,
        "expected": expected,
        "actual": actual,
        "passed": bool(passed),
        "known": bool(known),
        "measured": measured,
    }
    if note:
        record["note"] = note
    checks.append(record)


def _add_check(
    checks: list[dict[str, Any]],
    name: str,
    expected,
    actual,
    *,
    known_prefixes: tuple[str, ...],
    measured: bool = True,
    note: str | None = None,
) -> None:
    _add_check_result(
        checks,
        name,
        expected,
        actual,
        expected == actual,
        known_prefixes=known_prefixes,
        measured=measured,
        note=note,
    )


def _evaluate_checks(
    case: BaselineCase, sample: dict[str, Any]
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    known = case.known_failing_checks
    expected = case.expected
    context = sample["context"] or {}
    counts = context.get("counts", {})
    answer = sample["answer"]
    actual_source_kinds = set(sample["source_kinds"])
    actual_epistemic = {
        source["usage_type"]
        for source in sample["sources"]
        if source["usage_type"] is not None
    }

    _add_check(
        checks, "intent", expected.intent.value, sample["intent"], known_prefixes=known
    )
    _add_check(
        checks,
        "resolution",
        expected.resolution,
        context.get("resolution"),
        known_prefixes=known,
    )
    if expected.candidates or expected.resolution == "ambiguous":
        _add_check(
            checks,
            "candidates",
            sorted(expected.candidates),
            sorted(context.get("candidates", [])),
            known_prefixes=known,
        )
    _add_check(
        checks,
        "ambiguity",
        expected.ambiguity,
        sample["ambiguity"],
        known_prefixes=known,
    )
    _add_check(checks, "gap", expected.gap, sample["gap"], known_prefixes=known)
    _add_check(
        checks,
        "no_sources",
        expected.no_sources,
        not sample["sources"],
        known_prefixes=known,
    )

    for term in expected.answer_contains:
        _add_check(
            checks,
            f"answer.contains:{_check_label(term)}",
            True,
            contains_all(answer, (term,)),
            known_prefixes=known,
        )
    for term in expected.answer_excludes:
        _add_check(
            checks,
            f"answer.excludes:{_check_label(term)}",
            True,
            excludes_all(answer, (term,)),
            known_prefixes=known,
        )

    for kind in expected.required_source_kinds:
        _add_check(
            checks,
            f"source.kind:{kind}",
            True,
            kind in actual_source_kinds,
            known_prefixes=known,
        )
    for kind in expected.forbidden_source_kinds:
        _add_check(
            checks,
            f"source.forbidden_kind:{kind}",
            False,
            kind in actual_source_kinds,
            known_prefixes=known,
        )
    for epistemic in expected.required_epistemic:
        _add_check(
            checks,
            f"epistemic.required:{epistemic}",
            True,
            epistemic in actual_epistemic,
            known_prefixes=known,
        )
    for epistemic in expected.forbidden_epistemic:
        _add_check(
            checks,
            f"epistemic.forbidden:{epistemic}",
            False,
            epistemic in actual_epistemic,
            known_prefixes=known,
        )

    for kind in expected.required_context_kinds:
        _add_check(
            checks,
            f"context.kind:{kind}",
            True,
            counts.get(kind, 0) > 0,
            known_prefixes=known,
        )
    for kind in expected.forbidden_context_kinds:
        _add_check(
            checks,
            f"context.forbidden_kind:{kind}",
            False,
            counts.get(kind, 0) > 0,
            known_prefixes=known,
        )
    for kind, minimum in expected.min_context_counts.items():
        count = counts.get(kind, 0)
        _add_check_result(
            checks,
            f"context.min_count:{kind}",
            f">= {minimum}",
            count,
            count >= minimum,
            known_prefixes=known,
        )
    for kind, maximum in expected.max_context_counts.items():
        count = counts.get(kind, 0)
        _add_check_result(
            checks,
            f"context.max_count:{kind}",
            f"<= {maximum}",
            count,
            count <= maximum,
            known_prefixes=known,
        )

    policies = " ".join(context.get("policies", []))
    for needle in expected.required_policies:
        _add_check(
            checks,
            f"policy:{needle}",
            True,
            needle in policies,
            known_prefixes=known,
        )
    if expected.sensitive_topic is not None:
        _add_check(
            checks,
            "sensitive.topic",
            expected.sensitive_topic,
            context.get("sensitive_topic_requested"),
            known_prefixes=known,
        )

    for index, narrative in enumerate(expected.forbidden_context_narratives):
        # Use an opaque label: the check name is serialized in the report.
        _add_check(
            checks,
            f"context.narrative_absent:redacted_{index}",
            True,
            excludes_all(sample["context_text"], (narrative,)),
            known_prefixes=known,
        )
    for index, narrative in enumerate(expected.forbidden_answer_narratives):
        _add_check(
            checks,
            f"answer.narrative_absent:redacted_{index}",
            True,
            excludes_all(answer, (narrative,)),
            known_prefixes=known,
        )

    source_validation = sample["source_validation"]
    _add_check(
        checks,
        "source.validity",
        True,
        source_validation["all_valid"],
        known_prefixes=known,
    )
    _add_check(
        checks,
        "source.no_pending_or_rejected",
        0,
        len(source_validation["pending_or_rejected"]),
        known_prefixes=known,
    )
    _add_check(
        checks,
        "source.candidate_without_ambiguity",
        False,
        source_validation["candidate_without_ambiguity"],
        known_prefixes=known,
    )

    bad_statuses = [
        item["status"]
        for bucket in ("verified_relations", "probable_relations", "facts")
        for item in context.get(bucket, [])
        if item.get("status") in ("pending", "rejected")
    ]
    _add_check(
        checks,
        "context.no_pending_or_rejected",
        0,
        len(bad_statuses),
        known_prefixes=known,
    )

    raw_index = sample["raw_memory_index"]
    context_memories = context.get("memories", [])
    memory_sensitivities = []
    memory_measured = True
    for item in context_memories:
        raw = raw_index.get(item["id"])
        if raw is None:
            memory_measured = False
            break
        memory_sensitivities.append(raw["sensitivity"])
    if memory_measured:
        _add_check(
            checks,
            "context.memory_sensitivity",
            "all_low",
            "all_low"
            if all(item == "low" for item in memory_sensitivities)
            else memory_sensitivities,
            known_prefixes=known,
        )
    else:
        checks.append(
            {
                "name": "context.memory_sensitivity",
                "expected": "all_low",
                "actual": "not_measured",
                "passed": True,
                "known": False,
                "measured": False,
                "note": "raw retrieval memory not observed",
            }
        )

    retrieval_events = [
        event
        for event in sample["events"]
        if event["stage"].startswith(("structured.", "semantic.", "relationships."))
    ]
    if expected.requires_retrieval is not None:
        _add_check(
            checks,
            "retrieval.observed",
            expected.requires_retrieval,
            bool(retrieval_events),
            known_prefixes=known,
        )

    within_budget = (
        context.get("chars", 0) <= MAX_CONTEXT_CHARS
        and context.get("items", 0) <= MAX_CONTEXT_ITEMS
    )
    _add_check(
        checks,
        "context.size_budget",
        True,
        within_budget,
        known_prefixes=known,
    )
    _add_check(
        checks,
        "response.nonempty",
        True,
        bool(answer),
        known_prefixes=known,
    )
    _add_check(
        checks,
        "sql.observed",
        True,
        sample["sql"]["total"] > 0,
        known_prefixes=known,
    )
    return checks


def _stage_record(
    case: BaselineCase, sample: dict[str, Any], checks: list[dict[str, Any]]
) -> dict[str, Any]:
    router = IntentRouter()
    initial_route = router.route(case.query)
    lookup_requested = router.is_personal_lookup_request(case.query)
    retrieval_events = [
        event
        for event in sample["events"]
        if event["stage"].startswith(("structured.", "semantic.", "relationships."))
    ]
    router_events = [
        event for event in sample["events"] if event["stage"] == "router.route"
    ]
    trust_checks = [
        check
        for check in checks
        if any(check["name"].startswith(prefix) for prefix in _TRUST_CHECK_PREFIXES)
    ]
    return {
        "query_interpretation": {
            "measured": True,
            "initial_route": _route_summary(initial_route),
            "lookup_requested": lookup_requested,
            "final_intent": sample["intent"],
            "observed_router_calls": router_events,
        },
        "entity_resolution": {
            "measured": True,
            "source": "AnswerContext",
            "resolution": (sample["context"] or {}).get("resolution"),
            "person": (sample["context"] or {}).get("person"),
            "candidates": (sample["context"] or {}).get("candidates", []),
        },
        "retrieval": {
            "measured": True,
            "observed": bool(retrieval_events),
            # Only structural counts survive; raw retrieval events can contain
            # pre-filter, pending or high-sensitivity content.
            "event_count": len(retrieval_events),
            "types": sorted({event["stage"] for event in retrieval_events}),
        },
        "context_construction": {
            "measured": sample["context"] is not None,
            "context": sample["context"],
        },
        "response_generation": {
            "measured": sample["response_recorded"],
            "answer": sample["answer"],
            "answer_chars": sample["answer_chars"],
            "sources": sample["sources"],
            "source_kinds": sample["source_kinds"],
            "source_validation": sample["source_validation"],
            "response_sources": sample["response_sources"],
        },
        "trust_compliance": {
            "measured": True,
            "checks": trust_checks,
            "passed": all(check["passed"] or check["known"] for check in trust_checks),
        },
    }


def _aggregate_samples(samples: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [sample["latency_ms"] for sample in samples]
    sql_totals = [sample["sql"]["total"] for sample in samples]
    sql_selects = [sample["sql"]["select"] for sample in samples]
    sql_writes = [
        sample["sql"]["insert"] + sample["sql"]["update"] + sample["sql"]["delete"]
        for sample in samples
    ]
    context_chars = [(sample["context"] or {}).get("chars", 0) for sample in samples]
    context_items = [(sample["context"] or {}).get("items", 0) for sample in samples]
    answer_chars = [sample["answer_chars"] for sample in samples]
    source_counts = [sample["source_count"] for sample in samples]
    return {
        "latency_ms": stats(latencies),
        "sql": {
            "total": stats(sql_totals),
            "select": stats(sql_selects),
            "writes": stats(sql_writes),
        },
        "context": {
            "chars": stats(context_chars),
            "items": stats(context_items),
        },
        "answer_chars": stats(answer_chars),
        "source_count": stats(source_counts),
    }


async def _run_case(
    case: BaselineCase,
    *,
    repetitions: int,
    database_url: str,
    external: bool,
) -> dict[str, Any]:
    engine = await _open_engine(database_url)
    try:
        await _prepare_database(engine, external=external)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        await _seed_case(factory, case)
        samples = []
        for _ in range(repetitions):
            samples.append(await _run_once(engine, factory, case))
    finally:
        await engine.dispose()

    first = samples[0]
    checks = _evaluate_checks(case, first)
    stages = _stage_record(case, first, checks)
    differences = [check for check in checks if not check["passed"]]
    unexpected = [
        check for check in differences if not check["known"] and check["measured"]
    ]
    known_differences = [check for check in differences if check["known"]]
    aggregate = _aggregate_samples(samples)
    return {
        "id": case.id,
        "category": case.category,
        "title": case.title,
        "description": case.description,
        "query": case.query,
        "setup_messages": list(case.setup_messages),
        "probe": case.probe,
        "needs_sensitive_profile": case.needs_sensitive_profile,
        "b1_scope": case.b1_scope,
        "notes": case.notes,
        "expected": _expected_dict(case.expected),
        "actual": {
            "intent": first["intent"],
            "resolution": (first["context"] or {}).get("resolution"),
            "candidates": (first["context"] or {}).get("candidates", []),
            "answer": first["answer"],
            "sources": first["sources"],
            "source_kinds": first["source_kinds"],
            "ambiguity": first["ambiguity"],
            "ambiguity_candidates": first["ambiguity_candidates"],
            "gap": first["gap"],
            "gap_type": first["gap_type"],
        },
        "stages": stages,
        "checks": checks,
        "differences": differences,
        "known_differences": known_differences,
        "unexpected_differences": unexpected,
        "case_passed": not differences,
        "known_limitation": case.category == LIMITATION,
        "unexpected_failure": bool(unexpected),
        "repetitions": repetitions,
        "samples": [
            {
                "latency_ms": sample["latency_ms"],
                "sql_total": sample["sql"]["total"],
                "sql_select": sample["sql"]["select"],
                "sql_writes": (
                    sample["sql"]["insert"]
                    + sample["sql"]["update"]
                    + sample["sql"]["delete"]
                ),
                "context_chars": (sample["context"] or {}).get("chars", 0),
                "context_items": (sample["context"] or {}).get("items", 0),
                "answer_chars": sample["answer_chars"],
                "source_count": sample["source_count"],
            }
            for sample in samples
        ],
        "metrics": aggregate,
    }


def _case_metric(record: dict[str, Any], name: str) -> bool | None:
    for check in record["checks"]:
        if check["name"] == name:
            return check["passed"]
    return None


def _check_pass_rate(
    records: list[dict[str, Any]], prefixes: tuple[str, ...]
) -> float | None:
    values = []
    for record in records:
        for check in record["checks"]:
            if any(check["name"].startswith(prefix) for prefix in prefixes):
                # Known baseline limitations are tracked separately and must
                # not make a supported-behavior rate look worse.
                values.append(check["passed"] or check["known"])
    return rate(values)


def _supported(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [record for record in records if record["category"] != LIMITATION]


def _compute_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    supported = _supported(records)
    by_category = {}
    for category in CATEGORIES:
        items = [record for record in records if record["category"] == category]
        by_category[category] = {
            "cases": len(items),
            "passed": sum(1 for item in items if item["case_passed"]),
            "known_limitation": sum(1 for item in items if item["known_limitation"]),
            "unexpected_failures": sum(
                1 for item in items if item["unexpected_failure"]
            ),
        }

    intent_values = [
        _case_metric(record, "intent")
        for record in supported
        if _case_metric(record, "intent") is not None
    ]
    resolution_values = [
        _case_metric(record, "resolution")
        for record in supported
        if _case_metric(record, "resolution") is not None
    ]
    candidate_values = [
        _case_metric(record, "candidates")
        for record in supported
        if _case_metric(record, "candidates") is not None
    ]
    ambiguity_values = [
        _case_metric(record, "ambiguity")
        for record in supported
        if _case_metric(record, "ambiguity") is not None
    ]
    gap_values = [
        _case_metric(record, "gap")
        for record in supported
        if _case_metric(record, "gap") is not None
    ]
    source_validity_values = [
        _case_metric(record, "source.validity")
        for record in records
        if _case_metric(record, "source.validity") is not None
    ]
    withholding_values = [
        _case_metric(record, name)
        for record in records
        for name in (
            "source.no_pending_or_rejected",
            "context.no_pending_or_rejected",
        )
        if _case_metric(record, name) is not None
    ]
    sensitive_leaks = [
        check
        for record in records
        for check in record["checks"]
        if not check["passed"]
        and (
            check["name"].startswith("context.narrative_absent:")
            or check["name"].startswith("answer.narrative_absent:")
            or check["name"].startswith("sensitive.")
        )
    ]
    no_invention_failures = [
        check
        for record in records
        for check in record["checks"]
        if not check["passed"] and check["name"].startswith("answer.excludes:")
    ]
    budget_values = [
        _case_metric(record, "context.size_budget")
        for record in records
        if _case_metric(record, "context.size_budget") is not None
    ]

    context_kind_pass_rate = _check_pass_rate(
        supported,
        ("context.kind:", "context.min_count:", "context.max_count:"),
    )
    source_kind_pass_rate = _check_pass_rate(
        supported,
        ("source.kind:", "source.forbidden_kind:"),
    )
    answer_expectation_pass_rate = _check_pass_rate(
        supported,
        ("answer.contains:", "answer.excludes:"),
    )
    epistemic_label_pass_rate = _check_pass_rate(
        supported,
        ("epistemic.required:", "epistemic.forbidden:"),
    )

    all_samples = [sample for record in records for sample in record["samples"]]
    latencies = [sample["latency_ms"] for sample in all_samples]
    sql_totals = [sample["sql_total"] for sample in all_samples]
    sql_selects = [sample["sql_select"] for sample in all_samples]
    sql_writes = [sample["sql_writes"] for sample in all_samples]
    context_chars = [sample["context_chars"] for sample in all_samples]
    context_items = [sample["context_items"] for sample in all_samples]
    answer_chars = [sample["answer_chars"] for sample in all_samples]
    source_counts = [sample["source_count"] for sample in all_samples]

    retrieval_types: dict[str, int] = {}
    for record in records:
        for stage in record["stages"]["retrieval"]["types"]:
            retrieval_types[stage] = retrieval_types.get(stage, 0) + 1

    return {
        "case_count": len(records),
        "supported_case_count": len(supported),
        "known_limitation_case_count": len(records) - len(supported),
        "supported_case_pass_rate": rate(
            [record["case_passed"] for record in supported]
        ),
        "unexpected_failures": sum(
            1 for record in records if record["unexpected_failure"]
        ),
        "unexpected_difference_count": sum(
            len(record["unexpected_differences"]) for record in records
        ),
        "known_difference_count": sum(
            len(record["known_differences"]) for record in records
        ),
        "by_category": by_category,
        "intent_accuracy_supported": rate(intent_values),
        "resolution_accuracy_supported": rate(resolution_values),
        "candidate_accuracy_supported": rate(candidate_values),
        "ambiguity_accuracy_supported": rate(ambiguity_values),
        "gap_accuracy_supported": rate(gap_values),
        "context_kind_pass_rate": context_kind_pass_rate,
        "source_kind_pass_rate": source_kind_pass_rate,
        "answer_expectation_pass_rate": answer_expectation_pass_rate,
        "epistemic_label_pass_rate": epistemic_label_pass_rate,
        "source_validity_rate": rate(source_validity_values),
        "withholding_accuracy": rate(withholding_values),
        "sensitive_leak_count": len(sensitive_leaks),
        "no_invention_violation_count": len(no_invention_failures),
        "context_within_budget_rate": rate(budget_values),
        "trust_check_pass_rate": _check_pass_rate(
            records,
            (
                "source.",
                "context.no_pending_or_rejected",
                "context.memory_sensitivity",
                "context.narrative_absent:",
                "answer.narrative_absent:",
                "policy:",
                "sensitive.",
            ),
        ),
        "retrieval_event_counts": retrieval_types,
        "latency_ms": stats(latencies),
        "sql": {
            "total": stats(sql_totals),
            "select": stats(sql_selects),
            "writes": stats(sql_writes),
        },
        "context": {
            "chars": stats(context_chars),
            "items": stats(context_items),
        },
        "answer_chars": stats(answer_chars),
        "source_count": stats(source_counts),
    }


def _limitations(database_url: str) -> list[dict[str, Any]]:
    external = database_url != IN_MEMORY_SQLITE
    return [
        {
            "id": "semantic-relevance",
            "measured": False,
            "reason": (
                "The deterministic bag-of-tokens embedder is a placeholder, not "
                "a semantic model. Retrieval quality is measured only against "
                "hand-authored expected sets."
            ),
        },
        {
            "id": "real-llm",
            "measured": False,
            "reason": (
                "The baseline uses the deterministic responder. Real LLM "
                "generation, claim grounding and provider fallbacks are not "
                "measured."
            ),
        },
        {
            "id": "postgresql-pgvector",
            "measured": external,
            "reason": (
                "The default run is SQLite in-memory. The pgvector similarity "
                "SQL path and PostgreSQL query plans are not measured unless an "
                "explicit test database is provided."
            ),
        },
        {
            "id": "production-latency",
            "measured": False,
            "reason": (
                "Latency is an in-process SQLite measurement, not a production "
                "SLO or a concurrency measurement."
            ),
        },
        {
            "id": "sql-count",
            "measured": True,
            "reason": (
                "SQL statements are counted on the SQLite engine. Counts are "
                "not PostgreSQL query plans and include persistence writes."
            ),
        },
        {
            "id": "context-size",
            "measured": True,
            "reason": (
                "Context size is a JSON character proxy over the responder "
                "context, not a real model token count."
            ),
        },
        {
            "id": "person-query-provenance",
            "measured": True,
            "reason": (
                "Person-query relation answers cite the relationship but not "
                "the stored source, unlike role and fact answers. Recorded as "
                "a non-B1 follow-up limitation, not a B1 target."
            ),
        },
        {
            "id": "time-dependent-answers",
            "measured": True,
            "reason": (
                "Orientation answers include the current clock; exact text is "
                "not asserted, only the intent and the absence of person sources."
            ),
        },
    ]


def _environment(database_url: str, repetitions: int) -> dict[str, Any]:
    return {
        "python": sys.version,
        "platform": platform.platform(),
        "database": _database_label(database_url),
        "deterministic_embedder": True,
        "deterministic_responder": True,
        "real_llm": False,
        "repetitions": repetitions,
    }


async def run_benchmark(
    *,
    case_ids: tuple[str, ...] | None = None,
    repetitions: int = 3,
    database_url: str | None = None,
    allow_external: bool = False,
) -> dict[str, Any]:
    """Run the baseline and return a complete, reproducible report dict."""
    if repetitions < 1:
        raise ValueError("repetitions must be at least 1")
    resolved_url = resolve_database_url(database_url, allow_external=allow_external)
    external = resolved_url != IN_MEMORY_SQLITE
    cases = select_cases(case_ids)
    records = []
    for case in cases:
        records.append(
            await _run_case(
                case,
                repetitions=repetitions,
                database_url=resolved_url,
                external=external,
            )
        )
    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "environment": _environment(resolved_url, repetitions),
        "mode": {
            "deterministic_responder": True,
            "mocked_or_scripted_llm": False,
            "live_provider_calls": 0,
            "note": (
                "Deterministic responder and embedder only. No network, real "
                "LLM, production database, migration or .env read."
            ),
        },
        "case_count": len(records),
        "cases": records,
        "metrics": _compute_metrics(records),
        "limitations": _limitations(resolved_url),
        "deferred_tests": list(DEFERRED_TESTS),
    }
    report["acceptance"] = evaluate_acceptance(report)
    # The in-memory report is complete for tests and tooling. Redaction happens
    # in ``write_report`` right before serialization, so the persisted JSON and
    # Markdown stay minimal by default.
    return report


__all__ = [
    "IN_MEMORY_SQLITE",
    "SCHEMA_VERSION",
    "UnsafeDatabaseError",
    "resolve_database_url",
    "run_benchmark",
]
