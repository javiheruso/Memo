"""add nullable fact sensitivity level

Revision ID: c3f8a1d2e5b6
Revises: b7e1f2a3c4d5
Create Date: 2026-12-13 22:10:00.000000

S2 adds an explicit, nullable sensitivity classification to facts. ``NULL``
means *unclassified* (never ``low``); existing rows are left untouched, so there
is no backfill and no fourth enum value.

The column reuses the pre-existing shared PostgreSQL enum ``sensitivity_level``
(already created by the baseline migration for ``memories`` and reused by S1 for
``relationships``). ``create_type=False`` guarantees this migration never creates
or drops that shared type; it only adds or drops the column that references it.
On SQLite the same type renders as exactly ``VARCHAR(6)``, so the migration is
reversible there too.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3f8a1d2e5b6"
down_revision: str | None = "b7e1f2a3c4d5"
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
        "facts",
        sa.Column("sensitivity_level", sensitivity_level, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("facts", "sensitivity_level")
