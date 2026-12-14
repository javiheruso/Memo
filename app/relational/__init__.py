"""B1 reusable relational-access primitives.

Read-only, single-hop access to typed relationships, memory/event participants
and relational facts. This package is intentionally isolated from the
conversational pipeline: it does not route intents, build context or generate
responses. See ``docs/relational-access-contract.md`` for the data and
trust/sensitivity contract.
"""

from app.relational.connections import (
    Connection,
    ConnectionDirection,
    ConnectionKind,
    ConnectionStateKind,
    dedupe_connections,
    group_connections_by_origin,
)
from app.relational.reader import (
    DEFAULT_RELATIONAL_FACT_TYPES,
    RelationalReader,
)
from app.relational.sensitivity import SensitivityProfile, combine_sensitivity

__all__ = [
    "DEFAULT_RELATIONAL_FACT_TYPES",
    "Connection",
    "ConnectionDirection",
    "ConnectionKind",
    "ConnectionStateKind",
    "RelationalReader",
    "SensitivityProfile",
    "combine_sensitivity",
    "dedupe_connections",
    "group_connections_by_origin",
]
