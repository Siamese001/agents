"""A reused frozen research brief skips both judge calls and the web retrieval that only fed them.

Operator decision (12/20/2026): a frozen brief was judged when it was frozen, so a run that reuses it
must not judge it again. The entry records both verdicts (the apps_rg handoff judge, X2, and the brief
judge, Judge v3); the reusing run makes no retrieval, generation or judge call, hands off the frozen
judge receipt, and says plainly that both judges were skipped, citing the frozen verdicts. An entry
without a recorded pass from both judges fails the run closed before any retrieval.

Every test builds its job through APIs that also exist before this change, so each one fails there.
"""

from __future__ import annotations

import json
import hashlib
from argparse import Namespace
from pathlib import Path

import pytest

import apps_research.integrations.apps_rg_handoff as handoff
import apps_research.integrations.search_retrieval as search_retrieval
from apps_research.config.model_pins import apps_rg_handoff_judge_pin
from apps_research.engines.company_brief import frozen_brief as fb
from apps_research.integrations.governed_research_run import GovernedResearchRun
from apps_research.types.research_types import ResearchRequest
from apps_rg.prerequisites.briefing_validator import validate_apps_research_handoff
from tests.unit.apps_research.test_apps_rg_handoff_canonical_exit import _VALID_BRIEF, _sidecar

JD = "Lead partner solution architecture for Claude.\nOwn the agent platform roadmap."
OPERATOR = "# Company briefing\nThe company builds agent platforms."
COMPANY = "Anthropic"
ROLE = "Manager Applied AI Architecture Partnerships"
SOURCE_TRACE = "trace-source-run"
REUSE_TRACE = "trace-reuse-run"
BRIEF = _VALID_BRIEF.strip()
SOURCE_URLS = ["https://example.com/company", "https://example.com/partners"]


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "frozen_store"
    monkeypatch.setenv(fb.FROZEN_BRIEF_DIR_ENV, str(path))
    monkeypatch.delenv(fb.REFRESH_FROZEN_BRIEF_ENV, raising=False)
    monkeypatch.delenv("APPS_RESEARCH_APPS_RG_TARGETING_BRIEF", raising=False)
    return path


def _scorecard(*, passed: bool) -> dict:
    return {
        "profile_id": "company_research_brief:targeting_brief_handoff",
        "verdict": "PASS" if passed else "FAIL",
        "status": "PASSED" if passed else "FAILED",
        "passed": passed,
        "normalized_unit_score": 0.93 if passed else 0.41,
        "pass_threshold": 0.8,
        "judge_model_id": apps_rg_handoff_judge_pin().model,
        "judge_model_family": "judge-family",
        "llm_judge_executed": True,
        "critical_veto_triggered": False,
        "rubric_sha256": "1" * 64,
        "artifact_sha256": "2" * 64,
        "conversation_id": "conversation-1",
    }


def judged_company_brief(
    *,
    trace_id: str = SOURCE_TRACE,
    judge_v3_passed: bool = True,
    with_scorecard: bool = True,
) -> dict:
    """``company_brief.json`` of a run that generated and judged ``BRIEF`` itself."""
    brief = {
        "company_brief_text": BRIEF,
        "targeting_brief_disposition": "SEALED",
        "apps_rg_targeting_brief_sidecar": _sidecar(BRIEF, trace_id=trace_id),
        "_gate_verdict": "PASS",
        "_depth_profile": "COMPANY_BRIEF_STANDARD",
        "_c0_bundle": {
            "synthesis_guidance": {"gate_verdict": "PASS"},
            "source_portfolio_summary": {"source_urls": list(SOURCE_URLS)},
            "claim_evidence_map": {"supported_count": 4},
            "jd_context": {"content": JD},
        },
    }
    if with_scorecard:
        brief["_targeting_judge_v3_scorecard"] = _scorecard(passed=judge_v3_passed)
        brief["judge_v3_forensics"] = {
            "passed": judge_v3_passed,
            "status": "PASSED" if judge_v3_passed else "FAILED",
            "attempt_count": 1,
            "repair_attempted": False,
            "repair_succeeded": False,
        }
    return {
        "company_brief_text": BRIEF,
        "confidence_score": 0.91,
        "support_coverage": 0.88,
        "fec_run_context": {"company_brief": brief},
    }


def _manifest_row(path: Path) -> dict:
    data = path.read_bytes()
    return {
        "artifact_ref": str(path),
        "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
    }


def judged_producer_run(
    root: Path,
    *,
    judge_v3_passed: bool = True,
    with_scorecard: bool = True,
    reuse_record: dict | None = None,
    target_company: str = COMPANY,
    jd: str = JD,
) -> Path:
    """A saved, exit-authorized producer bundle whose run judged its own brief."""
    run = root / "producer_run"
    run.mkdir(parents=True)
    (run / "briefing.md").write_text(BRIEF + "\n", encoding="utf-8")
    (run / "job_description.normalized.txt").write_text(jd + "\n", encoding="utf-8")
    company_brief = judged_company_brief(judge_v3_passed=judge_v3_passed, with_scorecard=with_scorecard)
    sidecar = company_brief["fec_run_context"]["company_brief"]["apps_rg_targeting_brief_sidecar"]
    evidence: dict = {
        "attempts": [sidecar["generation_provider_evidence"], sidecar["x2_judge_receipt"]["provider_evidence"]],
    }
    if reuse_record is not None:
        evidence["frozen_brief_reuse"] = reuse_record
    (run / "company_brief.json").write_text(json.dumps(company_brief), encoding="utf-8")
    (run / "provider_attempt_evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    (run / "apps_research_apps_rg_handoff_v2.json").write_text(
        json.dumps(
            {
                "identity": {
                    "brief_sha256": fb.briefing_file_sha256(BRIEF),
                    "trace_root": SOURCE_TRACE,
                    "target_company": target_company,
                },
                "exit_authorization": {"x3_code": "X3D_ALLOW_FINISH"},
                "artifact_manifest": {
                    "artifacts": [
                        _manifest_row(run / "company_brief.json"),
                        _manifest_row(run / "provider_attempt_evidence.json"),
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    return run


def job_key() -> str:
    return fb.frozen_brief_key(
        fb.frozen_brief_key_material(jd_text=JD, operator_briefing_text=OPERATOR, target_company=COMPANY)
    )


def _request(jd: str = JD) -> ResearchRequest:
    return ResearchRequest(
        topic=COMPANY,
        mode="brief",
        trace_id=REUSE_TRACE,
        depth_profile="COMPANY_BRIEF_STANDARD",
        jd_context={
            "company_name": COMPANY,
            "output_format": "apps_rg_targeting_brief_v1",
            "content": jd,
            "operator_briefing_text": OPERATOR,
            "trace_root": REUSE_TRACE,
        },
    )


def _forbid_retrieval_and_judges(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make every retrieval, generation and judge entry point record and raise."""
    called: list[str] = []

    def _forbidden(name: str):
        def _raise(*_args, **_kwargs):
            called.append(name)
            raise AssertionError(f"{name} ran for a reused frozen brief")

        return _raise

    from apps_research.engines import company_brief_engine as engine_module
    from apps_research.engines.judges import v3_brief_judge

    monkeypatch.setattr(GovernedResearchRun, "run_governed_core", _forbidden("substrate_search"))
    monkeypatch.setattr(GovernedResearchRun, "_run_hop_pipeline", _forbidden("hop_pipeline"))
    monkeypatch.setattr(search_retrieval, "retrieve", _forbidden("web_retrieval"))
    monkeypatch.setattr(handoff, "run_apps_rg_handoff_x2_judge", _forbidden("handoff_judge"))
    monkeypatch.setattr(v3_brief_judge, "run_research_brief_ide_cli_judge", _forbidden("brief_judge_v3"))
    monkeypatch.setattr(v3_brief_judge, "evaluate_research_brief_v3", _forbidden("brief_judge_v3"))
    monkeypatch.setattr(engine_module.CompanyBriefEngine, "_run_research_v2", _forbidden("web_retrieval"))
    monkeypatch.setattr(engine_module.CompanyBriefEngine, "_run_research_adaptive", _forbidden("web_retrieval"))
    monkeypatch.setattr(engine_module.CompanyBriefEngine, "_synthesize", _forbidden("brief_generation"))
    return called


def _unjudged_v1_entry() -> dict:
    """An intact entry as frozen before judge verdicts were recorded (entry schema v1)."""
    material = fb.frozen_brief_key_material(jd_text=JD, operator_briefing_text=OPERATOR, target_company=COMPANY)
    sidecar = _sidecar(BRIEF, trace_id=SOURCE_TRACE)
    receipt = sidecar["generation_provider_evidence"]
    entry = {
        "schema_version": "apps_research.frozen_research_brief.v1",
        "key": fb.frozen_brief_key(material),
        "key_material": material,
        "brief_text": BRIEF,
        "brief_sha256": fb.briefing_file_sha256(BRIEF),
        "generation_provider_receipt": receipt,
        "generation_model_observed": receipt["observed_model"],
        "source_trace_root": SOURCE_TRACE,
        "source": {"frozen_from": "test"},
        "frozen_at_utc": "2026-12-20T00:00:00Z",
    }
    entry["entry_sha256"] = fb._entry_digest(entry)
    return entry


def test_freeze_records_both_judge_verdicts(store: Path, tmp_path: Path) -> None:
    receipt = fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    verdicts = receipt["frozen_judge_verdicts"]
    assert verdicts["apps_rg_handoff_judge"]["verdict"] == "PASS"
    assert verdicts["apps_rg_handoff_judge"]["trace_id"] == SOURCE_TRACE
    assert verdicts["brief_judge_v3"]["verdict"] == "PASS"
    assert verdicts["brief_judge_v3"]["normalized_unit_score"] == 0.93
    assert receipt["research_code_version"] == fb.research_code_version()
    entry = json.loads(Path(receipt["entry_path"]).read_text(encoding="utf-8"))
    assert entry["frozen_judges"]["apps_rg_handoff_judge"]["judge_model"] == apps_rg_handoff_judge_pin().model
    assert entry["frozen_grounding"]["source_urls"] == SOURCE_URLS


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"judge_v3_passed": False}, "brief judge"),
        ({"with_scorecard": False}, "brief judge"),
    ],
)
def test_freeze_refuses_a_run_whose_brief_judge_did_not_pass(
    store: Path, tmp_path: Path, kwargs: dict, reason: str
) -> None:
    with pytest.raises(fb.FrozenBriefError, match=reason):
        fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path, **kwargs), operator_briefing_text=OPERATOR)
    assert not (store / f"{job_key()}.json").exists()


def test_freeze_refuses_a_run_that_itself_reused_a_frozen_brief(store: Path, tmp_path: Path) -> None:
    run = judged_producer_run(tmp_path, reuse_record={"schema_version": "x", "reused": True})
    with pytest.raises(fb.FrozenBriefError, match="reused a frozen brief"):
        fb.freeze_brief_from_producer_run(run, operator_briefing_text=OPERATOR)


def test_reused_brief_skips_retrieval_generation_and_both_judges(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    called = _forbid_retrieval_and_judges(monkeypatch)
    record = GovernedResearchRun().run_governed_e2e(_request())
    assert called == []
    assert record.company_brief_text == BRIEF
    assert record.hop_terminal_error == "" and record.c0_raw_count == 0
    assert [item.uri for item in record.evidence_items] == SOURCE_URLS
    assert record.confidence_score >= 0.6
    reuse = record.fec_run_context["frozen_brief_reuse"]
    assert reuse["judges_skipped"] is True and reuse["retrieval_skipped"] is True
    assert reuse["frozen_judge_verdicts"]["apps_rg_handoff_judge"]["verdict"] == "PASS"
    assert reuse["frozen_judge_verdicts"]["brief_judge_v3"]["verdict"] == "PASS"
    note = reuse["provenance_note"]
    assert "Both judges were skipped" in note and SOURCE_TRACE in note
    stages = {row["sub_stage_id"]: row["status"] for row in record.fec_run_context["company_brief"]["_sub_stages"]}
    assert stages["research.judge_v3"] == "SKIPPED"
    assert stages["research.apps_rg_handoff_judge"] == "SKIPPED"
    assert stages["research.fetch"] == "SKIPPED"


def test_company_brief_engine_reuses_without_retrieval_or_judges(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_research.engines.company_brief_engine import CompanyBriefEngine

    fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    called = _forbid_retrieval_and_judges(monkeypatch)
    brief = CompanyBriefEngine().execute({"topic": COMPANY, "depth": "standard", "jd_context": dict(_request().jd_context)})
    assert called == []
    assert brief["company_brief_text"] == BRIEF
    assert brief["apps_rg_targeting_brief_sidecar"]["frozen_brief_reuse"]["judges_skipped"] is True
    assert brief["judge_v3_forensics"]["judge_call_skipped"] is True
    assert "passed" not in brief["judge_v3_forensics"]


def test_reused_brief_hands_off_the_frozen_judge_receipt_and_the_consumer_accepts_it(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    _forbid_retrieval_and_judges(monkeypatch)
    record = GovernedResearchRun().run_governed_e2e(_request())
    bundle = handoff.persist_apps_rg_targeting_brief_artifacts(
        record=record, target_company=COMPANY, target_role=ROLE, jd_text=JD, runs_root=tmp_path / "runs"
    )
    evidence = json.loads((bundle.run_dir / "provider_attempt_evidence.json").read_text(encoding="utf-8"))
    judge_row = next(row for row in evidence["attempts"] if row["role"] == "apps_rg_handoff_judge")
    assert judge_row["trace_id"] == SOURCE_TRACE
    assert evidence["frozen_brief_reuse"]["judges_skipped"] is True
    assert evidence["frozen_brief_reuse"]["reused_in_trace_root"] == evidence["trace_root"] == REUSE_TRACE
    mesh = json.loads((bundle.run_dir / "apps_research_gate_mesh_result.json").read_text(encoding="utf-8"))
    g6 = next(row for row in mesh["verdicts"] if row["gate_id"] == "G6_ANSWER_RELEVANT")
    assert g6["result"] == "PASS" and "frozen_brief_model_backed_x2_pass" in g6["reason_codes"]
    validation = validate_apps_research_handoff(
        brief_ref=str(bundle.briefing_path),
        jd_ref=JD,
        require_observed=True,
        require_x1_x3_authorization=True,
        require_canonical_exit=True,
    )
    assert validation.valid, validation.reason
    assert validation.receipt["research_brief_reuse"]["judges_skipped"] is True
    assert "Both judges were skipped" in validation.receipt["research_brief_reuse"]["provenance_note"]


def test_a_judges_skipped_reuse_must_cite_the_judge_attempt_it_hands_off(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    _forbid_retrieval_and_judges(monkeypatch)
    record = GovernedResearchRun().run_governed_e2e(_request())
    sidecar = record.fec_run_context["company_brief"]["apps_rg_targeting_brief_sidecar"]
    sidecar["frozen_brief_reuse"]["frozen_judge_verdicts"]["apps_rg_handoff_judge"]["attempt_id"] = "attempt-other"
    with pytest.raises(RuntimeError, match="does not bind this brief and run"):
        handoff.persist_apps_rg_targeting_brief_artifacts(
            record=record, target_company=COMPANY, target_role=ROLE, jd_text=JD, runs_root=tmp_path / "runs"
        )


def test_reuse_record_is_refused_when_its_provenance_note_is_edited(store: Path, tmp_path: Path) -> None:
    fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    entry = fb.load_frozen_brief(job_key())
    judge_attempt = entry["frozen_judges"]["apps_rg_handoff_judge"]["receipt"]["provider_evidence"]
    record = {**fb.reuse_record(entry, reused_in_trace_root=REUSE_TRACE)}
    kwargs = {
        "brief_sha256": entry["brief_sha256"],
        "trace_root": REUSE_TRACE,
        "generation_trace_id": SOURCE_TRACE,
        "judge_attempt": judge_attempt,
    }
    assert fb.validate_reuse_record(record, **kwargs) is True
    assert fb.validate_reuse_record({**record, "provenance_note": "Judged in this run."}, **kwargs) is False
    assert fb.validate_reuse_record(record, **{**kwargs, "judge_attempt": None}) is False


def test_an_unjudged_frozen_entry_fails_closed_before_any_retrieval_or_judge(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = _unjudged_v1_entry()
    store.mkdir(parents=True)
    (store / f"{entry['key']}.json").write_text(json.dumps(entry), encoding="utf-8")
    called = _forbid_retrieval_and_judges(monkeypatch)
    record = GovernedResearchRun().run_governed_e2e(_request())
    assert called == []
    assert record.company_brief_text == "" and record.evidence_items == ()
    assert record.grounded is False
    assert "frozen_research_brief_unusable" in record.hop_terminal_error
    assert "freeze-research-brief" in record.hop_terminal_error


def test_an_entry_whose_recorded_verdict_fails_is_never_reused(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    path = Path(receipt["entry_path"])
    entry = json.loads(path.read_text(encoding="utf-8"))
    entry["frozen_judges"]["brief_judge_v3"]["passed"] = False
    entry["entry_sha256"] = fb._entry_digest(entry)  # a re-sealed edit, not a digest mismatch
    path.write_text(json.dumps(entry), encoding="utf-8")
    with pytest.raises(fb.FrozenBriefError, match="no recorded judge pass"):
        fb.load_frozen_brief(entry["key"])
    called = _forbid_retrieval_and_judges(monkeypatch)
    record = GovernedResearchRun().run_governed_e2e(_request())
    assert called == [] and record.company_brief_text == ""
    assert "no recorded judge pass" in record.hop_terminal_error


def test_a_brief_frozen_under_a_lower_pass_mark_is_judged_again(store: Path, tmp_path: Path) -> None:
    """The entry stores the mark it was judged under; today's higher mark still applies on reuse."""
    receipt = fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    path = Path(receipt["entry_path"])
    entry = json.loads(path.read_text(encoding="utf-8"))
    entry["frozen_judges"]["brief_judge_v3"].update(normalized_unit_score=0.8, pass_threshold=0.8)
    entry["entry_sha256"] = fb._entry_digest(entry)
    path.write_text(json.dumps(entry), encoding="utf-8")
    with pytest.raises(fb.FrozenBriefError, match="current pass mark"):
        fb.load_frozen_brief(entry["key"])


def test_a_handoff_receipt_judged_under_a_lower_pass_mark_no_longer_passes() -> None:
    from apps_research.integrations.apps_rg_handoff import x2_judge_receipt_passes

    receipt = dict(_sidecar(BRIEF, trace_id=SOURCE_TRACE)["x2_judge_receipt"])
    assert x2_judge_receipt_passes({**receipt, "score": 0.85, "threshold": 0.75}) is True
    assert x2_judge_receipt_passes({**receipt, "score": 0.80, "threshold": 0.75}) is False


def _saved_apps_rg_run(root: Path, producer: Path) -> Path:
    run = root / "saved_run"
    (run / "research").mkdir(parents=True)
    (run / "research_bridge_request.json").write_text(
        json.dumps({"operator_briefing_text": OPERATOR, "company_name": COMPANY}), encoding="utf-8"
    )
    (run / "research" / "research_artifact_ref.json").write_text(
        json.dumps({"research_artifact_dir": str(producer)}), encoding="utf-8"
    )
    return run


def test_run_status_files_say_the_judges_were_skipped(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.integrations.frozen_research_brief import research_brief_freeze_state, research_brief_state_for_run_dir
    from apps_rg.runtime.c0.allocation.plan_input_provenance import research_brief_provenance

    fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    _forbid_retrieval_and_judges(monkeypatch)
    record = GovernedResearchRun().run_governed_e2e(_request())
    bundle = handoff.persist_apps_rg_targeting_brief_artifacts(
        record=record, target_company=COMPANY, target_role=ROLE, jd_text=JD, runs_root=tmp_path / "runs"
    )
    run = _saved_apps_rg_run(tmp_path, bundle.run_dir)
    state = research_brief_state_for_run_dir(run)
    assert state["status"] == "REUSED" and state["judges_skipped"] is True
    assert "Both judges were skipped" in state["provenance_note"]
    freeze_state = research_brief_freeze_state(bundle.run_dir, operator_briefing_text=OPERATOR, freeze=True)
    assert freeze_state["status"] == "REUSED" and freeze_state["judges_skipped"] is True
    provenance = research_brief_provenance(run, BRIEF)
    assert provenance["reused_frozen_brief"] is True and provenance["judges_skipped"] is True


def test_plan_only_receipt_counts_research_network_and_prints_the_reuse_note(tmp_path: Path) -> None:
    from apps_rg.runtime.plan_only.cli import _summary_lines, build_plan_only_receipt

    note = "Reused the frozen research brief of this job; both judges were skipped."
    ledger = {
        "policy": "block_all",
        "blocked_total": 0,
        "counts_by_phase": {"research": {"network": 3, "subprocess": 1}},
        "attempts": [],
    }
    receipt = build_plan_only_receipt(
        args=Namespace(target_company=COMPANY, target_role=ROLE, jd="", briefing=""),
        run_dir=tmp_path,
        stop={"status": "PLAN_CHECK_PASS"},
        result=None,
        error="",
        ledger=ledger,
        wall_time_seconds=1.0,
        brief_state={"status": "REUSED", "reused": True, "judges_skipped": True, "provenance_note": note},
    )
    assert receipt["model_calls"]["research_stage_network"] == 3
    printed = "\n".join(_summary_lines(receipt))
    assert "judges_skipped=True" in printed and note in printed
    assert "research stage network connections 3" in printed


def test_run_output_gate_row_names_the_skipped_judge() -> None:
    from apps_rg.runtime.outputs.research_context import _research_x2_cell

    cell = _research_x2_cell(
        {"x2_status": "PASS", "x2_judge_model": "judge", "research_brief_reuse": {"judges_skipped": True}}
    )
    assert cell.startswith("PASS") and "judge skipped: frozen brief reused" in cell


def test_a_request_without_job_text_has_nothing_to_reuse_and_makes_a_new_brief(store: Path, tmp_path: Path) -> None:
    from apps_research.engines.company_brief.frozen_reuse import frozen_brief_reuse_for_request

    fb.freeze_brief_from_producer_run(judged_producer_run(tmp_path), operator_briefing_text=OPERATOR)
    context = {key: value for key, value in _request().jd_context.items() if key != "content"}
    assert frozen_brief_reuse_for_request(topic=COMPANY, jd_context=context) is None
    anchor = tmp_path / "job_description.txt"
    anchor.write_text(JD, encoding="utf-8")
    reused = frozen_brief_reuse_for_request(topic=COMPANY, jd_context=context, jd_anchor=anchor)
    assert reused is not None and reused.brief_text == BRIEF


def test_a_long_job_description_reuses_the_brief_frozen_from_its_own_run(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Freeze and reuse key the same uncut job text: a posting over the 12,000-character prompt budget
    still finds the entry frozen from its own run (keying the prompt copy never matched it)."""
    from apps_research.prompt_assembly.consumer_briefs import extract_jd_text

    long_jd = JD + "\n" + "\n".join(
        f"Responsibility {index}: own partner architecture outcomes for region {index}." for index in range(400)
    )
    assert len(long_jd) > 12000
    receipt = fb.freeze_brief_from_producer_run(
        judged_producer_run(tmp_path, jd=long_jd), operator_briefing_text=OPERATOR
    )
    request = _request(jd=long_jd)
    called = _forbid_retrieval_and_judges(monkeypatch)
    record = GovernedResearchRun().run_governed_e2e(request)
    assert called == [] and record.hop_terminal_error == ""
    assert record.company_brief_text == BRIEF
    assert record.fec_run_context["frozen_brief_reuse"]["key"] == receipt["key"]
    assert fb.frozen_brief_job_text(jd_context=request.jd_context) == long_jd
    prompt_copy = extract_jd_text(jd_context=request.jd_context)
    assert len(prompt_copy) == 12000
    prompt_copy_key = fb.frozen_brief_key(
        fb.frozen_brief_key_material(jd_text=prompt_copy, operator_briefing_text=OPERATOR, target_company=COMPANY)
    )
    assert prompt_copy_key != receipt["key"]


def test_the_key_covers_the_prompt_text_the_writer_is_sent() -> None:
    """The prompt template was left out of the key, so a brief written from an older prompt was reused."""
    from apps_research.prompt_assembly.apps_rg_targeting_brief import APPS_RG_TARGETING_BRIEF_PROMPT_PATH

    package_root = Path(fb.__file__).resolve().parents[2]
    keyed = [package_root / rel for rel in fb._RESEARCH_CODE_FILES]
    assert APPS_RG_TARGETING_BRIEF_PROMPT_PATH.resolve() in keyed
    assert [path for path in keyed if not path.is_file()] == []
