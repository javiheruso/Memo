"""Additive immutable metadata values for AnswerContext evidence items (R3.2).

The values in this module are pure and contain no database, service or provider
access. They describe where an already-authorized context item came from and
how it was retrieved so a later contract builder can reconstruct original-record
ownership without inferring it from ``AnswerContext.person``.
"""

from __future__ import annotations

from enum import StrEnum


class RetrievalOrigin(StrEnum):
    """Producer path that created an ``AnswerContext`` evidence item.

    ``continuation`` covers verified accepted-offer continuations and the
    narrow follow-up paths that rebuild context from previously cited stored
    sources. These are producer labels only; they are never trust or relevance
    authority by themselves.
    """

    structured = "structured"
    semantic = "semantic"
    relational = "relational"
    continuation = "continuation"


__all__ = ["RetrievalOrigin"]
