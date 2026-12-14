"""S1 fictional classified-relationship evaluation profile.

This package is an isolated lab artifact. It compares the existing B2 lab
behaviour on *unclassified* relationships with the new S1 explicit relationship
classification. It does not import or modify the original B0/B1/B2 cases, does
not touch the conversational pipeline and uses an in-memory SQLite database
only.
"""

from benchmarks.relational_sensitivity_s1.cases import (
    BASELINE_PROFILE,
    CLASSIFIED_PROFILE,
)
from benchmarks.relational_sensitivity_s1.harness import (
    ProfileRow,
    run_profile_matrix,
)

__all__ = [
    "BASELINE_PROFILE",
    "CLASSIFIED_PROFILE",
    "ProfileRow",
    "run_profile_matrix",
]
