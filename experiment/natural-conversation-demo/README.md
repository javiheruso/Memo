# Isolated Spanish contextual-memory retrieval experiment

This directory is an experiment only. It does not modify the production
pipeline, Postgres schema or migrations, `Memory`/`Media` embeddings, `.env`,
`recursos/`, or any external/paid API. It never calls `ConversationService`, a
responder, or an LLM.

The harness runs entirely in memory. It reads committed fictional fixtures,
computes vectors in RAM, evaluates ranking/policy behavior, and can write
ignored JSON/Markdown reports. No vectors or reports belong in git.

## What is compared

Two isolated embedding spaces, never mixed:

| Space | Dimension | Source |
|---|---:|---|
| `deterministic_blake2b_1536` | 1536 | `app.embeddings.deterministic.DeterministicEmbedder` |
| `minilm_multilingual_384` | 384 | local `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` |

Both use the production `memory_search_text(title, narrative)` format and
cosine similarity inside their own space. Every corpus/query vector is tagged
with its space; cross-space cosine/ranking raises an error. Raw score scales are
never compared across models. Only rank-derived or threshold-gated metrics are
reported side by side.

The harness does not use `get_embedder`, the OpenAI-compatible provider,
`MemoryRepository`, or any DB write.

## Isolated environment

The model and dependencies live outside the Memo repository and outside the
Memo `.venv`. Example location:

```bash
export MEMO_EXPERIMENT_HOME="$HOME/.cache/memo-minilm-experiment"
mkdir -p "$MEMO_EXPERIMENT_HOME"
uv venv --python 3.12.16 "$MEMO_EXPERIMENT_HOME/venv"
```

CPU-only PyTorch first (no CUDA packages):

```bash
export UV_CACHE_DIR="$MEMO_EXPERIMENT_HOME/uv-cache"
uv pip install --python "$MEMO_EXPERIMENT_HOME/venv/bin/python" \
  --index-url https://download.pytorch.org/whl/cpu \
  torch==2.15.0+cpu

uv pip install --python "$MEMO_EXPERIMENT_HOME/venv/bin/python" \
  sentence-transformers==6.3.0 \
  transformers==5.22.2 \
  tokenizers==0.23.3 \
  huggingface-hub==2.4.0 \
  numpy==2.5.4 \
  scikit-learn==1.9.1 \
  scipy==1.18.1 \
  sqlalchemy==2.1.8 \
  pgvector==0.5.1 \
  pydantic==2.14.3 \
  greenlet==3.5.6 \
  pytest==9.2.0
```

The extra harness dependencies (`sqlalchemy`, `pgvector`, `pydantic`,
`greenlet`, `pytest`) only make the existing pure policy modules importable.
They are not added to the project.

### Model download: one model only

```bash
export HF_HOME="$MEMO_EXPERIMENT_HOME/hf-cache"
export HF_HUB_DISABLE_TELEMETRY=1
"$MEMO_EXPERIMENT_HOME/venv/bin/python" - <<'PY'
from huggingface_hub import HfApi, snapshot_download
model_id = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
info = HfApi().model_info(model_id)
print("revision:", info.sha)
print(snapshot_download(model_id, revision=info.sha, cache_dir=None))
PY
```

Observed pinned revision:

```text
e8f8c211226b894fcb81acc59f3b34ba3efd5f42
```

License evidence: the pinned model card `README.md` front matter declares
`license: apache-2.0`. See `model_manifest.json` for the full observed package
list and isolation record.

Verify only one model is present:

```bash
find "$HF_HOME" -maxdepth 1 -type d -name 'models--*'
```

Runtime loading is offline and CPU-only:

```text
HF_HUB_OFFLINE=1
TRANSFORMERS_OFFLINE=1
HF_HUB_DISABLE_TELEMETRY=1
SentenceTransformer(..., device="cpu", local_files_only=True)
```

## Run

From the repository root:

```bash
export MEMO_MINILM_MODEL_PATH="$HF_HOME/models--sentence-transformers--paraphrase-multilingual-MiniLM-L12-v2/snapshots/e8f8c211226b894fcb81acc59f3b34ba3efd5f42"

"$MEMO_EXPERIMENT_HOME/venv/bin/python" \
  experiment/natural-conversation-demo/run_experiment.py \
  --model-path "$MEMO_MINILM_MODEL_PATH"
```

The runner refuses a snapshot path whose directory name is not the pinned
revision. `--skip-minilm` exists only for diagnostics.

### Tests

The fast tests run without MiniLM:

```bash
.venv/bin/python -m pytest experiment/natural-conversation-demo/tests -q
```

With the real model dimension check:

```bash
MEMO_MINILM_MODEL_PATH="$MEMO_MINILM_MODEL_PATH" \
  "$MEMO_EXPERIMENT_HOME/venv/bin/python" -m pytest \
  experiment/natural-conversation-demo/tests -q
```

## Fixtures and labels

- `fixtures/memories.json`: 38 fictional Spanish memories with status,
  sensitivity, topic markers, and benign provenance-like metadata.
- `fixtures/queries.json`: independent calibration, scored, and shadow splits.
  Calibration and scored texts are disjoint.
- `fixtures/profile.json`: fictional sensitive-topic profile.

Expected relevance was written before scoring. The loader rejects any
calibration/scored overlap, missing labels, or score/vector fields in fixtures.

## Policy probe

The experiment calls the real `filter_sensitive_memories` and
`apply_to_context` functions. It reports:

- raw candidate ranking;
- post-sensitivity candidate set;
- post-sensitive-topic candidate set;
- a clearly labeled status counterfactual (diagnostic only).

Current production retrieval has **no `MemoryStatus` filter** and **no relevance
threshold**: it returns the configured top-k (default 5), filtered only by
sensitivity. The harness asserts the status absence by scanning
`app/retrieval/semantic_retriever.py` and `app/repositories/memory.py`, then
quantifies archived/candidate promotions. The calibrated thresholds belong to
the experiment, not to production. No production policy is changed.

## General-chat shadow

For shadow queries only, the harness asks the existing `IntentRouter` for the
current intent. Only `general_chat`/`unknown` queries are independently ranked.
It reports latent-memory recall, false promotions on no-target turns, forbidden
raw suggestions, forbidden post-policy suggestions, and status-risky
suggestions. It never changes a response.

## Reports

Generated reports are written under the ignored `reports/` directory:

```text
experiment/natural-conversation-demo/reports/minilm_contextual_memory_report.json
experiment/natural-conversation-demo/reports/minilm_contextual_memory_report.md
```

## Limitations

- Fictional corpus with hand-authored labels; directional, not a benchmark.
- 38 short memories and a small calibration split.
- MiniLM truncates at its observed 128-token limit.
- The experiment does not exercise the production pgvector/SQL path.
- Shadow selection is offline only and does not prove end-to-end conversational
  quality.
- Latency is single-process CPU measurement, not a production SLO.
