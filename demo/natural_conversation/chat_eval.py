"""Local, non-network 10-minute evaluation of the Spanish chat flow.

The harness uses the real FastAPI route (``POST /api/v1/chat``) through an
in-process ASGI transport and a disposable in-memory SQLite database. It seeds
the fictional Carmen family universe, runs a scripted conversation, and checks
behavior rather than JSON shape alone: intents, answers, gaps, provenance,
trust status and the absence of invented sources.

Run with::

    python -m demo.natural_conversation.chat_eval

The deterministic responder/embedder are used by default. No LLM, embedding
server, network or paid API is contacted.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid

# Configure a disposable, non-network database before importing app settings.
os.environ["MEMO_ENVIRONMENT"] = "development"
os.environ["MEMO_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["MEMO_RESPONDER"] = "deterministic"
os.environ["MEMO_EMBEDDER"] = "deterministic"
os.environ["MEMO_AUTO_MIGRATE"] = "false"
os.environ.pop("MEMO_LLM_BASE_URL", None)
os.environ.pop("MEMO_LLM_API_KEY", None)
os.environ.pop("MEMO_EMBEDDER_BASE_URL", None)
os.environ.pop("MEMO_EMBEDDER_API_KEY", None)

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.db.base import Base
from app.main import app
from app.models import (
    Event,
    Fact,
    Media,
    Memory,
    Person,
    Relationship,
    Source,
)
from demo.natural_conversation.scenarios import (
    API,
    TurnResult,
    assert_turn,
    build_scenarios,
)
from demo.natural_conversation.seed import (
    NaturalDemoUniverse,
    seed_natural_demo,
)

_ENTITY_MODELS = {
    "person": Person,
    "relationship": Relationship,
    "fact": Fact,
    "memory": Memory,
    "event": Event,
    "media": Media,
    "source": Source,
}


async def _assert_sources_exist(
    session: AsyncSession, sources: list[dict]
) -> None:
    """Every returned source id must exist in the matching seeded table."""
    for source in sources:
        entity_type = source["entity_type"]
        model = _ENTITY_MODELS.get(entity_type)
        assert model is not None, f"unknown source entity type: {entity_type}"
        entity_id = uuid.UUID(source["entity_id"])
        assert await session.get(model, entity_id) is not None, (
            f"source {entity_type}/{entity_id} does not exist"
        )


async def run_demo_flow(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[NaturalDemoUniverse, list[TurnResult], float]:
    """Run the scripted conversation through the real chat route."""
    async with factory() as session:
        universe = await seed_natural_demo(session)

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    results: list[TurnResult] = []
    conversation_id: str | None = None
    total_ms = 0.0
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://demo"
        ) as client:
            for expectation in build_scenarios(universe):
                payload: dict[str, str] = {"message": expectation.message}
                if conversation_id is not None:
                    payload["conversation_id"] = conversation_id
                started = time.perf_counter()
                response = await client.post(API, json=payload)
                latency_ms = (time.perf_counter() - started) * 1000
                total_ms += latency_ms
                assert response.status_code == 200, response.text
                body = response.json()
                conversation_id = body["conversation_id"]
                result = TurnResult(
                    message=expectation.message,
                    intent=body["intent"],
                    answer=body["answer"],
                    sources=body["sources"],
                    gap=body["gap"],
                    latency_ms=latency_ms,
                    body=body,
                )
                async with factory() as session:
                    await _assert_sources_exist(session, result.sources)
                assert_turn(expectation, result, universe)
                results.append(result)
    finally:
        app.dependency_overrides.clear()
    return universe, results, total_ms


def _print_report(results: list[TurnResult], total_ms: float) -> None:
    print("Memo - demostración de conversación natural (datos ficticios)")
    print("=" * 72)
    for index, result in enumerate(results, start=1):
        source_summary = ", ".join(
            f"{source['entity_type']}:{source.get('usage_type')}"
            for source in result.sources
        )
        print(f"\n[{index:02d}] > {result.message}")
        print(f"     intent={result.intent} latency={result.latency_ms:.1f} ms")
        print(f"     {result.answer}")
        print(f"     fuentes: {source_summary or 'ninguna'}")
        if result.gap is not None:
            print(
                f"     hueco: {result.gap['gap_type']} "
                f"({result.gap['status']})"
            )
    print("\n" + "=" * 72)
    print(
        f"{len(results)} turnos verificados; latencia total {total_ms:.1f} ms "
        f"(media {total_ms / len(results):.1f} ms/turno)."
    )
    print(
        "Límites: esta evaluación fija el responder determinista y el embedder "
        "determinista; compara tokens, no semántica real. Para un modelo local, "
        "usa `cli run --llm-base-url ... --llm-model ...`."
    )


async def main() -> int:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        _, results, total_ms = await run_demo_flow(factory)
        _print_report(results, total_ms)
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except AssertionError as exc:
        print(f"DEMO EVALUATION FAILED: {exc}", file=sys.stderr)
        raise
