"""add nullable event and media sensitivity levels

Revision ID: e5b6c7d8f9a0
Revises: d4a1b2c3e4f5
Create Date: 2026-12-14 16:30:00.000000

S4.1 adds an explicit, nullable sensitivity classification to events and media.
``NULL`` means *unclassified* (never ``low``); existing rows are left untouched,
so there is no backfill and no fourth enum value.

Both columns reuse the pre-existing shared PostgreSQL enum
``sensitivity_level`` (already created by the baseline migration for
``memories`` and reused by S1 for ``relationships`` and S2 for ``facts``).
``create_type=False`` guarantees this migration never creates or drops that
shared type; it only adds or drops the columns that reference it. On SQLite the
same type renders as exactly ``VARCHAR(6)``, so the migration is reversible
there too.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e5b6c7d8f9a0"
down_revision: str | None = "d4a1b2c3e4f5"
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
        "events",
        sa.Column("sensitivity_level", sensitivity_level, nullable=True),
    )
    op.add_column(
        "media",
        sa.Column("sensitivity_level", sensitivity_level, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("media", "sensitivity_level")
    op.drop_column("events", "sensitivity_level")
