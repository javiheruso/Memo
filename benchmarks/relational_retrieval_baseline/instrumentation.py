"""Observation-only instrumentation for the baseline harness.

The instrumented service is a subclass of the production
``ConversationService``. It replaces a few collaborators with thin recording
proxies that delegate to the real objects and only observe their return values.
No routing, retrieval, policy, context or response behavior is changed.

The proxies record:

- every ``IntentRouter.route`` call;
- every structured retrieval call;
- every semantic retrieval call;
- every relationship lookup used by a role query.

The responder records the exact ``AnswerContext`` it received and the
``Response`` it produced. The final ``ChatResult`` is still the production one.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Self

from sqlalchemy import event

from app.embeddings.base import Embedder
from app.llm.base import Responder, Response
from app.llm.deterministic import DeterministicResponder
from app.retrieval.context_builder import AnswerContext
from app.services.conversation import ConversationService


@dataclass
class RecordingResponder:
    """Deterministic responder that records its inputs and outputs."""

    inner: Responder = field(default_factory=DeterministicResponder)
    contexts: list[AnswerContext] = field(default_factory=list)
    responses: list[Response] = field(default_factory=list)

    async def respond(
        self,
        context: AnswerContext,
        *,
        message: str | None = None,
        history=(),
        style=None,
    ) -> Response:
        self.contexts.append(context)
        response = await self.inner.respond(
            context,
            message=message,
            history=history,
            style=style,
        )
        self.responses.append(response)
        return response

    def clear(self) -> None:
        self.contexts.clear()
        self.responses.clear()


class _RecordingRouter:
    """Delegating proxy that records every route result."""

    def __init__(self, inner, sink: list[tuple[str, Any]]) -> None:
        self._inner = inner
        self._sink = sink

    def route(self, text: str):
        result = self._inner.route(text)
        self._sink.append(("router.route", (text, result)))
        return result

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


class _RecordingStructuredRetriever:
    """Delegating proxy for the structured retriever."""

    def __init__(self, inner, sink: list[tuple[str, Any]]) -> None:
        self._inner = inner
        self._sink = sink

    async def retrieve(self, person_id):
        data = await self._inner.retrieve(person_id)
        self._sink.append(("structured.retrieve", data))
        return data

    async def retrieve_facts(self, person_id, *, topic):
        data = await self._inner.retrieve_facts(person_id, topic=topic)
        self._sink.append(("structured.retrieve_facts", data))
        return data

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


class _RecordingSemanticRetriever:
    """Delegating proxy for the semantic memory retriever."""

    def __init__(self, inner, sink: list[tuple[str, Any]]) -> None:
        self._inner = inner
        self._sink = sink

    async def search(self, query: str, **kwargs):
        result = await self._inner.search(query, **kwargs)
        self._sink.append(("semantic.search", result))
        return result

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


class _RecordingRelationshipRepository:
    """Delegating proxy for the relationship lookup used by role queries."""

    def __init__(self, inner, sink: list[tuple[str, Any]]) -> None:
        self._inner = inner
        self._sink = sink

    async def for_person(self, person_id):
        rows = await self._inner.for_person(person_id)
        self._sink.append(("relationships.for_person", rows))
        return rows

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


class RecordingConversationService(ConversationService):
    """Production service with observation-only recording proxies."""

    def __init__(
        self,
        *args,
        embedder: Embedder,
        **kwargs,
    ) -> None:
        super().__init__(*args, embedder=embedder, **kwargs)
        self._events: list[tuple[str, Any]] = []
        self._router = _RecordingRouter(self._router, self._events)
        self._structured_retriever = _RecordingStructuredRetriever(
            self._structured_retriever, self._events
        )
        self._semantic_retriever = _RecordingSemanticRetriever(
            self._semantic_retriever, self._events
        )
        self._relationships = _RecordingRelationshipRepository(
            self._relationships, self._events
        )

    def clear_observations(self) -> None:
        self._events.clear()

    def observations(self) -> list[tuple[str, Any]]:
        return self._events


@dataclass
class SqlCounterState:
    """Observed SQL statements for one measured turn."""

    total: int = 0
    select: int = 0
    insert: int = 0
    update: int = 0
    delete: int = 0
    other: int = 0
    statements: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "select": self.select,
            "insert": self.insert,
            "update": self.update,
            "delete": self.delete,
            "other": self.other,
            # Keep only a small, non-sensitive summary of statement kinds.
            "statement_kinds": sorted(set(self.statements)),
        }


def _statement_kind(statement: str) -> str:
    stripped = statement.lstrip()
    if not stripped:
        return "other"
    return stripped.split(None, 1)[0].upper()


@contextmanager
def count_sql(engine):
    """Count SQL statements executed through ``engine`` inside the block.

    The listener is scoped to the block and removed afterwards. It observes
    the sync engine, which is what SQLAlchemy uses under asyncio.
    """
    state = SqlCounterState()

    def before_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        kind = _statement_kind(statement)
        state.total += 1
        state.statements.append(kind)
        if kind == "SELECT":
            state.select += 1
        elif kind == "INSERT":
            state.insert += 1
        elif kind == "UPDATE":
            state.update += 1
        elif kind == "DELETE":
            state.delete += 1
        else:
            state.other += 1

    event.listen(engine.sync_engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield state
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before_cursor_execute)


class Timer:
    """Simple wall-clock timer for one measured turn."""

    def __init__(self) -> None:
        self.started_at = 0.0
        self.elapsed_ms = 0.0

    def __enter__(self) -> Self:
        self.started_at = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.elapsed_ms = (time.perf_counter() - self.started_at) * 1000.0


__all__ = [
    "RecordingConversationService",
    "RecordingResponder",
    "SqlCounterState",
    "Timer",
    "count_sql",
]
