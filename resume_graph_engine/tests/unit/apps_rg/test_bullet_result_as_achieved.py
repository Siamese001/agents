"""apps-test-model: LAW. Bullet writers state a result as achieved, never as a purpose clause.

Run 519a2dfdd69d (run 40), slalom_bullets path 0: bul_slalom_001 ended "... across 8 telemetry
surfaces to compress engineering turnaround, eliminate silent governance drift, and deliver a
50-user executive intelligence portal" and the evidence-density gate rejected it for a missing
business or delivery outcome, costing a regeneration round. Path 1 passed with "... that compressed
engineering turnaround, eliminated silent governance drift ...". All three bullet prompts invited
"'to <verb>'" clauses in their cadence and gerund-cap rules. The shared contract now names only
result forms the gate's outcome test accepts, and only for verbs whose "to <verb>" form it rejects.
"""
from __future__ import annotations

import re

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_RESULT_VERB_FORMS,
    bullet_business_outcome_proof_rule,
    bullet_result_as_achieved_rule,
    bullet_result_participles_as_achieved,
    bullet_result_verbs_as_achieved,
    experience_bullet_states_outcome,
    is_experience_strong_action_verb,
)
from apps_rg.runtime.validators.bullet_quality_floor_x2 import check_experience_bullet_evidence_density

# Run 40 slalom_bullets self_consistency_path_0_parsed.json, slalom_b2 (bound to bul_slalom_001).
RUN40_PATH0_INTENT = (
    "Built a production agentic software delivery platform with autonomous governance agents, Model "
    "Context Protocol (MCP) tool servers, and closed-loop learning across 8 telemetry surfaces to compress "
    "engineering turnaround, eliminate silent governance drift, and deliver a 50-user executive intelligence portal."
)
# The same draft with its result stated as achieved.
RUN40_PATH0_ACHIEVED = (
    "Built a production agentic software delivery platform with autonomous governance agents, Model "
    "Context Protocol (MCP) tool servers, and closed-loop learning across 8 telemetry surfaces, which "
    "compressed engineering turnaround, eliminated silent governance drift, and delivered a 50-user "
    "executive intelligence portal."
)
_STEM = (
    "Built a production agentic software delivery platform with Model Context Protocol (MCP) tool servers "
    "and closed-loop learning across live telemetry surfaces"
)


def _density(text: str) -> bool:
    return check_experience_bullet_evidence_density("bul_slalom_001", text).passed


def test_run40_path0_intent_draft_fails_and_its_achieved_form_passes() -> None:
    rejected = check_experience_bullet_evidence_density("bul_slalom_001", RUN40_PATH0_INTENT)
    assert not rejected.passed
    assert "business_or_delivery_outcome" in str(rejected.failure_reason)
    assert _density(RUN40_PATH0_ACHIEVED)


def test_the_stem_alone_states_no_result() -> None:
    # The forms below are the only result words in each test bullet.
    assert not experience_bullet_states_outcome(_STEM + " for consulting teams.")


@pytest.mark.parametrize("past", bullet_result_verbs_as_achieved())
def test_every_named_past_tense_result_passes_the_gate(past: str) -> None:
    assert is_experience_strong_action_verb(past)
    assert _density(f"{_STEM}, which {past} engineering turnaround for consulting teams.")
    assert _density(f"{_STEM} that {past} engineering turnaround for consulting teams.")


@pytest.mark.parametrize("participle", bullet_result_participles_as_achieved())
def test_every_named_participle_result_passes_the_gate(participle: str) -> None:
    assert _density(f"{_STEM}, {participle} engineering turnaround for consulting teams.")


@pytest.mark.parametrize("base", sorted({b for b, past, _ in BULLET_RESULT_VERB_FORMS if past in bullet_result_verbs_as_achieved()}))
def test_the_purpose_clause_of_every_named_verb_fails_the_gate(base: str) -> None:
    assert not _density(f"{_STEM} to {base} engineering turnaround for consulting teams.")


def test_verbs_whose_purpose_clause_the_gate_accepts_are_never_named() -> None:
    named = set(bullet_result_verbs_as_achieved()) | set(bullet_result_participles_as_achieved())
    for base, past, participle in BULLET_RESULT_VERB_FORMS:
        if experience_bullet_states_outcome(f"to {base}"):
            assert past not in named and participle not in named, base
    # "to accelerate" and "to cut" read as results to the gate, so the prompt never names them.
    assert "accelerated" not in named and "cut" not in named


def _quoted_result_words(rule: str) -> set[str]:
    listed = re.search(r"Result verbs that read as achieved: ([^;]+); participles: ([^.]+)\.", rule)
    assert listed, rule
    return {w.strip() for part in listed.groups() for w in part.split(",")}


def test_the_rule_names_only_derived_forms_and_forbids_the_purpose_clause() -> None:
    rule = bullet_result_as_achieved_rule()
    assert _quoted_result_words(rule) == set(bullet_result_verbs_as_achieved()) | set(
        bullet_result_participles_as_achieved()
    )
    assert "Never state the result as a purpose clause ('to <verb> ...'" in rule


def test_the_mandatory_result_line_names_only_derived_result_verbs() -> None:
    line = bullet_business_outcome_proof_rule("Compressed engineering turnaround.")
    named = set(re.findall(r"result verb such as ([^(;]+)", line)[-1].replace(" or ", " ").replace(",", " ").split())
    assert named == set(bullet_result_verbs_as_achieved())
    assert "never as a 'to <verb>' purpose clause" in line


def _bullet_prompts() -> dict[str, str]:
    from apps_rg.runtime.sections.ibm_bullets_pa import _legacy_i0 as ibm_i0
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
    from apps_rg.runtime.sections.unify_bullets_pa import _legacy_i0 as unify_i0

    header = {"employer": "E", "title": "T", "location": "L", "start_date": "2020", "end_date": "2022"}
    prompts = {
        "unify_bullets": unify_i0({"unify_header": header}, active_bullet_ids=("bul_unify_001",)),
        "ibm_bullets": ibm_i0({"ibm_header": header}, active_bullet_ids=("bul_ibm_001",)),
    }
    for lane_id, prefix in (("slalom_bullets", "bul_slalom"), ("insurtech_bullets", "bul_insurtech")):
        prompts[lane_id] = _compiled_prompt(
            _ROLE_LANES[lane_id],
            {
                "selected_fact_plan": {
                    "facts": [{"fact_id": f"{prefix}_001", "claim_text": "Delivered a production platform."}],
                    "allocation_assignments": [{"section_id": lane_id, "claim_unit_id": f"{lane_id}:{prefix}_001"}],
                },
                "allowed_fact_ids": [f"{prefix}_001"],
                "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
            },
        )
    return prompts


def test_no_bullet_prompt_invites_a_purpose_clause_and_each_states_the_rule() -> None:
    rule = bullet_result_as_achieved_rule()
    for lane_id, prompt in _bullet_prompts().items():
        assert "'to <verb>' clauses" not in prompt, lane_id
        assert "'to <verb>', and" not in prompt, lane_id
        assert rule in prompt, lane_id
