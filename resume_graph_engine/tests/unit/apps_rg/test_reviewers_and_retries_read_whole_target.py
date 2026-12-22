"""The whole-resume judge, the brief filter, the Skills retry and the research writer keep what their rules allow."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_research.airlocks.briefing_injection_airlock import sanitize_briefing_content
from apps_research.engines import company_brief_engine as engine
from apps_research.types.apps_rg_targeting_brief_contract import BRIEFING_PROFILES
from apps_rg.runtime.internal.final_resume_assembler import _resolve_full_resume_jd_context
from apps_rg.runtime.sections import competencies_lane_runtime as skills_lane

LONG_JD = "Role overview.\n" + "Context line.\n" * 500 + "Qualifications: ten years leading platform teams."
LONG_BRIEF = "Company overview.\n" + "Finding line.\n" * 500 + "Do Not Use As Proof: press coverage."


def _ingress(tmp_path: Path, **paths: str) -> Path:
    out = tmp_path / "run" / "aggregate"
    out.mkdir(parents=True)
    (tmp_path / "run" / "ingress_raw.json").write_text(json.dumps(paths), encoding="utf-8")
    return out


def test_whole_resume_judge_reads_the_whole_job_and_the_whole_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("APPS_RG_JD_TEXT", raising=False)
    (tmp_path / "jd.txt").write_text(LONG_JD, encoding="utf-8")
    (tmp_path / "brief.md").write_text(LONG_BRIEF, encoding="utf-8")
    out = _ingress(tmp_path, jd=str(tmp_path / "jd.txt"), manual_brief=str(tmp_path / "brief.md"))
    context = _resolve_full_resume_jd_context(output_dir=out)
    assert LONG_JD in context and LONG_BRIEF in context


def test_whole_resume_judge_never_borrows_another_jobs_description(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("APPS_RG_JD_TEXT", raising=False)
    stand_in = tmp_path / "src/apps_rg/config/targeting/anthropic_applied_ai_research_engineer_jd.txt"
    stand_in.parent.mkdir(parents=True)
    stand_in.write_text("Another company's job.", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert _resolve_full_resume_jd_context(output_dir=_ingress(tmp_path)) == ""


@pytest.mark.parametrize("profile_id", ["apps_lic", "apps_rg"])
def test_brief_filter_keeps_a_brief_its_own_contract_allows(profile_id: str) -> None:
    profile = BRIEFING_PROFILES[profile_id]
    width = profile.max_total_chars // profile.max_bullets - 2
    brief = "\n".join(("- " + f"finding {i} " + "x" * width)[:width] for i in range(profile.max_bullets))
    bounds = {} if profile_id == "apps_lic" else {
        "max_chars": profile.max_total_chars, "max_bullets": profile.max_bullets
    }
    clean, receipt = sanitize_briefing_content(brief, **bounds)
    assert clean == brief and receipt.bullet_count == profile.max_bullets


def test_skills_retry_states_the_word_rule_the_gate_applies(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict] = []

    def _capture(payload, *args, **kwargs):
        sent.append(payload)
        raise RuntimeError("captured")

    monkeypatch.setattr(skills_lane, "generate_section", _capture)
    retry = next(
        fn for fn in vars(skills_lane).values()
        if callable(fn) and "One repair turn when a competency term copies" in (getattr(fn, "__doc__", "") or "")
    )
    with pytest.raises(RuntimeError, match="captured"):
        import inspect

        args = {n: [] if n == "messages" else {} for n, p in inspect.signature(retry).parameters.items()
                if p.default is inspect.Parameter.empty}
        args.update({k: "x" for k in ("raw_output", "bad_term") if k in args})
        retry(**args)
    text = sent[0]["messages"][-1]["content"]
    assert f"{skills_lane.COMPETENCIES_TERM_MIN_WORDS} to {skills_lane.COMPETENCIES_TERM_MAX_WORDS} words" in text
    assert "max 5 words" not in text


def test_research_writer_reads_all_notes_that_fit() -> None:
    findings = {f"topic {i}": f"note {i} " + "n" * 3_900 + f" end-{i}" for i in range(8)}
    prompt = engine.CompanyBriefEngine._build_synthesis_prompt(topic="Co", findings=findings, jd_facets=[])
    assert all(f"end-{i}" in prompt for i in range(8))


@pytest.mark.parametrize("topics", [1, 8, 20])
def test_oversized_notes_are_cut_at_a_note_and_stay_inside_the_budget(topics: int) -> None:
    blob = "\n\n".join(f"- note {i}: " + "n" * 700 + " END" for i in range(300))
    prompt = engine.CompanyBriefEngine._build_synthesis_prompt(
        topic="Co", findings={f"topic {i}": blob for i in range(topics)}, jd_facets=["anchor"] * 25
    )
    engine._enforce_company_brief_prompt_budget(prompt)
    for section in prompt.split("### ")[1:]:
        notes = section.split("\n\nSynthesize and return")[0].rstrip()
        assert notes.endswith("END")
