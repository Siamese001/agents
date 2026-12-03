"""Clean-Slate Judge v3 Binding for `competencies` (`<= 90L`, zero prose wall)."""
from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str
import os
import copy
from pathlib import Path
import sys
from typing import Any

from apps_rg.runtime.judges.executive_summary_x1d import JudgeOutput
from apps_rg.runtime.judges.policy_backed_section_judges import run_policy_section_judges
from apps_rg.runtime.judges.v3_section_judge import (
    build_section_v3_response_schema,
    get_apps_rg_v3_profile,
    render_section_v3_rubric,
)

JUDGE_RUBRIC_VERSION = "competencies_judge_v3"
JUDGE_RUBRIC_REF = "config/governance/judge_rubrics_v3.json#resume_sections:competencies"

COMPETENCIES_RUBRIC_DIMENSION_IDS: tuple[str, ...] = tuple(
    c.id for c in get_apps_rg_v3_profile("competencies").checks
)
COMPETENCIES_JUDGE_RESPONSE_SCHEMA = build_section_v3_response_schema("competencies")
COMPETENCIES_RUBRIC = render_section_v3_rubric("competencies")


def _is_test_environment() -> bool:
    return bool(get_runtime_env_str("PYTEST_CURRENT_TEST") or ("pytest" in sys.modules))


def _competencies_display_text(categories: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for row in categories or []:
        if isinstance(row, dict):
            label = str(
                row.get("resume_display_label")
                or row.get("category_label")
                or row.get("category")
                or row.get("label")
                or ""
            ).strip()
            raw_terms = row.get("terms") or row.get("skills") or []
            terms = ", ".join(
                t_txt
                for t in raw_terms
                if (t_txt := (str(t.get("text") or t.get("term") or "").strip() if isinstance(t, dict) else str(t).strip()))
            )
            lines.append(f"{label}: {terms}".strip(": "))
    return "\n".join(lines)


def _sanitize_categories_for_judge_packet(
    categories: list[dict[str, Any]],
    *,
    allowed_fact_packet: dict[str, Any] | list[dict[str, Any]] | None,
    target_role_profile: str = "",
) -> list[dict[str, Any]]:
    """Strip held internal C03 / unallowed skill IDs and align visible category_label for GRADE_ONLY judges."""
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        _ACTUARIAL_QUANT_DISPLAY_LABEL,
        _NON_PARTNER_APPLIED_AI_DISPLAY_LABEL,
        _PARTNER_TARGET_PROFILES,
        _SEMANTIC_BUNDLE_DISPLAY_LABELS,
        is_actuarial_quant_risk_term,
    )
    from apps_rg.runtime.sections.competency_capability_evidence import (
        is_held_internal_competency_skill_id,
    )

    allowed_ids: set[str] = set()
    if isinstance(allowed_fact_packet, dict):
        for raw in allowed_fact_packet.get("allowed_fact_ids") or []:
            if str(raw or "").strip():
                allowed_ids.add(str(raw).strip())
        for row in allowed_fact_packet.get("facts") or []:
            if isinstance(row, dict) and str(row.get("fact_id") or "").strip():
                allowed_ids.add(str(row["fact_id"]).strip())
    elif isinstance(allowed_fact_packet, list):
        for row in allowed_fact_packet:
            if isinstance(row, dict) and str(row.get("fact_id") or "").strip():
                allowed_ids.add(str(row["fact_id"]).strip())

    def _keep_skill_id(raw_sid: Any) -> bool:
        sid = str(raw_sid or "").strip()
        if not sid or is_held_internal_competency_skill_id(sid):
            return False
        if allowed_ids and sid not in allowed_ids:
            return False
        return True

    eff_profile = str(target_role_profile or "").strip()
    is_non_partner_profile = bool(eff_profile) and eff_profile not in _PARTNER_TARGET_PROFILES
    sanitized: list[dict[str, Any]] = []
    for raw_cat in categories or []:
        if not isinstance(raw_cat, dict):
            continue
        cat = copy.deepcopy(raw_cat)
        bid = str(cat.get("competency_bundle_id") or "").strip()
        terms = [t for t in (cat.get("terms") or []) if isinstance(t, dict)]
        quant_count = sum(1 for t in terms if is_actuarial_quant_risk_term(t))
        if bid == "ccb_partner_applied_ai_architecture" and is_non_partner_profile:
            cat["resume_display_label"] = _NON_PARTNER_APPLIED_AI_DISPLAY_LABEL
        elif terms and (quant_count >= 2 or (quant_count >= 1 and quant_count * 2 >= len(terms))):
            cat["resume_display_label"] = _ACTUARIAL_QUANT_DISPLAY_LABEL
        elif bid in _SEMANTIC_BUNDLE_DISPLAY_LABELS and eff_profile not in _PARTNER_TARGET_PROFILES:
            cat["resume_display_label"] = _SEMANTIC_BUNDLE_DISPLAY_LABELS[bid]
        display_lbl = str(cat.get("resume_display_label") or "").strip()
        cat_lbl = str(cat.get("category_label") or "").strip()
        if display_lbl and display_lbl != cat_lbl:
            if cat_lbl:
                cat.setdefault("taxonomy_category_label", cat_lbl)
            cat["category_label"] = display_lbl
        if display_lbl and "category" in cat:
            cat["category"] = display_lbl
        if isinstance(cat.get("graph_skill_node_ids"), list):
            cat["graph_skill_node_ids"] = [
                str(s).strip() for s in cat["graph_skill_node_ids"] if _keep_skill_id(s)
            ]
        for term in cat.get("terms") or []:
            if not isinstance(term, dict):
                continue
            for sk_key in ("source_skill_ids", "graph_skill_node_ids"):
                if isinstance(term.get(sk_key), list):
                    term[sk_key] = [str(s).strip() for s in term[sk_key] if _keep_skill_id(s)]
        sanitized.append(cat)
    return sanitized


def run_competencies_judges(
    *,
    competency_categories: list[dict[str, Any]] | None = None,
    competencies: list[dict[str, Any]] | None = None,
    candidate_output: dict[str, Any] | None = None,
    claim_ledger: list[dict[str, Any]] | None = None,
    judge_keys: list[str] | None = None,
    mode: str = "blocked_if_unavailable",
    artifact_base: Path | None = None,
    targeting_context: dict[str, Any] | None = None,
    deterministic_gate_summary: dict[str, Any] | None = None,
    allowed_fact_packet: dict[str, Any] | list[dict[str, Any]] | None = None,
    resume_display_text: str = "",
    **_extra: Any,
) -> list[JudgeOutput]:
    cand_in = dict(candidate_output) if isinstance(candidate_output, dict) else {}
    raw_cats = list(
        competency_categories
        or competencies
        or cand_in.get("competency_categories")
        or cand_in.get("competencies")
        or []
    )
    tc_profile = str(
        (targeting_context or {}).get("target_role_profile")
        or _extra.get("target_role_profile")
        or ""
    ).strip()
    cats = _sanitize_categories_for_judge_packet(
        raw_cats,
        allowed_fact_packet=allowed_fact_packet,
        target_role_profile=tc_profile,
    )
    raw_labels = [
        str(c.get("resume_display_label") or c.get("category_label") or "").strip()
        for c in raw_cats
        if isinstance(c, dict)
    ]
    san_labels = [
        str(c.get("resume_display_label") or c.get("category_label") or "").strip()
        for c in cats
        if isinstance(c, dict)
    ]
    prior_display = resume_display_text or str(cand_in.get("resume_display_text") or "")
    if raw_labels != san_labels or (
        cats
        and any(
            str(c.get("resume_display_label") or "").strip()
            and f"{str(c.get('resume_display_label')).strip()}:" not in prior_display
            for c in cats
            if isinstance(c, dict)
        )
    ):
        display = _competencies_display_text(cats)
    else:
        display = prior_display or _competencies_display_text(cats)
    cand = dict(cand_in)
    cand["competency_categories"] = cats
    cand["resume_display_text"] = display
    packet_path = (artifact_base / "competencies_judge_packet.json") if artifact_base else None
    outputs = run_policy_section_judges(
        "competencies",
        candidate_output=cand,
        section_rubric=COMPETENCIES_RUBRIC,
        rubric_ref=JUDGE_RUBRIC_REF,
        claim_ledger=list(claim_ledger or []),
        judge_keys=list(judge_keys or ["gemini_pro", "openai_chatgpt"]),
        allowed_fact_packet=allowed_fact_packet,
        targeting_context=targeting_context,
        deterministic_gate_summary=deterministic_gate_summary,
        resume_display_text=display,
        mode=mode,
        artifact_base=artifact_base,
        judge_packet_path=packet_path,
    )
    for out in outputs:
        out.judge_id = f"x1d_{out.provider_key}_competencies"
        out.rubric_version = JUDGE_RUBRIC_VERSION
    return outputs


__all__ = [
    "COMPETENCIES_JUDGE_RESPONSE_SCHEMA",
    "COMPETENCIES_RUBRIC",
    "COMPETENCIES_RUBRIC_DIMENSION_IDS",
    "JUDGE_RUBRIC_VERSION",
    "_is_test_environment",
    "run_competencies_judges",
]
