"""add nullable relationship sensitivity level

Revision ID: b7e1f2a3c4d5
Revises: a4d8f2c6b9e1
Create Date: 2026-12-13 21:10:00.000000

S1 adds an explicit, nullable sensitivity classification to personal
relationships. ``NULL`` means *unclassified* (never ``low``); existing rows are
left untouched, so there is no backfill and no fourth enum value.

The column reuses the pre-existing shared PostgreSQL enum ``sensitivity_level``
(already created by the baseline migration for ``memories``). ``create_type=False``
guarantees this migration never creates or drops that shared type; it only adds
or drops the column that references it. On SQLite the same type renders as
exactly ``VARCHAR(6)``, so the migration is reversible there too.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b7e1f2a3c4d5"
down_revision: str | None = "a4d8f2c6b9e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Reuse the existing enum. ``create_type=False`` is the critical part: Alembic
# must not emit CREATE TYPE / DROP TYPE for ``sensitivity_level``.
sensitivity_level = postgresql.ENUM(
    "low",
    "medium",
    "high",
    name="sensitivity_level",
    create_type=False,
)


def upgrade() -> None:
    op.add_column(
        "relationships",
        sa.Column("sensitivity_level", sensitivity_level, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("relationships", "sensitivity_level")
