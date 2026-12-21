"""Unit tests for apps_rg targeting brief prompt SSOT."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

from apps_research.prompt_assembly.apps_rg_targeting_brief import (
    apps_rg_targeting_brief_enabled,
    build_targeting_brief_prompt,
    extract_jd_text,
    format_research_findings,
    load_targeting_brief_prompt_template,
)


def test_prompt_template_loads_and_contains_sections() -> None:
    text = load_targeting_brief_prompt_template()
    assert "## Beyond the Job Description" in text
    assert "## Company DNA & Operating Model" in text
    assert "## Partnership / Ecosystem Motion" in text
    assert "## Outreach Angles" in text
    assert "{{jd_text}}" in text
    assert "{{research_notes}}" in text


def test_build_targeting_brief_prompt_replaces_placeholders() -> None:
    out = build_targeting_brief_prompt(
        jd_text="VP Agentic AI at AIG",
        research_notes="- Q1 NPW $5.6B",
        target_entity="AIG",
    )
    assert "VP Agentic AI at AIG" in out
    assert "- Q1 NPW $5.6B" in out
    assert "AIG" in out
    assert "{{jd_text}}" not in out
    assert "complement the JD" in out
    assert "company-DNA layer" in out


def test_apps_rg_targeting_brief_enabled_from_jd_context() -> None:
    assert apps_rg_targeting_brief_enabled(
        jd_context={"output_format": "apps_rg_targeting_brief_v1"}
    )
    assert not apps_rg_targeting_brief_enabled(jd_context={})


def test_extract_jd_text_from_context_and_file(tmp_path: Path) -> None:
    assert extract_jd_text(jd_context={"content": "Full JD body"}) == "Full JD body"
    jd_file = tmp_path / "jd.txt"
    jd_file.write_text("File JD", encoding="utf-8")
    logging.info("C3 write receipt: targeting brief JD fixture written")
    assert extract_jd_text(jd_context={}, jd_anchor=jd_file) == "File JD"


def test_format_research_findings_skips_empty() -> None:
    blob = format_research_findings({"overview": "x", "empty": ""})
    assert "### overview" in blob
    assert "empty" not in blob


def test_extract_jd_text_enforces_max_chars_compaction() -> None:
    oversized = "Enterprise AI Architecture " * 1000
    compacted = extract_jd_text(jd_context={"content": oversized}, max_chars=12000)
    assert len(compacted) == 12000
    assert compacted.endswith("...")


def test_draft_synthesize_plain_places_static_system_prompt_prefix_first(monkeypatch) -> None:
    from apps_research.config.model_pins import company_brief_generation_pin
    from apps_research.engines.company_brief_engine import CompanyBriefEngine
    from apps_research.prompt_assembly.consumer_briefs import CONSUMER_BRIEF_STATIC_SYSTEM_PROMPT

    captured_messages = []

    def fake_invoke(*, messages, max_completion_tokens=None, application_validator=None, **_kwargs):
        captured_messages.extend(messages)
        text = "# Company - Role briefing packet"
        out = application_validator(text) if application_validator else text
        return SimpleNamespace(
            output=out,
            receipt={"observed_model": company_brief_generation_pin().model},
        )

    monkeypatch.setattr(
        "apps_research.engines.company_brief_engine.invoke_ide_cli_company_brief",
        fake_invoke,
    )
    engine = CompanyBriefEngine()
    out = engine._draft_synthesize_plain(prompt="Dynamic user research payload")
    assert out == "# Company - Role briefing packet"
    assert len(captured_messages) == 2
    assert captured_messages[0]["role"] == "system"
    assert captured_messages[0]["content"] == CONSUMER_BRIEF_STATIC_SYSTEM_PROMPT
    assert "INVARIANT GROUNDING, EXCLUSION & CACHE PREFIX RULES" in captured_messages[0]["content"]
    assert captured_messages[1]["role"] == "user"
    assert captured_messages[1]["content"] == "Dynamic user research payload"



def test_targeting_prompt_states_every_word_and_dash_the_brief_judge_lint_rejects() -> None:
    """Prompt-validator symmetry: the writer is told every banned word the Stage A preflight rejects."""
    from apps_eval.graders.judge.preflight_lint import AI_BUZZWORDS, run_preflight_lint

    out = build_targeting_brief_prompt(jd_text="Chief AI Officer", research_notes="- note", target_entity="Acme")
    assert "{{anti_ai_style_rule}}" not in out
    for word in AI_BUZZWORDS:
        assert word in out, word
    assert "em-dashes" in out
    for word in AI_BUZZWORDS:
        receipt = run_preflight_lint(f"The team will {word} results.", enforce_anti_ai_filter=True)
        assert "anti_ai_buzzword_violation" in receipt.failed_gates, word


def test_targeting_repair_prompt_states_the_same_style_bans() -> None:
    """The bounded Judge v3 repair prompt carries the same banned words as the first-pass prompt."""
    from apps_eval.graders.judge.preflight_lint import AI_BUZZWORDS
    from apps_research.engines.company_brief.targeting_brief import _CompanyBriefTargetingBriefMixin

    captured: list[str] = []

    class _Writer(_CompanyBriefTargetingBriefMixin):
        def _call_llm_plain_markdown(self, prompt: str) -> str:
            captured.append(prompt)
            return "# Repaired"

    out = _Writer()._repair_apps_rg_targeting_brief_markdown(
        company_name="Acme",
        draft_markdown="# Draft",
        jd_text="Chief AI Officer",
        research_notes="- note",
        gate_verdict="PASS",
        gate_reason="judge_v3_repair",
        violations=("judge_v3_failed",),
    )
    assert out == "# Repaired"
    for word in AI_BUZZWORDS:
        assert word in captured[0], word
