"""Disjoint Multi-Judge Jury Aggregator (2025-2026 Zero-Egress Consensus Panel, DIE Parity).

Implements 2025-2026 Anthropic multi-judge consensus ("Demystifying Evals for AI
Agents") and OpenAI HealthBench (2025) meta-evaluation alignment across disjoint jury
members with zero commercial API egress (`$0.00`).

Members are keyless OpenAI CLI judges (jury family ``openai``); a member of a retired agy/Gemini family, or one
stamped with a retired Antigravity runner kind, fails provenance and is refused, never counted (nor is a retired
author family accepted). No member may share the author's vendor family. Every family needs a second, distinct
family to make a jury, except the families the core-governance router lists in
``SAME_FAMILY_SECOND_OPINION_FAMILIES`` (``openai`` from plugin 1.4.2, operator decision 12/20/2026): two ``openai`` verdicts count as two opinions only when they name their
approved model ids and come from two separate calls (distinct call or attempt ids, distinct raw responses)
on one sealed blind packet, and neither call saw the other (the plugin's
``same_family_second_opinion_defects``, which needs the sealed bundle). A router without that list (plugin
1.4.1) allows no same-family pair, so the pair fails closed.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import inspect
import json
from statistics import median
from typing import Any, Callable, Mapping, Sequence

from apps_eval.graders.judge._core_governance_bridge import (
    get_judge_blind_protocol_v3,
    get_judge_disjoint_jury_v3,
    get_judge_ide_router_v3,
)
from apps_eval.graders.judge.blind_protocol import infer_provider_family
from apps_eval.graders.judge.external_rubric_store import compute_payload_sha256
from apps_eval.graders.judge.frontier_calibration_stats import compute_krippendorffs_alpha
from apps_eval.graders.judge.ide_judge_drift_evaluator import (
    normalize_ide_judge_score,
    verify_ide_judge_receipt_provenance,
)
from apps_eval.graders.judge.blind_protocol import (
    OPENAI_CLI_EVALUATOR_KIND,
    plugin_openai_cli_evaluator_kind,
    retired_judge_family,
    same_family_second_opinion_families,
)
from infrastructure.sdks_mcps.drafting_model_ssot import (
    UnapprovedJudgeModelError,
    approved_openai_cli_verdict_model,
    model_family,
)

_jury_v3 = get_judge_disjoint_jury_v3()
_ide_rtr = get_judge_ide_router_v3()

#: ``evaluator_kind`` of a pooled jury verdict: core-governance's execution-attested jury kind (1.4.1 and 1.4.2).
JURY_EVALUATOR_KIND = "disjoint_multi_judge_jury"

# Verdict fields the plugin's same-family check reads (call ids, blind-prompt hashes, cold read).
_SECOND_OPINION_PASSTHROUGH_KEYS: tuple[str, ...] = (
    "call_id",
    "attempt_id",
    "pass1_conversation_id",
    "pass2_conversation_id",
    "ledger_entry_sha256",
    "cold_read_takeaway",
    "reasoning_effort",
    "question_order",
)


def _plugin_takes_sealed_bundle() -> bool:
    """The 1.4.2 jury takes the sealed bundle; a 1.4.1 jury does not (and admits no same-family pair)."""
    return "sealed_bundle" in inspect.signature(_jury_v3.aggregate_disjoint_v3_jury).parameters


def _jury_family(case_id: str, family: str, verdict_obj: Mapping[str, Any]) -> str:
    """The jury family of a member: ``openai`` for an OpenAI CLI member.

    An OpenAI CLI member must name its approved model id (an effort suffix such as ``-high`` is allowed) and,
    when it states a kind, carry the OpenAI CLI ``evaluator_kind``; no other family's member may carry that kind.
    """
    kind = str(verdict_obj.get("evaluator_kind") or "").strip().lower()
    if model_family(family) != "openai":
        if kind == OPENAI_CLI_EVALUATOR_KIND:
            raise ValueError(f"Jury member for '{case_id}' in family {family!r} carries the OpenAI CLI evaluator kind.")
        return family
    model_id = str(verdict_obj.get("requested_model_id") or verdict_obj.get("judge_model_id") or "").strip()
    try:
        approved_openai_cli_verdict_model(model_id)
    except UnapprovedJudgeModelError as exc:
        raise ValueError(
            f"Jury member for '{case_id}' in the openai family must name its approved model id "
            f"(requested_model_id), got {model_id!r}: {exc}"
        ) from exc
    if kind and kind != OPENAI_CLI_EVALUATOR_KIND:
        raise ValueError(
            f"Jury member for '{case_id}' in the openai family must carry evaluator_kind "
            f"{OPENAI_CLI_EVALUATOR_KIND!r}, got {kind!r}."
        )
    return "openai"


def _same_family_pair_defects(
    first: Mapping[str, Any],
    second: Mapping[str, Any],
    *,
    family: str,
    author_fam: str,
    sealed_bundle: Mapping[str, Any] | None,
) -> list[str]:
    """Why two same-family verdicts are not two opinions (empty when they are), using the plugin's own check."""
    allowed = getattr(_ide_rtr, "same_family_second_opinion_allowed", None)
    if family not in same_family_second_opinion_families() or allowed is None:
        return ["SECOND_OPINION_FAMILY_NOT_ALLOWED"]
    if not allowed(family, author_fam or None):
        return ["SECOND_OPINION_AUTHOR_NOT_ORTHOGONAL"]
    if sealed_bundle is None:
        return ["SECOND_OPINION_BLIND_PACKET_REQUIRED"]
    check = getattr(get_judge_blind_protocol_v3(), "same_family_second_opinion_defects", None)
    if check is None:
        return ["SECOND_OPINION_CHECK_UNAVAILABLE"]
    defects, _record = check(dict(first), dict(second), sealed_bundle=sealed_bundle)
    return list(defects)


@dataclass(frozen=True)
class JuryAggregatedVerdict:
    """Provenance-sealed verdict pooled across >= 2 independent judge opinions."""

    case_id: str
    artifact_sha256: str
    member_families: tuple[str, ...]
    member_count: int
    verdict: str
    overall_score: float
    inter_judge_alpha: float
    jury_split_detected: bool
    evaluator_kind: str
    judge_model_family: str
    bundle_digest: str
    normalized_unit_score: float = 0.0
    pass_threshold: float = 0.80
    critical_veto_triggered: bool = False
    passed: bool = False
    external_http_call_count: int = 0
    # core-governance's record of a same-family second opinion (kind ``same_family_openai_call``); None otherwise.
    second_opinion: Mapping[str, Any] | None = field(default=None, hash=False, compare=False)

    def to_verdict_dict(self) -> dict[str, Any]:
        """Serialize as a drift-evaluator-compatible IDE judge verdict receipt."""
        out = asdict(self)
        out["member_families"] = list(self.member_families)
        if self.second_opinion is None:
            out.pop("second_opinion", None)
        else:
            out["second_opinion"] = dict(self.second_opinion)
        return out


def _validate_jury_member(
    case_id: str,
    verdict_obj: Mapping[str, Any],
    expected_sha: str | None,
    author_fam: str,
) -> tuple[str, float, str, str, bool]:
    defects = verify_ide_judge_receipt_provenance(verdict_obj)
    if defects:
        raise ValueError(f"Jury member for '{case_id}' failed provenance verification: {defects}")
    art_sha = str(verdict_obj.get("artifact_sha256") or "").strip().lower()
    if len(art_sha) != 64:
        raise ValueError(f"Jury member for '{case_id}' missing valid 64-char artifact_sha256.")
    if expected_sha and art_sha != expected_sha.strip().lower():
        raise ValueError(f"Jury member artifact_sha256 mismatch for '{case_id}'.")
    unit_score_raw, verdict_norm, family = normalize_ide_judge_score(verdict_obj)
    unit_score, verdict_checked, crit_veto = _jury_v3.extract_verified_v3_unit_score(
        {
            "normalized_unit_score": unit_score_raw,
            "verdict": verdict_norm,
            "score_scale": "0_to_1",
            "critical_veto_triggered": bool(verdict_obj.get("critical_veto_triggered", False)),
            "llm_judge_executed": verdict_obj.get("llm_judge_executed", True),
        }
    )
    member_author = infer_provider_family(str(verdict_obj.get("author_model_family") or ""))
    eff_author = author_fam or (member_author if member_author != "unknown" else "")
    # An OpenAI CLI member may be labelled by family or model id; its vendor family must still differ from the author's.
    if eff_author and (family == eff_author or model_family(family) == eff_author):
        raise ValueError(
            f"Disjoint jury rejected self-grading member family '{family}' == author '{eff_author}' for '{case_id}'."
        )
    return family, unit_score, verdict_checked, art_sha, crit_veto


def _resolve_jury_majority(
    verdicts: Sequence[str],
    member_verdicts: Sequence[Mapping[str, Any]],
    tie_breaker_fn: Callable[[Sequence[Mapping[str, Any]]], str] | None,
) -> tuple[str, bool]:
    pass_votes = sum(1 for v in verdicts if v == "PASS")
    fail_votes = sum(1 for v in verdicts if v == "FAIL")
    split = pass_votes > 0 and fail_votes > 0
    if pass_votes > fail_votes:
        return "PASS", split
    if fail_votes > pass_votes:
        return "FAIL", split
    if tie_breaker_fn is not None:
        tb = str(tie_breaker_fn(member_verdicts)).strip().upper()
        return (tb if tb in {"PASS", "FAIL"} else "FAIL"), split
    return "FAIL", split


def aggregate_disjoint_ide_jury_verdicts(
    case_id: str,
    member_verdicts: Sequence[Mapping[str, Any]],
    *,
    expected_artifact_sha256: str | None = None,
    expected_bundle_digest: str | None = None,
    expected_rubric_sha256: str | None = None,
    author_model_family: str | None = None,
    pass_threshold: float = 0.80,
    tie_breaker_fn: Callable[[Sequence[Mapping[str, Any]]], str] | None = None,
    sealed_bundle: Mapping[str, Any] | None = None,
) -> JuryAggregatedVerdict:
    """Delegate disjoint IDE jury consensus to centralized `core-governance` with critical-veto and threshold locks.

    ``sealed_bundle`` is the sealed blind packet every member judged; it is passed to the plugin, which needs it
    to accept two separate ``openai`` calls as two opinions (and the same pair is checked here first).
    """
    if len(member_verdicts) < 2:
        raise ValueError("Disjoint multi-judge jury requires at least 2 member verdicts.")
    author_fam = infer_provider_family(author_model_family) if author_model_family else ""
    if author_fam == "unknown":
        author_fam = ""

    families: list[str] = []
    unit_scores: list[float] = []
    verdicts: list[str] = []
    shas: set[str] = set()
    any_crit_veto = False
    bundle_digests: set[str] = set()
    # Central core-governance approves the judge families (``openai`` from 1.4.2); it retired local (offline)
    # jurors. Its agy IDE families are retired here and never route a jury to the plugin.
    canonical_ide_set = {
        str(f) for f in (getattr(_ide_rtr, "APPROVED_JUDGE_FAMILIES", ()) or ()) if not retired_judge_family(f)
    }
    same_family_pairs: list[str] = []

    for mv in member_verdicts:
        fam, u_score, verd, sha, crit = _validate_jury_member(case_id, mv, expected_artifact_sha256, author_fam)
        fam = _jury_family(case_id, fam, mv)
        if fam in families:
            first = member_verdicts[families.index(fam)]
            if families.count(fam) >= 2:
                raise ValueError(
                    f"Disjoint jury accepts at most two separate '{fam}' calls as two opinions for '{case_id}'."
                )
            defects = _same_family_pair_defects(first, mv, family=fam, author_fam=author_fam, sealed_bundle=sealed_bundle)
            if defects:
                raise ValueError(
                    f"Disjoint jury rejected duplicate model family '{fam}' for '{case_id}'; members must come from "
                    f"distinct families unless they are two separate blind '{fam}' calls ({defects})."
                )
            same_family_pairs.append(fam)
        families.append(fam)
        unit_scores.append(u_score)
        verdicts.append(verd)
        shas.add(sha)
        if crit:
            any_crit_veto = True
        bd = str(mv.get("bundle_digest") or "").strip()
        if len(bd) == 64:
            bundle_digests.add(bd)

    if len(shas) != 1:
        raise ValueError(f"Jury members for '{case_id}' disagree on artifact_sha256.")
    canonical_sha = next(iter(shas))

    shared_bd = expected_bundle_digest or (next(iter(bundle_digests)) if len(bundle_digests) == 1 else "")
    if same_family_pairs and tie_breaker_fn is not None:
        raise ValueError(f"Jury for '{case_id}' with a same-family second opinion must aggregate in core-governance.")
    if (
        tie_breaker_fn is None
        and len(shared_bd) == 64
        and all(f in canonical_ide_set for f in families)
        and (not author_fam or author_fam in canonical_ide_set or bool(same_family_pairs))
    ):
        central_members = [
            {
                "evaluator_kind": str(mv.get("evaluator_kind") or plugin_openai_cli_evaluator_kind()),
                "requested_model_id": str(mv.get("requested_model_id") or mv.get("judge_model_id") or ""),
                "raw_response_sha256": str(mv.get("raw_response_sha256") or ""),
                "runner_invocation_record": mv.get("runner_invocation_record"),
                "judge_model_family": fam,
                "bundle_digest": shared_bd,
                "artifact_sha256": canonical_sha,
                "rubric_sha256": str(expected_rubric_sha256 or mv.get("rubric_sha256") or ""),
                "score_scale": "0_to_1",
                "normalized_unit_score": u_sc,
                "verdict": v_str,
                "critical_veto_triggered": bool(mv.get("critical_veto_triggered", False)),
                "external_http_call_count": int(mv.get("external_http_call_count", 0)),
                **{k: mv[k] for k in _SECOND_OPINION_PASSTHROUGH_KEYS if k in mv},
            }
            for mv, fam, u_sc, v_str in zip(member_verdicts, families, unit_scores, verdicts)
        ]
        central_res = _jury_v3.aggregate_disjoint_v3_jury(
            case_id=case_id,
            expected_bundle_digest=shared_bd,
            expected_artifact_sha256=canonical_sha,
            expected_rubric_sha256=expected_rubric_sha256,
            member_verdicts=central_members,
            author_model_family=author_fam or None,
            pass_threshold=pass_threshold,
            min_disjoint_families=2,
            **({"sealed_bundle": sealed_bundle} if sealed_bundle is not None and _plugin_takes_sealed_bundle() else {}),
        )
        return JuryAggregatedVerdict(
            case_id=case_id,
            artifact_sha256=canonical_sha,
            member_families=central_res.member_families,
            member_count=central_res.member_count,
            verdict=central_res.verdict,
            overall_score=central_res.normalized_unit_score,
            normalized_unit_score=central_res.normalized_unit_score,
            pass_threshold=central_res.pass_threshold,
            critical_veto_triggered=central_res.critical_veto_triggered,
            passed=central_res.passed,
            inter_judge_alpha=central_res.inter_judge_alpha,
            jury_split_detected=central_res.jury_split_detected,
            evaluator_kind=JURY_EVALUATOR_KIND,
            judge_model_family="disjoint_jury",
            bundle_digest=central_res.bundle_digest,
            external_http_call_count=0,
            second_opinion=getattr(central_res, "second_opinion", None),
        )

    majority_verdict, split_detected = _resolve_jury_majority(verdicts, member_verdicts, tie_breaker_fn)
    if max(unit_scores) - min(unit_scores) > 0.15:
        split_detected = True
    pooled_unit = round(float(median(unit_scores)), 4)
    passed = (not any_crit_veto) and (majority_verdict == "PASS") and (pooled_unit >= pass_threshold - 1e-9)
    pooled_verdict = "PASS" if passed else "FAIL"
    alpha = compute_krippendorffs_alpha([[v] for v in verdicts], level="nominal")
    digest_payload = {
        "case_id": case_id,
        "artifact_sha256": canonical_sha,
        "member_families": sorted(families),
        "verdict": pooled_verdict,
        "normalized_unit_score": pooled_unit,
    }
    bundle_digest = expected_bundle_digest or compute_payload_sha256(
        json.dumps(digest_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    )
    return JuryAggregatedVerdict(
        case_id=case_id,
        artifact_sha256=canonical_sha,
        member_families=tuple(families),
        member_count=len(families),
        verdict=pooled_verdict,
        overall_score=pooled_unit,
        normalized_unit_score=pooled_unit,
        pass_threshold=pass_threshold,
        critical_veto_triggered=any_crit_veto,
        passed=passed,
        inter_judge_alpha=alpha,
        jury_split_detected=split_detected,
        evaluator_kind=JURY_EVALUATOR_KIND,
        judge_model_family="disjoint_jury",
        bundle_digest=bundle_digest,
        external_http_call_count=0,
    )


__all__ = [
    "JuryAggregatedVerdict",
    "aggregate_disjoint_ide_jury_verdicts",
]
