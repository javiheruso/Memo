from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    ClaimContradictionDetectorDep,
    ClaimExtractorDep,
    ClaimGrouperDep,
    EmbedderDep,
    InterpreterDep,
    ResponderDep,
    get_db,
)
from app.api.instance_guard import (
    ChatInstanceNotReadyError,
    chat_cookie_instance_id,
    require_chat_instance,
)
from app.repositories.conversation import ConversationAccessDenied
from app.schemas.chat import (
    AmbiguityInfo,
    CandidateRef,
    ChatRequest,
    ChatResponse,
    GapRef,
    SourceRef,
)
from app.security import resolve_chat_session_id, set_chat_session_cookie
from app.services.conversation import ConversationService

router = APIRouter(tags=["chat"])

DbSession = Annotated[AsyncSession, Depends(get_db)]


@router.post("/chat", response_model=ChatResponse)
async def chat(
    request: Request,
    response: Response,
    db: DbSession,
    responder: ResponderDep,
    embedder: EmbedderDep,
    interpreter: InterpreterDep,
    claim_extractor: ClaimExtractorDep,
    claim_grouper: ClaimGrouperDep,
    claim_contradiction_detector: ClaimContradictionDetectorDep,
    payload: ChatRequest,
) -> ChatResponse:
    try:
        resolution = await require_chat_instance(db)
    except ChatInstanceNotReadyError as exc:
        raise HTTPException(
            status_code=503, detail="Conversation service unavailable"
        ) from exc
    instance_id = chat_cookie_instance_id(resolution)
    owner_session_id = resolve_chat_session_id(request, instance_id)
    try:
        result = await ConversationService(
            db,
            responder,
            embedder=embedder,
            claim_extractor=claim_extractor,
            claim_grouper=claim_grouper,
            claim_contradiction_detector=claim_contradiction_detector,
            interpreter=interpreter,
        ).handle_user_message(
            text=payload.message,
            conversation_id=payload.conversation_id,
            owner_session_id=str(owner_session_id),
        )
    except ConversationAccessDenied as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc

    set_chat_session_cookie(response, owner_session_id, instance_id)

    ambiguity = None
    if result.ambiguity is not None:
        ambiguity = AmbiguityInfo(
            term=result.ambiguity.term,
            candidates=[
                CandidateRef(id=candidate.id, display_name=candidate.display_name)
                for candidate in result.ambiguity.candidates
            ],
        )

    gap = None
    if result.gap is not None:
        gap = GapRef(
            id=result.gap.id,
            gap_type=result.gap.gap_type,
            canonical_reference=result.gap.canonical_reference,
            status=result.gap.status.value,
        )

    return ChatResponse(
        conversation_id=result.conversation_id,
        intent=result.intent,
        answer=result.answer,
        sources=[SourceRef(**source.__dict__) for source in result.sources],
        ambiguity=ambiguity,
        gap=gap,
    )
