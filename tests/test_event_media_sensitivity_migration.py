"""S4.1 migration test: reversible nullable event/media sensitivity columns.

The migration is exercised against an isolated temporary SQLite database only.
No real database, no ``MEMO_TEST_DATABASE_URL`` and no external connection is
used here.

PostgreSQL is intentionally not connected here. The migration reuses the shared
``sensitivity_level`` enum through ``postgresql.ENUM(..., create_type=False)``;
the test pins that property statically and asserts the rendered offline SQL
never creates or drops the shared type, never adds an index and never backfills
or defaults the new columns. A live PostgreSQL upgrade/downgrade requires an
explicitly authorized safe test database; when ``MEMO_TEST_DATABASE_URL`` is
unset/empty it stays deliberately blocked instead of falling back to any
configured database.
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
    / "e5b6c7d8f9a0_add_event_media_sensitivity_level.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("s4_1_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _column_info(conn, table: str) -> dict[str, tuple]:
    rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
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


def test_migration_is_linear_after_s3_1() -> None:
    module = _load_migration()
    assert module.revision == "e5b6c7d8f9a0"
    assert module.down_revision == "d4a1b2c3e4f5"


def test_migration_reuses_shared_postgres_enum_without_creating_it() -> None:
    module = _load_migration()

    assert isinstance(module.sensitivity_level, postgresql.ENUM)
    assert module.sensitivity_level.name == "sensitivity_level"
    # The whole point of S4.1: never CREATE/DROP the shared enum type.
    assert module.sensitivity_level.create_type is False
    assert tuple(module.sensitivity_level.enums) == ("low", "medium", "high")


def test_upgrade_offline_sql_postgresql_adds_both_nullable_columns() -> None:
    module = _load_migration()
    upgrade_sql = _render_offline_sql(module, "upgrade", "postgresql")
    normalized = upgrade_sql.upper()

    assert "ALTER TABLE EVENTS ADD COLUMN SENSITIVITY_LEVEL" in normalized
    assert "ALTER TABLE MEDIA ADD COLUMN SENSITIVITY_LEVEL" in normalized
    assert "NOT NULL" not in normalized
    assert "DEFAULT" not in normalized
    assert "CREATE INDEX" not in normalized
    assert "CREATE TYPE" not in normalized
    assert "DROP TYPE" not in normalized


def test_downgrade_offline_sql_postgresql_drops_both_columns() -> None:
    module = _load_migration()
    downgrade_sql = _render_offline_sql(module, "downgrade", "postgresql")
    normalized = downgrade_sql.upper()

    assert "ALTER TABLE MEDIA DROP COLUMN SENSITIVITY_LEVEL" in normalized
    assert "ALTER TABLE EVENTS DROP COLUMN SENSITIVITY_LEVEL" in normalized
    assert "DROP TYPE" not in normalized
    assert "CREATE TYPE" not in normalized


def test_upgrade_offline_sql_sqlite_renders_varchar_six_for_both_tables() -> None:
    module = _load_migration()
    upgrade_sql = _render_offline_sql(module, "upgrade", "sqlite")
    normalized = upgrade_sql.upper()

    assert "ALTER TABLE EVENTS ADD COLUMN SENSITIVITY_LEVEL VARCHAR(6)" in normalized
    assert "ALTER TABLE MEDIA ADD COLUMN SENSITIVITY_LEVEL VARCHAR(6)" in normalized


def test_migration_upgrade_and_downgrade_on_isolated_sqlite(tmp_path: Path) -> None:
    engine = sa.create_engine(f"sqlite:///{tmp_path / 's4_1_migration.db'}")
    module = _load_migration()

    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE events (id CHAR(32) PRIMARY KEY, title VARCHAR(255) NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE media ("
            "id CHAR(32) PRIMARY KEY, "
            "storage_path VARCHAR(500) NOT NULL)"
        )
        conn.exec_driver_sql(
            "INSERT INTO events (id, title) VALUES ('historical_event', 'Old')"
        )
        conn.exec_driver_sql(
            "INSERT INTO media (id, storage_path) VALUES ('historical_media', 'a.jpg')"
        )
        operations = Operations(MigrationContext.configure(conn))
        module.op = operations

        assert "sensitivity_level" not in _column_info(conn, "events")
        assert "sensitivity_level" not in _column_info(conn, "media")

        module.upgrade()
        events = _column_info(conn, "events")
        media = _column_info(conn, "media")
        assert "sensitivity_level" in events
        assert "sensitivity_level" in media
        # nullable=True -> notnull flag is 0.
        assert events["sensitivity_level"][3] == 0
        assert media["sensitivity_level"][3] == 0
        # No backfill/default: historical rows stay unclassified.
        assert (
            conn.exec_driver_sql(
                "SELECT sensitivity_level FROM events WHERE id = 'historical_event'"
            ).scalar_one_or_none()
            is None
        )
        assert (
            conn.exec_driver_sql(
                "SELECT sensitivity_level FROM media WHERE id = 'historical_media'"
            ).scalar_one_or_none()
            is None
        )

        module.downgrade()
        assert "sensitivity_level" not in _column_info(conn, "events")
        assert "sensitivity_level" not in _column_info(conn, "media")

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
