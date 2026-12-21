"""What a resume plan was built from, beyond the job: the skills ledger and the graph projection.

The allocation plan records this block, so its digest covers the ledger actually read (an
``APPS_RG_AUGMENTED_SKILLS_GRAPH_PATH`` override included) and the semantic unit and vector tables
dense retrieval reads. The BGE folder and weight hash are in the plan's ``quad_retrieval_receipt``
when the model ran. Paths inside the repository are recorded relative to it, so one input gives one
digest in every checkout.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping

PLAN_INPUT_PROVENANCE_SCHEMA = "apps_rg.plan_input_provenance.v1"
RUN_INPUT_PROVENANCE_SCHEMA = "apps_rg.run_input_provenance.v1"
RUN_INPUT_PROVENANCE_FILENAME = "run_input_provenance.json"


def _display_path(path: Path, repo_root: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def _file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def skills_ledger_provenance(repo_root: Path) -> dict[str, Any]:
    """The skills ledger the graph is read from, and the bytes it held."""
    from apps_rg.config.runtime_env import get_runtime_env_str
    from apps_rg.fact_inventory.augmented_skills_graph import augmented_skills_graph_path_explicit

    path = augmented_skills_graph_path_explicit(None, repo_root=repo_root)
    return {
        "path": _display_path(path, repo_root),
        "sha256": _file_sha256(path),
        "env_override": bool(str(get_runtime_env_str("APPS_RG_AUGMENTED_SKILLS_GRAPH_PATH") or "").strip()),
    }


def graph_projection_provenance(repo_root: Path) -> dict[str, Any]:
    """The projection file and the digest of its semantic unit and vector tables."""
    from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path
    from apps_rg.runtime.c03_graph_sqlite_context import _validated_semantic_digest

    path = default_graph_sqlite_path(repo_root)
    if not path.is_file():
        return {"path": _display_path(path, repo_root), "sqlite_semantic_digest": ""}
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True, timeout=10.0)
    try:
        conn.execute("PRAGMA query_only=ON")
        semantic = _validated_semantic_digest(conn, path)
    finally:
        conn.close()
    return {"path": _display_path(path, repo_root), "sqlite_semantic_digest": semantic}


def build_plan_input_provenance(repo_root: Path) -> dict[str, Any]:
    root = Path(repo_root)
    return {
        "schema_version": PLAN_INPUT_PROVENANCE_SCHEMA,
        "skills_ledger": skills_ledger_provenance(root),
        "graph_projection": graph_projection_provenance(root),
    }


def research_brief_provenance(run_dir: Path, briefing_text: str) -> dict[str, Any]:
    """The brief this run used, and whether it reused its job's frozen brief (from the producer bundle)."""
    text = str(briefing_text or "").strip()
    out: dict[str, Any] = {
        "brief_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else "",
        "reused_frozen_brief": False,
        "judges_skipped": False,
        "frozen_brief": {},
        "producer_run_dir": "",
    }
    ref = Path(run_dir) / "research" / "research_artifact_ref.json"
    try:
        producer_dir = Path(str(json.loads(ref.read_text(encoding="utf-8")).get("research_artifact_dir") or ""))
        evidence = json.loads((producer_dir / "provider_attempt_evidence.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, AttributeError):
        return out
    reuse = evidence.get("frozen_brief_reuse") if isinstance(evidence, Mapping) else None
    out["producer_run_dir"] = str(producer_dir)
    if isinstance(reuse, Mapping) and reuse:
        out["reused_frozen_brief"] = True
        # A reused brief skipped both judges; the record cites the frozen verdicts.
        out["judges_skipped"] = reuse.get("judges_skipped") is True
        out["frozen_brief"] = dict(reuse)
    return out


def write_run_input_provenance(
    output_dir: Path,
    *,
    run_dir: Path,
    briefing_text: str,
    allocation_plan: Mapping[str, Any],
) -> dict[str, Any]:
    """Record the run's inputs beyond the job: brief, ledger, projection, BGE and judge code."""
    from apps_eval.graders.judge._core_governance_bridge import core_governance_code_version

    quad = allocation_plan.get("quad_retrieval_receipt") if isinstance(allocation_plan, Mapping) else {}
    quad = quad if isinstance(quad, Mapping) else {}
    record: dict[str, Any] = {
        "schema_version": RUN_INPUT_PROVENANCE_SCHEMA,
        "research_brief": research_brief_provenance(run_dir, briefing_text),
        "plan_input_provenance": dict(allocation_plan.get("plan_input_provenance") or {}),
        "allocation_plan_digest": str(allocation_plan.get("allocation_plan_digest") or ""),
        "bge_m3": {
            "model_dir": str(quad.get("bge_m3_model_dir") or ""),
            "model_manifest_tag": str(quad.get("bge_m3_model_manifest_tag") or ""),
            "weights_sha256": str(quad.get("bge_m3_weights_sha256") or ""),
        },
        "retrieval_query_sha256": str(quad.get("query_sha256") or ""),
        "core_governance": core_governance_code_version(),
    }
    material = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    record["run_input_provenance_digest"] = hashlib.sha256(material.encode("utf-8")).hexdigest()
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / RUN_INPUT_PROVENANCE_FILENAME).write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return record


__all__ = [
    "PLAN_INPUT_PROVENANCE_SCHEMA",
    "RUN_INPUT_PROVENANCE_FILENAME",
    "research_brief_provenance",
    "write_run_input_provenance",
    "build_plan_input_provenance",
    "graph_projection_provenance",
    "skills_ledger_provenance",
]
