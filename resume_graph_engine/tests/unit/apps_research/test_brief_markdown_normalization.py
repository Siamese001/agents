"""Regression tests for apps_research brief markdown normalization."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from apps_research.engines.company_brief_engine import (
    CompanyBriefEngine,
)
from apps_research.config.model_pins import (
    apps_rg_handoff_judge_pin,
    company_brief_generation_pin,
)
from apps_research.types.apps_rg_targeting_brief_contract import (
    BRIEFING_PROFILES,
    normalize_markdown_brief_text,
    normalize_targeting_brief_text,
    validate_targeting_brief_text,
)
from resume_graph_engine.tests.support.stub_brief_plan import stub_brief_plan

_TARGETING_JD_CONTEXT = {
    "company_name": "Acme Co",
    "output_format": "apps_rg_targeting_brief_v1",
    "synthesis_template": "apps_rg_targeting_brief_synthesis_v1",
    "jd_context": {"role": "SVP IT Strategy"},
}

_GENERATION_PIN = company_brief_generation_pin()
_JUDGE_PIN = apps_rg_handoff_judge_pin()

_PASS_X2_RECEIPT = {
    "schema_version": "apps_research.apps_rg_handoff_x2_judge_receipt.v1",
    "gate_id": "X2_RESEARCH_SEMANTIC_GATE",
    "judge_name": _JUDGE_PIN.provider_key,
    "judge_provider": _JUDGE_PIN.provider,
    "judge_model_requested": _JUDGE_PIN.model,
    "judge_model": _JUDGE_PIN.model,
    "thinking_level": _JUDGE_PIN.reasoning_effort,
    "model_observation_status": "OBSERVED_PROVIDER_RESPONSE",
    "threshold": 0.75,
    "model_backed": True,
    "status": "PASS",
    "score": 0.91,
    "verdict": "PASS",
    "provider_status": "MODEL_BACKED_PASS",
}

def test_targeting_normalizer_preserves_jd_dense_bullet_for_rejection() -> None:
    jd = "Lead enterprise data platform strategy for the insurance division."
    draft = (
        "Acme Co (ACME) - SVP IT Strategy targeting brief\n"
        "| SVP IT Strategy | band | Reports to CIO (2026) |\n\n"
        "=== STRATEGIC MANDATE ===\n"
        "- lead enterprise data platform strategy for the insurance division and manage the change while coordinating with architecture and governance teams to keep delivery aligned with the business.\n\n"
        "=== LEADERSHIP ===\n"
        "- The stakeholder map crosses business, technology, and operations.\n\n"
        "=== AI, DATA, PLATFORM, ARCHITECTURE SIGNALS ===\n"
        "- Platform modernization needs to remain measurable and specific.\n"
    )

    normalized = normalize_targeting_brief_text(draft, jd_text=jd)
    validation = validate_targeting_brief_text(normalized, jd_text=jd)

    assert not validation.valid
    assert "jd_restatement_in_bullet" in validation.violations
    assert any(
        str(v).startswith("jd_restatement_in_bullet_text:")
        for v in validation.violations
    )
    assert "lead enterprise data platform strategy" in normalized.lower()
    assert all(len(line) <= 240 for line in normalized.splitlines() if line.strip())


_JD_TEXT = "Lead enterprise data platform strategy for the insurance division."
_FACT = "Acme is a mid-cap insurer with verified scale"


def _synthesize_with(monkeypatch, answer_to: Callable[[str], str], *, more_facts: str = "") -> tuple[dict, list[str]]:
    """Run the targeting-brief synthesis with a stand-in writer; returns its result and the prompts it sent."""
    engine = CompanyBriefEngine()
    engine._last_targeting_generation_model_observed = _GENERATION_PIN.model
    prompts: list[str] = []

    def _fake_llm(prompt: str) -> dict:
        prompts.append(prompt)
        return json.loads(answer_to(prompt))

    monkeypatch.setattr(engine, "_call_llm_brief_plan", _fake_llm)
    monkeypatch.setattr(engine, "_run_apps_rg_handoff_x2_judge", lambda **_kwargs: dict(_PASS_X2_RECEIPT))
    result = engine._synthesize_apps_rg_targeting_brief(
        topic="Acme Co",
        findings={"overview": f"- Acme profile: {_FACT}. (https://acme.example.com/about){more_facts}"},
        jd_context={**_TARGETING_JD_CONTEXT, "jd_text": _JD_TEXT},
        jd_anchor=None,
    )
    return result, prompts


def test_targeting_synthesis_corrects_a_topic_that_repeats_the_jd_once(monkeypatch) -> None:
    repeats_jd = [{"topic": "enterprise data platform strategy of the insurer", "fact_ids": [1]}]

    def _answer_to(prompt: str) -> str:
        first = "YOUR LAST ANSWER WAS REFUSED" not in prompt
        return stub_brief_plan(prompt, **({"resume_emphasis": repeats_jd} if first else {}))

    synthesized, prompts = _synthesize_with(monkeypatch, _answer_to)

    assert synthesized["targeting_brief_disposition"] == "SEALED"
    assert _FACT in synthesized["apps_rg_targeting_brief_markdown"]
    first, correction = prompts
    assert correction.startswith(first)
    assert '"enterprise data platform strategy": 4 or more words in a row from the JD' in correction
    assert "at most 8,000 characters" in first


def test_targeting_synthesis_fits_an_over_budget_plan_without_a_second_writer_call(monkeypatch) -> None:
    """A plan that shows too many facts loses its last ones; the writer is not asked again."""
    more_facts = "".join(
        f"\n- Acme plant {n}: Acme plant {n} insures {n}00 farms {'in the northern river valleys ' * 6}every year. "
        f"(https://acme.example.com/plants/{n})"
        for n in range(1, 41)
    )

    def _show_all(prompt: str) -> str:
        sections = json.loads(stub_brief_plan(prompt))["sections"]
        shown = {number for numbers in sections.values() for number in numbers}
        offered = {int(number) for number in re.findall(r"(?m)^\[(\d+)\] ", prompt)}
        sections["technology"] += sorted(offered - shown)
        return stub_brief_plan(prompt, sections=sections)

    synthesized, prompts = _synthesize_with(monkeypatch, _show_all, more_facts=more_facts)

    sidecar = synthesized["apps_rg_targeting_brief_sidecar"]
    budget_repair = sidecar["budget_repair"]
    assert synthesized["targeting_brief_disposition"] == "SEALED"
    assert len(prompts) == 1
    assert synthesized["targeting_brief_char_count"] <= BRIEFING_PROFILES["apps_rg"].max_total_chars
    assert budget_repair["applied"] is True
    assert budget_repair["before_char_count"] > budget_repair["after_char_count"]
    offered = len(re.findall(r"(?m)^\[\d+\] ", prompts[0]))
    assert len(sidecar["facts_shown"]) == offered - len(budget_repair["dropped_fact_ids"])


def test_consumer_brief_path_normalizes_output(monkeypatch) -> None:
    engine = CompanyBriefEngine()
    long_line = "- " + ("company context and operating pressure " * 12)
    monkeypatch.setattr(
        engine,
        "_call_llm_plain_markdown",
        lambda prompt: (
            "Acme Co briefing\n\n"
            "=== RESEARCH SUMMARY ===\n"
            f"{long_line}\n"
        ),
    )

    synthesized = engine._synthesize_consumer_brief(
        topic="Acme Co",
        findings={"overview": "Acme is a mid-cap insurer with verified scale."},
        jd_context={"company_name": "Acme Co"},
        jd_anchor=None,
        template_id="downstream_research_substrate_v1",
        output_key="downstream_research_substrate_text",
        disposition_key="downstream_research_substrate_disposition",
        block_reason_key="downstream_research_substrate_block_reason",
    )

    assert synthesized.get("downstream_research_substrate_disposition") == "SEALED"
    brief = synthesized["downstream_research_substrate_text"]
    assert brief.strip()
    assert all(len(line) <= 240 for line in brief.splitlines() if line.strip())
    assert normalize_markdown_brief_text(brief, profile="apps_rg") == brief
