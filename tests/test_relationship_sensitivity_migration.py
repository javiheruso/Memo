"""S1 migration test: reversible nullable relationship sensitivity column.

The migration is exercised against an isolated temporary SQLite database only.
No real database, no ``MEMO_TEST_DATABASE_URL`` and no external connection is
used here.

PostgreSQL is intentionally not connected here. The migration reuses the shared
``sensitivity_level`` enum through ``postgresql.ENUM(..., create_type=False)``;
the test pins that property statically so the migration can never create or
drop the shared type. A live PostgreSQL upgrade/downgrade requires an explicitly
authorized safe test database; when ``MEMO_TEST_DATABASE_URL`` is unset/empty it
stays deliberately blocked instead of falling back to any configured database.
"""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import postgresql

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "b7e1f2a3c4d5_add_relationship_sensitivity_level.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("s1_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _column_info(conn) -> dict[str, tuple]:
    rows = conn.exec_driver_sql("PRAGMA table_info(relationships)").fetchall()
    return {row[1]: row for row in rows}


def _render_offline_sql(module, direction: str, dialect_name: str) -> str:
    """Render one migration direction as SQL without any real connection."""
    buffer = io.StringIO()
    context = MigrationContext.configure(
        dialect_name=dialect_name,
        opts={"as_sql": True, "output_buffer": buffer},
    )
    module.op = Operations(context)
    getattr(module, direction)()
    return buffer.getvalue()


def test_migration_reuses_shared_postgres_enum_without_creating_it() -> None:
    module = _load_migration()

    assert isinstance(module.sensitivity_level, postgresql.ENUM)
    assert module.sensitivity_level.name == "sensitivity_level"
    # The whole point of S1: never CREATE/DROP the shared enum type.
    assert module.sensitivity_level.create_type is False
    assert tuple(module.sensitivity_level.enums) == ("low", "medium", "high")


def test_upgrade_offline_sql_never_creates_or_drops_the_shared_enum() -> None:
    module = _load_migration()
    upgrade_sql = _render_offline_sql(module, "upgrade", "postgresql")
    normalized = upgrade_sql.upper()

    assert "ALTER TABLE RELATIONSHIPS ADD COLUMN SENSITIVITY_LEVEL" in normalized
    # The shared enum already exists; S1 only adds the column that references it.
    assert "CREATE TYPE" not in normalized
    assert "DROP TYPE" not in normalized


def test_downgrade_offline_sql_never_drops_the_shared_enum() -> None:
    module = _load_migration()
    downgrade_sql = _render_offline_sql(module, "downgrade", "postgresql")
    normalized = downgrade_sql.upper()

    assert "ALTER TABLE RELATIONSHIPS DROP COLUMN SENSITIVITY_LEVEL" in normalized
    assert "DROP TYPE" not in normalized
    assert "CREATE TYPE" not in normalized


def test_upgrade_offline_sql_renders_sqlite_varchar_six() -> None:
    module = _load_migration()
    upgrade_sql = _render_offline_sql(module, "upgrade", "sqlite")
    # SQLite has no native enum: the shared type renders as VARCHAR(6).
    assert "VARCHAR(6)" in upgrade_sql


def test_migration_upgrade_and_downgrade_on_isolated_sqlite(tmp_path: Path) -> None:
    engine = sa.create_engine(f"sqlite:///{tmp_path / 's1_migration.db'}")
    module = _load_migration()

    with engine.begin() as conn:
        # Minimal pre-S1 relationships table: the migration only adds/drops one
        # nullable column, so the full baseline schema is unnecessary here.
        conn.exec_driver_sql(
            "CREATE TABLE relationships ("
            "id CHAR(32) PRIMARY KEY, "
            "person_a_id CHAR(32) NOT NULL, "
            "person_b_id CHAR(32) NOT NULL)"
        )
        # A historical row that exists before S1 must keep NULL (unclassified).
        conn.exec_driver_sql(
            "INSERT INTO relationships (id, person_a_id, person_b_id) "
            "VALUES ('historical', 'a', 'b')"
        )
        operations = Operations(MigrationContext.configure(conn))
        # The migration module imported ``op`` from Alembic; point it at the
        # isolated connection instead of the ambient environment.
        module.op = operations

        assert "sensitivity_level" not in _column_info(conn)

        module.upgrade()
        upgraded = _column_info(conn)
        assert "sensitivity_level" in upgraded
        # nullable=True -> notnull flag is 0.
        assert upgraded["sensitivity_level"][3] == 0
        # No backfill: the pre-existing row is left unclassified.
        historical = conn.exec_driver_sql(
            "SELECT sensitivity_level FROM relationships WHERE id = 'historical'"
        ).scalar_one_or_none()
        assert historical is None

        module.downgrade()
        assert "sensitivity_level" not in _column_info(conn)

    engine.dispose()


def test_postgres_migration_is_blocked_without_an_authorized_safe_test_db() -> None:
    """Document the explicit block instead of connecting anywhere.

    The validation profile unsets ``MEMO_TEST_DATABASE_URL``. In that state the
    PostgreSQL migration is *not* run and no ambient database URL is used. When
    an authorized safe test database is provided, a live upgrade/downgrade can
    be run against it deliberately.
    """
    from app.core.config import settings

    if settings.test_database_url:
        pytest.skip(
            "An explicit safe PostgreSQL test database is configured; run the "
            "live upgrade/downgrade deliberately outside this SQLite test."
        )
    assert not settings.test_database_url
