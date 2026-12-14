"""add singleton instance identity

Revision ID: d4a1b2c3e4f5
Revises: c3f8a1d2e5b6
Create Date: 2026-12-14 12:30:00.000000

S3.1 adds the database-local instance identity singleton: a fixed primary key
constrained to 1, a unique persistent instance id, a non-null subject person
foreign key and a creation timestamp. Existing data is untouched: there is no
backfill and no explicit index, and the migration is reversible on SQLite and
PostgreSQL.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4a1b2c3e4f5"
down_revision: str | None = "c3f8a1d2e5b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "instance_identity",
        sa.Column(
            "singleton_key",
            sa.Integer(),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("subject_person_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "singleton_key = 1",
            name=op.f("ck_instance_identity_singleton_key_is_one"),
        ),
        sa.ForeignKeyConstraint(
            ["subject_person_id"],
            ["persons.id"],
            name=op.f("fk_instance_identity_subject_person_id_persons"),
        ),
        sa.PrimaryKeyConstraint("singleton_key", name=op.f("pk_instance_identity")),
        sa.UniqueConstraint(
            "instance_id", name=op.f("uq_instance_identity_instance_id")
        ),
    )


def downgrade() -> None:
    op.drop_table("instance_identity")
