"""R3.2a minimal deterministic media metadata request parser tests.

Pure, non-DB and independent from ``app.core.config``: no database, service,
``.env``, model or provider is accessed. Run with ``--noconftest``.
"""

from __future__ import annotations

import pytest

from app.domain.enums import Intent, MediaType
from app.retrieval.intent_router import IntentRouter, parse_media_request
from app.retrieval.query_descriptor import (
    MediaRequestStatus,
    MediaScope,
    MediaScopeKind,
)


@pytest.mark.parametrize(
    ("text", "expected_types"),
    [
        ("¿Qué fotos tienes de María?", (MediaType.photo,)),
        ("¿Tienes fotos de María?", (MediaType.photo,)),
        ("Háblame de las fotos de María", (MediaType.photo,)),
        ("Cuéntame sobre los vídeos de Antonio", (MediaType.video,)),
        ("¿Qué documentos tienes de Elena?", (MediaType.document,)),
        ("Quiero ver los audios de Paco", (MediaType.audio,)),
        (
            "¿Qué fotos y vídeos tienes de María?",
            (MediaType.photo, MediaType.video),
        ),
    ],
)
def test_valid_explicit_media_metadata_requests(
    text: str, expected_types: tuple[MediaType, ...]
) -> None:
    result = IntentRouter().parse_media_request(text)
    assert result.status is MediaRequestStatus.valid
    assert result.media_types == expected_types
    assert result.scope == MediaScope.explicit_metadata(expected_types)
    assert result.scope is not None
    assert result.scope.kind is MediaScopeKind.explicit_metadata
    assert result.scope.primary_only is False
    assert parse_media_request(text) == result


@pytest.mark.parametrize(
    "text",
    [
        "¿Qué imágenes tienes de María?",
        "¿Tienes archivos de María?",
        "¿Qué multimedia tienes?",
        "Háblame de los medios de Elena",
    ],
)
def test_ambiguous_media_vocabulary_is_not_a_valid_request(text: str) -> None:
    result = IntentRouter().parse_media_request(text)
    assert result.status is MediaRequestStatus.ambiguous
    assert result.scope is None


@pytest.mark.parametrize(
    "text",
    [
        "No quiero ver las fotos de María",
        "No me enseñes fotos de Antonio",
        "Nunca hables de los vídeos de María",
        "Sin fotos de Elena, por favor",
    ],
)
def test_negated_media_requests_are_closed_out(text: str) -> None:
    result = IntentRouter().parse_media_request(text)
    assert result.status is MediaRequestStatus.negated
    assert result.scope is None


@pytest.mark.parametrize(
    "text",
    [
        "Ayer vi unas fotos de María",
        "Me gustan las fotos",
        "¿Quién sale en la foto de María?",
        "¿Sabes que tengo fotos de María?",
        "María tiene muchas fotos",
        "En la foto sale Carmen",
    ],
)
def test_incidental_photo_mentions_are_not_requests(text: str) -> None:
    result = IntentRouter().parse_media_request(text)
    assert result.status is MediaRequestStatus.incidental
    assert result.scope is None


def test_no_media_vocabulary_is_none() -> None:
    result = IntentRouter().parse_media_request("Háblame de Elena")
    assert result.status is MediaRequestStatus.none
    assert result.media_types == ()
    assert result.scope is None


def test_router_attaches_media_scope_without_changing_effective_intent() -> None:
    router = IntentRouter()
    valid = router.route("¿Qué fotos tienes de María?")
    assert valid.intent is Intent.general_chat
    assert valid.request_class is not None
    assert valid.request_class.value == "media_metadata"
    assert valid.media_scope == MediaScope.explicit_metadata((MediaType.photo,))
    # No new intent architecture: every existing Intent value is unchanged.
    assert {item.value for item in Intent} == {
        "general_chat",
        "person_query",
        "fact_query",
        "event_query",
        "orientation_query",
        "memory_query",
        "unknown",
    }

    negated = router.route("No quiero ver las fotos de María")
    assert negated.intent is Intent.general_chat
    assert negated.media_scope is None
    incidental = router.route("Ayer vi unas fotos de María")
    assert incidental.intent is Intent.general_chat
    assert incidental.media_scope is None


def test_media_scope_closed_validation() -> None:
    with pytest.raises(ValueError):
        MediaScope.explicit_metadata(())
    with pytest.raises(ValueError):
        MediaScope(
            kind=MediaScopeKind.overview_primary_photo,
            media_types=(MediaType.video,),
            primary_only=True,
        )
    overview = MediaScope.overview_primary_photo()
    assert overview.media_types == (MediaType.photo,)
    assert overview.primary_only is True
