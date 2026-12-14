"""S2 fictional fact-and-relationship evaluation profile.

This package is an isolated lab artifact. It compares three profiles over the
same fictional family: the pre-S1/S2 ``b2_original`` state (everything
unclassified), the ``s1_classified_relations`` state (relationships classified,
facts unclassified) and the ``s2_classified_relations_facts`` state (both
classified). It does not import or modify the original B0/B1/B2 cases, does not
touch the conversational pipeline and uses an in-memory SQLite database only.
"""

from benchmarks.relational_sensitivity_s2.cases import (
    B2_ORIGINAL_PROFILE,
    PROFILES,
    S1_CLASSIFIED_RELATIONS_PROFILE,
    S2_CLASSIFIED_PROFILE,
)
from benchmarks.relational_sensitivity_s2.harness import (
    ProfileRow,
    run_profile_matrix,
)

__all__ = [
    "B2_ORIGINAL_PROFILE",
    "PROFILES",
    "S1_CLASSIFIED_RELATIONS_PROFILE",
    "S2_CLASSIFIED_PROFILE",
    "ProfileRow",
    "run_profile_matrix",
]
