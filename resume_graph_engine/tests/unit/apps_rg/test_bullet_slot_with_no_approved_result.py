"""apps-test-model: LAW. A bullet slot with no approved result is asked for none, and every other slot still is.

One test, ``row_states_result``, decides the prompt's line, its exception, the candidate filter, the check, the
rewrite turn and the plan's receipt: the slot has a result when its prompt presents one as mandatory. A metric the
prompt calls "delivery detail" is none, whatever words it holds, and the check waives the result alone.
"""
from __future__ import annotations

import re
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation import bullet_result_preference as preference
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    bullet_metric_detail_note,
    bullet_resultless_slots_rule,
    bullet_sibling_figures_rule,
    resultless_bullet_slot_ids,
    row_states_result,
)
from apps_rg.runtime.judges.bullet_pool_claude_selector import _selection_prompt, _selector_valid_bullet_paths
from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
from apps_rg.runtime.reasoning.employment_bullet_pool import build_employment_targeting_context
from apps_rg.runtime.sections.ibm_bullets_pa import _legacy_i0 as ibm_i0
from apps_rg.runtime.sections.ibm_role_episode_evidence import PROMOTABLE_METRIC_OUTCOME_IDS, format_ibm_role_episode_evidence_pack
from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
from apps_rg.runtime.sections.role_episode.x2_gates import run_slalom_bullets_x2_gates
from apps_rg.runtime.sections.unify_bullets_pa import _legacy_i0 as unify_i0
from apps_rg.runtime.validators.bullet_quality_floor_x2 import check_experience_bullet_evidence_density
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


_CONTRACTS = "typed contracts for inter-agent communication, context handoffs, and workflow boundary validation"
_MIGRATION = "Architected orchestration protocols for a utility client, migrating legacy wrappers to LangGraph with typed handoff contracts."
_GUIDANCE = "Surface the slot's allocated verified graph metric_outcome_id (e.g., models reducing false alarms by 12%)."


@pytest.mark.parametrize(
    ("metric", "outcome", "states"),
    [
        # Counted before by one word: validation, revenue, scaling, traceability, adoption, availability.
        (_CONTRACTS, _MIGRATION, False),
        ("due diligence models that quantified integration costs and revenue opportunities", "", False),
        ("practice scaling for agent solutions", "Lead client delivery and practice scaling", False),
        ("data domains mapped through lineage and audit traceability", "Use only role_episode_bundle_id-bound evidence.", False),
        ("architecture workshops and adoption governance across a 20-member team", _GUIDANCE, False),
        ("high-availability service patterns for platforms", "Architected microservices across AWS and Databricks.", False),
        ("delivery for Fortune 500 clients", "", False),
        # Real results, with or without a digit.
        ("stress tests cut from weeks to hours with grid computing", "", True),
        ("28 carrier, internal audit, and regulator cloud-adoption objections resolved with control evidence", "", True),
        ("reusable accelerators", "Generated new licensing income, expanded gross margins, and grew the practice.", True),
        ("reusable accelerators", "Curated accelerators that compressed client adoption from months to weeks.", True),
        ("12% gross margin expansion", "", True),
    ],
)
def test_a_slot_has_a_result_exactly_when_its_prompt_presents_one(metric: str, outcome: str, states: bool) -> None:
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _allocated_proof_lines, _allocation_proof_entry

    row = {**_row("slalom_bullets", 1, result=False), "metric_text": metric, "root_claim_outcome": outcome}
    assert row_states_result(row) is states
    assert resultless_bullet_slot_ids({"assignments": [row]}) == (frozenset() if states else {"bul_slalom_001"})
    lines = "\n".join(_allocated_proof_lines(_allocation_proof_entry(row, metric_id_key="metric_outcome_id", metric_text_key="metric_text"), bullet_lane=True))
    assert ("MANDATORY" in lines) is states
    assert (bullet_metric_detail_note(slot_has_result=False) in lines) is not states


@pytest.mark.parametrize(
    ("metric", "metric_type", "states"),
    [
        ("expanded gross margins", "margin_outcome", True),
        ("twice the throughput", "commercial_outcome", True),
        ("12% gross margin expansion", "margin_outcome", True),
        ("expanded gross margins", "", False),
        # What was measured, not whether it is a result; and the words never decide.
        ("model-risk and audit findings remediated", "finding_remediation_count", False),
        (_CONTRACTS, "orchestration_metric", False),
        ("", "margin_outcome", False),
    ],
)
def test_an_approved_metric_typed_as_an_outcome_is_a_result_with_or_without_a_figure(metric: str, metric_type: str, states: bool) -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import executive_summary_claim_result
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _allocated_proof_lines, _allocation_proof_entry

    row = {**_row("slalom_bullets", 1, result=False), "metric_text": metric, "metric_type": metric_type, "root_claim_outcome": ""}
    assert row_states_result(row) is states
    lines = "\n".join(_allocated_proof_lines(_allocation_proof_entry(row, metric_id_key="metric_outcome_id", metric_text_key="metric_text"), bullet_lane=True))
    assert ("MANDATORY" in lines) is states
    if states:  # the one line never calls the slot's result a delivery detail as well
        assert "delivery detail" not in lines and executive_summary_claim_result(row) == metric


# Drafts the writer returned for this slot. The first two were refused in the live run of 12/23/2026 for keeping no
# word the check reads; the third kept "validation" by chance; the last claims an effect its evidence never states.
_HONEST = (
    "Architected and led production multi-agent orchestration for a Fortune 200 utility, moving execution from legacy Python wrappers to LangGraph and AWS Bedrock/AgentCore with typed contracts for agent communication, context handoffs and workflow checks.",
    "Architected and led production agentic AI delivery for enterprise accounts, including a Fortune 200 utility's multi-agent orchestration runtime that moved legacy wrappers to LangGraph and AWS Bedrock/AgentCore with typed agent-to-agent handoff contracts.",
    "Architected and led production agentic AI client delivery and agent-to-agent (A2A) multi-agent orchestration across enterprise accounts, with typed contracts for communication between agents, context handoffs, and workflow boundary validation.",
)


@pytest.mark.parametrize("text", _HONEST)
def test_an_honest_draft_passes_whether_or_not_it_keeps_the_word_the_check_reads(text: str) -> None:
    plan = _plan("slalom_bullets", False)
    plan["allocation_assignments"][0].update(metric_text=_CONTRACTS, root_claim_outcome=_MIGRATION)
    slots = resultless_bullet_slot_ids(plan)
    assert slots == {"bul_slalom_001"}
    assert check_experience_bullet_evidence_density("bul_slalom_001", text, resultless_slot_ids=slots).passed


def _ibm_sales_slot(*, resultless: bool) -> str:
    """The evidence block of a sales slot whose own $10M the plan withheld, because a sibling bullet states it."""
    root = "reb_ibm_revenue_sales_target_execution"
    fact = {"fact_id": "bul_ibm_002", "role_episode_bundle_id": root, "claim_text": "Ran quota-aligned solution cadence for cloud pursuits"}
    row = {"section_id": "ibm_bullets", "claim_unit_id": "ibm_bullets:bul_ibm_002", "root_id": root, "root_claim_text": fact["claim_text"]}
    plan = {"facts": [fact], "allocation_assignments": [row] if resultless else []}
    assert resultless_bullet_slot_ids(plan) == ({"bul_ibm_002"} if resultless else frozenset())
    return format_ibm_role_episode_evidence_pack({"selected_fact_plan": plan}, section_id="ibm_bullets")


def test_a_slot_told_it_has_no_result_is_never_also_told_to_state_one_in_words() -> None:
    pack = _ibm_sales_slot(resultless=True)
    assert "verified_result_without_figure" not in pack and "state this result in words" not in pack
    assert "graph_business_outcome: none approved for this slot" in pack
    assert "outcome-oriented" not in pack and "state none, and no number" in pack
    # A plan that says nothing about the slot's result still shows the result, without its figure.
    assert "verified_result_without_figure" in _ibm_sales_slot(resultless=False)


def test_a_gain_another_bullet_states_is_not_told_again_in_words() -> None:
    rule = bullet_resultless_slots_rule({"bul_ibm_002"})
    assert "reads as a second gain" in rule and "in words where" not in rule and "state that result" not in rule
    sibling = bullet_sibling_figures_rule([{"figure": "$10m", "claim_unit_id": "ibm_bullets:bul_ibm_005"}])
    assert "reads as a second gain" in sibling and "State this slot's own mandatory result without the figure" in sibling


def test_the_ibm_prompt_names_no_metric_that_is_not_approved() -> None:
    prompt = ibm_i0({"ibm_header": dict.fromkeys(("employer", "title", "location", "start_date", "end_date"), "x")})
    named = set(re.findall(r"\bmetric_ibm_\w+", prompt))
    assert named and named <= set(PROMOTABLE_METRIC_OUTCOME_IDS)


def test_the_plans_receipt_the_prompt_and_the_check_use_one_test() -> None:
    from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as vocab

    rows = _plan("slalom_bullets", True, False, False)["allocation_assignments"]
    _, receipt = preference.prefer_bullets_with_results(
        {"assignments": rows}, candidate_sets={}, slot_specs=[], solve=lambda specs, pools: {}, role_needs=lambda assignments: {}
    )
    named = {slot.rsplit(":", 1)[-1] for slot in receipt["slots_without_a_stated_result"]}
    assert resultless_bullet_slot_ids({"assignments": rows}) == named == {"bul_slalom_002", "bul_slalom_003"}
    assert preference.row_states_result is vocab.row_states_result
    # A row with no approved claim proves nothing about its slot: the whole rule holds.
    assert not resultless_bullet_slot_ids({"assignments": [{"section_id": "ey_bullets", "claim_unit_id": "bul_ey_001"}]})
