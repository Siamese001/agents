"""Fail-closed content-hash-bound blind LLM judge protocol with zero deterministic priming.

Enforces:
1. Zero deterministic priming (anti-anchoring): strips deterministic gate summaries/metrics
   before building the blind judge bundle and fails closed if any forbidden priming key leaks.
2. Strict cross-family orthogonality resolved from config/provider_profiles.yaml and the shared Codex
   judge pairing (zero self-grading: a Codex-authored artifact has no orthogonal Codex judge).
3. Rejection of NON_LLM_EVALUATOR_KINDS and SYNTHETIC_MODEL_TOKENS on LLM judge receipts.
4. Exact SHA-256 content-hash binding against live disk artifacts.
5. Borderline score escalation detection (8.5 <= overall < 9.4 or dimension near floor).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from apps_eval.contracts.digests import canonical_sha256, sha256_file
from apps_eval.contracts.schemas import utc_now_iso
from apps_eval.graders.judge._core_governance_bridge import (
    get_judge_blind_protocol_v3,
    get_judge_ide_router_v3,
)
from infrastructure.sdks_mcps.codex_judge_pairing import load_codex_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import OPENAI_CLI_EVALUATOR_KIND as _SSOT_OPENAI_CLI_KIND
from infrastructure.sdks_mcps.drafting_model_ssot import model_family

_ide_rtr = get_judge_ide_router_v3()
_blind_v3 = get_judge_blind_protocol_v3()


def _resolve_openai_cli_evaluator_kind() -> str:
    """The OpenAI CLI verdict kind: core-governance's export when it has one, else the repo SSOT copy.

    A plugin export that differs from the repo copy fails closed here, since every verdict this repo stamps
    would then be refused by the plugin.
    """
    exported = getattr(_blind_v3, "OPENAI_CLI_EVALUATOR_KIND", None) or getattr(_ide_rtr, "OPENAI_CLI_EVALUATOR_KIND", None)
    if exported is None:
        return _SSOT_OPENAI_CLI_KIND
    if str(exported) != _SSOT_OPENAI_CLI_KIND:
        raise RuntimeError(
            f"core-governance OPENAI_CLI_EVALUATOR_KIND={exported!r} differs from the repo's "
            f"{_SSOT_OPENAI_CLI_KIND!r} (infrastructure/sdks_mcps/drafting_model_ssot.py); align them."
        )
    return str(exported)


#: ``evaluator_kind`` every OpenAI CLI judge verdict carries (decision-intelligence-engine's kind). Producers
#: stamp it from here, never from a literal.
OPENAI_CLI_EVALUATOR_KIND: str = _resolve_openai_cli_evaluator_kind()


def plugin_openai_cli_evaluator_kind() -> str:
    """core-governance's own OpenAI CLI verdict kind (1.4.2 exports it); fail closed when the plugin has none.

    The jury stamps this on a member that states no kind, so a plugin that cannot name the kind it accepts
    never gets a guessed one.
    """
    exported = getattr(_blind_v3, "OPENAI_CLI_EVALUATOR_KIND", None) or getattr(_ide_rtr, "OPENAI_CLI_EVALUATOR_KIND", None)
    if not exported:
        raise ValueError(
            "JUDGE_KIND_UNAVAILABLE: the loaded core-governance plugin exports no OPENAI_CLI_EVALUATOR_KIND, so it "
            "cannot accept an OpenAI CLI verdict; load the 1.4.2 plugin (CORE_GOVERNANCE_PLUGIN_ROOT)"
        )
    return str(exported)


def judge_evaluator_kind(judge_model_or_family: object, *, other_kind: str) -> str:
    """The OpenAI CLI kind for an OpenAI judge's verdict, ``other_kind`` for any other family's."""
    return OPENAI_CLI_EVALUATOR_KIND if model_family(judge_model_or_family) == "openai" else other_kind


def same_family_second_opinion_families() -> frozenset[str]:
    """Families whose second opinion may be a second, separate call (``openai`` from core-governance 1.4.2).

    Read from the loaded core-governance router; a router without the list (1.4.1) gives none, so every
    same-family jury fails closed there.
    """
    return frozenset(str(f) for f in (getattr(_ide_rtr, "SAME_FAMILY_SECOND_OPINION_FAMILIES", ()) or ()))


def same_family_second_opinion_kind() -> str:
    """Kind recorded for a same-family second opinion (core-governance's string; empty under a 1.4.1 router)."""
    return str(getattr(_ide_rtr, "SAME_FAMILY_SECOND_OPINION_KIND", "") or "")

_JUROR_CALL_ID_KEYS: tuple[str, ...] = ("thread_id", "call_id", "attempt_id", "pass2_conversation_id")


def _juror_family(juror: Mapping[str, Any]) -> str:
    model = str(juror.get("requested_model_id") or juror.get("judge_model_id") or "")
    fam = model_family(model) or str(juror.get("judge_model_family") or "").strip().lower()
    return "openai" if model_family(fam) == "openai" else fam


def _juror_call_id(juror: Mapping[str, Any]) -> str:
    for key in _JUROR_CALL_ID_KEYS:
        val = str(juror.get(key) or "").strip()
        if val:
            return val
    record = juror.get("runner_invocation_record")
    if isinstance(record, Mapping):
        return str(record.get("pass2_conversation_id") or record.get("pass1_conversation_id") or "").strip()
    return ""


def count_jury_opinions(
    jurors: Sequence[Mapping[str, Any]], *, author_model_family: str | None
) -> tuple[int, list[str]]:
    """How many independent opinions a jury's jurors give, under the core-governance jury rule.

    Each distinct judge family gives one opinion. A family core-governance lists in
    ``SAME_FAMILY_SECOND_OPINION_FAMILIES`` (``openai``, operator decision 12/20/2026) gives a second opinion from
    a second juror only when the author is known and outside that family and the two jurors are separate calls:
    distinct non-empty call ids, distinct non-empty raw response hashes, and the same non-empty blind prompt hash
    (each call saw only the blind packet, never the other's verdict). A family never gives more than two.
    Returns ``(opinions, notes)``; a note names each same-family pair that did not count and why.
    """
    by_family: dict[str, list[Mapping[str, Any]]] = {}
    for juror in jurors:
        fam = _juror_family(juror)
        if fam:
            by_family.setdefault(fam, []).append(juror)
    allowed = same_family_second_opinion_families()
    author = model_family(str(author_model_family or "")) or str(author_model_family or "").strip().lower()
    opinions = 0
    notes: list[str] = []
    for fam, members in sorted(by_family.items()):
        opinions += 1
        if len(members) < 2:
            continue
        if fam not in allowed:
            notes.append(f"SECOND_OPINION_FAMILY_NOT_ALLOWED:{fam}")
            continue
        if not author or author == "unknown" or author == fam:
            notes.append(f"SECOND_OPINION_AUTHOR_NOT_ORTHOGONAL:{fam}:{author or 'unknown'}")
            continue
        first, second = members[0], members[1]
        ids = (_juror_call_id(first), _juror_call_id(second))
        raws = (str(first.get("raw_response_sha256") or ""), str(second.get("raw_response_sha256") or ""))
        prompts = (str(first.get("prompt_sha256") or ""), str(second.get("prompt_sha256") or ""))
        if not all(ids) or ids[0] == ids[1]:
            notes.append(f"SECOND_OPINION_NOT_SEPARATE_CALLS:{fam}")
        elif not all(raws) or raws[0] == raws[1]:
            notes.append(f"SECOND_OPINION_DUPLICATE_RESPONSE:{fam}")
        elif not all(prompts) or prompts[0] != prompts[1]:
            notes.append(f"SECOND_OPINION_NOT_BLIND:{fam}")
        else:
            opinions += 1
    return opinions, notes

FORBIDDEN_DETERMINISTIC_PRIMING_KEYS: frozenset[str] = frozenset(
    _blind_v3.FORBIDDEN_DETERMINISTIC_PRIMING_KEYS
)

NON_LLM_EVALUATOR_KINDS: frozenset[str] = frozenset(
    _blind_v3.NON_LLM_EVALUATOR_KINDS
)

SYNTHETIC_MODEL_TOKENS: tuple[str, ...] = tuple(_ide_rtr.SYNTHETIC_MODEL_TOKENS)


def is_synthetic_model_id(model_id: str) -> bool:
    """Delegate synthetic/stub judge model token detection to centralized IDE router v3."""
    return bool(_ide_rtr.is_synthetic_judge_model(model_id))


def infer_provider_family(model_id: str) -> str:
    """Infer a judge/author vendor family: Codex and Claude models resolve in-repo (`openai` / `anthropic`);
    historical Antigravity IDE (`neon`, `carbon`, `hydrogen`) and offline local labels go through the
    centralized core-governance router."""
    norm = str(model_id or "").strip().lower()
    if not norm:
        return "unknown"
    if "argon" in norm:
        raise ValueError(f"Retired judge model family 'argon' is prohibited in Judge v3: {model_id!r}")
    vendor = model_family(norm)
    if vendor in {"anthropic", "openai"}:
        return vendor
    try:
        return str(_ide_rtr.normalize_judge_model_family(norm))
    except Exception:  # guardian: allow-broad-exception -- fall back cleanly for catalog provider pins outside IDE family names
        pass
    if any(tok in norm for tok in ("claude", "anthropic")):
        return "anthropic"
    if any(tok in norm for tok in ("gpt", "openai", "o1", "o3", "o4")):
        return "openai"
    if any(tok in norm for tok in ("local", "open_weights")):
        return "local_open_weights"
    if any(tok in norm for tok in ("gemini", "google")):
        raise ValueError(
            f"Unqualified 'google' catch-all judge family is prohibited for {model_id!r}; use explicit IDE family ('neon', 'carbon', or 'hydrogen')."
        )
    return norm or "unknown"


def load_approved_judge_families(repo_root: Path) -> dict[str, list[str]]:
    """Resolve approved judge model families dynamically from config/provider_profiles.yaml."""
    cfg_path = Path(repo_root).resolve() / "config" / "provider_profiles.yaml"
    if not cfg_path.is_file():
        return {}
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    families: dict[str, list[str]] = {}
    judge_models = raw.get("judge_models") or {}

    def _collect(node: Any) -> None:
        if isinstance(node, str) and node.strip():
            fam = infer_provider_family(node)
            if fam not in {"unknown"} and not is_synthetic_model_id(node):
                families.setdefault(fam, [])
                if node not in families[fam]:
                    families[fam].append(node)
        elif isinstance(node, Mapping):
            for v in node.values():
                _collect(v)
        elif isinstance(node, list):
            for item in node:
                _collect(item)

    _collect(judge_models)
    return families


class NoOrthogonalJudgeFamilyError(ValueError):
    """No approved judge family differs from the author's (e.g. Codex-written work: every judge is Codex)."""


def _codex_judge_families(repo_root: Path | None) -> list[str]:
    """Vendor families of the shared Codex judge pairing (every approved judge today: `openai`)."""
    cfg = Path(repo_root).resolve() / "config" / "provider_profiles.yaml" if repo_root is not None else None
    pairing = load_codex_judge_pairing(cfg if cfg is not None and cfg.is_file() else None)
    return sorted({model_family(m) for m in pairing.judge_models()} - {""})


def resolve_orthogonal_judge_family(
    author_model_family: str,
    *,
    repo_root: Path | None = None,
    available_families: Sequence[str] | None = None,
) -> str:
    """Return an approved judge family distinct from the author's (Codex pairing families by default;
    historical IDE authors keep the centralized IDE router)."""
    author_fam = infer_provider_family(author_model_family)
    if author_fam in {"neon", "carbon", "hydrogen"} and available_families is None:
        rtr = get_judge_ide_router_v3()
        return str(rtr.resolve_orthogonal_ide_judge_family(author_fam))
    if available_families is not None:
        candidates = [infer_provider_family(f) for f in available_families]
    elif repo_root is not None:
        candidates = sorted(load_approved_judge_families(repo_root).keys()) or _codex_judge_families(repo_root)
    else:
        candidates = _codex_judge_families(None)

    for fam in candidates:
        if fam and fam != author_fam and fam != "unknown":
            return fam
    raise NoOrthogonalJudgeFamilyError(
        f"No orthogonal judge family available distinct from author_model_family={author_fam!r}"
    )


@dataclass(frozen=True)
class BlindJudgeBundle:
    """Cold-reader evaluation bundle stripped of all deterministic priming signals."""

    schema_version: str
    artifact_id: str
    artifact_sha256: str
    author_model_family: str
    required_judge_family: str
    rubric_id: str
    cold_context_isolated: bool
    deterministic_priming_stripped: bool
    stripped_priming_keys: list[str]
    judge_input_keys: list[str]
    payload: dict[str, Any]
    rubric_sha256: str = ""
    bundle_digest: str = ""
    created_at_utc: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if not self.bundle_digest:
            digest = canonical_sha256(asdict(self), exclude_keys=("bundle_digest",))
            object.__setattr__(self, "bundle_digest", digest)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_sealed_blind_judge_bundle(
    *,
    artifact_id: str,
    raw_input: Mapping[str, Any],
    author_model_family: str,
    rubric_id: str,
    rubric_sha256: str = "",
    artifact_path: Path | None = None,
    repo_root: Path | None = None,
    available_families: Sequence[str] | None = None,
    fail_on_priming: bool = False,
) -> BlindJudgeBundle:
    """Strip all forbidden deterministic priming keys via centralized blind protocol v3 and seal SHA-256."""
    cleaned_map, stripped_tuple = _blind_v3.strip_or_reject_deterministic_priming(
        raw_input,
        fail_on_priming=fail_on_priming,
    )
    clean_payload = dict(cleaned_map) if isinstance(cleaned_map, Mapping) else {}
    stripped_keys = list(stripped_tuple)

    artifact_sha = (
        sha256_file(artifact_path)
        if artifact_path is not None and artifact_path.is_file()
        else canonical_sha256(clean_payload)
    )
    author_fam = infer_provider_family(author_model_family)
    judge_fam = resolve_orthogonal_judge_family(
        author_fam,
        repo_root=repo_root,
        available_families=available_families,
    )
    return BlindJudgeBundle(
        schema_version="agents.blind-judge-bundle.v3",
        artifact_id=artifact_id,
        artifact_sha256=artifact_sha,
        author_model_family=author_fam,
        required_judge_family=judge_fam,
        rubric_id=rubric_id,
        rubric_sha256=str(rubric_sha256 or ""),
        cold_context_isolated=True,
        deterministic_priming_stripped=True,
        stripped_priming_keys=sorted(stripped_keys),
        judge_input_keys=sorted(clean_payload.keys()),
        payload=clean_payload,
    )


build_sealed_v3_blind_bundle = _blind_v3.build_sealed_v3_blind_bundle
verify_sealed_v3_bundle_and_verdict = _blind_v3.verify_sealed_v3_bundle_and_verdict
select_ide_judge_route = _ide_rtr.select_ide_judge_route


def build_fail_closed_missing_verdict_receipt(bundle: BlindJudgeBundle) -> dict[str, Any]:
    """Fail-closed receipt returned whenever a required blind LLM judge verdict is absent."""
    return {
        "status": "BLOCKED",
        "gate_passed": False,
        "llm_judge_executed": False,
        "normalized_unit_score": None,
        "reason_code": "BLIND_JUDGE_VERDICT_MISSING",
        "bundle_digest": bundle.bundle_digest,
        "artifact_sha256": bundle.artifact_sha256,
        "evaluated_at_utc": utc_now_iso(),
    }


def is_borderline_judge_result(
    overall_score: float,
    dimension_scores: Mapping[str, float] | None = None,
    *,
    pass_threshold: float = 0.80,
    unit_margin: float = 0.08,
    borderline_band: Sequence[float] | None = None,
    profile: Any | None = None,
    lower_bound: float = 8.5,
    upper_bound: float = 9.4,
    dimension_floor: float = 8.0,
    dimension_margin: float = 0.6,
) -> bool:
    """Identify near-threshold unit scores (`[0.0, 1.0]`) requiring second-family escalation."""
    dims = dimension_scores or {}
    if profile is not None:
        prof_thresh = getattr(profile, "pass_threshold", None)
        if prof_thresh is not None:
            pass_threshold = float(prof_thresh)
        prof_band = getattr(profile, "borderline_band", None)
        if borderline_band is None and isinstance(prof_band, (list, tuple)) and len(prof_band) == 2:
            borderline_band = prof_band
    if overall_score <= 1.0 and all(float(v) <= 1.0 for v in dims.values()):
        if borderline_band is not None and len(borderline_band) == 2:
            lo_b, hi_b = float(borderline_band[0]), float(borderline_band[1])
            if lo_b <= overall_score <= hi_b:
                return True
            return any(lo_b <= float(s) < pass_threshold for s in dims.values())
        if (pass_threshold - unit_margin) <= overall_score < (pass_threshold + unit_margin):
            return True
        return any(
            (pass_threshold - unit_margin) <= float(s) < pass_threshold
            for s in dims.values()
        )
    if lower_bound <= overall_score < upper_bound:
        return True
    for score in dims.values():
        if dimension_floor <= float(score) < (dimension_floor + dimension_margin):
            return True
    return False


def validate_blind_judge_verdict_provenance(
    verdict: Mapping[str, Any],
    *,
    expected_bundle_digest: str | None = None,
    expected_artifact_sha256: str | None = None,
    artifact_disk_path: Path | None = None,
    require_no_deterministic_priming: bool = True,
    allow_external_http: bool = False,
    min_distinct_families: int = 1,
) -> tuple[bool, list[str]]:
    """Fail-closed provenance verification for blind LLM judge verdicts.

    ``min_distinct_families`` is a floor on independent opinions (:func:`count_jury_opinions`): distinct judge
    families, where a core-governance-allowed family also counts a second separate blind call.
    """
    reasons: list[str] = []

    evaluator_kind = str(verdict.get("evaluator_kind") or "").strip().lower()
    if not evaluator_kind or evaluator_kind in NON_LLM_EVALUATOR_KINDS:
        reasons.append(f"NON_LLM_EVALUATOR_KIND:{evaluator_kind or 'missing'}")

    model_id = str(verdict.get("judge_model_id") or "")
    if is_synthetic_model_id(model_id):
        reasons.append(f"SYNTHETIC_MODEL_ID_REJECTED:{model_id or 'empty'}")

    author_fam = infer_provider_family(str(verdict.get("author_model_family") or ""))
    judge_fam = infer_provider_family(str(verdict.get("judge_model_family") or model_id))
    if not author_fam or author_fam == "unknown":
        reasons.append("MISSING_AUTHOR_MODEL_FAMILY")
    if not judge_fam or judge_fam == "unknown":
        reasons.append("MISSING_JUDGE_MODEL_FAMILY")
    if author_fam and judge_fam and author_fam == judge_fam:
        reasons.append(f"SELF_GRADING_FORBIDDEN:{author_fam}=={judge_fam}")

    families_list = verdict.get("judge_model_families")
    jurors = [j for j in (verdict.get("jury_scorecards") or []) if isinstance(j, Mapping)]
    if isinstance(families_list, list) and families_list:
        distinct = {infer_provider_family(str(f)) for f in families_list if str(f).strip()}
        if author_fam in distinct:
            reasons.append(f"SELF_GRADING_IN_PANEL:{author_fam}")
        # The floor counts opinions: distinct families, plus a core-governance-allowed second opinion from a
        # separate call of the same family (count_jury_opinions).
        opinions = max(len(distinct), count_jury_opinions(jurors, author_model_family=author_fam)[0])
        if opinions < min_distinct_families:
            reasons.append(f"INSUFFICIENT_DISTINCT_FAMILIES:{opinions}<{min_distinct_families}")
    elif min_distinct_families > 1:
        reasons.append(f"INSUFFICIENT_DISTINCT_FAMILIES:1<{min_distinct_families}")

    if not allow_external_http and int(verdict.get("external_http_call_count", 0)) > 0:
        reasons.append("EXTERNAL_HTTP_JUDGE_FORBIDDEN")

    if expected_bundle_digest is not None:
        got_digest = str(verdict.get("bundle_digest") or "")
        if got_digest != expected_bundle_digest:
            reasons.append("BUNDLE_DIGEST_MISMATCH")

    recorded_sha = str(verdict.get("artifact_sha256") or "")
    if expected_artifact_sha256 is not None and recorded_sha != expected_artifact_sha256:
        reasons.append("ARTIFACT_SHA256_MISMATCH")
    if artifact_disk_path is not None:
        if not artifact_disk_path.is_file():
            reasons.append("ARTIFACT_DISK_FILE_MISSING")
        else:
            live_sha = sha256_file(artifact_disk_path)
            if recorded_sha != live_sha:
                reasons.append("STALE_ARTIFACT_RECEIPT_SHA256")

    if require_no_deterministic_priming:
        if verdict.get("deterministic_priming_stripped") is not True:
            reasons.append("DETERMINISTIC_PRIMING_NOT_STRIPPED")
        input_keys = set(verdict.get("judge_input_keys") or [])
        leaked = sorted(input_keys & FORBIDDEN_DETERMINISTIC_PRIMING_KEYS)
        if leaked:
            reasons.append(f"DETERMINISTIC_PRIMING_LEAKED:{','.join(leaked)}")

    return (len(reasons) == 0), reasons
