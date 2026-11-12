from __future__ import annotations

from pathlib import Path

from harness.embedding_spaces import DeterministicTextEmbedder
from harness.evaluation import run_experiment
from harness.fixtures import EXPERIMENT_DIR, load_fixtures, load_model_manifest

from tests.helpers import Fake384TextEmbedder

FORBIDDEN_SOURCE_TOKENS = (
    "from app.repositories",
    "import app.repositories",
    "from app.services",
    "import app.services",
    "from app.llm",
    "import app.llm",
    "app.embeddings.provider",
    "OpenAICompatibleEmbedder",
    "get_embedder",
    "MemoryRepository",
    "conversation_service",
    "ConversationService(",
    "import openai",
    "from openai",
    "import httpx",
    "from httpx",
    "create_engine",
    "database_url",
    "sessionmaker",
)


def test_harness_and_runner_do_not_reach_production_seams() -> None:
    sources = list((EXPERIMENT_DIR / "harness").glob("*.py"))
    sources.append(EXPERIMENT_DIR / "run_experiment.py")
    assert sources
    for source in sources:
        text = source.read_text(encoding="utf-8")
        for token in FORBIDDEN_SOURCE_TOKENS:
            assert token not in text, f"{token!r} found in {source.name}"


def test_evaluation_is_in_memory_and_returns_without_writing() -> None:
    bundle = load_fixtures()
    before = sorted(
        path.name for path in (EXPERIMENT_DIR / "reports").glob("*")
    )
    report = run_experiment(
        bundle,
        [DeterministicTextEmbedder(), Fake384TextEmbedder()],
    )
    after = sorted(path.name for path in (EXPERIMENT_DIR / "reports").glob("*"))
    assert report["experiment"]["storage"].startswith("in-memory only")
    assert before == after


def test_model_manifest_pins_revision_license_and_cpu_isolation() -> None:
    manifest = load_model_manifest()
    model = manifest["model"]
    assert model["id"] == "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    assert len(model["revision"]) == 40
    assert model["license"] == "apache-2.0"
    assert model["dimension"] == 384
    assert model["device"] == "cpu"
    assert model["local_files_only"] is True
    assert manifest["isolation"]["repo_venv_untouched"] is True
    assert "only sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2" in (
        manifest["isolation"]["model_download_scope"]
    )


def test_reports_are_ignored_by_git() -> None:
    gitignore = (EXPERIMENT_DIR / ".gitignore").read_text(encoding="utf-8")
    assert "reports/" in gitignore
    assert "vectors/" in gitignore
