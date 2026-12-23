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


# --- Run 48: the judges refused the headline, both repairs were dropped, and the ledger said "repairs": [] ---

NEEDS = [
    {"answered_part": ["orchestration"], "statement": FACTS[0]["claim_text"], "root_id": "reb_a", "source": "job_posting", "ask": "Lead orchestration"},
    {"answered_part": ["agents into production"], "statement": FACTS[1]["claim_text"], "root_id": "reb_b", "source": "job_posting", "ask": "Move agents into production"},
]
FLAGGED = ["Knowledge Retrieval Architecture"]


def _segment(fact: str, text: str = "Production Retrieval Architecture") -> dict[str, Any]:
    return {"repaired_segments": [{"segment": 3, "text": text, "source_fact_ids": [fact], "statement_id": f"{fact}#1"}]}


def _ledger(tmp_path: Path) -> list[dict[str, Any]]:
    return json.loads((tmp_path / "section_repair_ledger.json").read_text(encoding="utf-8"))["repairs"]


def test_a_repair_citing_a_background_fact_is_told_so_and_the_second_try_can_succeed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    background = {"fact_id": "fact_background", "claim_text": "Shipped a production retrieval architecture for claims."}
    monkeypatch.setitem(globals(), "FACTS", [*FACTS, background])
    line, rows, prompts, judged = _run_rewrite(monkeypatch, tmp_path, [_segment("fact_background"), _segment("reb_b")], flagged=FLAGGED)
    assert '[fact_background] (background only: this section may not cite' in prompts[0] and "[reb_b] (background" not in prompts[0]
    assert 'CITABLE_FACT_IDS' in prompts[0] and '["reb_a", "reb_b", "reb_c"]' in prompts[0]
    assert "rests on fact_background, a fact this headline may not cite" in prompts[1]
    assert "declares no statement_id" not in prompts[1]
    assert len(judged) == 2 and "Production Retrieval Architecture" in line and _gate(line, rows)[0]
    assert [r["replaced_l2"] for r in _ledger(tmp_path)] == [False, True]


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        (None, "no usable reply"),
        (_segment("reb_b", "Knowledge Retrieval Architecture"), "changed none of the listed segments"),
        (_segment("reb_b", "Production Retrieval Architecture Serving Governed Enterprise Knowledge Teams"), "not a valid headline"),
        (_segment("reb_x"), "may not cite"),
    ],
)
def test_every_repair_try_that_fails_is_recorded_and_tried_once_more(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reply: Any, why: str) -> None:
    # In production a failed reply has no stand-in; under pytest the agent would fall back to a mock repair.
    monkeypatch.setattr(evra, "_mock_repair", lambda _sec, data, _diag: (dict(data), False, "llm_repair_unresolved"))
    line, _rows_out, prompts, judged = _run_rewrite(monkeypatch, tmp_path, [reply, reply], flagged=FLAGGED)
    assert line == DRAFT and judged == [DRAFT] and len(prompts) == 2
    assert why in prompts[1]
    repairs = _ledger(tmp_path)
    assert len(repairs) == 2 and not any(r["replaced_l2"] for r in repairs)
    assert all(why in json.dumps(r) for r in repairs)


def test_a_recovery_round_keeps_the_first_passs_repair_record(tmp_path: Path) -> None:
    from apps_rg.runtime.section_repair_ledger import KIND_REGEN_LLM, init_ledger, load_ledger, record_repair

    init_ledger(tmp_path, section_id="headline", run_id="first")
    record_repair(tmp_path, kind=KIND_REGEN_LLM, operation="headline_x1d_voice_repair", reason="refused before judging")
    init_ledger(tmp_path, section_id="headline", run_id="recovery")
    doc = load_ledger(tmp_path) or {}
    assert doc["repairs"] == [] and [r["run_id"] for r in doc["prior_runs"]] == ["first"]
    assert doc["prior_runs"][0]["repairs"][0]["reason"] == "refused before judging"


def test_the_need_a_headline_splits_across_two_segments_is_seen_before_judging() -> None:
    from apps_rg.runtime.c0.allocation.section_role_needs import needs_not_shown
    from apps_rg.runtime.judges.section_role_needs_block import render_judge_role_needs_block, render_writer_role_needs_block

    split = "Production AI Platform Leader | Decision Orchestration Systems | Agentic Software Delivery | Governed Knowledge Systems"
    shown = "Enterprise AI Transformation Leader | Multi-Agent Orchestration Systems | Production Agentic Architecture | Governed Decision Systems"
    assert needs_not_shown(split.split(" | "), NEEDS) == [2]
    assert needs_not_shown(shown.split(" | "), NEEDS) == []
    assert "split across two segments" in render_writer_role_needs_block("headline", NEEDS)
    assert "split across two segments" not in render_judge_role_needs_block("headline", NEEDS)


def _need_round(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, revised: str) -> tuple[dict[str, Any], bool, list[str]]:
    asked: list[str] = []

    def _writer(payload: dict[str, Any], **_kw: Any) -> Any:
        from types import SimpleNamespace

        asked.append(payload["messages"][-1]["content"])
        raw = json.dumps({"headline_line": revised, "claim_ledger": _rows(revised)})
        return SimpleNamespace(
            runtime_generation_status="REAL_LLM", raw_model_output=raw, provider_requested="p", provider_attempted=True,
            provider_available=True, model="m", exact_provider_error="", to_dict=lambda: {},
        )

    monkeypatch.setattr(loop, "_call_headline_generate_section", _writer)
    monkeypatch.setattr(loop, "headline_positioning_consumption_active", lambda _meta: True)
    monkeypatch.setattr(loop, "headline_graph_content_contract_active", lambda *_a: False)
    payload = {**PAYLOAD, "run_id": "r", "selected_fact_plan": {"section_id": "headline", "facts": FACTS, "section_role_needs": NEEDS}}
    _raw, parsed, _snap, accepted = loop.apply_headline_content_signal_repair(
        messages=[], provider_payload={}, raw_output="{}", parsed={"headline_line": NEED_MISSING, "claim_ledger": _rows(NEED_MISSING)},
        runtime_payload=payload, allowed_fact_ids=ALLOWED, artifact_dir=tmp_path, runtime_generation_status="REAL_LLM",
        prior_repair_provider_call_made=False, companion_nonempty=False, employer_names_lower=[],
    )
    return parsed or {}, accepted, asked


NEED_MISSING = "Production AI Platform Leader | Decision Orchestration Systems | Agentic Software Delivery | Governed Knowledge Systems"
NEED_SHOWN = "Enterprise AI Transformation Leader | Multi-Agent Orchestration Systems | Production Agentic Architecture | Runtime Governance Systems"


def test_a_missing_need_gets_one_revision_before_judging(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    parsed, accepted, asked = _need_round(monkeypatch, tmp_path, NEED_SHOWN)
    assert accepted and parsed["headline_line"] == NEED_SHOWN and len(asked) == 1
    assert "Need 2: the part to show is 'agents into production'" in asked[0] and "Need 1" not in asked[0]


def test_a_revision_that_still_lacks_the_need_keeps_the_draft(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    parsed, accepted, asked = _need_round(monkeypatch, tmp_path, NEED_MISSING.replace("Decision", "Workflow"))
    assert not accepted and parsed["headline_line"] == NEED_MISSING and len(asked) == 1


def test_a_recovery_round_leaves_a_missing_need_to_the_flagged_segment_repair(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("apps_rg.runtime.quality.recovery_base.recovery_source_dir", lambda _section: tmp_path)
    _parsed, accepted, asked = _need_round(monkeypatch, tmp_path, NEED_SHOWN)
    assert not accepted and asked == []


def test_a_recovery_round_repairs_the_judged_headline_and_records_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """From the refused first pass: recovery opens with the judged draft, repairs only the flagged segment, and has
    the result judged anew. The first pass's refused tries stay on record beside it."""
    from apps_rg.runtime.quality import recovery_base as rb
    from apps_rg.runtime.section_repair_ledger import init_ledger, load_ledger

    lane = tmp_path / "headline"
    lane.mkdir()
    monkeypatch.setattr(evra, "_mock_repair", lambda _sec, data, _diag: (dict(data), False, "llm_repair_unresolved"))
    init_ledger(lane, section_id="headline", run_id="first")
    line, *_ = _run_rewrite(monkeypatch, lane, [_segment("reb_x"), None], flagged=FLAGGED)
    assert line == DRAFT
    failed = {"evaluator_mode": "MODEL_BACKED", "pass": False, "provider_key": "slot1_judge"}
    for name, doc in {
        "parsed_output.json": {"headline_line": DRAFT, "claim_ledger": _rows(DRAFT)},
        "provider_response.json": {"runtime_generation_status": "REAL_LLM", "model": "writer-model"},
        "x1d_llm_judge_outputs.json": {"judges": [failed]},
    }.items():
        (lane / name).write_text(json.dumps(doc), encoding="utf-8")
    manifest = rb.write_recovery_base_manifest(tmp_path, rb.recovery_base_lanes({"headline": str(lane)}))
    monkeypatch.setenv(rb.RECOVERY_BASE_MANIFEST_ENV, str(manifest))
    opening = rb.recovered_opening_draft("headline", {"force_new_seed": True, "messages": [{"role": "user", "content": "Write"}]})
    assert opening is not None and json.loads(opening[0])["headline_line"] == DRAFT

    init_ledger(lane, section_id="headline", run_id="recovery")
    line, rows, prompts, judged = _run_rewrite(monkeypatch, lane, [_segment("reb_b")], flagged=FLAGGED)
    assert line == DRAFT.replace(FLAGGED[0], "Production Retrieval Architecture") and judged == [DRAFT, line]
    assert len(prompts) == 1 and _gate(line, rows)[0]
    doc = load_ledger(lane) or {}
    assert [r["replaced_l2"] for r in doc["repairs"]] == [True]
    assert [r["replaced_l2"] for r in doc["prior_runs"][0]["repairs"]] == [False, False]


def test_a_need_no_pillar_has_room_for_is_given_to_segment_one() -> None:
    """Run 48's need "agents into production" is all generic words: a pillar must add an operating noun and a
    specific word, four words in all. A repair opened on a pillar could never show it."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import headline_pillar_can_hold
    from apps_rg.runtime.judges.section_role_needs_block import (
        headline_needs_by_segment,
        render_judge_role_needs_block,
        render_writer_role_needs_block,
    )
    from apps_rg.runtime.quality.flagged_unit_repair import RepairUnit, omission_unit_id

    assert not headline_pillar_can_hold("agents into production")
    assert all(headline_pillar_can_hold(p) for p in ("orchestration", "claims software", "quality evaluation"))
    units = [RepairUnit("1", "Lead", ("reb_a", "reb_b")), RepairUnit("2", "X", ("reb_a",)), RepairUnit("3", "Y", ("reb_b",))]
    needs = headline_needs_by_segment(NEEDS)
    assert omission_unit_id(units, "OMISSION: need 1", needs) == "2"
    assert omission_unit_id(units, "OMISSION: need 2", needs) == "1"
    writer = render_writer_role_needs_block("headline", NEEDS)
    assert "Need 2 goes in segment 1" in writer and "Need 1 goes in segment 1" not in writer
    assert "goes in segment 1" not in render_judge_role_needs_block("headline", NEEDS)


def test_a_repair_that_drops_an_allocated_fact_is_told_which_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Run 48's best repair was refused with only an internal code: its changed segment no longer cited the one
    allocated fact that no other segment cites."""
    from apps_rg.runtime.sections import lane_perf_sync_helpers as helpers

    allocated = [
        {"claim_unit_id": "headline:skill:01", "root_id": "reb_a"},
        {"claim_unit_id": "headline:skill:02", "root_id": "reb_b"},
    ]
    real_gate = helpers.evaluate_final_headline_pre_judge_contract

    def _gate_needs_reb_b(**kw: Any) -> dict[str, Any]:
        gate = real_gate(**kw)
        if any("reb_b" in (r.get("source_fact_ids") or []) for r in kw["claim_ledger"] if r["claim_text"] != DRAFT.split(" | ")[0]):
            return gate
        return {**gate, "pass": False, "issues": [*gate["issues"], "x2:orphan_allocation_claim_units:headline:skill:02"]}

    monkeypatch.setattr(helpers, "extract_all_headline_graph_allocations", lambda *_a: allocated)
    monkeypatch.setattr(helpers, "evaluate_final_headline_pre_judge_contract", _gate_needs_reb_b)
    _line, _rows_out, prompts, _judged = _run_rewrite(
        monkeypatch, tmp_path, [_segment("reb_c", "Decision Governance"), _segment("reb_b")], flagged=FLAGGED
    )
    assert "no segment cites reb_b any more" in prompts[1] and "no segment cites reb_a" not in prompts[1]
