"""Executive-summary X1D judge packet coherence + provider transport parity audits."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apps_rg.runtime.judges import executive_summary_judge_packet as judge_packet_mod
from apps_rg.runtime.judges.executive_summary_judge_packet import (
    GRAPH_ONLY_GRADE_ONLY_RUBRIC,
    build_executive_summary_judge_packet,
)
from apps_rg.runtime.judges.executive_summary_x1d import _make_model_backed_output
from apps_rg.runtime.judges.v3_section_judge import build_section_v3_response_schema
from apps_rg.runtime.sections.section_x2_x1d_contract import X2X1dDriftViolation

@dataclass(frozen=True)
class JudgePacketCoherenceViolation:
    code: str
    detail: str
    path: str = ""


def _summary_judge_check_ids() -> list[str]:
    """The checks the summary judge must answer, read from its Judge v3 response schema."""
    return list(build_section_v3_response_schema("executive_summary")["properties"]["checks"]["properties"])


def audit_active_graph_rubric_x2_supremacy() -> list[JudgePacketCoherenceViolation]:
    """Active GRAPH rubric must enforce blind human hiring-committee separation (no X2 anchoring or inflation)."""
    rubric = GRAPH_ONLY_GRADE_ONLY_RUBRIC.lower()
    violations: list[JudgePacketCoherenceViolation] = []
    missing = [c for c in _summary_judge_check_ids() if c.lower() not in rubric]
    if missing:
        violations.append(
            JudgePacketCoherenceViolation(
                code="graph_rubric_missing_judge_checks",
                detail=f"GRAPH_ONLY_GRADE_ONLY_RUBRIC does not ask {missing}",
                path=judge_packet_mod.__file__ or "",
            )
        )
    if "deterministic_gate_summary" in rubric:
        violations.append(
            JudgePacketCoherenceViolation(
                code="graph_rubric_leaks_deterministic_gate_summary",
                detail="GRAPH_ONLY_GRADE_ONLY_RUBRIC must stay blind to deterministic_gate_summary",
                path=judge_packet_mod.__file__ or "",
            )
        )
    if "4.5 and 4.9" in rubric:
        violations.append(
            JudgePacketCoherenceViolation(
                code="graph_rubric_contains_score_inflation_anchor",
                detail="GRAPH_ONLY_GRADE_ONLY_RUBRIC must not contain 4.5-4.9 score inflation anchor",
                path=judge_packet_mod.__file__ or "",
            )
        )
    return violations


def audit_identical_judge_json_same_pass_all_providers() -> list[JudgePacketCoherenceViolation]:
    """Same parsed judge JSON must yield same MODEL_BACKED pass/fail for every provider key."""
    from apps_rg.runtime.judges.executive_summary_x1d_dimension_verdicts import (
        EXEC_SUMMARY_RUBRIC_DIMENSION_IDS,
    )

    result = {
        "rationale": "Clear executive hook, sharp scale proof, and authentic boardroom voice.",
        "score_scale": "0_to_5",
        "score": 4.8,
        "threshold": 4.7,
        "pass": True,
        "decisive_failure": False,
        "findings": [],
        "cited_sentence_indexes": [],
        "remediation_suggestions": [],
        "dimension_verdicts": {
            dim: {"pass": True, "severity": "none", "codes": []}
            for dim in EXEC_SUMMARY_RUBRIC_DIMENSION_IDS
        },
    }
    gate_summary = {"x2_exec_summary_sentence_band": {"pass": True, "detail": "ok"}}
    statuses: dict[str, str] = {}
    for key in ("slot1_judge", "openai_chatgpt"):
        out = _make_model_backed_output(
            key,
            "hash-parity",
            "test-model",
            dict(result),
            deterministic_gate_summary=gate_summary,
            section_id="executive_summary",
        )
        statuses[key] = out.provider_status
    unique = set(statuses.values())
    if len(unique) == 1 and "MODEL_BACKED_PASS" in unique:
        return []
    return [
        JudgePacketCoherenceViolation(
            code="provider_pass_math_divergence",
            detail=f"identical judge JSON produced provider_status map: {statuses!r}",
            path="apps_rg/runtime/judges/executive_summary_x1d.py",
        )
    ]


def load_frozen_post_x2_packet(repo_root: Path) -> dict[str, Any] | None:
    """Load Brown & Brown 001344 post-X2 packet when present (optional live fixture)."""
    path = (
        repo_root
        / "artifacts"
        / "apps_rg"
        / "runtime_proofs"
        / "executive_summary"
        / "real"
        / "exec_summary_20260524_001344"
        / "executive_summary_judge_packet_post_x2.json"
    )
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def build_brown_brown_six_sentence_packet() -> dict[str, Any]:
    """Synthetic packet (compat name) matching the 4-to-5 sentence / 520-980 char visual band."""
    resume = (
        "Technology strategy executive who turns complex AI architectures into production platforms for regulated businesses. "
        "Scaled an ML engineering organization from 8 to 28 specialists while generating $22M in IP-led revenue and lifting gross margins by 20%. "
        "Basel III and CCAR data lineage cut regulatory reporting errors by 40% across core risk and finance workflows. "
        "Pairs actuarial quantitative depth with hands-on platform execution to scale enterprise AI adoption across decentralized units."
    )
    allowed = {
        "fact_platform_001",
        "fact_revenue_001",
        "fact_basel_001",
        "fact_actuarial_001",
        "fact_certs_001",
    }
    ledger = [
        {
            "claim_text": f"claim {i}",
            "source_fact_ids": [f"fact_{name}"],
        }
        for i, name in enumerate(
            ["platform_001", "revenue_001", "basel_001", "actuarial_001"]
        )
    ]
    return build_executive_summary_judge_packet(
        resume_display_text=resume,
        claim_ledger=ledger,
        allowed_fact_packet=[{"fact_id": fid, "claim_text": fid} for fid in sorted(allowed)],
        allowed_fact_ids=allowed,
        target_title="SVP IT Strategy & Innovation",
        target_company="Brown & Brown",
        jd_text="Enterprise architecture, innovation, IT roadmap.",
        briefing_text="Targeting context only.",
        parsed_output={"resume_display_text": resume},
    )


def audit_executive_summary_x1d_judge_coherence(
    packet: dict[str, Any] | None = None,
) -> list[X2X1dDriftViolation]:
    """Convert coherence violations to X2X1dDriftViolation for CI drift gate."""
    from apps_rg.runtime.judges.executive_summary_judge_packet import render_judge_prompt_from_packet
    from apps_rg.runtime.judges.x1d_judge_transport_contract import audit_x1d_judge_transport_parity

    pkt = packet or build_brown_brown_six_sentence_packet()
    rendered = render_judge_prompt_from_packet(pkt)
    raw: list[JudgePacketCoherenceViolation] = []
    raw.extend(audit_active_graph_rubric_x2_supremacy())
    raw.extend(audit_identical_judge_json_same_pass_all_providers())
    transport_violations = audit_x1d_judge_transport_parity(pkt, prompt=rendered)
    merged = list(raw) + [
        JudgePacketCoherenceViolation(v.code, v.detail, v.path) for v in transport_violations
    ]
    return [
        X2X1dDriftViolation(
            "executive_summary",
            v.code,
            v.detail,
            v.path or judge_packet_mod.__file__ or "",
        )
        for v in merged
    ]


def assert_executive_summary_x1d_judge_coherence(packet: dict[str, Any] | None = None) -> None:
    violations = audit_executive_summary_x1d_judge_coherence(packet)
    if violations:
        lines = "\n".join(f"  [{v.kind}] {v.detail}" for v in violations)
        raise AssertionError(f"executive_summary X1D judge coherence violations:\n{lines}")


__all__ = [
    "JudgePacketCoherenceViolation",
    "audit_active_graph_rubric_x2_supremacy",
    "audit_executive_summary_x1d_judge_coherence",
    "audit_identical_judge_json_same_pass_all_providers",
    "assert_executive_summary_x1d_judge_coherence",
    "build_brown_brown_six_sentence_packet",
    "load_frozen_post_x2_packet",
]
