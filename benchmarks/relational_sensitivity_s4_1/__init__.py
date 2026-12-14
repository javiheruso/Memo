"""S4.1 fictional event-sensitivity evaluation profile.

This package is an isolated lab artifact. It compares the pre-S4.1 B2 event
participant behaviour on *unclassified* events with explicit event sensitivity
classification. It does not import or modify the original B0/B1/B2 or S1/S2
cases, does not wire media into the relational graph, does not touch the
conversational pipeline and uses an in-memory SQLite database only.
"""

from benchmarks.relational_sensitivity_s4_1.cases import (
    BASELINE_EVENTS,
    CLASSIFIED_EVENTS,
)
from benchmarks.relational_sensitivity_s4_1.harness import (
    ProfileRow,
    run_profile_matrix,
)

__all__ = [
    "BASELINE_EVENTS",
    "CLASSIFIED_EVENTS",
    "ProfileRow",
    "run_profile_matrix",
]
