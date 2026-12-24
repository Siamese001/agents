"""apps-test-model: LAW. No experience bullet opens with an AI-filler verb, and a slot shows one wording per fact.

Run 2186a600ca45 (run 41), unify_bullets: "Unlocked $5M ACV from CFO-aligned enterprise AI workflow
adoption through generative-AI workflows mapped to CFO priorities and consumption-based licensing."
The whole-resume reviewer failed the bullet voice for AI filler, and the bullet says "CFO" and
"workflows" twice. Runs ea8f794a4f80 and 89fb00004417 opened the same slot with "Unlocked $5M ACV".

Two producer causes:
- "unlocked" was in the bullet gate's strong-action list, so nothing told the writer not to open with
  it and nothing failed it. The shared cliche list now drives the writer rule and the density gate.
- the slot's metric option listed the metric text and, as a surface token, the metric node's full
  claim sentence ("Drove enterprise AI adoption by aligning generative-AI workflows with CFO
  priorities, unlocking $5M ...") three times: two phrasings of one fact, and the source of
  "unlocking". The prompt now shows only the metric's own wording.
"""
from __future__ import annotations

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXPERIENCE_BULLET_OUTCOME_SIGNAL_RE,
    EXPERIENCE_CLICHE_OPENER_VERBS,
    EXPERIENCE_STRONG_ACTION_VERBS,
    bullet_cliche_opener_rule,
    bullet_opening_verbs,
    is_experience_cliche_opener,
    is_experience_strong_action_verb,
)
from apps_rg.runtime.validators.bullet_quality_floor_x2 import check_experience_bullet_evidence_density

# Run 41's final Unify bullet (verbatim).
RUN41_UNLOCKED = (
    "Unlocked $5M ACV from CFO-aligned enterprise AI workflow adoption through generative-AI workflows "
    "mapped to CFO priorities and consumption-based licensing."
)
# The same evidence, opened with the action the evidence states.
RUN41_DROVE = (
    "Drove enterprise AI adoption by aligning generative-AI workflows to CFO priorities with "
    "consumption-based licensing, which secured $5M in annual contract value."
)
_5M_METRIC_ID = "metric_unify_cfo_aligned_enterprise_adoption_5m_acv"


def test_cliche_openers_are_never_strong_actions() -> None:
    assert {"unlocked", "leveraged", "operationalized", "industrialized", "catalyzed"} <= set(EXPERIENCE_CLICHE_OPENER_VERBS)
    assert not set(EXPERIENCE_CLICHE_OPENER_VERBS) & EXPERIENCE_STRONG_ACTION_VERBS
    for verb in EXPERIENCE_CLICHE_OPENER_VERBS:
        assert is_experience_cliche_opener(verb)
        assert not is_experience_strong_action_verb(verb), verb
    # Approved power verbs with no reviewer finding stay strong.
    for verb in ("spearheaded", "championed", "elevated", "drove", "secured"):
        assert is_experience_strong_action_verb(verb), verb
        assert not is_experience_cliche_opener(verb), verb


def test_cliche_words_still_read_as_a_stated_result_after_the_opener() -> None:
    assert EXPERIENCE_BULLET_OUTCOME_SIGNAL_RE.search("..., unlocking $5M in annual contract value")
    assert EXPERIENCE_BULLET_OUTCOME_SIGNAL_RE.search("... that operationalized model governance")


def test_density_gate_fails_run_41s_unlocked_bullet_and_names_the_opener() -> None:
    failed = check_experience_bullet_evidence_density("bul_unify_006", RUN41_UNLOCKED)
    assert not failed.passed
    assert "specific_action:cliche_opener:unlocked" in str(failed.failure_reason)
    assert check_experience_bullet_evidence_density("bul_unify_006", RUN41_DROVE).passed


def test_every_bullet_writer_is_given_the_opening_verbs_the_check_accepts() -> None:
    """A redraft opened with "Turned": the check dropped the bullet, and no prompt had named the accepted verbs."""
    verbs = bullet_opening_verbs()
    assert "embedded" in verbs and "embed" not in verbs
    assert all(is_experience_strong_action_verb(v) for v in verbs) and "converted" in verbs and "convert" not in verbs
    assert not is_experience_strong_action_verb("turned")
    for lane, prompt in _bullet_prompts().items():
        assert ", ".join(verbs) in prompt, lane


def _bullet_prompts() -> dict[str, str]:
    """The four bullet writers' compiled prompts (same builders as test_bullet_result_as_achieved)."""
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


def test_rule_names_every_past_tense_cliche_and_every_bullet_writer_states_it() -> None:
    rule = bullet_cliche_opener_rule()
    for verb in ("Unlocked", "Leveraged", "Operationalized", "Industrialized", "Catalyzed"):
        assert repr(verb) in rule
    for lane_id, prompt in _bullet_prompts().items():
        assert rule in prompt, lane_id


def test_unify_slot_shows_the_metric_wording_once_without_the_claim_sentence() -> None:
    from apps_rg.runtime.sections.unify_role_episode_evidence import (
        _metric_option_label,
        _metric_surface_tokens,
        _unify_metric_outcome_nodes,
    )

    node = _unify_metric_outcome_nodes()[_5M_METRIC_ID]
    claim = str(node.get("claim_text") or "")
    assert "unlocking" in claim.lower()
    tokens = _metric_surface_tokens(_5M_METRIC_ID)
    assert tokens[0] == node["metric"]
    assert claim not in tokens
    label = _metric_option_label(_5M_METRIC_ID)
    assert "unlocking" not in label.lower()
    assert label.count("CFO priorities") == 0


def test_no_unify_slot_option_carries_its_nodes_claim_sentence() -> None:
    from apps_rg.runtime.sections.unify_role_episode_evidence import _metric_surface_tokens, _unify_metric_outcome_nodes

    nodes = _unify_metric_outcome_nodes()
    assert nodes
    for metric_id, node in nodes.items():
        claim = str(node.get("claim_text") or "").strip()
        if claim and claim not in (node.get("surface_tokens") or []):
            assert claim not in _metric_surface_tokens(metric_id), metric_id
