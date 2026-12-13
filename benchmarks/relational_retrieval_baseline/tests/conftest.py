"""Shared test setup for the isolated relational baseline.

The suite is safe to run from the repository root. It only sets process-local
defaults, normalizes an empty ``MEMO_TEST_DATABASE_URL`` to "unset", and
prevents bytecode writes. It never reads or modifies ``.env``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# An empty value is not the same as an unset value for the PostgreSQL profile
# checks in the main test suite; normalize it so this suite never mistakes an
# empty string for an enabled external database.
if os.environ.get("MEMO_TEST_DATABASE_URL") == "":
    os.environ.pop("MEMO_TEST_DATABASE_URL")

os.environ.setdefault("MEMO_ENVIRONMENT", "development")
os.environ.setdefault("MEMO_ADMIN_PASSWORD", "")
os.environ.setdefault("MEMO_CHAT_SESSION_SECRET", "")

# Never write bytecode while running the isolated baseline checks.
sys.dont_write_bytecode = True
