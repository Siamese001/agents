"""apps-test-model: LAW. A lane can recover from a detail-ownership hit, and the check is no stricter than the engine.

1. The bullet pool selector drops a candidate that states a summary-owned detail (the lane's X2
   would fail it, and an X2 failure blocks the lane without reselection), using the same gate.
2. Every rewrite prompt names the detail: the role-episode critique keeps the gate's reason even
   past its message cap, and the narrative pre-judge rewrites carry the reason, not just the id.
3. The locked-copy check needs several shared 3-word phrases, so one generic phrase in a short
   sentence passes while the archived rewordings still fail.
4. A percentage compares exactly as the overlap engine does on final text (direction words count).
5. A malformed fingerprint row or an unloadable locked resume never breaks the allocation slice.
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation import detail_ownership as ownership_mod
from apps_rg.runtime.c0.allocation.detail_ownership import (
    DETAIL_OWNERSHIP_KEY,
    decide_detail_ownership,
    locked_copy_lines,
    section_detail_ownership,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID,
    LOCKED_COPY_MIN_SHARED_NGRAMS,
    ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    reserved_detail_gates,
    reserved_detail_rewrite_note,
)
from apps_rg.runtime.judges.bullet_pool_claude_selector import _selector_valid_bullet_paths
from apps_rg.runtime.quality.resume_details import ResumeDetail, details_for_fingerprint, stated_reserved_details
from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
from apps_rg.runtime.reasoning.employment_bullet_pool import build_employment_targeting_context

_REPO_ROOT = Path(__file__).resolve().parents[5]
_UNIFY_IDS = ("bul_unify_001", "bul_unify_002")
# Run c86948b164b1: the Unify pool offered this bullet while the summary owned the 35% figure.
_OWNED_35 = {"key": "num:35%", "context": ["reduc", "regulatory", "find"], "label": "35% (reduction regulatory findings)"}
_STATES_OWNED = "Cut regulatory findings 35% by instituting model-risk controls across banking AI rollouts."
_CLEAN = "Architected a governed agent runtime with policy-routed tools, cutting release review time 30%."


def _path(index: int, bullets: list[tuple[str, str]]) -> SelfConsistencyPath:
    return SelfConsistencyPath(
        path_index=index,
        temperature=0.7,
        runtime_generation_status="REAL_LLM",
        raw_output="{}",
        parsed={
            "bullets": [{"bullet_id": bid, "bullet_text": text, "source_fact_ids": [bid]} for bid, text in bullets],
            "claim_ledger": [],
        },
        parse_error="",
        provider_result=None,
    )


def _targeting(selected_fact_plan: dict[str, Any], allowed: tuple[str, ...] = _UNIFY_IDS) -> dict[str, Any]:
    payload = {"selected_fact_plan": selected_fact_plan, "allowed_fact_ids": list(allowed), "jd_text": "", "briefing": ""}
    return build_employment_targeting_context(payload, section_lane="unify_bullets")


def _owned_plan(details: list[dict[str, Any]]) -> dict[str, Any]:
    return {DETAIL_OWNERSHIP_KEY: {"section_id": "unify_bullets", "reserved_details": details}}


# --- 1. the selector drops candidates the lane's X2 would fail --------------------------------


def test_selector_drops_a_candidate_stating_a_summary_owned_detail_and_keeps_the_alternate() -> None:
    paths = [
        _path(0, [("bul_unify_001", _STATES_OWNED), ("bul_unify_002", _CLEAN)]),
        _path(1, [("bul_unify_001", "Instituted model-risk controls and automated compliance verification across banking AI rollouts, cutting audit preparation time 25%.")]),
    ]
    kept, receipt = _selector_valid_bullet_paths(paths, required_bullet_ids=_UNIFY_IDS, targeting_context=_targeting(_owned_plan([_OWNED_35])))

    assert receipt["reserved_detail_check"] is True
    assert [b["bullet_text"] for b in kept[0].parsed["bullets"]] == [_CLEAN]
    assert [b["bullet_id"] for b in kept[1].parsed["bullets"]] == ["bul_unify_001"]
    assert receipt["paths"][1]["rejections"] == []
    (drop,) = receipt["paths"][0]["rejections"]
    assert drop == {
        "bullet_id": "bul_unify_001",
        "reason": "states_summary_owned_detail",
        "gate_id": ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
        "details": ['"35% (reduction regulatory findings)"'],
    }
    # Same verdict as the lane's X2 gate on the same text.
    assert reserved_detail_gates(_STATES_OWNED, _owned_plan([_OWNED_35]))[0]["pass"] is False


def test_selector_reserved_check_runs_without_the_source_checks_and_stays_off_without_ownership() -> None:
    paths = [_path(0, [("bul_unify_001", _STATES_OWNED), ("bul_unify_002", _CLEAN)])]
    kept, receipt = _selector_valid_bullet_paths(paths, required_bullet_ids=_UNIFY_IDS, targeting_context=_targeting(_owned_plan([_OWNED_35]), allowed=()))
    assert receipt["strict"] is False and receipt["reserved_detail_check"] is True
    assert [b["bullet_id"] for b in kept[0].parsed["bullets"]] == ["bul_unify_002"]

    untouched, receipt = _selector_valid_bullet_paths(paths, required_bullet_ids=_UNIFY_IDS, targeting_context=_targeting({}, allowed=()))
    assert receipt["reserved_detail_check"] is False and untouched is paths


def test_real_allocation_slice_reaches_the_selector_filter() -> None:
    """Real ingress: C0 allocation -> slicer -> lane targeting context -> selector filter."""
    from apps_rg.runtime.c0.resume_graph_allocation import (
        build_whole_resume_graph_allocation,
        slice_section_plan_for_allocation,
    )

    bundle = build_whole_resume_graph_allocation(
        repo_root=_REPO_ROOT,
        target_role="Chief AI Officer",
        jd_text="Enterprise AI platform leadership for a regulated bank: model risk, agentic AI, governed data.",
    )
    plan = bundle["allocation_plan"]
    owned = None
    for section_id in ("unify_bullets", "ibm_bullets", "slalom_bullets", "insurtech_bullets", "ey_bullets", "early_career_bullets"):
        sliced = slice_section_plan_for_allocation(
            section_plan=bundle["section_plans"][section_id],
            allocation_plan=plan,
            final_evidence_contract=bundle["section_final_evidence_contracts"][section_id],
            section_id=section_id,
        )
        if sliced[DETAIL_OWNERSHIP_KEY]["reserved_details"]:
            owned = (section_id, sliced)
            break
    assert owned is not None, "the real allocation reserves no summary-owned detail for any bullet lane"
    section_id, sliced = owned
    label = sliced[DETAIL_OWNERSHIP_KEY]["reserved_details"][0]["label"]
    stating = f"Delivered {label.replace('(', '').replace(')', '')} across the regulated program."
    ids = (f"bul_{section_id.removesuffix('_bullets')}_001",)
    context = build_employment_targeting_context(
        {"selected_fact_plan": sliced, "allowed_fact_ids": list(ids), "jd_text": "", "briefing": ""},
        section_lane=section_id,
    )

    kept, receipt = _selector_valid_bullet_paths([_path(0, [(ids[0], stating)])], required_bullet_ids=ids, targeting_context=context)

    assert kept[0].parsed is None
    assert receipt["paths"][0]["rejections"][0]["reason"] == "states_summary_owned_detail"


# --- 2. rewrite prompts name the detail ------------------------------------------------------

_OWNED_GATE = {
    "gate_id": ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    "pass": False,
    "failure_reason": 'states detail(s) the executive summary owns: "zero red escalations"; drop them or describe the work in new words',
}


def test_role_episode_critique_keeps_the_detail_past_its_message_cap() -> None:
    from apps_rg.runtime.sections.role_episode.lane_generation import REWRITE_CRITIQUE_MAX_MESSAGES, rewrite_critique

    others = [{"gate_id": f"x2_other_{i}", "pass": False, "failure_reason": f"problem {i}"} for i in range(REWRITE_CRITIQUE_MAX_MESSAGES + 1)]
    critique = rewrite_critique([*others, _OWNED_GATE], [])

    assert critique.startswith(f"{ROLE_SECTION_RESERVED_DETAIL_GATE_ID}: states detail(s)")
    assert '"zero red escalations"' in critique
    assert critique.count("; ") <= REWRITE_CRITIQUE_MAX_MESSAGES + 1  # cap kept (the reason has one "; ")


def test_rewrite_note_carries_the_failed_gate_reason_only() -> None:
    note = reserved_detail_rewrite_note([{"gate_id": "x2_overlap_engine", "pass": False}, _OWNED_GATE])
    assert ROLE_SECTION_RESERVED_DETAIL_GATE_ID in note and '"zero red escalations"' in note
    assert reserved_detail_rewrite_note([{**_OWNED_GATE, "pass": True}]) == ""
    assert reserved_detail_rewrite_note([{"gate_id": EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID, "pass": False, "failure_reason": "x"}]).strip()


def test_unify_narrative_pre_judge_rewrite_prompt_names_the_detail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from apps_rg.runtime.sections.role_narrative_v2 import blind_judge_and_loop as loop

    sent: list[str] = []

    class _Blocked:
        runtime_generation_status = "BLOCKED_PROVIDER"
        raw_model_output = ""

    def _fake_provider(_name: str, payload: dict[str, Any], **_kw: Any) -> _Blocked:
        sent.append(payload["messages"][-1]["content"])
        return _Blocked()

    monkeypatch.setattr(loop, "call_section_model_provider", _fake_provider)
    loop.run_unify_narrative_v2_healing_loop(
        messages=[{"role": "user", "content": "write"}], provider_payload={"messages": []}, provider_name="anthropic",
        raw_output="{}", parsed={"narrative_sentence": "Led delivery with zero red escalations.", "claim_ledger": []},
        runtime_payload={"run_id": "t"}, artifact_dir=tmp_path, runtime_generation_status="REAL_LLM", companion_text="",
        judge_keys=[], judge_mode="blocked_if_unavailable", allowed_fact_packet=None, targeting_context=None,
        run_x2_fn=lambda _cp, _px2: [_OWNED_GATE],
    )

    assert len(sent) == 1 and '"zero red escalations"' in sent[0]


def test_ibm_narrative_pre_judge_rewrite_prompt_carries_the_gate_reasons() -> None:
    from apps_rg.runtime.sections.role_narrative_v2 import contract_emitter

    source = inspect.getsource(contract_emitter)
    assert "pre_x2_gates = _ibm_det_gates(" in source
    assert "DETERMINISTIC_X2_REVISION: the draft failed section invariants" in source
    assert "{reserved_detail_rewrite_note(pre_x2_gates)}" in source


# --- 3. locked-copy restatement needs several shared phrases ---------------------------------

# Archived summary sentences that reworded the locked early-career bullet (3-gram share 0.235 to 0.35).
_REWORDINGS = (
    "Grounds risk judgment in quantitative work that built stochastic capital models and high-performance valuation frameworks for scenario testing and economic capital adequacy.",
    "Grounds AI governance in quantitative rigor from building stochastic capital models and high-performance valuation frameworks for scenario testing and economic capital adequacy.",
    "Built stochastic capital models and high-performance valuation frameworks for economic capital adequacy, and carries that model-risk discipline into enterprise AI platforms.",
    "Grounds model-risk governance in stochastic capital modeling and high-performance valuation frameworks for scenario testing and economic capital adequacy.",
    "Grounds that governance in stochastic capital models and high-performance valuation frameworks built for scenario testing and economic capital adequacy.",
)
_SHORT_GENERIC = (
    "Technology executive building enterprise AI platforms.",
    "Executive who builds enterprise AI platforms.",
)


def _locked_summary_plan() -> dict[str, Any]:
    plan = {"assignments": [{"section_id": "executive_summary", "root_claim_text": "Stochastic capital models and HPC-based valuation frameworks for scenario testing and capital adequacy."}]}
    payload = decide_detail_ownership(plan, locked_lines=locked_copy_lines())["executive_summary"]
    assert len(payload["locked_copy_sentences"]) == 1
    return {DETAIL_OWNERSHIP_KEY: payload}


@pytest.mark.parametrize("sentence", _SHORT_GENERIC)
def test_one_generic_shared_phrase_in_a_short_sentence_passes(sentence: str) -> None:
    gate = reserved_detail_gates(sentence, _locked_summary_plan())[0]
    assert gate["pass"] is True, gate["failure_reason"]


@pytest.mark.parametrize("sentence", _REWORDINGS)
def test_archived_rewordings_of_locked_text_still_fail(sentence: str) -> None:
    gate = reserved_detail_gates(sentence, _locked_summary_plan())[0]
    assert gate["pass"] is False
    assert "restates locked resume wording" in gate["failure_reason"]
    assert LOCKED_COPY_MIN_SHARED_NGRAMS == 3


# --- 4. percentage contexts compare exactly as the overlap engine does ----------------------
# Dropping direction words ("reduction", "faster") would lose a real echo: run c86948b164b1's
# summary and Unify bullet stated the same compliance-submissions figure and shared only "faster".
_RUN_C869_SUMMARY = "Instituted model-risk controls and made compliance submissions 40% faster through LLM document intelligence."
_RUN_C869_UNIFY = "Delivered 40% faster regulatory compliance submissions via LLM document intelligence and stronger audit readiness."


def test_percentage_detail_matches_the_engine_comparison_on_final_text() -> None:
    from apps_rg.runtime.quality.overlap_engine import _percentage_contexts_collide
    from apps_rg.runtime.quality.text_units import extract_number_unit_contexts

    ((_, summary_ctx),) = extract_number_unit_contexts(_RUN_C869_SUMMARY)
    ((_, unify_ctx),) = extract_number_unit_contexts(_RUN_C869_UNIFY)
    assert set(summary_ctx) & set(unify_ctx) == {"faster"}
    assert _percentage_contexts_collide(summary_ctx, unify_ctx) is True

    (owned,) = [d for d in details_for_fingerprint(["num:40%"], [_RUN_C869_UNIFY])]
    assert stated_reserved_details(_RUN_C869_SUMMARY, [owned]) == [owned]
    assert ResumeDetail(key="num:40%", context=summary_ctx).same_detail(owned) is True


# --- 5. malformed rows and an unloadable locked resume -----------------------------------------


@pytest.mark.parametrize("tokens", [7, 3.5, True, "num:35%", {"num:35%": 1}, None])
def test_malformed_fingerprint_tokens_count_as_none(tokens: Any) -> None:
    assert details_for_fingerprint(tokens, ["35% reduction in regulatory findings"]) == []
    plan = {"assignments": [{"section_id": "unify_bullets", "metric_fingerprint_tokens": tokens, "metric_text": "35% reduction in regulatory findings"}]}
    assert decide_detail_ownership(plan)["executive_summary"]["reserved_details"] == []


def test_summary_slice_builds_without_locked_copy_and_records_why(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unreadable() -> tuple[str, ...]:
        raise FileNotFoundError("base resume missing")

    monkeypatch.setattr(ownership_mod, "locked_copy_lines", _unreadable)
    plan = {"assignments": [{"section_id": "unify_bullets", "metric_fingerprint_tokens": ["num:35%"], "metric_text": "35% reduction in regulatory findings"}]}

    payload = section_detail_ownership(plan, section_id="executive_summary")

    assert payload["locked_copy_status"] == "unavailable: FileNotFoundError: base resume missing"
    assert payload["locked_copy_sentences"] == []
    assert [d["label"] for d in payload["reserved_details"]] == ["35% (reduction regulatory findings)"]
