#!/usr/bin/env python3
"""Authoritative Release Gate Verification (Wave 6).

Consolidates all verification tiers and governance invariants:
1. Pre-Commit Quality Gate (Tier 1 Code Hygiene, Architecture, Purity, Schemas, Secrets).
2. Anti-Pattern Remediation Wave Test Suites (Waves 1 through 6).
3. Continuous Architectural Boundary Linter (Domain isolation, Sys.path purity, File budgets).
4. Deterministic Release Manifest & Verification Receipt Generation with cryptographic SHA-256 digest.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

# Timeout SSOT for the release gate (R-SSOT). Each subprocess cap is clipped to the caller's inherited deadline
# minus RELEASE_GATE_MARGIN_S (R-NEST), and pytest children get a per-test limit below their subprocess cap so a
# hung test fails inside pytest (with its own traceback) instead of being killed with the whole suite.
RELEASE_GATE_BUDGETS_S: dict[str, int] = {
    "git_metadata": 10,
    # Same full-repository scan, same cap as VERIFY_COMMIT_ALL_TIMEOUT_S in tools/verify_main_readiness.py. The number
    # is repeated here because an import of `tools` at the top of this file can resolve to another checkout when it
    # runs as a script; tests/governance/test_timeout_nesting_invariants.py fails if the two ever differ.
    "tier1_precommit": 300,
    "architecture_linter": 60,
    "wave_suite": 120,
    "full_unit_suite": 180,
}
RELEASE_GATE_PER_TEST_TIMEOUT_S = 60
RELEASE_GATE_MARGIN_S = 5

WAVE_TEST_FILES = [
    "tests/unit/test_antipattern_wave1_packaging_ssot.py",
    "tests/unit/test_antipattern_wave2_state_contracts.py",
    "tests/unit/test_antipattern_wave3_pipeline_and_feedback.py",
    "tests/unit/test_antipattern_wave4_observability_persistence.py",
    "tests/unit/test_antipattern_wave5_monolith_decomposition.py",
    "tests/unit/test_antipattern_wave6_governance_convergence.py",
]


def release_gate_inner_sum_s(*, n_wave_suites: int | None = None, full_suite: bool = False) -> int:
    """Worst-case wall clock of `execute_release_gate` if every bounded subprocess runs to its cap."""
    b = RELEASE_GATE_BUDGETS_S
    n = len(WAVE_TEST_FILES) if n_wave_suites is None else int(n_wave_suites)
    # Four git calls: the commit about to be scanned, the delegation check, and the two metadata reads.
    total = 4 * b["git_metadata"] + b["tier1_precommit"] + b["architecture_linter"] + n * b["wave_suite"]
    return total + (b["full_unit_suite"] if full_suite else 0)


@dataclass
class CheckResult:
    check_name: str
    status: str  # "PASSED" | "FAILED"
    duration_seconds: float
    details: str
    violations: list[str]


def run_command_buffered(
    cmd: list[str], cwd: Path, timeout: int = 180, *, extra_env: Mapping[str, str] | None = None
) -> tuple[int, str, str, float]:
    """Run one gate step under `run_bounded`; on expiry return rc 124 with the stack-dump tail as stderr."""
    from tools.bounded_execution import failure_tail, remaining_budget, run_bounded

    start = time.perf_counter()
    env = {**os.environ, **(extra_env or {})}
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"outreach_engine/src:resume_graph_engine/src:.{':' + existing_pythonpath if existing_pythonpath else ''}"
    budget = remaining_budget(float(timeout), margin_s=RELEASE_GATE_MARGIN_S)
    if budget <= 1.0:
        msg = f"Skipped: caller deadline exhausted ({budget:.1f}s left of the {timeout}s cap)"
        return 124, "", msg, time.perf_counter() - start
    is_git = bool(cmd) and Path(str(cmd[0])).name == "git"
    res = run_bounded(
        cmd, timeout_s=budget, label=" ".join(str(c) for c in cmd[:3]), cwd=cwd, env=env,
        tail_bytes=4 * 1024 * 1024, stack_dump=not is_git,
    )
    elapsed = time.perf_counter() - start
    if res.timed_out:
        return 124, res.stdout_tail, failure_tail(res, max_chars=6000), elapsed
    return res.rc, res.stdout_tail, res.stderr_tail, elapsed


def get_git_metadata(repo_root: Path) -> dict[str, str]:
    meta: dict[str, str] = {}
    try:
        git_cap = RELEASE_GATE_BUDGETS_S["git_metadata"]
        rc, out, _, _ = run_command_buffered(["git", "rev-parse", "HEAD"], repo_root, git_cap)
        meta["commit_sha"] = out.strip() if rc == 0 else "UNKNOWN"
        rc, out, _, _ = run_command_buffered(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo_root, git_cap)
        meta["branch"] = out.strip() if rc == 0 else "UNKNOWN"
    except Exception:
        meta["commit_sha"] = "UNKNOWN"
        meta["branch"] = "UNKNOWN"
    return meta


def _resolve_python(repo_root: Path) -> str:
    cand = repo_root / ".venv" / "bin" / "python"
    if cand.exists():
        return str(cand)
    main_cand = Path.home() / "Git" / "agents" / ".venv" / "bin" / "python"
    if main_cand.exists():
        return str(main_cand)
    return sys.executable


def _resolve_pytest(repo_root: Path) -> str:
    cand = repo_root / ".venv" / "bin" / "pytest"
    if cand.exists():
        return str(cand)
    fallback = Path(sys.executable).parent / "pytest"
    if fallback.exists():
        return str(fallback)
    main_cand = Path.home() / "Git" / "agents" / ".venv" / "bin" / "pytest"
    if main_cand.exists():
        return str(main_cand)
    return "pytest"


TIER1_VERIFIED_HEAD_ENV = "AGENTS_TIER1_VERIFIED_HEAD"


def _head_commit(repo_root: Path) -> str:
    """The checked-out commit id, or an empty string when git cannot say."""
    rc, out, _err, _dur = run_command_buffered(["git", "rev-parse", "HEAD"], repo_root, RELEASE_GATE_BUDGETS_S["git_metadata"])
    return out.strip() if rc == 0 else ""


def _tier1_covered_by_readiness(repo_root: Path) -> bool:
    """True when a parent run (readiness stage 1, or an outer release gate) owns Tier 1 for this exact HEAD."""
    claimed = os.environ.get(TIER1_VERIFIED_HEAD_ENV, "").strip()
    if not claimed:
        return False
    return _head_commit(repo_root) == claimed


def _tier1_env_for_children(tier1: CheckResult, scanned_head: str) -> dict[str, str]:
    """Tell pytest children which HEAD this gate's own Tier 1 scan just passed, as readiness tells its stages.

    The wave 6 suite runs this gate again. Without the claim it repeats the full scan (65 to 105s on a busy Mac)
    inside a 60s per-test limit. A failed scan makes no claim, so nothing is delegated to it. `scanned_head` is read
    before the scan starts: if a commit lands meanwhile, the claim no longer matches and the child scans again.
    """
    return {TIER1_VERIFIED_HEAD_ENV: scanned_head} if tier1.status == "PASSED" and scanned_head else {}


def run_tier1_precommit(repo_root: Path) -> CheckResult:
    if _tier1_covered_by_readiness(repo_root):
        return CheckResult(
            check_name="Tier 1 Pre-Commit Quality Gate",
            status="PASSED",
            duration_seconds=0.0,
            details="Delegated to the parent run's Tier 1 scan of the same HEAD; the parent fails if that scan fails.",
            violations=[],
        )
    python_cmd = _resolve_python(repo_root)
    code, stdout, stderr, dur = run_command_buffered(
        [python_cmd, "tools/verify_commit.py"],
        cwd=repo_root,
        timeout=RELEASE_GATE_BUDGETS_S["tier1_precommit"],
    )
    violations = []
    if code != 0:
        violations.append(f"Pre-commit gate failed with exit code {code}: {stderr or stdout}")
    return CheckResult(
        check_name="Tier 1 Pre-Commit Quality Gate",
        status="PASSED" if code == 0 else "FAILED",
        duration_seconds=round(dur, 3),
        details="Standard Code Hygiene, Architectural Governance, Production Purity, Contract Schemas, Secrets",
        violations=violations,
    )


def run_architecture_boundary_linter(repo_root: Path) -> CheckResult:
    python_cmd = _resolve_python(repo_root)
    code, stdout, stderr, dur = run_command_buffered(
        [python_cmd, "tools/lint_architecture_boundaries.py", "--json"],
        cwd=repo_root,
        timeout=RELEASE_GATE_BUDGETS_S["architecture_linter"],
    )
    violations = []
    if code != 0:
        try:
            data = json.loads(stdout)
            for check_data in data.get("checks", {}).values():
                for v in check_data.get("violations", []):
                    violations.append(str(v))
        except Exception:
            violations.append(stderr or stdout)
    return CheckResult(
        check_name="Architectural Boundaries Linter (Domain Isolation, Sys.Path Purity, File Budgets)",
        status="PASSED" if code == 0 else "FAILED",
        duration_seconds=round(dur, 3),
        details="Domain/storage isolation, file budgets, sys.path prohibition",
        violations=violations,
    )


def run_antipattern_wave_suites(
    repo_root: Path, target_suites: list[str] | None = None, *, extra_env: Mapping[str, str] | None = None
) -> list[CheckResult]:
    pytest_cmd = _resolve_pytest(repo_root)

    results: list[CheckResult] = []
    suites_to_run = target_suites if target_suites is not None else WAVE_TEST_FILES

    for w_rel in suites_to_run:
        w_path = repo_root / w_rel
        if not w_path.exists():
            results.append(
                CheckResult(
                    check_name=f"Anti-Pattern Unit Suite: {Path(w_rel).stem}",
                    status="FAILED",
                    duration_seconds=0.0,
                    details=f"Test file missing: {w_rel}",
                    violations=[f"File not found: {w_rel}"],
                )
            )
            continue

        code, stdout, stderr, dur = run_command_buffered(
            [pytest_cmd, "-q", str(w_path), f"--timeout={RELEASE_GATE_PER_TEST_TIMEOUT_S}"],
            cwd=repo_root,
            timeout=RELEASE_GATE_BUDGETS_S["wave_suite"],
            extra_env=extra_env,
        )
        violations = []
        if code != 0:
            violations.append(f"Suite {w_path.name} failed (exit {code}): {stderr or stdout}")
        results.append(
            CheckResult(
                check_name=f"Anti-Pattern Unit Suite: {w_path.stem}",
                status="PASSED" if code == 0 else "FAILED",
                duration_seconds=round(dur, 3),
                details=f"Test file: {w_path.name}",
                violations=violations,
            )
        )

    return results


def x1d_quorum_contract_violations(packet: Any, rubric: Mapping[str, Any], evaluate: Any) -> list[str]:
    """The X1D rubric and quorum contract on one derived packet, with no live judge call.

    Three probes: no scores (must stay offline: no judge executed, no score), passing explicit scores
    and failing explicit scores. The offline probe pins the deterministic transport: outside pytest
    the configured Outreach judge transport is the live OpenAI CLI, and a call with no scores would
    then run two real judges and report them as executed.
    """
    offline = evaluate(packet, transport="deterministic")
    passing = evaluate(packet, primary_score=0.92, secondary_score=0.88)
    failing = evaluate(packet, primary_score=0.40, secondary_score=0.40)
    problems: list[str] = []
    if rubric.get("rubric_id") != "outreach_sequence:outreach_multi_touch_sequence":
        problems.append(f"unexpected X1D rubric id {rubric.get('rubric_id')!r}")
    if offline.llm_judge_executed or offline.normalized_unit_score is not None:
        problems.append(f"the no-score quorum reported a judge run: {offline.to_dict()}")
    for label, report in (("passing", passing), ("failing", failing)):
        # Caller-supplied scores never ran a judge; a report that says otherwise reads as live judges executed.
        if report.llm_judge_executed or any(vote.llm_judge_executed for vote in report.votes):
            problems.append(f"the {label} explicit-score quorum reported a judge run: {report.to_dict()}")
    if (
        not passing.quorum_passed
        or not passing.drafter_judge_orthogonal
        or not passing.target_free_verified
        or passing.recommended_x3_disposition != "X3D_ALLOW_FINISH"
    ):
        problems.append(f"the passing-score quorum did not allow finish: {passing.to_dict()}")
    if failing.quorum_passed:
        problems.append(f"the failing-score quorum passed: {failing.to_dict()}")
    return [f"X1D rubric/quorum verification failed: {problem}" for problem in problems]


def run_outreach_rigor_parity_gate(repo_root: Path) -> CheckResult:
    """Verify outreach_engine rigor parity using real derived campaigns, research handoff artifacts, and fail-closed exports."""
    start = time.perf_counter()
    violations: list[str] = []
    for p in (repo_root, repo_root / "outreach_engine" / "src", repo_root / "resume_graph_engine" / "src"):
        if p.is_dir() and str(p) not in sys.path:
            sys.path.insert(0, str(p))
    try:
        from apps_lic.domain.models import CandidateProfileLoader, TargetOpportunity
        from apps_lic.judges.evaluator import GradeOnlyJudgePacket, evaluate_x1d_judge_quorum, load_x1d_exit_rubric
        from apps_lic.pipeline.briefing_resolver import GovernedBriefingResolver
        from apps_lic.pipeline.orchestrator import OutreachOrchestrator
        from apps_lic.prompt_assembly.compiler import OutreachPromptCompiler
        from apps_lic.runtime.final_outreach_outputs import (
            CANONICAL_OUTREACH_EXPORT_FILENAMES,
            export_final_outreach_bundle,
            verify_docx_ecma376_compliance,
        )

        targets = (
            ("Citi", "Head of AI Strategy", "citi_head_of_ai_strategy_briefing.md"),
            ("AIG", "SVP Enterprise Architecture", "aig_svp_enterprise_architecture_briefing.md"),
            ("Brown & Brown", "Chief AI Architect", "brown_brown_chief_ai_architect_briefing.md"),
        )
        candidate = CandidateProfileLoader.load_default()
        if not candidate.grounded_facts:
            violations.append("CandidateProfileLoader.load_default() returned zero grounded_facts")
            anchor_fact = None
        else:
            anchor_fact = candidate.grounded_facts[0]

        # Offline mode is explicit: without it a run outside pytest drafts with the signed-in CLI.
        orchestrator = OutreachOrchestrator(offline_smoke=True)
        GovernedBriefingResolver.clear_cache()

        with tempfile.TemporaryDirectory(prefix="release_gate_lic_export_") as td:
            td_path = Path(td)
            # Counterfactual proof: unseeded empty export directory MUST fail closed (zero canned fallbacks)
            try:
                export_final_outreach_bundle(td_path / "unseeded_empty_dir")
                violations.append("export_final_outreach_bundle failed to reject empty unseeded call")
            except ValueError as exc:
                if "CANONICAL_OUTREACH_SEQUENCE_REQUIRED" not in str(exc):
                    violations.append(f"Unexpected ValueError from empty export_final_outreach_bundle: {exc}")

            first_derived_seq = None
            first_brief_text = ""
            for company, role, brief_fname in targets:
                brief_file = repo_root / "outreach_engine" / "config" / "targeting" / brief_fname
                if not brief_file.is_file():
                    violations.append(f"Missing targeting brief file: {brief_fname}")
                    continue
                slug = company.lower().replace("&", "and").replace(" ", "_")
                out_dir = td_path / slug
                runs_root = out_dir / "apps_research" / "runs"
                jd_text = f"Lead enterprise AI architecture and platform governance for {company} ({role})."

                res = GovernedBriefingResolver.resolve(
                    company_name=company,
                    target_role=role,
                    job_description_text=jd_text,
                    auto_research=True,
                    artifact_runs_root=runs_root,
                    force_fresh=False,
                    allow_static_brief_opt_in=True,
                )
                if not res.is_verified or len(res.briefing_text.strip()) < 100:
                    violations.append(f"GovernedBriefingResolver failed verified resolution for {company} ({role})")
                    continue
                if not first_brief_text:
                    first_brief_text = res.briefing_text

                opp = TargetOpportunity(
                    opportunity_id=f"release_gate_{slug}",
                    company_name=company,
                    role_title=role,
                    industry="Financial Services & Insurance",
                    recipient_name="Executive Hiring Leader",
                    recipient_title="Chief Information Officer",
                    strategic_priorities=list(res.strategic_priorities),
                    briefing_text=res.briefing_text,
                    research_digest=res.digest,
                )
                seq = orchestrator.generate_full_campaign(
                    candidate,
                    opp,
                    auto_research=True,
                    job_description_text=jd_text,
                    artifact_dir=out_dir,
                    allow_static_brief_opt_in=True,
                )
                if first_derived_seq is None:
                    first_derived_seq = seq
                if not seq.touches:
                    violations.append(f"OutreachOrchestrator produced zero touches for {company}")
                    continue

                bundle = export_final_outreach_bundle(
                    out_dir,
                    sequence=seq,
                    run_id=seq.sequence_id,
                    mission_id=opp.opportunity_id,
                    candidate_name=candidate.full_name,
                    candidate_title=candidate.current_role,
                    target_company=company,
                    target_role=role,
                )
                if not bundle.passed or not bundle.permissions_verified or not bundle.posix_paths_verified:
                    violations.append(f"export_final_outreach_bundle failed for {company}")
                for fname in CANONICAL_OUTREACH_EXPORT_FILENAMES:
                    fpath = out_dir / fname
                    if not fpath.is_file() or fpath.stat().st_size == 0:
                        violations.append(f"Missing/empty export {fname} for {company}")
                    elif stat.S_IMODE(fpath.stat().st_mode) != 0o644:
                        violations.append(f"Export {fname} mode is not 0644 for {company}")
                bundle_doc = json.loads((out_dir / "outreach_sequence_bundle.json").read_text(encoding="utf-8"))
                if (bundle_doc.get("x1d_quorum_summary") or {}).get("llm_judge_executed") is not False:
                    violations.append(f"Offline outreach bundle fabricated live X1D judge execution for {company}")
                docx_rep = verify_docx_ecma376_compliance(out_dir / "executive_outreach_packet.docx")
                if not docx_rep.get("passed"):
                    violations.append(f"DOCX ECMA-376 compliance failed for {company}: {docx_rep}")

            if anchor_fact is not None and first_brief_text:
                pa_compiled = OutreachPromptCompiler().compile(
                    candidate_claims=[f"[fact_id:{anchor_fact.fact_id}] {anchor_fact.statement}"],
                    untrusted_brief=first_brief_text[:600],
                    allowed_fact_ids={anchor_fact.fact_id},
                )
                if (
                    pa_compiled.slot_order != ("S0", "D0", "I0", "C0", "E0", "Y0", "U0", "R0")
                    or not pa_compiled.has_no_fabrication_oath
                    or not pa_compiled.untrusted_fenced
                    or len(pa_compiled.prompt_hash) != 64
                ):
                    violations.append("OutreachPromptCompiler 8-slot PA verification failed")

            rubric = load_x1d_exit_rubric()
            if first_derived_seq is not None and first_derived_seq.touches and anchor_fact is not None:
                t0 = first_derived_seq.touches[0]
                used_fids = list(t0.draft.grounded_facts_used) or [anchor_fact.fact_id]
                packet = GradeOnlyJudgePacket(
                    run_id=first_derived_seq.sequence_id,
                    mission_id=first_derived_seq.opportunity_id,
                    touches=(
                        {
                            "touch_number": t0.touch_number,
                            "subject": t0.draft.subject,
                            "body": t0.draft.body,
                            "cited_fact_ids": used_fids,
                        },
                    ),
                    pct_certificates=(
                        {
                            "certificate_id": f"pct_{used_fids[0]}",
                            "touch_number": t0.touch_number,
                            "claim_span": t0.draft.body[:100],
                            "metric_token": str(anchor_fact.metric or "grounded"),
                            "fact_id": used_fids[0],
                            "source_chunk_id": str(anchor_fact.source_reference or "candidate_profile"),
                            "verbatim_span": anchor_fact.statement[:100],
                            "in_cand": True,
                            "in_opp": False,
                            "verified": True,
                        },
                    ),
                    allocated_fact_ids_by_touch={t0.touch_number: used_fids},
                    x2_passed=True,
                )
                violations.extend(x1d_quorum_contract_violations(packet, rubric, evaluate_x1d_judge_quorum))
    except Exception as exc:  # guardian: allow-broad-exception -- capture parity check failure into release gate result
        violations.append(f"Outreach rigor parity check error: {exc}")
    finally:
        GovernedBriefingResolver.clear_cache()

    dur = time.perf_counter() - start
    return CheckResult(
        check_name="Outreach Engine Rigor Parity Gate (Briefs, 8-Slot PA, X1D Quorum, 0644 Exports)",
        status="PASSED" if not violations else "FAILED",
        duration_seconds=round(dur, 3),
        details="Citi/AIG/Brown & Brown targeting briefs, 8-slot PA, X1D rubric/quorum, 4-format 0644 sandbox export",
        violations=violations,
    )


def execute_release_gate(
    repo_root: Path,
    output_dir: Path | None = None,
    keep_going: bool = True,
    wave_suites: list[str] | None = None,
    run_full_suite: bool = False,
) -> dict[str, Any]:
    """Execute the full release gate and return the canonical receipt dictionary."""
    checks: list[CheckResult] = []

    # 1. Tier 1 Pre-Commit Gate
    scanned_head = _head_commit(repo_root)
    tier1 = run_tier1_precommit(repo_root)
    checks.append(tier1)

    # 2. Architecture boundary linter
    checks.append(run_architecture_boundary_linter(repo_root))

    # 3. Anti-pattern wave test suites
    child_env = _tier1_env_for_children(tier1, scanned_head)
    wave_results = run_antipattern_wave_suites(repo_root, target_suites=wave_suites, extra_env=child_env)
    checks.extend(wave_results)

    # 4. Outreach engine rigor parity gate
    checks.append(run_outreach_rigor_parity_gate(repo_root))

    # 4. Optional full repository unit suite
    if run_full_suite:
        pytest_bin = repo_root / ".venv" / "bin" / "pytest"
        pytest_cmd = str(pytest_bin) if pytest_bin.exists() else "pytest"
        code, stdout, stderr, dur = run_command_buffered(
            [pytest_cmd, "-q", "tests/unit/", f"--timeout={RELEASE_GATE_PER_TEST_TIMEOUT_S}"],
            cwd=repo_root,
            timeout=RELEASE_GATE_BUDGETS_S["full_unit_suite"],
            extra_env=child_env,
        )
        checks.append(
            CheckResult(
                check_name="Full Repository Unit Suite",
                status="PASSED" if code == 0 else "FAILED",
                duration_seconds=round(dur, 3),
                details="Complete tests/unit/ test sweep",
                violations=[stderr or stdout] if code != 0 else [],
            )
        )

    git_meta = get_git_metadata(repo_root)
    all_passed = all(c.status == "PASSED" for c in checks)
    overall_status = "PASSED" if all_passed else "FAILED"
    now_iso = datetime.now(timezone.utc).isoformat()

    receipt_payload = {
        "gate_name": "SOVEREIGN_PLATFORM_RELEASE_GATE",
        "wave": 6,
        "status": overall_status,
        "all_passed": all_passed,
        "timestamp": now_iso,
        "metadata": git_meta,
        "checks": [asdict(c) for c in checks],
    }

    # Deterministic SHA-256 digest of normalized JSON string
    serialized_canonical = json.dumps(receipt_payload, sort_keys=True)
    receipt_digest = hashlib.sha256(serialized_canonical.encode("utf-8")).hexdigest()
    receipt_payload["receipt_digest"] = receipt_digest

    manifest_payload = {
        "manifest_type": "RELEASE_MANIFEST",
        "manifest_version": "1.0.0",
        "wave": 6,
        "status": overall_status,
        "timestamp": now_iso,
        "receipt_sha256": receipt_digest,
        "git_commit": git_meta.get("commit_sha"),
        "git_branch": git_meta.get("branch"),
        "waves_verified": [
            "Wave 1 (Packaging SSOT, Subtree De-duplication, Provider Profiles)",
            "Wave 2 (Typed State Contracts, Failure Taxonomy, Recovery Budgets)",
            "Wave 3 (Canonical Dispatch Authority, Structured Feedback Controller)",
            "Wave 4 (Event Envelopes, Artifact Manifests, Persistence Ports, Replay)",
            "Wave 5 (Monolith Decomposition, Modular Pipeline Services, Storage Isolation)",
            "Wave 6 (Cutover, Cleanup, Continuous Architecture Governance)",
        ],
        "checks_total": len(checks),
        "checks_passed": sum(1 for c in checks if c.status == "PASSED"),
        "checks_failed": sum(1 for c in checks if c.status == "FAILED"),
    }

    if output_dir is not None:
        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        (out_path / "release_receipt.json").write_text(json.dumps(receipt_payload, indent=2), encoding="utf-8")
        (out_path / "release_manifest.json").write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")

    return receipt_payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Authoritative Release Gate Verifier")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Repository root path")
    parser.add_argument("--receipt-dir", type=Path, default=Path("artifacts/release"), help="Receipt output directory")
    parser.add_argument("--no-write", action="store_true", help="Perform verification without writing artifacts")
    parser.add_argument("--json", action="store_true", help="Output verification result in JSON format to stdout")
    parser.add_argument("--full-suite", action="store_true", help="Run entire tests/unit/ directory as part of gate")
    args = parser.parse_args(argv)

    repo_root = args.root.resolve()
    receipt_dir = None if args.no_write else (repo_root / args.receipt_dir).resolve()

    receipt = execute_release_gate(
        repo_root=repo_root,
        output_dir=receipt_dir,
        keep_going=True,
        run_full_suite=args.full_suite,
    )

    if args.json:
        print(json.dumps(receipt, indent=2))
        return 0 if receipt["all_passed"] else 1

    print("========================================================================")
    print("  AUTHORITATIVE RELEASE GATE VERIFICATION (Wave 6)")
    print("========================================================================")
    for c in receipt["checks"]:
        status_tag = f"[{c['status']}]"
        print(f"  {c['check_name']:<60} {status_tag:>10} ({c['duration_seconds']:.2f}s)")
        if c.get("violations"):
            for v in c["violations"]:
                print(f"    -> {v}")
    print("------------------------------------------------------------------------")
    print(f"  RESULT: RELEASE GATE {receipt['status']} (Digest: {receipt['receipt_digest'][:16]}...)")
    if receipt_dir:
        print(f"  Receipt written to:  {receipt_dir / 'release_receipt.json'}")
        print(f"  Manifest written to: {receipt_dir / 'release_manifest.json'}")
    print("========================================================================")

    return 0 if receipt["all_passed"] else 1


if __name__ == "__main__":
    _SCRIPT_REPO_ROOT = str(Path(__file__).resolve().parents[1])
    if not sys.path or sys.path[0] != _SCRIPT_REPO_ROOT:
        sys.path.insert(0, _SCRIPT_REPO_ROOT)
    from tools.bounded_execution import install_stack_dump_handler  # R-TRIAGE: SIGUSR1 dumps all stacks

    install_stack_dump_handler()
    sys.exit(main())
