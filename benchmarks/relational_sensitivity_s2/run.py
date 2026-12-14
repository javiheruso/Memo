"""Run the isolated S2 classified fact-and-relationship evaluation profile.

Usage::

    python -m benchmarks.relational_sensitivity_s2.run

It creates a throwaway in-memory SQLite database, seeds only the fictional S2
profiles, runs the real read-only B2 retriever and prints the comparison matrix.
It never connects to PostgreSQL or to the application database.
"""

from __future__ import annotations

import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401  (register every model on Base.metadata)
from app.db.base import Base
from benchmarks.relational_sensitivity_s2.harness import (
    format_rows,
    run_profile_matrix,
)


async def _run() -> str:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            rows = await run_profile_matrix(session)
        return format_rows(rows)
    finally:
        await engine.dispose()


def main() -> None:
    print(asyncio.run(_run()))


if __name__ == "__main__":
    main()
