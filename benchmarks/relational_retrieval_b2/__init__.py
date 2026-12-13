"""B2 isolated relational-retrieval lab.

This package evaluates the experimental retriever in
:mod:`app.relational.retriever` at the **retrieval level**. It is separate from
the B0 conversation baseline (``benchmarks.relational_retrieval_baseline``) and
from the B1 primitive tests (``tests/test_relational_access_b1.py``).

The lab never runs the conversation pipeline, never parses natural language,
never writes application rows outside the isolated in-memory database, never
uses a real database, never reads ``.env`` and never touches ``recursos/``.

``A0`` is the retrieval-level no-op (``max_hops=0``): the anchor is known but no
relational hop is taken. ``B-safe`` is the one-hop retriever with the
production-safe default scope (``allow_unclassified=False``). ``B-lab`` is the
one-hop retriever with the case's explicit lab opt-in. A0 is a controlled
retrieval-level stand-in, not the full B0 conversation pipeline; the B0 numbers
remain their own measured snapshot.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
