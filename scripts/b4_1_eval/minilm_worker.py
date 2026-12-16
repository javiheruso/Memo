"""Offline MiniLM worker for B4.1 evaluation.

Run with the pre-existing isolated MiniLM virtual environment; this project's
``.venv`` is not modified and nothing is downloaded. The worker reads an input
JSON request and writes an output JSON response with vectors, timings, and
process RSS. It forces Hugging Face offline mode and local-files-only loading.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import time
from pathlib import Path

PINNED_REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-path", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

    request = json.loads(Path(args.input).read_text(encoding="utf-8"))
    model_path = Path(args.model_path).expanduser().resolve()
    if model_path.name != PINNED_REVISION:
        raise SystemExit(
            f"model path must point at pinned revision {PINNED_REVISION}; "
            f"got {model_path.name!r}"
        )
    if not model_path.is_dir():
        raise SystemExit(f"model snapshot not found: {model_path}")

    texts = [item["text"] for item in request["texts"]]

    load_started = time.perf_counter()
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(
        str(model_path),
        device="cpu",
        local_files_only=True,
    )
    getter = getattr(
        model,
        "get_embedding_dimension",
        getattr(model, "get_sentence_embedding_dimension", None),
    )
    dimension = int(getter()) if getter is not None else -1
    if dimension != int(request["expected_dimension"]):
        raise SystemExit(
            f"MiniLM dimension {dimension} != expected {request['expected_dimension']}"
        )
    max_seq_length = int(getattr(model, "max_seq_length", 0)) or None
    load_seconds = time.perf_counter() - load_started

    encode_started = time.perf_counter()
    groups: list[tuple[str, list[int]]] = []
    seen: dict[str, int] = {}
    for index, item in enumerate(request["texts"]):
        group = str(item.get("group", "default"))
        if group not in seen:
            seen[group] = len(groups)
            groups.append((group, []))
        groups[seen[group]][1].append(index)
    encoded: list[list[float] | None] = [None] * len(texts)
    group_seconds: dict[str, float] = {}
    for group, indices in groups:
        group_started = time.perf_counter()
        matrix = model.encode(
            [texts[index] for index in indices],
            batch_size=int(request.get("batch_size", 16)),
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        group_seconds[group] = time.perf_counter() - group_started
        for index, row in zip(indices, matrix):
            encoded[index] = [float(value) for value in row.tolist()]
    encode_seconds = time.perf_counter() - encode_started

    vectors = [item for item in encoded if item is not None]
    if len(vectors) != len(texts):
        raise SystemExit("internal error: missing MiniLM vectors")

    response = {
        "model_id": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        "model_path": str(model_path),
        "revision": model_path.name,
        "dimension": dimension,
        "max_seq_length": max_seq_length,
        "offline": True,
        "device": "cpu",
        "load_seconds": load_seconds,
        "encode_seconds": encode_seconds,
        "group_seconds": group_seconds,
        "max_rss_kib": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
        "vectors": vectors,
    }
    Path(args.output).write_text(
        json.dumps(response, ensure_ascii=False), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
