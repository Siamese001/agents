"""A résumé judge must give a reason and quote the draft on every verdict.

A YES is credited only with a stated reason and an exact quote from the draft; otherwise it
counts as NO. The quote is checked against the text the judge was actually shown, which the
live transport now carries from the judge packet to the scorer.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps_eval.graders.judge.v3_evaluator import JudgeV3SchemaError, verify_verbatim_evidence_span
from apps_rg.runtime.judges import executive_summary_x1d as x1d
from apps_rg.runtime.judges.v3_section_judge import (
    UNSUPPORTED_YES_CODE,
    build_section_v3_response_schema,
    evaluate_v3_judge_response_to_dict,
    get_apps_rg_v3_profile,
    judge_evidence_texts,
    render_section_v3_rubric,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import judge_quoted_failure_spans

DRAFT = "Led a 40-person applied AI group that shipped “human-in-the-loop” claims triage to 12 insurers."
REASON = "The draft names the shipped system and who used it."


def _response(section_id: str, overrides: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    profile = get_apps_rg_v3_profile(section_id)
    checks = {c.id: {"reason": REASON, "verdict": "YES", "evidence_span": "shipped"} for c in profile.checks}
    checks.update(overrides or {})
    return {"cold_read_takeaway": "A credible applied AI leader with shipped work.", "checks": checks, "failure_tags": []}


def _first_check(section_id: str) -> Any:
    return get_apps_rg_v3_profile(section_id).checks[0]


def test_rubric_and_schema_ask_for_a_reason_before_each_verdict() -> None:
    rubric = render_section_v3_rubric("competencies")
    assert "A YES quotes the words that earn it" in rubric
    assert '"reason":"...","verdict":"YES|NO"' in rubric
    schema = build_section_v3_response_schema("competencies")
    for spec in schema["properties"]["checks"]["properties"].values():
        assert list(spec["properties"])[:2] == ["reason", "verdict"]
        assert spec["required"][0] == "reason"


def test_quoted_yes_with_reason_is_credited() -> None:
    out = evaluate_v3_judge_response_to_dict(_response("role_narrative"), section_id="role_narrative", candidate_text=DRAFT)
    assert out["score"] == 1.0
    assert out["unsupported_yes_check_ids"] == []
    assert UNSUPPORTED_YES_CODE not in out["quality_flags"]


@pytest.mark.parametrize(
    "entry",
    [
        {"reason": REASON, "verdict": "YES", "evidence_span": ""},
        {"reason": REASON, "verdict": "YES", "evidence_span": "deployed claims automation"},  # paraphrase
        {"reason": REASON, "verdict": "YES", "evidence_span": "OMISSION: nothing missing"},
        {"reason": "", "verdict": "YES", "evidence_span": "shipped"},
        {"verdict": "YES", "evidence_span": "shipped"},
    ],
)
def test_unproven_yes_counts_as_no(entry: dict[str, Any]) -> None:
    check = _first_check("role_narrative")
    out = evaluate_v3_judge_response_to_dict(
        _response("role_narrative", {check.id: entry}), section_id="role_narrative", candidate_text=DRAFT
    )
    assert out["unsupported_yes_check_ids"] == [check.id]
    assert out["score"] == pytest.approx(1.0 - check.weight)
    assert out["dimension_verdicts"][check.id]["pass"] is False
    assert UNSUPPORTED_YES_CODE in out["dimension_verdicts"][check.id]["codes"]
    assert UNSUPPORTED_YES_CODE in out["quality_flags"]
    assert any(r.startswith(f"{check.id}: {UNSUPPORTED_YES_CODE}") for r in out["fail_reasons"])
    if check.critical:
        assert out["pass"] is False


def test_unproven_yes_is_not_fed_to_the_writer_as_a_quoted_span() -> None:
    check = _first_check("role_narrative")
    out = evaluate_v3_judge_response_to_dict(
        _response("role_narrative", {check.id: {"reason": REASON, "verdict": "YES", "evidence_span": ""}}),
        section_id="role_narrative",
        candidate_text=DRAFT,
    )
    assert out["findings"] == []
    assert judge_quoted_failure_spans([{**out, "pass": False, "provider_key": "slot1_judge"}]) == []


def test_quote_survives_curly_quotes_and_spacing_but_not_rewording() -> None:
    assert verify_verbatim_evidence_span('shipped "human-in-the-loop"  claims', candidate_text=DRAFT)
    assert not verify_verbatim_evidence_span("shipped human review claims", candidate_text=DRAFT)


def test_no_with_an_invented_quote_is_rejected_when_the_draft_is_known() -> None:
    check = _first_check("role_narrative")
    bad = _response("role_narrative", {check.id: {"reason": REASON, "verdict": "NO", "evidence_span": "led 400 engineers"}})
    with pytest.raises(JudgeV3SchemaError):
        evaluate_v3_judge_response_to_dict(bad, section_id="role_narrative", candidate_text=DRAFT)
    omission = _response("role_narrative", {check.id: {"reason": REASON, "verdict": "NO", "evidence_span": "OMISSION: no team size"}})
    out = evaluate_v3_judge_response_to_dict(omission, section_id="role_narrative", candidate_text=DRAFT)
    assert out["dimension_verdicts"][check.id]["pass"] is False


def test_evidence_texts_come_from_what_the_judge_was_shown() -> None:
    packet = {
        "candidate_output": {"bullets": [{"text": "Shipped claims triage"}], "narrative_sentence": "Led the group."},
        "allowed_fact_packet": {"facts": [{"claim_text": "40-person applied AI group"}]},
        "targeting_context": {"target_role": "Chief AI Officer"},
        "rubric_ref": "never quoted",
    }
    candidate, source = judge_evidence_texts(packet)
    assert "Shipped claims triage" in candidate and "Led the group." in candidate
    assert "40-person applied AI group" in source and "Chief AI Officer" in source
    assert "never quoted" not in candidate + source


def test_live_reply_parse_checks_quotes_against_the_draft(tmp_path: Path) -> None:
    check = _first_check("role_narrative")
    reply = _response("role_narrative", {check.id: {"reason": REASON, "verdict": "YES", "evidence_span": "led 400 engineers"}})
    out = x1d._finish_judge_text_parse(
        provider_key="slot1_judge",
        input_hash="h",
        model_name="m",
        raw_path=tmp_path / "raw.json",
        text=json.dumps(reply),
        section_id="role_narrative",
        candidate_text=DRAFT,
    )
    assert out.dimension_verdicts[check.id]["pass"] is False
    assert UNSUPPORTED_YES_CODE in out.quality_flags


def test_panel_context_carries_the_judge_packet_texts(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.judges import x1d_panel_adapters, x1d_panel_bridge
    from apps_rg.runtime.judges.x1d_panel_context import X1dPanelProviderContext

    seen: dict[str, Any] = {}

    def fake_call(*_args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return x1d._make_blocked_output("slot1_judge", "h", "BLOCKED_PROVIDER_UNAVAILABLE", "NOPE", "stop")

    monkeypatch.setattr(x1d, "_call_openai", fake_call)
    candidate, source = judge_evidence_texts(
        {"candidate_output": {"resume_display_text": DRAFT}, "allowed_fact_packet": [{"claim_text": "40-person group"}]}
    )
    ctx = X1dPanelProviderContext(
        provider_key="slot1_judge", api_key="k", model="m", input_hash="h", model_source="s",
        model_requested="m", section_id="ibm_narrative", candidate_text=candidate, source_text=source,
    )
    contract = x1d_panel_bridge.build_core_contract_from_packet({"section": "ibm_narrative"}, "prompt")
    try:
        x1d_panel_adapters.build_panel_adapter(ctx).invoke(contract)
    except x1d_panel_adapters.AdapterInvokeError:
        pass
    assert seen["candidate_text"] == DRAFT
    assert "40-person group" in seen["source_text"]
