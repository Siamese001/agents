"""The recovery round starts from the best judged draft and its verdicts, not from a new draft.

The first pass keeps, per lane, the best draft its judges scored and their verdicts. When recovery runs a lane
again because a judge failed it, the lane's opening writer call returns that saved draft (no model is called), and
a judge request identical to one already answered returns the saved answer. The lane then goes on as always:
deterministic checks, judging, and repairs of the flagged units only.

A lane no judge failed (it was blocked by a deterministic check, or nobody judged it) has no base here and is
drafted again as before: its judged draft gives a judge-driven repair nothing to change.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

RECOVERY_BASE_MANIFEST_ENV = "APPS_RG_RECOVERY_BASE_MANIFEST"
RECOVERY_BASE_MANIFEST_FILENAME = "x3_recovery_base_manifest.json"
# Set on the payload of a call that asks again after a refused draft. Internal: the request is built from named
# fields, so it is never sent. A retry whose note is a user turn looks like an opening call without it.
WRITER_RETRY_KEY = "_writer_retry"
RECOVERY_BASE_SCHEMA = "x3_recovery_base_manifest_v1"
# Fields the lane rebuilds from its own inputs after every parse; they are not the writer's draft.
_LANE_OWNED_FIELDS = ("selected_fact_plan", "text_claim_coverage")
_DRAFT_TEXT_FIELDS = ("resume_display_text", "headline_line", "narrative_sentence", "bullets", "competencies")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def saved_draft(lane_dir: Path) -> dict[str, Any] | None:
    """The draft a finished lane kept (the best its judges scored), in the shape its writer returns."""
    doc = _read_json(lane_dir / "parsed_output.json")
    if isinstance(doc, dict) and isinstance(doc.get("parsed"), dict):
        doc = doc["parsed"]
    if not isinstance(doc, dict) or not any(doc.get(name) for name in _DRAFT_TEXT_FIELDS):
        return None
    return {key: value for key, value in doc.items() if key not in _LANE_OWNED_FIELDS}


def judged_and_failed(lane_dir: Path) -> bool:
    """True when real judges scored the kept draft and at least one failed it; a blocked judge is no verdict."""
    doc = _read_json(lane_dir / "x1d_llm_judge_outputs.json")
    rows = [
        r
        for r in (doc.get("judges") if isinstance(doc, dict) else None) or []
        if isinstance(r, dict)
        and str(r.get("evaluator_mode") or "") == "MODEL_BACKED"
        and not r.get("advisory_only")
        and not r.get("provider_blocked")
    ]
    return any(not r.get("pass") for r in rows)


def recovery_base_lanes(source_dirs: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """The lanes recovery starts from their judged draft, out of ``source_dirs`` (lane id to finished lane dir)."""
    lanes: dict[str, dict[str, str]] = {}
    for lane, raw_dir in source_dirs.items():
        lane_dir = Path(raw_dir)
        response = _read_json(lane_dir / "provider_response.json")
        if (
            isinstance(response, dict)
            and response.get("runtime_generation_status") == "REAL_LLM"
            and judged_and_failed(lane_dir)
            and saved_draft(lane_dir) is not None
        ):
            lanes[lane] = {"source_lane_dir": str(lane_dir)}
    return lanes


def write_recovery_base_manifest(artifact_dir: Path, lanes: Mapping[str, Mapping[str, str]]) -> Path:
    path = artifact_dir / RECOVERY_BASE_MANIFEST_FILENAME
    path.write_text(json.dumps({"schema_version": RECOVERY_BASE_SCHEMA, "lanes": dict(lanes)}, indent=2) + "\n", encoding="utf-8")
    return path


def recovery_source_dir(section_id: str | None) -> Path | None:
    """The first pass's lane dir when this process is a recovery round with a base for ``section_id``."""
    from apps_rg.config.runtime_env import get_runtime_env_str

    raw = (get_runtime_env_str(RECOVERY_BASE_MANIFEST_ENV, "") or "").strip()
    if not raw or not section_id:
        return None
    doc = _read_json(Path(raw))
    if not isinstance(doc, dict) or doc.get("schema_version") != RECOVERY_BASE_SCHEMA:
        return None
    entry = (doc.get("lanes") or {}).get(section_id)
    source = str(entry.get("source_lane_dir") or "") if isinstance(entry, dict) else ""
    return Path(source) if source and Path(source).is_dir() else None


def recovered_opening_draft(section_id: str | None, provider_payload: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The saved draft (writer JSON) and its provider record for a lane's opening call in a recovery round.

    Only the opening call qualifies: it asks for a new seed, shows no earlier draft and is not marked as a retry
    (``WRITER_RETRY_KEY``). A revision or a retry always reaches the writer.
    """
    if not provider_payload.get("force_new_seed") or provider_payload.get(WRITER_RETRY_KEY):
        return None
    messages: Sequence[Any] = provider_payload.get("messages") or []
    if any(isinstance(m, Mapping) and m.get("role") == "assistant" for m in messages):
        return None
    lane_dir = recovery_source_dir(section_id)
    draft = saved_draft(lane_dir) if lane_dir else None
    response = _read_json(lane_dir / "provider_response.json") if lane_dir else None
    if draft is None or not isinstance(response, dict) or not str(response.get("model") or ""):
        return None
    record = {
        "model": str(response["model"]),
        "receipt": {
            "source_lane_dir": str(lane_dir),
            "transport_executed_this_invocation": False,
            "reason": "recovery starts from the best judged draft",
        },
    }
    return json.dumps(draft, ensure_ascii=False), record


def recovered_judge_answer(
    section_id: str, *, provider_key: str, prompt_sha256: str, model: str, reasoning_effort: str
) -> tuple[dict[str, Any], str] | None:
    """The first pass's raw answer to this very judge request, and the file it came from.

    The prompt hash, judge slot, model and effort must all match, so a changed draft, evidence packet or rubric is
    always judged fresh. Raw files written before the hash was kept never match.
    """
    lane_dir = recovery_source_dir(section_id)
    if lane_dir is None:
        return None
    for path in sorted(lane_dir.glob("x1d_*_provider_response_raw_*.json"), reverse=True):
        doc = _read_json(path)
        if (
            isinstance(doc, dict)
            and doc.get("prompt_sha256") == prompt_sha256
            and doc.get("provider_key") == provider_key
            and doc.get("model_requested") == model
            and doc.get("reasoning_effort") == reasoning_effort
            and isinstance(doc.get("structured_output"), dict)
        ):
            return doc, str(path)
    return None


__all__ = [
    "WRITER_RETRY_KEY",
    "RECOVERY_BASE_MANIFEST_ENV",
    "RECOVERY_BASE_MANIFEST_FILENAME",
    "judged_and_failed",
    "recovered_judge_answer",
    "recovered_opening_draft",
    "recovery_base_lanes",
    "recovery_source_dir",
    "saved_draft",
    "write_recovery_base_manifest",
]
