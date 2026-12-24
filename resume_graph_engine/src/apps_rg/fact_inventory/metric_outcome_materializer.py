"""First-class ``metric_outcome`` node materialization for the augmented_skills_graph SQLite.

Plan: ``typed-edge-role-facet-guardrails-a6f3d2`` W2.0.

Before W2.0, metric outcomes lived only as side fields on role_episode_bundle JSON
(``linked_metric_outcome_ids`` list + top-level ``metric_outcome_nodes`` dict).
Validators (``ibm_bullets_x2``, ``unify_role_episode_x2``, etc.) read them via
``role_episode_metric_registry`` — fact-era side-field substrate.

This module discovers the per-employer ``*_role_episode_bundles.json`` files,
extracts every ``metric_outcome_nodes`` entry, and emits:

  * a ``metric_outcome`` graph_node row per metric ID (canonical node_type)
  * edges binding each metric_outcome to its role_episode_bundle, sections
    where it is eligible, and the employer it belongs to

The function is invoked from
``augmented_skills_graph_sqlite.materialize_augmented_skills_graph_sqlite``;
no consumer code is changed by W2.0 (that is W2.2's scope — graph-era field
migration + fact_ledger fence). The materialization is **behavior-neutral**:
new rows/edges are net-additive, and no existing edge_type/node_type query
returns these rows.

Resolver: ``resolve_metric_outcome_graph_node(conn, metric_id)`` is the
W2.0 API consumers will adopt in W2.2. It returns the materialized graph_node
row, or ``None`` if the metric ID has no graph row — in which case the caller
MUST fail closed with ``MISSING_GRAPH_PATH`` or
``BLOCKED_METRIC_OUTCOME_UNRESOLVED`` per the plan's No Silent Fallback Rule.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from apps_rg.fact_inventory.skills_graph.topology import (
    BACKING_FACT_RULE_ID,
    FACT_TO_EMPLOYMENT_MAP,
    fact_supports_employment,
    normalize_employment_id,
    normalize_section_id,
)

from apps_rg.repository_layout import apps_rg_package_root

#: Edge types introduced by W2.0. They do not collide with the canonical
#: ledger taxonomy and are admitted through the projected signature authority.
METRIC_OUTCOME_EDGE_TYPES: frozenset[str] = frozenset(
    {
        "metric_outcome_anchors_bundle",
        "metric_outcome_section_eligible",
        "metric_outcome_bound_to_employer",
        "fact_has_metric_outcome",
        "locked_bullet_has_metric_outcome",
        "skill_surfaces_metric_outcome",
    }
)

#: Projected endpoint-type authority for the edges emitted by this module.
#: These signatures are app-owned because the edges derive from role-episode
#: bundle materialization rather than the canonical ledger edge registry.
METRIC_OUTCOME_EDGE_SIGNATURES: dict[str, frozenset[tuple[str, str]]] = {
    "metric_outcome_anchors_bundle": frozenset({("metric_outcome", "engagement")}),
    "metric_outcome_section_eligible": frozenset({("metric_outcome", "section")}),
    "metric_outcome_bound_to_employer": frozenset({("metric_outcome", "employment")}),
    "fact_has_metric_outcome": frozenset({("fact", "metric_outcome")}),
    "locked_bullet_has_metric_outcome": frozenset({("locked_bullet", "metric_outcome")}),
    "skill_surfaces_metric_outcome": frozenset({("skill", "metric_outcome")}),
}

#: Glob pattern for per-employer role_episode_bundle JSON files.
ROLE_EPISODE_BUNDLE_GLOB: str = "*_role_episode_bundles.json"

#: Re-pointed facts for EY bundles where linked_source_fact_ids contained employment IDs (Wave 3)
EY_BUNDLE_FACTS_MAP: dict[str, list[str]] = {
    "reb_ey_regulatory_analytics_modernization": [
        "fact_bcbs239_001",
        "fact_governance_003",
        "fact_governance_004",
        "fact_three_lines_001",
    ],
    "reb_ey_capital_optimization_solvency": ["fact_solvency_001", "fact_insurance_software_001"],
    "reb_ey_ccar_capital_liquidity_stress_testing": ["fact_credit_001", "fact_three_lines_001"],
    "reb_ey_insurance_core_modernization": ["fact_ey_guidewire_001", "fact_insurance_software_001"],
    "reb_ey_erm_risk_governance": [
        "fact_bcbs239_001",
        "fact_three_lines_001",
        "fact_consulting_001",
        "fact_consulting_002",
    ],
}



def _required_unique_string_list(
    metric: dict[str, Any],
    *,
    field: str,
    locator: str,
) -> list[str]:
    value = metric.get(field)
    if not isinstance(value, list):
        raise ValueError(f"metric_outcome_materializer: {locator}.{field} must be a JSON list")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(
            f"metric_outcome_materializer: {locator}.{field} must contain only non-empty strings"
        )
    normalized = [item.strip() for item in value]
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"metric_outcome_materializer: {locator}.{field} contains duplicate IDs")
    return normalized


def discover_role_episode_bundle_files(
    repo_root: Path,
    *,
    bundles_dir: Path | None = None,
) -> list[Path]:
    """Return all ``*_role_episode_bundles.json`` under ``apps_rg/fact_inventory/``."""
    base = (
        Path(bundles_dir).resolve()
        if bundles_dir is not None
        else (apps_rg_package_root(repo_root) / "fact_inventory").resolve()
    )
    if not base.is_dir():
        return []
    return sorted(base.glob(ROLE_EPISODE_BUNDLE_GLOB))


def _metric_outcome_to_node_row(
    metric_id: str,
    metric: dict[str, Any],
    *,
    ts: str,
    origin_ref: str = "",
    build_run_id: str = "",
) -> dict[str, Any]:
    """Map a metric_outcome dict (from bundle JSON) to a graph_nodes row.

    ``approval_status`` from the bundle ('APPROVED_GRAPH_SSOT', etc.) maps to
    ``activation_status`` on the graph node so existing approval-status queries
    (filtered by node_type) keep their semantics within the metric_outcome surface.
    """
    label = (
        str(metric.get("metric") or "").strip() or str(metric.get("claim_text") or "").strip() or metric_id
    )
    description = str(metric.get("claim_text") or "").strip()
    approval = str(metric.get("approval_status") or "").strip()
    support = str(metric.get("support_level") or "").strip()
    ref = origin_ref or (
        f"{metric.get('bundle_bindings', [''])[0]}::{metric_id}"
        if metric.get("bundle_bindings")
        else metric_id
    )
    from apps_rg.fact_inventory.skills_graph.topology_normalization import (
        EMPLOYMENT_DATES_AND_TITLES,
        normalize_employment_id,
    )

    employer = str(metric.get("employer") or "").strip()
    if employer == "Unify":
        employer = "Unify Consulting"
    if not employer:
        emp_nid = normalize_employment_id(str(metric.get("employer_node_id") or "").strip())
        employer = str((EMPLOYMENT_DATES_AND_TITLES.get(emp_nid) or {}).get("employer") or "")
    is_quarantined = approval.upper() in ("QUARANTINED_UNVERIFIED_SYNTHETIC", "BLOCKED", "RETIRED")
    return {
        "node_id": metric_id,
        "node_type": "metric_outcome",
        "label": label,
        "description": description,
        "employer": employer,
        "activation_status": approval,
        "support_level": support,
        "confidence": "LOW" if is_quarantined else "",
        "confidence_score": 0.0 if is_quarantined else None,
        "confidence_tier": "LOW" if is_quarantined else "UNSCORED",
        "external_eligible": 0 if is_quarantined else (1 if bool(metric.get("approved")) else 0),
        "source_authority": "augmented_skills_graph",
        "origin_kind": "bundle_row",
        "origin_ref": ref,
        "source_refs_json": "[]",
        "authority_refs_json": "[]",
        "build_run_id": build_run_id,
        "created_at": ts,
        "updated_at": ts,
    }


def _metric_outcome_to_edge_rows(
    metric_id: str,
    metric: dict[str, Any],
    *,
    known_node_ids: set[str],
) -> list[dict[str, Any]]:
    """Emit edges from a metric_outcome to its bundle bindings, sections, employer.

    Bundle and section tokens are emitted as graph references; the caller
    hydrates those endpoints and enforces ``METRIC_OUTCOME_EDGE_SIGNATURES``.
    Employer edges remain conditional on an already-materialized employer.
    """
    edges: list[dict[str, Any]] = []
    raw_employer_node_id = str(metric.get("employer_node_id") or "").strip()
    employer_node_id = normalize_employment_id(raw_employer_node_id)
    bundle_bindings = metric.get("bundle_bindings") or []
    section_eligibility = metric.get("section_eligibility") or []
    approval_up = str(metric.get("approval_status") or "").strip().upper()
    is_quarantined = (
        not bool(metric.get("approved"))
        or approval_up in ("QUARANTINED_UNVERIFIED_SYNTHETIC", "BLOCKED", "RETIRED")
    )

    for bundle_id in bundle_bindings:
        bid = str(bundle_id or "").strip()
        if not bid:
            continue
        # Bundles use reb_* IDs and are first-class engagement nodes in Wave 3.
        edges.append(
            {
                "edge_id": f"edge_metric_outcome_anchors_bundle__{metric_id}__{bid}",
                "source_node_id": metric_id,
                "target_node_id": bid,
                "edge_family": "metric_outcome",
                "edge_type": "metric_outcome_anchors_bundle",
                "weight": 0.0 if is_quarantined else 1.0,
                "confidence": "LOW" if is_quarantined else "",
                "directional": 1,
                "evidence_status": "approved_graph_ssot"
                if approval_up == "APPROVED_GRAPH_SSOT"
                else ("quarantined_synthetic" if is_quarantined else ""),
                "section_fit": "",
                "source_authority": "augmented_skills_graph",
                "assertion_type": "METRIC_BINDING",
                "assertion_basis": "source_field_derivation",
                "origin_kind": "bundle_row",
                "origin_ref": f"{bid}::{metric_id}",
                "derivation_rule_id": "rule_bundle_metric_anchor",
                "canonical_assertion_text": f"Metric {metric_id} anchors bundle {bid}.",
                "lifecycle_disposition": "HELD_NON_ACTIVE_ENDPOINT" if is_quarantined else "ACTIVE_POLICY_GATED",
                "assertion_basis_refs": [f"bundle:{bid}"],
                "traversable": 0 if is_quarantined else 1,
            }
        )

    primary_bundle = str(bundle_bindings[0]).strip() if bundle_bindings else ""
    for section_ref in section_eligibility:
        raw_section_id = str(section_ref or "").strip()
        if not raw_section_id:
            continue
        section_id = normalize_section_id(raw_section_id)
        edges.append(
            {
                "edge_id": f"edge_metric_outcome_section_eligible__{metric_id}__{section_id}",
                "source_node_id": metric_id,
                "target_node_id": section_id,
                "edge_family": "metric_outcome",
                "edge_type": "metric_outcome_section_eligible",
                "weight": 1.0,
                "confidence": "",
                "directional": 1,
                "evidence_status": "",
                "section_fit": section_id,
                "source_authority": "augmented_skills_graph",
                "assertion_type": "POLICY_ELIGIBILITY",
                "assertion_basis": "policy_predicate",
                "origin_kind": "bundle_row",
                "origin_ref": f"{primary_bundle}::{metric_id}" if primary_bundle else f"{section_id}::{metric_id}",
                "derivation_rule_id": "rule_metric_section_eligibility",
                "canonical_assertion_text": f"Metric {metric_id} is eligible in section {section_id}.",
                "lifecycle_disposition": "ACTIVE_POLICY_GATED",
                "assertion_basis_refs": [f"section:{section_id}"],
                "traversable": 0,
            }
        )

    if employer_node_id and (employer_node_id in known_node_ids or raw_employer_node_id in known_node_ids):
        edges.append(
            {
                "edge_id": f"edge_metric_outcome_bound_to_employer__{metric_id}__{employer_node_id}",
                "source_node_id": metric_id,
                "target_node_id": employer_node_id,
                "edge_family": "metric_outcome",
                "edge_type": "metric_outcome_bound_to_employer",
                "weight": 0.0 if is_quarantined else 1.0,
                "confidence": "LOW" if is_quarantined else "",
                "directional": 1,
                "evidence_status": "quarantined_synthetic" if is_quarantined else "",
                "section_fit": "",
                "source_authority": "augmented_skills_graph",
                "assertion_type": "METRIC_BINDING",
                "assertion_basis": "source_field_derivation",
                "origin_kind": "bundle_row",
                "origin_ref": f"{employer_node_id}::{metric_id}",
                "derivation_rule_id": "rule_metric_employer_binding",
                "canonical_assertion_text": f"Metric {metric_id} bound to employer {employer_node_id}.",
                "lifecycle_disposition": "HELD_NON_ACTIVE_ENDPOINT" if is_quarantined else "ACTIVE_POLICY_GATED",
                "assertion_basis_refs": [f"employment:{employer_node_id}"],
                "traversable": 0 if is_quarantined else 1,
            }
        )

    return edges


def _is_quarantined(metric: dict[str, Any]) -> bool:
    approval = str(metric.get("approval_status") or "").strip().upper()
    return not bool(metric.get("approved")) or approval in ("QUARANTINED_UNVERIFIED_SYNTHETIC", "BLOCKED", "RETIRED")


def _proof_metric_edge(
    proof_id: str, metric_id: str, *, origin: str, quarantined: bool, rule_id: str = ""
) -> dict[str, Any]:
    """Return the edge from a fact or base resume bullet to a metric it proves."""
    is_bullet = proof_id.startswith("bul_")
    edge_type = "locked_bullet_has_metric_outcome" if is_bullet else "fact_has_metric_outcome"
    return {
        "edge_id": f"edge_{edge_type}__{proof_id}__{metric_id}",
        "source_node_id": proof_id,
        "target_node_id": metric_id,
        "edge_family": "fact_metric",
        "edge_type": edge_type,
        "weight": 0.0 if quarantined else 1.0,
        "confidence": "LOW" if quarantined else "HIGH",
        "directional": 1,
        "evidence_status": "quarantined_synthetic" if quarantined else "approved_graph_ssot",
        "section_fit": "ALL",
        "source_authority": "augmented_skills_graph",
        "assertion_type": "METRIC_BINDING",
        "assertion_basis": "source_field_derivation",
        "origin_kind": "bundle_row",
        "origin_ref": f"{origin}::{proof_id}->{metric_id}",
        "derivation_rule_id": rule_id or f"rule_{edge_type}",
        "canonical_assertion_text": (
            f"{'Locked bullet' if is_bullet else 'Fact'} {proof_id} has metric outcome {metric_id}."
        ),
        "lifecycle_disposition": "HELD_NON_ACTIVE_ENDPOINT" if quarantined else "ACTIVE_POLICY_GATED",
        "assertion_basis_refs": [f"fact:{proof_id}", f"metric:{metric_id}"],
        "traversable": 0 if quarantined else 1,
    }


def metric_backing_facts(rows: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """Return the ledger facts each metric record names as its source, from its own employer only.

    A fact that every metric of an employer names is boilerplate: it says which job, not which figure, so it is
    left out. Base resume bullets are left out too, because the resume does not decide whether a figure is true.
    """
    named: dict[str, list[str]] = {}
    by_job: dict[str, list[str]] = {}
    for mid, metric in rows.items():
        job = normalize_employment_id(str(metric.get("employer_node_id") or "").strip())
        by_job.setdefault(f"{job}|{metric.get('employer') or ''}", []).append(mid)
        refs = [str(ref).strip() for ref in metric.get("provenance_source_refs") or []]
        named[mid] = [r for r in dict.fromkeys(refs) if r.startswith("fact_") and fact_supports_employment(r, job)]
    for mids in by_job.values():
        if len(mids) > 1:
            boilerplate = set.intersection(*(set(named[mid]) for mid in mids))
            for mid in mids:
                named[mid] = [r for r in named[mid] if r not in boilerplate]
    return {mid: refs for mid, refs in named.items() if refs}


def load_metric_outcome_rows_from_bundles(
    repo_root: Path,
    *,
    bundles_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Discover all role_episode_bundle JSONs and return ``{metric_id: metric_dict}``.

    Bundle file employer is carried onto each metric row as ``employer_node_id``
    so edge materialization can bind metrics to the employer node.

    Later bundle files do not silently overwrite earlier ones — a metric ID
    declared in two bundles raises ``ValueError`` (provenance conflict).
    """
    out: dict[str, dict[str, Any]] = {}
    for path in discover_role_episode_bundle_files(repo_root, bundles_dir=bundles_dir):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"metric_outcome_materializer: failed to read {path.name}: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"metric_outcome_materializer: {path.name} root must be a JSON object")
        raw_employer_node_id = payload.get("employer_node_id")
        if raw_employer_node_id is not None and not isinstance(raw_employer_node_id, str):
            raise ValueError(f"metric_outcome_materializer: {path.name}.employer_node_id must be a string")
        employer_node_id = str(raw_employer_node_id or "").strip()
        nodes = payload.get("metric_outcome_nodes")
        if not isinstance(nodes, dict):
            raise ValueError(
                f"metric_outcome_materializer: {path.name}.metric_outcome_nodes must be a JSON object"
            )
        for metric_id, metric in nodes.items():
            if not isinstance(metric_id, str) or not metric_id.strip():
                raise ValueError(
                    f"metric_outcome_materializer: {path.name} contains a blank or non-string metric ID"
                )
            mid = metric_id.strip()
            if not isinstance(metric, dict):
                raise ValueError(
                    f"metric_outcome_materializer: {path.name}.metric_outcome_nodes[{mid!r}] "
                    "must be a JSON object"
                )
            if mid in out:
                raise ValueError(
                    f"metric_outcome_materializer: duplicate metric_id {mid!r} "
                    f"in {path.name} (already present from earlier bundle); "
                    "metric IDs must be unique across role_episode_bundle files."
                )
            merged = dict(metric)
            declared_metric_id = merged.get("metric_outcome_id")
            if declared_metric_id is not None and declared_metric_id != mid:
                raise ValueError(
                    f"metric_outcome_materializer: {path.name}.metric_outcome_nodes[{mid!r}] "
                    "metric_outcome_id must match its registry key"
                )
            metric_employer_node_id = merged.get("employer_node_id")
            if metric_employer_node_id is not None and not isinstance(metric_employer_node_id, str):
                raise ValueError(
                    f"metric_outcome_materializer: {path.name}.metric_outcome_nodes[{mid!r}] "
                    "employer_node_id must be a string"
                )
            locator = f"{path.name}.metric_outcome_nodes[{mid!r}]"
            merged["bundle_bindings"] = _required_unique_string_list(
                merged,
                field="bundle_bindings",
                locator=locator,
            )
            merged["section_eligibility"] = _required_unique_string_list(
                merged,
                field="section_eligibility",
                locator=locator,
            )
            if employer_node_id and "employer_node_id" not in merged:
                merged["employer_node_id"] = employer_node_id
            out[mid] = merged
    return out


def metric_outcome_node_and_edge_rows(
    repo_root: Path,
    *,
    ts: str,
    known_node_ids: set[str],
    build_run_id: str = "",
    blocked_skill_ids: set[str] | frozenset[str] | None = None,
    bundles_dir: Path | None = None,
    ledger_payload: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(node_rows, edge_rows)`` for all metric_outcome materialization.

    ``known_node_ids`` is the set of node IDs already present in the
    materialization (skills, employers, sections, etc.); employer edges are
    skipped if the employer node is not yet known. Section node IDs are
    intentionally permitted as targets even if missing (they are materialized
    by other code paths and may not be in known_node_ids at the time of
    this call).
    """
    rows = load_metric_outcome_rows_from_bundles(repo_root, bundles_dir=bundles_dir)
    node_rows: list[dict[str, Any]] = []
    edge_rows: list[dict[str, Any]] = []
    for mid, metric in rows.items():
        node_rows.append(_metric_outcome_to_node_row(mid, metric, ts=ts, build_run_id=build_run_id))
        edge_rows.extend(_metric_outcome_to_edge_rows(mid, metric, known_node_ids=known_node_ids))

    # Discover skill_fact_pairs and blocked_skills for proof-chain enforcement (W2)
    ledger_path = repo_root / "src/apps_rg/fact_inventory/master_skills_arsenal_ledger.json"
    if not ledger_path.is_file():
        ledger_path = repo_root / "resume_graph_engine/src/apps_rg/fact_inventory/master_skills_arsenal_ledger.json"
    skill_fact_pairs: set[tuple[str, str]] = set()
    effective_blocked_skill_ids: set[str] = set(blocked_skill_ids or ())
    skill_redirect_map: dict[str, str] = {}
    ledger_data: dict[str, Any] | None = ledger_payload
    if ledger_data is None and ledger_path.is_file():
        try:
            ledger_data = json.loads(ledger_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            ledger_data = None
    if isinstance(ledger_data, dict):
        try:
            for red in ledger_data.get("_graph_hygiene_redirects") or []:
                if isinstance(red, dict) and red.get("retired_node_id") and red.get("survivor_node_id"):
                    skill_redirect_map[str(red["retired_node_id"])] = str(red["survivor_node_id"])
            for l in ledger_data.get("skill_fact_links", []):
                skill_fact_pairs.add((str(l.get("skill_id")), str(l.get("fact_id"))))
            for e in ledger_data.get("graph_edges", []):
                if e.get("edge_type") == "skill_supported_by_fact":
                    skill_fact_pairs.add((str(e.get("source_node_id")), str(e.get("target_node_id"))))
            for item in (
                ledger_data.get("skills", [])
                + ledger_data.get("skill_rows", [])
                + ledger_data.get("graph_nodes", [])
            ):
                sid = item.get("skill_id") or item.get("node_id")
                if not sid:
                    continue
                if str(item.get("operator_hygiene_decision") or "").strip().upper() == "PROMOTE_EXTERNAL":
                    continue
                is_blocked_val = any(
                    str(item.get(k, "")).upper() in ("BLOCKED", "DO_NOT_PROMOTE")
                    for k in (
                        "confidence",
                        "activation_status",
                        "confidence_grade",
                        "confidence_grade_derived",
                        "support_level",
                    )
                )
                is_internal_only = (
                    str(item.get("visibility_rule") or "").strip().lower() == "never_external"
                    or str(item.get("support_level") or "").strip().upper() in ("INTERNAL_ONLY", "REPO_EVIDENCE_PORTFOLIO")
                    or str(item.get("operator_hold_mode") or "").strip().upper() in ("INTERNAL_ONLY", "PORTFOLIO_ONLY", "RETIRED")
                )
                if is_blocked_val or is_internal_only:
                    effective_blocked_skill_ids.add(str(sid))
        except (TypeError, ValueError):
            pass

    def _resolve_skill_redirect(raw_sid: str) -> str:
        seen: set[str] = set()
        cur = raw_sid
        while cur in skill_redirect_map and cur not in seen:
            seen.add(cur)
            cur = skill_redirect_map[cur]
        return cur

    # The facts a metric record names as its source come first: deduplication keeps the first edge for a pair,
    # so a fact the role episode also lists stays marked as this figure's own proof.
    for mid, fids in sorted(metric_backing_facts(rows).items()):
        edge_rows.extend(
            _proof_metric_edge(
                fid,
                mid,
                origin=str((rows[mid].get("bundle_bindings") or [mid])[0]),
                quarantined=_is_quarantined(rows[mid]),
                rule_id=BACKING_FACT_RULE_ID,
            )
            for fid in fids
        )

    # Multi-hop metric outcomes: link bundle facts and skills to candidate metrics
    for path in discover_role_episode_bundle_files(repo_root, bundles_dir=bundles_dir):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        bundles = payload.get("bundles") or []
        for bundle in bundles:
            if not isinstance(bundle, dict):
                continue
            mids = bundle.get("linked_metric_outcome_ids") or []
            fids = bundle.get("linked_source_fact_ids") or []
            sids = bundle.get("graph_skill_node_ids") or []
            reb_id = str(bundle.get("role_episode_bundle_id") or path.stem).strip()
            bundle_emp = normalize_employment_id(str(payload.get("employer_node_id") or "").strip())
            resolved_fids: list[str] = []
            for fid in fids:
                fid_s = str(fid).strip()
                if not fid_s:
                    continue
                if fid_s.startswith("exp_") or fid_s.startswith("employment_"):
                    repointed = EY_BUNDLE_FACTS_MAP.get(reb_id)
                    if repointed:
                        resolved_fids.extend(repointed)
                    else:
                        emp_facts = [f for f, emp in FACT_TO_EMPLOYMENT_MAP.items() if emp == bundle_emp]
                        resolved_fids.extend(emp_facts[:2])
                else:
                    resolved_fids.append(fid_s)

            for mid in mids:
                mid_s = str(mid).strip()
                if not mid_s or mid_s not in rows:
                    continue
                is_metric_quarantined = _is_quarantined(rows[mid_s])
                for fid_s in resolved_fids:
                    if bundle_emp and not fact_supports_employment(fid_s, bundle_emp):
                        continue
                    edge_rows.append(
                        _proof_metric_edge(fid_s, mid_s, origin=reb_id, quarantined=is_metric_quarantined)
                    )
                if is_metric_quarantined:
                    continue
                for sid in sids:
                    sid_s = _resolve_skill_redirect(str(sid).strip())
                    if not sid_s or sid_s in effective_blocked_skill_ids:
                        continue
                    # Proof chain verification: find connecting facts in bundle that sid supports
                    connecting_facts = [
                        str(fid).strip()
                        for fid in resolved_fids
                        if str(fid).strip()
                        and (sid_s, str(fid).strip()) in skill_fact_pairs
                        and (not bundle_emp or fact_supports_employment(str(fid).strip(), bundle_emp))
                    ]
                    if not connecting_facts:
                        # Drop unproven bundle co-occurrence edges per Wave 2 HITL decision
                        continue
                    edge_rows.append(
                        {
                            "edge_id": f"edge_skill_surfaces_metric_outcome__{sid_s}__{mid_s}",
                            "source_node_id": sid_s,
                            "target_node_id": mid_s,
                            "edge_family": "skill_metric",
                            "edge_type": "skill_surfaces_metric_outcome",
                            "weight": 1.0,
                            "confidence": "HIGH",
                            "directional": 1,
                            "evidence_status": "approved_graph_ssot",
                            "section_fit": "ALL",
                            "source_authority": "augmented_skills_graph",
                            "assertion_type": "METRIC_BINDING",
                            "assertion_basis": "source_field_derivation",
                            "origin_kind": "bundle_row",
                            "origin_ref": f"{reb_id}::{sid_s}->{mid_s}",
                            "derivation_rule_id": "rule_skill_surfaces_metric_outcome",
                            "canonical_assertion_text": f"Skill {sid_s} surfaces metric outcome {mid_s}.",
                            "lifecycle_disposition": "ACTIVE_POLICY_GATED",
                            "assertion_basis_refs": [f"skill:{sid_s}", f"metric:{mid_s}"]
                            + [f"fact:{cf}" for cf in connecting_facts],
                            "traversable": 1,
                        }
                    )

    # Explicit operator-wired linked_skill_ids on metric_outcome_nodes (CLUSTER-03)
    metric_facts_map: dict[str, set[str]] = {}
    for er in edge_rows:
        if er.get("edge_type") in ("fact_has_metric_outcome", "locked_bullet_has_metric_outcome"):
            metric_facts_map.setdefault(str(er["target_node_id"]), set()).add(str(er["source_node_id"]))
    for mid_s, metric_row in sorted(rows.items()):
        explicit_skills = metric_row.get("linked_skill_ids") or []
        if not isinstance(explicit_skills, list) or not explicit_skills:
            continue
        metric_approval = str(metric_row.get("approval_status") or "").strip().upper()
        if (
            not bool(metric_row.get("approved"))
            or metric_approval in ("QUARANTINED_UNVERIFIED_SYNTHETIC", "BLOCKED", "RETIRED")
        ):
            continue
        primary_reb = (
            str((metric_row.get("bundle_bindings") or [""])[0]).strip() or mid_s
        )
        m_facts = metric_facts_map.get(mid_s, set())
        for sid in explicit_skills:
            sid_s = _resolve_skill_redirect(str(sid).strip())
            if not sid_s or sid_s not in known_node_ids or sid_s in effective_blocked_skill_ids:
                continue
            shared_facts = sorted(
                fid for (sk, fid) in skill_fact_pairs if sk == sid_s and (not m_facts or fid in m_facts)
            )
            if not shared_facts:
                # Enforce AC2.4: never emit skill_surfaces_metric_outcome without a matching skill->fact->metric chain
                continue
            edge_rows.append(
                {
                    "edge_id": f"edge_skill_surfaces_metric_outcome__{sid_s}__{mid_s}",
                    "source_node_id": sid_s,
                    "target_node_id": mid_s,
                    "edge_family": "skill_metric",
                    "edge_type": "skill_surfaces_metric_outcome",
                    "weight": 1.0,
                    "confidence": "HIGH",
                    "directional": 1,
                    "evidence_status": "approved_graph_ssot",
                    "section_fit": "ALL",
                    "source_authority": "augmented_skills_graph",
                    "assertion_type": "METRIC_BINDING",
                    "assertion_basis": "source_field_derivation",
                    "origin_kind": "bundle_row",
                    "origin_ref": f"{primary_reb}::{sid_s}->{mid_s}",
                    "derivation_rule_id": "rule_skill_surfaces_metric_outcome",
                    "canonical_assertion_text": f"Skill {sid_s} surfaces metric outcome {mid_s}.",
                    "lifecycle_disposition": "ACTIVE_POLICY_GATED",
                    "assertion_basis_refs": [f"skill:{sid_s}", f"metric:{mid_s}"]
                    + [f"fact:{cf}" for cf in shared_facts],
                    "traversable": 1,
                }
            )

    # Deduplicate edge_rows by edge_id and endpoint signature tuple
    seen_edge_ids: set[str] = set()
    seen_endpoints: set[tuple[str, str, str]] = set()
    unique_edge_rows: list[dict[str, Any]] = []
    for edge in edge_rows:
        eid = str(edge["edge_id"])
        ep = (str(edge["source_node_id"]), str(edge["target_node_id"]), str(edge["edge_type"]))
        if eid not in seen_edge_ids and ep not in seen_endpoints:
            seen_edge_ids.add(eid)
            seen_endpoints.add(ep)
            unique_edge_rows.append(edge)

    return node_rows, unique_edge_rows


def resolve_metric_outcome_graph_node(conn: Any, metric_id: str) -> dict[str, Any] | None:
    """Look up a materialized metric_outcome graph_node row.

    Returns the row dict if present, ``None`` if not materialized. Callers MUST
    treat ``None`` as a fail-closed condition (``MISSING_GRAPH_PATH`` or
    ``BLOCKED_METRIC_OUTCOME_UNRESOLVED``) per the plan's No Silent Fallback Rule.

    This is the W2.0 resolver consumers will adopt in W2.2 — see
    ``role_episode_metric_registry.py`` and ``ibm_bullets_x2.py`` for the
    migration sites.
    """
    mid = str(metric_id or "").strip()
    if not mid:
        return None
    cur = conn.cursor()
    cur.execute(
        "SELECT node_id, node_type, label, description, activation_status, "
        "support_level, confidence, external_eligible, source_authority "
        "FROM graph_nodes WHERE node_id = ? AND node_type = 'metric_outcome'",
        (mid,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return {
        "node_id": row[0],
        "node_type": row[1],
        "label": row[2],
        "description": row[3],
        "activation_status": row[4],
        "support_level": row[5],
        "confidence": row[6],
        "external_eligible": int(row[7]),
        "source_authority": row[8],
    }


__all__ = [
    "METRIC_OUTCOME_EDGE_SIGNATURES",
    "METRIC_OUTCOME_EDGE_TYPES",
    "ROLE_EPISODE_BUNDLE_GLOB",
    "discover_role_episode_bundle_files",
    "load_metric_outcome_rows_from_bundles",
    "metric_backing_facts",
    "metric_outcome_node_and_edge_rows",
    "resolve_metric_outcome_graph_node",
]
