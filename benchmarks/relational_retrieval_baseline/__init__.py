"""B0 baseline for relational retrieval.

This package is an isolated, reproducible evaluation harness. It runs the
production conversation pipeline against an in-memory SQLite database seeded
with the fictional example universe. It never changes application behavior,
never uses a real database, never calls a network provider, and never reads
``.env``.

The harness separates the pipeline into six observable stages:

1. query interpretation;
2. entity resolution;
3. retrieval;
4. context construction;
5. response generation;
6. trust compliance.

It records per-case inputs, expectations, actual values and differences, plus
measured latency, SQL statement counts, context size and retrieval/trust
metrics. Known baseline limitations are reported explicitly instead of being
turned into artificial CI failures.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
