"""Freeze the research brief of a saved Apps RG run for its job, without a model call.

``python -m resume_engine freeze-research-brief --run-dir <run>`` reads the run's research request
(the operator briefing) and its producer bundle (``apps_research/runs/<id>``: the sealed brief, the
handoff manifest, the provider evidence and the job description the producer read), and writes the
job's frozen brief entry. Every later run of that job reuses the brief until a run is started with
``--refresh-research-brief``. ``--store-dir <folder>`` writes the entry to that folder instead of the
shared store.

The key is the job description, the operator briefing and the target company (key schema v2), and
the brief must name that company to be frozen. Entries frozen under the v1 key (no company) are no
longer found; re-freeze a job's saved run with the same command to restore its reuse.

The saved run must have judged its own brief: the entry records both judge verdicts (the handoff
judge and the brief judge) so a reusing run skips both judge calls and cites them. A run that itself
reused a frozen brief cannot be frozen. An entry frozen before judge verdicts were recorded (entry
schema v1) is never reused; the run fails closed until the job is re-frozen with ``--replace``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from infrastructure.config.env_loader import temporary_env_override

RESEARCH_BRIDGE_REQUEST = "research_bridge_request.json"
RESEARCH_ARTIFACT_REF = Path("research") / "research_artifact_ref.json"


def _producer_run_dir(run_dir: Path) -> Path:
    """The producer bundle of ``run_dir``; an archived run is found under its own ``apps_research``."""
    ref = json.loads((run_dir / RESEARCH_ARTIFACT_REF).read_text(encoding="utf-8"))
    recorded = Path(str(ref.get("research_artifact_dir") or ""))
    if recorded.is_dir():
        return recorded
    local = run_dir / "apps_research" / "runs" / recorded.name
    if recorded.name and local.is_dir():
        return local
    raise FileNotFoundError(f"producer bundle not found for {run_dir}: {recorded}")


def research_brief_freeze_state(
    producer_run_dir: Path | str,
    *,
    operator_briefing_text: str,
    freeze: bool,
) -> dict[str, Any]:
    """Whether this run reused its job's frozen brief, and (when ``freeze``) freeze a fresh one.

    A reused brief skipped retrieval and both judges; the state says so (``judges_skipped``) and
    carries the reuse record's plain ``provenance_note`` citing the frozen verdicts. A run that wrote
    a fresh, exit-authorized brief freezes it for its job with both judge verdicts (an existing entry
    is kept unless a refresh was asked for). Freezing is a model-free copy of the sealed producer
    bundle; a failure leaves the job unfrozen and is reported, never repaired.
    """
    from apps_research.engines.company_brief.frozen_brief import (
        FrozenBriefError,
        freeze_brief_from_producer_run,
        refresh_requested,
    )

    run_dir = Path(producer_run_dir)
    state: dict[str, Any] = {"schema_version": "apps_rg.research_brief_freeze_state.v1"}
    try:
        evidence = json.loads((run_dir / "provider_attempt_evidence.json").read_text(encoding="utf-8"))
        handoff = json.loads((run_dir / "apps_research_apps_rg_handoff_v2.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {**state, "status": "UNREADABLE", "detail": f"{type(exc).__name__}: {exc}"}
    identity = handoff.get("identity") if isinstance(handoff.get("identity"), dict) else {}
    reuse = evidence.get("frozen_brief_reuse") if isinstance(evidence, dict) else None
    state["brief_sha256"] = str(identity.get("brief_sha256") or "")
    state["reused"] = bool(reuse)
    state["refresh_requested"] = refresh_requested()
    if reuse:
        return {
            **state,
            "status": "REUSED",
            "judges_skipped": reuse.get("judges_skipped") is True,
            "provenance_note": str(reuse.get("provenance_note") or ""),
            "frozen_brief": dict(reuse),
        }
    if not freeze:
        return {**state, "status": "NOT_FROZEN"}
    try:
        receipt = freeze_brief_from_producer_run(
            run_dir,
            operator_briefing_text=operator_briefing_text,
            replace=refresh_requested(),
        )
    except (FrozenBriefError, OSError, ValueError) as exc:
        return {**state, "status": "FREEZE_FAILED", "detail": f"{type(exc).__name__}: {exc}"}
    return {**state, "status": "FROZEN" if receipt.get("written") else "ALREADY_FROZEN", "frozen_brief": receipt}


def freeze_research_brief_from_run_dir(
    run_dir: Path | str,
    *,
    replace: bool = False,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Freeze the run's sealed brief for its job; returns the freeze state receipt.

    ``store_dir`` writes the entry to that folder instead of the shared store (the same folder a
    later run reads when started with ``APPS_RESEARCH_FROZEN_BRIEF_DIR`` set to it).
    """
    root = Path(run_dir).expanduser().resolve()
    request = json.loads((root / RESEARCH_BRIDGE_REQUEST).read_text(encoding="utf-8"))
    producer = _producer_run_dir(root)
    from apps_research.engines.company_brief.frozen_brief import FROZEN_BRIEF_DIR_ENV, REFRESH_FROZEN_BRIEF_ENV

    overrides: dict[str, str] = {REFRESH_FROZEN_BRIEF_ENV: "1"} if replace else {}
    if store_dir is not None:
        overrides[FROZEN_BRIEF_DIR_ENV] = str(Path(store_dir).expanduser().resolve())
    with temporary_env_override(overrides):
        state = research_brief_freeze_state(
            producer,
            operator_briefing_text=str(request.get("operator_briefing_text") or ""),
            freeze=True,
        )
    return {**state, "run_dir": str(root), "producer_run_dir": str(producer)}


def research_brief_state_for_run_dir(run_dir: Path | str) -> dict[str, Any]:
    """Which brief a run planned from: its job's frozen brief (reused) or one it generated. No write.

    Reads the run's research request and producer bundle. ``reused`` comes from the producer's own
    reuse record, with ``judges_skipped`` and the record's ``provenance_note`` citing the frozen
    judge verdicts; for a generated brief the key is derived the way freezing derives it (the job
    description the producer read plus the operator briefing) and ``frozen`` says whether the
    job's entry is in the store now.
    """
    root = Path(run_dir).expanduser().resolve()
    state: dict[str, Any] = {"schema_version": "apps_rg.research_brief_run_state.v1"}
    try:
        request = json.loads((root / RESEARCH_BRIDGE_REQUEST).read_text(encoding="utf-8"))
        producer = _producer_run_dir(root)
        evidence = json.loads((producer / "provider_attempt_evidence.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        return {**state, "status": "NO_RESEARCH_BUNDLE", "detail": f"{type(exc).__name__}: {exc}"}
    reuse = evidence.get("frozen_brief_reuse") if isinstance(evidence, dict) else None
    if isinstance(reuse, dict) and reuse:
        return {
            **state,
            "status": "REUSED",
            "reused": True,
            "key": str(reuse.get("key") or ""),
            "frozen": True,
            "judges_skipped": reuse.get("judges_skipped") is True,
            "frozen_judge_verdicts": dict(reuse.get("frozen_judge_verdicts") or {}),
            "provenance_note": str(reuse.get("provenance_note") or ""),
            "producer_run_dir": str(producer),
        }
    from apps_research.engines.company_brief.frozen_brief import (
        FrozenBriefError,
        frozen_brief_key,
        load_frozen_brief,
        producer_run_key_material,
    )

    try:
        key = frozen_brief_key(
            producer_run_key_material(
                producer,
                operator_briefing_text=str(request.get("operator_briefing_text") or ""),
            )
        )
        frozen = load_frozen_brief(key) is not None
    except (OSError, FrozenBriefError) as exc:
        return {
            **state,
            "status": "GENERATED",
            "reused": False,
            "key": "",
            "frozen": False,
            "detail": f"{type(exc).__name__}: {exc}",
            "producer_run_dir": str(producer),
        }
    return {
        **state,
        "status": "GENERATED",
        "reused": False,
        "key": key,
        "frozen": frozen,
        "producer_run_dir": str(producer),
    }


__all__ = ["freeze_research_brief_from_run_dir", "research_brief_freeze_state", "research_brief_state_for_run_dir"]
