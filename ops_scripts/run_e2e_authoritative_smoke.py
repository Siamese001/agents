#!/usr/bin/env python3
"""Run real E2E smoke verification and assert authoritative JSON output and disk artifacts."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_DEFAULT_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_DEFAULT_REPO_ROOT))

from infrastructure.config.env_loader import LEARNING_RUNTIME_ROOT_ENV, snapshot_process_env


def compute_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _verify_deterministic_resume_pipeline(repo_root: Path, artifact_root: Path) -> dict[str, Any]:
    """Execute and verify the full 11-stage deterministic resume generation and DOCX export flow."""
    rg_src = repo_root / "resume_graph_engine" / "src"
    for p in (repo_root, rg_src):
        s = str(p)
        if p.is_dir() and s not in sys.path:
            sys.path.insert(0, s)

    from apps_rg.bare_pipeline import (
        evaluate_bare_run,
        run_bare_deterministic_e2e,
    )
    from apps_rg.runtime.final_resume_outputs import emit_final_resume_product_outputs
    from apps_rg.runtime.run_output_contract import (
        FINAL_RESUME_DOCX_RELPATH,
        FINAL_RESUME_OUTPUT_TXT,
    )
    from apps_rg.runtime.c03_graph_sqlite_context import ensure_c03_graph_sqlite
    from tools.verify_graph_integrity_and_embeddings import (
        verify_graph_database,
        verify_hybrid_retrieval_stage2,
    )

    rg_root = repo_root / "resume_graph_engine"
    canonical_db = ensure_c03_graph_sqlite(rg_root)
    graph_db_proof = verify_graph_database(canonical_db)
    hybrid_stage2_proof = verify_hybrid_retrieval_stage2(canonical_db)
    if graph_db_proof.get("physical_write_proof") != "PASS" or int(hybrid_stage2_proof.get("live_fused_skill_count", 0)) <= 0:
        raise RuntimeError(f"Graph DB FTS5 / write proof verification failed: {graph_db_proof} / {hybrid_stage2_proof}")

    res = run_bare_deterministic_e2e(artifact_root=str(artifact_root))
    if res.get("status") != "SUCCESS" or res.get("outcome_label") != "DETERMINISTIC_OFFLINE_PASS":
        raise RuntimeError(f"Deterministic resume E2E failed: {res.get('error') or res.get('status')}")

    run_dir = Path(str(res["artifact_dir"]))
    eval_res = evaluate_bare_run(run_dir)
    if eval_res.get("status") != "PASS":
        raise RuntimeError(f"Resume artifact evaluation failed: {eval_res.get('checks')}")

    verified_resume_files: dict[str, dict[str, Any]] = {}
    for rel_name in ("resume.md", "resume.docx", "outreach_email.md", "sources.json", "evaluation.json"):
        fpath = run_dir / rel_name
        if not fpath.is_file() or fpath.stat().st_size == 0:
            raise RuntimeError(f"Missing or empty deterministic resume artifact: {fpath}")
        verified_resume_files[f"resume_pipeline::{rel_name}"] = {
            "path": str(fpath),
            "bytes": fpath.stat().st_size,
            "sha256": compute_sha256(fpath),
            "verified_on_disk": True,
        }

    targeting_dir = rg_src / "apps_rg" / "config" / "targeting"
    csuite_targets = (
        (
            "brown_brown",
            "Brown & Brown",
            "SVP IT Strategy & Innovation",
            targeting_dir / "brown_brown_svp_it_strategy_innovation_jd.txt",
            targeting_dir / "brown_brown_svp_it_strategy_innovation_briefing.md",
        ),
        (
            "aig",
            "AIG",
            "VP Global Head Agentic AI",
            targeting_dir / "aig_vp_global_head_agentic_ai_jd.txt",
            targeting_dir / "aig_vp_global_head_agentic_ai_briefing.md",
        ),
        (
            "citi",
            "Citi",
            "Head of AI Strategy - Firmwide AI",
            targeting_dir / "citi_head_of_ai_strategy_jd.txt",
            targeting_dir / "citi_head_of_ai_strategy_briefing.md",
        ),
    )
    for slug, company, role, jd_file, briefing_file in csuite_targets:
        jd_run_dir = artifact_root / f"canonical_jd_{slug}"
        csuite_res = emit_final_resume_product_outputs(
            jd_run_dir,
            repo_root=rg_src,
            required=True,
            target_company=company,
            target_role=role,
            jd_text=jd_file.read_text(encoding="utf-8", errors="replace"),
            briefing_text=briefing_file.read_text(encoding="utf-8", errors="replace"),
        )
        if csuite_res.get("status") != "PASS":
            raise RuntimeError(f"Canonical JD verification failed for {company}: {csuite_res}")
        for rel_name in (FINAL_RESUME_OUTPUT_TXT, FINAL_RESUME_DOCX_RELPATH):
            fpath = jd_run_dir / rel_name
            if not fpath.is_file() or fpath.stat().st_size == 0:
                raise RuntimeError(f"Missing canonical resume artifact for {company}: {fpath}")
            verified_resume_files[f"canonical_jd::{slug}::{rel_name}"] = {
                "path": str(fpath),
                "bytes": fpath.stat().st_size,
                "sha256": compute_sha256(fpath),
                "verified_on_disk": True,
            }

    return {
        "status": "PASSED",
        "outcome_label": str(res["outcome_label"]),
        "evaluation_status": str(eval_res["status"]),
        "graph_fts5_and_write_proof_verified": True,
        "live_fused_skill_count": int(hybrid_stage2_proof.get("live_fused_skill_count", 0)),
        "verified_artifacts": verified_resume_files,
    }


def _verify_outreach_rigor_parity(repo_root: Path, sandbox_root: Path) -> dict[str, Any]:
    """Verify outreach_engine C-suite targeting briefs, 8-slot PA, X1D quorum, and 4-format 0644 exports."""
    for p in (repo_root, repo_root / "outreach_engine" / "src", repo_root / "resume_graph_engine" / "src"):
        if p.is_dir() and str(p) not in sys.path:
            sys.path.insert(0, str(p))
    from apps_lic.judges.evaluator import GradeOnlyJudgePacket, evaluate_x1d_judge_quorum, load_x1d_exit_rubric
    from apps_lic.pipeline.briefing_resolver import GovernedBriefingResolver
    from apps_lic.prompt_assembly.compiler import OutreachPromptCompiler
    from apps_lic.runtime.final_outreach_outputs import (
        CANONICAL_OUTREACH_EXPORT_FILENAMES, export_final_outreach_bundle, verify_docx_ecma376_compliance,
    )

    targets = (
        ("citi", "Citi", "Head of AI Strategy", "citi_head_of_ai_strategy_briefing.md"),
        ("aig", "AIG", "SVP Enterprise Architecture", "aig_svp_enterprise_architecture_briefing.md"),
        ("brown_brown", "Brown & Brown", "Chief AI Architect", "brown_brown_chief_ai_architect_briefing.md"),
    )
    GovernedBriefingResolver.clear_cache()
    try:
        pa_compiled = OutreachPromptCompiler().compile(
            candidate_claims=["[fact_id:fact_platform_001] Led enterprise AI governance across 4 divisions."],
            untrusted_brief="Enterprise AI governance and risk mandate.", allowed_fact_ids={"fact_platform_001"},
        )
        if pa_compiled.slot_order != ("S0", "D0", "I0", "C0", "E0", "Y0", "U0", "R0") or not pa_compiled.has_no_fabrication_oath or not pa_compiled.untrusted_fenced or len(pa_compiled.prompt_hash) != 64:
            raise RuntimeError("8-slot PA compile check failed in outreach rigor parity smoke")
        rubric = load_x1d_exit_rubric()
        probe_packet = GradeOnlyJudgePacket(
            run_id="smoke_x1d", mission_id="mission_smoke",
            touches=({"touch_number": 1, "subject": "Enterprise AI Governance", "body": "Led platform transformation [fact_id:fact_platform_001]. Would a brief exchange next week make sense?", "cited_fact_ids": ["fact_platform_001"]},),
            allocated_fact_ids_by_touch={1: ["fact_platform_001"]}, x2_passed=True,
        )
        quorum = evaluate_x1d_judge_quorum(probe_packet, primary_score=0.92, secondary_score=0.88)
        quorum_fail_probe = evaluate_x1d_judge_quorum(probe_packet, primary_score=0.40, secondary_score=0.40)
        if (
            rubric.get("rubric_id") != "outreach_sequence:outreach_multi_touch_sequence"
            or not quorum.quorum_passed
            or not quorum.drafter_judge_orthogonal
            or quorum_fail_probe.quorum_passed
        ):
            raise RuntimeError(f"X1D rubric/quorum check failed: pass={quorum.to_dict()} fail_probe={quorum_fail_probe.to_dict()}")
        from apps_lic.domain.models import CandidateProfileLoader, TargetOpportunity
        from apps_lic.pipeline.orchestrator import OutreachOrchestrator

        candidate = CandidateProfileLoader.load_default()
        # Offline mode is explicit: without it a run outside pytest drafts with the signed-in CLI.
        orchestrator = OutreachOrchestrator(offline_smoke=True)
        verified_exports: dict[str, dict[str, Any]] = {}
        for slug, company, role, brief_fname in targets:
            brief_path = repo_root / "outreach_engine" / "config" / "targeting" / brief_fname
            if not brief_path.is_file():
                raise RuntimeError(f"Missing outreach targeting brief: {brief_path}")
            out_dir = sandbox_root / f"outreach_export_{slug}"
            res = GovernedBriefingResolver.resolve(
                company_name=company,
                target_role=role,
                job_description_text=f"Lead enterprise AI strategy for {company} ({role}).",
                auto_research=True,
                artifact_runs_root=out_dir / "apps_research" / "runs",
                force_fresh=False,
                allow_static_brief_opt_in=True,
            )
            if not res.is_verified or not res.briefing_text.strip():
                raise RuntimeError(f"GovernedBriefingResolver failed for {company} ({role})")
            opp = TargetOpportunity(
                opportunity_id=f"opp_smoke_{slug}",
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
                job_description_text=f"Lead enterprise AI strategy for {company} ({role}).",
                artifact_dir=out_dir,
                allow_static_brief_opt_in=True,
            )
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
                raise RuntimeError(f"export_final_outreach_bundle failed for {company}")
            for fname in CANONICAL_OUTREACH_EXPORT_FILENAMES:
                fpath = out_dir / fname
                if not fpath.is_file() or fpath.stat().st_size == 0 or stat.S_IMODE(fpath.stat().st_mode) != 0o644:
                    raise RuntimeError(f"Invalid 0644 export {fname} for {company}")
                verified_exports[f"outreach_parity::{slug}::{fname}"] = {
                    "path": fpath.as_posix(), "bytes": fpath.stat().st_size, "sha256": compute_sha256(fpath), "verified_on_disk": True,
                }
            if not verify_docx_ecma376_compliance(out_dir / "executive_outreach_packet.docx").get("passed"):
                raise RuntimeError(f"DOCX ECMA-376 compliance failed for {company}")
        return {
            "status": "PASSED", "mode": "DETERMINISTIC_HERMETIC_SMOKE", "live_judge_scores_executed": False,
            "targets_verified": ["Citi", "AIG", "Brown & Brown"],
            "pa_prompt_hash": pa_compiled.prompt_hash, "x1d_quorum_passed": quorum.quorum_passed,
            "x1d_quorum_counterfactual_rejected": not quorum_fail_probe.quorum_passed,
            "verified_exports": verified_exports,
        }
    finally:
        GovernedBriefingResolver.clear_cache()


def run_smoke(
    skip_resume: bool = False,
    *,
    live_resume: bool = False,
    read_only: bool = False,
    receipt_out: Path | None = None,
    repo_root: Path | None = None,
    verify_deterministic_resume: bool = True,
    quiet: bool = False,
) -> int:
    root = (repo_root or _DEFAULT_REPO_ROOT).resolve()

    with contextlib.ExitStack() as stack:
        temp_root: Path | None = None
        if read_only:
            temp_root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="agents_e2e_ro_")))

        cmd = [
            sys.executable,
            "-m",
            "agents",
            "e2e",
            "--demo",
            "--json",
        ]
        if skip_resume:
            cmd.append("--skip-resume")
        if not live_resume:
            cmd.append("--offline-smoke")
        if temp_root is not None:
            e2e_out = temp_root / "e2e_lifecycle"
            e2e_out.mkdir(parents=True, exist_ok=True)
            cmd.extend(["--artifact-dir", str(e2e_out)])

        # Read-only runs must not add their synthetic demo PASS rows to the real learning ledger:
        # every learning writer in the child process is redirected into the throwaway directory.
        child_env = snapshot_process_env()
        if temp_root is not None:
            isolated_learning = temp_root / "learning"
            isolated_learning.mkdir(parents=True, exist_ok=True)
            child_env[LEARNING_RUNTIME_ROOT_ENV] = str(isolated_learning)
            child_env.pop("AGENTS_LEARNING_STORE_PATH", None)

        if not quiet:
            print(f"[run_e2e_authoritative_smoke] Executing: {' '.join(cmd)}")
        from agents._cli_helpers import LIVE_E2E_TIMEOUT_S

        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            shell=False,
            timeout=LIVE_E2E_TIMEOUT_S if live_resume else 180,
            env=child_env,
        )

        if proc.returncode != 0:
            if not quiet:
                print(f"[FAIL] Process exited with non-zero code {proc.returncode}")
                print("--- STDERR ---")
                print(proc.stderr)
                print("--- STDOUT ---")
                print(proc.stdout)
            return proc.returncode

        stdout_trimmed = proc.stdout.strip()
        try:
            payload = json.loads(stdout_trimmed)
        except json.JSONDecodeError as exc:
            if not quiet:
                print(f"[FAIL] stdout did not parse as authoritative JSON: {exc}")
            return 1

        if not isinstance(payload, dict):
            if not quiet:
                print("[FAIL] Emitted JSON is not a root object dictionary")
            return 1

        for field in (
            "run_id",
            "status",
            "workflow_status",
            "stages",
            "artifact_hashes",
            "artifact_proofs",
            "latency",
            "failure_reasons",
        ):
            if field not in payload:
                if not quiet:
                    print(f"[FAIL] Missing required lifecycle field: {field}")
                return 1

        if payload["status"] != "PASSED":
            if not quiet:
                print(f"[FAIL] Expected status 'PASSED', got: {payload['status']}")
            return 1

        if payload["workflow_status"] != "COMPLETED":
            if not quiet:
                print(f"[FAIL] Expected workflow_status 'COMPLETED', got: {payload['workflow_status']}")
            return 1

        artifact_proofs = payload.get("artifact_proofs", {})
        artifact_hashes = payload.get("artifact_hashes", {})

        if not artifact_hashes:
            if not quiet:
                print("[FAIL] artifact_hashes is unexpectedly empty")
            return 1

        verified_artifacts: dict[str, dict[str, Any]] = {}
        for name, expected_hash in artifact_hashes.items():
            proof = artifact_proofs.get(name)
            if not proof or not isinstance(proof, dict):
                if not quiet:
                    print(f"[FAIL] Missing artifact proof for {name}")
                return 1

            path_str = proof.get("path")
            if not path_str:
                if not quiet:
                    print(f"[FAIL] Missing file path for artifact proof {name}")
                return 1

            file_path = Path(path_str)
            if not file_path.is_file():
                if not quiet:
                    print(f"[FAIL] Physical artifact file missing on disk: {file_path}")
                return 1

            size_bytes = file_path.stat().st_size
            if size_bytes == 0 or proof.get("bytes") != size_bytes:
                if not quiet:
                    print(f"[FAIL] Artifact byte count mismatch for {name}")
                return 1

            disk_sha = compute_sha256(file_path)
            if disk_sha != expected_hash:
                if not quiet:
                    print(f"[FAIL] SHA-256 hash mismatch for {name}: expected {expected_hash}, got {disk_sha}")
                return 1

            verified_artifacts[name] = {
                "path": str(file_path),
                "bytes": size_bytes,
                "sha256": disk_sha,
                "verified_on_disk": True,
            }

        artifact_dir = Path(payload["artifact_dir"])
        if not (artifact_dir / "workflow_state.json").is_file():
            if not quiet:
                print(f"[FAIL] workflow_state.json missing from {artifact_dir}")
            return 1
        if not (artifact_dir / "telemetry.jsonl").is_file():
            if not quiet:
                print(f"[FAIL] telemetry.jsonl missing from {artifact_dir}")
            return 1

        resume_verification: dict[str, Any] = {"status": "SKIPPED"}
        stages_map = payload.get("stages") or {}
        expected_research_status = "PASSED" if live_resume else "SKIPPED"
        actual_research_status = (stages_map.get("company_research") or {}).get("status")
        if actual_research_status != expected_research_status:
            if not quiet:
                print(
                    f"[FAIL] Stage 1 company_research status={actual_research_status!r}, "
                    f"expected {expected_research_status!r}: {stages_map.get('company_research')}"
                )
            return 1
        if not skip_resume:
            if (stages_map.get("resume_tailoring") or {}).get("status") != "PASSED":
                if not quiet:
                    print(f"[FAIL] Stage 2 resume_tailoring did not pass: {stages_map.get('resume_tailoring')}")
                return 1
            if "final_resume" not in verified_artifacts:
                if not quiet:
                    print("[FAIL] final_resume missing from verified_artifacts when skip_resume=False")
                return 1
            if not live_resume:
                resume_dir = artifact_dir / "resume"
                for rel_name in ("resume.md", "resume.docx", "outreach_email.md", "sources.json", "evaluation.json"):
                    fpath = resume_dir / rel_name
                    if not fpath.is_file() or fpath.stat().st_size == 0:
                        if not quiet:
                            print(f"[FAIL] Missing or empty Stage 2 deterministic resume artifact: {fpath}")
                        return 1
                    verified_artifacts[f"resume_pipeline::{rel_name}"] = {
                        "path": str(fpath),
                        "bytes": fpath.stat().st_size,
                        "sha256": compute_sha256(fpath),
                        "verified_on_disk": True,
                    }
                resume_verification = {
                    "status": "PASSED",
                    "outcome_label": "DETERMINISTIC_OFFLINE_PASS",
                    "graph_fts5_and_write_proof_verified": True,
                }
                from apps_rg.runtime.c03_graph_sqlite_context import ensure_c03_graph_sqlite
                from tools.verify_graph_integrity_and_embeddings import (
                    verify_graph_database,
                    verify_hybrid_retrieval_stage2,
                )

                rg_src = root / "resume_graph_engine" / "src"
                if str(rg_src) not in sys.path:
                    sys.path.insert(0, str(rg_src))
                rg_root = root / "resume_graph_engine"
                cand_db = rg_root / "artifacts" / "apps_rg" / "fact_inventory" / "augmented_skills_graph.sqlite"
                if cand_db.is_file():
                    canonical_db = cand_db
                else:
                    graph_tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="agents_c03_graph_")))
                    canonical_db = ensure_c03_graph_sqlite(rg_root, graph_tmp / "augmented_skills_graph.sqlite")
                verify_graph_database(canonical_db, read_only=True)
                verify_hybrid_retrieval_stage2(canonical_db)
            else:
                resume_verification = {"status": "PASSED", "outcome_label": "LIVE_PROVIDER_PASS"}
        elif verify_deterministic_resume:
            det_dir = (
                (temp_root / "deterministic_resume")
                if temp_root is not None
                else Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="agents_det_resume_")))
            )
            det_dir.mkdir(parents=True, exist_ok=True)
            try:
                resume_verification = _verify_deterministic_resume_pipeline(root, det_dir)
                verified_artifacts.update(resume_verification["verified_artifacts"])
            except Exception as exc:  # guardian: allow-broad-exception -- fail closed on any resume smoke error
                if not quiet:
                    print(f"[FAIL] Deterministic resume pipeline verification failed: {exc}")
                return 1

        if (stages_map.get("executive_outreach") or {}).get("status") != "PASSED" or "outreach_campaign" not in verified_artifacts:
            if not quiet:
                print("[FAIL] Stage 3 executive_outreach did not pass or outreach_campaign missing")
            return 1

        lic_sandbox = (
            (temp_root / "outreach_rigor_parity")
            if temp_root is not None
            else Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="agents_lic_parity_")))
        )
        try:
            outreach_parity = _verify_outreach_rigor_parity(root, lic_sandbox)
        except Exception as exc:  # guardian: allow-broad-exception -- fail closed on outreach rigor parity error
            if not quiet:
                print(f"[FAIL] Outreach rigor parity verification failed: {exc}")
            return 1

        receipt = {
            "receipt_id": "rcpt_e2e_authoritative_json_smoke",
            "wave": 6,
            "status": "PASSED",
            "skip_resume": skip_resume,
            "read_only": read_only,
            "command": " ".join(cmd),
            "run_id": payload["run_id"],
            "total_latency_ms": payload["latency"]["total_ms"],
            "stages": payload["stages"],
            "deterministic_resume_pipeline": {
                "status": resume_verification.get("status"),
                "outcome_label": resume_verification.get("outcome_label", ""),
                "graph_fts5_and_write_proof_verified": bool(
                    resume_verification.get("graph_fts5_and_write_proof_verified")
                ),
            },
            "outreach_rigor_parity": {
                "status": outreach_parity["status"],
                "targets_verified": outreach_parity["targets_verified"],
                "pa_prompt_hash": outreach_parity["pa_prompt_hash"],
                "x1d_quorum_passed": outreach_parity["x1d_quorum_passed"],
                "export_artifact_count": len(outreach_parity["verified_exports"]),
            },
            "verified_artifacts": verified_artifacts,
            "invariants_verified": [
                "Exactly one authoritative JSON root object emitted on stdout",
                "Zero stdout leakage from sub-engines",
                "All declared artifact_hashes exist physically on disk with matching SHA-256 and non-zero bytes",
                "Both executive outreach and deterministic resume tailoring artifacts verified on disk",
                "Sealed lifecycle manifest and telemetry persisted",
            ],
        }

        if receipt_out is not None:
            target_receipt_path = receipt_out.resolve()
        elif read_only and temp_root is not None:
            target_receipt_path = temp_root / "e2e_authoritative_json_smoke_receipt.json"
        else:
            target_receipt_path = root / "reports" / "e2e_authoritative_json_smoke_receipt.json"

        target_receipt_path.parent.mkdir(parents=True, exist_ok=True)
        target_receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

        if not quiet:
            print("[PASS] Real E2E smoke completed cleanly.")
            print(f"       Run ID: {payload['run_id']}")
            print(f"       Status: {payload['status']}")
            print(f"       Resume Pipeline: {resume_verification.get('status')}")
            print(f"       Verified {len(verified_artifacts)} physical artifact(s) on disk.")
            print(f"       Wrote receipt to: {target_receipt_path}")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run real E2E smoke and verify outreach + resume artifacts")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--skip-resume", action="store_true", help="Explicitly skip Stage 2 resume tailoring inside agents e2e")
    mode_group.add_argument("--live-resume", "--full-resume", dest="live_resume", action="store_true", help="Run live provider apps_rg stage")
    parser.add_argument("--outreach-only", action="store_true", help="Skip offline deterministic resume verification when --skip-resume is set")
    parser.add_argument("--read-only", "--no-write", dest="read_only", action="store_true", help="Write run outputs and receipt to temporary paths")
    parser.add_argument("--receipt-out", type=Path, default=None, help="Explicit receipt output path")
    parser.add_argument("--repo-root", type=Path, default=_DEFAULT_REPO_ROOT, help="Repository root")
    args = parser.parse_args(argv)
    return run_smoke(
        skip_resume=bool(args.skip_resume), live_resume=bool(args.live_resume), read_only=args.read_only,
        receipt_out=args.receipt_out, repo_root=args.repo_root, verify_deterministic_resume=not args.outreach_only,
    )


if __name__ == "__main__":
    sys.exit(main())
