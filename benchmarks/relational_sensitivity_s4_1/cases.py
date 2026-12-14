"""Fictional event profiles for the S4.1 classification evaluation.

The people, events and levels are invented. They never touch the shared seed
universe or the original B0/B1/B2/S1/S2 case definitions.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import EventStatus, SensitivityLevel


@dataclass(frozen=True, slots=True)
class ProfileEvent:
    key: str
    status: EventStatus
    sensitivity_level: SensitivityLevel | None


# The classified shape exercises every level plus one historical NULL event.
# ``NULL`` means unclassified, never ``low``.
CLASSIFIED_EVENTS: tuple[ProfileEvent, ...] = (
    ProfileEvent("Blanca", EventStatus.planned, SensitivityLevel.low),
    ProfileEvent("Ciro", EventStatus.confirmed, SensitivityLevel.medium),
    ProfileEvent("Dalia", EventStatus.completed, SensitivityLevel.high),
    ProfileEvent("Elsa", EventStatus.planned, None),
)

# The same shape with every event left unclassified. This reproduces the B2
# lab's pre-S4.1 situation, where events had no sensitivity column at all.
BASELINE_EVENTS: tuple[ProfileEvent, ...] = tuple(
    ProfileEvent(item.key, item.status, None) for item in CLASSIFIED_EVENTS
)


__all__ = [
    "BASELINE_EVENTS",
    "CLASSIFIED_EVENTS",
    "ProfileEvent",
]
