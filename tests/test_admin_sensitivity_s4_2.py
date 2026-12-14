"""S4.2 tests: authenticated admin sensitivity classification and memory review.

Covers the real admin JSON routes and server-rendered UI:

- individual PATCH classification for relationship/fact/event/media, explicit
  NULL revoke and omitted/invalid/extra validation;
- pending listing restricted to nullable entities, deterministic pagination and
  counters;
- batch evaluation as a strict read-only preview with no writes;
- memory candidate review status primitive preserving sensitivity;
- admin authentication, UI forms/flash/dashboard/pagination and isolation from
  chat writes.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.enums import MemoryStatus, SensitivityLevel
from app.models import (
    Claim,
    ClaimGroup,
    Conversation,
    Event,
    Fact,
    Media,
    Memory,
    Message,
    Relationship,
)
from app.repositories.memory import MemoryRepository
from app.schemas.memory import MemoryStatusUpdate

API = "/api/v1/admin"
UI = "/admin"
PASSWORD = "s4-2-admin-password"


async def _source(app_client: AsyncClient) -> dict:
    response = await app_client.post(
        f"{API}/sources", json={"source_type": "family_member"}
    )
    assert response.status_code == 201
    return response.json()


async def _person(app_client: AsyncClient, name: str) -> dict:
    response = await app_client.post(f"{API}/persons", json={"first_name": name})
    assert response.status_code == 201
    return response.json()


async def _relationship(app_client: AsyncClient, *, sensitivity=None) -> dict:
    first = await _person(app_client, "S42 One")
    second = await _person(app_client, "S42 Two")
    source = await _source(app_client)
    payload = {
        "person_a_id": first["id"],
        "person_b_id": second["id"],
        "relationship_type": "spouse_of",
        "status": "probable",
        "source_id": source["id"],
        "valid_from": "1960-05-01",
    }
    if sensitivity is not None:
        payload["sensitivity_level"] = sensitivity
    response = await app_client.post(f"{API}/relationships", json=payload)
    assert response.status_code == 201
    return response.json()


async def _fact(
    app_client: AsyncClient, *, sensitivity=None, value_text: str = "Villamar"
) -> dict:
    person = await _person(app_client, "S42 Fact")
    source = await _source(app_client)
    payload = {
        "subject_person_id": person["id"],
        "fact_type": "residence",
        "value_text": value_text,
        "status": "pending",
        "source_id": source["id"],
        "notes": "original note",
    }
    if sensitivity is not None:
        payload["sensitivity_level"] = sensitivity
    response = await app_client.post(f"{API}/facts", json=payload)
    assert response.status_code == 201
    return response.json()


async def _event(app_client: AsyncClient, *, sensitivity=None) -> dict:
    payload = {
        "title": "S42 Event",
        "description": "event description",
        "start_at": "2030-01-01T10:00:00Z",
        "status": "planned",
    }
    if sensitivity is not None:
        payload["sensitivity_level"] = sensitivity
    response = await app_client.post(f"{API}/events", json=payload)
    assert response.status_code == 201
    return response.json()


async def _media(app_client: AsyncClient, *, sensitivity=None) -> dict:
    payload = {
        "media_type": "photo",
        "storage_path": "albums/s42.jpg",
        "title": "S42 Media",
        "description": "caption",
    }
    if sensitivity is not None:
        payload["sensitivity_level"] = sensitivity
    response = await app_client.post(f"{API}/media", json=payload)
    assert response.status_code == 201
    return response.json()


async def _memory(
    app_client: AsyncClient,
    *,
    sensitivity: str = "low",
    status: str = "candidate",
    narrative: str = "S42 memory narrative",
) -> dict:
    source = await _source(app_client)
    response = await app_client.post(
        f"{API}/memories",
        json={
            "title": "S42 Memory",
            "narrative": narrative,
            "memory_status": status,
            "sensitivity_level": sensitivity,
            "source_id": source["id"],
        },
    )
    assert response.status_code == 201
    return response.json()


async def _count(db: AsyncSession, model) -> int:
    db.expire_all()
    return int((await db.execute(select(func.count()).select_from(model))).scalar_one())


@pytest.fixture
def protected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "admin_password", PASSWORD)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


async def test_api_sensitivity_routes_require_admin_bearer(
    app_client: AsyncClient, protected
) -> None:
    entity_id = uuid.uuid4()
    calls = [
        (
            "patch",
            f"{API}/relationships/{entity_id}/sensitivity",
            {"sensitivity_level": "low"},
        ),
        (
            "patch",
            f"{API}/facts/{entity_id}/sensitivity",
            {"sensitivity_level": "low"},
        ),
        (
            "patch",
            f"{API}/events/{entity_id}/sensitivity",
            {"sensitivity_level": "low"},
        ),
        (
            "patch",
            f"{API}/media/{entity_id}/sensitivity",
            {"sensitivity_level": "low"},
        ),
        (
            "patch",
            f"{API}/memories/{entity_id}/status",
            {"status": "consolidated"},
        ),
        ("get", f"{API}/sensitivity/pending", None),
        (
            "post",
            f"{API}/sensitivity/evaluate",
            {"kind": "fact", "ids": [str(entity_id)], "sensitivity_level": "low"},
        ),
    ]
    for method, url, payload in calls:
        kwargs = {"json": payload} if payload is not None else {}
        response = await getattr(app_client, method)(url, **kwargs)
        assert response.status_code == 401, (method, url)

    token = {"Authorization": f"Bearer {PASSWORD}"}
    pending = await app_client.get(f"{API}/sensitivity/pending", headers=token)
    assert pending.status_code == 200


async def test_ui_sensitivity_requires_login_and_forms_redirect(
    app_client: AsyncClient, protected
) -> None:
    page = await app_client.get(f"{UI}/sensitivity")
    assert page.status_code == 303
    assert page.headers["location"] == "/admin/login"

    form_post = await app_client.post(
        f"{UI}/facts/{uuid.uuid4()}/sensitivity",
        data={"sensitivity_level": "low"},
    )
    assert form_post.status_code == 303
    assert form_post.headers["location"] == "/admin/login"

    evaluate = await app_client.post(
        f"{UI}/sensitivity/evaluate",
        data={"kind": "fact", "ids": str(uuid.uuid4()), "sensitivity_level": "low"},
    )
    assert evaluate.status_code == 303
    assert evaluate.headers["location"] == "/admin/login"


# ---------------------------------------------------------------------------
# Individual API classification: levels, revoke, validation, preservation
# ---------------------------------------------------------------------------


async def test_api_relationship_sensitivity_levels_and_revoke(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    created = await _relationship(app_client)
    url = f"{API}/relationships/{created['id']}/sensitivity"
    for level in ("low", "medium", "high"):
        response = await app_client.patch(url, json={"sensitivity_level": level})
        assert response.status_code == 200
        assert response.json()["sensitivity_level"] == level

    revoked = await app_client.patch(url, json={"sensitivity_level": None})
    assert revoked.status_code == 200
    assert revoked.json()["sensitivity_level"] is None

    db_session.expire_all()
    stored = (
        await db_session.execute(
            select(Relationship).where(Relationship.id == uuid.UUID(created["id"]))
        )
    ).scalar_one()
    assert stored.sensitivity_level is None
    assert stored.status.value == "probable"
    assert str(stored.source_id) == created["source_id"]
    assert stored.valid_from.isoformat() == "1960-05-01"


async def test_api_fact_event_media_sensitivity_levels_and_revoke(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    fact = await _fact(app_client, value_text="S42 value")
    event = await _event(app_client)
    media = await _media(app_client)

    checks = [
        ("facts", fact, {"value_text": "S42 value", "status": "pending"}),
        ("events", event, {"title": "S42 Event", "status": "planned"}),
        ("media", media, {"title": "S42 Media", "media_type": "photo"}),
    ]
    for path, created, preserved in checks:
        url = f"{API}/{path}/{created['id']}/sensitivity"
        for level in ("low", "medium", "high"):
            response = await app_client.patch(url, json={"sensitivity_level": level})
            assert response.status_code == 200, path
            assert response.json()["sensitivity_level"] == level
        revoked = await app_client.patch(url, json={"sensitivity_level": None})
        assert revoked.status_code == 200
        assert revoked.json()["sensitivity_level"] is None
        for key, expected in preserved.items():
            assert revoked.json()[key] == expected

    db_session.expire_all()
    stored_event = await db_session.get(Event, uuid.UUID(event["id"]))
    assert stored_event is not None
    assert stored_event.description == "event description"
    stored_media = await db_session.get(Media, uuid.UUID(media["id"]))
    assert stored_media is not None
    assert stored_media.storage_path == "albums/s42.jpg"
    stored_fact = await db_session.get(Fact, uuid.UUID(fact["id"]))
    assert stored_fact is not None
    assert stored_fact.notes == "original note"


async def test_api_sensitivity_validation_not_found_and_omitted(
    app_client: AsyncClient,
) -> None:
    fact = await _fact(app_client)
    url = f"{API}/facts/{fact['id']}/sensitivity"

    omitted = await app_client.patch(url, json={})
    assert omitted.status_code == 422
    invalid = await app_client.patch(url, json={"sensitivity_level": "critical"})
    assert invalid.status_code == 422
    extra = await app_client.patch(
        url, json={"sensitivity_level": "low", "status": "verified"}
    )
    assert extra.status_code == 422
    missing = await app_client.patch(
        f"{API}/facts/{uuid.uuid4()}/sensitivity",
        json={"sensitivity_level": "low"},
    )
    assert missing.status_code == 404

    for path in ("relationships", "facts", "events", "media"):
        response = await app_client.patch(
            f"{API}/{path}/{uuid.uuid4()}/sensitivity",
            json={"sensitivity_level": "low"},
        )
        assert response.status_code == 404, path


# ---------------------------------------------------------------------------
# Pending listing, counters and pagination
# ---------------------------------------------------------------------------


async def test_pending_only_nullable_entities_with_totals_and_kind_filter(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    relationship = await _relationship(app_client)
    fact = await _fact(app_client)
    event = await _event(app_client)
    media = await _media(app_client)
    classified_fact = await _fact(app_client, sensitivity="low")
    memory = await _memory(app_client, sensitivity="low")

    response = await app_client.get(f"{API}/sensitivity/pending")
    assert response.status_code == 200
    body = response.json()
    ids = {item["id"] for item in body["items"]}
    assert ids == {
        relationship["id"],
        fact["id"],
        event["id"],
        media["id"],
    }
    assert classified_fact["id"] not in ids
    assert memory["id"] not in ids
    assert body["totals"] == {
        "relationship": 1,
        "fact": 1,
        "event": 1,
        "media": 1,
        "total": 4,
    }
    assert body["total"] == 4
    assert all(item["sensitivity_level"] is None for item in body["items"])

    filtered = await app_client.get(
        f"{API}/sensitivity/pending", params={"kind": "facts"}
    )
    assert filtered.status_code == 200
    filtered_body = filtered.json()
    assert filtered_body["kind"] == "fact"
    assert filtered_body["total"] == 1
    assert filtered_body["totals"]["fact"] == 1
    assert [item["id"] for item in filtered_body["items"]] == [fact["id"]]

    invalid_kind = await app_client.get(
        f"{API}/sensitivity/pending", params={"kind": "memory"}
    )
    assert invalid_kind.status_code == 422


async def test_pending_pagination_is_deterministic(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    facts = [await _fact(app_client, value_text=f"Fact {i}") for i in range(3)]
    base = datetime(2030, 1, 1, tzinfo=UTC)
    for index, fact in enumerate(facts):
        await db_session.execute(
            update(Fact)
            .where(Fact.id == uuid.UUID(fact["id"]))
            .values(created_at=base + timedelta(minutes=index))
        )
    await db_session.commit()

    first = await app_client.get(
        f"{API}/sensitivity/pending",
        params={"kind": "fact", "limit": 2, "offset": 0},
    )
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["total"] == 3
    assert [item["id"] for item in first_body["items"]] == [
        facts[0]["id"],
        facts[1]["id"],
    ]

    second = await app_client.get(
        f"{API}/sensitivity/pending",
        params={"kind": "fact", "limit": 2, "offset": 2},
    )
    assert second.status_code == 200
    second_body = second.json()
    assert [item["id"] for item in second_body["items"]] == [facts[2]["id"]]

    repeated = await app_client.get(
        f"{API}/sensitivity/pending",
        params={"kind": "fact", "limit": 2, "offset": 0},
    )
    assert [item["id"] for item in repeated.json()["items"]] == [
        facts[0]["id"],
        facts[1]["id"],
    ]


# ---------------------------------------------------------------------------
# Batch evaluate: strict read-only preview
# ---------------------------------------------------------------------------


async def test_evaluate_batch_preview_never_writes(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    unclassified = await _fact(app_client)
    classified = await _relationship(app_client, sensitivity="medium")
    memory = await _memory(app_client, sensitivity="high")

    preview = await app_client.post(
        f"{API}/sensitivity/evaluate",
        json={
            "kind": "facts",
            "ids": [unclassified["id"]],
            "sensitivity_level": "high",
        },
    )
    assert preview.status_code == 200
    body = preview.json()
    assert body["applied"] is False
    assert body["total"] == 1
    assert body["would_change"] == 1
    assert body["items"][0] == {
        "kind": "fact",
        "id": unclassified["id"],
        "current_sensitivity_level": None,
        "proposed_sensitivity_level": "high",
        "would_change": True,
        "applied": False,
    }

    revoke_preview = await app_client.post(
        f"{API}/sensitivity/evaluate",
        json={
            "items": [
                {
                    "kind": "relationship",
                    "id": classified["id"],
                    "sensitivity_level": None,
                }
            ]
        },
    )
    assert revoke_preview.status_code == 200
    assert revoke_preview.json()["items"][0]["would_change"] is True
    assert revoke_preview.json()["items"][0]["proposed_sensitivity_level"] is None

    db_session.expire_all()
    stored_fact = await db_session.get(Fact, uuid.UUID(unclassified["id"]))
    stored_relationship = await db_session.get(
        Relationship, uuid.UUID(classified["id"])
    )
    stored_memory = await db_session.get(Memory, uuid.UUID(memory["id"]))
    assert stored_fact is not None and stored_fact.sensitivity_level is None
    assert stored_relationship is not None
    assert stored_relationship.sensitivity_level is SensitivityLevel.medium
    assert stored_memory is not None
    assert stored_memory.memory_status is MemoryStatus.candidate
    assert stored_memory.sensitivity_level is SensitivityLevel.high


async def test_evaluate_batch_validation_and_missing_id(
    app_client: AsyncClient,
) -> None:
    fact = await _fact(app_client)

    omitted = await app_client.post(
        f"{API}/sensitivity/evaluate",
        json={"kind": "fact", "ids": [fact["id"]]},
    )
    assert omitted.status_code == 422

    invalid = await app_client.post(
        f"{API}/sensitivity/evaluate",
        json={"kind": "memory", "ids": [fact["id"]], "sensitivity_level": "low"},
    )
    assert invalid.status_code == 422

    extra = await app_client.post(
        f"{API}/sensitivity/evaluate",
        json={
            "kind": "fact",
            "ids": [fact["id"]],
            "sensitivity_level": "low",
            "write": True,
        },
    )
    assert extra.status_code == 422

    empty = await app_client.post(
        f"{API}/sensitivity/evaluate",
        json={"kind": "fact", "ids": [], "sensitivity_level": "low"},
    )
    assert empty.status_code == 422

    missing = await app_client.post(
        f"{API}/sensitivity/evaluate",
        json={
            "kind": "fact",
            "ids": [str(uuid.uuid4())],
            "sensitivity_level": "low",
        },
    )
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# Memory explicit status review
# ---------------------------------------------------------------------------


async def test_memory_status_review_preserves_sensitivity_and_validation(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    memory = await _memory(app_client, sensitivity="medium")
    assert memory["memory_status"] == "candidate"

    for target in ("consolidated", "recurring", "archived"):
        response = await app_client.patch(
            f"{API}/memories/{memory['id']}/status",
            json={"status": target},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["memory_status"] == target
        assert body["sensitivity_level"] == "medium"
        assert body["narrative"] == "S42 memory narrative"

    url = f"{API}/memories/{memory['id']}/status"
    assert (await app_client.patch(url, json={})).status_code == 422
    assert (await app_client.patch(url, json={"status": None})).status_code == 422
    assert (await app_client.patch(url, json={"status": "unknown"})).status_code == 422
    assert (
        await app_client.patch(
            url, json={"status": "consolidated", "sensitivity_level": "high"}
        )
    ).status_code == 422
    assert (
        await app_client.patch(
            f"{API}/memories/{uuid.uuid4()}/status",
            json={"status": "consolidated"},
        )
    ).status_code == 404

    db_session.expire_all()
    stored = await db_session.get(Memory, uuid.UUID(memory["id"]))
    assert stored is not None
    assert stored.memory_status is MemoryStatus.archived
    assert stored.sensitivity_level is SensitivityLevel.medium


async def test_memory_candidate_stays_candidate_when_other_entities_classified(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    memory = await _memory(app_client, sensitivity="low", status="candidate")
    fact = await _fact(app_client)
    relationship = await _relationship(app_client)
    event = await _event(app_client)
    media = await _media(app_client)

    for path, entity_id in (
        ("facts", fact["id"]),
        ("relationships", relationship["id"]),
        ("events", event["id"]),
        ("media", media["id"]),
    ):
        response = await app_client.patch(
            f"{API}/{path}/{entity_id}/sensitivity",
            json={"sensitivity_level": "high"},
        )
        assert response.status_code == 200

    db_session.expire_all()
    stored = await db_session.get(Memory, uuid.UUID(memory["id"]))
    assert stored is not None
    assert stored.memory_status is MemoryStatus.candidate
    assert stored.sensitivity_level is SensitivityLevel.low


def test_memory_status_schema_is_strict_required() -> None:
    assert MemoryStatusUpdate(status="consolidated").status is MemoryStatus.consolidated
    from pydantic import ValidationError

    for kwargs in (
        {},
        {"status": None},
        {"status": "invalid"},
        {"status": "consolidated", "x": 1},
    ):
        with pytest.raises(ValidationError):
            MemoryStatusUpdate(**kwargs)


async def test_memory_repository_status_primitive_preserves_sensitivity(
    db_session: AsyncSession,
) -> None:
    from app.models import Source
    from app.schemas.memory import MemoryCreate

    source = Source(source_type="system")
    db_session.add(source)
    await db_session.commit()
    memory = await MemoryRepository(db_session).create(
        MemoryCreate(
            narrative="Repository memory",
            sensitivity_level=SensitivityLevel.high,
            source_id=source.id,
        )
    )
    updated = await MemoryRepository(db_session).set_memory_status(
        memory.id, MemoryStatus.recurring
    )
    assert updated is not None
    assert updated.memory_status is MemoryStatus.recurring
    assert updated.sensitivity_level is SensitivityLevel.high
    assert (
        await MemoryRepository(db_session).set_memory_status(
            uuid.uuid4(), MemoryStatus.archived
        )
    ) is None


# ---------------------------------------------------------------------------
# Server-rendered admin UI
# ---------------------------------------------------------------------------


async def test_sensitivity_ui_page_renders_navigation_counters_filters_and_forms(
    app_client: AsyncClient,
) -> None:
    await _relationship(app_client)
    await _fact(app_client)
    await _event(app_client)
    await _media(app_client)
    memory = await _memory(app_client, sensitivity="medium")

    response = await app_client.get(f"{UI}/sensitivity")
    assert response.status_code == 200
    text = response.text
    assert "Sensibilidad" in text
    assert "/admin/sensitivity" in text
    assert "Pendientes sin clasificar" in text
    assert "Total pendiente" in text
    assert "Filtrar pendientes" in text
    assert "Baja" in text and "Media" in text and "Alta" in text
    assert "Sin clasificar (revocar)" in text
    assert "/admin/relationships/" in text
    assert "/admin/facts/" in text
    assert "/admin/events/" in text
    assert "/admin/media/" in text
    assert "Evaluación batch (vista previa, sin escritura)" in text
    assert "Revisión de recuerdos candidatos" in text
    assert f"/admin/memories/{memory['id']}/status" in text
    assert f"/admin/memories/{memory['id']}/sensitivity" not in text


async def test_sensitivity_ui_forms_update_and_revoke_and_flash_errors(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    relationship = await _relationship(app_client)
    fact = await _fact(app_client)
    event = await _event(app_client)
    media = await _media(app_client)

    for path, entity in (
        ("relationships", relationship),
        ("facts", fact),
        ("events", event),
        ("media", media),
    ):
        response = await app_client.post(
            f"{UI}/{path}/{entity['id']}/sensitivity",
            data={"sensitivity_level": "low"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "La sensibilidad se ha actualizado a Baja." in response.text

    revoked = await app_client.post(
        f"{UI}/facts/{fact['id']}/sensitivity",
        data={"sensitivity_level": ""},
        follow_redirects=True,
    )
    assert revoked.status_code == 200
    assert "Se ha revocado la clasificación de sensibilidad." in revoked.text

    db_session.expire_all()
    stored_fact = await db_session.get(Fact, uuid.UUID(fact["id"]))
    stored_relationship = await db_session.get(
        Relationship, uuid.UUID(relationship["id"])
    )
    assert stored_fact is not None and stored_fact.sensitivity_level is None
    assert stored_relationship is not None
    assert stored_relationship.sensitivity_level is SensitivityLevel.low

    invalid = await app_client.post(
        f"{UI}/facts/{fact['id']}/sensitivity",
        data={"sensitivity_level": "critical"},
        follow_redirects=True,
    )
    assert invalid.status_code == 200
    assert "sensitivity_level" in invalid.text

    omitted = await app_client.post(
        f"{UI}/facts/{fact['id']}/sensitivity",
        data={},
        follow_redirects=True,
    )
    assert omitted.status_code == 200
    assert "Field required" in omitted.text or "sensitivity_level" in omitted.text

    missing = await app_client.post(
        f"{UI}/facts/{uuid.uuid4()}/sensitivity",
        data={"sensitivity_level": "low"},
        follow_redirects=True,
    )
    assert missing.status_code == 200
    assert "No se encontró" in missing.text


async def test_sensitivity_ui_lists_classified_rows_for_explicit_revoke(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    fact = await _fact(app_client, sensitivity="high")

    classified = await app_client.get(
        f"{UI}/sensitivity", params={"kind": "fact", "state": "classified"}
    )
    assert classified.status_code == 200
    assert fact["id"] in classified.text
    assert f"/admin/facts/{fact['id']}/sensitivity" in classified.text

    revoked = await app_client.post(
        f"{UI}/facts/{fact['id']}/sensitivity",
        data={"sensitivity_level": ""},
        follow_redirects=True,
    )
    assert revoked.status_code == 200
    assert "Se ha revocado la clasificación de sensibilidad." in revoked.text

    db_session.expire_all()
    stored = await db_session.get(Fact, uuid.UUID(fact["id"]))
    assert stored is not None and stored.sensitivity_level is None


async def test_sensitivity_ui_revoke_form_is_not_blocked_by_html_required(
    app_client: AsyncClient,
) -> None:
    fact = await _fact(app_client, sensitivity="high")

    response = await app_client.get(
        f"{UI}/sensitivity", params={"kind": "fact", "state": "classified"}
    )
    assert response.status_code == 200
    text = response.text
    select_tags = re.findall(r'<select\b[^>]*\bname="sensitivity_level"[^>]*>', text)
    assert select_tags
    for tag in select_tags:
        assert "required" not in tag
    revoke_options = re.findall(
        r'<option\s+value=""[^>]*>Sin clasificar \(revocar\)</option>', text
    )
    assert revoke_options
    assert f"/admin/facts/{fact['id']}/sensitivity" in text


async def test_sensitivity_ui_memory_candidates_pagination_total_and_scope(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    candidates = [
        await _memory(app_client, narrative=f"Candidate memory {index}")
        for index in range(3)
    ]
    await _memory(app_client, status="consolidated", narrative="Consolidated memory")
    base = datetime(2030, 1, 1, tzinfo=UTC)
    for index, memory in enumerate(candidates):
        await db_session.execute(
            update(Memory)
            .where(Memory.id == uuid.UUID(memory["id"]))
            .values(created_at=base + timedelta(minutes=index))
        )
    await db_session.commit()

    first = await app_client.get(
        f"{UI}/sensitivity",
        params={"kind": "fact", "state": "pending", "limit": 2, "offset": 0},
    )
    assert first.status_code == 200
    assert "Mostrando 2 de 3 recuerdos candidatos" in first.text
    assert (
        '<a href="/admin/sensitivity?kind=fact&state=pending&limit=2&offset=2">'
        "Siguiente recuerdos →</a>"
    ) in first.text
    assert "Anterior recuerdos" not in first.text
    assert "Candidate memory 0" in first.text
    assert "Candidate memory 1" in first.text
    assert "Candidate memory 2" not in first.text
    assert "Consolidated memory" not in first.text

    second = await app_client.get(
        f"{UI}/sensitivity",
        params={"kind": "fact", "state": "pending", "limit": 2, "offset": 2},
    )
    assert second.status_code == 200
    assert "Mostrando 1 de 3 recuerdos candidatos" in second.text
    assert (
        '<a href="/admin/sensitivity?kind=fact&state=pending&limit=2&offset=0">'
        "← Anterior recuerdos</a>"
    ) in second.text
    assert "Siguiente recuerdos" not in second.text
    assert "Candidate memory 2" in second.text
    assert "Consolidated memory" not in second.text


async def test_sensitivity_ui_memory_status_review_independent_from_sensitivity(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    memory = await _memory(app_client, sensitivity="medium")

    response = await app_client.post(
        f"{UI}/memories/{memory['id']}/status",
        data={"status": "consolidated"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "El estado del recuerdo se ha actualizado a consolidated." in response.text

    db_session.expire_all()
    stored = await db_session.get(Memory, uuid.UUID(memory["id"]))
    assert stored is not None
    assert stored.memory_status is MemoryStatus.consolidated
    assert stored.sensitivity_level is SensitivityLevel.medium

    invalid = await app_client.post(
        f"{UI}/memories/{memory['id']}/status",
        data={"status": ""},
        follow_redirects=True,
    )
    assert invalid.status_code == 200
    assert "valid" in invalid.text or "status" in invalid.text

    missing = await app_client.post(
        f"{UI}/memories/{uuid.uuid4()}/status",
        data={"status": "archived"},
        follow_redirects=True,
    )
    assert missing.status_code == 200
    assert "Recuerdo no encontrado." in missing.text


async def test_sensitivity_ui_batch_preview_no_writes(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    fact = await _fact(app_client)

    response = await app_client.post(
        f"{UI}/sensitivity/evaluate",
        data={
            "kind": "fact",
            "ids": fact["id"],
            "sensitivity_level": "high",
        },
    )
    assert response.status_code == 200
    assert "Resultado de la vista previa (no aplicado)" in response.text
    assert "Vista previa de evaluación (sin cambios)." in response.text
    assert fact["id"] in response.text

    db_session.expire_all()
    stored = await db_session.get(Fact, uuid.UUID(fact["id"]))
    assert stored is not None and stored.sensitivity_level is None

    invalid = await app_client.post(
        f"{UI}/sensitivity/evaluate",
        data={"kind": "fact", "ids": fact["id"]},
    )
    assert invalid.status_code == 422


async def test_sensitivity_ui_pagination_links(
    app_client: AsyncClient,
) -> None:
    for index in range(3):
        await _fact(app_client, value_text=f"Paginated {index}")

    first = await app_client.get(
        f"{UI}/sensitivity", params={"kind": "fact", "limit": 2, "offset": 0}
    )
    assert first.status_code == 200
    assert "offset=2" in first.text
    assert "Siguiente" in first.text

    second = await app_client.get(
        f"{UI}/sensitivity", params={"kind": "fact", "limit": 2, "offset": 2}
    )
    assert second.status_code == 200
    assert "offset=0" in second.text
    assert "Anterior" in second.text


async def test_dashboard_shows_pending_sensitivity_count_and_link(
    app_client: AsyncClient,
) -> None:
    await _fact(app_client)
    await _event(app_client)
    await _fact(app_client, sensitivity="low")

    response = await app_client.get(UI)
    assert response.status_code == 200
    assert "Sensibilidad pendiente de clasificar" in response.text
    assert "/admin/sensitivity" in response.text
    assert ">2<" in response.text


# ---------------------------------------------------------------------------
# Isolation: no chat writes
# ---------------------------------------------------------------------------


async def test_sensitivity_admin_flows_do_not_write_chat_data(
    app_client: AsyncClient, db_session: AsyncSession
) -> None:
    fact = await _fact(app_client)
    memory = await _memory(app_client)

    before = {
        model: await _count(db_session, model)
        for model in (Conversation, Message, Claim, ClaimGroup)
    }
    await app_client.patch(
        f"{API}/facts/{fact['id']}/sensitivity",
        json={"sensitivity_level": "high"},
    )
    await app_client.patch(
        f"{API}/memories/{memory['id']}/status",
        json={"status": "recurring"},
    )
    await app_client.post(
        f"{API}/sensitivity/evaluate",
        json={"kind": "fact", "ids": [fact["id"]], "sensitivity_level": "low"},
    )
    await app_client.get(f"{API}/sensitivity/pending")
    await app_client.get(f"{UI}/sensitivity")

    after = {
        model: await _count(db_session, model)
        for model in (Conversation, Message, Claim, ClaimGroup)
    }
    assert after == before == {model: 0 for model in before}
