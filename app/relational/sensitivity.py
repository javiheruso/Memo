"""Pure, dependency-free sensitivity-combination contract.

A relational path can carry several pieces of evidence. Each piece is either
classified (``low``/``medium``/``high``) or *unclassified* (``None``). This
module defines the only supported way to combine those values so the rest of
the retrieval layer never re-implements the rule and never collapses the two
orthogonal facts:

- the highest **classified** level on the path (``max_classified``);
- whether any required evidence on the path is **unclassified**
  (``has_unclassified``).

Keeping both facts is essential: a path that mixes ``high`` evidence with
``NULL`` evidence must report ``max_classified=high`` *and*
``has_unclassified=True``. It must never be reported as ``high`` alone (which
would hide the unclassified evidence) nor as ``None`` alone (which would lose
the highest classified level). ``NULL`` is never treated as ``low``.

Authorization must then consider every required evidence on the path; an
independent classified path cannot promote a path whose required evidence is
still unclassified.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from app.domain.enums import SensitivityLevel

_SENSITIVITY_ORDER: dict[SensitivityLevel, int] = {
    SensitivityLevel.low: 0,
    SensitivityLevel.medium: 1,
    SensitivityLevel.high: 2,
}


@dataclass(frozen=True, slots=True)
class SensitivityProfile:
    """Combined sensitivity of the evidence that forms one path.

    ``max_classified`` is the highest classified level found, or ``None`` when
    no evidence was classified. ``has_unclassified`` is ``True`` when at least
    one piece of evidence is unclassified (``None``). The two fields are
    independent; an empty path yields ``(None, False)``.
    """

    max_classified: SensitivityLevel | None
    has_unclassified: bool

    @property
    def is_empty(self) -> bool:
        """True when no evidence contributed to the profile."""
        return self.max_classified is None and not self.has_unclassified

    @property
    def fully_classified(self) -> bool:
        """True when there is classified evidence and none of it is unclassified."""
        return self.max_classified is not None and not self.has_unclassified


def combine_sensitivity(
    levels: Iterable[SensitivityLevel | None],
) -> SensitivityProfile:
    """Combine evidence levels into a :class:`SensitivityProfile`.

    ``None`` means *unclassified*, never ``low``. The function is pure and
    order-independent; iterating an empty input returns
    ``SensitivityProfile(None, False)``.
    """
    max_classified: SensitivityLevel | None = None
    has_unclassified = False
    for level in levels:
        if level is None:
            has_unclassified = True
            continue
        if max_classified is None or (
            _SENSITIVITY_ORDER[level] > _SENSITIVITY_ORDER[max_classified]
        ):
            max_classified = level
    return SensitivityProfile(
        max_classified=max_classified,
        has_unclassified=has_unclassified,
    )


__all__ = [
    "SensitivityProfile",
    "combine_sensitivity",
]
