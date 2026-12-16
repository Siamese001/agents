"""Domain-general Clean-Slate Judge v3 Runner & Output Model for `apps_rg`."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping

import yaml

from apps_eval.graders.judge.v3_evaluator import (
    JudgeV3SchemaError,
    build_v3_response_schema,
    verify_verbatim_evidence_span,
)
from apps_eval.graders.judge.v3_registry import (
    JudgeProfileV3,
    JudgeRubricRegistryV3,
    UnknownJudgeProfileError,
    render_v3_judge_visible_rubric,
)

JUDGE_RUBRIC_VERSION = "judge_v3_atomic_binary"
DEFAULT_THRESHOLD = 0.80
_X1D_V2_RUBRIC_PATH = Path(__file__).resolve().parents[4] / "config" / "exit_eval_rubrics" / "x1d_v2.yaml"


def _load_blocking_differentiation_check_ids() -> frozenset[str]:
    """Load Wave 5 blocking differentiation check IDs from declarative X1D@v2 rubric config."""
    raw = yaml.safe_load(_X1D_V2_RUBRIC_PATH.read_text(encoding="utf-8")) or {}
    ids = raw.get("blocking_differentiation_check_ids") or ()
    return frozenset(str(cid).strip() for cid in ids if str(cid).strip())


# Operator Q5 / Wave 5: Career-arc and target-mandate differentiation checks are hard blocking vetoes
# loaded declaratively from config/exit_eval_rubrics/x1d_v2.yaml.
BLOCKING_DIFFERENTIATION_CHECK_IDS: frozenset[str] = _load_blocking_differentiation_check_ids()
V3_JUDGE_SYSTEM_PROMPT = (
    "You are an independent blind hiring-committee judge. Answer cold_read_takeaway first, "
    "then answer each atomic check as the rubric directs. "
    "Omitting mandate-critical candidate differentiators (e.g., actuarial/FSA depth on insurance CTO roles, "
    "model risk on banking CAIO roles, or biostatistics on healthcare payer CDAO roles) MUST fail the mandate differentiation check."
)


@dataclass
class JudgeOutput:
    judge_id: str
    provider_name: str
    provider_key: str
    evaluator_mode: str
    provider_status: str
    model_name: str
    provider_available: bool
    provider_blocked: bool
    exact_provider_error: str | None
    raw_response_ref: str | None = None
    original_model: str | None = None
    fallback_model: str | None = None
    rubric_version: str = JUDGE_RUBRIC_VERSION
    input_hash: str = ""
    output_hash: str = ""
    score: float | None = None
    score_scale: str | None = None
    normalized_score: float | None = None
    threshold: float = DEFAULT_THRESHOLD
    normalized_threshold: float | None = None
    pass_: bool = False
    decisive_failure: bool = False
    findings: list[str] = field(default_factory=list)
    cited_sentence_indexes: list[int] = field(default_factory=list)
    remediation_suggestions: list[str] = field(default_factory=list)
    model_requested: str | None = None
    model_actual: str | None = None
    reasoning_effort: str | None = None
    judge_packet_hash: str | None = None
    judge_packet_ref: str | None = None
    candidate_output_ref: str | None = None
    allowed_fact_packet_ref: str | None = None
    rubric_ref: str | None = None
    rationale: str | None = None
    fail_reasons: list[str] = field(default_factory=list)
    unsupported_claims: list[str] = field(default_factory=list)
    quality_flags: list[str] = field(default_factory=list)
    dimension_verdicts: dict[str, Any] | None = None
    dimension_verdicts_inferred: bool = False
    mocked: bool = False
    advisory_only: bool = False
    model_tier: str | None = None
    proof_eligible_judge: bool = False
    fallback_used: bool = False
    section_id: str | None = None
    transport: str = "ide_cli"
    usage: dict[str, Any] | None = None
    conversation_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["pass"] = data.pop("pass_")
        data["model_actual"] = data.get("model_actual") or data.get("model_name")
        data["model_requested"] = data.get("model_requested") or data.get("model_name")
        data["mocked"] = data.get("evaluator_mode") == "MOCKED"
        if data.get("fallback_model"):
            data["fallback_used"] = True
        if self.provider_key == "gemini_pro" and self.reasoning_effort:
            data["thinking_level"] = self.reasoning_effort
        return data


def resolve_apps_rg_v3_profile_id(section_id: str | None) -> str:
    clean = str(section_id or "").strip().lower()
    if not clean:
        raise UnknownJudgeProfileError("apps_rg section_id cannot be empty.")
    if clean in {"headline", "resume_headline"}:
        return "resume_sections:headline"
    if clean in {"executive_summary", "resume_executive_summary"}:
        return "resume_sections:executive_summary"
    if clean in {"competencies", "resume_competencies"}:
        return "resume_sections:competencies"
    if clean in {"employment_bullets", "resume_employment_bullets"} or clean.endswith("_bullets"):
        return "resume_sections:employment_bullets"
    if clean in {"role_narrative", "role_episode", "resume_role_narrative"} or clean.endswith("_narrative"):
        return "resume_sections:role_narrative"
    if clean in {"full_resume_coherence", "whole_resume_coherence", "full_resume", "resume_whole_coherence"}:
        return "resume_whole_coherence:full_resume"
    raise UnknownJudgeProfileError(f"Unknown apps_rg section_id {section_id!r}; fail-closed.")


def get_apps_rg_v3_profile(section_id: str | None) -> JudgeProfileV3:
    return JudgeRubricRegistryV3.load().get_profile(resolve_apps_rg_v3_profile_id(section_id))


def render_section_v3_rubric(section_id: str | None) -> str:
    return render_v3_judge_visible_rubric(get_apps_rg_v3_profile(section_id), quote_every_verdict=True)


def build_section_v3_response_schema(section_id: str | None) -> dict[str, Any]:
    return build_v3_response_schema(get_apps_rg_v3_profile(section_id), quote_every_verdict=True)


# A YES is only credited when the judge says why and quotes the words that earn it.
UNSUPPORTED_YES_CODE = "UNSUPPORTED_YES"
_MIN_REASON_CHARS = 8


def _string_leaves(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [leaf for item in value.values() for leaf in _string_leaves(item)]
    if isinstance(value, (list, tuple)):
        return [leaf for item in value for leaf in _string_leaves(item)]
    return []


def judge_evidence_texts(judge_packet: Mapping[str, Any]) -> tuple[str, str]:
    """Return (candidate_text, source_text) a judge may quote from, built from the packet it saw.

    The candidate is every string in ``candidate_output``; the source is every string in the
    fact packet and targeting context. Quotes are checked against these, never the rubric.
    """
    candidate = "\n".join(_string_leaves(judge_packet.get("candidate_output")))
    source = "\n".join(
        _string_leaves([judge_packet.get(k) for k in ("allowed_fact_packet", "targeting_context")])
    )
    return candidate, source


def _yes_is_supported(span: str, reason: str, *, candidate_text: str | None) -> bool:
    """A YES needs a stated reason and a quote copied from the draft itself.

    When the draft text is unknown the quote can only be checked for presence.
    """
    if len(reason) < _MIN_REASON_CHARS:
        return False
    if candidate_text is None:
        return len(span) >= 3 and not span.upper().startswith("OMISSION:")
    return verify_verbatim_evidence_span(
        span, candidate_text=candidate_text, min_chars=3, allow_omission_prefix=False
    )


def evaluate_v3_judge_response_to_dict(
    raw_parsed: Mapping[str, Any],
    *,
    section_id: str | None,
    candidate_text: str | None = None,
    source_text: str = "",
) -> dict[str, Any]:
    profile = get_apps_rg_v3_profile(section_id)
    if "checks" not in raw_parsed and "score_scale" in raw_parsed:
        return dict(raw_parsed)
    takeaway = str(raw_parsed.get("cold_read_takeaway") or "").strip()
    if len(takeaway) < 5:
        raise JudgeV3SchemaError("Judge v3 response requires non-empty 'cold_read_takeaway' first.")
    raw_checks = raw_parsed.get("checks")
    if not isinstance(raw_checks, Mapping):
        raise JudgeV3SchemaError("Judge v3 response missing 'checks' mapping.")

    dim_verdicts: dict[str, dict[str, Any]] = {}
    findings: list[str] = []
    unsupported_yes_reasons: list[str] = []
    passed_weight = 0.0
    critical_veto = False
    for spec in profile.checks:
        entry = raw_checks.get(spec.id)
        if not isinstance(entry, Mapping):
            raise JudgeV3SchemaError(f"Missing atomic check '{spec.id}' in Judge v3 response.")
        verdict = str(entry.get("verdict") or "").strip().upper()
        if verdict not in {"YES", "NO"}:
            raise JudgeV3SchemaError(f"Check '{spec.id}' verdict must be 'YES' or 'NO', got {verdict!r}.")
        span = str(entry.get("evidence_span") or "").strip()
        reason = str(entry.get("reason") or "").strip()
        effective_critical = bool(spec.critical or spec.id in BLOCKING_DIFFERENTIATION_CHECK_IDS)
        if verdict == "YES" and not _yes_is_supported(span, reason, candidate_text=candidate_text):
            dim_verdicts[spec.id] = {
                "pass": False,
                "critical": effective_critical,
                "severity": "major" if effective_critical else "minor",
                "codes": [spec.failure_tag, UNSUPPORTED_YES_CODE],
                "unsupported_yes": True,
            }
            # Not a finding: findings carry spans quoted from the draft, which rewrite turns echo
            # back to the writer. This one says the judge gave no proof, not that the draft failed.
            unsupported_yes_reasons.append(
                f"{spec.id}: {UNSUPPORTED_YES_CODE} (a YES with no reason or no exact quote from the draft counts as NO)"
            )
            if effective_critical:
                critical_veto = True
            continue
        if verdict == "NO":
            if len(span) < 3:
                raise JudgeV3SchemaError(f"Check '{spec.id}' answered NO without a verbatim evidence_span.")
            if candidate_text is not None and not verify_verbatim_evidence_span(
                span,
                candidate_text=candidate_text,
                source_text=source_text,
                min_chars=3,
            ):
                raise JudgeV3SchemaError(
                    f"Check '{spec.id}' failure evidence_span {span!r} not found verbatim in candidate text."
                )
            dim_verdicts[spec.id] = {
                "pass": False,
                "critical": effective_critical,
                "severity": "major" if effective_critical else "minor",
                "codes": [spec.failure_tag],
            }
            findings.append(f"{spec.id} [{spec.failure_tag}]: {span}")
            if effective_critical:
                critical_veto = True
        else:
            passed_weight += spec.weight
            dim_verdicts[spec.id] = {"pass": True, "critical": effective_critical, "severity": "none", "codes": []}

    unit_score = round(min(1.0, max(0.0, passed_weight)), 4)
    passed = (not critical_veto) and (unit_score >= profile.pass_threshold)
    unsupported = [
        str(raw_checks[c.id].get("evidence_span") or "")
        for c in profile.checks
        if c.failure_tag == "HALLUCINATED_FACT" and str(raw_checks[c.id].get("verdict") or "").upper() == "NO"
    ]
    unsupported_yes = sorted(cid for cid, dv in dim_verdicts.items() if dv.get("unsupported_yes"))
    return {
        "unsupported_yes_check_ids": unsupported_yes,
        "rationale": takeaway,
        "cold_read_takeaway": takeaway,
        "score_scale": "0_to_1",
        "score": unit_score,
        "normalized_unit_score": unit_score,
        "threshold": profile.pass_threshold,
        "pass": passed,
        "decisive_failure": critical_veto or (not passed),
        "findings": findings,
        "cited_sentence_indexes": [1] if findings else [],
        "remediation_suggestions": [],
        "fail_reasons": [*findings, *unsupported_yes_reasons],
        "unsupported_claims": unsupported,
        "quality_flags": [
            *list(raw_parsed.get("failure_tags") or []),
            *([UNSUPPORTED_YES_CODE] if unsupported_yes_reasons else []),
        ],
        "dimension_verdicts": dim_verdicts,
        "dimension_verdicts_inferred": False,
        "checks": json.loads(json.dumps(dict(raw_checks))),
    }
