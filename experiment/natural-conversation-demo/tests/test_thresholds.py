from __future__ import annotations

from harness import evaluation as evaluation_module
from harness.embedding_spaces import DeterministicTextEmbedder
from harness.evaluation import run_experiment
from harness.fixtures import load_fixtures

from tests.helpers import Fake384TextEmbedder


def test_threshold_is_calibrated_on_calibration_split_only(monkeypatch) -> None:
    bundle = load_fixtures()
    seen_splits: list[str] = []
    original = evaluation_module.calibrate_threshold

    def recording(calibration):
        seen_splits.extend(query.split for query, _ in calibration)
        return original(calibration)

    monkeypatch.setattr(evaluation_module, "calibrate_threshold", recording)
    report = run_experiment(
        bundle,
        [DeterministicTextEmbedder(), Fake384TextEmbedder()],
    )
    assert seen_splits
    assert set(seen_splits) == {"calibration"}
    for model_report in report["models"].values():
        assert model_report["threshold"]["source"] == "calibration split only"
        assert model_report["threshold"]["frozen_before_scored_split"] is True
        threshold = model_report["threshold"]["value"]
        for detail in model_report["scored_query_details"]:
            for candidate in detail["raw"]:
                predicted = candidate["score"] >= threshold
                assert (candidate["memory_id"] in detail["stages"]["raw"]["predicted_ids"]) == predicted


def test_threshold_is_per_model_and_not_shared() -> None:
    bundle = load_fixtures()
    report = run_experiment(
        bundle,
        [DeterministicTextEmbedder(), Fake384TextEmbedder()],
    )
    thresholds = {
        name: model_report["threshold"]["value"]
        for name, model_report in report["models"].items()
    }
    assert set(thresholds) == {"deterministic_blake2b_1536", "fake_384"}
    assert all(isinstance(value, float) for value in thresholds.values())
