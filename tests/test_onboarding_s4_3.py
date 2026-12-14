"""S4.3: onboarding sensitivity, memory review decision, derived preview,
safe embedding policy and transactional instance binding.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.enums import MemoryStatus, OnboardingStatus, SensitivityLevel
from app.embeddings.deterministic import DeterministicEmbedder
from app.embeddings.openai_compatible import OpenAICompatibleEmbedder
from app.embeddings.provider import get_embedder
from app.models import (
    ConversationProfile,
    Fact,
    InstanceIdentity,
    Memory,
    OnboardingSession,
    Person,
    Relationship,
    Source,
)
from app.repositories.instance_identity import (
    InstanceAlreadyBoundError,
    InstanceIdentityRepository,
)
from app.repositories.memory import MemoryRepository
from app.services.instance_identity import InstanceIdentityService
from app.services.onboarding import (
    OnboardingConsentMismatchError,
    OnboardingConsentRequiredError,
    OnboardingInstanceIdentityConflictError,
    OnboardingService,
    onboarding_embedding_processing_authorized,
    onboarding_memory_embedding_eligible,
)

API = "/api/v1/admin"
ONBOARDING = f"{API}/onboarding"
UI = "/admin"


def _package() -> dict:
    return {
        "identity": {
            "first_name": "Elena",
            "preferred_name": "Elenita",
            "language": "es-ES",
        },
        "reviewer": {"name": "Javi", "relationship": "hijo"},
        "contributors": [{"name": "Javi", "relationship": "hijo"}],
        "sources": [
            {
                "key": "family",
                "source_type": "family_member",
                "description": "Javi, son",
            },
            {
                "key": "notebook",
                "source_type": "document",
                "description": "Family notebook",
            },
        ],
        "people": [
            {
                "key": "miguel",
                "first_name": "Miguel",
                "relationship_type": "spouse_of",
                "certainty": "probable",
                "sensitivity_level": "medium",
                "source_key": "family",
                "notes": "Elena's husband",
            }
        ],
        "sensitive_topics": [
            {
                "topic": "fallecimiento de Miguel",
                "handling": "Do not initiate; redirect gently.",
                "triggers": ["murió"],
            }
        ],
        "facts": [
            {
                "subject_key": "subject",
                "fact_type": "hobby",
                "value_text": "costura",
                "status": "verified",
                "sensitivity_level": "high",
                "source_key": "family",
                "notes": "Confirmed by the family",
            }
        ],
        "memories": [
            {
                "title": "Tardes de costura",
                "narrative": "Elena cosía con Miguel los domingos.",
                "sensitivity_level": "low",
                "memory_status": "consolidated",
                "source_key": "notebook",
                "people_keys": ["subject", "miguel"],
            },
            {
                "title": "Recuerdo pendiente",
                "narrative": "Un recuerdo aún sin revisar.",
                "sensitivity_level": "low",
                "memory_status": "candidate",
                "source_key": "notebook",
                "people_keys": ["subject"],
            },
        ],
        "preferences": {
            "positive_topics": ["costura", "familia"],
            "never_do": ["No hablar de política"],
            "conversational_style": "Pausado",
        },
    }


async def _draft_and_consent(client: AsyncClient, payload: dict) -> str:
    created = await client.post(ONBOARDING, json=payload)
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]
    consent = await client.post(
        f"{ONBOARDING}/{session_id}/consent",
        json={"confirmed_by": "Javi", "scope": "Activate profile"},
    )
    assert consent.status_code == 200, consent.text
    return session_id


async def _count(db: AsyncSession, model) -> int:
    db.expire_all()
    return int((await db.execute(select(func.count()).select_from(model))).scalar_one())


def _memory_package(*, status: str = "consolidated", sensitivity: str = "low") -> dict:
    package = _package()
    package["memories"] = [
        {
            "title": "Recuerdo",
            "narrative": "Narrativa de prueba.",
            "sensitivity_level": sensitivity,
            "memory_status": status,
            "source_key": "notebook",
            "people_keys": ["subject"],
        }
    ]
    return package


def _force_pgvector(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        MemoryRepository,
        "supports_vector_search",
        property(lambda self: True),
    )


def _capture_memory_embeddings(
    monkeypatch: pytest.MonkeyPatch,
) -> list[list[float] | None]:
    recorded: list[list[float] | None] = []
    original_create = MemoryRepository.create

    async def _capture_create(self, data, *, embedding=None, **kwargs):
        recorded.append(embedding)
        # SQLite cannot persist pgvector values; record the argument the
        # service passed while keeping the row writable for the test.
        return await original_create(self, data, embedding=None, **kwargs)

    monkeypatch.setattr(MemoryRepository, "create", _capture_create)
    return recorded


def _spy_deterministic_embed(
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    calls: list[str] = []
    original_embed = DeterministicEmbedder.embed

    async def _record(self, text: str) -> list[float]:
        calls.append(text)
        return await original_embed(self, text)

    monkeypatch.setattr(DeterministicEmbedder, "embed", _record)
    return calls


def _forbid_openai_compatible_embed(
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    calls: list[str] = []

    async def _record(self, text: str) -> list[float]:
        calls.append(text)
        raise AssertionError("unexpected OpenAI-compatible embedder call")

    monkeypatch.setattr(OpenAICompatibleEmbedder, "embed", _record)
    return calls


def test_draft_schema_defaults_and_validation() -> None:
    from app.schemas.onboarding import OnboardingDraft

    legacy = OnboardingDraft.model_validate(
        {
            "people": [{"key": "p", "first_name": "Miguel"}],
            "facts": [{"fact_type": "hobby", "source_key": "s"}],
            "memories": [{"narrative": "N", "source_key": "s"}],
        }
    )
    assert legacy.people[0].sensitivity_level is None
    assert legacy.facts[0].sensitivity_level is None
    assert legacy.memories[0].memory_status is MemoryStatus.candidate
    assert legacy.memories[0].sensitivity_level is SensitivityLevel.low

    with pytest.raises(ValidationError):
        OnboardingDraft.model_validate(
            {
                "facts": [
                    {"fact_type": "x", "source_key": "s", "sensitivity_level": "bad"}
                ]
            }
        )
    with pytest.raises(ValidationError):
        OnboardingDraft.model_validate(
            {
                "memories": [
                    {"narrative": "n", "source_key": "s", "memory_status": "bad"}
                ]
            }
        )


async def test_new_fields_change_fingerprint_and_require_reconsent(
    app_client: AsyncClient,
) -> None:
    session_id = await _draft_and_consent(app_client, _package())

    changed = _package()
    changed["facts"][0]["sensitivity_level"] = "medium"
    saved = await app_client.put(f"{ONBOARDING}/{session_id}/draft", json=changed)
    assert saved.status_code == 200
    assert saved.json()["consent_confirmed"] is False

    blocked = await app_client.post(f"{ONBOARDING}/{session_id}/activate")
    assert blocked.status_code == 409

    changed["memories"][0]["memory_status"] = "candidate"
    saved = await app_client.put(f"{ONBOARDING}/{session_id}/draft", json=changed)
    assert saved.status_code == 200
    assert saved.json()["payload"]["memories"][0]["memory_status"] == "candidate"

    consent = await app_client.post(
        f"{ONBOARDING}/{session_id}/consent",
        json={"confirmed_by": "Javi", "scope": "Reconfirm profile"},
    )
    assert consent.status_code == 200
    assert consent.json()["consent_confirmed"] is True


async def test_legacy_payload_reads_and_old_fingerprint_requires_reconsent(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    legacy = _package()
    for person in legacy["people"]:
        person.pop("sensitivity_level", None)
    for fact in legacy["facts"]:
        fact.pop("sensitivity_level", None)
    for memory in legacy["memories"]:
        memory.pop("memory_status", None)
        memory.pop("sensitivity_level", None)

    created = await app_client.post(ONBOARDING, json=legacy)
    assert created.status_code == 201
    session_id = uuid.UUID(created.json()["id"])

    row = await db_session.get(OnboardingSession, session_id)
    assert row is not None
    # Simulate a pre-S4.3 stored payload and its old canonical fingerprint.
    row.payload = legacy
    old_canonical = json.dumps(
        legacy, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    row.consent_confirmed = True
    row.consent_confirmed_by = "Javi"
    row.consent_scope = "Old scope"
    row.consent_payload_fingerprint = hashlib.sha256(
        old_canonical.encode("utf-8")
    ).hexdigest()
    await db_session.commit()

    read = await app_client.get(f"{ONBOARDING}/{session_id}")
    assert read.status_code == 200
    payload = read.json()["payload"]
    assert payload["people"][0]["sensitivity_level"] is None
    assert payload["facts"][0]["sensitivity_level"] is None
    assert payload["memories"][0]["memory_status"] == "candidate"
    assert payload["memories"][0]["sensitivity_level"] == "low"

    blocked = await app_client.post(f"{ONBOARDING}/{session_id}/activate")
    assert blocked.status_code == 409

    consent = await app_client.post(
        f"{ONBOARDING}/{session_id}/consent",
        json={"confirmed_by": "Javi", "scope": "Reconfirm legacy draft"},
    )
    assert consent.status_code == 200
    activated = await app_client.post(f"{ONBOARDING}/{session_id}/activate")
    assert activated.status_code == 200

    facts = (await db_session.execute(select(Fact))).scalars().all()
    relationships = (await db_session.execute(select(Relationship))).scalars().all()
    memories = (await db_session.execute(select(Memory))).scalars().all()
    assert all(fact.sensitivity_level is None for fact in facts)
    assert all(rel.sensitivity_level is None for rel in relationships)
    assert all(memory.memory_status is MemoryStatus.candidate for memory in memories)


async def test_preview_is_derived_complete_and_read_only(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    created = await app_client.post(ONBOARDING, json=_package())
    session_id = created.json()["id"]

    response = await app_client.get(f"{ONBOARDING}/{session_id}/preview")
    assert response.status_code == 200
    body = response.json()
    assert "score" not in body
    assert body["consent_matches"] is False
    assert body["ready"] is False
    assert body["blockers"]
    assert body["instance_identity_bound"] is False
    assert body["will_bind_instance_identity"] is True
    supports_vector_search = db_session.get_bind().dialect.name == "postgresql"
    assert body["counts"] == {
        "sources": 2,
        "relationships": 1,
        "facts": 1,
        "memories": 2,
        "embeddings": 1 if supports_vector_search else 0,
    }
    rel = body["relationships"][0]
    assert rel["status"] == "probable"
    assert rel["sensitivity_level"] == "medium"
    assert rel["source_key"] == "family"
    fact = body["facts"][0]
    assert fact["status"] == "verified"
    assert fact["sensitivity_level"] == "high"
    assert fact["source_key"] == "family"
    memories = body["memories"]
    assert memories[0]["memory_status"] == "consolidated"
    assert memories[0]["embedding_eligible"] is True
    assert memories[0]["embedding_will_be_created"] is supports_vector_search
    assert memories[1]["memory_status"] == "candidate"
    assert memories[1]["embedding_eligible"] is False
    assert memories[1]["embedding_will_be_created"] is False

    # A read-only preview must not materialize or bind anything.
    for model in (
        Source,
        Person,
        Relationship,
        Fact,
        Memory,
        ConversationProfile,
        InstanceIdentity,
    ):
        assert await _count(db_session, model) == 0
    stored = await db_session.get(OnboardingSession, uuid.UUID(session_id))
    assert stored is not None and stored.status.value == "draft"


async def test_preview_readiness_reflects_identity_binding_and_activation(
    app_client: AsyncClient,
) -> None:
    first_session = await _draft_and_consent(app_client, _package())
    assert (
        await app_client.post(f"{ONBOARDING}/{first_session}/activate")
    ).status_code == 200

    activated_preview = await app_client.get(f"{ONBOARDING}/{first_session}/preview")
    assert activated_preview.status_code == 200
    activated_body = activated_preview.json()
    assert activated_body["ready"] is False
    assert activated_body["instance_identity_bound"] is True
    assert activated_body["will_bind_instance_identity"] is False
    assert any("already activated" in item for item in activated_body["blockers"])
    assert any("instance identity" in item for item in activated_body["blockers"])

    second_session = await _draft_and_consent(app_client, _package())
    second_preview = await app_client.get(f"{ONBOARDING}/{second_session}/preview")
    assert second_preview.status_code == 200
    second_body = second_preview.json()
    assert second_body["consent_matches"] is True
    assert second_body["ready"] is False
    assert second_body["instance_identity_bound"] is True
    assert second_body["will_bind_instance_identity"] is False
    assert any("instance identity" in item for item in second_body["blockers"])

    page = await app_client.get(f"{UI}/onboarding/{second_session}")
    assert page.status_code == 200
    assert "Listo para activar: no" in page.text


async def test_preview_and_unauthorized_activation_do_not_call_deterministic_embedder(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _force_pgvector(monkeypatch)
    calls = _spy_deterministic_embed(monkeypatch)
    created = await app_client.post(ONBOARDING, json=_package())
    session_id = uuid.UUID(created.json()["id"])
    service = OnboardingService(db_session, embedder=DeterministicEmbedder())

    preview = await service.preview(session_id)
    assert preview.memories[0].embedding_eligible is True
    assert preview.memories[0].embedding_will_be_created is True
    assert calls == []

    with pytest.raises(OnboardingConsentRequiredError):
        await service.activate(session_id)
    assert calls == []

    await service.record_consent(
        session_id, confirmed_by="Javi", scope="Activate profile"
    )
    row = await db_session.get(OnboardingSession, session_id)
    assert row is not None
    changed = dict(row.payload)
    changed["memories"] = [
        {**changed["memories"][0], "narrative": "Cambiado sin nuevo consentimiento."},
        *changed["memories"][1:],
    ]
    row.payload = changed
    await db_session.commit()
    with pytest.raises(OnboardingConsentMismatchError):
        await service.activate(session_id)
    assert calls == []


async def test_activation_preserves_status_provenance_and_sensitivity(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    session_id = await _draft_and_consent(app_client, _package())
    response = await app_client.post(f"{ONBOARDING}/{session_id}/activate")
    assert response.status_code == 200, response.text
    body = response.json()

    relationships = (await db_session.execute(select(Relationship))).scalars().all()
    assert len(relationships) == 1
    rel = relationships[0]
    assert rel.status.value == "probable"
    assert rel.sensitivity_level is SensitivityLevel.medium
    assert rel.source_id is not None

    facts = (await db_session.execute(select(Fact))).scalars().all()
    assert len(facts) == 1
    fact = facts[0]
    assert fact.status.value == "verified"
    assert fact.sensitivity_level is SensitivityLevel.high
    assert fact.source_id is not None

    memories = (await db_session.execute(select(Memory))).scalars().all()
    by_title = {memory.title: memory for memory in memories}
    assert by_title["Tardes de costura"].memory_status is MemoryStatus.consolidated
    assert by_title["Tardes de costura"].sensitivity_level is SensitivityLevel.low
    assert by_title["Recuerdo pendiente"].memory_status is MemoryStatus.candidate
    assert all(memory.source_id is not None for memory in memories)
    supports_vector_search = db_session.get_bind().dialect.name == "postgresql"
    if supports_vector_search:
        assert by_title["Tardes de costura"].embedding is not None
    else:
        assert by_title["Tardes de costura"].embedding is None
    assert by_title["Recuerdo pendiente"].embedding is None

    identity = await InstanceIdentityService(db_session).resolve()
    assert identity.state.value == "ready"
    assert identity.identity is not None
    assert identity.identity.subject_person_id == uuid.UUID(body["subject_person_id"])


@pytest.mark.parametrize(
    ("status", "sensitivity", "expected"),
    [
        (MemoryStatus.consolidated, SensitivityLevel.low, True),
        (MemoryStatus.recurring, SensitivityLevel.low, True),
        (MemoryStatus.candidate, SensitivityLevel.low, False),
        (MemoryStatus.archived, SensitivityLevel.low, False),
        (MemoryStatus.consolidated, SensitivityLevel.medium, False),
        (MemoryStatus.consolidated, SensitivityLevel.high, False),
    ],
)
def test_embedding_policy(
    status: MemoryStatus, sensitivity: SensitivityLevel, expected: bool
) -> None:
    from app.schemas.onboarding import OnboardingMemory

    memory = OnboardingMemory(
        narrative="n",
        source_key="s",
        memory_status=status,
        sensitivity_level=sensitivity,
    )
    assert onboarding_memory_embedding_eligible(memory) is expected


def test_embedding_processing_authorization() -> None:
    class _DeterministicSubclass(DeterministicEmbedder):
        pass

    assert onboarding_embedding_processing_authorized(DeterministicEmbedder())
    assert not onboarding_embedding_processing_authorized(
        OpenAICompatibleEmbedder(base_url="http://localhost:11434/v1", model="local")
    )
    assert not onboarding_embedding_processing_authorized(
        OpenAICompatibleEmbedder(base_url="https://api.openai.com/v1", model="external")
    )
    assert not onboarding_embedding_processing_authorized(_DeterministicSubclass())
    assert not onboarding_embedding_processing_authorized(None)


def test_onboarding_embedder_helper_returns_none_and_keeps_global_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.deps import get_onboarding_embedder

    monkeypatch.setattr(settings, "embedder", "nonexistent")
    assert get_onboarding_embedder() is None
    with pytest.raises(ValueError, match="Unknown embedder 'nonexistent'"):
        get_embedder()


@pytest.mark.parametrize(
    "overrides",
    [
        {"embedder": "nonexistent"},
        {
            "embedder": "openai_compatible",
            "embedder_base_url": "",
            "embedder_model": "",
        },
    ],
    ids=["unknown-provider", "ambiguous-openai-compatible-config"],
)
async def test_http_invalid_provider_config_activation_succeeds_without_embedding(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, str],
) -> None:
    _force_pgvector(monkeypatch)
    recorded = _capture_memory_embeddings(monkeypatch)
    deterministic_calls = _spy_deterministic_embed(monkeypatch)
    openai_calls = _forbid_openai_compatible_embed(monkeypatch)
    for key, value in overrides.items():
        monkeypatch.setattr(settings, key, value)
    with pytest.raises(ValueError):
        get_embedder()

    session_id = await _draft_and_consent(
        app_client, _memory_package(status="consolidated", sensitivity="low")
    )
    preview = await app_client.get(f"{ONBOARDING}/{session_id}/preview")
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["memories"][0]["embedding_eligible"] is True
    assert preview_body["memories"][0]["embedding_will_be_created"] is False
    assert preview_body["counts"]["embeddings"] == 0

    activated = await app_client.post(f"{ONBOARDING}/{session_id}/activate")
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "activated"

    db_session.expire_all()
    memories = (await db_session.execute(select(Memory))).scalars().all()
    assert len(memories) == 1
    assert memories[0].embedding is None
    assert recorded == [None]
    assert deterministic_calls == []
    assert openai_calls == []


async def test_ui_invalid_provider_config_activation_succeeds_without_embedding(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _force_pgvector(monkeypatch)
    recorded = _capture_memory_embeddings(monkeypatch)
    deterministic_calls = _spy_deterministic_embed(monkeypatch)
    openai_calls = _forbid_openai_compatible_embed(monkeypatch)
    session_id = await _draft_and_consent(
        app_client, _memory_package(status="consolidated", sensitivity="low")
    )
    monkeypatch.setattr(settings, "embedder", "nonexistent")

    page = await app_client.get(f"{UI}/onboarding/{session_id}")
    assert page.status_code == 200
    assert "Vista previa derivada" in page.text
    assert "con embedding previsto" in page.text

    activated = await app_client.post(
        f"{UI}/onboarding/{session_id}/activate", follow_redirects=True
    )
    assert activated.status_code == 200
    assert "Perfil conversacional activado" in activated.text
    stored = (await app_client.get(f"{ONBOARDING}/{session_id}")).json()
    assert stored["status"] == "activated"

    db_session.expire_all()
    memories = (await db_session.execute(select(Memory))).scalars().all()
    assert len(memories) == 1
    assert memories[0].embedding is None
    assert recorded == [None]
    assert deterministic_calls == []
    assert openai_calls == []


async def test_preview_legacy_activated_session_reports_no_binding(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    created = await app_client.post(ONBOARDING, json=_package())
    assert created.status_code == 201
    session_id = uuid.UUID(created.json()["id"])
    row = await db_session.get(OnboardingSession, session_id)
    assert row is not None
    # Pre-S4.3 activated sessions never created an InstanceIdentity row.
    row.status = OnboardingStatus.activated
    row.activated_at = datetime.now(UTC)
    await db_session.commit()
    assert await _count(db_session, InstanceIdentity) == 0

    preview = await app_client.get(f"{ONBOARDING}/{session_id}/preview")
    assert preview.status_code == 200
    body = preview.json()
    assert body["status"] == "activated"
    assert body["instance_identity_bound"] is False
    assert body["will_bind_instance_identity"] is False
    assert body["ready"] is False
    assert any("already activated" in item for item in body["blockers"])

    page = await app_client.get(f"{UI}/onboarding/{session_id}")
    assert page.status_code == 200
    assert "sesión terminal: no se creará ninguna vinculación" in page.text
    assert "la activación creará la vinculación" not in page.text
    preview_page = await app_client.get(f"{UI}/onboarding/{session_id}/preview")
    assert preview_page.status_code == 200
    assert "sesión terminal: no se creará ninguna vinculación" in preview_page.text


async def test_deterministic_low_consolidated_embeds_through_preview_and_activation(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _force_pgvector(monkeypatch)
    recorded = _capture_memory_embeddings(monkeypatch)
    calls = _spy_deterministic_embed(monkeypatch)
    session_id = await _draft_and_consent(
        app_client, _memory_package(status="consolidated", sensitivity="low")
    )
    service = OnboardingService(db_session, embedder=DeterministicEmbedder())

    preview = await service.preview(uuid.UUID(session_id))
    assert preview.memories[0].embedding_eligible is True
    assert preview.memories[0].embedding_will_be_created is True
    assert preview.counts.embeddings == 1
    assert calls == []

    activated = await service.activate(uuid.UUID(session_id))
    assert activated.status.value == "activated"
    assert calls == ["Recuerdo Narrativa de prueba."]
    assert len(recorded) == 1
    assert recorded[0] is not None


@pytest.mark.parametrize(
    "base_url",
    [
        "http://localhost:11434/v1",
        "https://api.openai.com/v1",
    ],
)
async def test_openai_compatible_never_embeds_for_local_or_external_url(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    base_url: str,
) -> None:
    _force_pgvector(monkeypatch)
    recorded = _capture_memory_embeddings(monkeypatch)
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(
            200,
            json={"data": [{"embedding": [0.0] * 1536}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        embedder = OpenAICompatibleEmbedder(
            base_url=base_url, model="test-embed", client=client
        )
        session_id = await _draft_and_consent(
            app_client, _memory_package(status="consolidated", sensitivity="low")
        )
        service = OnboardingService(db_session, embedder=embedder)

        preview = await service.preview(uuid.UUID(session_id))
        assert preview.memories[0].embedding_eligible is True
        assert preview.memories[0].embedding_will_be_created is False
        assert preview.counts.embeddings == 0

        activated = await service.activate(uuid.UUID(session_id))
        assert activated.status.value == "activated"

    assert requests == []
    assert recorded
    assert all(item is None for item in recorded)


async def test_unknown_provider_never_embeds(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _force_pgvector(monkeypatch)
    recorded = _capture_memory_embeddings(monkeypatch)

    class _UnknownEmbedder:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def embed(self, text: str) -> list[float]:
            self.calls.append(text)
            return [0.0] * 1536

    embedder = _UnknownEmbedder()
    session_id = await _draft_and_consent(
        app_client, _memory_package(status="consolidated", sensitivity="low")
    )
    service = OnboardingService(db_session, embedder=embedder)

    preview = await service.preview(uuid.UUID(session_id))
    assert preview.memories[0].embedding_eligible is True
    assert preview.memories[0].embedding_will_be_created is False
    assert preview.counts.embeddings == 0

    activated = await service.activate(uuid.UUID(session_id))
    assert activated.status.value == "activated"
    assert embedder.calls == []
    assert recorded
    assert all(item is None for item in recorded)


async def test_ambiguous_provider_subclass_never_embeds(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _force_pgvector(monkeypatch)
    recorded = _capture_memory_embeddings(monkeypatch)

    class _AmbiguousEmbedder(DeterministicEmbedder):
        def __init__(self) -> None:
            super().__init__()
            self.calls: list[str] = []

        async def embed(self, text: str) -> list[float]:
            self.calls.append(text)
            return [0.0] * 1536

    embedder = _AmbiguousEmbedder()
    session_id = await _draft_and_consent(
        app_client, _memory_package(status="consolidated", sensitivity="low")
    )
    service = OnboardingService(db_session, embedder=embedder)

    preview = await service.preview(uuid.UUID(session_id))
    assert preview.memories[0].embedding_eligible is True
    assert preview.memories[0].embedding_will_be_created is False

    activated = await service.activate(uuid.UUID(session_id))
    assert activated.status.value == "activated"
    assert embedder.calls == []
    assert recorded
    assert all(item is None for item in recorded)


async def test_disabled_embedder_materializes_without_embedding(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _force_pgvector(monkeypatch)
    recorded = _capture_memory_embeddings(monkeypatch)
    session_id = await _draft_and_consent(
        app_client, _memory_package(status="consolidated", sensitivity="low")
    )
    service = OnboardingService(db_session, embedder=None)

    preview = await service.preview(uuid.UUID(session_id))
    assert preview.memories[0].embedding_eligible is True
    assert preview.memories[0].embedding_will_be_created is False
    assert preview.counts.embeddings == 0

    activated = await service.activate(uuid.UUID(session_id))
    assert activated.status.value == "activated"
    assert recorded
    assert all(item is None for item in recorded)


async def test_materialization_skips_embeddings_for_pending_and_restricted(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _force_pgvector(monkeypatch)
    recorded_embeddings = _capture_memory_embeddings(monkeypatch)
    calls = _spy_deterministic_embed(monkeypatch)

    package = _memory_package()
    package["memories"] = [
        {
            "title": "Revisado permitido",
            "narrative": "Revisado y de baja sensibilidad.",
            "sensitivity_level": "low",
            "memory_status": "consolidated",
            "source_key": "notebook",
            "people_keys": ["subject"],
        },
        {
            "title": "Pendiente",
            "narrative": "Aún pendiente de revisión.",
            "sensitivity_level": "low",
            "memory_status": "candidate",
            "source_key": "notebook",
            "people_keys": ["subject"],
        },
        {
            "title": "Archivado",
            "narrative": "Archivado y de baja sensibilidad.",
            "sensitivity_level": "low",
            "memory_status": "archived",
            "source_key": "notebook",
            "people_keys": ["subject"],
        },
        {
            "title": "Restringido",
            "narrative": "Revisado pero de alta sensibilidad.",
            "sensitivity_level": "high",
            "memory_status": "consolidated",
            "source_key": "notebook",
            "people_keys": ["subject"],
        },
        {
            "title": "Media sensibilidad",
            "narrative": "Revisado pero de sensibilidad media.",
            "sensitivity_level": "medium",
            "memory_status": "recurring",
            "source_key": "notebook",
            "people_keys": ["subject"],
        },
    ]
    session_id = await _draft_and_consent(app_client, package)
    service = OnboardingService(db_session, embedder=DeterministicEmbedder())
    activated = await service.activate(uuid.UUID(session_id))
    assert activated.status.value == "activated"
    assert calls == ["Revisado permitido Revisado y de baja sensibilidad."]
    assert recorded_embeddings.count(None) == len(recorded_embeddings) - 1
    assert sum(1 for item in recorded_embeddings if item is not None) == 1


async def test_activation_binds_unbound_identity_and_rejects_existing(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    session_id = await _draft_and_consent(app_client, _package())
    activated = await app_client.post(f"{ONBOARDING}/{session_id}/activate")
    assert activated.status_code == 200
    subject_id = uuid.UUID(activated.json()["subject_person_id"])
    identity = await InstanceIdentityRepository(db_session).get_identity()
    assert identity is not None
    assert identity.subject_person_id == subject_id
    assert identity.instance_id != uuid.UUID(int=0)
    existing_instance_id = identity.instance_id

    second = await _draft_and_consent(app_client, _package())
    blocked = await app_client.post(f"{ONBOARDING}/{second}/activate")
    assert blocked.status_code == 409

    db_session.expire_all()
    stored_identity = await InstanceIdentityRepository(db_session).get_identity()
    assert stored_identity is not None
    assert stored_identity.subject_person_id == subject_id
    assert stored_identity.instance_id == existing_instance_id

    stored_second = await db_session.get(OnboardingSession, uuid.UUID(second))
    assert stored_second is not None
    assert stored_second.status.value == "draft"
    assert stored_second.subject_person_id is None
    assert stored_second.profile_id is None

    # The second draft materialized nothing.
    assert await _count(db_session, Source) == 2
    assert await _count(db_session, Person) == 2
    assert await _count(db_session, Relationship) == 1
    assert await _count(db_session, Fact) == 1
    assert await _count(db_session, Memory) == 2
    assert await _count(db_session, ConversationProfile) == 1


async def test_activation_rolls_back_identity_and_rows_on_failure(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = await _draft_and_consent(app_client, _package())

    async def _boom(self, *args, **kwargs):
        raise RuntimeError("profile boom")

    monkeypatch.setattr(
        "app.services.onboarding.ConversationProfileRepository.create", _boom
    )
    service = OnboardingService(db_session)
    with pytest.raises(RuntimeError, match="profile boom"):
        await service.activate(uuid.UUID(session_id))

    for model in (
        Source,
        Person,
        Relationship,
        Fact,
        Memory,
        ConversationProfile,
        InstanceIdentity,
    ):
        assert await _count(db_session, model) == 0

    db_session.expire_all()
    row = await db_session.get(OnboardingSession, uuid.UUID(session_id))
    assert row is not None
    assert row.status.value == "draft"
    assert row.activated_at is None
    assert row.subject_person_id is None
    assert row.profile_id is None


async def test_activation_race_loser_rolls_back_and_reports_conflict(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = await _draft_and_consent(app_client, _package())

    async def _already_bound(self, subject_person_id, *, commit: bool = True):
        raise InstanceAlreadyBoundError("race lost")

    monkeypatch.setattr(
        "app.services.onboarding.InstanceIdentityRepository.create_once",
        _already_bound,
    )
    service = OnboardingService(db_session)
    with pytest.raises(OnboardingInstanceIdentityConflictError):
        await service.activate(uuid.UUID(session_id))

    for model in (
        Source,
        Person,
        Relationship,
        Fact,
        Memory,
        ConversationProfile,
        InstanceIdentity,
    ):
        assert await _count(db_session, model) == 0
    db_session.expire_all()
    row = await db_session.get(OnboardingSession, uuid.UUID(session_id))
    assert row is not None and row.status.value == "draft"


async def test_ui_forms_capture_sensitivity_and_memory_decision(
    app_client: AsyncClient,
) -> None:
    created = await app_client.post(f"{UI}/onboarding", follow_redirects=True)
    assert created.status_code == 200
    session_id = created.url.path.rsplit("/", 1)[-1]

    await app_client.post(
        f"{UI}/onboarding/{session_id}/identity",
        data={"first_name": "Elena", "reviewer_name": "Javi"},
    )
    await app_client.post(
        f"{UI}/onboarding/{session_id}/entries/sources",
        data={"key": "family", "source_type": "family_member"},
    )
    people = await app_client.post(
        f"{UI}/onboarding/{session_id}/entries/people",
        data={
            "key": "miguel",
            "first_name": "Miguel",
            "relationship_type": "spouse_of",
            "certainty": "probable",
            "sensitivity_level": "medium",
            "source_key": "family",
        },
        follow_redirects=True,
    )
    assert "Elemento añadido al borrador" in people.text
    facts = await app_client.post(
        f"{UI}/onboarding/{session_id}/entries/facts",
        data={
            "subject_key": "subject",
            "fact_type": "hobby",
            "value_text": "costura",
            "status": "verified",
            "sensitivity_level": "high",
            "source_key": "family",
        },
        follow_redirects=True,
    )
    assert "Elemento añadido al borrador" in facts.text
    memories = await app_client.post(
        f"{UI}/onboarding/{session_id}/entries/memories",
        data={
            "title": "Tardes",
            "narrative": "Elena cosía con Miguel.",
            "sensitivity_level": "low",
            "memory_status": "consolidated",
            "source_key": "family",
            "people_keys": ["subject", "miguel"],
        },
        follow_redirects=True,
    )
    assert "Elemento añadido al borrador" in memories.text

    stored = (await app_client.get(f"{ONBOARDING}/{session_id}")).json()["payload"]
    assert stored["people"][0]["sensitivity_level"] == "medium"
    assert stored["facts"][0]["sensitivity_level"] == "high"
    assert stored["memories"][0]["memory_status"] == "consolidated"

    # Unclassified relationships/facts are represented by an empty select.
    facts_blank = await app_client.post(
        f"{UI}/onboarding/{session_id}/entries/facts",
        data={
            "subject_key": "subject",
            "fact_type": "residence",
            "value_text": "Villamar",
            "status": "probable",
            "sensitivity_level": "",
            "source_key": "family",
        },
        follow_redirects=True,
    )
    assert "Elemento añadido al borrador" in facts_blank.text
    stored = (await app_client.get(f"{ONBOARDING}/{session_id}")).json()["payload"]
    assert stored["facts"][1]["sensitivity_level"] is None

    detail = await app_client.get(f"{UI}/onboarding/{session_id}")
    assert detail.status_code == 200
    assert "Vista previa derivada" in detail.text
    assert "Sin clasificar" in detail.text
    assert "consolidated" in detail.text
    preview_page = await app_client.get(f"{UI}/onboarding/{session_id}/preview")
    assert preview_page.status_code == 200
    assert "Vista previa derivada" in preview_page.text

    # Every POST form in the rendered onboarding page carries its CSRF token.
    forms = re.findall(
        r"<form\b[^>]*method=\"post\"[^>]*>.*?</form>", detail.text, re.DOTALL
    )
    assert forms
    for form in forms:
        assert 'name="csrf_token"' in form


async def test_ui_offers_reconsent_for_legacy_fingerprint_mismatch(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    legacy = _package()
    for person in legacy["people"]:
        person.pop("sensitivity_level", None)
    for fact in legacy["facts"]:
        fact.pop("sensitivity_level", None)
    for memory in legacy["memories"]:
        memory.pop("memory_status", None)
    created = await app_client.post(ONBOARDING, json=legacy)
    session_id = uuid.UUID(created.json()["id"])
    row = await db_session.get(OnboardingSession, session_id)
    assert row is not None
    row.consent_confirmed = True
    row.consent_confirmed_by = "Javi"
    row.consent_scope = "Old scope"
    row.consent_payload_fingerprint = "stale"
    await db_session.commit()

    page = await app_client.get(f"{UI}/onboarding/{session_id}")
    assert page.status_code == 200
    assert "El borrador cambió después del consentimiento" in page.text
    assert "Registrar consentimiento" in page.text
    assert "Registra de nuevo el consentimiento" in page.text
