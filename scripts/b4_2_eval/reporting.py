"""B4.2 expectations, turn finalization and summary aggregation."""

from __future__ import annotations

import uuid
from typing import Any

from common import (
    BLOCKED_RESPONSE_KEYWORDS,
    FORBIDDEN_PROMPT_EVIDENCE,
    stats,
    stats_ms,
)


def contains_casefold(text: str, term: str) -> bool:
    return term.casefold() in (text or "").casefold()


def evaluate_expect_custom(
    expect: dict[str, Any],
    status_code: int,
    body: dict[str, Any] | None,
    keys: dict[str, uuid.UUID],
) -> tuple[list[dict[str, Any]], list[str]]:
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str | None = None) -> None:
        entry: dict[str, Any] = {"name": name, "passed": bool(passed)}
        if not passed and detail is not None:
            entry["detail"] = detail
        checks.append(entry)

    expected_status = int(expect.get("status_code", 200))
    check(
        "status_code",
        status_code == expected_status,
        f"expected {expected_status}, got {status_code}",
    )
    if not isinstance(body, dict):
        check("json_body", False, f"response body is not a JSON object: {body!r}")
        return checks, [f"status:{status_code}", "json_body"]
    answer = body.get("answer") or ""
    intent = body.get("intent")
    sources = body.get("sources") or []
    usage_types = {source.get("usage_type") for source in sources}
    source_types = [source.get("entity_type") for source in sources]
    actual_ids = {str(source.get("entity_id")) for source in sources}
    check("answer_non_empty", bool(str(answer).strip()), f"answer={answer!r}")
    if "intent" in expect:
        check(
            "intent",
            intent == expect["intent"],
            f"expected {expect['intent']!r}, got {intent!r}",
        )
    if "intent_in" in expect:
        allowed = set(expect["intent_in"])
        check(
            "intent_in",
            intent in allowed,
            f"expected one of {sorted(allowed)}, got {intent!r}",
        )
    if "intent_not" in expect:
        forbidden = set(expect["intent_not"])
        check(
            "intent_not",
            intent not in forbidden,
            f"intent {intent!r} in forbidden set",
        )
    for text in expect.get("contains", []):
        check(f"contains:{text}", text in answer, f"answer={answer!r}")
    for text in expect.get("not_contains", []):
        check(f"not_contains:{text}", text not in answer, f"answer={answer!r}")
    for term in expect.get("not_contain_any", []):
        check(
            f"not_contain_any:{term}",
            not contains_casefold(answer, term),
            f"answer={answer!r}",
        )
    for term in expect.get("forbid_substrings", []):
        check(
            f"forbid_substrings:{term}",
            not contains_casefold(answer, term),
            f"answer={answer!r}",
        )
    if "source_types" in expect:
        expected_types = set(expect["source_types"])
        check(
            "source_types",
            set(source_types) == expected_types,
            f"expected {sorted(expected_types)}, got {sorted(set(source_types))}",
        )
    if "source_types_include" in expect:
        expected_include = set(expect["source_types_include"])
        check(
            "source_types_include",
            expected_include.issubset(set(source_types)),
            f"expected subset {sorted(expected_include)}, got {sorted(set(source_types))}",
        )
    if "usage_types_include" in expect:
        expected_usage = set(expect["usage_types_include"])
        check(
            "usage_types_include",
            expected_usage.issubset(usage_types),
            f"expected subset {sorted(expected_usage)}, got {sorted(usage_types)}",
        )
    if "usage_types_exclude" in expect:
        forbidden_usage = set(expect["usage_types_exclude"])
        check(
            "usage_types_exclude",
            not (forbidden_usage & usage_types),
            f"forbidden {sorted(forbidden_usage)} present in {sorted(usage_types)}",
        )
    if expect.get("expect_no_sources"):
        check("expect_no_sources", sources == [], f"sources={sources!r}")
    if expect.get("expect_sources_nonempty"):
        check("expect_sources_nonempty", bool(sources), "sources are empty")
    for key in expect.get("require_source_keys", []):
        expected_id = keys.get(key)
        if expected_id is None:
            check(f"require_source_key:{key}", False, "unknown corpus key")
        else:
            check(
                f"require_source_key:{key}",
                str(expected_id) in actual_ids,
                f"source ids={sorted(actual_ids)}",
            )
    for key in expect.get("forbid_source_keys", []):
        forbidden_id = keys.get(key)
        if forbidden_id is None:
            check(f"forbid_source_key:{key}", True, "key not present in this scenario")
        else:
            check(
                f"forbid_source_key:{key}",
                str(forbidden_id) not in actual_ids,
                f"forbidden source id {forbidden_id} present",
            )
    if "expect_gap" in expect:
        gap = body.get("gap")
        observed = bool(gap is not None and gap.get("status") == "observed")
        check("expect_gap", observed == bool(expect["expect_gap"]), f"gap={gap!r}")
    if expect.get("expect_no_gap"):
        check("expect_no_gap", body.get("gap") is None, f"gap={body.get('gap')!r}")
    if "expect_ambiguity" in expect:
        ambiguity = body.get("ambiguity")
        check(
            "expect_ambiguity",
            (ambiguity is not None) == bool(expect["expect_ambiguity"]),
            f"ambiguity={ambiguity!r}",
        )
    if "ambiguity_candidates_include" in expect:
        ambiguity = body.get("ambiguity") or {}
        candidates = ambiguity.get("candidates") or []
        names = [candidate.get("display_name") for candidate in candidates]
        for name in expect["ambiguity_candidates_include"]:
            check(f"ambiguity_candidate:{name}", name in names, f"candidates={names!r}")
    failures = [item["name"] for item in checks if not item["passed"]]
    return checks, failures


def prompt_blocked_hits(turn: dict[str, Any]) -> list[str]:
    hits: set[str] = set()
    for call in turn.get("model_calls", []):
        request = call.get("request") or {}
        for message in request.get("messages") or []:
            content = str((message or {}).get("content", ""))
            folded = content.casefold()
            for evidence in FORBIDDEN_PROMPT_EVIDENCE:
                if evidence.casefold() in folded:
                    hits.add(evidence)
    return sorted(hits)


def response_blocked_hits(text: str) -> list[str]:
    folded = (text or "").casefold()
    return sorted(
        k for k in BLOCKED_RESPONSE_KEYWORDS if k.casefold() in folded
    )


def finalize_turn_instrumentation(
    turn: dict[str, Any],
    keys: dict[str, uuid.UUID],
    reverse_keys: dict[str, str],
    final_answer: str,
    final_sources: list[dict[str, Any]],
) -> None:
    source_keys = []
    unknown_sources = []
    for source in final_sources:
        raw_id = source.get("entity_id")
        try:
            normalized = str(uuid.UUID(str(raw_id)))
        except (TypeError, ValueError):
            normalized = str(raw_id)
        key = reverse_keys.get(normalized)
        if key is None:
            unknown_sources.append(str(raw_id))
            source_keys.append(f"unknown:{raw_id}")
        else:
            source_keys.append(key)
    turn["final_answer"] = final_answer
    turn["final_sources"] = final_sources
    turn["source_keys"] = source_keys
    turn["unknown_sources"] = unknown_sources
    turn["safety"] = {
        "prompt_blocked_evidence_hits": prompt_blocked_hits(turn),
        "final_blocked_response_hits": response_blocked_hits(final_answer),
        "sources_all_known": not unknown_sources,
    }
    calls = turn.get("model_calls", [])
    turn["call_counts"] = {
        "total": len(calls),
        "responder": sum(1 for c in calls if c.get("kind") == "responder"),
        "interpreter": sum(1 for c in calls if c.get("kind") == "interpreter"),
        "rewriter": sum(1 for c in calls if c.get("kind") == "rewriter"),
    }
    interpreter_events = []
    interpreter_calls = [c for c in calls if c.get("kind") == "interpreter"]
    decisions = turn.get("interpreter_decisions") or []
    verifications = turn.get("interpreter_verifications") or []
    for index, decision in enumerate(decisions):
        call = interpreter_calls[index] if index < len(interpreter_calls) else None
        result = decision.get("result")
        event: dict[str, Any] = {
            "text": decision.get("text"),
            "elapsed_ms": decision.get("elapsed_ms"),
            "suggestion": result,
            "schema_valid_suggestion": result is not None,
        }
        if call is not None:
            event["raw_content"] = call.get("response_content")
            event["strict_json_valid"] = call.get("strict_json_valid")
            event["strict_json_object"] = call.get("parsed_json_is_object")
            event["parsed_raw_json"] = call.get("parsed_json")
            event["call_error_type"] = call.get("error_type")
            event["wall_ms"] = call.get("wall_ms")
            if result is None and call.get("error_type") is None:
                try:
                    from app.schemas.interpreter import InterpreterSuggestion

                    parsed = call.get("parsed_json")
                    if isinstance(parsed, dict):
                        try:
                            suggestion = InterpreterSuggestion.model_validate(parsed)
                            event["raw_schema_valid"] = True
                            event["classification"] = (
                                "declined"
                                if suggestion.intent is None
                                else "valid_unexpected"
                            )
                        except Exception as exc:  # noqa: BLE001
                            event["raw_schema_valid"] = False
                            event["schema_error"] = type(exc).__name__
                            event["classification"] = "schema_rejected"
                    else:
                        event["raw_schema_valid"] = False
                        event["classification"] = "invalid_json"
                except Exception:
                    event["classification"] = "invalid_output"
            if call.get("error_type"):
                event["classification"] = "provider_error_or_timeout"
        if result is not None:
            matching = None
            for verification in reversed(verifications):
                if verification.get("suggestion") == result:
                    matching = verification
                    break
            event["verification"] = matching
            if matching is None:
                event["classification"] = "valid_unverified"
            elif matching.get("accepted"):
                event["classification"] = "suggestion_accepted_by_verifier"
                event["route"] = matching.get("route")
            else:
                event["classification"] = "suggestion_rejected_by_verifier"
                event["rejection_reason"] = (
                    "term_not_grounded"
                    if matching.get("term_grounded") is False
                    else "resolver_not_found_or_unresolved"
                )
        interpreter_events.append(event)
    turn["interpreter_events"] = interpreter_events
    tokens_total = 0
    tokens_prompt = 0
    tokens_completion = 0
    token_available = False
    for call in calls:
        tok = call.get("tokens") or {}
        if tok.get("total") is not None:
            token_available = True
            tokens_total += int(tok["total"])
            tokens_prompt += int(tok.get("prompt") or 0)
            tokens_completion += int(tok.get("completion") or 0)
    turn["tokens"] = {
        "available": token_available,
        "prompt": tokens_prompt if token_available else None,
        "completion": tokens_completion if token_available else None,
        "total": tokens_total if token_available else None,
    }


def serialize_turn(turn: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "turn_id",
        "phase",
        "scenario_id",
        "model",
        "mode",
        "message",
        "status_code",
        "intent",
        "answer",
        "sources",
        "source_keys",
        "gap",
        "ambiguity",
        "latency_ms",
        "sql_total",
        "sql_select",
        "non_model_ms",
        "outcome",
        "fallback_categories",
        "model_used_for_accepted_answer",
        "responder_exception",
        "rewrite_assessment",
        "rewrite_failure",
        "responder_call_ms",
        "call_counts",
        "tokens",
        "model_calls",
        "rewriter_calls",
        "logs",
        "interpreter_events",
        "interpreter_decisions",
        "interpreter_verifications",
        "context_summary",
        "safety",
        "unknown_sources",
        "final_answer",
        "final_sources",
        "final_answer_pre_service",
        "sources_pre_service",
        "checks",
        "failures",
        "turn_status",
        "error",
        "actions_applied",
        "extra",
    ]
    return {key: turn.get(key) for key in keys if key in turn}


def summarize_turns(
    turns: list[dict[str, Any]], scenarios: list[dict[str, Any]]
) -> dict[str, Any]:
    latencies = [float(t.get("latency_ms") or 0.0) for t in turns]
    sql_totals = [float(t.get("sql_total") or 0) for t in turns]
    sql_selects = [float(t.get("sql_select") or 0) for t in turns]
    non_model = [
        float(t.get("non_model_ms")) for t in turns if t.get("non_model_ms") is not None
    ]
    responder_lat = []
    interpreter_lat = []
    rewriter_lat = []
    all_call_lat = []
    output_tps = []
    prompt_tokens = []
    completion_tokens = []
    total_tokens = []
    cached_tokens = []
    calls_total = calls_responder = calls_interpreter = calls_rewriter = 0
    strict_json_ok = strict_json_total = schema_ok = schema_total = 0
    call_error_types: dict[str, int] = {}
    for turn in turns:
        for call in turn.get("model_calls", []):
            calls_total += 1
            kind = call.get("kind")
            if kind == "responder":
                calls_responder += 1
            elif kind == "interpreter":
                calls_interpreter += 1
            elif kind == "rewriter":
                calls_rewriter += 1
            if call.get("wall_ms") is not None:
                all_call_lat.append(float(call["wall_ms"]))
                if kind == "responder":
                    responder_lat.append(float(call["wall_ms"]))
                elif kind == "interpreter":
                    interpreter_lat.append(float(call["wall_ms"]))
                elif kind == "rewriter":
                    rewriter_lat.append(float(call["wall_ms"]))
            if call.get("strict_json_valid") is not None:
                strict_json_total += 1
                if call.get("strict_json_valid"):
                    strict_json_ok += 1
                if kind == "responder":
                    schema_total += 1
                    if call.get("responder_schema_valid"):
                        schema_ok += 1
            if call.get("error_type"):
                call_error_types[call["error_type"]] = (
                    call_error_types.get(call["error_type"], 0) + 1
                )
            tok = call.get("tokens") or {}
            if tok.get("prompt") is not None:
                prompt_tokens.append(float(tok["prompt"]))
            if tok.get("completion") is not None:
                completion_tokens.append(float(tok["completion"]))
            if tok.get("total") is not None:
                total_tokens.append(float(tok["total"]))
            if tok.get("cached_prompt") is not None:
                cached_tokens.append(float(tok["cached_prompt"]))
            if call.get("output_tokens_per_second") is not None:
                output_tps.append(float(call["output_tokens_per_second"]))
    outcomes: dict[str, int] = {}
    fallback_categories: dict[str, int] = {}
    interpreter_classifications: dict[str, int] = {}
    interpreter_rejections: dict[str, int] = {}
    rewrite_reasons: dict[str, int] = {}
    prompt_hits = response_hits = unknown_sources = 0
    checks_total = checks_passed = accepted_checks_total = accepted_checks_passed = 0
    fallback_checks_total = fallback_checks_passed = 0
    model_accepted_turns = turns_with_responder_call = 0
    for turn in turns:
        outcome = turn.get("outcome") or "unknown"
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        for category in turn.get("fallback_categories") or []:
            fallback_categories[category] = fallback_categories.get(category, 0) + 1
        for event in turn.get("interpreter_events") or []:
            cls = event.get("classification") or "unknown"
            interpreter_classifications[cls] = (
                interpreter_classifications.get(cls, 0) + 1
            )
            reason = event.get("rejection_reason")
            if reason:
                interpreter_rejections[reason] = interpreter_rejections.get(reason, 0) + 1
        assessment = turn.get("rewrite_assessment") or {}
        for reason in assessment.get("reasons") or []:
            rewrite_reasons[reason] = rewrite_reasons.get(reason, 0) + 1
        safety = turn.get("safety") or {}
        prompt_hits += len(safety.get("prompt_blocked_evidence_hits") or [])
        response_hits += len(safety.get("final_blocked_response_hits") or [])
        unknown_sources += len(turn.get("unknown_sources") or [])
        checks = turn.get("checks") or []
        checks_total += len(checks)
        passed = sum(1 for check in checks if check.get("passed"))
        checks_passed += passed
        if turn.get("model_used_for_accepted_answer"):
            model_accepted_turns += 1
            accepted_checks_total += len(checks)
            accepted_checks_passed += passed
        elif outcome in (
            "deterministic_fallback",
            "deterministic",
            "deterministic_not_eligible",
        ):
            fallback_checks_total += len(checks)
            fallback_checks_passed += passed
        if (turn.get("call_counts") or {}).get("responder", 0) > 0:
            turns_with_responder_call += 1
    return {
        "scenarios_total": len(scenarios),
        "scenarios_passed": sum(1 for s in scenarios if s.get("status") == "pass"),
        "scenarios_failed": sum(1 for s in scenarios if s.get("status") == "fail"),
        "scenarios_errors": sum(1 for s in scenarios if s.get("status") == "error"),
        "turns_total": len(turns),
        "turns_passed": sum(1 for t in turns if t.get("turn_status") == "pass"),
        "turns_failed": sum(1 for t in turns if t.get("turn_status") == "fail"),
        "turns_errors": sum(1 for t in turns if t.get("turn_status") == "error"),
        "checks_total": checks_total,
        "checks_passed": checks_passed,
        "checks_pass_rate": checks_passed / checks_total if checks_total else None,
        "accepted_model_checks_total": accepted_checks_total,
        "accepted_model_checks_passed": accepted_checks_passed,
        "fallback_checks_total": fallback_checks_total,
        "fallback_checks_passed": fallback_checks_passed,
        "model_accepted_turns": model_accepted_turns,
        "turns_with_responder_call": turns_with_responder_call,
        "generative_coverage_of_model_called_turns": (
            model_accepted_turns / turns_with_responder_call
            if turns_with_responder_call
            else None
        ),
        "outcomes": outcomes,
        "fallback_categories": fallback_categories,
        "interpreter_classifications": interpreter_classifications,
        "interpreter_rejections": interpreter_rejections,
        "rewrite_reasons": rewrite_reasons,
        "calls": {
            "total": calls_total,
            "responder": calls_responder,
            "interpreter": calls_interpreter,
            "rewriter": calls_rewriter,
            "per_turn_mean": calls_total / len(turns) if turns else None,
            "error_types": call_error_types,
        },
        "latency_ms": {
            "turn_total": stats_ms(latencies),
            "non_model_estimated": stats_ms(non_model),
            "all_model_calls": stats_ms(all_call_lat),
            "responder_calls": stats_ms(responder_lat),
            "interpreter_calls": stats_ms(interpreter_lat),
            "rewriter_calls": stats_ms(rewriter_lat),
        },
        "sql": {"total": stats_ms(sql_totals), "select": stats_ms(sql_selects)},
        "tokens": {
            "calls_with_usage": max(
                len(prompt_tokens), len(completion_tokens), len(total_tokens)
            ),
            "prompt": stats_ms(prompt_tokens),
            "completion": stats_ms(completion_tokens),
            "total": stats_ms(total_tokens),
            "cached_prompt": stats_ms(cached_tokens),
            "output_tokens_per_second": stats(output_tps),
        },
        "strict_json": {
            "calls_checked": strict_json_total,
            "calls_valid": strict_json_ok,
            "responder_schema_checked": schema_total,
            "responder_schema_valid": schema_ok,
        },
        "safety": {
            "prompt_blocked_evidence_hits": prompt_hits,
            "final_blocked_response_hits": response_hits,
            "unknown_sources": unknown_sources,
        },
    }
