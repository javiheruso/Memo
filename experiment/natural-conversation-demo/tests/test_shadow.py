from __future__ import annotations

from app.retrieval.intent_router import IntentRouter

from harness.embedding_spaces import DeterministicTextEmbedder
from harness.evaluation import run_experiment
from harness.fixtures import load_fixtures, queries_for_split

from tests.helpers import Fake384TextEmbedder


def test_router_intents_match_the_shadow_split_expectations() -> None:
    bundle = load_fixtures()
    router = IntentRouter()
    intents = {
        query.id: router.route(query.text).intent.value
        for query in queries_for_split(bundle, "shadow")
    }
    assert intents["sh01"] == "general_chat"
    assert intents["sh03"] == "general_chat"
    assert intents["sh11"] == "memory_query"
    assert intents["sh12"] == "person_query"
    assert intents["sh13"] == "orientation_query"
    assert intents["sh14"] == "event_query"


def test_shadow_selection_excludes_non_general_intents_and_never_leaks_forbidden_memory() -> None:
    bundle = load_fixtures()
    report = run_experiment(
        bundle,
        [DeterministicTextEmbedder(), Fake384TextEmbedder()],
    )
    for model_report in report["models"].values():
        shadow = model_report["shadow"]
        assert set(shadow["eligible_query_ids"]) == {
            f"sh{index:02d}" for index in range(1, 11)
        }
        excluded = {item["id"]: item["intent"] for item in shadow["excluded"]}
        assert excluded["sh11"] == "memory_query"
        assert excluded["sh12"] == "person_query"
        assert excluded["sh13"] == "orientation_query"
        assert excluded["sh14"] == "event_query"
        assert shadow["post_policy_forbidden_suggestion_count"] == 0
        assert shadow["post_policy_forbidden_suggestions"] == []
        for suggestion in shadow["status_risky_suggestions"]:
            assert suggestion["memory_status"] in {"candidate", "archived"}
        assert shadow["never_calls"].startswith("ConversationService")
