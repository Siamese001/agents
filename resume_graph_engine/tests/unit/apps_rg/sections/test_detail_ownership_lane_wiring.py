"""apps-test-model: LAW. Every role-section writer and its X2 read the same detail-ownership slice.

A role section must not state a detail the executive summary owns (for example the summary's
allocated "zero red escalations", which a Slalom bullet restated from its own root prose in five
of nine archived runs). Each lane reads the decision from its C0 slice: role-episode lanes and the
Unify/IBM bullet lanes from ``selected_fact_plan``, the Unify/IBM narrative lanes from
``proof_pool_metadata.selected_graph_evidence_plan`` (their ``selected_fact_plan`` is rebuilt).
The prompt names the detail and the X2 gate fails a draft that states it.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import DETAIL_OWNERSHIP_KEY
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import ROLE_SECTION_RESERVED_DETAIL_GATE_ID
from apps_rg.runtime.sections.ibm_bullets_pa import _legacy_i0 as ibm_bullets_i0
from apps_rg.runtime.sections.ibm_narrative_pa import _i0_from_spec as ibm_narrative_i0
from apps_rg.runtime.sections.role_episode_lane import _ROLE_LANES, _compiled_prompt, run_role_episode_x2_gates
from apps_rg.runtime.sections.unify_bullets_pa import _legacy_i0 as unify_bullets_i0
from apps_rg.runtime.sections.unify_narrative_pa import _legacy_i0 as unify_narrative_i0
from apps_rg.runtime.validators.ibm_bullets_x2 import run_ibm_bullets_x2_gates
from apps_rg.runtime.validators.ibm_narrative_x2 import run_ibm_narrative_x2_gates
from apps_rg.runtime.validators.unify_bullets_x2 import run_unify_bullets_x2_gates
from apps_rg.runtime.validators.unify_narrative_x2 import run_unify_narrative_x2_gates

_BLOCK = "<DETAILS_OWNED_BY_EXECUTIVE_SUMMARY>"
_STATING = "Moved fragmented pilots into governed production with zero red escalations across regulated programs."
_CLEAN = "Moved fragmented pilots into governed production across regulated programs."


def _ownership(section_id: str) -> dict[str, Any]:
    return {
        "section_id": section_id,
        "reserved_details": [
            {
                "key": "zero:red escalations",
                "context": [],
                "label": "zero red escalations",
                "owner_section_id": "executive_summary",
                "rule": "allocated_to_summary",
            }
        ],
    }


def _plan(section_id: str, fact_id: str, *, owned: bool = True) -> dict[str, Any]:
    plan: dict[str, Any] = {"facts": [{"fact_id": fact_id, "claim_text": "Governed production delivery."}]}
    if owned:
        plan[DETAIL_OWNERSHIP_KEY] = _ownership(section_id)
    return plan


def _proof_meta(**extra: Any) -> dict[str, Any]:
    """Product proof-pool metadata (evidence authority) plus the lane's C0 slice where it lives."""
    from apps_rg.runtime.product_evidence_authority import build_evidence_authority

    meta: dict[str, Any] = {
        "proof_pool_type": "augmented_skills_graph",
        "graph_ref": "apps_rg/fact_inventory/master_skills_arsenal_ledger.json",
        "skills_authority_status": "PASS",
    }
    meta["evidence_authority"] = build_evidence_authority(
        graph_ref=str(meta["graph_ref"]),
        ledger_ref="apps_rg/fact_inventory/candidate_fact_ledger.json",
        skills_authority_status="PASS",
    )
    return {**meta, **extra}


def _assert_role_gate(gates: list[Any], *, passed: bool) -> None:
    rows = [g if isinstance(g, dict) else g.to_dict() for g in gates]
    gate = next(g for g in rows if g["gate_id"] == ROLE_SECTION_RESERVED_DETAIL_GATE_ID)
    assert gate["pass"] is passed
    if not passed:
        assert '"zero red escalations"' in gate["failure_reason"]


_ROLE_EPISODE_SECTIONS = sorted(_ROLE_LANES)


@pytest.mark.parametrize("section_id", _ROLE_EPISODE_SECTIONS)
def test_role_episode_prompt_names_the_summary_owned_detail(section_id: str) -> None:
    payload = {"run_id": "t", "selected_fact_plan": _plan(section_id, "bul_x_001")}

    prompt = _compiled_prompt(_ROLE_LANES[section_id], payload)
    assert _BLOCK in prompt and '"zero red escalations"' in prompt
    assert _BLOCK not in _compiled_prompt(_ROLE_LANES[section_id], {**payload, "selected_fact_plan": _plan(section_id, "bul_x_001", owned=False)})


@pytest.mark.parametrize("section_id", _ROLE_EPISODE_SECTIONS)
def test_role_episode_x2_fails_on_the_summary_owned_detail(section_id: str) -> None:
    cfg = _ROLE_LANES[section_id]

    def _l2(text: str) -> dict[str, Any]:
        l2: dict[str, Any] = {"selected_fact_plan": _plan(section_id, "bul_x_001"), "claim_ledger": [{"claim_text": text, "source_fact_ids": ["bul_x_001"]}]}
        if cfg.is_bullet_lane:
            l2["bullets"] = [{"bullet_id": "bul_x_001", "bullet_text": text, "source_fact_ids": ["bul_x_001"]}]
        else:
            l2["narrative_sentence"] = text
        return l2

    for text, passed in ((_STATING, False), (_CLEAN, True)):
        gates = run_role_episode_x2_gates(section_id=section_id, l2=_l2(text), allowed=["bul_x_001"], runtime_generation_status="REAL_LLM")
        _assert_role_gate(gates, passed=passed)


def _unify_header() -> dict[str, str]:
    return {"employer": "Unify Consulting", "title": "SVP Engineering", "location": "Boca Raton, FL", "start_date": "2023-02", "end_date": "present"}


def _ibm_header() -> dict[str, str]:
    return {"employer": "IBM", "title": "Partner", "location": "Edgewater, NJ", "start_date": "2017-04", "end_date": "2022-10"}


def test_unify_and_ibm_bullet_prompts_name_the_summary_owned_detail() -> None:
    unify = {"unify_header": _unify_header(), "selected_fact_plan": _plan("unify_bullets", "bul_unify_001")}
    ibm = {"ibm_header": _ibm_header(), "selected_fact_plan": _plan("ibm_bullets", "bul_ibm_001")}

    for body in (unify_bullets_i0(unify), ibm_bullets_i0(ibm)):
        assert _BLOCK in body and '"zero red escalations"' in body
    assert _BLOCK not in unify_bullets_i0({**unify, "selected_fact_plan": _plan("unify_bullets", "bul_unify_001", owned=False)})
    assert _BLOCK not in ibm_bullets_i0({**ibm, "selected_fact_plan": _plan("ibm_bullets", "bul_ibm_001", owned=False)})


@pytest.mark.parametrize(
    ("run_x2", "section_id", "bullet_id"),
    [(run_unify_bullets_x2_gates, "unify_bullets", "bul_unify_001"), (run_ibm_bullets_x2_gates, "ibm_bullets", "bul_ibm_001")],
)
def test_unify_and_ibm_bullet_x2_fail_on_the_summary_owned_detail(run_x2: Any, section_id: str, bullet_id: str) -> None:
    for text, passed in ((_STATING, False), (_CLEAN, True)):
        bullets = [{"bullet_id": bullet_id, "bullet_text": text, "source_fact_ids": [bullet_id]}]
        gates = run_x2(
            bullets=bullets,
            parsed_output={"bullets": bullets},
            claim_ledger=[],
            allowed_fact_ids={bullet_id},
            jd_text="",
            runtime_generation_status="REAL_LLM",
            runtime_payload={"selected_fact_plan": _plan(section_id, bullet_id)},
            proof_pool_metadata=_proof_meta(),
        )
        _assert_role_gate(gates, passed=passed)


def test_unify_and_ibm_narrative_prompts_read_the_c0_slice_from_proof_pool_metadata() -> None:
    def _meta(section_id: str, owned: bool = True) -> dict[str, Any]:
        return {"selected_graph_evidence_plan": _plan(section_id, "bul_x_001", owned=owned)}

    unify = {"unify_header": _unify_header(), "proof_pool_metadata": _meta("unify_narrative")}
    ibm = {"ibm_header": _ibm_header(), "allowed_fact_ids": ["bul_ibm_001"], "proof_pool_metadata": _meta("ibm_narrative")}

    for body in (unify_narrative_i0(unify), ibm_narrative_i0(ibm, "")):
        assert _BLOCK in body and '"zero red escalations"' in body
    assert _BLOCK not in unify_narrative_i0({**unify, "proof_pool_metadata": _meta("unify_narrative", owned=False)})
    assert _BLOCK not in ibm_narrative_i0({**ibm, "proof_pool_metadata": _meta("ibm_narrative", owned=False)}, "")


def test_unify_narrative_x2_fails_on_the_summary_owned_detail() -> None:
    for text, passed in ((_STATING, False), (_CLEAN, True)):
        gates = run_unify_narrative_x2_gates(
            narrative_sentence=text,
            parsed_output={"narrative_sentence": text, "claim_ledger": []},
            claim_ledger=[],
            jd_text="",
            runtime_generation_status="REAL_LLM",
            companion_bullet_texts=[],
            proof_pool_metadata=_proof_meta(selected_graph_evidence_plan=_plan("unify_narrative", "bul_unify_001")),
        )
        _assert_role_gate(gates, passed=passed)


def test_ibm_narrative_x2_fails_on_the_summary_owned_detail() -> None:
    for text, passed in ((_STATING, False), (_CLEAN, True)):
        gates = run_ibm_narrative_x2_gates(
            narrative_sentence=text,
            claim_ledger=[{"claim_text": text, "source_fact_ids": ["bul_ibm_001"]}],
            companion_bullet_texts="",
            jd_text="",
            parsed_output={"narrative_sentence": text},
            raw_output="{}",
            runtime_generation_status="REAL_LLM",
            proof_pool_metadata=_proof_meta(selected_graph_evidence_plan=_plan("ibm_narrative", "bul_ibm_001")),
        )
        _assert_role_gate(gates, passed=passed)
