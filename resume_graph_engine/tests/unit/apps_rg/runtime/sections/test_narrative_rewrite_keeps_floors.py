"""A narrative rewrite keeps the deterministic floors the draft already met, and a rejected one leaves no trace."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import DETAIL_OWNERSHIP_KEY
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    NARRATIVE_AUTHORITY_SIGNALS,
    NARRATIVE_STRONG_VERBS,
    ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    reserved_detail_gates,
)
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.validators.narrative_quality_x2 import (
    check_narrative_seniority_floor,
    narrative_rewrite_floor_statement,
)

_SENIORITY_REASON = "Seniority floor failed: no_authority_scope_signal."
_OVERLAP_REASON = "Signature term 'devsecops' repeated across the narrative and a companion bullet."


def _ledger_json(sentence: str) -> str:
    return json.dumps({"narrative_sentence": sentence, "claim_ledger": [{"claim_text": sentence, "source_fact_ids": ["bul_ibm_001"]}]})


def _provider(raw: str) -> ProviderResult:
    return ProviderResult(
        provider_requested="claude_cli", provider_attempted=True, provider_available=True, exact_provider_error=None,
        runtime_generation_status="REAL_LLM", model="claude-sonnet-5-5", raw_model_output=raw, provider_response={},
    )


def _fake_gates(**kw: Any) -> list[Any]:
    """Overlap fails on a shared signature term; seniority reads the real gate, so the test tracks its vocabulary."""
    narrative = str(kw.get("narrative_sentence") or "")
    rows: list[dict[str, Any]] = []
    if "DevSecOps" in narrative:
        rows.append({"gate_id": "x2_overlap_engine", "pass": False, "failure_reason": _OVERLAP_REASON})
    if not check_narrative_seniority_floor(narrative).passed:
        rows.append({"gate_id": "x2_narrative_seniority_floor", "pass": False, "failure_reason": _SENIORITY_REASON})
    rows = rows or [{"gate_id": "x2_ibm_narrative_exactly_one_sentence", "pass": True, "failure_reason": None}]
    return [SimpleNamespace(to_dict=lambda r=r: dict(r)) for r in rows]


def _run_ibm_lane(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, draft: str, rewrites: list[str], gates: Any = _fake_gates) -> list[list[dict[str, str]]]:
    from apps_rg.runtime.sections import ibm_narrative_lane as il
    from apps_rg.runtime.sections.role_narrative_v2 import contract_emitter as ine

    facts = [{"fact_id": "bul_ibm_001", "claim_text": "Led cloud platform modernization at IBM."}]
    pool = SimpleNamespace(
        bullet_rows=facts, allowed_fact_ids={"bul_ibm_001"}, selected_fact_plan={"facts": facts}, proof_pool_metadata={},
        proof_pool_digest="dig", proof_pool_ref="ref", proof_source="augmented_skills_graph", broad_skills_ledger_ref="",
        broad_skills_ledger_digest="", broad_skills_ledger_present=False, srfs_ref="", srfs_present=False,
        base_resume_override_used=False, base_resume_fallback_used=False, targeting_inputs_used={}, section="ibm_narrative",
    )
    base = {"candidate_name": "Candidate", "facts": {"employment": [{"employer": "IBM", "title": "Partner", "bullets": [{"bullet_id": "bul_ibm_001", "text": "Led cloud platform modernization."}]}]}}
    monkeypatch.setattr(ine, "load_section_proof_for_lane", lambda **_k: (pool, base, tmp_path / "base.json", "bh", None))
    monkeypatch.setattr(ine, "rel_posix", lambda *_a, **_k: "artifacts/test/ibm_narr")
    monkeypatch.setattr(ine, "apply_proof_pool_to_usage_ledger", lambda doc, _p: doc)
    monkeypatch.setattr(ine, "load_companion_bullets_context", lambda *_a, **_k: {"status": "ACCEPTED_FINALIZED", "text": "- bul_ibm_001: Engineered DevSecOps release pipelines."})
    monkeypatch.setattr(ine, "resolve_effective_lane_l2_path", lambda *_a, **_k: None)

    def _fake_wire_fec(**kw: Any) -> None:
        if isinstance(rp := kw.get("runtime_payload"), dict):
            rp["canonical_evidence_set_digest"] = rp["fec_allowed_fact_ids_digest"] = "dig_1"

    monkeypatch.setattr(ine, "wire_spine_c0_fec_or_block", _fake_wire_fec)
    monkeypatch.setattr("apps_rg.runtime.sections.upstream_evidence_block.wire_spine_c0_fec_or_block", _fake_wire_fec)
    monkeypatch.setattr(ine, "compile_narrative_v2_prompt", lambda *_a, **_k: SimpleNamespace(
        section_id="ibm_narrative", apps_rg_prompt_template_ref="ref",
        artifact=SimpleNamespace(template_id="tpl", prompt_hash="ph", slot_count=1, messages=[{"role": "user", "content": "u"}]),
    ))
    monkeypatch.setattr(ine, "run_ibm_narrative_judge_credentials_preflight", lambda *_a, **_k: {"preflight_blocked": False})
    for name in ("prepare_section_l2_before_provider", "finalize_section_l2_after_output", "finalize_section_runtime_exhaust_before_l6", "gate_section_l6_shadow_after_exhaust", "finalize_runtime_proof_run"):
        monkeypatch.setattr(ine, name, lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.section_l2_lane_integration.prepare_section_l2_before_provider", lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.section_l2_lane_integration.finalize_section_l2_after_output", lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.section_runtime_exhaust_lane_integration.finalize_section_runtime_exhaust_before_l6", lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.section_runtime_exhaust_lane_integration.gate_section_l6_shadow_after_exhaust", lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.spine.exit_lane_hooks.finalize_section_exit_after_l2", lambda *_a, **_k: None)
    monkeypatch.setattr(ine, "call_section_model_provider", lambda *_a, **_k: _provider(_ledger_json(draft)))
    rewrite_turns: list[list[dict[str, str]]] = []
    queue = [_provider(_ledger_json(s)) for s in rewrites]

    def _fake_generate_section(payload: dict[str, Any], **_k: Any) -> ProviderResult:
        rewrite_turns.append(list(payload["messages"]))
        return queue.pop(0)

    monkeypatch.setattr(ine, "generate_section", _fake_generate_section)
    monkeypatch.setattr(ine, "run_ibm_narrative_x2_gates", gates)
    monkeypatch.setattr(ine, "run_ibm_narrative_judges", lambda **_kw: [])
    il.run_ibm_narrative_lane_execution(
        SimpleNamespace(
            provider="claude_cli", temperature=0.35, target_title="Chief AI Officer", target_company="Target", jd_text="JD",
            briefing="Brief", base_resume="", mock_judges=False, allow_non_allow_exit_zero=False, allow_test_mock_judges=False,
            allow_test_mock_provider=False, x1d_judges="slot1_judge",
        ),
        artifact_dir_override=tmp_path,
        print_output=False,
    )
    return rewrite_turns


def test_floor_statement_names_every_word_the_seniority_gate_reads() -> None:
    statement = narrative_rewrite_floor_statement(max_words=58, max_chars=360)
    assert all(word in statement for word in NARRATIVE_AUTHORITY_SIGNALS)
    assert all(verb in statement for verb in NARRATIVE_STRONG_VERBS)
    assert "58 words and 360 characters" in statement
    assert "characters" not in narrative_rewrite_floor_statement()
    # The run's rejected rewrite: a strong verb, but no authority scope word, so the gate refuses it.
    rejected = "Steered AWS cloud modernization at IBM for large lenders and insurers, establishing ML risk analytics."
    assert check_narrative_seniority_floor(rejected).signals == ["no_authority_scope_signal"]


def test_ibm_rewrite_states_the_floors_and_gets_one_follow_up_for_a_gate_it_broke(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    draft = "Steered regulated DevSecOps platform delivery at IBM, establishing lineage."
    broke_seniority = "Steered cloud modernization at IBM, establishing lineage."
    fixed = "Steered cloud platform modernization at IBM, establishing lineage."
    turns = _run_ibm_lane(monkeypatch, tmp_path, draft, [broke_seniority, fixed])

    assert len(turns) == 2
    first_ask, follow_up = turns[0][-1]["content"], turns[1][-1]["content"]
    assert f"x2_overlap_engine: {_OVERLAP_REASON}" in first_ask
    assert "authority scope word" in first_ask and "platform" in first_ask
    assert follow_up.startswith("X2_REVISION:") and f"x2_narrative_seniority_floor: {_SENIORITY_REASON}" in follow_up
    assert (tmp_path / "ibm_narrative_output.txt").read_text(encoding="utf-8").strip() == fixed
    receipt = json.loads((tmp_path / "ibm_narrative_prejudge_rewrite_receipt.json").read_text(encoding="utf-8"))
    assert receipt["accepted"] is True
    assert [t["failed_gates"] for t in receipt["turns"]] == [["x2_narrative_seniority_floor"], []]


def test_rejected_ibm_rewrite_leaves_the_draft_in_every_lane_artifact(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    draft = "Steered regulated DevSecOps platform delivery at IBM, establishing lineage."
    still_broken = "Steered cloud modernization at IBM, establishing lineage."
    turns = _run_ibm_lane(monkeypatch, tmp_path, draft, [still_broken, still_broken])

    assert len(turns) == 2
    assert (tmp_path / "ibm_narrative_output.txt").read_text(encoding="utf-8").strip() == draft
    assert json.loads((tmp_path / "raw_model_output.txt").read_text(encoding="utf-8"))["narrative_sentence"] == draft
    assert json.loads((tmp_path / "parsed_output.json").read_text(encoding="utf-8"))["parsed"]["narrative_sentence"] == draft
    receipt = json.loads((tmp_path / "ibm_narrative_prejudge_rewrite_receipt.json").read_text(encoding="utf-8"))
    assert receipt["accepted"] is False and len(receipt["turns"]) == 2


def test_ibm_narrative_pre_judge_rewrite_prompt_carries_the_gate_reasons(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The rewrite asks name the summary-owned detail the real gate found, not just the gate id."""
    owned = {"key": "num:35%", "context": ["reduc", "regulatory", "find"], "label": "35% (reduction regulatory findings)"}
    plan = {DETAIL_OWNERSHIP_KEY: {"section_id": "ibm_narrative", "reserved_details": [owned]}}

    def _reserved_detail_gates(**kw: Any) -> list[Any]:
        return [SimpleNamespace(to_dict=lambda r=r: dict(r)) for r in reserved_detail_gates(str(kw.get("narrative_sentence") or ""), plan)]

    states_owned = "Steered platform modernization at IBM, establishing controls that cut regulatory findings 35%."
    clean = "Steered cloud platform modernization at IBM, establishing lineage."
    turns = _run_ibm_lane(monkeypatch, tmp_path, states_owned, [states_owned, clean], gates=_reserved_detail_gates)

    (gate,) = reserved_detail_gates(states_owned, plan)
    assert gate["pass"] is False and '"35% (reduction regulatory findings)"' in gate["failure_reason"]
    reason = f"{ROLE_SECTION_RESERVED_DETAIL_GATE_ID}: {gate['failure_reason']}"
    assert len(turns) == 2
    first_ask, follow_up = turns[0][-1]["content"], turns[1][-1]["content"]
    assert first_ask.startswith("DETERMINISTIC_X2_REVISION:") and reason in first_ask
    assert follow_up.startswith("X2_REVISION:") and reason in follow_up
    receipt = json.loads((tmp_path / "ibm_narrative_prejudge_rewrite_receipt.json").read_text(encoding="utf-8"))
    assert receipt["initial_failed_gates"] == [ROLE_SECTION_RESERVED_DETAIL_GATE_ID] and receipt["accepted"] is True
    assert (tmp_path / "ibm_narrative_output.txt").read_text(encoding="utf-8").strip() == clean
