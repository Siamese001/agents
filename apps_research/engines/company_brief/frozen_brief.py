"""Frozen research briefs: one sealed targeting brief per job, reused on every run of that job.

The targeting brief is model-written, so every research run of one job used to get a different brief.
A frozen brief is keyed by the job, not the run:

- ``key`` = SHA-256 of the canonical JSON of the job description digest, the operator briefing digest
  (both whitespace-collapsed), the normalized target company and the research code version (a digest
  of the source files that shape the brief and of the model pins). The role is not a separate input:
  the brief is generated from the job description, the research notes and the company only, so the
  role is already in the job description digest.
- An entry stores the sealed brief text, its digest, and the generation provider receipt of the run
  that wrote it (with that run's trace root), so the reuse is traceable to a real, observed model
  response. Each entry carries ``entry_sha256``; a tampered entry is refused, never repaired.
- An entry also records that the brief passed both of its judges when it was frozen (entry schema v2):
  the apps_rg handoff judge (X2) receipt with its provider evidence, the brief judge (Judge v3,
  ``company_research_brief:targeting_brief_handoff``) verdict, score and model, the run's handoff
  sidecar, and the source grounding those judges saw. A reused brief therefore skips both judge calls
  and the web retrieval that only fed them; its reuse record cites the frozen verdicts and says
  plainly that the judges were skipped. An entry without recorded judge passes (schema v1, or a
  missing or failing verdict) is never reused: the run fails closed until the job is re-frozen.
- Entries live in ``APPS_RESEARCH_FROZEN_BRIEF_DIR`` when set, else in the primary checkout's
  ``artifacts/apps_research/frozen_briefs/`` (shared by every worktree; ``artifacts/`` is ignored).
- ``APPS_RESEARCH_REFRESH_FROZEN_BRIEF=1`` makes the next run write a fresh brief and replace the
  entry. Nothing else regenerates a frozen brief.

Freezing is model-free: :func:`freeze_brief_from_producer_run` reads a saved, exit-authorized
producer bundle (``briefing.md``, the handoff manifest, the provider evidence, ``company_brief.json``)
and writes the entry. It refuses a run that did not judge its own brief (a reuse run) or whose
judges did not pass.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from apps_research.types.apps_rg_targeting_brief_contract import normalize_target_company
from infrastructure.config.env_loader import get_env_bool, get_env_str, get_main_repo_root

FROZEN_BRIEF_SCHEMA = "apps_research.frozen_research_brief.v2"
# Entries frozen before judge verdicts were recorded: found by key, never reused (re-freeze them).
UNJUDGED_FROZEN_BRIEF_SCHEMAS = frozenset({"apps_research.frozen_research_brief.v1"})
FROZEN_BRIEF_KEY_SCHEMA = "apps_research.frozen_research_brief_key.v2"
FROZEN_BRIEF_REUSE_SCHEMA = "apps_research.frozen_research_brief_reuse.v2"
# A v1 reuse record (saved runs before this schema) reused the text but ran both judges in its run.
JUDGED_REUSE_SCHEMA_V1 = "apps_research.frozen_research_brief_reuse.v1"
FROZEN_JUDGES_SCHEMA = "apps_research.frozen_research_brief_judges.v1"
FROZEN_GROUNDING_SCHEMA = "apps_research.frozen_research_brief_grounding.v1"
FROZEN_BRIEF_DIR_ENV = "APPS_RESEARCH_FROZEN_BRIEF_DIR"
REFRESH_FROZEN_BRIEF_ENV = "APPS_RESEARCH_REFRESH_FROZEN_BRIEF"
GENERATION_ROLE = "company_brief_generation"
HANDOFF_JUDGE_ROLE = "apps_rg_handoff_judge"
BRIEF_JUDGE_PROFILE = "company_research_brief:targeting_brief_handoff"
REFREEZE_HINT = (
    "re-freeze the job from a saved run that judged its brief "
    "(python -m resume_engine freeze-research-brief --run-dir <run> --replace) "
    "or start the run with --refresh-research-brief"
)
# The handoff confidence floor the apps_rg bridge applies; a frozen brief below it is never reused.
FROZEN_BRIEF_MIN_CONFIDENCE = 0.6
_CHECKOUT_ROOT = Path(__file__).resolve().parents[3]

# Source files whose change can change the brief for the same job: the prompt (its template and the
# rules built into it), how the notes become facts, how the writer's plan is checked and printed, the
# brief contract (normalization, sealing, limits), the synthesis and repair code and the model pins.
_RESEARCH_CODE_FILES = (
    "config/model_pins.py",
    "config/prompts/apps_rg_targeting_brief_v1.md",
    "engines/company_brief/brief_facts.py",
    "engines/company_brief/brief_plan.py",
    "engines/company_brief/brief_wording.py",
    "engines/company_brief/operator_briefing.py",
    "engines/company_brief/source_provenance.py",
    "engines/company_brief/synthesis.py",
    "engines/company_brief/targeting_brief.py",
    "prompt_assembly/apps_rg_targeting_brief.py",
    "types/apps_rg_targeting_brief_contract.py",
)
_WHITESPACE_RE = re.compile(r"\s+")


class FrozenBriefError(RuntimeError):
    """A frozen brief cannot be used or written; the run fails closed with this reason."""


class FrozenBriefStoreDisabled(FrozenBriefError):
    """No store is configured for this process (pytest without an explicit store directory)."""


class FrozenBriefUnjudgedError(FrozenBriefError):
    """The job's entry does not record a pass from both judges, so reusing it would skip unjudged."""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def briefing_file_sha256(brief_text: str) -> str:
    """Digest of the persisted ``briefing.md`` bytes for a sealed brief (its text plus one newline).

    This is the handoff identity's ``brief_sha256`` for that brief, so a reuse binds to it directly.
    """
    return "sha256:" + hashlib.sha256((str(brief_text) + "\n").encode("utf-8")).hexdigest()


def _collapse(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", str(text or "")).strip()


def research_code_version() -> str:
    """Digest of the brief-shaping apps_research source files (path and byte hash of each)."""
    package_root = Path(__file__).resolve().parents[2]
    parts: list[str] = []
    for rel in _RESEARCH_CODE_FILES:
        path = package_root / rel
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "missing"
        parts.append(f"{rel}:{digest}")
    return _sha256_text("\n".join(parts))


def frozen_brief_key_material(
    *,
    jd_text: str,
    operator_briefing_text: str,
    target_company: str,
    code_version: str | None = None,
) -> dict[str, str]:
    """The inputs a frozen brief is keyed on: the job description, the operator briefing, the company.

    The one key derivation: every reader and writer of the store (the brief producer, the freeze
    command, the run-state reader) builds the key here. The target company is part of the key, so
    one job description reused under another company never finds that company's brief.
    """
    jd = _collapse(jd_text)
    if not jd:
        raise FrozenBriefError("frozen brief key needs the job description text")
    company = normalize_target_company(target_company)
    if not company:
        raise FrozenBriefError("frozen brief key needs the target company")
    return {
        "schema_version": FROZEN_BRIEF_KEY_SCHEMA,
        "jd_sha256": _sha256_text(jd),
        "operator_briefing_sha256": _sha256_text(_collapse(operator_briefing_text)),
        "target_company": company,
        "research_code_version": code_version if code_version is not None else research_code_version(),
    }


def frozen_brief_key(material: Mapping[str, str]) -> str:
    return _sha256_text(_canonical_json(dict(material)))


def refresh_requested() -> bool:
    return get_env_bool(REFRESH_FROZEN_BRIEF_ENV, False)


def frozen_brief_store_dir() -> Path:
    """The store directory. Under pytest only an explicit ``APPS_RESEARCH_FROZEN_BRIEF_DIR`` is used,
    so tests never read or write the shared store."""
    override = get_env_str(FROZEN_BRIEF_DIR_ENV).strip()
    if override:
        return Path(override).expanduser().resolve()
    if get_env_str("PYTEST_CURRENT_TEST"):
        raise FrozenBriefStoreDisabled(f"the shared frozen brief store is off under pytest; set {FROZEN_BRIEF_DIR_ENV}")
    # The primary checkout's store, so every linked worktree of the repository reuses one brief per job.
    return get_main_repo_root(_CHECKOUT_ROOT) / "artifacts" / "apps_research" / "frozen_briefs"


def _entry_path(key: str, store_dir: Path | None = None) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise FrozenBriefError(f"malformed frozen brief key: {key!r}")
    return (store_dir or frozen_brief_store_dir()) / f"{key}.json"


def _entry_digest(entry: Mapping[str, Any]) -> str:
    return _sha256_text(_canonical_json({k: v for k, v in entry.items() if k != "entry_sha256"}))


def _validate_generation_receipt(receipt: Any) -> dict[str, Any]:
    if not isinstance(receipt, Mapping):
        raise FrozenBriefError("frozen brief has no generation provider receipt")
    if str(receipt.get("role") or "") != GENERATION_ROLE:
        raise FrozenBriefError("frozen brief receipt is not a brief generation receipt")
    if receipt.get("overall_success") is not True or receipt.get("terminal_status") != "SUCCESS":
        raise FrozenBriefError("frozen brief receipt is not a successful generation")
    if not str(receipt.get("trace_id") or "").strip():
        raise FrozenBriefError("frozen brief receipt has no trace id")
    return dict(receipt)


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _handoff_judge_summary(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """The cited fields of an apps_rg handoff judge (X2) receipt."""
    evidence = receipt.get("provider_evidence") if isinstance(receipt.get("provider_evidence"), Mapping) else {}
    return {
        "role": HANDOFF_JUDGE_ROLE,
        "gate_id": str(receipt.get("gate_id") or ""),
        "verdict": str(receipt.get("verdict") or ""),
        "status": str(receipt.get("status") or ""),
        "score": _float(receipt.get("score")),
        "threshold": _float(receipt.get("threshold")),
        "judge_model": str(receipt.get("judge_model") or ""),
        "judge_provider": str(receipt.get("judge_provider") or ""),
        "thinking_level": str(receipt.get("thinking_level") or ""),
        "prompt_version": str(receipt.get("prompt_version") or ""),
        "trace_id": str(evidence.get("trace_id") or ""),
        "attempt_id": str(evidence.get("attempt_id") or ""),
        "ledger_event_digest": str(evidence.get("ledger_event_digest") or ""),
    }


_BRIEF_JUDGE_FIELDS = (
    "profile_id",
    "verdict",
    "status",
    "passed",
    "normalized_unit_score",
    "pass_threshold",
    "judge_model_id",
    "judge_model_family",
    "llm_judge_executed",
    "critical_veto_triggered",
    "rubric_sha256",
    "artifact_sha256",
    "conversation_id",
)


def _brief_judge_summary(scorecard: Mapping[str, Any], forensics: Mapping[str, Any]) -> dict[str, Any]:
    """The cited fields of the brief judge (Judge v3) scorecard and its repair forensics."""
    summary = {field: scorecard.get(field) for field in _BRIEF_JUDGE_FIELDS}
    summary["attempt_count"] = int(forensics.get("attempt_count") or 1)
    summary["repair_attempted"] = bool(forensics.get("repair_attempted"))
    summary["repair_succeeded"] = bool(forensics.get("repair_succeeded"))
    return summary


def _require_judged(condition: bool, reason: str) -> None:
    if not condition:
        raise FrozenBriefUnjudgedError(f"frozen brief has no recorded judge pass ({reason}); {REFREEZE_HINT}")


def _current_brief_pass_mark() -> float:
    """Today's brief judge pass mark: a brief frozen under a lower mark must be judged again."""
    from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3  # noqa: PLC0415

    return float(JudgeRubricRegistryV3.load().get_profile(BRIEF_JUDGE_PROFILE).pass_threshold)


def _validate_frozen_judges(entry: Mapping[str, Any]) -> None:
    """Both judges passed the frozen text when it was frozen; raise :class:`FrozenBriefUnjudgedError` if not."""
    from apps_research.integrations.apps_rg_handoff import (  # noqa: PLC0415
        sha256_text,
        validate_apps_rg_handoff_sidecar,
        x2_judge_receipt_passes,
    )

    judges = entry.get("frozen_judges")
    _require_judged(
        isinstance(judges, Mapping) and judges.get("schema_version") == FROZEN_JUDGES_SCHEMA,
        "no judge verdicts recorded",
    )
    handoff = judges.get(HANDOFF_JUDGE_ROLE)
    _require_judged(
        isinstance(handoff, Mapping) and isinstance(handoff.get("receipt"), Mapping),
        "no handoff judge (X2) receipt",
    )
    receipt = handoff["receipt"]
    _require_judged(
        x2_judge_receipt_passes(receipt),
        "the handoff judge (X2) receipt is not a model-backed pass under the current judge pin",
    )
    _require_judged(
        {key: value for key, value in handoff.items() if key != "receipt"} == _handoff_judge_summary(receipt),
        "the handoff judge summary differs from its receipt",
    )
    _require_judged(
        handoff.get("trace_id") == entry.get("source_trace_root") == judges.get("judged_in_trace_root"),
        "the handoff judge did not judge the run that wrote the brief",
    )
    brief = judges.get("brief_judge_v3")
    _require_judged(isinstance(brief, Mapping), "no brief judge (Judge v3) verdict")
    _require_judged(brief.get("profile_id") == BRIEF_JUDGE_PROFILE, "the brief judge verdict is for another profile")
    _require_judged(
        brief.get("passed") is True and brief.get("verdict") == "PASS" and brief.get("llm_judge_executed") is True,
        "the brief judge (Judge v3) did not pass with a model-backed verdict",
    )
    score = _float(brief.get("normalized_unit_score"))
    threshold = _float(brief.get("pass_threshold"))
    _require_judged(
        score is not None and threshold is not None and score >= max(threshold, _current_brief_pass_mark()),
        "the brief judge score is below its threshold or the current pass mark",
    )
    _require_judged(bool(str(brief.get("judge_model_id") or "").strip()), "the brief judge model is not recorded")
    sidecar = entry.get("handoff_sidecar")
    _require_judged(
        isinstance(sidecar, Mapping) and sidecar.get("x2_judge_receipt") == receipt,
        "the handoff sidecar does not carry the recorded X2 receipt",
    )
    _require_judged(
        sidecar.get("generation_provider_evidence") == entry.get("generation_provider_receipt"),
        "the handoff sidecar generation evidence differs from the entry's",
    )
    _require_judged(not sidecar.get("frozen_brief_reuse"), "the handoff sidecar is itself a reuse")
    expected_sha = sha256_text(str(entry.get("brief_text") or ""))
    _require_judged(sidecar.get("brief_text_sha256") == expected_sha, "the handoff sidecar is for another text")
    eligible, reason = validate_apps_rg_handoff_sidecar(sidecar, expected_brief_sha=expected_sha)
    _require_judged(eligible, f"the handoff sidecar is not eligible: {reason}")


def _validate_frozen_grounding(entry: Mapping[str, Any]) -> None:
    """The source grounding the judges saw: a C0 gate that allows the handoff and citable sources."""
    from apps_research.engines.company_brief.c0_bundle import _CompanyBriefC0BundleMixin  # noqa: PLC0415

    grounding = entry.get("frozen_grounding")
    if not isinstance(grounding, Mapping) or grounding.get("schema_version") != FROZEN_GROUNDING_SCHEMA:
        raise FrozenBriefError(f"frozen brief has no recorded source grounding; {REFREEZE_HINT}")
    c0_bundle = grounding.get("c0_bundle")
    if not isinstance(c0_bundle, Mapping) or not _CompanyBriefC0BundleMixin._targeting_c0_gate_allows_handoff(
        c0_bundle=dict(c0_bundle),
        gate_verdict=str(grounding.get("c0_gate_verdict") or ""),
    ):
        raise FrozenBriefError("frozen brief source grounding does not allow the handoff")
    portfolio = c0_bundle.get("source_portfolio_summary") if isinstance(c0_bundle.get("source_portfolio_summary"), Mapping) else {}
    urls = grounding.get("source_urls")
    if not isinstance(urls, list) or urls != list(portfolio.get("source_urls") or []):
        raise FrozenBriefError("frozen brief source list differs from its C0 bundle")
    if not urls and int(grounding.get("supported_claim_count") or 0) <= 0:
        raise FrozenBriefError("frozen brief has no citable source or supported claim")
    confidence = _float(grounding.get("confidence_score"))
    support = _float(grounding.get("support_coverage"))
    if confidence is None or support is None or confidence < FROZEN_BRIEF_MIN_CONFIDENCE:
        raise FrozenBriefError("frozen brief confidence is below the handoff floor")


def build_frozen_brief_entry(
    *,
    material: Mapping[str, str],
    brief_text: str,
    generation_provider_receipt: Mapping[str, Any],
    generation_model_observed: str,
    source: Mapping[str, Any],
    frozen_judges: Mapping[str, Any],
    handoff_sidecar: Mapping[str, Any],
    frozen_grounding: Mapping[str, Any],
) -> dict[str, Any]:
    text = str(brief_text or "").strip()
    if not text or text.upper().startswith("BLOCKED:"):
        raise FrozenBriefError("a frozen brief needs a sealed, non-blocked brief text")
    receipt = _validate_generation_receipt(generation_provider_receipt)
    entry: dict[str, Any] = {
        "schema_version": FROZEN_BRIEF_SCHEMA,
        "key": frozen_brief_key(material),
        "key_material": dict(material),
        "brief_text": text,
        "brief_sha256": briefing_file_sha256(text),
        "generation_provider_receipt": receipt,
        "generation_model_observed": str(generation_model_observed or ""),
        "source_trace_root": str(receipt.get("trace_id") or ""),
        "source": dict(source),
        "frozen_judges": dict(frozen_judges),
        "handoff_sidecar": dict(handoff_sidecar),
        "frozen_grounding": dict(frozen_grounding),
        "frozen_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    entry["entry_sha256"] = _entry_digest(entry)
    return entry


def verify_frozen_brief_entry(entry: Any, *, key: str) -> dict[str, Any]:
    """Return the entry when intact, for ``key`` and judged; raise :class:`FrozenBriefError` otherwise.

    An intact entry for ``key`` without a recorded pass from both judges (schema v1, or a missing or
    failing verdict) raises :class:`FrozenBriefUnjudgedError`: it is never reused without judging.
    """
    schema = entry.get("schema_version") if isinstance(entry, Mapping) else None
    if schema != FROZEN_BRIEF_SCHEMA and schema not in UNJUDGED_FROZEN_BRIEF_SCHEMAS:
        raise FrozenBriefError("frozen brief entry has the wrong schema")
    if str(entry.get("key") or "") != key or frozen_brief_key(entry.get("key_material") or {}) != key:
        raise FrozenBriefError("frozen brief entry is not for this job")
    if str(entry.get("entry_sha256") or "") != _entry_digest(entry):
        raise FrozenBriefError("frozen brief entry digest mismatch (edited after freezing)")
    if schema in UNJUDGED_FROZEN_BRIEF_SCHEMAS:
        raise FrozenBriefUnjudgedError(
            f"frozen brief entry {key[:12]} was frozen before judge verdicts were recorded ({schema}), "
            f"so it is not reused without judging; {REFREEZE_HINT}"
        )
    text = str(entry.get("brief_text") or "")
    if not text or text != text.strip() or briefing_file_sha256(text) != entry.get("brief_sha256"):
        raise FrozenBriefError("frozen brief text digest mismatch")
    _validate_generation_receipt(entry.get("generation_provider_receipt"))
    if str(entry.get("source_trace_root") or "") != str(
        (entry.get("generation_provider_receipt") or {}).get("trace_id") or ""
    ):
        raise FrozenBriefError("frozen brief source trace differs from its generation receipt")
    _validate_frozen_judges(entry)
    _validate_frozen_grounding(entry)
    return dict(entry)


def load_frozen_brief(key: str, *, store_dir: Path | None = None) -> dict[str, Any] | None:
    """The intact entry for ``key``, or ``None`` when the job has no frozen brief (or no store)."""
    try:
        path = _entry_path(key, store_dir)
    except FrozenBriefStoreDisabled:
        return None
    if not path.is_file():
        return None
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FrozenBriefError(f"frozen brief entry unreadable at {path}: {type(exc).__name__}") from exc
    return verify_frozen_brief_entry(entry, key=key)


def write_frozen_brief(
    entry: Mapping[str, Any],
    *,
    store_dir: Path | None = None,
    replace: bool = False,
) -> Path:
    """Write ``entry`` atomically. An existing entry for the key is kept unless ``replace``."""
    key = str(entry.get("key") or "")
    verified = verify_frozen_brief_entry(entry, key=key)
    path = _entry_path(key, store_dir)
    if path.is_file() and not replace:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".frozen-brief-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(verified, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return path


_HANDOFF_VERDICT_FIELDS = (
    "verdict",
    "score",
    "threshold",
    "judge_model",
    "judge_provider",
    "trace_id",
    "attempt_id",
    "ledger_event_digest",
)
_BRIEF_VERDICT_FIELDS = (
    "profile_id",
    "verdict",
    "normalized_unit_score",
    "pass_threshold",
    "judge_model_id",
    "attempt_count",
)


def _provenance_note(record: Mapping[str, Any]) -> str:
    """The plain statement a reuse carries: what was reused, what was skipped, which verdicts it cites."""
    verdicts = record["frozen_judge_verdicts"]
    handoff = verdicts[HANDOFF_JUDGE_ROLE]
    brief = verdicts["brief_judge_v3"]
    return (
        f"Reused the frozen research brief of this job (entry {str(record['entry_sha256'])[:12]}, "
        f"frozen {record['frozen_at_utc']}): no web retrieval, brief generation or judge call ran for it "
        "in this run. Both judges were skipped; their verdicts are cited from the run that froze the brief "
        f"(trace {record['source_trace_root']}): handoff judge (X2) {handoff['verdict']} "
        f"{float(handoff['score']):.2f} (threshold {float(handoff['threshold']):.2f}, {handoff['judge_model']}); "
        f"brief judge (Judge v3) {brief['verdict']} {float(brief['normalized_unit_score']):.2f} "
        f"(threshold {float(brief['pass_threshold']):.2f}, {brief['judge_model_id']})."
    )


def reuse_record(entry: Mapping[str, Any], *, reused_in_trace_root: str) -> dict[str, Any]:
    """The provenance block a run carries when it reuses ``entry``: no retrieval, generation or judge
    call ran; the frozen verdicts of both judges are cited, never re-issued as this run's."""
    judges = entry.get("frozen_judges") if isinstance(entry.get("frozen_judges"), Mapping) else {}
    handoff = judges.get(HANDOFF_JUDGE_ROLE) if isinstance(judges.get(HANDOFF_JUDGE_ROLE), Mapping) else {}
    brief = judges.get("brief_judge_v3") if isinstance(judges.get("brief_judge_v3"), Mapping) else {}
    record: dict[str, Any] = {
        "schema_version": FROZEN_BRIEF_REUSE_SCHEMA,
        "reused": True,
        "key": str(entry.get("key") or ""),
        "entry_sha256": str(entry.get("entry_sha256") or ""),
        "brief_sha256": str(entry.get("brief_sha256") or ""),
        "source_trace_root": str(entry.get("source_trace_root") or ""),
        "reused_in_trace_root": str(reused_in_trace_root or ""),
        "frozen_at_utc": str(entry.get("frozen_at_utc") or ""),
        "research_code_version": str((entry.get("key_material") or {}).get("research_code_version") or ""),
        "judges_skipped": True,
        "retrieval_skipped": True,
        "skipped_calls": ["web_retrieval", "brief_generation", HANDOFF_JUDGE_ROLE, "brief_judge_v3"],
        "frozen_judge_verdicts": {
            HANDOFF_JUDGE_ROLE: {field: handoff.get(field) for field in _HANDOFF_VERDICT_FIELDS},
            "brief_judge_v3": {field: brief.get(field) for field in _BRIEF_VERDICT_FIELDS},
        },
    }
    record["provenance_note"] = _provenance_note(record)
    return record


def reuse_skips_judges(record: Any) -> bool:
    """True for a reuse record whose run skipped both judges (their receipts come from the frozen run)."""
    return (
        isinstance(record, Mapping)
        and record.get("schema_version") == FROZEN_BRIEF_REUSE_SCHEMA
        and record.get("judges_skipped") is True
    )


def _cited_verdicts_pass(record: Mapping[str, Any]) -> bool:
    verdicts = record.get("frozen_judge_verdicts")
    if not isinstance(verdicts, Mapping):
        return False
    handoff = verdicts.get(HANDOFF_JUDGE_ROLE)
    brief = verdicts.get("brief_judge_v3")
    if not isinstance(handoff, Mapping) or not isinstance(brief, Mapping):
        return False
    handoff_score, handoff_threshold = _float(handoff.get("score")), _float(handoff.get("threshold"))
    brief_score, brief_threshold = _float(brief.get("normalized_unit_score")), _float(brief.get("pass_threshold"))
    return (
        handoff.get("verdict") == "PASS"
        and brief.get("verdict") == "PASS"
        and brief.get("profile_id") == BRIEF_JUDGE_PROFILE
        and None not in (handoff_score, handoff_threshold, brief_score, brief_threshold)
        and handoff_score >= handoff_threshold
        and brief_score >= brief_threshold
        and bool(str(handoff.get("judge_model") or "").strip())
        and bool(str(brief.get("judge_model_id") or "").strip())
    )


def validate_reuse_record(
    record: Any,
    *,
    brief_sha256: str,
    trace_root: str,
    generation_trace_id: str,
    judge_attempt: Mapping[str, Any] | None = None,
) -> bool:
    """A reuse record is valid when it binds this brief, this run's trace and the generation trace.

    A judges-skipped record (schema v2) must also cite two passing frozen verdicts, carry the
    provenance note derived from them, and name the judge attempt (``judge_attempt``) the run's
    provider evidence carries: the frozen run's own attempt, on its trace. A v1 record (older saved
    runs) reused the text only; its judges ran in its own run and the caller checks their trace.
    """
    if not isinstance(record, Mapping):
        return False
    schema = record.get("schema_version")
    if schema not in (FROZEN_BRIEF_REUSE_SCHEMA, JUDGED_REUSE_SCHEMA_V1):
        return False
    if record.get("reused") is not True:
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", str(record.get("key") or "")):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", str(record.get("entry_sha256") or "")):
        return False
    bound = (
        str(record.get("brief_sha256") or "") == str(brief_sha256 or "")
        and str(record.get("reused_in_trace_root") or "") == str(trace_root or "")
        and str(record.get("source_trace_root") or "") == str(generation_trace_id or "")
        and bool(str(generation_trace_id or "").strip())
        and str(generation_trace_id) != str(trace_root)
    )
    if not bound or schema == JUDGED_REUSE_SCHEMA_V1:
        return bound
    if record.get("judges_skipped") is not True or record.get("retrieval_skipped") is not True:
        return False
    if not _cited_verdicts_pass(record):
        return False
    try:
        if record.get("provenance_note") != _provenance_note(record):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    handoff = record["frozen_judge_verdicts"][HANDOFF_JUDGE_ROLE]
    source_trace = str(record.get("source_trace_root") or "")
    if not isinstance(judge_attempt, Mapping) or handoff.get("trace_id") != source_trace:
        return False
    return (
        str(judge_attempt.get("trace_id") or "") == source_trace
        and str(judge_attempt.get("attempt_id") or "") == str(handoff.get("attempt_id") or "")
        and bool(str(handoff.get("attempt_id") or "").strip())
        and str(judge_attempt.get("ledger_event_digest") or "") == str(handoff.get("ledger_event_digest") or "")
    )


def frozen_brief_job_text(
    *,
    jd_context: Mapping[str, Any] | None = None,
    jd_anchor: Path | None = None,
    producer_run_dir: Path | None = None,
) -> str:
    """The one job text a frozen-brief key (and its re-seal) is built from, on every side of the store.

    It is the whole job description, never the prompt-budget copy: brief generation trims its prompt
    copy (12,000 characters), and a key over that copy never matched the entry frozen from the same
    long posting. A request reads it as brief generation does (``jd_context``, else the ``jd_anchor``
    file) but uncut; a saved producer run reads the copy its handoff recorded
    (``job_description.normalized.txt``, written from the same request text). Both are
    newline-normalized and stripped exactly like that handoff copy.
    """
    if producer_run_dir is not None:
        if jd_context is not None or jd_anchor is not None:
            raise FrozenBriefError("frozen brief job text comes from a request or a producer run, not both")
        jd_path = Path(producer_run_dir) / "job_description.normalized.txt"
        if not jd_path.is_file():
            raise FrozenBriefError(f"producer run is missing job_description.normalized.txt: {producer_run_dir}")
        raw = jd_path.read_text(encoding="utf-8")
    else:
        from apps_research.prompt_assembly.consumer_briefs import extract_jd_text  # noqa: PLC0415

        raw = extract_jd_text(jd_context=dict(jd_context or {}), jd_anchor=jd_anchor, max_chars=0)
    return str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def producer_run_key_material(
    producer_run_dir: Path,
    *,
    operator_briefing_text: str,
    jd_text: str | None = None,
) -> dict[str, str]:
    """The key material of a saved producer run's job: the job description it read (unless ``jd_text``
    is given), the operator briefing, and its handoff identity's target company."""
    run_dir = Path(producer_run_dir)
    handoff_path = run_dir / "apps_research_apps_rg_handoff_v2.json"
    try:
        handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FrozenBriefError(f"producer handoff unreadable: {handoff_path}: {type(exc).__name__}") from exc
    identity = handoff.get("identity") if isinstance(handoff, Mapping) and isinstance(handoff.get("identity"), Mapping) else {}
    return frozen_brief_key_material(
        jd_text=frozen_brief_job_text(producer_run_dir=run_dir) if jd_text is None else jd_text,
        operator_briefing_text=operator_briefing_text,
        target_company=str(identity.get("target_company") or ""),
    )


def _manifest_bound_bytes(run_dir: Path, handoff: Mapping[str, Any], name: str) -> bytes:
    """The bytes of ``name`` in the producer bundle, bound to the handoff artifact manifest row of that name.

    A saved bundle may have moved since it was written, so a row is matched by file name; its digest
    and length must match the file read here.
    """
    manifest = handoff.get("artifact_manifest") if isinstance(handoff.get("artifact_manifest"), Mapping) else {}
    rows = [
        row
        for row in (manifest.get("artifacts") or [])
        if isinstance(row, Mapping) and Path(str(row.get("artifact_ref") or "")).name == name
    ]
    if len(rows) != 1:
        raise FrozenBriefError(f"producer handoff manifest does not list {name} exactly once")
    path = Path(run_dir) / name
    if not path.is_file():
        raise FrozenBriefError(f"producer run is missing {name}: {run_dir}")
    data = path.read_bytes()
    if rows[0].get("sha256") != "sha256:" + hashlib.sha256(data).hexdigest() or rows[0].get("byte_length") != len(data):
        raise FrozenBriefError(f"producer {name} does not match its handoff manifest row")
    return data


def _judged_producer_brief(
    company_brief_doc: Any,
    *,
    evidence: Mapping[str, Any],
    brief_text: str,
    generation_receipt: Mapping[str, Any],
    trace_root: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """The recorded judge verdicts, handoff sidecar and source grounding of a run that judged its brief.

    Raises :class:`FrozenBriefUnjudgedError` unless both judges passed this exact text in this run.
    """
    if evidence.get("frozen_brief_reuse"):
        raise FrozenBriefUnjudgedError(
            "producer run reused a frozen brief, so its judges did not judge it in that run; "
            "freeze the run that generated and judged the brief"
        )
    fec = company_brief_doc.get("fec_run_context") if isinstance(company_brief_doc, Mapping) else None
    company_brief = fec.get("company_brief") if isinstance(fec, Mapping) else None
    if not isinstance(company_brief, Mapping):
        raise FrozenBriefError("producer company_brief.json carries no company brief")
    if str(company_brief.get("company_brief_text") or "").strip() != brief_text:
        raise FrozenBriefError("producer company_brief.json is for another brief text")
    if company_brief.get("targeting_brief_disposition") != "SEALED":
        raise FrozenBriefError("producer company brief is not sealed")
    sidecar = company_brief.get("apps_rg_targeting_brief_sidecar")
    _require_judged(isinstance(sidecar, Mapping), "the producer run has no handoff sidecar")
    _require_judged(not sidecar.get("frozen_brief_reuse"), "the producer run reused a frozen brief")
    attempts = evidence.get("attempts") if isinstance(evidence.get("attempts"), list) else []
    judge_attempt = next(
        (row for row in attempts if isinstance(row, Mapping) and row.get("role") == HANDOFF_JUDGE_ROLE),
        None,
    )
    x2 = sidecar.get("x2_judge_receipt")
    _require_judged(
        isinstance(judge_attempt, Mapping)
        and isinstance(x2, Mapping)
        and x2.get("provider_evidence") == judge_attempt,
        "the handoff judge (X2) receipt is not the run's recorded judge attempt",
    )
    _require_judged(
        str(judge_attempt.get("trace_id") or "") == str(generation_receipt.get("trace_id") or "") == trace_root,
        "the handoff judge did not run in the run that wrote the brief",
    )
    _require_judged(
        sidecar.get("generation_provider_evidence") == dict(generation_receipt),
        "the handoff sidecar does not carry the run's generation receipt",
    )
    scorecard = company_brief.get("_targeting_judge_v3_scorecard")
    forensics = company_brief.get("judge_v3_forensics")
    _require_judged(
        isinstance(scorecard, Mapping) and isinstance(forensics, Mapping),
        "the producer run has no brief judge (Judge v3) scorecard",
    )
    _require_judged(
        forensics.get("passed") is True and str(forensics.get("status") or "").upper() == "PASSED",
        "the brief judge (Judge v3) forensics are not a pass",
    )
    frozen_judges = {
        "schema_version": FROZEN_JUDGES_SCHEMA,
        "judged_in_trace_root": trace_root,
        HANDOFF_JUDGE_ROLE: {**_handoff_judge_summary(x2), "receipt": dict(x2)},
        "brief_judge_v3": _brief_judge_summary(scorecard, forensics),
    }
    c0_bundle = company_brief.get("_c0_bundle") if isinstance(company_brief.get("_c0_bundle"), Mapping) else {}
    guidance = c0_bundle.get("synthesis_guidance") if isinstance(c0_bundle.get("synthesis_guidance"), Mapping) else {}
    portfolio = (
        c0_bundle.get("source_portfolio_summary")
        if isinstance(c0_bundle.get("source_portfolio_summary"), Mapping)
        else {}
    )
    claims = c0_bundle.get("claim_evidence_map") if isinstance(c0_bundle.get("claim_evidence_map"), Mapping) else {}
    grounding = {
        "schema_version": FROZEN_GROUNDING_SCHEMA,
        "c0_gate_verdict": str(guidance.get("gate_verdict") or company_brief.get("_gate_verdict") or ""),
        # The run's JD context is not part of the grounding; a reuse binds its own request's.
        "c0_bundle": {key: value for key, value in c0_bundle.items() if key != "jd_context"},
        "source_urls": [str(url) for url in (portfolio.get("source_urls") or [])],
        "supported_claim_count": int(claims.get("supported_count") or 0),
        "confidence_score": _float(company_brief_doc.get("confidence_score")),
        "support_coverage": _float(company_brief_doc.get("support_coverage")),
        "research_depth_profile": str(company_brief.get("_depth_profile") or ""),
    }
    return frozen_judges, dict(sidecar), grounding


def freeze_brief_from_producer_run(
    producer_run_dir: Path,
    *,
    operator_briefing_text: str,
    jd_text: str | None = None,
    store_dir: Path | None = None,
    replace: bool = False,
) -> dict[str, Any]:
    """Freeze the sealed brief of a saved, exit-authorized producer run. No model call.

    The key uses the job description the producer read (its ``job_description.normalized.txt``)
    unless ``jd_text`` is given, and the target company of the handoff identity; the brief must name
    that company (it is sealed again here under the current contract). Requires the run's
    ``briefing.md`` to hash to the handoff identity's ``brief_sha256``, the exit disposition
    ``X3D_ALLOW_FINISH``, a successful generation receipt in its provider evidence, and a pass from
    both judges of that run (the handoff judge receipt in ``company_brief.json`` must be the judge
    attempt of its provider evidence; both files must match the handoff manifest). A run that reused a
    frozen brief is refused: its judges did not run. Returns a receipt with the key, the entry path,
    whether an entry was written and the recorded judge verdicts.
    """
    run_dir = Path(producer_run_dir).resolve()
    briefing_path = run_dir / "briefing.md"
    handoff_path = run_dir / "apps_research_apps_rg_handoff_v2.json"
    evidence_path = run_dir / "provider_attempt_evidence.json"
    for path in (briefing_path, handoff_path, evidence_path):
        if not path.is_file():
            raise FrozenBriefError(f"producer run is missing {path.name}: {run_dir}")
    brief_bytes = briefing_path.read_bytes()
    handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    identity = handoff.get("identity") if isinstance(handoff.get("identity"), Mapping) else {}
    if str(identity.get("brief_sha256") or "") != "sha256:" + hashlib.sha256(brief_bytes).hexdigest():
        raise FrozenBriefError("producer briefing.md does not match the handoff brief digest")
    exit_auth = handoff.get("exit_authorization") if isinstance(handoff.get("exit_authorization"), Mapping) else {}
    if exit_auth.get("x3_code") != "X3D_ALLOW_FINISH":
        raise FrozenBriefError(f"producer run is not exit-authorized: {exit_auth.get('x3_code')!r}")
    attempts = evidence.get("attempts") if isinstance(evidence.get("attempts"), list) else []
    generation = next(
        (row for row in attempts if isinstance(row, Mapping) and row.get("role") == GENERATION_ROLE),
        None,
    )
    receipt = _validate_generation_receipt(generation)
    brief_text = brief_bytes.decode("utf-8")[:-1] if brief_bytes.endswith(b"\n") else ""
    if not brief_text or brief_text != brief_text.strip() or briefing_file_sha256(brief_text) != identity.get(
        "brief_sha256"
    ):
        raise FrozenBriefError("producer briefing.md is not one sealed brief text plus a newline")
    material = producer_run_key_material(run_dir, operator_briefing_text=operator_briefing_text, jd_text=jd_text)
    target_company = str(identity.get("target_company") or "").strip()
    jd_text = frozen_brief_job_text(producer_run_dir=run_dir) if jd_text is None else jd_text
    from apps_research.types.apps_rg_targeting_brief_contract import seal_targeting_brief  # noqa: PLC0415

    resealed = seal_targeting_brief(brief_text, company_name=target_company, jd_text=jd_text, profile="apps_rg")
    if not resealed.is_sealed or resealed.company_brief_text != brief_text:
        violations = ",".join(resealed.violations) or "text_changed_by_seal"
        raise FrozenBriefError(f"producer brief does not seal unchanged for {target_company!r}: {violations}")
    _manifest_bound_bytes(run_dir, handoff, evidence_path.name)
    company_brief_doc = json.loads(_manifest_bound_bytes(run_dir, handoff, "company_brief.json").decode("utf-8"))
    frozen_judges, handoff_sidecar, grounding = _judged_producer_brief(
        company_brief_doc,
        evidence=evidence,
        brief_text=brief_text,
        generation_receipt=receipt,
        trace_root=str(identity.get("trace_root") or ""),
    )
    entry = build_frozen_brief_entry(
        material=material,
        brief_text=brief_text,
        generation_provider_receipt=receipt,
        generation_model_observed=str(receipt.get("observed_model") or ""),
        source={
            "frozen_from": "producer_run",
            "producer_run_dir": str(run_dir),
            "handoff_trace_root": str(identity.get("trace_root") or ""),
            "handoff_brief_sha256": str(identity.get("brief_sha256") or ""),
        },
        frozen_judges=frozen_judges,
        handoff_sidecar=handoff_sidecar,
        frozen_grounding=grounding,
    )
    store = store_dir or frozen_brief_store_dir()
    existed = _entry_path(entry["key"], store).is_file()
    path = write_frozen_brief(entry, store_dir=store, replace=replace)
    # An entry kept from before (no replace) is read back and verified like any reuse would be.
    stored = load_frozen_brief(entry["key"], store_dir=store) or {}
    cited = reuse_record(stored, reused_in_trace_root="")
    return {
        "schema_version": "apps_research.frozen_research_brief_freeze_receipt.v2",
        "key": entry["key"],
        "key_material": material,
        "research_code_version": str(material.get("research_code_version") or ""),
        "entry_path": str(path),
        "written": (not existed) or replace,
        "brief_sha256": str(stored.get("brief_sha256") or ""),
        "entry_sha256": str(stored.get("entry_sha256") or ""),
        "source_trace_root": str(stored.get("source_trace_root") or ""),
        "frozen_judge_verdicts": cited["frozen_judge_verdicts"],
    }


__all__ = [
    "BRIEF_JUDGE_PROFILE",
    "FROZEN_BRIEF_DIR_ENV",
    "FROZEN_BRIEF_REUSE_SCHEMA",
    "FROZEN_BRIEF_SCHEMA",
    "FrozenBriefError",
    "FrozenBriefStoreDisabled",
    "FrozenBriefUnjudgedError",
    "HANDOFF_JUDGE_ROLE",
    "JUDGED_REUSE_SCHEMA_V1",
    "REFRESH_FROZEN_BRIEF_ENV",
    "briefing_file_sha256",
    "build_frozen_brief_entry",
    "freeze_brief_from_producer_run",
    "frozen_brief_job_text",
    "frozen_brief_key",
    "frozen_brief_key_material",
    "frozen_brief_store_dir",
    "load_frozen_brief",
    "producer_run_key_material",
    "refresh_requested",
    "research_code_version",
    "reuse_record",
    "reuse_skips_judges",
    "validate_reuse_record",
    "verify_frozen_brief_entry",
    "write_frozen_brief",
]
