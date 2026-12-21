"""Wave 20 Gap 1 regression tests: CompanyBriefEngine Judge v3 bounded repair retry & forensic logging."""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from apps_eval.graders.judge.v3_evaluator import JudgeV3Scorecard
from apps_research.engines.company_brief_engine import CompanyBriefEngine


def _make_scorecard(
    *,
    passed: bool,
    score: float,
    failed_checks: tuple[str, ...] = (),
    rationale: str = "",
) -> JudgeV3Scorecard:
    checks = {
        "verified_signal_provenance": {
            "verdict": "NO" if "verified_signal_provenance" in failed_checks else "YES",
            "evidence_span": "Unverified initiative claim" if "verified_signal_provenance" in failed_checks else "",
        },
        "cold_consumer_clarity": {
            "verdict": "NO" if "cold_consumer_clarity" in failed_checks else "YES",
            "evidence_span": "Opaque shorthand phrase" if "cold_consumer_clarity" in failed_checks else "",
        },
    }
    return JudgeV3Scorecard(
        schema_version="judge_v3_scorecard.v1",
        profile_id="company_research_brief:targeting_brief_handoff",
        cluster="company_research_brief",
        rubric_sha256="a" * 64,
        artifact_id="targeting_brief:Acme Insurer",
        artifact_sha256="b" * 64,
        bundle_digest="c" * 64,
        author_model_family="neon",
        judge_model_id="gemini-4-carbon-medium",
        judge_model_family="google",
        evaluator_kind="llm_judge_v3",
        llm_judge_executed=True,
        status="PASSED" if passed else "FAILED",
        passed=passed,
        normalized_unit_score=score,
        pass_threshold=0.80,
        critical_veto_triggered=not passed,
        cold_read_takeaway=rationale,
        checks=checks,
        failed_check_ids=failed_checks,
        failure_tags=("HALLUCINATED_FACT", "OPAQUE_SHORTHAND") if not passed else (),
        preflight_failed_gates=(),
    )


def _stub_engine(
    monkeypatch: pytest.MonkeyPatch,
    *,
    judge_sequence: list[JudgeV3Scorecard],
) -> tuple[CompanyBriefEngine, list[dict[str, Any]]]:
    engine = CompanyBriefEngine()
    synth_calls: list[dict[str, Any]] = []

    monkeypatch.setenv("APPS_RESEARCH_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setattr(engine, "_resolve_jd_context", lambda _inp: {"company_name": "Acme Insurer"})
    monkeypatch.setattr(
        engine,
        "_run_research_adaptive",
        lambda **_kw: {"company_basics": "- Acme Insurer is a regulated mutual insurer (https://acme.example)."},
    )
    monkeypatch.setattr(
        engine,
        "_run_research_v2",
        lambda **_kw: {"company_basics": "- Acme Insurer is a regulated mutual insurer (https://acme.example)."},
    )
    monkeypatch.setattr(engine, "_load_jd_facets", lambda _anchor: ["GenAI", "MLOps"])

    def _fake_synthesize(**kwargs: Any) -> dict[str, Any]:
        synth_calls.append(dict(kwargs))
        attempt_idx = len(synth_calls)
        return {
            "synthesis_template": "apps_rg_targeting_brief_synthesis_v1",
            "targeting_brief_disposition": "SEALED",
            "apps_rg_targeting_brief_markdown": f"# Acme Insurer targeting brief attempt {attempt_idx}\n- Verified signal.",
            "apps_rg_targeting_brief_sidecar": {"company_name": "Acme Insurer", "handoff_eligible": True},
            "apps_rg_targeting_brief_plan": {
                "answer": {"attempt": attempt_idx},
                "text": f"# Acme Insurer targeting brief attempt {attempt_idx}",
                "items": [{"place": 'fact 3 in section "leadership"', "text": "Unverified initiative claim. [1]"}],
            },
        }

    monkeypatch.setattr(engine, "_synthesize", _fake_synthesize)
    monkeypatch.setattr(
        engine,
        "_build_c0_bundle",
        lambda **_kw: {
            "synthesis_guidance": {},
            "source_portfolio_summary": {"source_urls": ["https://acme.example"]},
        },
    )
    monkeypatch.setattr(engine, "_evaluate_c0_pa_gate", lambda **_kw: ("PASS", "", ""))
    monkeypatch.setattr(engine, "_targeting_c0_gate_allows_handoff", lambda **_kw: True)
    monkeypatch.setattr(
        engine,
        "_assemble_brief",
        lambda *, topic, synthesis: {"company": topic, "overview": "Regulated mutual insurer."},
    )

    cards_iter = iter(judge_sequence)

    def _fake_ide_judge(**_kw: Any) -> tuple[Any, JudgeV3Scorecard]:
        return MagicMock(passed=True), next(cards_iter)

    monkeypatch.setattr(
        "apps_research.engines.judges.v3_brief_judge.run_research_brief_ide_cli_judge",
        _fake_ide_judge,
    )
    return engine, synth_calls


def test_wave20_judge_v3_bounded_repair_retry_recovers_on_attempt_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Attempt 1 fails Judge v3 stochastically, CompanyBriefEngine runs ONE bounded repair
    pass with failed check IDs + rationale and accepts Attempt 2 when it passes."""
    fail_card = _make_scorecard(
        passed=False,
        score=0.45,
        failed_checks=("verified_signal_provenance", "cold_consumer_clarity"),
        rationale="Contains an unverified initiative claim and opaque shorthand.",
    )
    pass_card = _make_scorecard(
        passed=True,
        score=1.0,
        failed_checks=(),
        rationale="Grounded, clear, and concise company targeting brief.",
    )
    engine, synth_calls = _stub_engine(monkeypatch, judge_sequence=[fail_card, pass_card])

    brief = engine.execute({"topic": "Acme Insurer", "depth": "standard"})

    assert len(synth_calls) == 2
    assert "verified_signal_provenance" in synth_calls[1]["judge_v3_repair_guidance"]
    assert "cold_consumer_clarity" in synth_calls[1]["judge_v3_repair_guidance"]
    assert "Unverified initiative claim" in synth_calls[1]["judge_v3_repair_guidance"]
    assert 'It was printed from: fact 3 in section "leadership"' in synth_calls[1]["judge_v3_repair_guidance"]
    assert synth_calls[1]["prior_brief_plan"]["answer"] == {"attempt": 1}
    assert "prior_brief_plan" not in synth_calls[0]

    assert brief["targeting_brief_disposition"] == "SEALED"
    assert "attempt 2" in brief["apps_rg_targeting_brief_text"]
    assert brief["judge_v3_forensics"]["attempt_count"] == 2
    assert brief["judge_v3_forensics"]["repair_attempted"] is True
    assert brief["judge_v3_forensics"]["repair_succeeded"] is True
    assert brief["judge_v3_forensics"]["prior_failed_check_ids"] == [
        "verified_signal_provenance",
        "cold_consumer_clarity",
    ]
    sub_by_id = {row["sub_stage_id"]: row for row in brief["_sub_stages"]}
    assert sub_by_id["research.judge_v3_repair"]["status"] == "PASS"
    assert sub_by_id["research.judge_v3"]["status"] == "PASS"
    assert sub_by_id["research.judge_v3"]["meta"]["attempt_count"] == 2


def test_wave20_judge_v3_bounded_repair_retry_blocks_with_forensics_when_attempt_2_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Attempt 2 also fails Judge v3, the brief stays strictly BLOCKED (zero threshold
    lowering) and preserves failed_check_ids, rationale_snippet, and attempt_count in forensics."""
    fail_1 = _make_scorecard(
        passed=False,
        score=0.45,
        failed_checks=("verified_signal_provenance", "cold_consumer_clarity"),
        rationale="Attempt 1 unverified claim.",
    )
    fail_2 = _make_scorecard(
        passed=False,
        score=0.55,
        failed_checks=("verified_signal_provenance",),
        rationale="Attempt 2 still retains an uncorroborated claim.",
    )
    engine, synth_calls = _stub_engine(monkeypatch, judge_sequence=[fail_1, fail_2])

    brief = engine.execute({"topic": "Acme Insurer", "depth": "standard"})

    assert len(synth_calls) == 2
    assert brief["targeting_brief_disposition"] == "BLOCKED"
    assert brief["handoff_eligible"] is False
    assert brief["apps_rg_targeting_brief_text"] == ""
    assert brief["company_brief_text"] == ""
    assert "verified_signal_provenance" in brief["targeting_brief_block_reason"]

    forensics = brief["judge_v3_forensics"]
    assert forensics["attempt_count"] == 2
    assert forensics["repair_attempted"] is True
    assert forensics["repair_succeeded"] is False
    assert forensics["failed_check_ids"] == ["verified_signal_provenance"]
    assert "uncorroborated claim" in forensics["rationale_snippet"]

    sub_by_id = {row["sub_stage_id"]: row for row in brief["_sub_stages"]}
    assert sub_by_id["research.judge_v3_repair"]["status"] == "FAIL"
    assert sub_by_id["research.judge_v3"]["status"] == "FAIL"
    assert sub_by_id["research.judge_v3"]["meta"]["failed_check_ids"] == ["verified_signal_provenance"]
    assert "uncorroborated claim" in sub_by_id["research.judge_v3"]["meta"]["rationale_snippet"]


def test_judge_v3_timeout_blocks_brief_and_reports_blocked_not_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A judge that never ran (agy timeout -> BLOCKED_IDE_CLI_CALL_FAILED) fail-closes the brief;
    its sub-stage must say BLOCKED instead of PASS (live FairSquare run showed all-PASS + no brief)."""
    import dataclasses

    blocked = dataclasses.replace(
        _make_scorecard(passed=False, score=0.0, failed_checks=(), rationale=""),
        llm_judge_executed=False,
        status="BLOCKED_IDE_CLI_CALL_FAILED",
        critical_veto_triggered=False,
        failure_tags=(),
    )
    engine, synth_calls = _stub_engine(monkeypatch, judge_sequence=[blocked])

    brief = engine.execute({"topic": "Acme Insurer", "depth": "standard"})

    assert len(synth_calls) == 1  # no repair retry for a judge that never ran
    assert brief["targeting_brief_disposition"] == "BLOCKED"
    assert brief["company_brief_text"] == ""
    assert brief["targeting_brief_block_reason"].startswith("judge_v3_failed:BLOCKED_IDE_CLI_CALL_FAILED")
    sub_by_id = {row["sub_stage_id"]: row for row in brief["_sub_stages"]}
    assert sub_by_id["research.judge_v3"]["status"] == "BLOCKED"


def test_research_judge_timeout_scales_with_effort_and_env_override() -> None:
    from apps_research.engines.judges import v3_brief_judge as vj

    assert vj._research_judge_timeout_s("medium", {}) == vj.DEFAULT_RESEARCH_JUDGE_TIMEOUT_S == 420
    assert vj._research_judge_timeout_s("high", {}) == vj.HIGH_EFFORT_RESEARCH_JUDGE_TIMEOUT_S == 480
    assert vj._research_judge_timeout_s("high", {vj.RESEARCH_JUDGE_TIMEOUT_ENV: "90"}) == 90
