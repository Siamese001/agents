"""The headline writer, its rewrite prompts and its pre-judge gates share one definition of a pillar.

A pillar (segment X, Y or Z) names a capability area the target mandate recognises. These tests pin
that the definition is worded the way the headline judges ask about it, that the writer is no longer
told to build pillars around nouns lifted from fact prose, and that the deterministic gates accept
what the prompt asks for: the same word range, and grounding in the cited fact's capability theme.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from apps_rg.repository_layout import apps_rg_package_root
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    HEADLINE_PILLAR_FRAME_WORDS,
    HEADLINE_PILLAR_GENERIC_WORDS_SHOWN,
    HEADLINE_PILLAR_GROUNDING_EVIDENCE_FIELDS,
    HEADLINE_PILLAR_GROUNDING_RULE,
    HEADLINE_PILLAR_MAX_WORDS,
    HEADLINE_PILLAR_MIN_WORDS,
    HEADLINE_PILLAR_NAMING_RULE,
    headline_pillar_contract_block,
    headline_pillar_revision_rule,
    headline_pillar_word_range_rule,
)
from apps_rg.runtime.judges.v3_section_judge import get_apps_rg_v3_profile
from apps_rg.runtime.sections.ExecutiveVoiceRepairAgent import _build_headline_repair_prompt
from apps_rg.runtime.sections.headline_pa import (
    _format_allocation_authority_block,
    format_headline_fact_lines,
)
from apps_rg.runtime.sections.headline_v2.blind_judge_and_loop import _content_signal_emphasis
from apps_rg.runtime.sections.headline_v2.x2_invariants import headline_resume_native_clarity_report
from apps_rg.runtime.validators.headline_x2 import (
    _HEADLINE_GENERIC_NOUN_STOPLIST,
    evaluate_headline_literal_grounding,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE_PATH = apps_rg_package_root(REPO_ROOT) / "prompt_assembly/templates/headline_tailor_v1.yaml"

# A synthetic fact: the claim text is build detail, the theme states the capability it proves.
_FACT: dict[str, Any] = {
    "fact_id": "reb_test_intake",
    "claim_text": "Built a 5-stage intake pipeline with 12 queue workers, a retry ledger and nightly reconciliation jobs",
    "domain": "Claims intake automation and fraud triage",
    "technologies": ["skill_managed_workflow_orchestration"],
    "graph_skill_node_ids": ["skill_managed_workflow_orchestration"],
}
_LEAD = "Enterprise AI Platform Leader"


def _grounding(pillar: str, fact: dict[str, Any] = _FACT) -> tuple[bool, dict[str, Any], str | None]:
    headline = f"{_LEAD} | {pillar} | {pillar} | {pillar}"
    ledger = [{"claim_text": pillar, "source_fact_ids": [fact["fact_id"]]}]
    return evaluate_headline_literal_grounding(
        headline_line=headline,
        parsed_output={"claim_ledger": ledger, "selected_fact_plan": {"facts": [fact]}},
        claim_ledger=ledger,
        proof_pool_metadata=None,
        allowed_fact_ids={fact["fact_id"]},
        fallback_facts=[fact],
    )


def _template_slots() -> dict[str, str]:
    return yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))["slot_bodies"]


def test_pillar_contract_asks_what_the_judges_ask() -> None:
    """Both headline quality checks the judges answer are stated to the writer in the judges' terms."""
    checks = {c.id: c.question.lower() for c in get_apps_rg_v3_profile("headline").checks}
    block = headline_pillar_contract_block().lower()
    assert HEADLINE_PILLAR_NAMING_RULE.lower() in block
    for check_id, shared_terms in {
        "target_mandate_alignment": ("mandate", "leadership altitude"),
        "natural_executive_clarity": ("crisp executive capabilities", "opaque jargon"),
    }.items():
        for term in shared_terms:
            assert term in checks[check_id], (check_id, term)
            assert term in block, (check_id, term)
    assert "never the mechanism" in block


def test_writer_prompt_carries_the_pillar_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.sections import headline_pa

    monkeypatch.setattr(
        "apps_rg.runtime.sections.headline_positioning_evidence.format_headline_positioning_evidence_pack",
        lambda payload, section_id="headline": "POSITIONING",
    )
    assembly = headline_pa.build_headline_assembly_input(
        {
            "target_title": "Head of Platform",
            "jd_text": "Own the platform roadmap.",
            "selected_fact_plan": {},
            "proof_pool_metadata": {"headline_positioning_bundle_consumption": True},
        },
        format_headline_fact_lines([_FACT]),
        "- Example Employer",
        request_id="r",
        run_id="r",
        trace_root="t",
    )
    assert headline_pillar_contract_block() in assembly.i0_instructions
    assert "capability theme: Claims intake automation and fraud triage" in assembly.c0_candidate_facts.content


def test_template_does_not_tell_the_writer_to_build_pillars_from_fact_nouns() -> None:
    """The old drafting rule made the writer lift specific nouns out of fact prose into the headline."""
    slots = _template_slots()
    static = " ".join(slots[k] for k in ("S0", "I0", "E0")).lower()
    assert "around those nouns" not in static
    assert "specific nouns" not in static
    assert "never lift a component, pattern or method name" in " ".join(slots["I0"].lower().split())
    assert "<pillar_contract>" in slots["S0"] and "<pillar_contract>" in slots["I0"]


def test_pillar_word_range_is_stated_once_and_enforced_as_stated() -> None:
    """The prompt, the rewrite instructions and the pre-judge clarity check agree on pillar length."""
    range_rule = headline_pillar_word_range_rule()
    assert f"{HEADLINE_PILLAR_MIN_WORDS} to {HEADLINE_PILLAR_MAX_WORDS} words" in range_rule
    assert range_rule in headline_pillar_contract_block()
    assert range_rule in headline_pillar_revision_rule()

    static = " ".join(_template_slots()[k] for k in ("S0", "D0", "I0"))
    for stale in ("2 to 4 words", "prefer 3 words", "3 words for X/Y/Z"):
        assert stale not in static, stale

    clarity_emphasis = _content_signal_emphasis("resume_native_clarity", [], clarity_report_pre={"opaque_segments": ["x"]})
    assert range_rule in clarity_emphasis
    assert "3-4 words" not in clarity_emphasis
    alloc = _format_allocation_authority_block(
        {"allocation_assignments": [{"section_id": "headline", "claim_unit_id": "headline:skill:01", "root_id": "reb_test_intake"}]}
    )
    assert f"{HEADLINE_PILLAR_MIN_WORDS} to {HEADLINE_PILLAR_MAX_WORDS} words" in alloc

    at_cap = " ".join(["Claims", "Intake", "Automation", "Triage"][:HEADLINE_PILLAR_MAX_WORDS])
    over_cap = at_cap + " Programs"
    ok = headline_resume_native_clarity_report(f"{_LEAD} | {at_cap} | Fraud Triage Systems | Workflow Orchestration")
    too_long = headline_resume_native_clarity_report(f"{_LEAD} | {over_cap} | Fraud Triage Systems | Workflow Orchestration")
    assert ok["opaque_segments"] == []
    assert too_long["opaque_segments"] == [over_cap]


def test_pillar_named_from_the_capability_theme_is_grounded() -> None:
    """The gate reads the same evidence fields the writer is told to name pillars from."""
    assert HEADLINE_PILLAR_GROUNDING_EVIDENCE_FIELDS == ("claim_text", "domain")
    ok, observed, failure = _grounding("Fraud Triage Systems")
    assert ok, failure
    assert observed["segments"][0]["grounded_tokens"] == ["fraud", "triage"]

    ok_unsupported, _, failure_unsupported = _grounding("Payments Settlement Systems")
    assert not ok_unsupported
    assert "shares zero content nouns" in str(failure_unsupported)


def test_generic_capability_name_is_grounded_by_its_own_words_in_the_evidence() -> None:
    fact = {**_FACT, "claim_text": "Ran 9 autonomous agents across 4 delivery teams with shared tool servers"}
    ok, observed, failure = _grounding("Agent Orchestration Architecture", fact)
    assert ok, failure
    support = observed["segments"][0]["semantic_support"]["supported_semantic_tokens"]
    assert set(support) >= {"agent", "orchestration"}

    # The same name cited to evidence that carries neither word stays ungrounded.
    ok_other, _, failure_other = _grounding("Agent Orchestration Architecture", {**_FACT, "technologies": [], "graph_skill_node_ids": []})
    assert not ok_other
    assert "zero non-generic content nouns" in str(failure_other)

    # Frame words in the evidence prove nothing on their own.
    framed = {**_FACT, "claim_text": "Scaled enterprise data systems on a shared platform", "domain": "", "technologies": [], "graph_skill_node_ids": []}
    frame_only = " ".join(w.title() for w in ("enterprise", "data", "systems"))
    assert all(w in HEADLINE_PILLAR_FRAME_WORDS for w in frame_only.lower().split())
    ok_frame, _, _ = _grounding(frame_only, framed)
    assert not ok_frame


def test_plural_pillar_word_counts_once_in_the_majority_rule() -> None:
    fact = {**_FACT, "claim_text": "Formed a partnership program with three integrators", "domain": ""}
    ok, observed, failure = _grounding("AI Partnership Ecosystems", fact)
    assert ok, failure
    assert observed["segments"][0]["ungrounded_tokens"] == ["ecosystem"]


def test_generic_words_shown_to_the_writer_are_generic_for_the_gate() -> None:
    missing = [w for w in HEADLINE_PILLAR_GENERIC_WORDS_SHOWN if w not in _HEADLINE_GENERIC_NOUN_STOPLIST]
    assert missing == []
    assert HEADLINE_PILLAR_GROUNDING_RULE in headline_pillar_contract_block()


def test_rewrite_prompts_state_the_same_pillar_rule() -> None:
    rule = headline_pillar_revision_rule()
    assert HEADLINE_PILLAR_NAMING_RULE in rule and HEADLINE_PILLAR_GROUNDING_RULE in rule
    for arm in ("literal_grounding", "resume_native_clarity", "governance_signal"):
        assert rule in _content_signal_emphasis(arm, [])
    repair = _build_headline_repair_prompt(
        f"{_LEAD} | Retry Ledger Architecture | Fraud Triage Systems | Workflow Orchestration",
        {"findings": ["natural_executive_clarity: Retry Ledger Architecture"]},
        [_FACT],
        {"target_title": "Head of Platform", "jd_text": "Own the platform roadmap."},
    )
    assert rule in repair
    assert "capability theme: Claims intake automation and fraud triage" in repair
    assert "2 to 5 words per segment" not in repair
