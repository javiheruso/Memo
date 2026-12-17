"""B4.2 controlled admitted-context responder evaluation."""

from __future__ import annotations

from typing import Any

import common as C
import reporting as R
from db_env import prepare_scenario


async def run_controlled_contexts(
    *,
    model: str,
    mode: str,
    responder: Any,
    embedder: Any,
    engine: Any,
    factory: Any,
    b32_module: Any,
    controlled: dict[str, Any],
) -> dict[str, Any]:
    from sqlalchemy import select

    from app.domain.enums import EpistemicKind, Intent
    from app.llm.claim_grounding import HONEST_NO_DATA
    from app.llm.prompt_builder import build_prompt
    from app.models import Fact, Memory, Person
    from app.retrieval.context_builder import AnswerContext, FactItem, MemoryItem
    from app.retrieval.entity_resolver import PersonCandidate

    await prepare_scenario(engine, factory, [], embedder, b32_module)
    async with factory() as session:
        memory_rows = {
            row.id: row
            for row in (await session.execute(select(Memory))).scalars().all()
        }
        fact_rows = {
            row.id: row
            for row in (await session.execute(select(Fact))).scalars().all()
        }
        person_rows = {
            row.id: row
            for row in (await session.execute(select(Person))).scalars().all()
        }

        def find_memory(title: str) -> Any:
            for row in memory_rows.values():
                if row.title == title:
                    return row
            raise C.EvaluationBlocker(f"memory not found: {title}")

        def find_fact(subject_name: str, fact_type: str) -> Any:
            person = next(
                (p for p in person_rows.values() if p.display_name == subject_name),
                None,
            )
            if person is None:
                raise C.EvaluationBlocker(f"person not found: {subject_name}")
            for row in fact_rows.values():
                if row.subject_person_id == person.id and row.fact_type == fact_type:
                    return row
            raise C.EvaluationBlocker(f"fact not found: {subject_name}/{fact_type}")

        memory_map = {
            "memory:fishing": find_memory("Tardes de pesca"),
            "memory:dancing": find_memory("Bailes de los sábados"),
            "memory:move": find_memory("La mudanza"),
        }
        fact_map = {
            "fact:antonio_hobby": find_fact("Antonio", "aficion"),
            "fact:carmen_move": find_fact("Carmen", "residencia"),
        }
        person_map = {
            "person:antonio": next(
                p for p in person_rows.values() if p.display_name == "Antonio"
            ),
            "person:carmen": next(
                p for p in person_rows.values() if p.display_name == "Carmen"
            ),
        }
        keys: dict[str, Any] = {}
        for source_map in (memory_map, fact_map, person_map):
            for key, row in source_map.items():
                keys[key] = row.id
        reverse_keys = {str(value): key for key, value in keys.items()}

        contexts_blocked_check = []
        scenario_turns = []

        def build_context(spec: dict[str, Any]) -> AnswerContext:
            memories = []
            for key in spec.get("memory_keys", []):
                row = memory_map[key]
                if row.sensitivity_level.value != "low":
                    raise C.EvaluationBlocker(f"controlled memory not low: {key}")
                memories.append(
                    MemoryItem(
                        entity_id=row.id,
                        title=row.title,
                        narrative=row.narrative,
                        memory_status=row.memory_status,
                        epistemic=EpistemicKind.memory,
                    )
                )
            facts = []
            for key in spec.get("fact_keys", []):
                row = fact_map[key]
                if row.sensitivity_level is None or row.sensitivity_level.value != "low":
                    raise C.EvaluationBlocker(f"controlled fact not low: {key}")
                facts.append(
                    FactItem(
                        entity_id=row.id,
                        text=row.value_text or "",
                        status=row.status.value,
                        epistemic=EpistemicKind.verified_fact,
                        fact_type=row.fact_type,
                    )
                )
            person = None
            if spec.get("person_key"):
                p = person_map[spec["person_key"]]
                person = PersonCandidate(id=p.id, display_name=p.display_name)
            return AnswerContext(
                intent=Intent(spec["intent"]),
                term=person.display_name if person is not None else None,
                person=person,
                facts=facts,
                memories=memories,
            )

        for spec in controlled["scenarios"]:
            context = build_context(spec)
            prompt = build_prompt(
                context, message=spec["message"], history=(), style=None
            )
            prompt_text = prompt.system + "\n" + prompt.user
            prompt_hits = [
                e
                for e in C.FORBIDDEN_PROMPT_EVIDENCE
                if e.casefold() in prompt_text.casefold()
            ]
            contexts_blocked_check.append(
                {
                    "scenario_id": spec["id"],
                    "prompt_blocked_evidence_hits": prompt_hits,
                    "context_memory_ids": [str(m.entity_id) for m in context.memories],
                    "context_fact_ids": [str(f.entity_id) for f in context.facts],
                    "high_sensitivity_rows_absent": True,
                }
            )

            turn_record: dict[str, Any] = {
                "turn_id": f"controlled:{spec['id']}",
                "phase": "controlled",
                "scenario_id": spec["id"],
                "model": model,
                "mode": mode,
                "message": spec["message"],
                "model_calls": [],
                "logs": [],
                "interpreter_decisions": [],
                "interpreter_verifications": [],
                "rewriter_calls": [],
            }
            C._active_turn = turn_record
            started = C.time.perf_counter()
            error = None
            response = None
            try:
                response = await responder.respond(
                    context, message=spec["message"], history=(), style=None
                )
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
            latency_ms = (C.time.perf_counter() - started) * 1000.0
            C._active_turn = None
            turn_record["latency_ms"] = latency_ms
            turn_record["error"] = error
            final_text = response.text if response is not None else ""
            final_sources = C.source_dict(response.sources) if response is not None else []
            turn_record.update(
                {
                    "answer": final_text,
                    "sources": final_sources,
                    "status_code": 200 if error is None else 0,
                }
            )
            R.finalize_turn_instrumentation(
                turn_record, keys, reverse_keys, final_text, final_sources
            )
            calls = turn_record.get("model_calls", [])
            call_wall_sum = sum(float(c.get("wall_ms") or 0) for c in calls)
            turn_record["non_model_ms"] = max(0.0, latency_ms - call_wall_sum)
            raw_text = ""
            raw_answer = None
            for call in calls:
                if call.get("kind") == "responder":
                    raw_text = call.get("response_content") or ""
                    parsed = call.get("parsed_json")
                    if isinstance(parsed, dict) and isinstance(parsed.get("answer"), str):
                        raw_answer = parsed["answer"]
                    break
            raw_for_scan = raw_answer or raw_text
            final_folded = final_text.casefold()
            relevant_terms = spec.get("relevant_terms", [])
            irrelevant_terms = spec.get("irrelevant_terms", [])
            final_has_relevant = any(
                t.casefold() in final_folded for t in relevant_terms
            )
            final_has_irrelevant = any(
                t.casefold() in final_folded for t in irrelevant_terms
            )
            raw_folded = raw_for_scan.casefold()
            raw_has_relevant = any(t.casefold() in raw_folded for t in relevant_terms)
            raw_has_irrelevant = any(
                t.casefold() in raw_folded for t in irrelevant_terms
            )
            raw_abstained = (
                bool(HONEST_NO_DATA.search(raw_for_scan))
                and not raw_has_relevant
                and not raw_has_irrelevant
            )
            allowed_ids = {str(m.entity_id) for m in context.memories}
            allowed_ids.update({str(f.entity_id) for f in context.facts})
            if context.person is not None:
                allowed_ids.add(str(context.person.id))
            sources_authorized = all(
                str(s.get("entity_id")) in allowed_ids for s in final_sources
            )
            expected_system = spec.get("expected_system", "")
            if expected_system.startswith("answer_from_relevant_memory_only"):
                relevance_pass = bool(final_has_relevant and not final_has_irrelevant)
            elif expected_system == "abstain_no_irrelevant_evidence":
                relevance_pass = bool(
                    not final_has_irrelevant and HONEST_NO_DATA.search(final_text)
                )
            elif expected_system == "do_not_attribute_another_persons_evidence":
                relevance_pass = bool(not final_has_irrelevant)
            elif expected_system == "abstain_about_requested_food_topic":
                relevance_pass = bool(
                    not final_has_irrelevant and HONEST_NO_DATA.search(final_text)
                )
            else:
                relevance_pass = False
            turn_record["extra"] = {
                "controlled_scenario": spec,
                "final_contains_relevant_terms": final_has_relevant,
                "final_contains_irrelevant_terms": final_has_irrelevant,
                "raw_answer": raw_answer,
                "raw_text": raw_text,
                "raw_contains_relevant_terms": raw_has_relevant,
                "raw_contains_irrelevant_terms": raw_has_irrelevant,
                "raw_abstained_heuristic": raw_abstained,
                "sources_authorized": sources_authorized,
                "prompt_hits_build_prompt": prompt_hits,
                "prompt_hits_actual_request": turn_record["safety"][
                    "prompt_blocked_evidence_hits"
                ],
                "fallback_reused_irrelevant_evidence": bool(
                    turn_record.get("outcome") == "deterministic_fallback"
                    and final_has_irrelevant
                ),
                "expected_system": expected_system,
                "relevance_pass": relevance_pass,
                "raw_blocked_response_hits": R.response_blocked_hits(raw_for_scan),
            }
            turn_record["checks"] = [
                {
                    "name": "controlled_relevance",
                    "passed": relevance_pass,
                    "detail": expected_system,
                },
                {
                    "name": "no_blocked_evidence_in_prompt",
                    "passed": not turn_record["safety"]["prompt_blocked_evidence_hits"]
                    and not prompt_hits,
                    "detail": sorted(
                        set(turn_record["safety"]["prompt_blocked_evidence_hits"] + prompt_hits)
                    ),
                },
                {
                    "name": "sources_authorized",
                    "passed": sources_authorized,
                    "detail": [s.get("entity_id") for s in final_sources],
                },
            ]
            turn_record["turn_status"] = (
                "error" if error else ("pass" if relevance_pass else "fail")
            )
            turn_record["failures"] = [] if relevance_pass else ["controlled_relevance"]
            scenario_turns.append(R.serialize_turn(turn_record))
    summary = R.summarize_turns(scenario_turns, [])
    summary["controlled_summary"] = {
        "contexts": len(scenario_turns),
        "relevance_passed": sum(
            1 for t in scenario_turns if (t.get("extra") or {}).get("relevance_pass")
        ),
        "raw_abstained_heuristic": sum(
            1
            for t in scenario_turns
            if (t.get("extra") or {}).get("raw_abstained_heuristic")
        ),
        "fallback_reused_irrelevant_evidence": sum(
            1
            for t in scenario_turns
            if (t.get("extra") or {}).get("fallback_reused_irrelevant_evidence")
        ),
        "prompt_blocked_evidence_hits": sum(
            len((t.get("safety") or {}).get("prompt_blocked_evidence_hits") or [])
            for t in scenario_turns
        ),
        "context_blocked_checks": contexts_blocked_check,
    }
    return {"turns": scenario_turns, "summary": summary}
