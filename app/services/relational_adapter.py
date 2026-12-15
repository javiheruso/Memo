"""Post-B2 adapter for bounded conversational relational results (B3.1).

The B2 retriever returns typed, authorized connections. This module adds the
small amount of product-specific post-processing that must happen *after* B2
and *before* an ``AnswerContext`` is built:

- for memory participant activity, only memory-participant evidence is
  accepted (never events);
- the query activity is normalized lexically and matched against each
  authorized backing memory's title and narrative;
- the anchor person is excluded, duplicate targets are merged while preserving
  all backing evidence, and a participant whose B2 role is ``None`` (or outside
  the productive role allowlist) is never admitted;
- every backing ORM memory and its provenance are reloaded and re-admitted with
  the same fresh :class:`EvidenceAdmission`, so a revoked row between reads can
  never enter an answer.

A truncated, indeterminate, blocked/ambiguous or otherwise inconclusive report
abstains instead of returning partial or generic data.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Memory
from app.relational.connections import ConnectionKind
from app.relational.retriever import (
    RetrievalOperation,
    RetrievalReport,
    TargetResolution,
)
from app.repositories.memory import MemoryRepository
from app.services.admission import EvidenceAdmission

_TOKEN = re.compile(r"[a-z0-9]+")

_ACTIVITY_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "al",
        "algo",
        "con",
        "cuando",
        "de",
        "del",
        "donde",
        "el",
        "ella",
        "ellos",
        "en",
        "era",
        "es",
        "esa",
        "ese",
        "eso",
        "fue",
        "iba",
        "ibamos",
        "iban",
        "ir",
        "la",
        "las",
        "lo",
        "los",
        "mas",
        "mi",
        "mis",
        "no",
        "que",
        "se",
        "sin",
        "sobre",
        "son",
        "su",
        "sus",
        "te",
        "tu",
        "tus",
        "un",
        "una",
        "unas",
        "unos",
        "y",
        "ya",
        "compartia",
        "compartir",
        "estaba",
        "estuvo",
        "hacia",
        "hizo",
        "hacian",
        "pasaba",
        "salio",
        "salia",
        "salir",
        "soliamos",
        "solia",
    }
)

# Short Spanish morphology normalization used only for conservative lexical
# relevance between the question activity and the backing memory text.
_SUFFIXES: tuple[str, ...] = (
    "aciones",
    "iciones",
    "ando",
    "iendo",
    "aban",
    "arian",
    "ieron",
    "aron",
    "aban",
    "aban",
    "ado",
    "ada",
    "ados",
    "adas",
    "ido",
    "ida",
    "idos",
    "idas",
    "ar",
    "er",
    "ir",
    "es",
    "as",
    "os",
    "ia",
    "ian",
    "aba",
    "a",
    "o",
    "e",
)


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _stem(token: str) -> str:
    if len(token) <= 3:
        return token
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)]
            break
    if len(token) >= 4 and token.endswith("s"):
        token = token[:-1]
    return token


def activity_tokens(text: str | None) -> frozenset[str]:
    """Fold, tokenize and stem the content words of an activity phrase."""
    if not text:
        return frozenset()
    tokens: set[str] = set()
    for token in _TOKEN.findall(_fold(text)):
        if len(token) < 2 or token in _ACTIVITY_STOPWORDS:
            continue
        stem = _stem(token)
        if len(stem) >= 2 and stem not in _ACTIVITY_STOPWORDS:
            tokens.add(stem)
    return frozenset(tokens)


def activity_matches_memory(activity: str | None, memory: Memory) -> bool:
    """True when every normalized query activity token appears in the memory.

    Both the title and narrative are searched. The match is lexical and
    conservative: an empty activity never matches, and every content token of
    the activity must be present so an unrelated memory cannot satisfy the
    query because of a single generic word.
    """
    query = activity_tokens(activity)
    if not query:
        return False
    memory_text = " ".join(
        part for part in (memory.title or "", memory.narrative or "") if part
    )
    haystack = activity_tokens(memory_text)
    return query <= haystack


@dataclass(frozen=True, slots=True)
class AdmittedParticipant:
    """One authorized non-anchor participant with its relevant memories."""

    target_person_id: uuid.UUID
    memories: tuple[Memory, ...]


async def adapt_memory_participants(
    session: AsyncSession,
    admission: EvidenceAdmission,
    report: RetrievalReport,
    *,
    anchor_person_id: uuid.UUID,
    activity: str | None,
) -> tuple[AdmittedParticipant, ...]:
    """Adapt a B2 participants report into relevant, re-admitted memory matches.

    Returns an empty tuple to abstain when the report is not a participants
    report, is truncated/indeterminate/ambiguous/blocked, contains no relevant
    memory, or every backing row fails re-admission.
    """
    if not isinstance(report, RetrievalReport):
        return ()
    if report.operation is not RetrievalOperation.participants:
        return ()
    if report.truncated:
        return ()
    if report.ambiguity.ambiguous:
        return ()
    if report.target_resolution in (
        TargetResolution.blocked,
        TargetResolution.ambiguous,
        TargetResolution.indeterminate,
    ):
        return ()
    if not report.evidence_authorized:
        return ()

    memory_repo = MemoryRepository(session)
    ordered_targets: list[uuid.UUID] = []
    memories_by_target: dict[uuid.UUID, dict[uuid.UUID, Memory]] = {}
    cache: dict[uuid.UUID, Memory | None] = {}
    relevant_cache: dict[tuple[uuid.UUID, str], bool] = {}
    activity_key = activity or ""

    for result in report.evidence_authorized:
        if result.truncated:
            return ()
        if result.target_resolution is TargetResolution.indeterminate:
            return ()
        if result.target_resolution is not TargetResolution.resolved:
            continue
        target_id = result.target_person_id
        if target_id == anchor_person_id:
            continue
        if not admission.person_authorized(target_id):
            continue

        for evidence in result.evidence:
            if evidence.kind is not ConnectionKind.memory_participant:
                continue
            # B2 role-explicit hops never authorize NULL; keep the same
            # fail-closed rule in the adapter even if a caller passes another
            # report.
            if (
                evidence.role is None
                or evidence.role not in admission.scope.allowed_roles
            ):
                continue
            memory_id = evidence.backing_record_id
            if memory_id not in cache:
                cache[memory_id] = await memory_repo.get(memory_id)
            memory = cache[memory_id]
            if memory is None or memory.id != memory_id:
                continue
            if not admission.admit_memory(memory):
                continue
            source = getattr(memory, "source", None)
            if (
                memory.source_id is None
                or source is None
                or getattr(source, "id", None) != memory.source_id
                or not admission.admit_source_record(source)
            ):
                continue
            participants = {
                participant.person_id: participant
                for participant in (getattr(memory, "people", ()) or ())
            }
            if anchor_person_id not in participants or target_id not in participants:
                continue
            target_participant = participants[target_id]
            role = getattr(target_participant, "role", None)
            if role is None or role not in admission.scope.allowed_roles:
                continue
            relevance_key = (memory_id, activity_key)
            if relevance_key not in relevant_cache:
                relevant_cache[relevance_key] = activity_matches_memory(
                    activity, memory
                )
            if not relevant_cache[relevance_key]:
                continue
            if target_id not in memories_by_target:
                ordered_targets.append(target_id)
                memories_by_target[target_id] = {}
            memories_by_target[target_id][memory_id] = memory

    return tuple(
        AdmittedParticipant(
            target_person_id=target_id,
            memories=tuple(memories_by_target[target_id].values()),
        )
        for target_id in ordered_targets
        if memories_by_target[target_id]
    )


__all__ = [
    "AdmittedParticipant",
    "activity_matches_memory",
    "activity_tokens",
    "adapt_memory_participants",
]
