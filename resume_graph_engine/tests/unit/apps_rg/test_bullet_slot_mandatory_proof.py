"""Each experience-bullet slot carries one mandatory proof, chosen by the C0.3 allocation.

Only a quantified allocated metric is the slot's mandatory metric proof. A metric that is a
mechanism label ("semantic-edge governance controls for refactor safety") stays bound to the slot
for identity and uniqueness, the writer names it as a delivery detail, and the role episode's
stated result becomes the proof the writer must state. The fixtures below copy the allocation rows
of bul_unify_004 and bul_slalom_001 from the saved run-35 plan (full_resume_f2123e9f6f43), whose
first drafts the evidence-density gate rejected because the prompt called the label a mandatory
numeric metric proof.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.candidate_normalization import _assignment_view, _normalize_candidate
from apps_rg.runtime.c0.allocation.contracts_and_validation import _Slot
from apps_rg.runtime.c0.allocation.orchestration import build_whole_resume_graph_allocation
from apps_rg.runtime.contracts.metric_lexical_primitives import is_quantified_metric_outcome_text
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_PROOF_ACTION_VERB_EXAMPLES,
    BULLET_PROOF_BUSINESS_OUTCOME,
    BULLET_PROOF_KIND_KEY,
    BULLET_PROOF_QUANTIFIED_METRIC,
    BULLET_PROOF_TEXT_KEY,
    bullet_result_verbs_as_achieved,
    business_outcome_proof_text,
    experience_bullet_mandatory_proof,
    experience_bullet_states_outcome,
    is_experience_strong_action_verb,
)
from apps_rg.runtime.reasoning.bullet_fact_entailment import build_slot_entailment_corpus, numeric_entailment_check
from apps_rg.runtime.sections.ibm_role_episode_evidence import format_ibm_role_episode_evidence_pack
from apps_rg.runtime.sections.role_episode.prompt_compiler import _role_episode_evidence_block
from apps_rg.runtime.validators.bullet_quality_floor_x2 import check_experience_bullet_evidence_density

RG_ROOT = Path(__file__).resolve().parents[3]

UNIFY_004_OUTCOME = (
    "Improved architecture visibility and refactor blast-radius control across 120+ service dependencies "
    "with 18 architecture violation patterns gated pre-merge."
)
SLALOM_001_OUTCOME = (
    "Compressed engineering turnaround and eliminated silent governance drift across live consulting "
    "operations, delivering a 50-user executive intelligence portal and continuous closed-loop improvement "
    "across 8 production telemetry surfaces."
)
SLALOM_001_LABEL = (
    "modular multi-layer agentic platform architecture and enterprise intelligence portal enforcing strict "
    "service boundary contracts with zero architecture drift"
)
SLALOM_003_METRIC = (
    "99% policy-gate auditability and full abstention precision via confidence-calibrated Bayesian "
    "human-in-the-loop (HITL) escalation"
)
# Role-episode outcomes in the graph that hold writing guidance instead of a result.
GUIDANCE_OUTCOMES = (
    "Surface the slot's allocated verified graph metric_outcome_id (e.g., explainable AI/ML risk models "
    "reducing false positives by 20%) paired with applied NLP/ML workflow design.",
    "Use only role_episode_bundle_id-bound graph evidence; metric_outcome_nodes are the approved metric surface.",
    "Frame as executive adoption governance and value-realization alignment across regulated financial accounts.",
)


def _unify_004_row() -> dict[str, Any]:
    return {
        "section_id": "unify_bullets",
        "claim_unit_id": "unify_bullets:bul_unify_004",
        "root_id": "reb_unify_dependency_graph_accelerator",
        "skill_id": "skill_dependency_and_join_control",
        "fact_id": "fact_engineering_platform_002",
        "metric_outcome_id": "metric_unify_semantic_edge_refactor_governance_controls",
        "metric_text": "semantic-edge governance controls for refactor safety",
        "root_claim_text": (
            "Built a dependency-graph intelligence accelerator mapping 120+ service dependencies and "
            "pre-merge semantic boundary checks"
        ),
        "root_claim_outcome": UNIFY_004_OUTCOME,
        "employer_lane": "unify",
        "authority_pass": True,
        "graph_path_ids": ["root:reb_unify_dependency_graph_accelerator"],
        "edge_ids": ["edge:a"],
        "citation_refs": ["fact_engineering_platform_002"],
    }


def _slalom_rows() -> list[dict[str, Any]]:
    return [
        {
            "section_id": "slalom_bullets",
            "claim_unit_id": "slalom_bullets:bul_slalom_001",
            "root_id": "reb_slalom_autonomous_agentic_sdlc_mcp",
            "metric_outcome_id": "metric_slalom_7layer_119package_dag_architecture",
            "metric_text": SLALOM_001_LABEL,
            "root_claim_outcome": SLALOM_001_OUTCOME,
        },
        {
            "section_id": "slalom_bullets",
            "claim_unit_id": "slalom_bullets:bul_slalom_003",
            "root_id": "reb_slalom_dialectical_decision_bayesian_hitl",
            "metric_outcome_id": "metric_slalom_bayesian_hitl_20pct_ambiguity_margin",
            "metric_text": SLALOM_003_METRIC,
            "root_claim_outcome": "Cut executive review bottlenecks by auto-resolving high-conviction decisions.",
        },
    ]


def _bullet_slot(slot_id: str, section_id: str, *, metric_outcome_required: bool = False) -> _Slot:
    return _Slot(
        slot_id=slot_id,
        section_id=section_id,
        metric_required=False,
        metric_outcome_required=metric_outcome_required,
        employer_lane=section_id.split("_", 1)[0],
        required_root_id="",
        counts_toward_global_uniqueness=True,
    )


def test_a_mechanism_label_is_never_the_mandatory_metric_proof() -> None:
    assert not is_quantified_metric_outcome_text("semantic-edge governance controls for refactor safety")
    assert experience_bullet_mandatory_proof(_unify_004_row()) == (BULLET_PROOF_BUSINESS_OUTCOME, UNIFY_004_OUTCOME)
    slalom_001, slalom_003 = _slalom_rows()
    assert experience_bullet_mandatory_proof(slalom_001) == (BULLET_PROOF_BUSINESS_OUTCOME, SLALOM_001_OUTCOME)
    assert experience_bullet_mandatory_proof(slalom_003) == (BULLET_PROOF_QUANTIFIED_METRIC, SLALOM_003_METRIC)


@pytest.mark.parametrize("guidance", GUIDANCE_OUTCOMES)
def test_writing_guidance_stored_as_an_outcome_is_never_a_proof(guidance: str) -> None:
    assert business_outcome_proof_text(guidance) == ""
    row = {"metric_text": "executive workshop adoption cadence", "root_claim_outcome": guidance}
    assert experience_bullet_mandatory_proof(row) == ("", "")


def test_a_stamped_proof_wins_over_derivation() -> None:
    row = {**_unify_004_row(), BULLET_PROOF_KIND_KEY: "", BULLET_PROOF_TEXT_KEY: ""}
    assert experience_bullet_mandatory_proof(row) == ("", "")


def test_the_prompt_rule_names_only_verbs_the_density_gate_accepts() -> None:
    for verb in BULLET_PROOF_ACTION_VERB_EXAMPLES:
        assert is_experience_strong_action_verb(verb), verb
    for verb in bullet_result_verbs_as_achieved():
        assert is_experience_strong_action_verb(verb), verb
        assert experience_bullet_states_outcome(verb), verb
    # Every outcome proof is itself a result by the gate's test, so stating it satisfies the gate.
    for outcome in (UNIFY_004_OUTCOME, SLALOM_001_OUTCOME):
        assert experience_bullet_states_outcome(business_outcome_proof_text(outcome))


def test_density_gate_rejects_the_run35_label_led_drafts_and_passes_outcome_led_bullets() -> None:
    # First drafts the gate rejected in run 35 (saved self_consistency_path_0_parsed.json).
    rejected = check_experience_bullet_evidence_density(
        "bul_unify_004",
        "Contained refactor blast radius in legacy-to-agentic modernization through a dependency graph for "
        "architecture visibility and semantic-edge governance controls for refactor safety.",
    )
    assert not rejected.passed
    assert "business_or_delivery_outcome" in str(rejected.failure_reason)
    # A bullet written to the mandatory_result line: result verb first, the label as delivery detail.
    for bid, text in (
        (
            "bul_unify_004",
            "Improved architecture visibility and refactor blast-radius control across 120+ service "
            "dependencies by building a dependency-graph accelerator with semantic-edge governance controls "
            "for refactor safety.",
        ),
        (
            "bul_slalom_001",
            "Architected a modular multi-layer agentic platform and 50-user executive intelligence portal "
            "that compressed engineering turnaround and eliminated silent governance drift across 8 "
            "production telemetry surfaces.",
        ),
    ):
        result = check_experience_bullet_evidence_density(bid, text)
        assert result.passed, result.failure_reason


def test_allocation_stamps_the_proof_on_bullet_rows_and_carries_it_to_the_assignment() -> None:
    slot = _bullet_slot("unify_bullets:bul_unify_004", "unify_bullets", metric_outcome_required=True)
    raw = {**_unify_004_row(), BULLET_PROOF_KIND_KEY: BULLET_PROOF_QUANTIFIED_METRIC, BULLET_PROOF_TEXT_KEY: "stale"}
    row, reasons = _normalize_candidate(raw, slot=slot)
    assert not reasons
    assert row[BULLET_PROOF_KIND_KEY] == BULLET_PROOF_BUSINESS_OUTCOME
    assert row[BULLET_PROOF_TEXT_KEY] == UNIFY_004_OUTCOME
    # The metric stays bound for identity and global uniqueness.
    assert row["metric_outcome_id"] == "metric_unify_semantic_edge_refactor_governance_controls"
    view = _assignment_view(row, slot=slot)
    assert view[BULLET_PROOF_KIND_KEY] == BULLET_PROOF_BUSINESS_OUTCOME
    assert view[BULLET_PROOF_TEXT_KEY] == UNIFY_004_OUTCOME
    summary_slot = _bullet_slot("executive_summary:claim:01", "executive_summary")
    summary_row, _ = _normalize_candidate({**_unify_004_row(), "section_id": "executive_summary"}, slot=summary_slot)
    assert BULLET_PROOF_KIND_KEY not in summary_row


def test_whole_resume_allocation_gives_every_bullet_slot_one_consistent_proof() -> None:
    targeting = RG_ROOT / "src/apps_rg/config/targeting"
    bundle = build_whole_resume_graph_allocation(
        repo_root=RG_ROOT,
        target_role="Head of Forward Deployed Engineering",
        jd_text=(targeting / "truist_head_forward_deployed_engineering_jd.txt").read_text(encoding="utf-8"),
        briefing_text=(targeting / "truist_head_forward_deployed_engineering_briefing.md").read_text(encoding="utf-8"),
    )
    bullet_rows = [
        r for r in bundle["allocation_plan"]["assignments"] if str(r["section_id"]).endswith("_bullets")
    ]
    assert bullet_rows
    outcome_proofs = 0
    for row in bullet_rows:
        kind, text = row[BULLET_PROOF_KIND_KEY], row[BULLET_PROOF_TEXT_KEY]
        if is_quantified_metric_outcome_text(str(row.get("metric_text") or "")):
            assert (kind, text) == (BULLET_PROOF_QUANTIFIED_METRIC, row["metric_text"]), row["claim_unit_id"]
        elif kind:
            assert kind == BULLET_PROOF_BUSINESS_OUTCOME, row["claim_unit_id"]
            assert text == business_outcome_proof_text(str(row["root_claim_outcome"]))
            assert experience_bullet_states_outcome(text)
            outcome_proofs += 1
        else:
            assert text == "" and business_outcome_proof_text(str(row.get("root_claim_outcome") or "")) == ""
    assert outcome_proofs
    # A derived narrative row is not a bullet slot and carries no bullet's proof.
    narrative_rows = [r for r in bundle["allocation_plan"]["assignments"] if str(r["section_id"]).endswith("_narrative")]
    assert narrative_rows and all(BULLET_PROOF_KIND_KEY not in r for r in narrative_rows)


def _slalom_payload() -> dict[str, Any]:
    bundles = [
        {
            "role_episode_bundle_id": "reb_slalom_autonomous_agentic_sdlc_mcp",
            "claim_outcome": SLALOM_001_OUTCOME,
            "bound_skills": [],
        },
        {
            "role_episode_bundle_id": "reb_slalom_dialectical_decision_bayesian_hitl",
            "claim_outcome": "Cut executive review bottlenecks by auto-resolving high-conviction decisions.",
            "bound_skills": [],
        },
    ]
    return {
        "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": bundles},
        "selected_fact_plan": {"allocation_assignments": _slalom_rows()},
    }


def test_role_episode_prompt_states_the_outcome_proof_for_a_label_metric_slot() -> None:
    block = _role_episode_evidence_block(_slalom_payload())
    label_line = next(line for line in block.splitlines() if "metric_slalom_7layer_119package_dag_architecture" in line)
    assert "MANDATORY: include this exact numeric metric proof" not in label_line
    assert "delivery detail, not a quantified result" in label_line
    assert f"mandatory_result: {SLALOM_001_OUTCOME} (MANDATORY:" in block
    quantified_line = next(line for line in block.splitlines() if "metric_slalom_bayesian_hitl_20pct" in line)
    assert "MANDATORY: include this exact numeric metric proof in the bullet for this bundle" in quantified_line


def test_role_episode_narrative_prompt_keeps_its_allocated_metric_line() -> None:
    block = _role_episode_evidence_block(_slalom_payload(), allowed_bundles_only=False, bullet_lane=False)
    assert "mandatory_result:" not in block
    label_line = next(line for line in block.splitlines() if "metric_slalom_7layer_119package_dag_architecture" in line)
    assert "MANDATORY: include this exact numeric metric proof in the bullet for this bundle" in label_line


def test_ibm_pack_does_not_mandate_an_unquantified_metric_as_quantified_proof() -> None:
    label = "executive AWS partner architecture workshops and adoption-readiness governance"
    payload = {
        "allowed_fact_ids": ["bul_ibm_001"],
        "selected_fact_plan": {
            "facts": [
                {
                    "fact_id": "bul_ibm_001",
                    "role_episode_bundle_id": "reb_ibm_customer_success_value_realization",
                    "claim_text": "Directed executive AWS partner architecture workshops for regulated accounts",
                    "metric_outcome_ids": ["metric_ibm_executive_workshop_adoption_cadence"],
                    "metric_raw": label,
                    "has_metric": True,
                }
            ]
        },
    }
    pack = format_ibm_role_episode_evidence_pack(payload, section_id="ibm_bullets")
    # This work states no result at all, so its line says so instead of asking for one beside the detail.
    assert f"approved_metric: {label} (this slot's approved text states work and no business result" in pack
    assert f"approved_metric: {label} (MANDATORY" not in pack
    # Run 51 fused two pieces of work into one ("due diligence ... as part of decision-support data modeling"), because
    # the line asked for "part of the same action" whatever the detail was.
    assert "as part of the same action" not in pack
    assert "joined by 'and' with its own verb: neither is ever 'part of' the other" in pack


def test_entailment_corpus_admits_the_slot_outcome_proof_figures() -> None:
    row = {**_unify_004_row(), "root_claim_outcome": "Improved refactor safety across 140 service dependencies."}
    plan = {
        "facts": [{"fact_id": "bul_unify_004", "claim_text": "Built a dependency-graph accelerator."}],
        "allocation_assignments": [row],
    }
    corpus = build_slot_entailment_corpus("slalom_bullets", plan)["bul_unify_004"]
    ok, missing = numeric_entailment_check("Improved refactor safety across 140 service dependencies.", corpus)
    assert ok, missing


def test_a_result_line_that_tells_the_work_too_keeps_work_and_result_apart() -> None:
    """Both judges refused "Engineered automated evaluation gates ..., which strengthened how AI retrieves and
    assembles context": the approved claim lists retrieval, context assembly and the gates as work done side by
    side, and credits only production reliability and traceability to them (12/22/2026)."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_business_outcome_proof_rule

    rule = bullet_business_outcome_proof_rule("Strengthened A, B and C, improving D")
    assert "never write one piece of that work as the cause of another" in rule
    assert "only D is the result" in rule
