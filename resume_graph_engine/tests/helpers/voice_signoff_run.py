"""A small, invented saved run whose final review failed on writing voice only.

Every name, employer and contact detail is made up. The files hold what the sign-off reads: the
assembled resume with true hashes, both judges' verdicts with their saved answers, and the records that
each section and each whole-resume check passed.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from apps_rg.runtime.assembly.final_resume_x2 import canonical_json_sorted, sha256_utf8
from apps_rg.runtime.authority_reconciliation import canonical_digest
from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES
from apps_rg.runtime.judges.v3_section_judge import evaluate_v3_judge_response_to_dict
from apps_rg.runtime.operator_voice_signoff import rules

FLAGGED = "Built a synergistic review desk that leveraged holistic paradigms for claims teams."
OTHER_LINE = "Cut the monthly close from nine days to four for the finance team."
RUN_NAME = "full_resume_0123456789ab"
CHECKS = (rules.VOICE_CHECK, "end_to_end_factual_consistency", "unified_mandate_arc", "zero_cross_section_metric_echo")
_REVIEWED = datetime.now(timezone.utc) - timedelta(hours=2)


def write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def edit(path: Path, **changes: Any) -> None:
    write(path, {**json.loads(path.read_text(encoding="utf-8")), **changes})


def _snapshots() -> dict[str, dict[str, Any]]:
    bullets = {"slalom": [FLAGGED, OTHER_LINE], "unify": ["Ran the platform team."], "ibm": ["Led the audit tool."], "insurtech": ["Shipped the quote engine."]}
    out: dict[str, dict[str, Any]] = {
        "headline": {"headline_line": "Operations and Platform Leader"},
        "executive_summary": {"resume_display_text": "Leads small teams that ship working tools."},
        "competencies": {"competencies": [{"category_label": "Platforms", "terms": [{"text": "Claims tooling"}]}]},
    }
    for role, lines in bullets.items():
        out[f"{role}_bullets"] = {
            "bullets": [{"bullet_id": f"{role}_{i}", "bullet_text": line} for i, line in enumerate(lines)],
            "claim_ledger": [{"claim_text": line} for line in lines],
        }
        opener = f"Opening sentence for job {role}."
        out[f"{role}_narrative"] = {"narrative_sentence": opener, "claim_ledger": [{"claim_text": opener}]}
    return out


def final_resume(swap: dict[str, str] | None = None) -> dict[str, Any]:
    text = json.dumps(_snapshots())
    for old, new in (swap or {}).items():
        text = text.replace(json.dumps(old)[1:-1], json.dumps(new)[1:-1])
    snapshots = json.loads(text)
    order = ("headline", "executive_summary", "competencies", *(f"{r}_{k}" for r in ("slalom", "unify", "ibm", "insurtech") for k in ("narrative", "bullets")))
    sections = [
        {"assemble_order": i, "section_id": lane, "section_kind": "generated_lane", "l2_output_snapshot": snapshots[lane],
         "section_digest": sha256_utf8(json.dumps(snapshots[lane], ensure_ascii=False, indent=2) + "\n")}
        for i, lane in enumerate(order)
    ]
    locked = {
        "early_career": {"role_narrative": "Early roles in accounting.", "bullets": [{"text": "Kept the ledgers."}]},
        "education": [{"degree": "Bachelor of Arts in History", "institution": "Example College"}],
        "certifications": [{"name": "Example Certificate", "year": "2020"}],
    }
    sections += [
        {"assemble_order": 11 + i, "section_id": key, "section_kind": "locked_copy_inline", "copied_text_exact": json.dumps(value)}
        for i, (key, value) in enumerate(locked.items())
    ]
    years = [("2026-06", "present"), ("2023-02", "2026-06"), ("2017-04", "2022-10"), ("2014-04", "2017-03"), ("2002-10", "2014-03")]
    facts = {
        "company_names": ["Slalom", "Unify Consulting", "IBM", "InsurTech Cloud Solutions", "Early Career Roles"],
        "titles": ["Director", "Head of Platforms", "Partner", "Founder", "Analyst"],
        "locations": ["Springfield"] * 5,
        "dates": [{"start_date": a, "end_date": b, "is_current": b == "present"} for a, b in years],
    }
    resume = {
        "candidate_identity": {"candidate_name": "Jordan Example", "header_contact": {"email": "jordan@example.com", "phone": "555-0100", "location": "Springfield"}},
        "sections": sections,
        "locked_copy_invariants": {key: {"copied_text_exact": json.dumps(value)} for key, value in facts.items()},
    }
    resume["final_resume_hash"] = rules.recomputed_resume_hash(resume)
    return resume


def answer(resume: dict[str, Any], no: dict[str, str] | None = None) -> dict[str, Any]:
    """A judge's raw answer: NO with the given quote for each check in ``no``, a proved YES for the rest."""
    no = {rules.VOICE_CHECK: FLAGGED[8:]} if no is None else no
    proof = rules.printed_lines(resume)[-1]
    return {
        "cold_read_takeaway": "A steady operations resume.",
        "checks": {
            check: {"verdict": "NO" if check in no else "YES", "reason": "Because the quoted words show it.", "evidence_span": no.get(check, proof)}
            for check in CHECKS
        },
    }


def write_review(assembly: Path, resume: dict[str, Any], answers: dict[str, dict[str, Any]], *, reviewed: datetime = _REVIEWED) -> None:
    """The review files the engine writes, with each verdict worked out by the engine's own scorer."""
    text = rules.flatten_final_resume_to_text(resume)
    rows = []
    for number, (key, raw) in enumerate(answers.items()):
        verdict = evaluate_v3_judge_response_to_dict(raw, section_id=rules.COHERENCE_SECTION, candidate_text=text)
        rows.append({
            "provider_key": key, "judge_id": f"x1d_{key}", "model_name": "example-judge", "model_actual": "example-judge",
            "evaluator_mode": "MODEL_BACKED", "mocked": False, "provider_blocked": False, "provider_available": True,
            "provider_status": "MODEL_BACKED_PASS" if verdict["pass"] else "MODEL_BACKED_FAIL", "pass": verdict["pass"],
            "normalized_score": verdict["score"], "normalized_threshold": verdict["threshold"],
            "dimension_verdicts": verdict["dimension_verdicts"], "dimension_verdicts_inferred": False,
            "unsupported_claims": verdict["unsupported_claims"], "conversation_id": f"thread-{number}",
        })  # fmt: skip
        write(
            assembly / "coherence_judge_providers" / f"{key}_provider_response_raw_{number}.json",
            {"provider_key": key, "thread_id": f"thread-{number}", "structured_output": raw},
        )
    passed = all(row["pass"] for row in rows)
    review = {
        "emitted_at_utc": reviewed.isoformat(), "final_resume_hash": resume["final_resume_hash"], "judge_roster": list(answers),
        "judge_verdicts": rows, "pass_threshold": 0.85, "quorum_required": 2, "full_resume_coherence_pass": passed,
        "blockers": [f"judge_fail:{row['judge_id']}" for row in rows if not row["pass"]],
        "target_company": "Example Company", "target_role": "Head of Operations",
    }  # fmt: skip
    write(assembly / "final_resume.json", resume)
    write(assembly / "full_resume_llm_coherence_review.json", review)
    write(assembly / "x1d_full_resume_judge_outputs.json", {"final_resume_hash": resume["final_resume_hash"], "judges": rows})
    failed = [] if passed else [rules.REVIEW_GATE]
    write(assembly / "final_resume_x2_gate_outputs.json", {"gates": [{"gate_id": "x2_sections", "pass": True}, {"gate_id": rules.REVIEW_GATE, "pass": passed}], "failed_gate_ids": failed})
    write(assembly / "cross_section_x2_gate_outputs.json", {"all_pass": True, "failed_gate_ids": [], "gates": [{"gate_id": "x2_overlap_engine", "verdict": "PASS"}]})
    write(assembly / "aggregation_preflight.json", {"all_pass": True})
    write(assembly / "final_resume_receipt.json", {"failed_gate_ids": failed, "whole_resume_graph_evidence_release_pass": True})


def _write_section(lane_dir: Path, lane: str, snapshot: dict[str, Any]) -> None:
    producer = "apps_rg.runtime.orchestration.app_single_action_spine"
    allow, proof = {"x3_code": "X3_ALLOW"}, {"schema_version": "apps_rg.spine_proof.v1", "success": True, "exit_code": 0, "blocking_gaps": []}
    mirror = {**allow, "section_x3_authoritative": False, "section_x3_mirror_only": True, "spine_x3_claimed": False}
    for name, value in {
        "l2_output.json": snapshot,
        "l2_handoff_receipt.json": {"schema_version": "apps_rg_l2_handoff_receipt_v2", "section_id": lane, "handoff_status": "PASS", "checks": {"sealed": True}},
        "l2_spine_receipt.json": {"schema_version": "l2_spine_receipt_v2", "section_id": lane, "l2_spine_status": "PASS", "precondition_status": "PASS", "direct_l4_write_allowed": False},
        "x3_disposition_receipt.json": {"producer_component": producer, "artifact_hash": canonical_digest(allow), "payload": allow},
        "x3_disposition.json": {**mirror, "core_exit_authority_ref": "x3_disposition_receipt.json", "final_materialized_acceptance_ok": True},
        "exit_disposition_receipt.json": {**mirror, "canonical_exit_claimed": False},
        "x2_gate_outputs.json": {"gates": [{"gate_id": "x2_example", "pass": True}], "failed_gate_ids": []},
        "final_materialized_acceptance_contract.json": {"pass": True, "x3_authorizes": True, "x2_final_materialized_binding_pass": True, "section_id": lane, "x1d_model_backed_pass_provider_keys": list(rules.REQUIRED_JUDGE_PROVIDER_KEYS)},
        "section_front_spine_receipt.json": {"schema_version": "section_front_spine_receipt_v1", "section_id": lane, "front_spine_status": "PASS", "precondition_status": "PASS", "product_visible": True, "fixture_dev_only": False},
        "exit_spine_receipt.json": {"schema_version": "exit_spine_receipt_v1", "section_id": lane, "exit_spine_status": "PASS", "canonical_exit_authority_ref": "x3_disposition_receipt.json", "section_x3_authoritative": False, "canonical_exit_claimed_on_exit_receipt": False},
        "apps_rg_spine_proof.json": {"producer_component": producer, "artifact_hash": canonical_digest(proof), "payload": proof},
    }.items():  # fmt: skip
        write(lane_dir / name, value)


def build_run(parent: Path, no: dict[str, str] | None = None) -> Path:
    """Write the run under ``parent``; ``no`` maps each check both judges answered NO to its quote."""
    run, resume = parent / RUN_NAME, final_resume()
    write_review(run / rules.ASSEMBLY_REL, resume, {key: answer(resume, no) for key in rules.REQUIRED_JUDGE_PROVIDER_KEYS})
    snapshots = {s["section_id"]: s.get("l2_output_snapshot") for s in resume["sections"]}
    for lane in GENERATED_LANES:
        _write_section(run / "lanes" / lane, lane, snapshots[lane])
    signals = {**{name: [] for name in rules._EMPTY_SIGNALS}, **rules._FIXED_SIGNALS}
    write(run / "apps_rg_whole_run_exit_review_packet.json", {"signals": signals, "signal_source_errors": []})
    return run


def write_decisions(path: Path, run: Path, wording: dict[str, str], **changes: Any) -> Path:
    """The decisions file a user would write for this run."""
    row = {"decided_by": "Jordan Example", "decided_at": (_REVIEWED + timedelta(hours=1)).isoformat(), "how": "typed by hand for this test"}
    resume = json.loads((run / rules.ASSEMBLY_REL / "final_resume.json").read_text(encoding="utf-8"))
    doc = {
        "schema": rules.DECISIONS_SCHEMA, "run_id": run.name, "final_resume_hash": resume["final_resume_hash"], "recorded_by": "Jordan Example",
        "decisions": [{"original_text": old, "approved_text": new, **row} for old, new in wording.items()],
    }  # fmt: skip
    write(path, {**doc, **changes})
    return path
