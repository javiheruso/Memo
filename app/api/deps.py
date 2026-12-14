import logging
from typing import Annotated

from fastapi import Depends

from app.claims.base import ClaimExtractor
from app.claims.contradiction import ContradictionDetector
from app.claims.grouping import ClaimGrouper
from app.claims.provider import (
    get_claim_contradiction_detector,
    get_claim_extractor,
    get_claim_grouper,
)
from app.db.session import get_db
from app.embeddings.base import Embedder
from app.embeddings.provider import get_embedder
from app.llm.base import Responder
from app.llm.interpreter import Interpreter
from app.llm.provider import get_interpreter, get_responder
from app.voice.base import SpeechToText, TextToSpeech
from app.voice.provider import get_speech_to_text, get_text_to_speech

logger = logging.getLogger(__name__)

ResponderDep = Annotated[Responder, Depends(get_responder)]
InterpreterDep = Annotated[Interpreter | None, Depends(get_interpreter)]
EmbedderDep = Annotated[Embedder, Depends(get_embedder)]


def get_onboarding_embedder() -> Embedder | None:
    """Resolve the optional embedder for onboarding without failing it.

    Onboarding treats embeddings as best-effort. A provider configuration
    failure in the global embedder wiring (unknown provider, missing or
    ambiguous OpenAI-compatible settings, rejected factory) must never block
    preview or activation, so resolution errors become ``None`` and the
    service persists memories without embeddings. The global provider wiring
    and settings are intentionally left unchanged.
    """
    try:
        return get_embedder()
    except Exception as exc:  # noqa: BLE001 - degrade onboarding to no embeddings
        logger.warning(
            "Onboarding embedder unavailable; continuing without embeddings: %s",
            exc,
        )
        return None


OnboardingEmbedderDep = Annotated[Embedder | None, Depends(get_onboarding_embedder)]
ClaimExtractorDep = Annotated[ClaimExtractor, Depends(get_claim_extractor)]
ClaimGrouperDep = Annotated[ClaimGrouper, Depends(get_claim_grouper)]
ClaimContradictionDetectorDep = Annotated[
    ContradictionDetector, Depends(get_claim_contradiction_detector)
]
SttDep = Annotated[SpeechToText | None, Depends(get_speech_to_text)]
TtsDep = Annotated[TextToSpeech | None, Depends(get_text_to_speech)]

__all__ = [
    "ClaimContradictionDetectorDep",
    "ClaimExtractorDep",
    "ClaimGrouperDep",
    "EmbedderDep",
    "InterpreterDep",
    "OnboardingEmbedderDep",
    "ResponderDep",
    "SttDep",
    "TtsDep",
    "get_db",
    "get_onboarding_embedder",
]
