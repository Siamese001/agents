"""Every path that writes a headline carries the statement each pillar comes from.

Run 47 blocked a headline both judges scored 1.00: "declares no statement_id" on all three pillars. The
fact-id clean-up rebuilt each claim row without the declaration, and the rewrite made after judging never
asked for one. No model is called here; the writer's reply is a stub.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.judges.executive_summary_x1d import JudgeOutput
from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as evra
from apps_rg.runtime.sections import headline_lane as hl
from apps_rg.runtime.sections.headline_v2 import blind_judge_and_loop as loop
from apps_rg.runtime.sections.headline_v2.evidence_firewall import coerce_segment_claim_ledger_rows
from apps_rg.runtime.sections.lane_perf_sync_helpers import execute_headline_judges_with_final_display_gate
from apps_rg.runtime.validators.headline_x2 import (
    check_headline_pillar_statement_binding,
    repair_headline_segment_citations_for_grounding,
)

FACTS = [
    {"fact_id": "reb_a", "claim_text": "Built a multi-agent orchestration platform for regulated claims teams."},
    {"fact_id": "reb_b", "claim_text": "Ran a production retrieval architecture serving governed enterprise knowledge."},
    {"fact_id": "reb_c", "claim_text": "Owned decision governance with human approval of escalated cases."},
]
ALLOWED = {"reb_a", "reb_b", "reb_c"}
DRAFT = "Enterprise AI Transformation Leader | Claims Orchestration Platform | Knowledge Retrieval Architecture | Escalated Decision Governance"
REWRITE = "Enterprise AI Transformation Leader | Multi-Agent Orchestration Platform | Production Retrieval Architecture | Human Decision Governance"
PAYLOAD = {"selected_fact_plan": {"section_id": "headline", "facts": FACTS}, "jd_text": "Lead AI", "briefing": "", "target_company": ""}


def _rows(line: str, *, declare: bool = True) -> list[dict[str, Any]]:
    first, *pillars = line.split(" | ")
    rows: list[dict[str, Any]] = [{"claim_text": first, "source_fact_ids": sorted(ALLOWED)}]
    for seg, fact in zip(pillars, ("reb_a", "reb_b", "reb_c"), strict=True):
        rows.append({"claim_text": seg, "source_fact_ids": [fact], **({"statement_id": f"{fact}#1"} if declare else {})})
    return rows


def _gate(line: str, rows: list[dict[str, Any]]) -> tuple[bool, str | None]:
    ok, _observed, reason = check_headline_pillar_statement_binding(headline_line=line, claim_ledger=rows, allowed_fact_packet=FACTS)
    return ok, reason


def test_fact_id_clean_up_keeps_the_writers_declaration() -> None:
    parsed = hl.normalize_parsed_output(
        {"headline_line": DRAFT, "claim_ledger": _rows(DRAFT)},
        {**PAYLOAD, "proof_pool_metadata": {"proof_pool_type": "augmented_skills_graph"}},
        ALLOWED,
        DRAFT,
        allow_prose_mutation=False,
    )
    assert _gate(DRAFT, parsed["claim_ledger"]) == (True, None)


def test_fact_id_clean_up_never_invents_a_declaration() -> None:
    parsed = hl.normalize_parsed_output(
        {"headline_line": DRAFT, "claim_ledger": _rows(DRAFT, declare=False)},
        {**PAYLOAD, "proof_pool_metadata": {"proof_pool_type": "augmented_skills_graph"}},
        ALLOWED,
        DRAFT,
        allow_prose_mutation=False,
    )
    assert not any("statement_id" in row for row in parsed["claim_ledger"])
    assert _gate(DRAFT, parsed["claim_ledger"])[0] is False


def test_row_coercion_keeps_rows_already_written_for_a_segment() -> None:
    kept = coerce_segment_claim_ledger_rows(DRAFT, sorted(ALLOWED), _rows(DRAFT)[1:3])
    assert [r.get("statement_id") for r in kept] == ["reb_a#1", "reb_b#1", None]


def test_re_citation_keeps_the_declared_statements_fact() -> None:
    facts = [*FACTS, {"fact_id": "reb_d", "claim_text": "Shipped quantum telemetry mesh networks."}]
    rows = [{"claim_text": "Quantum Telemetry Mesh", "source_fact_ids": ["reb_a"], "statement_id": "reb_a#1"}]
    out, receipt = repair_headline_segment_citations_for_grounding(
        headline_line="Leader | Quantum Telemetry Mesh | X | Y", parsed_output={}, claim_ledger=rows, fallback_facts=facts
    )
    assert receipt["any_changed"] is True
    assert next(r for r in out if r["claim_text"] == "Quantum Telemetry Mesh")["source_fact_ids"] == ["reb_d", "reb_a"]


def _run_rewrite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, replies: list[dict[str, Any]], flagged: list[str] | None = None) -> tuple[str, list[dict[str, Any]], list[str], list[str]]:
    prompts: list[str] = []
    judged: list[str] = []
    answers = iter(replies)

    def _writer(_section: str, prompt: str, **_kw: Any) -> dict[str, Any]:
        prompts.append(prompt)
        return next(answers)

    def _judges(**kw: Any) -> list[JudgeOutput]:
        judged.append(kw["headline_line"])
        score = 0.6 if len(judged) == 1 else 1.0
        return [
            JudgeOutput(
                judge_id="j1", provider_name="judge", provider_key="slot1_judge", evaluator_mode="MODEL_BACKED",
                provider_status="MODEL_BACKED", model_name="m", provider_available=True, provider_blocked=False,
                exact_provider_error=None, score=score, normalized_score=score, threshold=0.8,
                normalized_threshold=0.8, pass_=score >= 0.8, findings=[] if score >= 0.8 else [f"pillar [GENERIC]: {seg}" for seg in flagged or DRAFT.split(" | ")[1:]],
            )
        ]

    monkeypatch.setattr(evra, "_call_llm_repair", _writer)
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setattr(
        "apps_rg.runtime.providers.ide_cli_generation.cli_drafting_unavailable_reason", lambda environ=None, claude_bin=None: ""
    )
    line, rows, *_ = execute_headline_judges_with_final_display_gate(
        headline_line=DRAFT, parsed={"headline_line": DRAFT, "claim_ledger": _rows(DRAFT)},
        parsed_for_x2={"headline_line": DRAFT}, claim_ledger=_rows(DRAFT), canon_doc={}, coverage={},
        allowed_fact_ids=ALLOWED, proof_pool_metadata=None, runtime_payload=PAYLOAD, judge_keys=["slot1_judge"],
        companion_context="", judge_mode="blocked_if_unavailable", judge_allowed_mock=False, artifact_dir=tmp_path,
        allowed_fact_packet=FACTS, target_title="Chief", target_company="Acme", word_min=hl.HEADLINE_WORD_MIN,
        word_max=hl.HEADLINE_WORD_MAX, word_count_fn=hl.headline_word_count, has_valid_prefix_fn=hl.has_valid_headline_prefix,
        clarity_report_fn=lambda _line: {"pass": True}, evaluate_grounding_fn=lambda **_kw: (True, {}, None),
        coerce_segment_ledger_fn=coerce_segment_claim_ledger_rows, recite_bundle_fn=hl.recite_canonical_segments_to_bundle_facts,
        repair_grounding_fn=repair_headline_segment_citations_for_grounding, normalize_ledger_fn=hl.normalize_headline_claim_ledger,
        build_canon_fn=hl.build_headline_canonical_claim_ledger_v2,
        build_coverage_fn=lambda *_a: {}, run_judges_fn=_judges,
        write_json_fn=lambda p, d: p.write_text(json.dumps(d), encoding="utf-8"),
    )
    return line, rows, prompts, judged


def test_rewrite_after_judging_asks_for_and_carries_the_declaration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    line, rows, prompts, _judged = _run_rewrite(monkeypatch, tmp_path, [{"repaired_headline": REWRITE, "claim_ledger": _rows(REWRITE)}])
    assert '"statement_id"' in prompts[0] and "reb_b#1: Ran a production retrieval" in prompts[0]
    assert line == REWRITE
    assert _gate(line, rows) == (True, None)


def test_only_the_flagged_segment_changes_when_the_writer_replaces_them_all(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    line, rows, prompts, judged = _run_rewrite(
        monkeypatch, tmp_path, [{"repaired_headline": REWRITE, "claim_ledger": _rows(REWRITE)}], flagged=["Knowledge Retrieval Architecture"]
    )
    expected = DRAFT.replace("Knowledge Retrieval Architecture", "Production Retrieval Architecture")
    assert judged == [DRAFT, expected] and line == expected and _gate(line, rows) == (True, None)
    assert "ONLY THESE SEGMENTS MAY CHANGE" in prompts[0] and "- segment 3:" in prompts[0] and "- segment 2:" not in prompts[0]


def test_a_reply_of_flagged_segments_alone_is_joined_to_the_judged_headline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    entry = {"segment": 3, "text": "Production Retrieval Architecture", "source_fact_ids": ["reb_b"], "statement_id": "reb_b#1"}
    line, rows, *_ = _run_rewrite(monkeypatch, tmp_path, [{"repaired_segments": [entry]}], flagged=["Knowledge Retrieval Architecture"])
    assert line == DRAFT.replace("Knowledge Retrieval Architecture", entry["text"]) and _gate(line, rows) == (True, None)


def test_rewrite_without_a_declaration_is_sent_back_and_never_accepted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bare = {"repaired_headline": REWRITE, "claim_ledger": _rows(REWRITE, declare=False)}
    line, rows, prompts, judged = _run_rewrite(monkeypatch, tmp_path, [bare, {"repaired_headline": REWRITE}])
    assert len(prompts) == 2 and "declares no statement_id" in prompts[1]
    assert judged == [DRAFT] and line == DRAFT and _gate(line, rows) == (True, None)


def test_every_bounded_writer_retry_states_the_declaration_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    class _Stop(RuntimeError):
        pass

    def _capture(payload: dict[str, Any], **_kw: Any) -> Any:
        seen.append(payload["messages"][-1]["content"])
        raise _Stop

    monkeypatch.setattr(loop, "_call_headline_generate_section", _capture)
    draft = {"headline_line": DRAFT, "claim_ledger": _rows(DRAFT)}
    common = {"companion_nonempty": False, "employer_names_lower": []}
    with pytest.raises(_Stop):
        loop.retry_provider_for_parse([], {}, "{", "bad")
    with pytest.raises(_Stop):
        loop.retry_headline_word_and_pipe([], {}, "{}", draft, PAYLOAD, ALLOWED, "r", **common)
    with pytest.raises(_Stop):
        loop.retry_headline_proof_shape([], {}, "{}", draft, PAYLOAD, ALLOWED, "r", **common)
    with pytest.raises(_Stop):
        loop.retry_headline_content_signal([], {}, "{}", draft, PAYLOAD, ALLOWED, **common)
    assert len(seen) == 4 and all("PILLAR STATEMENT" in prompt for prompt in seen)


def test_no_prompt_recommends_a_pillar_the_statement_gate_refuses() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import HEADLINE_PILLAR_STATEMENT_RULE
    from apps_rg.runtime.sections import headline_pa
    from apps_rg.runtime.validators.headline_x2 import pillar_names_something_specific

    assert not pillar_names_something_specific("Agentic Delivery Platforms")
    assert "made only of generic capability words" in HEADLINE_PILLAR_STATEMENT_RULE
    for root, phrase in headline_pa._ALLOCATION_ROOT_COMPACT_PHRASES.items():
        plan = {"allocation_assignments": [{"section_id": "headline", "claim_unit_id": "u", "root_id": root}]}
        shown = f"{root} -> '{phrase}'" in headline_pa._format_allocation_authority_block(plan)
        assert shown is pillar_names_something_specific(phrase), root
