"""S3.1 migration test: reversible singleton instance identity table.

Runs only against an isolated temporary SQLite database and offline SQL
rendering. No real database, PostgreSQL server or ``MEMO_TEST_DATABASE_URL``
is used.
"""

from __future__ import annotations

import importlib.util
import io
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "d4a1b2c3e4f5_add_instance_identity.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("s3_1_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _render_offline_sql(module, direction: str, dialect_name: str) -> str:
    buffer = io.StringIO()
    context = MigrationContext.configure(
        dialect_name=dialect_name,
        opts={"as_sql": True, "output_buffer": buffer},
    )
    module.op = Operations(context)
    getattr(module, direction)()
    return buffer.getvalue()


def _table_exists(conn, name: str) -> bool:
    row = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).first()
    return row is not None


def _columns(conn) -> dict[str, tuple]:
    rows = conn.exec_driver_sql("PRAGMA table_info(instance_identity)").fetchall()
    return {row[1]: row for row in rows}


def test_migration_is_linear_after_s2() -> None:
    module = _load_migration()
    assert module.revision == "d4a1b2c3e4f5"
    assert module.down_revision == "c3f8a1d2e5b6"


def test_upgrade_and_downgrade_offline_sql_postgresql() -> None:
    module = _load_migration()
    upgrade_sql = _render_offline_sql(module, "upgrade", "postgresql")
    upgrade = upgrade_sql.upper()

    assert "CREATE TABLE INSTANCE_IDENTITY" in upgrade
    assert "SINGLETON_KEY INTEGER NOT NULL" in upgrade
    assert "CHECK (SINGLETON_KEY = 1)" in upgrade
    assert "PRIMARY KEY (SINGLETON_KEY)" in upgrade
    assert "UNIQUE (INSTANCE_ID)" in upgrade
    assert "FOREIGN KEY(SUBJECT_PERSON_ID) REFERENCES PERSONS (ID)" in upgrade
    assert "CREATE INDEX" not in upgrade
    assert "SERIAL" not in upgrade

    downgrade_sql = _render_offline_sql(module, "downgrade", "postgresql")
    assert "DROP TABLE INSTANCE_IDENTITY" in downgrade_sql.upper()


def test_upgrade_and_downgrade_offline_sql_sqlite() -> None:
    module = _load_migration()
    upgrade_sql = _render_offline_sql(module, "upgrade", "sqlite")
    upgrade = upgrade_sql.upper()

    assert "CREATE TABLE INSTANCE_IDENTITY" in upgrade
    assert "CHECK (SINGLETON_KEY = 1)" in upgrade
    assert "PRIMARY KEY (SINGLETON_KEY)" in upgrade
    assert "UNIQUE (INSTANCE_ID)" in upgrade
    assert "REFERENCES PERSONS" in upgrade
    assert "CURRENT_TIMESTAMP" in upgrade
    assert "CREATE INDEX" not in upgrade

    downgrade_sql = _render_offline_sql(module, "downgrade", "sqlite")
    assert "DROP TABLE INSTANCE_IDENTITY" in downgrade_sql.upper()


def test_migration_upgrade_and_downgrade_on_isolated_sqlite(
    tmp_path: Path,
) -> None:
    engine = sa.create_engine(f"sqlite:///{tmp_path / 's3_1_migration.db'}")
    module = _load_migration()
    person_id = uuid.uuid4().hex
    instance_id = uuid.uuid4().hex

    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys = ON")
        conn.exec_driver_sql("CREATE TABLE persons (id CHAR(32) PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO persons (id) VALUES (?)", (person_id,))
        operations = Operations(MigrationContext.configure(conn))
        module.op = operations

        assert not _table_exists(conn, "instance_identity")
        module.upgrade()
        assert _table_exists(conn, "instance_identity")

        columns = _columns(conn)
        assert set(columns) == {
            "singleton_key",
            "instance_id",
            "subject_person_id",
            "created_at",
        }
        assert columns["singleton_key"][3] == 1
        assert columns["singleton_key"][5] == 1
        assert columns["instance_id"][3] == 1
        assert columns["subject_person_id"][3] == 1
        assert columns["created_at"][3] == 1
        assert columns["created_at"][4] == "CURRENT_TIMESTAMP"

        foreign_keys = conn.exec_driver_sql(
            "PRAGMA foreign_key_list(instance_identity)"
        ).fetchall()
        assert any(
            row[2] == "persons" and row[3] == "subject_person_id"
            for row in foreign_keys
        )

        ddl = conn.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE name = 'instance_identity'"
        ).scalar_one()
        assert "CHECK (singleton_key = 1)" in ddl
        assert "UNIQUE (instance_id)" in ddl

        conn.exec_driver_sql(
            "INSERT INTO instance_identity "
            "(singleton_key, instance_id, subject_person_id) "
            "VALUES (1, ?, ?)",
            (instance_id, person_id),
        )
        created_at = conn.exec_driver_sql(
            "SELECT created_at FROM instance_identity WHERE singleton_key = 1"
        ).scalar_one()
        assert created_at is not None

        with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
            conn.exec_driver_sql(
                "INSERT INTO instance_identity "
                "(singleton_key, instance_id, subject_person_id) "
                "VALUES (2, ?, ?)",
                (uuid.uuid4().hex, person_id),
            )

        with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
            conn.exec_driver_sql(
                "INSERT INTO instance_identity "
                "(singleton_key, instance_id, subject_person_id) "
                "VALUES (1, ?, ?)",
                (uuid.uuid4().hex, person_id),
            )

        with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
            conn.exec_driver_sql(
                "INSERT INTO instance_identity "
                "(singleton_key, instance_id, subject_person_id) "
                "VALUES (1, ?, ?)",
                (uuid.uuid4().hex, uuid.uuid4().hex),
            )

        module.downgrade()
        assert not _table_exists(conn, "instance_identity")

    engine.dispose()
