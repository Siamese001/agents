"""Lineage tracking and input manifest digest computation for skills graph.

Computes cryptographic digests over all upstream SSOT inputs
(master ledger, role episode bundles, candidate fact ledger, semantic contracts)
and enforces source authority boundaries on the generated SQLite projection.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from apps_rg.fact_inventory.master_skills_arsenal_ledger import (
    default_arsenal_ledger_path,
)
from apps_rg.fact_inventory.metric_outcome_materializer import (
    discover_role_episode_bundle_files,
)
from apps_rg.repository_layout import (
    repository_root,
    resolve_apps_rg_path,
    resolve_repository_path,
)
from infrastructure.config import base_resume_reader
from .constants import (
    C03_SQLITE_MATERIALIZER_CODE_VERSION,
    CANDIDATE_LEDGER_REL_PATH,
)

SCORING_CODE_REL_PATHS: tuple[tuple[str, ...], ...] = (
    ("fact_inventory", "metric_outcome_materializer.py"),
    ("fact_inventory", "semantic_units.py"),
    ("fact_inventory", "skills_graph", "constants.py"),
    ("fact_inventory", "skills_graph", "edge_evidence.py"),
    ("fact_inventory", "skills_graph", "materializer.py"),
    ("fact_inventory", "skills_graph", "materializer_indexing.py"),
    ("fact_inventory", "skills_graph", "materializer_ingress.py"),
    ("fact_inventory", "skills_graph", "promotions.py"),
    ("fact_inventory", "skills_graph", "topology.py"),
    ("fact_inventory", "skills_graph", "topology_hierarchy.py"),
    ("fact_inventory", "skills_graph", "topology_normalization.py"),
)
# Decides which base resume bullets a passage may quote, so a new figure hold makes an older graph stale.
_BASE_RESUME_READER_REL = "infrastructure/config/base_resume_reader.py"

ALLOWLISTED_SOURCE_AUTHORITIES: frozenset[str] = frozenset(
    {
        "augmented_skills_graph",
        "candidate_skills_fact_ledger",
        "role_episode_bundles",
    }
)


def _file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _canonical_json_sha256(payload: Any) -> str:
    serialized = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def _count_json_records(path: Path, role: str) -> int:
    """Count domain records in a JSON build input artifact."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return 0
    if not isinstance(data, dict):
        return len(data) if isinstance(data, list) else 0
    if role == "canonical_graph_ledger":
        return len(data.get("skill_rows") or []) + len(data.get("graph_nodes") or [])
    if role == "candidate_fact_ledger":
        return len(data.get("candidate_facts") or [])
    if role == "role_episode_bundle":
        return len(data.get("bundles") or [])
    if role == "edge_semantic_contract":
        return len(data.get("assertion_type_by_edge_type") or {})
    if role == "base_resume":
        facts = data.get("facts") or {}
        if isinstance(facts, dict):
            return (
                len(facts.get("employment") or [])
                + len(facts.get("skills") or [])
                + len(facts.get("education") or [])
                + len(facts.get("certifications") or [])
            )
    return max(1, len(data))


def compute_input_manifest(repo_root: Path | None = None) -> dict[str, Any]:
    """Compute itemized SHA256 manifest and overall digest across all graph inputs."""
    root = repository_root(repo_root or Path(__file__))

    inputs: list[dict[str, Any]] = []

    # 1. Master skills arsenal ledger: the one the graph is read from (an
    # APPS_RG_AUGMENTED_SKILLS_GRAPH_PATH override included), so the digest covers the ledger used.
    from apps_rg.fact_inventory.augmented_skills_graph import augmented_skills_graph_path_explicit

    arsenal_path = augmented_skills_graph_path_explicit(None, repo_root=root)
    if arsenal_path.is_file():
        inputs.append({
            "path": str(arsenal_path.relative_to(root)) if arsenal_path.is_relative_to(root) else str(arsenal_path),
            "role": "canonical_graph_ledger",
            "sha256": _file_sha256(arsenal_path),
            "record_count": _count_json_records(arsenal_path, "canonical_graph_ledger"),
        })

    # 2. Candidate skills fact ledger
    candidate_path = resolve_repository_path(root, CANDIDATE_LEDGER_REL_PATH)
    if candidate_path.is_file():
        inputs.append({
            "path": str(candidate_path.relative_to(root)) if candidate_path.is_relative_to(root) else str(candidate_path),
            "role": "candidate_fact_ledger",
            "sha256": _file_sha256(candidate_path),
            "record_count": _count_json_records(candidate_path, "candidate_fact_ledger"),
        })

    # 3. All role episode bundle files
    for bundle_path in discover_role_episode_bundle_files(root):
        if bundle_path.is_file():
            inputs.append({
                "path": str(bundle_path.relative_to(root)) if bundle_path.is_relative_to(root) else str(bundle_path),
                "role": "role_episode_bundle",
                "sha256": _file_sha256(bundle_path),
                "record_count": _count_json_records(bundle_path, "role_episode_bundle"),
            })

    # 4. Semantic contract (v2 preferred, fallback to v1)
    contract_path = resolve_apps_rg_path(root, "fact_inventory", "c03_graph_edge_semantic_contract.v2.json")
    if not contract_path.is_file():
        contract_path = resolve_apps_rg_path(root, "fact_inventory", "c03_graph_edge_semantic_contract.v1.json")

    if contract_path.is_file():
        inputs.append({
            "path": str(contract_path.relative_to(root)) if contract_path.is_relative_to(root) else str(contract_path),
            "role": "edge_semantic_contract",
            "sha256": _file_sha256(contract_path),
            "record_count": _count_json_records(contract_path, "edge_semantic_contract"),
        })

    # 4b. Base resume SSOT
    base_resume_path = resolve_apps_rg_path(root, "resume", "base", "amit_ayer_base_resume_v1.json")
    if base_resume_path.is_file():
        inputs.append({
            "path": str(base_resume_path.relative_to(root)) if base_resume_path.is_relative_to(root) else str(base_resume_path),
            "role": "base_resume",
            "sha256": _file_sha256(base_resume_path),
            "record_count": _count_json_records(base_resume_path, "base_resume"),
        })

    # 5. Canonical confidence scoring & materializer Python modules
    scoring_code_inputs: list[dict[str, str]] = []
    for rel_parts in SCORING_CODE_REL_PATHS:
        mod_path = resolve_apps_rg_path(root, *rel_parts)
        if mod_path.is_file():
            rel_str = (
                mod_path.relative_to(root).as_posix()
                if mod_path.is_relative_to(root)
                else mod_path.as_posix()
            )
            scoring_code_inputs.append({
                "path": rel_str,
                "role": "scoring_code",
                "sha256": _file_sha256(mod_path),
            })

    scoring_code_inputs.append({
        "path": _BASE_RESUME_READER_REL,
        "role": "scoring_code",
        "sha256": _file_sha256(Path(base_resume_reader.__file__)),
    })

    # Sort inputs deterministically by path
    inputs.sort(key=lambda x: x["path"])
    scoring_code_inputs.sort(key=lambda x: x["path"])
    scoring_code_digest = _canonical_json_sha256(scoring_code_inputs)

    manifest_body = {
        "materializer_code_version": C03_SQLITE_MATERIALIZER_CODE_VERSION,
        "inputs": inputs,
        "scoring_code_inputs": scoring_code_inputs,
    }
    input_manifest_digest = _canonical_json_sha256(manifest_body)

    return {
        "input_manifest_digest": input_manifest_digest,
        "materializer_code_version": C03_SQLITE_MATERIALIZER_CODE_VERSION,
        "scoring_code_digest": scoring_code_digest,
        "scoring_code_inputs": scoring_code_inputs,
        "input_count": len(inputs),
        "inputs": inputs,
    }


def compute_input_manifest_digest(repo_root: Path | None = None) -> str:
    """Return the input_manifest_digest hex string."""
    manifest = compute_input_manifest(repo_root)
    return manifest["input_manifest_digest"]


def validate_projection_source_authorities(
    conn: sqlite3.Connection,
    *,
    allowlisted: frozenset[str] = ALLOWLISTED_SOURCE_AUTHORITIES,
) -> None:
    """Validate that every node and edge in projection carries an allowlisted source_authority."""
    unauthorized: set[str] = set()

    node_rows = conn.execute(
        "SELECT DISTINCT source_authority FROM graph_nodes WHERE source_authority IS NOT NULL"
    ).fetchall()
    for (auth,) in node_rows:
        if auth and auth not in allowlisted:
            unauthorized.add(str(auth))

    edge_rows = conn.execute(
        "SELECT DISTINCT source_authority FROM graph_edges WHERE source_authority IS NOT NULL"
    ).fetchall()
    for (auth,) in edge_rows:
        if auth and auth not in allowlisted:
            unauthorized.add(str(auth))

    if unauthorized:
        raise ValueError(
            f"unauthorized source_authority found in projection: {sorted(unauthorized)} "
            f"(allowlist={sorted(allowlisted)})"
        )


def get_git_commit(repo_root: Path | None = None) -> str:
    """Best-effort git commit SHA resolution with bounded timeout."""
    try:
        import subprocess

        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root or Path.cwd()),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "UNKNOWN"


def generate_build_run_id(timestamp: str, input_manifest_digest: str) -> str:
    """Generate structured run ID: run_<timestamp>_<short_digest>."""
    clean_ts = timestamp.replace("-", "").replace(":", "").replace("T", "_").replace("Z", "")
    short = input_manifest_digest[:8]
    return f"run_{clean_ts}_{short}"


def build_inputs_from_manifest(
    build_run_id: str,
    input_manifest: dict[str, Any],
) -> list[dict[str, Any]]:
    """Build rows for the graph_build_inputs table from the input manifest."""
    rows: list[dict[str, Any]] = []
    for inp in input_manifest.get("inputs") or []:
        role = str(inp.get("role") or "").strip()
        path = str(inp.get("path") or "").strip()
        sha = str(inp.get("sha256") or "").strip()
        rows.append(
            {
                "build_run_id": build_run_id,
                "input_role": role,
                "artifact_relpath": path,
                "artifact_sha256": sha,
                "record_count": int(inp.get("record_count") or 0),
            }
        )
    return rows


__all__ = [
    "ALLOWLISTED_SOURCE_AUTHORITIES",
    "SCORING_CODE_REL_PATHS",
    "build_inputs_from_manifest",
    "compute_input_manifest",
    "compute_input_manifest_digest",
    "generate_build_run_id",
    "get_git_commit",
    "validate_projection_source_authorities",
]

