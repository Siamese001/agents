"""Freeze the research brief of a saved Apps RG run for its job, without a model call.

``python -m resume_engine freeze-research-brief --run-dir <run>`` reads the run's research request
(the operator briefing) and its producer bundle (``apps_research/runs/<id>``: the sealed brief, the
handoff manifest, the provider evidence and the job description the producer read), and writes the
job's frozen brief entry. Every later run of that job reuses the brief until a run is started with
``--refresh-research-brief``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from infrastructure.config.env_loader import temporary_env_override

from apps_rg.integrations.managed_research_delegation import research_brief_freeze_state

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


def freeze_research_brief_from_run_dir(run_dir: Path | str, *, replace: bool = False) -> dict[str, Any]:
    """Freeze the run's sealed brief for its job; returns the freeze state receipt."""
    root = Path(run_dir).expanduser().resolve()
    request = json.loads((root / RESEARCH_BRIDGE_REQUEST).read_text(encoding="utf-8"))
    producer = _producer_run_dir(root)
    from apps_research.engines.company_brief.frozen_brief import REFRESH_FROZEN_BRIEF_ENV

    with temporary_env_override({REFRESH_FROZEN_BRIEF_ENV: "1"} if replace else {}):
        state = research_brief_freeze_state(
            producer,
            operator_briefing_text=str(request.get("operator_briefing_text") or ""),
            freeze=True,
        )
    return {**state, "run_dir": str(root), "producer_run_dir": str(producer)}


def research_brief_state_for_run_dir(run_dir: Path | str) -> dict[str, Any]:
    """Which brief a run planned from: its job's frozen brief (reused) or one it generated. No write.

    Reads the run's research request and producer bundle. ``reused`` comes from the producer's own
    reuse record; for a generated brief the key is derived the way freezing derives it (the job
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
            "producer_run_dir": str(producer),
        }
    from apps_research.engines.company_brief.frozen_brief import (
        FrozenBriefError,
        frozen_brief_key,
        frozen_brief_key_material,
        load_frozen_brief,
    )

    try:
        jd_text = (producer / "job_description.normalized.txt").read_text(encoding="utf-8")
        key = frozen_brief_key(
            frozen_brief_key_material(
                jd_text=jd_text,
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


__all__ = ["freeze_research_brief_from_run_dir", "research_brief_state_for_run_dir"]
