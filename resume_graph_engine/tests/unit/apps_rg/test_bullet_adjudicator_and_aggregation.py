"""req-12 + adjudicator/aggregation tests for the section-orchestration redesign.

Covers the prompt's required test list (the half not covered by
test_section_orchestration_dependency_order.py):
  * competencies category-count contract (adaptive 6-8)
  * IBM metric drift hard rejected (forbidden HOLD/DO_NOT_PROMOTE metric scan)
  * Unify / exec unsupported claim hard rejected
  * optional adjudicator ONLY runs on tie / low-confidence / material-risk (not on confident pass)
  * X2 aggregation accept / reject paths
  * narratives require finalized bullet dependencies (upstream gate)
"""
from __future__ import annotations

from pathlib import Path

import pytest

from apps_rg.repository_layout import repository_root, resolve_apps_rg_path
from apps_rg.runtime.judges.bullet_adjudicator import (
    TRIGGER_JUDGE_CONFIDENCE_LOW,
    TRIGGER_METRIC_BULLET_BORDERLINE,
    TRIGGER_X2_PASS_JUDGE_RISK,
    evaluate_bullet_adjudicator_trigger,
)
from apps_rg.runtime.judges.bullet_x2_aggregation import (
    AGG_ACCEPT,
    AGG_BORDERLINE,
    AGG_REJECT_JUDGE,
    AGG_REJECT_X2,
    aggregate_bullet_section,
)

REPO_ROOT = repository_root(Path(__file__))


def _judge(score: float, threshold: float = 0.8, **kw) -> dict:
    base = {
        "provider_key": kw.pop("provider_key", "anthropic_claude"),
        "evaluator_mode": kw.pop("evaluator_mode", "MODEL_BACKED"),
        "normalized_score": score,
        "normalized_threshold": threshold,
        "pass": kw.pop("pass_", score >= threshold),
        "decisive_failure": kw.pop("decisive_failure", False),
    }
    base.update(kw)
    return base


# --------------------------------------------------------------- adjudicator: only on borderline
def test_adjudicator_does_not_escalate_on_confident_pass() -> None:
    d = evaluate_bullet_adjudicator_trigger(
        section_id="ibm_bullets",
        composite_judges=[_judge(0.95)],
        x2_failed_gate_ids=[],
        bullets=[{"bullet_id": "b1", "has_metric": True, "metric_raw": "30%"}],
    )
    assert d.should_escalate is False
    assert d.triggers == ()


def test_adjudicator_escalates_on_low_confidence_borderline() -> None:
    d = evaluate_bullet_adjudicator_trigger(
        section_id="ibm_bullets",
        composite_judges=[_judge(0.81)],  # within band of threshold 0.8
        x2_failed_gate_ids=[],
        bullets=[],
    )
    assert d.should_escalate is True
    assert TRIGGER_JUDGE_CONFIDENCE_LOW in d.triggers


def test_adjudicator_does_not_escalate_when_risk_finding_is_confident_pass() -> None:
    d = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets",
        composite_judges=[_judge(0.95, findings=["vague ai strategy fluff"])],
        x2_failed_gate_ids=[],
        bullets=[],
    )
    assert d.should_escalate is False
    assert TRIGGER_X2_PASS_JUDGE_RISK not in d.triggers


def test_adjudicator_escalates_when_x2_passes_and_risk_is_borderline() -> None:
    d = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets",
        composite_judges=[
            _judge(0.81, findings=[{"severity": "warning", "code": "generic_prose"}])
        ],
        x2_failed_gate_ids=[],
        bullets=[],
    )
    assert d.should_escalate is True
    assert TRIGGER_X2_PASS_JUDGE_RISK in d.triggers


def test_adjudicator_does_not_treat_informational_findings_as_material_risk() -> None:
    d = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets",
        composite_judges=[_judge(0.81, findings=["selector completed; gate_ok=True"])],
        x2_failed_gate_ids=[],
        bullets=[],
    )
    assert d.should_escalate is True
    assert TRIGGER_JUDGE_CONFIDENCE_LOW in d.triggers
    assert TRIGGER_X2_PASS_JUDGE_RISK not in d.triggers


def test_adjudicator_ignores_advisory_pool_selector_scores() -> None:
    d = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets",
        composite_judges=[
            _judge(0.78, advisory_only=True, findings=[{"severity": "warning"}]),
            _judge(0.95, provider_key="slot1_judge"),
        ],
        x2_failed_gate_ids=[],
        bullets=[],
    )
    assert d.should_escalate is False


def test_adjudicator_metric_bullet_borderline_trigger_is_ibm_only() -> None:
    judges = [_judge(0.81)]
    metric_bullets = [{"bullet_id": "b1", "has_metric": True, "metric_raw": "30%"}]
    ibm = evaluate_bullet_adjudicator_trigger(
        section_id="ibm_bullets", composite_judges=judges, x2_failed_gate_ids=[], bullets=metric_bullets
    )
    assert TRIGGER_METRIC_BULLET_BORDERLINE in ibm.triggers
    unify = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets", composite_judges=judges, x2_failed_gate_ids=[], bullets=metric_bullets
    )
    # Unify gets the confidence trigger but NOT the IBM-specific metric trigger.
    assert TRIGGER_METRIC_BULLET_BORDERLINE not in unify.triggers


def test_adjudicator_no_escalation_when_x2_hard_fails_and_score_high() -> None:
    # X2 hard failure is handled by X3 BLOCK, not by adjudication; a confident judge + x2 fail
    # should not spuriously escalate on the X2-pass-judge-risk trigger.
    d = evaluate_bullet_adjudicator_trigger(
        section_id="ibm_bullets",
        composite_judges=[_judge(0.95)],
        x2_failed_gate_ids=["x2_ibm_metrics_preserved"],
        bullets=[],
    )
    assert TRIGGER_X2_PASS_JUDGE_RISK not in d.triggers


def _collect_bullet_lane_sources(lane_file: str) -> dict[str, str]:
    sections_dir = resolve_apps_rg_path(REPO_ROOT, "runtime", "sections")
    files: list[Path] = []
    lane_path = sections_dir / lane_file
    if lane_path.is_file():
        files.append(lane_path)
    pkg_dir = sections_dir / lane_file.removesuffix("_lane.py")
    if pkg_dir.is_dir():
        files.extend(sorted(pkg_dir.rglob("*.py")))
    return {
        path.relative_to(sections_dir).as_posix(): path.read_text(encoding="utf-8")
        for path in files
    }


def _has_path_join(source: str, filename: str) -> bool:
    import ast

    tree = ast.parse(source)
    return any(
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Div)
        and isinstance(node.right, ast.Constant)
        and node.right.value == filename
        for node in ast.walk(tree)
    )


def _find_x1d_write_lines(source: str) -> list[int]:
    import ast

    tree = ast.parse(source)
    lines: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_write_json = (isinstance(func, ast.Name) and func.id == "write_json") or (
            isinstance(func, ast.Call)
            and any(
                isinstance(arg, ast.Constant) and arg.value == "write_json"
                for arg in func.args
            )
        )
        if not is_write_json or not node.args:
            continue
        if any(
            isinstance(sub, ast.Constant) and sub.value == "x1d_llm_judge_outputs.json"
            for sub in ast.walk(node.args[0])
        ):
            lines.append(node.lineno)
    return lines


@pytest.mark.parametrize("lane_file", ["unify_bullets_lane.py", "ibm_bullets_lane.py"])
def test_unify_and_ibm_bullet_lanes_wire_optional_adjudicator(lane_file: str) -> None:
    sources = _collect_bullet_lane_sources(lane_file)
    assert sources
    combined = "\n".join(sources.values())

    assert "evaluate_bullet_adjudicator_trigger" in combined
    assert "aggregate_bullet_section" in combined
    assert "ADJUDICATOR_PANEL_PROVIDER_KEYS" in combined
    assert any(_has_path_join(src, "bullet_adjudication.json") for src in sources.values())
    assert any(_has_path_join(src, "bullet_x2_aggregation.json") for src in sources.values())


@pytest.mark.parametrize("lane_file", ["unify_bullets_lane.py", "ibm_bullets_lane.py"])
def test_unify_and_ibm_x1d_outputs_written_once_after_adjudication(lane_file: str) -> None:
    import ast

    sources = _collect_bullet_lane_sources(lane_file)
    write_sites = [
        (rel, lineno)
        for rel, src in sources.items()
        for lineno in _find_x1d_write_lines(src)
    ]
    assert len(write_sites) == 1, write_sites
    write_rel, write_line = write_sites[0]
    write_src = sources[write_rel]

    if "if _should_adjudicate and _panel_keys:" in write_src and "run_bullet_judge_reselection(" in write_src:
        adj_lines = [
            idx
            for idx, line in enumerate(write_src.splitlines(), start=1)
            if "if _should_adjudicate and _panel_keys:" in line
        ]
        resel_lines = [
            node.lineno
            for node in ast.walk(ast.parse(write_src))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "run_bullet_judge_reselection"
        ]
        assert adj_lines and resel_lines
        assert write_line > adj_lines[0]
        assert write_line < resel_lines[0]
    else:
        combined = "\n".join(sources.values())
        assert "evaluate_bullet_adjudicator_trigger" in combined
        assert "run_bullet_judge_reselection(" in combined


# --------------------------------------------------------------- X2 aggregation accept/reject
def test_aggregation_accepts_confident_pass() -> None:
    a = aggregate_bullet_section(
        section_id="ibm_bullets", composite_judges=[_judge(0.95)], x2_failed_gate_ids=[]
    )
    assert a.decision == AGG_ACCEPT
    assert a.accepted is True
    assert a.should_adjudicate is False


def test_aggregation_rejects_on_x2_hard_failure() -> None:
    a = aggregate_bullet_section(
        section_id="ibm_bullets",
        composite_judges=[_judge(0.99)],
        x2_failed_gate_ids=["x2_ibm_metrics_preserved"],
    )
    assert a.decision == AGG_REJECT_X2
    assert a.accepted is False


def test_aggregation_rejects_on_judge_decisive_failure() -> None:
    a = aggregate_bullet_section(
        section_id="ibm_bullets",
        composite_judges=[_judge(0.4, pass_=False, decisive_failure=True)],
        x2_failed_gate_ids=[],
    )
    assert a.decision == AGG_REJECT_JUDGE
    assert a.accepted is False


def test_aggregation_borderline_flags_adjudicate() -> None:
    # Above pass floor (0.86) and own threshold (0.86), but within margin_threshold (0.05) of threshold.
    a = aggregate_bullet_section(
        section_id="ibm_bullets",
        composite_judges=[_judge(0.88, threshold=0.86)],
        x2_failed_gate_ids=[],
    )
    assert a.decision == AGG_BORDERLINE
    assert a.accepted is True
    assert a.should_adjudicate is True


def test_aggregation_rejects_below_pass_threshold() -> None:
    a = aggregate_bullet_section(
        section_id="ibm_bullets",
        composite_judges=[_judge(0.5, threshold=0.4)],  # passes own threshold but below 0.72 floor
        x2_failed_gate_ids=[],
    )
    assert a.decision == AGG_REJECT_JUDGE
    assert a.accepted is False


def test_aggregation_rejects_when_any_final_quality_judge_fails() -> None:
    a = aggregate_bullet_section(
        section_id="ibm_bullets",
        composite_judges=[
            _judge(1.0, threshold=0.8, provider_key="slot1_judge"),
            _judge(0.75, threshold=0.8, provider_key="openai_chatgpt", pass_=False),
        ],
        x2_failed_gate_ids=[],
    )
    assert a.decision == AGG_REJECT_JUDGE
    assert a.accepted is False


def test_aggregation_ignores_advisory_selector_when_scoring_final_prose() -> None:
    a = aggregate_bullet_section(
        section_id="unify_bullets",
        composite_judges=[
            _judge(0.78, threshold=0.72, advisory_only=True),
            _judge(0.95, threshold=0.8, provider_key="slot1_judge"),
        ],
        x2_failed_gate_ids=[],
    )
    assert a.decision == AGG_ACCEPT
    assert a.detail["final_quality_provider_keys"] == ["slot1_judge"]


# --------------------------------------------------------------- competencies category count (adaptive 6-8)
def test_competencies_category_count_adaptive_six_to_eight() -> None:
    from apps_rg.runtime.sections.competencies_rigor import (
        MAX_CATEGORY_COUNT,
        MIN_CATEGORY_COUNT,
        check_competencies_category_count,
    )

    assert MIN_CATEGORY_COUNT == 6
    assert MAX_CATEGORY_COUNT == 8
    six = [{"category_label": f"C{i}", "terms": []} for i in range(6)]
    ok, _ = check_competencies_category_count(six)
    assert ok is True
    eight = [{"category_label": f"C{i}", "terms": []} for i in range(8)]
    ok, _ = check_competencies_category_count(eight)
    assert ok is True
    five = [{"category_label": f"C{i}", "terms": []} for i in range(5)]
    bad, reason = check_competencies_category_count(five)
    assert bad is False
    assert "category_count=5" in (reason or "")
    nine = [{"category_label": f"C{i}", "terms": []} for i in range(9)]
    bad, reason = check_competencies_category_count(nine)
    assert bad is False
    assert "category_count=9" in (reason or "")


# --------------------------------------------------------------- IBM metric drift hard rejected
def test_ibm_forbidden_hold_metric_hard_rejected() -> None:
    from apps_rg.runtime.sections.ibm_role_episode_evidence import scan_forbidden_metrics_in_text

    # $15M is a HOLD/DO_NOT_PROMOTE metric — must be detected in bullet text.
    hits = scan_forbidden_metrics_in_text("Drove a $15M cost reduction across the enterprise.")
    assert hits, "forbidden HOLD metric ($15M) must be detected"


def test_ibm_clean_text_has_no_forbidden_metric_hits() -> None:
    from apps_rg.runtime.sections.ibm_role_episode_evidence import scan_forbidden_metrics_in_text

    hits = scan_forbidden_metrics_in_text(
        "Led enterprise AI platform modernization for a global insurer."
    )
    assert not hits


# --------------------------------------------------------------- exec unsupported claim rejected
def test_exec_summary_unsupported_industry_claim_rejected() -> None:
    from apps_rg.runtime.validators.executive_summary_x2 import check_unsupported_industry_claims

    # Claim references an industry not present in any selected fact.
    ok, reason = check_unsupported_industry_claims(
        "Transformed healthcare delivery systems at national scale.",
        selected_facts=[{"claim_text": "Led insurance platform work", "achievement_summary": ""}],
    )
    assert ok is False
    assert "healthcare" in (reason or "").lower()


def test_exec_summary_supported_claim_passes() -> None:
    from apps_rg.runtime.validators.executive_summary_x2 import check_unsupported_industry_claims

    ok, _ = check_unsupported_industry_claims(
        "Led insurance platform modernization.",
        selected_facts=[{"claim_text": "insurance platform program", "achievement_summary": ""}],
    )
    assert ok is True


# --------------------------------------------------------------- narratives require finalized bullets
def test_narrative_upstream_gate_blocks_when_bullets_not_finalized(tmp_path: Path, monkeypatch) -> None:
    from apps_rg.runtime.validators import companion_bullet_finalization as cbf
    from apps_rg.runtime.runtime_proof_layout import MODULAR_R4_SECTIONS_ROOT_ENV

    # Force the non-test-harness product path so the gate actually evaluates (no waiver).
    monkeypatch.setattr(cbf, "companion_allow_legacy_stale_fallback", lambda: False)
    # Point the modular sections root at an empty dir => no accepted upstream bullets.
    monkeypatch.setenv(MODULAR_R4_SECTIONS_ROOT_ENV, str(tmp_path))
    status, upstream_lane, reason = cbf.evaluate_narrative_upstream_bullets_gate(
        "unify_narrative", repo=tmp_path
    )
    assert status == "BLOCKED"
    assert upstream_lane == "unify_bullets"


def test_narrative_upstream_gate_not_applicable_for_non_narrative() -> None:
    from apps_rg.runtime.validators.companion_bullet_finalization import (
        evaluate_narrative_upstream_bullets_gate,
    )

    status, _, _ = evaluate_narrative_upstream_bullets_gate("competencies")
    assert status == "NOT_APPLICABLE"


def test_adjudicator_top_two_within_margin_triggers_below_five_percent() -> None:
    from apps_rg.runtime.judges.bullet_adjudicator import TRIGGER_TOP_TWO_WITHIN_MARGIN

    d_narrow = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets",
        composite_judges=[_judge(0.95)],
        x2_failed_gate_ids=[],
        bullets=[{"bullet_id": "bul_unify_001", "score": 0.92, "runner_up_score": 0.89}],
    )
    assert d_narrow.should_escalate is True
    assert TRIGGER_TOP_TWO_WITHIN_MARGIN in d_narrow.triggers

    d_wide = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets",
        composite_judges=[_judge(0.95)],
        x2_failed_gate_ids=[],
        bullets=[{"bullet_id": "bul_unify_001", "score": 0.94, "runner_up_score": 0.85}],
    )
    assert d_wide.should_escalate is False
    assert TRIGGER_TOP_TWO_WITHIN_MARGIN not in d_wide.triggers


def test_socratic_maieutic_loop_and_pct_verifier_reject_unentailed_metrics(tmp_path: Path) -> None:
    from apps_rg.runtime.reasoning.socratic_maieutic_loop import SocraticMaieuticLoop
    from apps_rg.runtime.validators.proof_carrying_text_verifier import (
        build_pct_certificate,
        verify_pct_certificate,
    )

    loop = SocraticMaieuticLoop(tmp_path)
    receipt = loop.execute_loop(
        raw_fact_text="Scaled enterprise streaming pipeline by 45% across 12 regions.",
        assertion_id="fact_stream_01",
        reb_context={"operating_context": "High-throughput event ingestion bottleneck"},
        reb_bundle_id="reb_unify_01",
    )
    assert receipt.pct_verified is True
    assert receipt.x2_entailment_status == "PASS"

    # Inject an unentailed metric ($99M) not present in source facts -> O8 must fail
    tampered_bullet = "Under high-throughput contention, delivered $99M savings across 12 regions."
    tampered_cert = build_pct_certificate(
        generated_text=tampered_bullet,
        claimed_fact_ids=["fact_stream_01"],
        source_facts={"fact_stream_01": "Scaled enterprise streaming pipeline by 45% across 12 regions."},
    )
    assert (
        verify_pct_certificate(
            generated_text=tampered_bullet,
            certificate_data=tampered_cert,
            allowed_fact_ids={"fact_stream_01"},
            source_facts={"fact_stream_01": "Scaled enterprise streaming pipeline by 45% across 12 regions."},
        )
        is False
    )


def test_mocked_pool_selection_emits_no_score_runner_up_or_model() -> None:
    from apps_rg.runtime.judges.bullet_pool_claude_selector import select_from_bullet_pool_with_claude
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath

    paths = [
        SelfConsistencyPath(
            path_index=0,
            temperature=0.38,
            runtime_generation_status="REAL_LLM",
            raw_output="",
            parsed={
                "bullets": [
                    {
                        "bullet_id": "bul_unify_001",
                        "bullet_text": "Architected AWS microservices platform, cutting latency by 40%.",
                        "source_fact_ids": ["bul_unify_001"],
                    }
                ],
                "claim_ledger": [],
            },
            parse_error="",
            provider_result=None,
        ),
        SelfConsistencyPath(
            path_index=1,
            temperature=0.45,
            runtime_generation_status="REAL_LLM",
            raw_output="",
            parsed={
                "bullets": [
                    {
                        "bullet_id": "bul_unify_001",
                        "bullet_text": "Directed AWS microservices migration, reducing latency by 40%.",
                        "source_fact_ids": ["bul_unify_001"],
                    }
                ],
                "claim_ledger": [],
            },
            parse_error="",
            provider_result=None,
        ),
    ]
    res = select_from_bullet_pool_with_claude(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001",),
        mode="mocked",
    )
    sel = res["selections"]["bul_unify_001"]
    assert sel["selection_status"] == "skipped"
    assert sel["score"] is None and sel["passes"] is None
    assert not {"runner_up", "runner_up_score", "selection_margin"} & sel.keys()
    # The other candidate is still on record, so the panel looks at a slot nothing compared.
    assert sel["unranked_alternative_paths"] == 1
    assert res["judge_output"] is None
    assert res["selector_skip"]["skip_reason"] == "mocked_mode_no_model_call"
    decision = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets",
        composite_judges=[_judge(0.95)],
        x2_failed_gate_ids=[],
        bullets=[{"bullet_id": "bul_unify_001"}],
        selector_selections=res["selection_list"],
    )
    assert decision.triggers == ("SELECTOR_LEFT_ALTERNATIVES_UNRANKED",)


def test_model_scored_rows_get_runner_up_and_selection_margin() -> None:
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
    from apps_rg.runtime.reasoning.bullet_pool_sync_helpers import normalize_bullet_selection_margins

    paths = [
        SelfConsistencyPath(
            path_index=index,
            temperature=0.4,
            runtime_generation_status="REAL_LLM",
            raw_output="",
            parsed={"bullets": [{"bullet_id": "bul_unify_001", "bullet_text": f"Draft {index}."}]},
            parse_error="",
            provider_result=None,
        )
        for index in range(2)
    ]
    (sel,) = normalize_bullet_selection_margins(
        paths,
        [
            {
                "bullet_id": "bul_unify_001",
                "path_index": 0,
                "score": 0.9,
                "passes": True,
                "runner_up": {"path_index": 1, "score": 0.8},
            }
        ],
    )
    assert sel["runner_up"] == {"path_index": 1, "score": 0.8}
    assert sel["runner_up_score"] == 0.8
    assert sel["selection_margin"] == pytest.approx(0.1)


def test_select_from_bullet_pool_with_claude_parses_explicit_runner_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps_rg.runtime.judges.bullet_pool_claude_selector import select_from_bullet_pool_with_claude
    from apps_rg.runtime.judges.executive_summary_x1d import JudgeOutput
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath

    paths = [
        SelfConsistencyPath(
            0, 0.38, "REAL_LLM", "",
            {"bullets": [{"bullet_id": "bul_unify_001", "bullet_text": "Path 0 text", "source_fact_ids": ["bul_unify_001"]}], "claim_ledger": []},
            "", None,
        ),
        SelfConsistencyPath(
            1, 0.44, "REAL_LLM", "",
            {"bullets": [{"bullet_id": "bul_unify_001", "bullet_text": "Path 1 text", "source_fact_ids": ["bul_unify_001"]}], "claim_ledger": []},
            "", None,
        ),
    ]
    # Selectors run keyless on the OpenAI CLI: product transport plus a ready OpenAI CLI, no provider key.
    monkeypatch.delenv("APPS_RG_GENERATION_TRANSPORT", raising=False)
    monkeypatch.setattr(
        "apps_rg.runtime.providers.ide_cli_generation.ide_cli_generation_unavailable_reason",
        lambda environ=None, openai_cli_bin=None: "",
    )
    monkeypatch.setattr(
        "apps_rg.runtime.judges.bullet_pool_claude_selector._call_anthropic_pool_selector",
        lambda **_kw: (
            JudgeOutput(
                judge_id="x1d_anthropic_claude_bullet_pool_selector",
                provider_name="Anthropic Claude",
                provider_key="anthropic_claude",
                evaluator_mode="MODEL_BACKED",
                provider_status="MODEL_BACKED_PASS",
                model_name="claude-test",
                provider_available=True,
                provider_blocked=False,
                exact_provider_error=None,
                raw_response_ref="",
                input_hash="abc",
                pass_=True,
                rationale="test",
            ),
            {
                "selections": [
                    {"bullet_id": "bul_unify_001", "path_index": 0, "score": 0.91, "passes": True},
                    {"bullet_id": "bul_unify_001", "path_index": 1, "score": 0.88, "passes": True},
                ]
            },
        ),
    )
    out = select_from_bullet_pool_with_claude(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001",),
        mode="blocked_if_unavailable",
    )
    sel = out["selections"]["bul_unify_001"]
    assert sel["runner_up"] == {"path_index": 1, "score": 0.88}
    assert sel["runner_up_score"] == pytest.approx(0.88)
    assert sel["selection_margin"] == pytest.approx(0.03)


def test_normalize_bullet_selection_margins_adversarial_edge_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from apps_rg.runtime.judges.bullet_adjudicator import TRIGGER_TOP_TWO_WITHIN_MARGIN
    from apps_rg.runtime.judges.bullet_pool_claude_selector import (
        normalize_bullet_selection_margins,
        select_from_bullet_pool_with_claude,
    )
    from apps_rg.runtime.judges.executive_summary_x1d import JudgeOutput
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath

    b0 = {"bullet_id": "bul_unify_001", "bullet_text": "P0", "source_fact_ids": ["bul_unify_001"]}
    b1 = {"bullet_id": "bul_unify_001", "bullet_text": "P1", "source_fact_ids": ["bul_unify_001"]}
    paths = [
        SelfConsistencyPath(0, 0.38, "REAL_LLM", "", {"bullets": [b0], "claim_ledger": []}, "", None),
        SelfConsistencyPath(1, 0.44, "REAL_LLM", "", {"bullets": [b1], "claim_ledger": []}, "", None),
    ]
    malformed = [
        {"bullet_id": "bul_unify_001", "path_index": "path_0", "score": "0.90", "runner_up": {"path_index": "bad", "score": "bad"}},
        {"bullet_id": "bul_unify_001", "path_index": 1, "score": 0.80},
        {"bullet_id": "bul_unify_002", "path_index": 0, "score": "NaN"},
        {"bullet_id": "bul_unify_002", "path_index": 1, "score": "high"},
    ]
    norm = normalize_bullet_selection_margins(paths, malformed)
    json.dumps(norm, allow_nan=False)
    assert norm[0]["runner_up"]["score"] == pytest.approx(0.80)
    assert norm[0]["selection_margin"] == pytest.approx(0.10)

    # Selectors run keyless on the OpenAI CLI: product transport plus a ready OpenAI CLI, no provider key.
    monkeypatch.delenv("APPS_RG_GENERATION_TRANSPORT", raising=False)
    monkeypatch.setattr(
        "apps_rg.runtime.providers.ide_cli_generation.ide_cli_generation_unavailable_reason",
        lambda environ=None, openai_cli_bin=None: "",
    )
    stub_judge = JudgeOutput(
        "x1d_anthropic_claude_bullet_pool_selector", "Anthropic Claude", "anthropic_claude",
        "MODEL_BACKED", "MODEL_BACKED_PASS", "claude-test", True, False, None, "", "abc", True, "test",
    )
    monkeypatch.setattr(
        "apps_rg.runtime.judges.bullet_pool_claude_selector._call_anthropic_pool_selector",
        lambda **_kw: (
            stub_judge,
            {
                "selections": [
                    {"bullet_id": "bul_unify_001", "path_index": 0, "score": 0.80, "passes": True},
                    {"bullet_id": "bul_unify_001", "path_index": 1, "score": 0.92, "passes": True},
                ]
            },
        ),
    )
    out = select_from_bullet_pool_with_claude(
        section_id="unify_bullets", slot_kind="bullets", paths=paths,
        required_bullet_ids=("bul_unify_001",), mode="blocked_if_unavailable",
    )
    win = out["selections"]["bul_unify_001"]
    assert win["path_index"] == 1 and win["score"] == pytest.approx(0.92)
    assert win["runner_up"] == {"path_index": 0, "score": 0.80}
    assert win["selection_margin"] == pytest.approx(0.12)

    sels_3paths = normalize_bullet_selection_margins(
        paths,
        [
            {"bullet_id": "bul_unify_001", "path_index": 0, "score": 0.95, "runner_up": {"path_index": 1, "score": 0.80}},
            {"bullet_id": "bul_unify_001", "path_index": 1, "score": 0.80, "runner_up": {"path_index": 2, "score": 0.78}},
        ],
    )
    d = evaluate_bullet_adjudicator_trigger(
        section_id="unify_bullets", composite_judges=[_judge(0.95)],
        x2_failed_gate_ids=[], selector_selections=sels_3paths,
    )
    assert d.should_escalate is False and TRIGGER_TOP_TWO_WITHIN_MARGIN not in d.triggers


