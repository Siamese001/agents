"""apps-test-model: LAW. A role narrative is told the opening verbs its companion bullets used.

Run 519a2dfdd69d (run 40): the slalom_narrative first draft was rejected by the overlap engine
("Narrative slalom_narrative:N1 shares opening action verb 'directed' with companion bullet
slalom_bullets:B2") and cost a rewrite round. The role-episode narrative prompt suggested
"Directed" and "Built" as openers while the accepted Slalom bullets opened with Built, Directed,
Engineered, and Architected, and it never named the companion openers. Every role-narrative prompt
now reads the companion openers through the overlap engine's own definition, names them as
forbidden, and suggests only openers no companion bullet uses.
"""
from __future__ import annotations

import re

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    companion_bullet_opening_verbs,
    narrative_companion_opener_rule,
    narrative_opener_examples,
    text_opening_word,
)
from apps_rg.runtime.quality.overlap_engine import evaluate_narrative_section_overlap

# Run 40 companion_slalom_bullets_context.txt, bullets shortened after their opening clause.
RUN40_SLALOM_COMPANION = "\n".join(
    [
        "- bul_slalom_001: Built a production modular agentic software delivery platform with autonomous governance agents.",
        "- bul_slalom_002: Directed the architecture of a bi-temporal enterprise knowledge graph with hybrid GraphRAG retrieval.",
        "- bul_slalom_003: Engineered a multi-role strategic decision engine with independent cross-provider LLM judge panels.",
        "- bul_slalom_004: Architected and led production agentic AI client delivery with A2A multi-agent orchestration.",
    ]
)
RUN40_SLALOM_OPENERS = ("built", "directed", "engineered", "architected")
_NARRATIVE_TAIL = (
    " 105 software engineers and data leaders on AI programs for an energy and utility company, taking "
    "pilots into governed production."
)


def _shared_opener_findings(narrative: str, companion: str) -> list[str]:
    report = evaluate_narrative_section_overlap(narrative, companion, section_id="slalom_narrative")
    return [f.message for f in report.findings if f.finding_type == "NARRATIVE_TO_BULLET_SHARED_OPENER"]


def test_companion_openers_are_read_as_the_overlap_engine_reads_them() -> None:
    assert companion_bullet_opening_verbs(RUN40_SLALOM_COMPANION) == RUN40_SLALOM_OPENERS
    # Unlabelled lines and bullet rows are read too, exactly as the overlap check reads them.
    assert companion_bullet_opening_verbs("Directed a platform.\n* Owned a roadmap.") == ("directed", "owned")
    assert companion_bullet_opening_verbs([{"bullet_text": "Steered, then built."}]) == ("steered",)
    assert text_opening_word("  Co-founded, the firm") == "co-founded"


@pytest.mark.parametrize("opener", RUN40_SLALOM_OPENERS)
def test_every_named_companion_opener_fails_the_overlap_check(opener: str) -> None:
    assert _shared_opener_findings(opener.capitalize() + _NARRATIVE_TAIL, RUN40_SLALOM_COMPANION)


def _role_narrative_prompt(lane_id: str, companion: str) -> str:
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt

    prefix = "bul_" + lane_id.replace("_narrative", "")
    return _compiled_prompt(
        _ROLE_LANES[lane_id],
        {
            "selected_fact_plan": {
                "facts": [{"fact_id": f"{prefix}_001", "claim_text": "Delivered a production platform."}],
                "allocation_assignments": [{"section_id": lane_id, "claim_unit_id": f"{lane_id}:{prefix}_001"}],
            },
            "allowed_fact_ids": [f"{prefix}_001"],
            "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
            "companion_bullet_texts": companion,
        },
    )


def _suggested_role_narrative_openers(prompt: str) -> list[str]:
    match = re.search(r"MUST start with a natural executive ownership verb \(e\.g\. ([^)]*)\)", prompt)
    assert match, "role narrative prompt lost its opener suggestion"
    return [w.strip() for w in match.group(1).split(",")]


def test_role_episode_narrative_prompt_suggests_no_companion_opener_and_names_them() -> None:
    prompt = _role_narrative_prompt("slalom_narrative", RUN40_SLALOM_COMPANION)
    suggested = _suggested_role_narrative_openers(prompt)
    assert suggested
    assert not {w.lower() for w in suggested} & set(RUN40_SLALOM_OPENERS), suggested
    assert narrative_companion_opener_rule(RUN40_SLALOM_COMPANION) in prompt
    for opener in RUN40_SLALOM_OPENERS:
        assert opener.capitalize() in narrative_companion_opener_rule(RUN40_SLALOM_COMPANION)
    # Every suggested opener clears the overlap check against these companion bullets.
    for opener in suggested:
        assert not _shared_opener_findings(opener + _NARRATIVE_TAIL, RUN40_SLALOM_COMPANION), opener


def test_role_episode_narrative_prompt_without_companions_keeps_the_full_suggestion() -> None:
    from apps_rg.runtime.sections.role_episode.prompt_compiler import ROLE_NARRATIVE_OPENER_EXAMPLES

    prompt = _role_narrative_prompt("slalom_narrative", "")
    assert _suggested_role_narrative_openers(prompt) == list(ROLE_NARRATIVE_OPENER_EXAMPLES)
    assert "FORBIDDEN COMPANION OPENERS" not in prompt


def test_unify_narrative_prompt_suggests_no_companion_opener_and_shows_no_colliding_example() -> None:
    from apps_rg.runtime.sections.unify_narrative_pa import UNIFY_NARRATIVE_SUBSTANTIVE_OPENERS, _legacy_i0

    header = {"employer": "Unify Consulting", "title": "SVP", "location": "S", "start_date": "2022", "end_date": "2024"}
    companion = "- bul_unify_001: Directed platform delivery.\n- bul_unify_002: Owned the AI roadmap."
    prompt = _legacy_i0({"unify_header": header}, companion)
    suggested = re.search(r"Use substantive openers instead: ([^.\n]*)\.", prompt).group(1).split(", ")
    assert suggested == list(narrative_opener_examples(UNIFY_NARRATIVE_SUBSTANTIVE_OPENERS, companion))
    assert "Directed" not in suggested and "Owned" not in suggested
    assert narrative_companion_opener_rule(companion) in prompt
    assert "Good alt: Directed" not in prompt and "Good: Owned" not in prompt
    # With no companion bullets the full suggestion and both good examples stay.
    bare = _legacy_i0({"unify_header": header})
    assert "Good: Owned" in bare and "Good alt: Directed" in bare
    assert "FORBIDDEN COMPANION OPENERS" not in bare


def test_ibm_narrative_reads_companion_openers_as_the_overlap_check_does() -> None:
    from apps_rg.runtime.sections.ibm_narrative_pa import _companion_opening_verbs, _theme_budget_block

    companion = "- Directed enterprise decision-support data models.\n- bul_ibm_002: Architected NLP pipelines."
    assert _companion_opening_verbs(companion) == ["architected", "directed"]
    block = _theme_budget_block(companion)
    assert "FORBIDDEN COMPANION OPENERS" in block and "Directed" in block


def test_unify_and_ibm_suggested_openers_stay_clear_of_gate_forbidden_openers() -> None:
    from apps_rg.runtime.sections.ibm_narrative_pa import _IBM_PREFERRED_OPENERS
    from apps_rg.runtime.sections.unify_narrative_pa import UNIFY_NARRATIVE_SUBSTANTIVE_OPENERS
    from apps_rg.runtime.validators.narrative_mechanical_x2 import EXEC_SUMMARY_MECHANICAL_OPENERS

    forbidden = {w.lower() for w in EXEC_SUMMARY_MECHANICAL_OPENERS}
    for opener in (*UNIFY_NARRATIVE_SUBSTANTIVE_OPENERS, *_IBM_PREFERRED_OPENERS):
        assert text_opening_word(opener) not in forbidden, opener
