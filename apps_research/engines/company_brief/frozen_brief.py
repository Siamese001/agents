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
- Entries live in ``APPS_RESEARCH_FROZEN_BRIEF_DIR`` when set, else in the primary checkout's
  ``artifacts/apps_research/frozen_briefs/`` (shared by every worktree; ``artifacts/`` is ignored).
- ``APPS_RESEARCH_REFRESH_FROZEN_BRIEF=1`` makes the next run write a fresh brief and replace the
  entry. Nothing else regenerates a frozen brief.

Freezing is model-free: :func:`freeze_brief_from_producer_run` reads a saved, exit-authorized
producer bundle (``briefing.md``, the handoff manifest, the provider evidence) and writes the entry.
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

FROZEN_BRIEF_SCHEMA = "apps_research.frozen_research_brief.v1"
FROZEN_BRIEF_KEY_SCHEMA = "apps_research.frozen_research_brief_key.v2"
FROZEN_BRIEF_REUSE_SCHEMA = "apps_research.frozen_research_brief_reuse.v1"
FROZEN_BRIEF_DIR_ENV = "APPS_RESEARCH_FROZEN_BRIEF_DIR"
REFRESH_FROZEN_BRIEF_ENV = "APPS_RESEARCH_REFRESH_FROZEN_BRIEF"
GENERATION_ROLE = "company_brief_generation"
_CHECKOUT_ROOT = Path(__file__).resolve().parents[3]

# Source files whose change can change the brief for the same job: the prompt, the brief contract
# (normalization, sealing, budget), the synthesis code and the model pins.
_RESEARCH_CODE_FILES = (
    "config/model_pins.py",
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


def build_frozen_brief_entry(
    *,
    material: Mapping[str, str],
    brief_text: str,
    generation_provider_receipt: Mapping[str, Any],
    generation_model_observed: str,
    source: Mapping[str, Any],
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
        "frozen_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    entry["entry_sha256"] = _entry_digest(entry)
    return entry


def verify_frozen_brief_entry(entry: Any, *, key: str) -> dict[str, Any]:
    """Return the entry when intact and for ``key``; raise :class:`FrozenBriefError` otherwise."""
    if not isinstance(entry, Mapping) or entry.get("schema_version") != FROZEN_BRIEF_SCHEMA:
        raise FrozenBriefError("frozen brief entry has the wrong schema")
    if str(entry.get("key") or "") != key or frozen_brief_key(entry.get("key_material") or {}) != key:
        raise FrozenBriefError("frozen brief entry is not for this job")
    if str(entry.get("entry_sha256") or "") != _entry_digest(entry):
        raise FrozenBriefError("frozen brief entry digest mismatch (edited after freezing)")
    text = str(entry.get("brief_text") or "")
    if not text or text != text.strip() or briefing_file_sha256(text) != entry.get("brief_sha256"):
        raise FrozenBriefError("frozen brief text digest mismatch")
    _validate_generation_receipt(entry.get("generation_provider_receipt"))
    if str(entry.get("source_trace_root") or "") != str(
        (entry.get("generation_provider_receipt") or {}).get("trace_id") or ""
    ):
        raise FrozenBriefError("frozen brief source trace differs from its generation receipt")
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


def reuse_record(entry: Mapping[str, Any], *, reused_in_trace_root: str) -> dict[str, Any]:
    """The provenance block a run carries when it reuses ``entry`` instead of calling the model."""
    return {
        "schema_version": FROZEN_BRIEF_REUSE_SCHEMA,
        "reused": True,
        "key": str(entry.get("key") or ""),
        "entry_sha256": str(entry.get("entry_sha256") or ""),
        "brief_sha256": str(entry.get("brief_sha256") or ""),
        "source_trace_root": str(entry.get("source_trace_root") or ""),
        "reused_in_trace_root": str(reused_in_trace_root or ""),
    }


def validate_reuse_record(
    record: Any,
    *,
    brief_sha256: str,
    trace_root: str,
    generation_trace_id: str,
) -> bool:
    """A reuse record is valid when it binds this brief, this run's trace and the generation trace."""
    if not isinstance(record, Mapping) or record.get("schema_version") != FROZEN_BRIEF_REUSE_SCHEMA:
        return False
    if record.get("reused") is not True:
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", str(record.get("key") or "")):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", str(record.get("entry_sha256") or "")):
        return False
    return (
        str(record.get("brief_sha256") or "") == str(brief_sha256 or "")
        and str(record.get("reused_in_trace_root") or "") == str(trace_root or "")
        and str(record.get("source_trace_root") or "") == str(generation_trace_id or "")
        and bool(str(generation_trace_id or "").strip())
        and str(generation_trace_id) != str(trace_root)
    )


def _producer_jd_text(run_dir: Path) -> str:
    jd_path = Path(run_dir) / "job_description.normalized.txt"
    if not jd_path.is_file():
        raise FrozenBriefError(f"producer run is missing job_description.normalized.txt: {run_dir}")
    return jd_path.read_text(encoding="utf-8")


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
        jd_text=_producer_jd_text(run_dir) if jd_text is None else jd_text,
        operator_briefing_text=operator_briefing_text,
        target_company=str(identity.get("target_company") or ""),
    )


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
    that company (it is sealed again here under the current contract). Requires the run's ``briefing.md`` to hash to the handoff identity's ``brief_sha256``, the exit
    disposition ``X3D_ALLOW_FINISH``, and a successful generation receipt in its provider evidence.
    Returns a receipt with the key, the entry path and whether an entry was written.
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
    jd_text = _producer_jd_text(run_dir) if jd_text is None else jd_text
    from apps_research.types.apps_rg_targeting_brief_contract import seal_targeting_brief  # noqa: PLC0415

    resealed = seal_targeting_brief(brief_text, company_name=target_company, jd_text=jd_text, profile="apps_rg")
    if not resealed.is_sealed or resealed.company_brief_text != brief_text:
        violations = ",".join(resealed.violations) or "text_changed_by_seal"
        raise FrozenBriefError(f"producer brief does not seal unchanged for {target_company!r}: {violations}")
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
    )
    store = store_dir or frozen_brief_store_dir()
    existed = _entry_path(entry["key"], store).is_file()
    path = write_frozen_brief(entry, store_dir=store, replace=replace)
    stored = load_frozen_brief(entry["key"], store_dir=store) or {}
    return {
        "schema_version": "apps_research.frozen_research_brief_freeze_receipt.v1",
        "key": entry["key"],
        "key_material": material,
        "entry_path": str(path),
        "written": (not existed) or replace,
        "brief_sha256": str(stored.get("brief_sha256") or ""),
        "entry_sha256": str(stored.get("entry_sha256") or ""),
        "source_trace_root": str(stored.get("source_trace_root") or ""),
    }


__all__ = [
    "FROZEN_BRIEF_DIR_ENV",
    "FROZEN_BRIEF_REUSE_SCHEMA",
    "FROZEN_BRIEF_SCHEMA",
    "FrozenBriefError",
    "FrozenBriefStoreDisabled",
    "REFRESH_FROZEN_BRIEF_ENV",
    "briefing_file_sha256",
    "build_frozen_brief_entry",
    "freeze_brief_from_producer_run",
    "frozen_brief_key",
    "frozen_brief_key_material",
    "frozen_brief_store_dir",
    "load_frozen_brief",
    "producer_run_key_material",
    "refresh_requested",
    "research_code_version",
    "reuse_record",
    "validate_reuse_record",
    "verify_frozen_brief_entry",
    "write_frozen_brief",
]
