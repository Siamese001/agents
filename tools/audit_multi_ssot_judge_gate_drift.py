#!/usr/bin/env python3
"""6-Vector Multi-SSOT Judge & Gate Drift Auditor for `agents`.

Cross-checks:
- Vector 1 (V1_RUBRIC_TO_CONFIG): config/judges/rubrics.yaml & trace_rubric.yaml integrity.
- Vector 2 (V2_PROVIDER_PROFILES_PARITY): config/provider_profiles.yaml orthogonal judge families.
- Vector 3 (V3_LIVE_NEGATIVE_PROBES): executable negative probes against Tier-1/Tier-2 judge gates.
- Vector 4 (V4_AUTO_APPLY_POLICY_BOUNDS): auto_apply_policy.yaml bounds vs routing_calibration.yaml live defaults.
- Vector 5 (V5_PINNED_REGRESSIONS_PARITY): pinned_fix_regressions.json covers all eval shield domains.
- Vector 6 (V6_FLYWHEEL_HITL_REMEDIATION_PARITY): INV-FLYWHEEL-AUTO-REMEDIATE parity across policy_registry.yaml,
  auto_apply_policy.yaml, and flywheel_hitl_dispatcher.py.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from apps_eval.graders.judge import (
    LensSpec,
    LensVerdict,
    evaluate_multi_lens_panel,
    load_approved_judge_families,
    run_tier1_deterministic_pre_judge,
    validate_blind_judge_verdict_provenance,
)
from apps_eval.graders.judge.blind_protocol import same_family_second_opinion_families
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import UnapprovedJudgeModelError
from tools.eval_shield_core.domain_eval_checks import DOMAIN_RUNNERS


def _get_nested(data: dict[str, Any], dotted: str) -> tuple[bool, Any]:
    cur: Any = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def audit_multi_ssot_judge_gate_drift(repo_root: Path) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    violations: list[dict[str, str]] = []
    vectors: dict[str, str] = {}

    # Vector 1: Primary Judge v3 rubrics (`judge_rubrics_v3.json` & `external_judge_rubric_v2.json`) + deprecated v1 YAML tombstones.
    v1_errs: list[str] = []
    for v3_rel in ("config/governance/judge_rubrics_v3.json", "config/governance/external_judge_rubric_v2.json"):
        vp = root / v3_rel
        if not vp.is_file():
            v1_errs.append(f"missing:{v3_rel}")
        else:
            vdoc = json.loads(vp.read_text(encoding="utf-8"))
            if not isinstance(vdoc, dict) or not vdoc.get("rubric_sha256"):
                v1_errs.append(f"invalid_v3_ssot:{v3_rel}")
    for rel in ("config/judges/rubrics.yaml", "config/judges/trace_rubric.yaml"):
        p = root / rel
        if not p.is_file():
            v1_errs.append(f"missing:{rel}")
        else:
            parsed = yaml.safe_load(p.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict) or not parsed:
                v1_errs.append(f"empty_or_invalid:{rel}")
            elif parsed.get("status") != "deprecated_legacy_v1":
                v1_errs.append(f"legacy_yaml_not_marked_deprecated:{rel}")
    vectors["V1_RUBRIC_TO_CONFIG"] = "PASS" if not v1_errs else "FAIL"
    for e in v1_errs:
        violations.append({"vector": "V1_RUBRIC_TO_CONFIG", "message": e})

    # Vector 2: Provider profiles give every jury >= 2 independent opinions: two approved judge families, or one
    # family the core-governance plugin allows a same-family second opinion (two separate calls, Slot 1 and
    # Slot 2 of the judge pairing). A router without that rule leaves one family at one opinion.
    v2_errs: list[str] = []
    families = load_approved_judge_families(root)
    if len(families) < 2:
        same_family_ok = same_family_second_opinion_families()
        sole = next(iter(families), "")
        if not sole or sole not in same_family_ok:
            v2_errs.append(
                f"fewer_than_2_independent_judge_opinions:{sorted(families.keys())}"
                f" (plugin same-family second-opinion families: {sorted(same_family_ok)})"
            )
        else:
            try:
                pairing = load_openai_cli_judge_pairing(root / "config" / "provider_profiles.yaml")
            except UnapprovedJudgeModelError as exc:
                v2_errs.append(f"judge_pairing_unreadable:{exc}")
            else:
                if not (pairing.slot1_model and pairing.slot2_model):
                    v2_errs.append("judge_pairing_has_no_second_slot")
    vectors["V2_PROVIDER_PROFILES_PARITY"] = "PASS" if not v2_errs else "FAIL"
    for e in v2_errs:
        violations.append({"vector": "V2_PROVIDER_PROFILES_PARITY", "message": e})

    # Vector 3: Executable live negative probes against deterministic & blind judge validators.
    v3_errs: list[str] = []
    # Probe A: Tier-1 must reject AI buzzwords.
    t1 = run_tier1_deterministic_pre_judge("A holistic tapestry to delve into synergy.")
    if t1.passed:
        v3_errs.append("tier1_pre_judge_failed_to_reject_ai_buzzwords")
    # Probe B: Blind judge must reject self-grading + primed keys.
    ok_bad, _ = validate_blind_judge_verdict_provenance(
        {
            "evaluator_kind": "llm_judge",
            "judge_model_id": "claude-sonnet-4",
            "author_model_family": "anthropic",
            "judge_model_family": "anthropic",
            "deterministic_priming_stripped": True,
            "judge_input_keys": ["text", "deterministic_gate_summary"],
        }
    )
    if ok_bad:
        v3_errs.append("blind_judge_accepted_self_grading_and_priming")
    # Probe C: Multi-lens panel must enforce single-lens floor veto even with high weighted average.
    panel = evaluate_multi_lens_panel(
        [LensSpec("a", 5.0, min_floor=8.0), LensSpec("b", 1.0, min_floor=8.0)],
        [LensVerdict("a", 9.9, "openai"), LensVerdict("b", 6.5, "google")],
        pass_threshold=8.5,
    )
    if panel.verdict != "FAIL":
        v3_errs.append(f"multi_lens_panel_missed_single_lens_veto:{panel.verdict}")
    # Probe D: Section judge dimension veto must reject MINOR_ALLOCATED_METRIC_OVERLAP.
    rg_src = str((root / "resume_graph_engine" / "src").resolve())
    if rg_src not in sys.path:
        sys.path.insert(0, rg_src)
    from apps_rg.runtime.judges.executive_summary_x1d_dimension_verdicts import (
        section_dimension_veto_passes,
    )

    veto_ok, _ = section_dimension_veto_passes(
        {
            "differentiated_edge": {
                "pass": True,
                "severity": "minor",
                "codes": ["MINOR_ALLOCATED_METRIC_OVERLAP"],
            }
        }
    )
    if veto_ok:
        v3_errs.append("section_dimension_veto_missed_minor_allocated_metric_overlap")
    vectors["V3_LIVE_NEGATIVE_PROBES"] = "PASS" if not v3_errs else "FAIL"
    for e in v3_errs:
        violations.append({"vector": "V3_LIVE_NEGATIVE_PROBES", "message": e})

    # Vector 4: Auto-apply policy bounds match live routing_calibration.yaml defaults and forbid .py.
    v4_errs: list[str] = []
    policy_path = root / "config" / "governance" / "auto_apply_policy.yaml"
    routing_path = root / "config" / "routing_calibration.yaml"
    if not policy_path.is_file():
        v4_errs.append("missing_auto_apply_policy_yaml")
    elif not routing_path.is_file():
        v4_errs.append("missing_routing_calibration_yaml")
    else:
        policy = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}
        routing = yaml.safe_load(routing_path.read_text(encoding="utf-8")) or {}
        forbidden_exts = set((policy.get("tier_c_pr_only") or {}).get("forbidden_auto_apply_extensions") or ())
        if ".py" not in forbidden_exts:
            v4_errs.append("auto_apply_policy_missing_py_ban")
        bounds = (policy.get("tier_a_auto_apply") or {}).get("bounded_numeric_parameters") or {}
        for ref, b in bounds.items():
            if not ref.startswith("config/routing_calibration.yaml::"):
                continue
            key = ref.split("::", 1)[1]
            found, live = _get_nested(routing, key)
            if not found:
                v4_errs.append(f"bounded_param_missing_in_routing_yaml:{key}")
            elif float(live) < float(b["min"]) or float(live) > float(b["max"]):
                v4_errs.append(f"live_default_outside_policy_bounds:{key}={live}")
    vectors["V4_AUTO_APPLY_POLICY_BOUNDS"] = "PASS" if not v4_errs else "FAIL"
    for e in v4_errs:
        violations.append({"vector": "V4_AUTO_APPLY_POLICY_BOUNDS", "message": e})

    # Vector 5: pinned_fix_regressions.json covers all eval shield domains.
    v5_errs: list[str] = []
    pin_path = root / "apps_eval" / "suites" / "pinned_fix_regressions.json"
    if not pin_path.is_file():
        v5_errs.append("missing_pinned_fix_regressions_json")
    else:
        pinned = json.loads(pin_path.read_text(encoding="utf-8"))
        pinned_domains = {str(c.get("domain") or "") for c in pinned.get("cases") or []}
        missing_domains = sorted(set(DOMAIN_RUNNERS.keys()) - pinned_domains)
        if missing_domains:
            v5_errs.append(f"unpinned_shield_domains:{missing_domains}")
    vectors["V5_PINNED_REGRESSIONS_PARITY"] = "PASS" if not v5_errs else "FAIL"
    for e in v5_errs:
        violations.append({"vector": "V5_PINNED_REGRESSIONS_PARITY", "message": e})

    # Vector 6: INV-FLYWHEEL-AUTO-REMEDIATE parity across policy_registry.yaml, auto_apply_policy.yaml, and dispatcher.
    v6_errs: list[str] = []
    registry_path = root / "config" / "governance" / "policy_registry.yaml"
    if not registry_path.is_file():
        v6_errs.append("missing_policy_registry_yaml")
    else:
        reg_data = yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}
        policies_by_id = {
            str(p.get("id")): p
            for p in (reg_data.get("policies") or [])
            if isinstance(p, dict) and p.get("id")
        }
        inv_entry = policies_by_id.get("INV-FLYWHEEL-AUTO-REMEDIATE")
        if inv_entry is None:
            v6_errs.append("missing_INV-FLYWHEEL-AUTO-REMEDIATE_in_policy_registry")
        else:
            enforcer_rel = str(inv_entry.get("enforcer") or "").strip()
            rule_rel = str(inv_entry.get("rule_reference") or "").strip()
            if not enforcer_rel or not (root / enforcer_rel).is_file():
                v6_errs.append(f"missing_flywheel_enforcer:{enforcer_rel}")
            if not rule_rel or not (root / rule_rel).is_file():
                v6_errs.append(f"missing_flywheel_rule_reference:{rule_rel}")

        hitl_margin_pol = policies_by_id.get("INV-HITL-AMBIGUITY-MARGIN") or {}
        canon_margin = float(hitl_margin_pol.get("threshold", 0.20))

        if policy_path.is_file():
            pol_doc = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}
            interactive = pol_doc.get("interactive_remediation") or {}
            cool = pol_doc.get("cooldown_and_hysteresis") or {}
            if not interactive.get("one_at_a_time", False):
                v6_errs.append("interactive_remediation.one_at_a_time_must_be_true")
            if not interactive.get("auto_execute_on_approval", False):
                v6_errs.append("interactive_remediation.auto_execute_on_approval_must_be_true")
            if not interactive.get("auto_promote_approved_fixes", False):
                v6_errs.append("interactive_remediation.auto_promote_approved_fixes_must_be_true")
            inter_margin = float(interactive.get("min_autonomous_confidence_margin", -1.0))
            cool_margin = float(cool.get("hysteresis_min_confidence_margin", -1.0))
            if inter_margin != canon_margin or cool_margin != canon_margin:
                v6_errs.append(
                    f"margin_drift:interactive={inter_margin},cooldown={cool_margin},registry={canon_margin}"
                )

    try:
        from agents.learning.flywheel_hitl_dispatcher import (
            build_atomic_remediation_question,
            record_remediation_decision,
        )
        from agents.learning.worktree_promoter import apply_and_verify_with_worktree_isolation
        from apps_eval.contracts.schemas import FindingRecord, ImprovementProposal
        from tools.hitl_governance import validate_hitl_presentation

        priors_path = root / "config" / "prompt_governance" / "priors.yaml"
        if not priors_path.is_file():
            v6_errs.append("missing_prompt_governance_priors_yaml")
        if (
            not callable(build_atomic_remediation_question)
            or not callable(record_remediation_decision)
            or not callable(apply_and_verify_with_worktree_isolation)
        ):
            v6_errs.append("flywheel_dispatcher_missing_required_callables")
        else:
            probe_f = FindingRecord(
                finding_id="find-ssot-probe",
                fingerprint_sha256="a" * 64,
                source_surface="online_eval",
                app_id="apps_rg",
                failed_gate_signature="x2_gates_passed",
                root_cause_bucket="probe_snake_case_bucket",
                owner_subsystem="resume_graph_engine",
                track="TRACK_2_CODE_FIX",
                priority="P1",
                status="OPEN",
                title="apps_rg x2_gates failure in tools/probe_file.py",
                summary="SSOT probe summary",
                recommended_action="Fix probe",
                occurrence_count=3,
                impact_score=18.5,
            )
            probe_p = ImprovementProposal(
                proposal_id="prop-ssot-probe",
                cluster_id="clst-ssot-probe",
                artifact_class="validator_or_code",
                autonomy_tier="TIER_C_PR_ONLY",
                risk_lane="LANE_2",
                target_path="resume_graph_engine/src/apps_rg/runtime/validators/x2.py",
                target_key=None,
                expected_current_value=None,
                proposed_value_or_patch={"action": "open_pr_for_root_cause_fix"},
                step_delta_magnitude=0.0,
                evidence_trace_ids=["probe-1"],
                source_receipt_digests=[],
                provenance_digest="b" * 64,
                evaluation_plan=["isolated_worktree_fix"],
                status="PROPOSED",
                expires_at_utc="2026-12-31T00:00:00Z",
            )
            q_probe = build_atomic_remediation_question(probe_f, probe_p)
            if len(q_probe.get("questions") or []) != 1:
                v6_errs.append("flywheel_dispatcher_emitted_non_atomic_question_count")
            pres_errs = validate_hitl_presentation(q_probe, enforce_visibility_and_jargon=True)
            if pres_errs:
                v6_errs.append(f"flywheel_dispatcher_jargon_or_length_violation:{pres_errs[0]}")
    except Exception as exc:  # guardian: allow-broad-exception -- fail closed on dispatcher parity import or probe error
        v6_errs.append(f"flywheel_dispatcher_probe_error:{exc}")

    vectors["V6_FLYWHEEL_HITL_REMEDIATION_PARITY"] = "PASS" if not v6_errs else "FAIL"
    for e in v6_errs:
        violations.append({"vector": "V6_FLYWHEEL_HITL_REMEDIATION_PARITY", "message": e})

    # Vector 7: External-Rubric Human Calibration, Nuanced Gold Corpus & Drift Receipt Parity (DIE Parity).
    v7_errs: list[str] = []
    try:
        from apps_eval.graders.judge.external_rubric_store import (
            DEFAULT_EXTERNAL_RUBRIC_REL_PATH,
            DEFAULT_HUMAN_GOLD_STORE_REL_PATH,
            ExternalRubricHumanStore,
            load_and_verify_external_rubric,
        )
        from apps_eval.graders.judge.gold_corpus import load_gold_candidates_jsonl, validate_stratification
        from apps_eval.graders.judge.ide_judge_drift_evaluator import verify_drift_receipt_digest

        rubric_path = root / DEFAULT_EXTERNAL_RUBRIC_REL_PATH
        rubric = load_and_verify_external_rubric(rubric_path)
        rubric_sha = str(rubric["rubric_sha256"])

        store_path = root / DEFAULT_HUMAN_GOLD_STORE_REL_PATH
        if store_path.is_file():
            ExternalRubricHumanStore(store_path=store_path, rubric_path=rubric_path).load_records()

        rg_gold_path = root / "data" / "judge_calibration" / "resume_gold_candidates.v1.jsonl"
        lic_gold_path = root / "data" / "judge_calibration" / "outreach_gold_candidates.v1.jsonl"
        if not rg_gold_path.is_file() or not lic_gold_path.is_file():
            v7_errs.append("missing_curated_48_item_gold_corpora")
        else:
            rg_errs = validate_stratification(load_gold_candidates_jsonl(rg_gold_path), engine="resume_engine")
            lic_errs = validate_stratification(load_gold_candidates_jsonl(lic_gold_path), engine="outreach_engine")
            v7_errs.extend(rg_errs)
            v7_errs.extend(lic_errs)

        rep_dir = root / "reports" / "ide_judge_calibration"
        if rep_dir.is_dir():
            for r_path in sorted(rep_dir.glob("*_drift_receipt.json")):
                raw_obj = json.loads(r_path.read_text(encoding="utf-8"))
                if not verify_drift_receipt_digest(raw_obj):
                    v7_errs.append(f"tampered_drift_receipt_digest:{r_path.name}")
                elif str(raw_obj.get("external_rubric_sha256") or "") != rubric_sha:
                    v7_errs.append(f"drift_receipt_rubric_sha256_mismatch:{r_path.name}")
                elif bool(raw_obj.get("drift_detected")) or not bool(raw_obj.get("passed", False)):
                    v7_errs.append(f"unresolved_ide_judge_drift_receipt:{r_path.name}")
    except Exception as exc:  # guardian: allow-broad-exception -- fail closed on V7 external rubric or gold corpus audit error
        v7_errs.append(f"external_rubric_human_drift_audit_error:{exc}")

    vectors["V7_EXTERNAL_RUBRIC_HUMAN_DRIFT"] = "PASS" if not v7_errs else "FAIL"
    for e in v7_errs:
        violations.append({"vector": "V7_EXTERNAL_RUBRIC_HUMAN_DRIFT", "message": e})

    # Vector 8: Clean-Slate Judge v3 Rubric SSOT, 300-Word Anti-Bloat Cap, Anti-Fork Bridge, and v2 Human Parity.
    v8_errs: list[str] = []
    try:
        import ast
        from apps_eval.graders.judge.external_rubric_store import (
            VALID_JUDGE_SURFACES,
            load_and_verify_external_rubric_v2,
        )
        from apps_eval.graders.judge.v3_evaluator import (
            JudgeV3SchemaError,
            build_v3_evaluation_bundle,
            parse_and_seal_v3_verdict,
        )
        from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3
        from tools.validate_judge_rubrics_v3 import validate_judge_rubrics_v3

        ok_v3, errs_v3, _ = validate_judge_rubrics_v3(
            root / "config" / "governance" / "judge_rubrics_v3.json",
            root / "config" / "governance" / "external_judge_rubric_v2.json",
        )
        if not ok_v3:
            v8_errs.extend(f"v3_rubric_gate:{err}" for err in (errs_v3 or ["failed"]))
        load_and_verify_external_rubric_v2(root / "config" / "governance" / "external_judge_rubric_v2.json")

        # Enforce INV-CENTRALIZED-JUDGE-V3-CORE: all 5 bridge accessors must be wired in apps_eval/graders/judge/*.py
        required_bridge_fns = {
            "get_judge_v3_rigor_engine",
            "get_judge_ide_router_v3",
            "get_judge_blind_protocol_v3",
            "get_judge_disjoint_jury_v3",
            "get_studio_session_contract",
        }
        observed_bridge_calls: set[str] = set()
        judge_pkg_dir = root / "apps_eval" / "graders" / "judge"
        for py_file in sorted(judge_pkg_dir.glob("*.py")):
            if py_file.name == "_core_governance_bridge.py":
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in required_bridge_fns:
                    observed_bridge_calls.add(node.func.id)
        unwired_bridge = sorted(required_bridge_fns - observed_bridge_calls)
        if unwired_bridge:
            v8_errs.append(f"unwired_core_governance_bridge_accessors:{unwired_bridge}")

        # Verify 100% of enabled_profiles are registered in VALID_JUDGE_SURFACES and referenced in production code
        manifest_doc = json.loads((root / "config" / "governance" / "judge_rubrics_v3.json").read_text(encoding="utf-8"))
        enabled_profiles = [str(p) for p in (manifest_doc.get("enabled_profiles") or [])]
        missing_surfaces = sorted(set(enabled_profiles) - set(VALID_JUDGE_SURFACES))
        if missing_surfaces:
            v8_errs.append(f"enabled_profiles_missing_from_VALID_JUDGE_SURFACES:{missing_surfaces}")

        prod_roots = (
            root / "resume_graph_engine" / "src",
            root / "outreach_engine" / "src",
            root / "apps_research",
            root / "apps_eval",
        )
        prod_corpus = "\n".join(
            p.read_text(encoding="utf-8", errors="ignore")
            for pr in prod_roots
            if pr.is_dir()
            for p in pr.rglob("*.py")
        )
        orphan_profiles = [
            pid for pid in enabled_profiles if pid not in prod_corpus and pid.split(":")[-1] not in prod_corpus
        ]
        if orphan_profiles:
            v8_errs.append(f"orphan_enabled_judge_v3_profiles:{orphan_profiles}")

        reg = JudgeRubricRegistryV3.load(root / "config" / "governance" / "judge_rubrics_v3.json")
        probe_bundle, probe_prof, _ = build_v3_evaluation_bundle(
            profile_token="agent_trace_and_calibration:human_calibration_studio",
            artifact_id="ssot-v8-probe",
            raw_input={
                "candidate_text": "Led enterprise AI governance delivery reducing cycle time by 30%.",
                "target_context": "Target: SVP AI Transformation",
                "source_evidence": ["Verified Career Fact: Led enterprise AI governance delivery (30% cycle reduction)."],
            },
            author_model_family="anthropic",
            registry=reg,
            repo_root=root,
        )
        # The probe judge is the live Slot 1 OpenAI CLI judge, so the only thing that can refuse the verdict is the
        # missing evidence span (not an unapproved judge identity).
        probe_judge = load_openai_cli_judge_pairing(root / "config" / "provider_profiles.yaml").slot1_model
        try:
            parse_and_seal_v3_verdict(
                {
                    "cold_read_takeaway": "Unsupported metric.",
                    "checks": {
                        cid: {"verdict": "NO" if cid == "unsupported_claim_absent" else "YES", "evidence_span": ""}
                        for cid in probe_prof.check_ids
                    },
                    "failure_tags": ["HALLUCINATED_FACT"],
                },
                bundle=probe_bundle,
                profile=probe_prof,
                rubric_sha256=reg.rubric_sha256,
                judge_model_id=probe_judge,
                judge_model_family="openai",
            )
            v8_errs.append("v3_evaluator_accepted_missing_evidence_span_on_no")
        except JudgeV3SchemaError:
            pass
    except Exception as exc:  # guardian: allow-broad-exception -- fail closed on V8 Judge v3 parity or probe error
        v8_errs.append(f"judge_v3_clean_slate_audit_error:{exc}")

    vectors["V8_JUDGE_V3_CLEAN_SLATE_PARITY"] = "PASS" if not v8_errs else "FAIL"
    for e in v8_errs:
        violations.append({"vector": "V8_JUDGE_V3_CLEAN_SLATE_PARITY", "message": e})

    return {
        "schema_version": "agents.multi_ssot_judge_gate_drift.v1",
        "status": "PASS" if not violations else "FAIL",
        "vectors": vectors,
        "violation_count": len(violations),
        "violations": violations,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit 5-vector multi-SSOT judge and gate drift.")
    parser.add_argument("--repo-root", default=".", help="Repository root path.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args(argv)

    report = audit_multi_ssot_judge_gate_drift(Path(args.repo_root).resolve())
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"[multi-ssot-judge-gate-drift] status={report['status']} violations={report['violation_count']}")
        for vec, st in report["vectors"].items():
            print(f"  - {vec}: {st}")
        for v in report["violations"]:
            print(f"      FAIL [{v['vector']}]: {v['message']}")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
