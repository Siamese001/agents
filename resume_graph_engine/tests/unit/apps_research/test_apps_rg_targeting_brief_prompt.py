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
    assert "## JD Complement" in text
    assert "## Company DNA & Operating Model" in text
    assert "## Partnership / Ecosystem Motion" in text
    assert "apps_lic Outreach Angles" in text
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


def test_gemini_synthesize_plain_places_static_system_prompt_prefix_first(monkeypatch) -> None:
    from apps_research.engines.company_brief_engine import CompanyBriefEngine
    from apps_research.prompt_assembly.consumer_briefs import CONSUMER_BRIEF_STATIC_SYSTEM_PROMPT

    captured_messages = []

    def fake_invoke(*, messages, max_completion_tokens=None, application_validator=None, **_kwargs):
        captured_messages.extend(messages)
        text = "# Company - Role briefing packet"
        out = application_validator(text) if application_validator else text
        return SimpleNamespace(
            output=out,
            receipt={"observed_model": "gemini-4-neon-medium"},
        )

    monkeypatch.setattr(
        "apps_research.engines.company_brief_engine.invoke_ide_cli_company_brief",
        fake_invoke,
    )
    engine = CompanyBriefEngine()
    out = engine._gemini_synthesize_plain(prompt="Dynamic user research payload")
    assert out == "# Company - Role briefing packet"
    assert len(captured_messages) == 2
    assert captured_messages[0]["role"] == "system"
    assert captured_messages[0]["content"] == CONSUMER_BRIEF_STATIC_SYSTEM_PROMPT
    assert "INVARIANT GROUNDING, EXCLUSION & CACHE PREFIX RULES" in captured_messages[0]["content"]
    assert captured_messages[1]["role"] == "user"
    assert captured_messages[1]["content"] == "Dynamic user research payload"

