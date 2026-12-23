"""Employer role-episode graphs must not use base-resume bullet artifacts as proof."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from apps_rg.repository_layout import apps_rg_package_root

REPO = Path(__file__).resolve().parents[3]
FI = apps_rg_package_root(REPO) / "fact_inventory"
BASE_RESUME = apps_rg_package_root(REPO) / "resume" / "base" / "amit_ayer_base_resume_v1.json"

GRAPH_FILES = [
    FI / "unify_role_episode_bundles.json",
    FI / "ibm_role_episode_bundles.json",
    FI / "insurtech_role_episode_bundles.json",
    FI / "ey_role_episode_bundles.json",
]

FORBIDDEN_BULLET_PREFIXES = ("bul_unify_", "bul_ibm_", "bul_insurtech_", "bul_ey_")
FORBIDDEN_PROVENANCE_PHRASES = (
    "base_resume anchored",
    "base-resume anchored",
    "canonical single source bul_",
)


def _strings(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key)
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def test_role_episode_graphs_exclude_base_resume_bullet_artifacts() -> None:
    base = json.loads(BASE_RESUME.read_text(encoding="utf-8"))
    base_bullet_ids = {
        bullet["bullet_id"] for job in base["facts"]["employment"] for bullet in job.get("bullets") or []
    }
    for path in GRAPH_FILES:
        raw = path.read_text(encoding="utf-8")
        for phrase in FORBIDDEN_PROVENANCE_PHRASES:
            assert phrase not in raw, f"{path.name} contains vestigial provenance phrase {phrase!r}"
        # The slot contract names output slots, not proof; everything else must stay free of bullet ids.
        doc = json.loads(raw)
        doc.pop("bullet_slot_contract", None)
        # The operator confirmed (12/22) the base resume as a source for a metric that cites it.
        for metric_id, metric in (doc.get("metric_outcome_nodes") or {}).items():
            refs = metric.get("provenance_source_refs") or []
            cited = {ref for ref in refs if str(ref).startswith(FORBIDDEN_BULLET_PREFIXES)}
            assert cited <= base_bullet_ids, f"{metric_id} cites a bullet the base resume does not have"
            metric["provenance_source_refs"] = [ref for ref in refs if ref not in cited]
        # An operator's written note may explain a held figure; an id or reference never has spaces.
        evidence = " ".join(value for value in _strings(doc) if " " not in value)
        for prefix in FORBIDDEN_BULLET_PREFIXES:
            assert prefix not in evidence, f"{path.name} contains base/output bullet id {prefix!r}"


def test_role_episode_graphs_mark_base_resume_identity_only() -> None:
    for path in GRAPH_FILES:
        doc = json.loads(path.read_text(encoding="utf-8"))
        invariants = doc.get("invariants") or {}
        assert invariants.get("base_resume_hydration_excluded") is True
        assert invariants.get("base_resume_claim_authority") is False
        assert invariants.get("base_resume_bullet_ids_excluded") is True
        assert invariants.get("identity_spine_only") is True
        assert invariants.get("graph_bundle_id_claim_authority") is True
        for bundle in doc.get("bundles") or []:
            linked = bundle.get("linked_source_fact_ids") or []
            assert all(
                not str(source_id).startswith(FORBIDDEN_BULLET_PREFIXES)
                for source_id in linked
            ), f"{path.name}:{bundle.get('role_episode_bundle_id')} linked to bullet id"
