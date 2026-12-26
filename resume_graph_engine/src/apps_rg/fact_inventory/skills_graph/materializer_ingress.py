"""Ingress stage for skills graph materialization: nodes, edges, promotions."""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

from apps_rg.fact_inventory.augmented_skills_graph import (
    graph_version_from_payload,
    load_augmented_skills_graph,
)
from apps_rg.fact_inventory.master_skills_arsenal_ledger import (
    REGISTERED_GRAPH_EDGE_SIGNATURES,
    default_arsenal_ledger_path,
    derive_registered_graph_endpoint_types as _orig_derive_registered_graph_endpoint_types,
    skill_row_eligible_for_external_claim,
    validate_arsenal_ledger_shape,
)
from apps_rg.fact_inventory.metric_outcome_materializer import (
    metric_outcome_node_and_edge_rows,
)
from apps_rg.fact_inventory.track_weighted_graph_expansion import (
    ROLE_FAMILY_TRACK_WEIGHTS,
    SENIOR_ROLE_TAXONOMY_IDS,
)
from .schema import (
    CANONICAL_NODE_TYPES,
    EMPLOYMENT_PHASES,
    EPOCH_ORDINAL,
)
from .constants import (
    FORBIDDEN_SKILL_NODE_IDS,
    NON_PROMOTE_ACTIVATION,
    canonical_career_epoch_and_ordinal,
    project_registered_graph_node_type,
    projected_graph_edge_signature_report,
    projected_registered_graph_edge_signatures,
)
from .storage import (
    _repo_root,
    _require_sidecar_free_atomic_target,
    _sha256_hex,
    _utc_now,
    default_graph_sqlite_path,
)
from .classification import (
    _is_skill_id,
    infer_node_type_from_id,
    resolve_node_type,
)
from .promotions import (
    build_skill_rows_by_id,
    confidence_grade_for_skill_row,
    has_valid_human_confirmed_archive_promotion,
    load_candidate_fact_promotion_registry,
    promote_operator_confirmed_skill_rows,
)
from .lineage import (
    build_inputs_from_manifest,
    compute_input_manifest,
    generate_build_run_id,
    get_git_commit,
)
from .edge_assertion import (
    SEMANTIC_CONTRACT_VERSION_V2,
    finalize_and_harden_edge_rows,
    load_edge_semantic_contract_v2,
)
from .edge_evidence import compute_node_confidence
from .type_registry import is_edge_traversable
from .topology import (
    CANONICAL_EMPLOYMENT_EPOCHS,
    EMPLOYMENT_DATES_AND_TITLES,
    apply_topology_enhancements,
    normalize_employment_id,
    normalize_section_id,
    split_polymorphic_edge,
)
from .graph_builder import (
    _confidence_from_node,
    _dedupe_edge_rows,
    _ensure_fact_node,
    _ensure_policy_nodes,
    _executive_summary_eligibility,
    _parse_section_id,
    _redirect_edge_source,
    _skill_external_eligible,
    process_edge_section_eligibility,
)

def _get_derive_registered_graph_endpoint_types():
    facade = sys.modules.get("apps_rg.fact_inventory.augmented_skills_graph_sqlite")
    return getattr(facade, "derive_registered_graph_endpoint_types", _orig_derive_registered_graph_endpoint_types)

def run_materializer_ingress(
    *,
    graph: dict[str, Any] | None = None,
    repo_root: Path | None = None,
    db_path: Path | None = None,
    json_source_path: Path | None = None,
    bundles_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute materializer ingress: parse payload, assemble nodes, edges, promotions."""
    derive_registered_graph_endpoint_types = _get_derive_registered_graph_endpoint_types()
    root = repo_root or _repo_root()
    out_path = db_path or default_graph_sqlite_path(root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _require_sidecar_free_atomic_target(out_path)
    if graph is not None:
        payload = graph
    elif json_source_path is not None and Path(json_source_path).is_file():
        payload = json.loads(Path(json_source_path).read_text(encoding="utf-8"))
    else:
        payload = load_augmented_skills_graph(repo_root=root)
    validate_arsenal_ledger_shape(payload)
    src_path = json_source_path or default_arsenal_ledger_path(root)
    ledger_hash = _sha256_hex(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    gver = graph_version_from_payload(payload)
    ts = _utc_now()
    skill_rows_by_id = promote_operator_confirmed_skill_rows(build_skill_rows_by_id(payload))
    registered_endpoint_types = derive_registered_graph_endpoint_types(payload)
    candidate_registry = load_candidate_fact_promotion_registry(root)
    input_manifest = compute_input_manifest(root)
    input_manifest_digest = input_manifest["input_manifest_digest"]
    build_run_id = generate_build_run_id(ts, input_manifest_digest)
    builder_git_commit = get_git_commit(root)
    build_inputs = build_inputs_from_manifest(build_run_id, input_manifest)
    semantic_contract_v2 = load_edge_semantic_contract_v2(root)

    employment_table = dict(EMPLOYMENT_DATES_AND_TITLES.items())  # one read of the resume for this step
    node_rows: dict[str, dict[str, Any]] = {}
    for raw in payload.get("graph_nodes") or []:
        if not isinstance(raw, dict):
            continue
        nid = str(raw.get("node_id") or "").strip()
        if not nid or nid in FORBIDDEN_SKILL_NODE_IDS:
            continue
        nid = normalize_employment_id(nid)
        if nid.startswith("section:") or nid.startswith("section_"):
            nid = normalize_section_id(nid)
        ntype = resolve_node_type(nid, str(raw.get("node_type") or ""))
        skill_row = skill_rows_by_id.get(nid) if ntype == "skill" else None
        epoch = ""
        ordinal = None
        act_status = str((skill_row.get("activation_status") if skill_row else None) or raw.get("activation_status") or "")
        sup_level = str((skill_row.get("support_level") if skill_row else None) or raw.get("support_level") or "")
        conf = (
            confidence_grade_for_skill_row(skill_row, candidate_registry=candidate_registry)
            if skill_row
            else _confidence_from_node(raw, candidate_registry=candidate_registry)
        )
        if ntype == "career_epoch":
            epoch = nid
            ordinal = EPOCH_ORDINAL.get(nid)
            act_status = "ACTIVE"
            conf = "HIGH"
        elif ntype == "employment":
            phases = EMPLOYMENT_PHASES.get(nid)
            ordinal = phases[0] if phases else None
            epoch = CANONICAL_EMPLOYMENT_EPOCHS.get(nid, epoch)
        elif ntype == "skill":
            raw_epoch = skill_row.get("career_epoch") if skill_row else raw.get("career_epoch")
            epoch, ordinal = canonical_career_epoch_and_ordinal(nid, raw_epoch)
        else:
            epoch = str(raw.get("career_epoch") or "")
            ordinal = raw.get("phase_ordinal")

        score, tier, updated_act = compute_node_confidence(
            {
                "node_id": nid,
                "node_type": ntype,
                "confidence": conf,
                "activation_status": act_status,
                "support_level": sup_level,
            },
            skill_row=skill_row,
        )
        if updated_act:
            act_status = updated_act

        src_refs: list[str] = [str(r).strip() for r in (raw.get("source_refs") or []) if str(r).strip()]
        if skill_row:
            for r in list(skill_row.get("source_resume_files") or []) + list(skill_row.get("fact_id_links") or []):
                rs = str(r).strip()
                if rs and rs not in src_refs:
                    src_refs.append(rs)
        if not src_refs:
            src_refs = [f"ledger_node:{nid}"]
        auth_refs: list[str] = [f"ledger:{nid}"]
        ext_policy = (skill_row.get("external_claim_policy") if skill_row else None) or raw.get("external_claim_policy")
        if ext_policy:
            auth_refs.append(f"policy:{ext_policy}")
        if sup_level:
            auth_refs.append(f"support:{sup_level}")

        node_rows[nid] = {
            "node_id": nid,
            "node_type": ntype,
            "label": str(raw.get("label") or nid),
            "description": str(raw.get("description") or ""),
            "activation_status": act_status,
            "support_level": sup_level,
            "confidence": tier if conf == "BLOCKED" else conf,
            "confidence_score": score,
            "confidence_tier": tier,
            "external_eligible": 1 if ntype == "fact" and act_status not in NON_PROMOTE_ACTIVATION else 0,
            "career_epoch": epoch,
            "phase_ordinal": ordinal,
            "source_authority": "augmented_skills_graph",
            "origin_kind": "ledger_node",
            "origin_ref": str(raw.get("node_id") or nid).strip(),
            "source_refs_json": json.dumps(src_refs),
            "authority_refs_json": json.dumps(auth_refs),
            "created_at": ts,
            "updated_at": ts,
        }
        if ntype == "employment" and nid in employment_table:
            node_rows[nid].update(employment_table[nid])

    _ensure_policy_nodes(node_rows, payload, ts=ts)

    # The indexing stage also synthesizes profiles for senior role families the ledger does not list;
    # their skill weights need an anchor node too (topology invariant I11b).
    for profile_key in dict.fromkeys(
        [
            *(payload.get("role_family_projection_profiles") or {}),
            *(key for key in ROLE_FAMILY_TRACK_WEIGHTS if key in SENIOR_ROLE_TAXONOMY_IDS),
        ]
    ):
        if profile_key in node_rows:
            continue
        node_rows[profile_key] = {
            "node_id": profile_key,
            "node_type": "role_family",
            "label": profile_key,
            "description": "Role family projection profile anchor",
            "activation_status": "ACTIVE",
            "support_level": "PROJECTION",
            "confidence": "",
            "external_eligible": 0,
            "career_epoch": "",
            "phase_ordinal": None,
            "source_authority": "augmented_skills_graph",
            "created_at": ts,
            "updated_at": ts,
        }

    edge_by_id: dict[str, dict[str, Any]] = {}
    section_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    skill_fact_rows: list[dict[str, Any]] = []
    skill_bullet_link_counts: dict[str, int] = {}
    skill_edge_fact_counts: dict[str, int] = {}

    for raw in payload.get("graph_edges") or []:
        if not isinstance(raw, dict):
            continue
        eid = str(raw.get("edge_id") or "").strip()
        src = normalize_employment_id(_redirect_edge_source(str(raw.get("source_node_id") or raw.get("source") or "").strip()))
        tgt = normalize_employment_id(str(raw.get("target_node_id") or raw.get("target") or "").strip())
        if src.startswith("section:") or src.startswith("section_"):
            src = normalize_section_id(src)
        if tgt.startswith("section:") or tgt.startswith("section_"):
            tgt = normalize_section_id(tgt)
        et = str(raw.get("edge_type") or "").strip()
        if not eid or not src or not tgt or not et:
            continue
        if src in FORBIDDEN_SKILL_NODE_IDS:
            continue

        def _ensure_endpoint(endpoint_id: str) -> None:
            eid_s = normalize_employment_id(str(endpoint_id or "").strip())
            if eid_s.startswith("section:") or eid_s.startswith("section_"):
                eid_s = normalize_section_id(eid_s)
            if not eid_s or eid_s in node_rows or eid_s in FORBIDDEN_SKILL_NODE_IDS:
                return
            skill_row = skill_rows_by_id.get(eid_s)
            registered_raw_type = registered_endpoint_types.get(eid_s)
            if registered_raw_type == "__type_conflict__":
                raise ValueError(
                    f"registered graph endpoint has conflicting canonical types: endpoint_id={eid_s}"
                )
            ntype = resolve_node_type(
                eid_s,
                ("skill" if skill_row else registered_raw_type or infer_node_type_from_id(eid_s)),
            )
            epoch = ""
            ordinal = None
            act_status = str(skill_row.get("activation_status") if skill_row else "")
            conf = _confidence_from_node({}, skill_row=skill_row) if skill_row else ""
            if ntype == "career_epoch":
                epoch = eid_s
                ordinal = EPOCH_ORDINAL.get(eid_s)
                act_status = "ACTIVE"
                conf = "HIGH"
            elif ntype == "employment":
                phases = EMPLOYMENT_PHASES.get(eid_s)
                ordinal = phases[0] if phases else None
                epoch = CANONICAL_EMPLOYMENT_EPOCHS.get(eid_s, "")
            elif ntype == "skill":
                raw_epoch = skill_row.get("career_epoch") if skill_row else ""
                epoch, ordinal = canonical_career_epoch_and_ordinal(eid_s, raw_epoch)

            score, tier, updated_act = compute_node_confidence(
                {
                    "node_id": eid_s,
                    "node_type": ntype,
                    "confidence": conf,
                    "activation_status": act_status,
                    "support_level": str(skill_row.get("support_level") if skill_row else ""),
                },
                skill_row=skill_row,
            )
            if updated_act:
                act_status = updated_act

            node_rows[eid_s] = {
                "node_id": eid_s,
                "node_type": ntype,
                "label": str(skill_row.get("capability") if skill_row else eid_s),
                "description": "",
                "activation_status": act_status,
                "support_level": str(skill_row.get("support_level") if skill_row else ""),
                "confidence": tier if conf == "BLOCKED" else conf,
                "confidence_score": score,
                "confidence_tier": tier,
                "external_eligible": 0,
                "career_epoch": epoch,
                "phase_ordinal": ordinal,
                "source_authority": "augmented_skills_graph",
                "origin_kind": "derived_projection",
                "origin_ref": eid_s,
                "created_at": ts,
                "updated_at": ts,
            }
            if ntype == "employment" and eid_s in employment_table:
                node_rows[eid_s].update(employment_table[eid_s])

        _ensure_endpoint(src)
        _ensure_endpoint(tgt)
        src_type = str(node_rows.get(src, {}).get("node_type") or "")
        tgt_type = str(node_rows.get(tgt, {}).get("node_type") or "")
        et = split_polymorphic_edge(raw, src_type, tgt_type)
        if et == "epoch_contains_skill":
            src = str(node_rows.get(tgt, {}).get("career_epoch") or src)
        raw_weight = raw.get("weight")
        weight = 1.0 if raw_weight is None else float(raw_weight)
        edge_conf = ""
        edge_rationale = str(raw.get("rationale") or "")
        edge_claim_policy = str(raw.get("external_claim_policy") or "")
        if et == "epoch_contains_skill":
            edge_rationale = str(raw.get("rationale") or f"The career epoch {src} contains skill {tgt}.")
            edge_claim_policy = str(raw.get("external_claim_policy") or "skill_projection_not_proof")

        if et == "skill_external_claim_eligible":
            # AC2.5: 0 BLOCKED skills carry skill_external_claim_eligible
            s_grade = str(skill_rows_by_id.get(src, {}).get("confidence_grade") or "").upper()
            s_act = str(node_rows.get(src, {}).get("activation_status") or "").upper()
            if s_grade == "BLOCKED" or s_act == "BLOCKED":
                continue

        edge_by_id[eid] = {
            "edge_id": eid,
            "source_node_id": src,
            "target_node_id": tgt,
            "edge_family": str(raw.get("bridge_edge_family") or ""),
            "edge_type": et,
            "weight": weight,
            "confidence": edge_conf,
            "directional": 1 if str(raw.get("direction") or "forward") != "bidirectional" else 0,
            "evidence_status": str(raw.get("validation_status") or ""),
            "section_fit": normalize_section_id(tgt) if (tgt.startswith("section_") or tgt.startswith("section:")) else "",
            "source_authority": "augmented_skills_graph",
            "rationale": edge_rationale,
            "projection_behavior": str(raw.get("projection_behavior") or ""),
            "external_claim_policy": edge_claim_policy,
            "validation_status": str(raw.get("validation_status") or ""),
            "edge_note": str(raw.get("edge_note") or raw.get("note") or ""),
            "operator_note": str(raw.get("operator_note") or ""),
            "business_story": str(raw.get("business_story") or ""),
            "technical_story": str(raw.get("technical_story") or ""),
            "traversable": is_edge_traversable(et),
        }
        edge_row = edge_by_id[eid]
        et = edge_row["edge_type"]
        if et == "skill_supported_by_locked_bullet":
            skill_bullet_link_counts[src] = skill_bullet_link_counts.get(src, 0) + 1
        elif et == "skill_supported_by_fact":
            skill_edge_fact_counts[src] = skill_edge_fact_counts.get(src, 0) + 1

        def _upsert_section(row: dict[str, Any]) -> None:
            sec_norm = normalize_section_id(str(row["section_id"]))
            row["section_id"] = sec_norm
            key = (str(row["node_id"]), sec_norm)
            prior = section_by_key.get(key)
            if prior is None:
                section_by_key[key] = row
                return
            if int(row.get("allowed") or 0) == 0:
                section_by_key[key] = row
            elif int(prior.get("allowed") or 0) == 0:
                return
            section_by_key[key] = row

        process_edge_section_eligibility(
            et=et,
            src=src,
            tgt=tgt,
            eid=eid,
            raw=raw,
            skill_rows_by_id=skill_rows_by_id,
            upsert_fn=_upsert_section,
        )

    skill_link_counts: dict[str, int] = {}
    for sid, row in skill_rows_by_id.items():
        if sid in FORBIDDEN_SKILL_NODE_IDS:
            continue
        epoch, ordinal = canonical_career_epoch_and_ordinal(sid, row.get("career_epoch"))
        if sid not in node_rows:
            node_rows[sid] = {
                "node_id": sid,
                "node_type": "skill",
                "label": str(row.get("capability") or sid),
                "description": "",
                "activation_status": str(row.get("activation_status") or ""),
                "support_level": str(row.get("support_level") or ""),
                "confidence": _confidence_from_node(row, skill_row=row),
                "external_eligible": 0,
                "career_epoch": epoch,
                "phase_ordinal": ordinal,
                "source_authority": "augmented_skills_graph",
                "created_at": ts,
                "updated_at": ts,
            }
        for fid in row.get("fact_id_links") or []:
            fid_s = str(fid).strip()
            if not fid_s or _is_skill_id(fid_s):
                continue
            fid_s = normalize_employment_id(fid_s)
            _ensure_fact_node(node_rows, fid_s, ts=ts, candidate_registry=candidate_registry)
            skill_link_counts[sid] = skill_link_counts.get(sid, 0) + 1
            claim_ok = _skill_external_eligible(row, has_fact_link=True)
            skill_fact_rows.append(
                {
                    "skill_id": sid,
                    "fact_id": fid_s,
                    "support_level": str(row.get("support_level") or ""),
                    "claim_eligibility": 1 if claim_ok else 0,
                    "source_trace": json.dumps(list(row.get("source_resume_files") or [])[:3]),
                    "archive_trace": "",
                    "human_confirmed": (
                        1
                        if row.get("user_confirmed") or has_valid_human_confirmed_archive_promotion(row)
                        else 0
                    ),
                    "external_eligible": 1 if claim_ok else 0,
                }
            )

    from .topology_normalization import (
        FACT_TO_EMPLOYMENT_MAP,
        MULTI_EMPLOYMENT_FACTS_MAP,
    )
    from apps_rg.repository_layout import resolve_apps_rg_path

    retired_tradersense_facts = frozenset({"fact_quant_hpc_002", "fact_partnerships_gtm_005"})
    for fid_map in sorted(FACT_TO_EMPLOYMENT_MAP):
        if fid_map in retired_tradersense_facts:
            continue
        _ensure_fact_node(node_rows, fid_map, ts=ts, candidate_registry=candidate_registry)

    # Materialize verified base-resume credentials and education nodes (Wave 1)
    _CREDENTIAL_PILLAR_BINDINGS: dict[str, tuple[str, ...]] = {
        "cert_fsa_001": (
            "pillar_actuarial_foundation",
            "pillar_capital_modeling",
            "pillar_enterprise_risk_controls",
            "pillar_regulatory_governance",
        ),
        "cert_aws_sa_pro_001": (
            "pillar_cloud_data_aws",
            "pillar_applied_ai_partner_architecture",
        ),
        "cert_aws_cml_001": (
            "pillar_agentic_ai_platforms",
            "pillar_cloud_data_aws",
        ),
        "edu_columbia_ms_001": (
            "pillar_actuarial_foundation",
            "pillar_risk_management",
        ),
        "edu_brown_ba_001": ("pillar_actuarial_foundation",),
    }
    base_resume_path = resolve_apps_rg_path(root, "resume", "base", "amit_ayer_base_resume_v1.json")
    base_resume_rel = (
        str(base_resume_path.relative_to(root))
        if base_resume_path.is_file() and base_resume_path.is_relative_to(root)
        else "resume_graph_engine/src/apps_rg/resume/base/amit_ayer_base_resume_v1.json"
    )
    if base_resume_path.is_file():
        try:
            br_payload = json.loads(base_resume_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            br_payload = {}
        br_facts = br_payload.get("facts") if isinstance(br_payload, dict) else {}
        if isinstance(br_facts, dict):
            cred_entries: list[tuple[str, str, str, str]] = []
            for c_item in br_facts.get("certifications") or []:
                if not isinstance(c_item, dict):
                    continue
                cid = str(c_item.get("fact_id") or "").strip()
                cname = str(c_item.get("name") or "").strip()
                issuer = str(c_item.get("issuing_organization") or "").strip()
                cyear = str(c_item.get("year") or "").strip()
                if not cid or not cname:
                    continue
                full_label = f"{issuer} {cname}".strip() if issuer and issuer.lower() not in cname.lower() else cname
                if cid == "cert_fsa_001" and "(FSA)" not in full_label:
                    full_label = f"{full_label} (FSA)"
                desc = f"Verified professional credential: {full_label}" + (f" ({cyear})." if cyear else ".")
                cred_entries.append((cid, full_label, desc, cyear))
            for e_item in br_facts.get("education") or []:
                if not isinstance(e_item, dict):
                    continue
                eid_c = str(e_item.get("fact_id") or "").strip()
                deg = str(e_item.get("degree") or "").strip()
                inst = str(e_item.get("institution") or "").strip()
                honors = str(e_item.get("honors") or "").strip()
                if not eid_c or not deg:
                    continue
                full_label = f"{deg}, {inst}" if inst else deg
                desc = f"Verified academic credential: {full_label}" + (f" ({honors})." if honors else ".")
                cred_entries.append((eid_c, full_label, desc, ""))
            for cid, full_label, desc, cyear in cred_entries:
                c_epoch = (
                    "epoch_actuarial_financial_engineering"
                    if cid in ("cert_fsa_001", "edu_columbia_ms_001", "edu_brown_ba_001")
                    else "epoch_agentic_ai_runtime_architecture"
                )
                c_ord = EPOCH_ORDINAL.get(c_epoch)
                node_rows[cid] = {
                    "node_id": cid,
                    "node_type": "certification",
                    "label": full_label,
                    "description": desc,
                    "activation_status": "ACTIVE_CONFIRMED",
                    "support_level": "DIRECT_FROM_RESUME_ARCHIVE",
                    "confidence": "HIGH",
                    "confidence_score": 0.95,
                    "confidence_tier": "HIGH",
                    "external_eligible": 1,
                    "career_epoch": c_epoch,
                    "phase_ordinal": c_ord,
                    "start_date": cyear,
                    "source_authority": "augmented_skills_graph",
                    "origin_kind": "ledger_node",
                    "origin_ref": f"base_resume:{cid}",
                    "source_refs_json": json.dumps([f"base_resume:{base_resume_rel}#{cid}"]),
                    "authority_refs_json": json.dumps(["authority:augmented_skills_graph:certification"]),
                    "created_at": ts,
                    "updated_at": ts,
                }
                for target_pillar in _CREDENTIAL_PILLAR_BINDINGS.get(cid, ()):
                    if target_pillar in node_rows and node_rows[target_pillar].get("node_type") == "pillar":
                        cv_eid = f"edge_credential_validates_domain__{cid}__{target_pillar}"
                        edge_by_id[cv_eid] = {
                            "edge_id": cv_eid,
                            "source_node_id": cid,
                            "target_node_id": target_pillar,
                            "edge_family": "credential_validation",
                            "edge_type": "credential_validates_domain",
                            "weight": 1.0,
                            "confidence": "NOT_APPLICABLE",
                            "directional": 1,
                            "evidence_status": "validated",
                            "section_fit": "ALL",
                            "source_authority": "augmented_skills_graph",
                            "rationale": f"Verified credential {full_label} validates capability pillar {target_pillar}.",
                            "projection_behavior": "graph_structure",
                            "external_claim_policy": "atomic_fact_default_external_proof",
                            "validation_status": "validated",
                            "edge_note": "",
                            "operator_note": "",
                            "business_story": "",
                            "technical_story": "",
                            "assertion_type": "CREDENTIAL_VALIDATION",
                            "assertion_basis": "evidence_reference",
                            "assertion_basis_refs": [f"node:{cid}", f"base_resume:{cid}"],
                            "canonical_assertion_text": f"Verified credential {full_label} validates capability pillar {target_pillar}.",
                            "lifecycle_disposition": "ACTIVE_POLICY_GATED",
                            "origin_kind": "derived_projection",
                            "origin_ref": f"{cid}->{target_pillar}",
                            "derivation_rule_id": "rule_credential_validates_domain",
                            "traversable": 1,
                        }

    for sid, row in skill_rows_by_id.items():
        if sid in FORBIDDEN_SKILL_NODE_IDS:
            continue
        has_fact_link = (skill_link_counts.get(sid, 0) > 0) or (skill_edge_fact_counts.get(sid, 0) > 0)
        has_bullet_proof = (
            skill_bullet_link_counts.get(sid, 0) > 0
            and has_valid_human_confirmed_archive_promotion(row)
        )
        has_link = has_fact_link or has_bullet_proof
        grade = confidence_grade_for_skill_row(
            row, has_fact_link=has_link, candidate_registry=candidate_registry
        )
        epoch, ordinal = canonical_career_epoch_and_ordinal(sid, row.get("career_epoch"))
        score, tier, act = compute_node_confidence(
            {
                "node_id": sid,
                "node_type": "skill",
                "confidence": grade,
                "activation_status": str(row.get("activation_status") or ""),
                "support_level": str(row.get("support_level") or ""),
            },
            skill_row=row,
        )
        if sid not in node_rows:
            node_rows[sid] = {
                "node_id": sid,
                "node_type": "skill",
                "label": str(row.get("capability") or sid),
                "description": "",
                "source_authority": "augmented_skills_graph",
                "created_at": ts,
                "updated_at": ts,
            }
        node_rows[sid].update({
            "activation_status": act,
            "support_level": str(row.get("support_level") or ""),
            "confidence": tier if grade == "BLOCKED" else grade,
            "confidence_score": score,
            "confidence_tier": tier,
            "career_epoch": epoch,
            "phase_ordinal": ordinal,
        })
        node_rows[sid]["external_eligible"] = (
            1 if _skill_external_eligible(row, has_fact_link=has_link) else 0
        )
        sec_exec = _executive_summary_eligibility(
            row,
            has_fact_link=has_link,
            candidate_registry=candidate_registry,
        )
        sec_exec["section_id"] = normalize_section_id(sec_exec["section_id"])
        section_by_key[(sid, "section_executive_summary")] = sec_exec
        for sec_raw in row.get("allowed_sections") or []:
            sec_s = normalize_section_id(str(sec_raw or "").strip())
            if not sec_s or sec_s in ("section_executive_summary", "executive_summary"):
                continue
            key = (sid, sec_s)
            prior = section_by_key.get(key)
            if prior is not None and int(prior.get("allowed") or 0) == 0:
                continue
            blocked = str(row.get("activation_status") or "") in NON_PROMOTE_ACTIVATION
            if prior is None:
                section_by_key[key] = {
                    "node_id": sid,
                    "section_id": sec_s,
                    "allowed": 0 if blocked else 1,
                    "claim_policy": str(row.get("external_claim_policy") or "skill_projection_not_proof"),
                    "reason": "skill_row.allowed_sections",
                    "blocked_reason": "activation_blocked" if blocked else "",
                }

    edge_rows = _dedupe_edge_rows(edge_by_id)

    # W2.0 (typed-edge-role-facet-guardrails-a6f3d2): materialize first-class
    # metric_outcome nodes + edges from role_episode_bundle JSON files. New rows
    # are net-additive (node_type="metric_outcome" + 3 new edge_types in
    # METRIC_OUTCOME_EDGE_TYPES) — existing node_type/edge_type queries are
    # unaffected. Validators do not consume these yet; W2.2 migrates consumers
    # to the resolver in metric_outcome_materializer.resolve_metric_outcome_graph_node.
    from apps_rg.fact_inventory.metric_outcome_materializer import (
        metric_outcome_node_and_edge_rows,
    )

    _blocked_skill_ids = {
        nid
        for nid, r in node_rows.items()
        if str(r.get("activation_status") or "").upper() == "BLOCKED"
        or str(r.get("confidence") or "").upper() == "BLOCKED"
    }
    _mo_node_rows, _mo_edge_rows = metric_outcome_node_and_edge_rows(
        root,
        ts=ts,
        known_node_ids=set(node_rows.keys()),
        build_run_id=build_run_id,
        blocked_skill_ids=_blocked_skill_ids,
        bundles_dir=bundles_dir,
        ledger_payload=payload,
    )
    for _row in _mo_node_rows:
        _nid = _row["node_id"]
        # Behavior-neutral guard: never overwrite an existing node row. If a
        # metric ID collides with a pre-existing graph node, the bundle JSON is
        # malformed and W2.0 fails closed at materialization.
        if _nid in node_rows:
            raise ValueError(
                f"metric_outcome materialization: id collision with existing graph_node {_nid!r}"
            )
        _row.setdefault("career_epoch", "")
        _row.setdefault("phase_ordinal", None)
        node_rows[_nid] = _row
    for nid, row in node_rows.items():
        if "confidence_score" not in row or "confidence_tier" not in row:
            score, tier, act = compute_node_confidence(row, skill_row=skill_rows_by_id.get(nid))
            row["confidence_score"] = score
            row["confidence_tier"] = tier
            if act == "BLOCKED":
                row["activation_status"] = "BLOCKED"
        row.setdefault("origin_kind", "derived_projection")
        row.setdefault("origin_ref", nid)
        if not row.get("source_refs_json") or row.get("source_refs_json") == "[]":
            row["source_refs_json"] = json.dumps([f"{row['origin_kind']}:{row['origin_ref']}"])
        if not row.get("authority_refs_json") or row.get("authority_refs_json") == "[]":
            row["authority_refs_json"] = json.dumps(
                [f"authority:{row.get('source_authority') or 'augmented_skills_graph'}:{row.get('node_type') or 'node'}"]
            )
        row.setdefault("build_run_id", build_run_id)

    for _edge in _mo_edge_rows:
        _ensure_endpoint(str(_edge.get("source_node_id") or ""))
        _ensure_endpoint(str(_edge.get("target_node_id") or ""))
    edge_rows.extend(_mo_edge_rows)

    apply_topology_enhancements(
        repo_root=root,
        payload=payload,
        node_rows=node_rows,
        edge_rows=edge_rows,
        section_by_key=section_by_key,
        skill_fact_rows=skill_fact_rows,
        skill_rows_by_id=skill_rows_by_id,
        build_run_id=build_run_id,
        ts=ts,
        ledger_hash=ledger_hash,
        bundles_dir=bundles_dir,
    )

    # Wave 1 Multi-Era & Multi-Employer Junction Links (skill_epoch_links, skill_employment_links)
    eng_to_emp: dict[str, str] = {}
    for _er in edge_rows:
        if str(_er.get("edge_type") or "") == "engagement_at_employment":
            _s = str(_er.get("source_node_id") or "").strip()
            _t = str(_er.get("target_node_id") or "").strip()
            if _s and _t:
                eng_to_emp[_s] = _t

    skill_emp_fact_counts: dict[tuple[str, str], int] = {}
    skill_emp_eng_counts: dict[tuple[str, str], int] = {}
    for _sf in skill_fact_rows:
        _sid = str(_sf.get("skill_id") or "").strip()
        _fid = str(_sf.get("fact_id") or "").strip()
        if not _sid or not _fid or _sid not in node_rows:
            continue
        _emps: set[str] = set()
        _primary_emp = FACT_TO_EMPLOYMENT_MAP.get(_fid)
        if _primary_emp:
            _emps.add(_primary_emp)
        for _me in MULTI_EMPLOYMENT_FACTS_MAP.get(_fid, ()):
            _emps.add(_me)
        if _fid.startswith("employment_exp_") and _fid in employment_table:
            _emps.add(_fid)
        for _emp_id in _emps:
            if _emp_id in node_rows:
                skill_emp_fact_counts[(_sid, _emp_id)] = skill_emp_fact_counts.get((_sid, _emp_id), 0) + 1

    for _er in edge_rows:
        _et = str(_er.get("edge_type") or "")
        _src = str(_er.get("source_node_id") or "").strip()
        _tgt = str(_er.get("target_node_id") or "").strip()
        if _et == "engagement_exercises_skill" and _src in eng_to_emp and _tgt in node_rows:
            _emp_id = eng_to_emp[_src]
            if _emp_id in node_rows:
                skill_emp_eng_counts[(_tgt, _emp_id)] = skill_emp_eng_counts.get((_tgt, _emp_id), 0) + 1
        elif _et == "skill_supported_by_employment" and _src in node_rows and _tgt in node_rows:
            skill_emp_fact_counts[(_src, _tgt)] = skill_emp_fact_counts.get((_src, _tgt), 0) + 1
        elif _et == "employment_produces_skill" and _src in node_rows and _tgt in node_rows:
            skill_emp_fact_counts[(_tgt, _src)] = skill_emp_fact_counts.get((_tgt, _src), 0) + 1

    epoch_to_primary_emp: dict[str, str] = {
        ep: emp_id for emp_id, ep in CANONICAL_EMPLOYMENT_EPOCHS.items()
    }
    skill_employment_link_rows: list[dict[str, Any]] = []
    skill_epoch_link_rows: list[dict[str, Any]] = []
    existing_edge_triples = {
        (str(e.get("source_node_id") or ""), str(e.get("target_node_id") or ""), str(e.get("edge_type") or ""))
        for e in edge_rows
    }
    for _sid, _snode in sorted(node_rows.items()):
        if _snode.get("node_type") != "skill":
            continue
        _primary_epoch = str(_snode.get("career_epoch") or "").strip()
        _emp_ids = {
            emp_id
            for (s, emp_id) in set(skill_emp_fact_counts.keys()) | set(skill_emp_eng_counts.keys())
            if s == _sid
        }
        if not _emp_ids and _primary_epoch in epoch_to_primary_emp:
            _fallback_emp = epoch_to_primary_emp[_primary_epoch]
            if _fallback_emp in node_rows:
                _emp_ids.add(_fallback_emp)

        _emp_entries: list[dict[str, Any]] = []
        for _emp_id in sorted(_emp_ids):
            _emeta = employment_table.get(_emp_id) or {}
            _fc = skill_emp_fact_counts.get((_sid, _emp_id), 0)
            _ec = skill_emp_eng_counts.get((_sid, _emp_id), 0)
            _sdate = str(_emeta.get("start_date") or "")
            _edate = str(_emeta.get("end_date") or "")
            _is_cur = int(_emeta.get("is_current") or 0)
            _last_date = _sdate if _is_cur else (_edate or _sdate)
            _emp_entries.append(
                {
                    "skill_id": _sid,
                    "employment_id": _emp_id,
                    "employer": str(_emeta.get("employer") or ""),
                    "start_date": _sdate,
                    "end_date": _edate,
                    "last_exercised_date": _last_date,
                    "fact_count": _fc,
                    "engagement_count": _ec,
                    "evidence_weight": round(min(1.0, 0.4 + 0.2 * _fc + 0.15 * _ec), 4),
                    "is_primary": 0,
                }
            )
        if _emp_entries:
            _best_emp = max(
                _emp_entries,
                key=lambda r: (r["last_exercised_date"], r["fact_count"] + r["engagement_count"], r["employment_id"]),
            )
            _best_emp["is_primary"] = 1
            skill_employment_link_rows.extend(_emp_entries)

        _epoch_counts: dict[str, tuple[int, int]] = {}
        for _entry in _emp_entries:
            _ep = CANONICAL_EMPLOYMENT_EPOCHS.get(_entry["employment_id"], "")
            if _ep and _ep in node_rows:
                _pf, _pe = _epoch_counts.get(_ep, (0, 0))
                _epoch_counts[_ep] = (_pf + int(_entry["fact_count"]), _pe + int(_entry["engagement_count"]))
        if _primary_epoch and _primary_epoch in node_rows and _primary_epoch not in _epoch_counts:
            _epoch_counts[_primary_epoch] = (0, 0)

        for _ep_id, (_fc_ep, _ec_ep) in sorted(_epoch_counts.items()):
            _ord_ep = EPOCH_ORDINAL.get(_ep_id)
            skill_epoch_link_rows.append(
                {
                    "skill_id": _sid,
                    "epoch_id": _ep_id,
                    "phase_ordinal": _ord_ep,
                    "fact_count": _fc_ep,
                    "engagement_count": _ec_ep,
                    "is_primary": 1 if _ep_id == _primary_epoch else 0,
                }
            )
            _triple = (_sid, _ep_id, "skill_exercised_in_epoch")
            if _triple not in existing_edge_triples:
                existing_edge_triples.add(_triple)
                edge_rows.append(
                    {
                        "edge_id": f"edge_skill_exercised_in_epoch__{_sid}__{_ep_id}",
                        "source_node_id": _sid,
                        "target_node_id": _ep_id,
                        "edge_family": "temporal_spine",
                        "edge_type": "skill_exercised_in_epoch",
                        "weight": 1.0,
                        "confidence": "NOT_APPLICABLE",
                        "directional": 1,
                        "evidence_status": "validated",
                        "section_fit": "ALL",
                        "source_authority": "augmented_skills_graph",
                        "rationale": f"Skill {_sid} was exercised during career epoch {_ep_id}.",
                        "projection_behavior": "graph_structure",
                        "external_claim_policy": "graph_routing_not_claim_proof",
                        "validation_status": "validated",
                        "edge_note": "",
                        "operator_note": "",
                        "business_story": "",
                        "technical_story": "",
                        "assertion_type": "TEMPORAL_SEQUENCE",
                        "assertion_basis": "taxonomy_rule",
                        "assertion_basis_refs": [f"skill:{_sid}", f"epoch:{_ep_id}"],
                        "canonical_assertion_text": f"Skill {_sid} was exercised during career epoch {_ep_id}.",
                        "lifecycle_disposition": "ACTIVE_POLICY_GATED",
                        "origin_kind": "derived_projection",
                        "origin_ref": f"{_sid}->{_ep_id}",
                        "derivation_rule_id": "rule_skill_exercised_in_epoch",
                        "build_run_id": build_run_id,
                        "confidence_score": None,
                        "confidence_tier": "NOT_APPLICABLE",
                        "confidence_method": "rule_governed",
                        "traversable": 1,
                    }
                )

    # Wave 2 Cross-Arc Continuity Assertions (dual-endpoint verified fact witnesses)
    _CROSS_ARC_PILLAR_CONTINUITY: tuple[tuple[str, str, tuple[str, str], str], ...] = (
        (
            "pillar_agentic_ai_platforms",
            "pillar_actuarial_foundation",
            ("fact_engineering_platform_001", "fact_solvency_001"),
            "Regulated agentic AI control-plane architecture extends quantitative actuarial capital and risk governance rigor.",
        ),
        (
            "pillar_agentic_ai_platforms",
            "pillar_enterprise_risk_controls",
            ("fact_rag_insurance_001", "fact_three_lines_001"),
            "Governed multi-agent workflows and GraphRAG underwriting/claims controls extend enterprise risk controls.",
        ),
        (
            "pillar_cloud_data_aws",
            "pillar_insurance_carrier_transformation",
            ("fact_insurtech_aws_001", "fact_ey_guidewire_001"),
            "AWS and Databricks cloud-native modernization extends core P&C carrier Guidewire and policy-stack transformations.",
        ),
        (
            "pillar_regulatory_governance",
            "pillar_capital_modeling",
            ("fact_governance_001", "fact_bcbs239_001"),
            "Enterprise AI model-risk governance extends BCBS 239, Solvency II, and AG43 regulatory capital auditability.",
        ),
        (
            "pillar_underwriting_claims_ops_ai",
            "pillar_embedded_options_insurance",
            ("fact_rag_insurance_001", "fact_insurance_liabilities_001"),
            "AI underwriting and claims automation extends deep insurance liability and actuarial reserving domain expertise.",
        ),
    )
    for _src_p, _tgt_p, (_f_src, _f_tgt), _rat in _CROSS_ARC_PILLAR_CONTINUITY:
        if (
            _src_p in node_rows
            and _tgt_p in node_rows
            and _f_src in node_rows
            and _f_tgt in node_rows
            and (_src_p, _tgt_p, "demonstrates_continuity_from") not in existing_edge_triples
        ):
            existing_edge_triples.add((_src_p, _tgt_p, "demonstrates_continuity_from"))
            edge_rows.append(
                {
                    "edge_id": f"edge_demonstrates_continuity_from__{_src_p}__{_tgt_p}",
                    "source_node_id": _src_p,
                    "target_node_id": _tgt_p,
                    "edge_family": "cross_arc_continuity",
                    "edge_type": "demonstrates_continuity_from",
                    "weight": 0.95,
                    "confidence": "NOT_APPLICABLE",
                    "directional": 1,
                    "evidence_status": "validated",
                    "section_fit": "ALL",
                    "source_authority": "augmented_skills_graph",
                    "rationale": _rat,
                    "projection_behavior": "graph_structure",
                    "external_claim_policy": "atomic_fact_default_external_proof",
                    "validation_status": "validated",
                    "edge_note": "",
                    "operator_note": "",
                    "business_story": _rat,
                    "technical_story": _rat,
                    "assertion_type": "CROSS_ARC_CONTINUITY",
                    "assertion_basis": "evidence_reference",
                    "assertion_basis_refs": [f"fact:{_f_src}", f"fact:{_f_tgt}"],
                    "canonical_assertion_text": _rat,
                    "lifecycle_disposition": "ACTIVE_POLICY_GATED",
                    "origin_kind": "derived_projection",
                    "origin_ref": f"{_src_p}->{_tgt_p}",
                    "derivation_rule_id": "rule_demonstrates_continuity_from",
                    "build_run_id": build_run_id,
                    "confidence_score": None,
                    "confidence_tier": "NOT_APPLICABLE",
                    "confidence_method": "rule_governed",
                    "traversable": 1,
                }
            )

    _QUANT_RIGOR_TRANSFERS: tuple[tuple[str, str, tuple[str, str], str], ...] = (
        (
            "skill_actuarial_fsa_fellowship",
            "skill_ai_governance_certification",
            ("fact_certs_001", "fact_governance_001"),
            "FSA actuarial governance discipline transfers directly to enterprise AI model-risk certification.",
        ),
        (
            "skill_capital_regulatory_capital",
            "skill_risk_enterprise_risk_controls",
            ("fact_solvency_001", "fact_three_lines_001"),
            "Solvency II and AG43 regulatory capital rigor transfers to enterprise risk and model control governance.",
        ),
        (
            "skill_quant_stochastic_modeling",
            "skill_risk_and_hitl_route_posture",
            ("fact_quant_act_001", "fact_slalom_007"),
            "Stochastic actuarial modeling transfers quantitative calibration rigor to Bayesian HITL ambiguity gating.",
        ),
        (
            "skill_sr_insurtech_regulated_insurer_controls",
            "skill_governed_agentic_systems_architecture",
            ("fact_insurtech_aws_001", "fact_rag_insurance_001"),
            "SOC 2 and NYDFS regulated insurer cloud controls transfer directly into governed insurance AI agent architectures.",
        ),
        (
            "skill_hpc_valuation_capital_adequacy",
            "skill_sr_cloud_data_platform_engineering",
            ("fact_quant_hpc_003", "fact_data_analytics_001"),
            "High-performance valuation compute transfers directly into scalable cloud data platform engineering.",
        ),
    )
    for _src_s, _tgt_s, (_f_src, _f_tgt), _rat in _QUANT_RIGOR_TRANSFERS:
        if (
            _src_s in node_rows
            and _tgt_s in node_rows
            and _f_src in node_rows
            and _f_tgt in node_rows
            and (_src_s, _tgt_s, "transfers_quantitative_rigor_to") not in existing_edge_triples
        ):
            existing_edge_triples.add((_src_s, _tgt_s, "transfers_quantitative_rigor_to"))
            edge_rows.append(
                {
                    "edge_id": f"edge_transfers_quantitative_rigor_to__{_src_s}__{_tgt_s}",
                    "source_node_id": _src_s,
                    "target_node_id": _tgt_s,
                    "edge_family": "cross_arc_continuity",
                    "edge_type": "transfers_quantitative_rigor_to",
                    "weight": 0.95,
                    "confidence": "NOT_APPLICABLE",
                    "directional": 1,
                    "evidence_status": "validated",
                    "section_fit": "ALL",
                    "source_authority": "augmented_skills_graph",
                    "rationale": _rat,
                    "projection_behavior": "graph_structure",
                    "external_claim_policy": "atomic_fact_default_external_proof",
                    "validation_status": "validated",
                    "edge_note": "",
                    "operator_note": "",
                    "business_story": _rat,
                    "technical_story": _rat,
                    "assertion_type": "CROSS_ARC_CONTINUITY",
                    "assertion_basis": "evidence_reference",
                    "assertion_basis_refs": [f"fact:{_f_src}", f"fact:{_f_tgt}"],
                    "canonical_assertion_text": _rat,
                    "lifecycle_disposition": "ACTIVE_POLICY_GATED",
                    "origin_kind": "derived_projection",
                    "origin_ref": f"{_src_s}->{_tgt_s}",
                    "derivation_rule_id": "rule_transfers_quantitative_rigor_to",
                    "build_run_id": build_run_id,
                    "confidence_score": None,
                    "confidence_tier": "NOT_APPLICABLE",
                    "confidence_method": "rule_governed",
                    "traversable": 1,
                }
            )
    raw_redirects = payload.get("_graph_hygiene_redirects") or []
    if isinstance(raw_redirects, list) and raw_redirects:
        redirect_map: dict[str, str] = {
            str(r["retired_node_id"]): str(r["survivor_node_id"])
            for r in raw_redirects
            if isinstance(r, dict) and r.get("retired_node_id") and r.get("survivor_node_id")
        }
        if redirect_map:
            def _resolve_redirect(nid: str) -> str:
                seen: set[str] = set()
                cur = nid
                while cur in redirect_map and cur not in seen:
                    seen.add(cur)
                    cur = redirect_map[cur]
                return cur

            repointed: list[dict[str, Any]] = []
            seen_triples: set[tuple[str, str, str]] = set()
            for e in edge_rows:
                src = _resolve_redirect(str(e.get("source_node_id") or ""))
                tgt = _resolve_redirect(str(e.get("target_node_id") or ""))
                etype = str(e.get("edge_type") or "")
                if src == tgt:
                    continue
                if src != e.get("source_node_id") or tgt != e.get("target_node_id"):
                    e = dict(e)
                    old_src, old_tgt = str(e.get("source_node_id") or ""), str(e.get("target_node_id") or "")
                    e["source_node_id"] = src
                    e["target_node_id"] = tgt
                    if "edge_id" in e:
                        eid = str(e["edge_id"])
                        if old_src and old_src != src:
                            eid = eid.replace(old_src, src)
                        if old_tgt and old_tgt != tgt:
                            eid = eid.replace(old_tgt, tgt)
                        e["edge_id"] = eid
                triple = (src, tgt, etype)
                if triple in seen_triples:
                    continue
                seen_triples.add(triple)
                repointed.append(e)
            edge_rows = repointed
    edge_rows = finalize_and_harden_edge_rows(
        edge_rows,
        build_run_id=build_run_id,
        contract=semantic_contract_v2,
        ledger_hash=ledger_hash,
        repo_root=root,
    )

    projected_signature_report = projected_graph_edge_signature_report(
        node_types_by_id={node_id: str(row.get("node_type") or "") for node_id, row in node_rows.items()},
        edge_rows=edge_rows,
    )
    if projected_signature_report["failure_count"] or projected_signature_report["unregistered_edge_count"]:
        raise ValueError(
            "projected graph edge signature integrity failed: "
            f"count={projected_signature_report['failure_count']} "
            f"unregistered={projected_signature_report['unregistered_edge_count']} "
            f"failures={projected_signature_report['failure_locators'][:12]}"
        )

    return {
        "root": root, "out_path": out_path, "payload": payload, "src_path": src_path,
        "ledger_hash": ledger_hash, "input_manifest_digest": input_manifest_digest,
        "build_run_id": build_run_id, "builder_git_commit": builder_git_commit,
        "build_inputs": build_inputs, "semantic_contract_version": SEMANTIC_CONTRACT_VERSION_V2,
        "gver": gver, "ts": ts, "skill_rows_by_id": skill_rows_by_id,
        "node_rows": node_rows, "edge_rows": edge_rows, "skill_fact_rows": skill_fact_rows,
        "skill_epoch_link_rows": skill_epoch_link_rows,
        "skill_employment_link_rows": skill_employment_link_rows,
        "section_rows": list(section_by_key.values()),
        "projected_signature_report": projected_signature_report,
    }


__all__ = ["run_materializer_ingress"]
