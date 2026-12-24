"""apps-test-model: LAW. A bullet slot with no approved result is asked for none, and every other slot still is.

Its own line told the writer to "use no result verb and state no effect", while the prompt's quality floor called
a bullet with no result invalid and the evidence-density check refused it. The plan's own test of a stated result
(``row_states_result``, the one its receipt uses) now decides all three, and the check waives the result alone.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation import bullet_result_preference as preference
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_metric_detail_note
from apps_rg.runtime.judges.bullet_pool_claude_selector import _selection_prompt, _selector_valid_bullet_paths
from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
from apps_rg.runtime.reasoning.employment_bullet_pool import build_employment_targeting_context
from apps_rg.runtime.sections.ibm_bullets_pa import _legacy_i0 as ibm_i0
from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
from apps_rg.runtime.sections.role_episode.x2_gates import run_slalom_bullets_x2_gates
from apps_rg.runtime.sections.unify_bullets_pa import _legacy_i0 as unify_i0
from apps_rg.runtime.validators.ibm_bullets_x2 import run_ibm_bullets_x2_gates
from apps_rg.runtime.validators.unify_bullets_x2 import run_unify_bullets_x2_gates

_ACRONYM = {"slalom_bullets": "slalom", "ibm_bullets": "ibm", "unify_bullets": "unify"}
_DETAIL = "governed write-custody gateway enforcing automated data integrity verification before atomic promotion"
# States the action, the scope and the named technology, and no result.
_NO_RESULT = "Architected an enterprise GraphRAG retrieval pipeline on AWS Bedrock with a governed write gateway for shared data."
_EXCEPTION = "NO APPROVED RESULT, only for"


def _slot(section_id: str, number: int) -> str:
    return f"bul_{_ACRONYM[section_id]}_00{number}"


def _row(section_id: str, number: int, *, result: bool) -> dict[str, Any]:
    return {
        "section_id": section_id,
        "claim_unit_id": f"{section_id}:{_slot(section_id, number)}",
        "root_id": f"reb_{number}",
        "root_claim_text": "Moved agents to a shared runtime" if result else "Architected GraphRAG retrieval pipelines",
        "root_claim_outcome": "Moved agents to a shared runtime, cutting latency by 45%." if result else "Designed a graph store.",
        "metric_outcome_id": f"metric_{number}",
        "metric_text": "45% lower agent latency" if result else _DETAIL,
    }


def _plan(section_id: str, *results: bool) -> dict[str, Any]:
    rows = [_row(section_id, number, result=result) for number, result in enumerate(results, start=1)]
    facts = [{"fact_id": _slot(section_id, n), "claim_text": row["root_claim_text"]} for n, row in enumerate(rows, start=1)]
    return {"allocation_assignments": rows, "facts": facts}


def _density(section_id: str, text: str, *, result: bool) -> bool:
    bid, plan = _slot(section_id, 1), _plan(section_id, result)
    bullets = [{"bullet_id": bid, "bullet_text": text, "source_fact_ids": [bid]}]
    if section_id == "slalom_bullets":
        l2 = {"bullets": bullets, "claim_ledger": [], "selected_fact_plan": plan}
        rows = [(g["gate_id"], g["pass"]) for g in run_slalom_bullets_x2_gates(l2=l2, allowed=[bid], runtime_generation_status="REAL_LLM")]
    else:
        run = run_ibm_bullets_x2_gates if section_id == "ibm_bullets" else run_unify_bullets_x2_gates
        gates = run(
            bullets=bullets, parsed_output={"bullets": bullets}, claim_ledger=[], allowed_fact_ids={bid}, jd_text="",
            runtime_generation_status="REAL_LLM", runtime_payload={"selected_fact_plan": plan}, proof_pool_metadata={"proof_pool_type": "augmented_skills_graph"},
        )
        rows = [(g.gate_id, g.pass_) for g in gates]
    (passed,) = [ok for gate_id, ok in rows if gate_id.endswith("bullet_evidence_density_required")]
    return bool(passed)


@pytest.mark.parametrize("section_id", sorted(_ACRONYM))
def test_the_check_waives_the_result_only_where_the_plan_has_none(section_id: str) -> None:
    assert _density(section_id, _NO_RESULT, result=False)
    assert not _density(section_id, _NO_RESULT, result=True)


@pytest.mark.parametrize("section_id", sorted(_ACRONYM))
@pytest.mark.parametrize(
    "text",
    [
        "Worked on an enterprise GraphRAG retrieval pipeline on AWS Bedrock.",  # no specific action
        "Directed teams across the whole company for years.",  # nothing named that was built
        "Built a framework on AWS Bedrock for shared data.",  # a capability by itself
    ],
)
def test_a_slot_with_no_result_still_needs_every_other_proof_element(section_id: str, text: str) -> None:
    assert not _density(section_id, text, result=False)


def _slalom_prompt(*results: bool) -> str:
    plan = _plan("slalom_bullets", *results)
    payload = {
        "selected_fact_plan": plan,
        "allowed_fact_ids": [f["fact_id"] for f in plan["facts"]],
        "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
    }
    return _compiled_prompt(_ROLE_LANES["slalom_bullets"], payload)


def test_the_prompt_names_only_the_slot_without_a_result_and_keeps_the_rule_for_the_rest() -> None:
    prompt = _slalom_prompt(True, False)
    (line,) = [line for line in prompt.splitlines() if _EXCEPTION in line]
    assert "bul_slalom_002" in line and "bul_slalom_001" not in line
    assert "with no result is invalid" in prompt
    assert prompt.count(bullet_metric_detail_note(slot_has_result=False)) == 1


def test_a_section_whose_slots_all_have_a_result_is_told_nothing_new() -> None:
    header = {"employer": "E", "title": "T", "location": "L", "start_date": "2020", "end_date": "2022"}
    assert _EXCEPTION not in _slalom_prompt(True, True)
    for build, key, section_id in ((unify_i0, "unify_header", "unify_bullets"), (ibm_i0, "ibm_header", "ibm_bullets")):
        ids = (_slot(section_id, 1), _slot(section_id, 2))
        both, one = (
            build({key: header, "selected_fact_plan": _plan(section_id, True, second)}, active_bullet_ids=ids) for second in (True, False)
        )
        assert _EXCEPTION not in both and f"{_EXCEPTION} {ids[1]}:" in one


def test_the_selector_keeps_the_candidate_the_check_accepts_and_its_model_never_sees_the_list() -> None:
    ids = ("bul_slalom_001", "bul_slalom_002")
    context = build_employment_targeting_context(
        {"selected_fact_plan": _plan("slalom_bullets", True, False), "allowed_fact_ids": list(ids), "jd_text": "", "briefing": ""},
        section_lane="slalom_bullets",
    )
    bullets = [{"bullet_id": bid, "bullet_text": _NO_RESULT, "source_fact_ids": [bid]} for bid in ids]
    path = SelfConsistencyPath(
        path_index=0, temperature=0.7, runtime_generation_status="REAL_LLM", raw_output="{}",
        parsed={"bullets": bullets, "claim_ledger": []}, parse_error="", provider_result=None,
    )
    kept, _receipt = _selector_valid_bullet_paths([path], required_bullet_ids=ids, targeting_context=context)
    assert [b["bullet_id"] for b in (kept[0].parsed or {})["bullets"]] == ["bul_slalom_002"]
    assert "slots_without_an_approved_result" in context
    prompt = _selection_prompt(section_id="slalom_bullets", slot_kind="bullets", pool_text="", required_bullet_ids=ids, targeting_context=context)
    assert "slots_without_an_approved_result" not in prompt


def test_the_plans_receipt_the_prompt_and_the_check_use_one_test() -> None:
    from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as vocab

    plan = {"assignments": _plan("slalom_bullets", True, False, False)["allocation_assignments"]}
    receipt = {slot.rsplit(":", 1)[-1] for slot in preference._resultless(plan)}
    assert vocab.resultless_bullet_slot_ids(plan) == receipt == {"bul_slalom_002", "bul_slalom_003"}
    assert preference.row_states_result is vocab.row_states_result
    # A row with no approved claim proves nothing about its slot: the whole rule holds.
    assert not vocab.resultless_bullet_slot_ids({"assignments": [{"section_id": "ey_bullets", "claim_unit_id": "bul_ey_001"}]})
