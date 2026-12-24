"""IBM role episode bundle evidence — C0/C0.3 consumption for ibm_bullets and ibm_narrative.

Proof authority is graph role episode bundles plus linked source facts, not flat skill lists.
Base resume and archive material are calibration/provenance only — never prose hydration.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
from apps_rg.runtime.contracts.metric_lexical_primitives import (
    ibm_held_figure_slot_exemption_rule,
    ibm_held_metric_figures_label,
    ibm_held_metric_spellings,
    redact_ibm_held_figures,
    scan_ibm_held_figures,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_PROOF_BUSINESS_OUTCOME,
    BULLET_PROOF_QUANTIFIED_METRIC,
    BULLET_SIBLING_FIGURES_KEY,
    bullet_business_outcome_proof_rule,
    bullet_unquantified_metric_note,
    approved_result_wordings,
    bullet_quantified_proof_note,
    bullet_sibling_figures_rule,
    experience_bullet_mandatory_proof,
    resultless_bullet_slot_ids,
    slot_business_outcome,
    slot_own_intent,
    slot_own_signals,
)
from apps_rg.runtime.judges.intro_fact_packet import intro_writer_evidence_block
from apps_rg.runtime.judges.judge_evidence_statements import mask_unallocated_figures
from apps_rg.runtime.base_resume_employment import employment_time_window, role_episode_bundle_title
from apps_rg.runtime.sections.ibm_graph_role_episode_registry import (
    BUNDLES_PATH as IBM_BUNDLES_PATH,
    IBM_EMPLOYER_ID,
    IBM_EMPLOYER_NODE_ID,
    assert_role_episode_bundle_id_present,
    get_bundle_by_id,
    get_bundles_for_section,
    validate_bundle,
)
from apps_rg.runtime.sections.role_episode_metric_registry import (
    approved_metric_outcome_ids_from_path,
    metric_outcome_nodes_from_path,
)

# C0 marker — kept for template/X2 compatibility with ORGANIC_FROM_GRAPH_BUNDLE treatment.
GRAPH_BULLET_EVIDENCE_PACK_MARKER = "IBM_ROLE_EPISODE_EVIDENCE_PACK"
IBM_ROLE_EPISODE_EVIDENCE_MARKER = GRAPH_BULLET_EVIDENCE_PACK_MARKER

IBM_BULLET_SLOT_IDS: tuple[str, ...] = (
    "bul_ibm_001",
    "bul_ibm_002",
    "bul_ibm_003",
    "bul_ibm_004",
    "bul_ibm_005",
)

# One primary role episode bundle per bullet slot. The full IBM graph has more
# roots than five bullets; these are the highest-signal bullet lanes.
IBM_BULLET_SLOT_BUNDLE_MAP: dict[str, str] = {
    "bul_ibm_001": "reb_ibm_aws_modernization_architecture",
    "bul_ibm_002": "reb_ibm_cognitive_business_decision_support",
    "bul_ibm_003": "reb_ibm_presales_solution_engineering",
    "bul_ibm_004": "reb_ibm_data_modeling_bi_decision_support",
    "bul_ibm_005": "reb_ibm_aws_alliance_partner_cosell_gtm",
}
IBM_METRIC_PROTECTED_BULLET_SLOT_IDS: set[str] = {"bul_ibm_001"}


def resolve_ibm_bullet_slot_bundle_map(
    role_family_key: str = "",
    *,
    repo_root: Path | None = None,
) -> dict[str, str]:
    """JD-fit slot->bundle map for ibm_bullets (fail closed; no static default fallback)."""
    from apps_rg.runtime.sections.jd_fit_bundle_selection import resolve_jd_fit_slot_bundle_map

    if not role_family_key:
        raise ValueError("ibm_bullets: graph packet is mandatory; missing role_family_key")
    graph = load_augmented_skills_graph(repo_root=repo_root or _repo_root())
    return resolve_jd_fit_slot_bundle_map(
        role_family_key=role_family_key,
        default_map=IBM_BULLET_SLOT_BUNDLE_MAP,
        slot_ids=IBM_BULLET_SLOT_IDS,
        bundles_for_section=lambda sec: get_bundles_for_section(sec),
        section_id="ibm_bullets",
        skill_index=_skill_rows_by_id(repo_root),
        graph=graph,
        protected_slots=IBM_METRIC_PROTECTED_BULLET_SLOT_IDS,
    )


def resolve_ibm_bullet_slot_bundle_map_with_fallback(
    role_family_key: str = "",
    *,
    repo_root: Path | None = None,
) -> dict[str, str]:
    """Return the runtime slot contract used by IBM planning and prompt assembly."""
    resolved: dict[str, str]
    if role_family_key:
        try:
            resolved = resolve_ibm_bullet_slot_bundle_map(
                role_family_key,
                repo_root=repo_root,
            )
        except ValueError:
            resolved = dict(IBM_BULLET_SLOT_BUNDLE_MAP)
    else:
        resolved = dict(IBM_BULLET_SLOT_BUNDLE_MAP)

    for slot_id, default_bundle_id in IBM_BULLET_SLOT_BUNDLE_MAP.items():
        bundle_id = str(resolved.get(slot_id) or "").strip()
        bundle = get_bundle_by_id(bundle_id) if bundle_id else None
        external_policy = str((bundle or {}).get("external_claim_policy") or "")
        activation_status = str((bundle or {}).get("activation_status") or "")
        if (
            not bundle
            or external_policy == "internal_only_not_external_claim"
            or activation_status == "ACTIVE_INTERNAL_ONLY"
        ):
            resolved[slot_id] = default_bundle_id

    expected_slots = set(IBM_BULLET_SLOT_BUNDLE_MAP)
    resolved_values = [str(resolved.get(slot_id) or "").strip() for slot_id in expected_slots]
    if (
        set(resolved) != expected_slots
        or any(not bundle_id for bundle_id in resolved_values)
        or len(set(resolved_values)) != len(resolved_values)
    ):
        return dict(IBM_BULLET_SLOT_BUNDLE_MAP)
    return {slot_id: str(resolved[slot_id]) for slot_id in IBM_BULLET_SLOT_IDS}

def _ibm_metric_outcome_nodes() -> dict[str, dict[str, Any]]:
    return metric_outcome_nodes_from_path(IBM_BUNDLES_PATH)


# Promotable metric outcome IDs are graph-native: presence in metric_outcome_nodes.
PROMOTABLE_METRIC_OUTCOME_IDS: tuple[str, ...] = approved_metric_outcome_ids_from_path(
    IBM_BUNDLES_PATH
)

# Lower-case spellings of the IBM-section held figures (metric_lexical_primitives, the one hold list),
# reported in the section packet. Matching goes through scan_ibm_held_figures, which matches whole
# figures ("150%" is not "50%") and the "$15M" spelled without its sign ("15M incremental"). No $30M
# spelling is held: the operator released the $30M portfolio figure on 12/16/2026.
FORBIDDEN_METRIC_SUBSTRINGS: tuple[str, ...] = ibm_held_metric_spellings()


def approved_promotable_metric_evidence(
    section_id: str, *, bundle_ids: set[str] | frozenset[str] | None = None
) -> list[dict[str, Any]]:
    """X1D judge evidence for approved, promotable, section-eligible metric_outcomes.

    Typed-edge role-facet guardrails: per-bundle metric selection is capped for section
    DISPLAY budgeting (``graph_role_episode_selector`` ``metric_cap``), which can drop an
    approved metric from a low-weight bundle's contribution to the proof pool. But an
    approved, promotable, section-eligible metric_outcome that a bullet legitimately
    surfaces must remain SUPPORTABLE by the X1D grader — otherwise a graph-approved figure
    (e.g. the IBM-AWS alliance "20% joint revenue growth", capped out of ``bul_ibm_005``'s
    bundle contribution when that bundle lands in a low-weight band) reads as
    ``unsupported_metric`` to the judge even though X2 accepts it. This surfaces those nodes
    as allowed-evidence facts (``claim_text`` carries the figure) for the X1D judge ONLY —
    it does not change selection, display, the X2 allowed-fact scope, or generation.

    ``bundle_ids`` keeps only the nodes bound to those bundles: the section's own slot bundles. A node
    of a bundle the section was not allocated is a result the section may not state, and a judge that
    reads it grades its omission; the writer is shown the same rows (``judge_evidence_block``).
    """
    nodes = _ibm_metric_outcome_nodes()
    out: list[dict[str, Any]] = []
    for mid in PROMOTABLE_METRIC_OUTCOME_IDS:
        node = nodes.get(mid) or {}
        if section_id not in (node.get("section_eligibility") or []):
            continue
        if bundle_ids is not None and not set(node.get("bundle_bindings") or ()) & set(bundle_ids):
            continue
        metric_text = str(node.get("metric") or "").strip()
        if scan_forbidden_metrics_in_text(metric_text):
            continue
        claim = str(node.get("claim_text") or metric_text).strip()
        if not claim:
            continue
        out.append(
            {
                "fact_id": mid,
                "kind": "approved_metric_outcome",
                "claim_text": claim,
                "metric_raw": metric_text,
                "has_metric": True,
                "metric_outcome_ids": [mid],
                "metric_outcome_id": mid,
                "surface_tokens": list(node.get("surface_tokens") or []),
                "approval_status": str(node.get("approval_status") or "APPROVED_GRAPH_SSOT"),
                "bundle_bindings": list(node.get("bundle_bindings") or []),
            }
        )
    return out


def ibm_approved_result_wordings(metric: str) -> tuple[str, ...]:
    """The approved wordings of an IBM result with no figure: the metric's text and its own approved claim sentence.

    Only an approved, promotable outcome that states no held figure has a second wording, and only the claim
    recorded for that same outcome; ``()`` when the metric states a figure (its wording is free).
    """
    text = " ".join(str(metric or "").split())
    nodes = _ibm_metric_outcome_nodes()
    for mid in PROMOTABLE_METRIC_OUTCOME_IDS:
        node = nodes.get(mid) or {}
        if text and " ".join(str(node.get("metric") or "").split()).casefold() == text.casefold():
            claim = str(node.get("claim_text") or "")
            return approved_result_wordings(text, "" if scan_forbidden_metrics_in_text(claim) else claim)
    return approved_result_wordings(text)


def ibm_approved_wordings_by_slot(plan_facts: list[dict[str, Any]]) -> dict[str, tuple[str, ...]]:
    """slot id -> the approved wordings its writer copies word for word (``ibm_approved_result_wordings``)."""
    return {
        str(fact.get("fact_id") or ""): wordings
        for fact in plan_facts
        if isinstance(fact, dict) and (wordings := ibm_approved_result_wordings(str(fact.get("metric_raw") or "")))
    }


IBM_FORBIDDEN_C0_PROMPT_SUBSTRINGS: tuple[str, ...] = (
    "CANONICAL IBM FACTS",
    "REWRITE_FROM_FACT_POOL",
    "rewrite from these",
    "archive_reference_only",
    "claim_text:",
)

_AUTHORITY_HEADER_LINES: tuple[str, ...] = (
    "proof_authority = graph_role_episode_bundles_plus_linked_source_facts",
    "base_resume_usage = calibration_only",
    "jd_usage = targeting_only",
    "archive_usage = provenance_only",
    "examples_usage = style_only",
    "flat_skill_list_graph_context = forbidden",
    (
        "Generate organically from IBM role episode bundles. "
        "Do not copy or paraphrase base/archive prose."
    ),
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _skill_rows_by_id(repo_root: Path | None = None) -> dict[str, dict[str, Any]]:
    graph = load_augmented_skills_graph(repo_root=repo_root or _repo_root())
    out: dict[str, dict[str, Any]] = {}
    for row in graph.get("skill_rows") or []:
        if isinstance(row, dict):
            sid = str(row.get("skill_id") or "").strip()
            if sid:
                out[sid] = row
    return out


def _bundle_allowed_metric_outcome_ids(bundle: dict[str, Any]) -> list[str]:
    """Return graph-native metric outcome IDs linked to this bundle."""
    return [str(x) for x in (bundle.get("linked_metric_outcome_ids") or []) if str(x).strip()]


def _metric_label(metric_id: str) -> str:
    node = _ibm_metric_outcome_nodes().get(metric_id) or {}
    label = str(node.get("metric") or "").strip()
    return f"{metric_id} | {label}" if label else metric_id


def _mechanism_vocab_from_bundle(bundle: dict[str, Any]) -> list[str]:
    """Structured tokens from bundle scope signals — not archive/base prose."""
    tokens: list[str] = []
    for sig in (bundle.get("architecture_scope_signals") or []) + (
        bundle.get("executive_scope_signals") or []
    ):
        s = str(sig).strip()
        if not s:
            continue
        # Short keyword phrases only (max 6 words per token).
        words = s.split()
        if len(words) <= 6:
            tokens.append(s)
        else:
            # Extract known tech tokens from longer signals.
            for kw in (
                "AWS",
                "microservices",
                "cloud-native",
                "DevSecOps",
                "CI/CD",
                "HPC",
                "BI",
                "data models",
                "decision support",
                "reference architecture",
                "accelerator",
                "pre-sales",
                "offering",
                "metadata",
                "audit",
                "stress testing",
                "IBM-AWS",
                "alliance",
                "co-sell",
                "value-realization",
                "value realization",
                "adoption progress",
                "adoption",
                "expansion readiness",
                "platform migration",
                "data readiness",
                "stakeholder alignment",
                "account reviews",
                "data lineage",
                "observability",
            ):
                if kw.lower() in s.lower() and kw not in tokens:
                    tokens.append(kw)
    return tokens[:8]


def build_ibm_role_episode_section_packet(
    section_id: str,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Build machine-readable role episode packet for a section (C0.3 / proof_pool metadata)."""
    bundles = get_bundles_for_section(section_id)
    skill_index = _skill_rows_by_id(repo_root)
    bundle_records: list[dict[str, Any]] = []
    for bundle in bundles:
        is_valid, violations = validate_bundle(bundle)
        if not is_valid:
            raise ValueError(
                f"Invalid role episode bundle {bundle.get('role_episode_bundle_id')}: {violations}"
            )
        skill_nodes: list[dict[str, Any]] = []
        for sid in bundle.get("graph_skill_node_ids") or []:
            row = skill_index.get(str(sid))
            if row:
                skill_nodes.append(
                    {
                        "skill_id": sid,
                        "allowed_phrases": list(row.get("allowed_phrases") or [])[:6],
                        "activation_status": row.get("activation_status"),
                        "confidence_grade": row.get("confidence_grade"),
                    }
                )
        bundle_records.append(
            {
                "role_episode_bundle_id": bundle["role_episode_bundle_id"],
                "employer": bundle["employer"],
                "employer_node_id": bundle["employer_node_id"],
                "title": role_episode_bundle_title(bundle),
                "time_window": employment_time_window(IBM_EMPLOYER_NODE_ID),
                "graph_skill_node_ids": list(bundle.get("graph_skill_node_ids") or []),
                "linked_source_fact_ids": list(bundle.get("linked_source_fact_ids") or []),
                "linked_archive_signal_ids": list(bundle.get("linked_archive_signal_ids") or []),
                "allowed_metric_outcome_ids": _bundle_allowed_metric_outcome_ids(bundle),
                "held_metrics": list(bundle.get("held_metrics") or []),
                "excluded_metrics": list(bundle.get("excluded_metrics") or []),
                "executive_scope_signals": list(bundle.get("executive_scope_signals") or []),
                "architecture_scope_signals": list(bundle.get("architecture_scope_signals") or []),
                "operating_context": bundle.get("operating_context"),
                "bullet_intent": bundle.get("bullet_intent"),
                "claim_action": bundle.get("claim_action"),
                "claim_scope": bundle.get("claim_scope"),
                "claim_outcome": bundle.get("claim_outcome"),
                "graph_bundle_story": {
                    "claim_action": bundle.get("claim_action"),
                    "claim_scope": bundle.get("claim_scope"),
                    "claim_outcome": bundle.get("claim_outcome"),
                },
                "section_eligibility": list(bundle.get("section_eligibility") or []),
                "bound_skills": skill_nodes,
            }
        )
    return {
        "section_id": section_id,
        "employer": IBM_EMPLOYER_ID,
        "employer_node_id": IBM_EMPLOYER_NODE_ID,
        "time_window": employment_time_window(IBM_EMPLOYER_NODE_ID),
        "role_episode_bundles": bundle_records,
        "role_episode_bundle_ids": [b["role_episode_bundle_id"] for b in bundle_records],
        "consumption_mode": "role_episode_bundle_required",
        "flat_skill_only_forbidden": True,
        "promotable_metric_outcome_ids": list(PROMOTABLE_METRIC_OUTCOME_IDS),
        "forbidden_metric_substrings": list(FORBIDDEN_METRIC_SUBSTRINGS),
    }


def attach_role_episode_bundles_to_proof_pool_metadata(
    meta: dict[str, Any],
    *,
    section_id: str,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Merge role episode bundle packet into proof_pool_metadata (ibm_* sections only)."""
    if section_id not in ("ibm_bullets", "ibm_narrative"):
        return meta
    packet = build_ibm_role_episode_section_packet(section_id, repo_root=repo_root)
    out = dict(meta)
    out["role_episode_bundle_consumption"] = True
    out["role_episode_bundle_consumption_mode"] = "role_episode_bundle_required"
    out["role_episode_bundles"] = packet["role_episode_bundles"]
    out["role_episode_bundle_ids"] = packet["role_episode_bundle_ids"]
    out["ibm_role_episode_section_packet"] = packet
    out["graph_expansion_consumes_role_episode_bundles"] = True
    out["flat_skill_only_graph_context_forbidden"] = True
    if section_id == "ibm_bullets":
        plan = out.get("selected_graph_evidence_plan") if isinstance(out.get("selected_graph_evidence_plan"), dict) else {}
        frozen_slot_map = plan.get("ibm_bullet_slot_bundle_map_resolved") or out.get("ibm_bullet_slot_bundle_map_resolved")
        role_key = str(plan.get("role_family_key") or plan.get("target_role_profile") or out.get("role_family_key") or "")
        slot_bundle_map = (
            dict(frozen_slot_map)
            if isinstance(frozen_slot_map, dict) and frozen_slot_map
            else resolve_ibm_bullet_slot_bundle_map_with_fallback(role_key, repo_root=repo_root)
        )
        out["ibm_bullet_slot_bundle_map_resolved"] = slot_bundle_map
    return out


def is_flat_skill_only_graph_packet(packet: dict[str, Any]) -> bool:
    """True when graph context is only flat skills without role episode bundle binding."""
    if packet.get("role_episode_bundle_id") or packet.get("role_episode_bundle_ids"):
        return False
    if packet.get("role_episode_bundles"):
        return False
    bundles = packet.get("ibm_role_episode_section_packet") or {}
    if isinstance(bundles, dict) and bundles.get("role_episode_bundles"):
        return False
    # Flat skill list only: has graph_skill_node_ids but no bundle id.
    if packet.get("graph_skill_node_ids") and not packet.get("role_episode_bundle_id"):
        return True
    if packet.get("bound_skills") and not packet.get("role_episode_bundle_id"):
        return True
    return False


def assert_ibm_section_may_consume_graph_context(context: dict[str, Any]) -> None:
    """Guard: IBM sections require role_episode_bundle_id before graph context use."""
    assert_role_episode_bundle_id_present(context)
    if is_flat_skill_only_graph_packet(context):
        raise ValueError(
            "IBM section graph context is flat skill-only; "
            "role_episode_bundle_id and bundle packet required."
        )


def assert_ibm_role_episode_evidence_pack_has_no_forbidden_leaks(pack_text: str) -> None:
    blob = str(pack_text or "")
    hits = [s for s in IBM_FORBIDDEN_C0_PROMPT_SUBSTRINGS if s in blob]
    if hits:
        raise ValueError(
            f"IBM role episode evidence pack contains forbidden template leakage: {hits}"
        )


IBM_UNANCHORED_JARGON: tuple[str, ...] = (
    "dimensional modeling",
    "semantic view",
    "semantic views",
    "semantic layer",
    "lineage control",
    "lineage controls",
    "metadata lineage",
)


def format_ibm_role_episode_evidence_pack(
    runtime_payload: dict[str, Any],
    *,
    section_id: str = "ibm_bullets",
) -> str:
    """C0 body: IBM role episode bundles as proof authority (ibm_bullets slot layout or narrative list)."""
    from apps_rg.runtime.sections.graph_evidence_contract import metric_derivative_fact_id

    packet = build_ibm_role_episode_section_packet(section_id)
    runtime_payload["ibm_role_episode_section_packet"] = packet
    runtime_payload["role_episode_bundle_ids"] = packet["role_episode_bundle_ids"]

    plan = runtime_payload.get("selected_fact_plan") or {}
    selection_method = str(plan.get("selection_method") or "ibm_role_episode_bundle")
    allowed_fact_ids_raw = list(runtime_payload.get("allowed_fact_ids") or [])

    header_lines = [
        f"{IBM_ROLE_EPISODE_EVIDENCE_MARKER} "
        "(proof substrate — compose from role_episode_bundle_id + bound_skills + proof atoms):",
        *_AUTHORITY_HEADER_LINES,
        f"- selection_method: {selection_method}",
        "- Each bullet/narrative claim MUST cite role_episode_bundle_id in change_log.",
        "- skill_id alone is not proof; linked_source_fact_ids and allowed_metric_outcome_ids bind claims.",
        "- Do NOT copy, paraphrase, or lightly rewrite base-resume or archive bullet wording.",
        f"- HOLD and DO_NOT_PROMOTE metrics are forbidden in output ({ibm_held_metric_figures_label()}).",
    ]
    if section_id == "ibm_bullets":
        header_lines.append(ibm_held_figure_slot_exemption_rule())
    if allowed_fact_ids_raw:
        ordered = sorted(str(x) for x in allowed_fact_ids_raw)
        header_lines.append(
            "\nALLOWED_SOURCE_FACT_IDS "
            "(claim_ledger.source_fact_ids must cite only these IDs):"
        )
        for fid in ordered:
            header_lines.append(f"- {fid}")

    evidence = intro_writer_evidence_block(runtime_payload) if section_id == "ibm_narrative" else ""
    _plan_fact_by_slot: dict[str, dict[str, Any]] = {}
    for _pf in (plan.get("facts") or []):
        if isinstance(_pf, dict):
            _plan_fact_by_slot[str(_pf.get("fact_id") or "").strip()] = _pf

    def _slot_allocated_metric_id(slot_fact: dict[str, Any]) -> str:
        direct = str(
            slot_fact.get("metric_outcome_id")
            or slot_fact.get("selected_metric_outcome_id")
            or ""
        ).strip()
        if direct:
            return direct
        for key in ("metric_outcome_ids", "selected_metric_ids"):
            vals = slot_fact.get(key)
            if isinstance(vals, (list, tuple)):
                for item in vals:
                    s = str(item or "").strip()
                    if s:
                        return s
        return ""

    _allocated_metric_ids: list[str] = []
    if _plan_fact_by_slot and section_id == "ibm_bullets":
        for _sf in _plan_fact_by_slot.values():
            _smid = _slot_allocated_metric_id(_sf)
            if _smid and _smid not in _allocated_metric_ids:
                _allocated_metric_ids.append(_smid)
        header_lines.append(
            "\nPROMOTABLE_METRIC_OUTCOME_IDS "
            "(metric claims allowed ONLY on slots explicitly assigned that metric):"
        )
        if _allocated_metric_ids:
            for mid in _allocated_metric_ids:
                header_lines.append(f"- {_metric_label(mid)}")
        else:
            header_lines.append("- (none - all active slots are qualitative; do NOT emit numeric metrics)")
    elif section_id == "ibm_narrative" and evidence:
        header_lines.append("\nPROMOTABLE_METRIC_OUTCOME_IDS: none. This sentence states no figure; the bullets carry them.")
    else:
        header_lines.append(
            "\nPROMOTABLE_METRIC_OUTCOME_IDS "
            "(metric claims allowed only when bound to these IDs):"
        )
        for mid in PROMOTABLE_METRIC_OUTCOME_IDS:
            header_lines.append(f"- {_metric_label(mid)}")

    header = "\n".join(header_lines)

    if section_id == "ibm_narrative" and evidence:
        # The judges' own rows, word for word. Every other episode of the employer stays out: the writer could
        # build its sentence on work the judges were never shown.
        out = f"{header}\n\n{evidence}"
        assert_ibm_role_episode_evidence_pack_has_no_forbidden_leaks(out)
        return out
    if section_id == "ibm_narrative":
        blocks = [_format_narrative_bundle_block(b, skill_index=_skill_rows_by_id()) for b in packet["role_episode_bundles"]]
        out = header + "\n\n" + "\n\n".join(blocks)
        assert_ibm_role_episode_evidence_pack_has_no_forbidden_leaks(out)
        return out

    # ibm_bullets: one block per bul_ibm_* slot bound to primary bundle.
    skill_index = _skill_rows_by_id()
    meta = runtime_payload.get("proof_pool_metadata") if isinstance(runtime_payload.get("proof_pool_metadata"), dict) else {}
    resolved_slot_map = (
        plan.get("ibm_bullet_slot_bundle_map_resolved")
        or meta.get("ibm_bullet_slot_bundle_map_resolved")
        or runtime_payload.get("ibm_bullet_slot_bundle_map_resolved")
    )
    if not isinstance(resolved_slot_map, dict) or not resolved_slot_map:
        role_key = str(
            plan.get("role_family_key")
            or plan.get("target_role_profile")
            or meta.get("role_family_key")
            or ""
        )
        resolved_slot_map = resolve_ibm_bullet_slot_bundle_map_with_fallback(role_key)
    runtime_payload["ibm_bullet_slot_bundle_map_resolved"] = dict(resolved_slot_map)
    if isinstance(meta, dict):
        meta["ibm_bullet_slot_bundle_map_resolved"] = dict(resolved_slot_map)
    active_slots = [s for s in IBM_BULLET_SLOT_IDS if s in _plan_fact_by_slot] if _plan_fact_by_slot else list(IBM_BULLET_SLOT_IDS)
    _resultless_slots = resultless_bullet_slot_ids(plan)
    slot_blocks: list[str] = []
    grounding_corpora: list[str] = []
    for slot_id in active_slots:
        _slot_fact = _plan_fact_by_slot.get(slot_id) or {}
        bundle_id = str(_slot_fact.get("role_episode_bundle_id") or "").strip() or str(resolved_slot_map.get(slot_id) or IBM_BULLET_SLOT_BUNDLE_MAP.get(slot_id, ""))
        bundle = get_bundle_by_id(bundle_id) if bundle_id else None
        if not bundle:
            slot_blocks.append(f"{slot_id} | ERROR: missing bundle {bundle_id}")
            continue

        allowed_metrics = _bundle_allowed_metric_outcome_ids(bundle)
        slot_allowed: list[str] = [slot_id]
        vocab = _mechanism_vocab_from_bundle(bundle)
        _mr = str(_slot_fact.get("metric_raw") or "").strip()
        _smid = _slot_allocated_metric_id(_slot_fact)
        is_qualitative_slot = bool(_plan_fact_by_slot) and not (_mr or _smid)
        if _plan_fact_by_slot:
            if not is_qualitative_slot:
                slot_metric_display = [_metric_label(_smid)] if _smid else [_mr]
            else:
                slot_metric_display = "(none - qualitative slot; do NOT emit any numeric metric)"
        else:
            slot_metric_display = [_metric_label(mid) for mid in allowed_metrics] or "(none)"

        _raw_outcome = str(bundle.get("claim_outcome") or "").strip()
        if is_qualitative_slot:
            _slot_outcome = (
                "none approved for this slot"
                if slot_id in _resultless_slots
                else "Qualitative business outcome only (do NOT emit any numeric metric from bundle metadata)."
            )
        else:
            _slot_outcome = slot_business_outcome(plan, bundle_id, _raw_outcome)
        # A qualitative slot keeps its episode's verified results, stated without their figures, unless the prompt
        # tells it that it has no approved result: the figure is withheld because another line of the resume states
        # that result, and told again in words it reads as a second gain (both reviewers refused it for IBM's $10M).
        _results_without_figure = (
            [
                str(row.get("claim_text") or "").strip()
                for row in approved_promotable_metric_evidence(section_id, bundle_ids={bundle_id})
                if str(row.get("claim_text") or "").strip()
            ]
            if is_qualitative_slot and slot_id not in _resultless_slots
            else []
        )

        lines = [
            f"{slot_id} | compose_one_bullet_from:",
            f"  role_episode_bundle_id: {bundle_id}",
            f"  employer: {bundle.get('employer')} | time_window: {employment_time_window(IBM_EMPLOYER_NODE_ID)}",
            f"  title: {role_episode_bundle_title(bundle)}",
            f"  allowed_source_fact_ids: {list(bundle.get('linked_source_fact_ids') or []) + [slot_id]}",
            f"  allowed_metric_outcome_ids: {slot_metric_display}",
            f"  graph_business_outcome: {_slot_outcome}",
            "  executive_scope_signals:",
        ]
        for sig in slot_own_signals(plan, bundle_id, bundle.get("executive_scope_signals")):
            lines.append(f"    - {sig}")
        _slot_anchor = _slot_fact.get("fact_anchor") if isinstance(_slot_fact.get("fact_anchor"), dict) else {}
        _raw_chunk = str(
            _slot_anchor.get("resolved_raw_chunk")
            or _slot_fact.get("raw_chunk")
            or ""
        ).strip()
        skill_ids = list(bundle.get("graph_skill_node_ids") or [])
        _allowed_phrase_blob = " ".join(
            str(p)
            for sid in skill_ids
            for p in ((skill_index.get(sid) or {}).get("allowed_phrases") or [])[:5]
        ).lower()
        _grounding_corpus = f"{_raw_chunk.lower()} {_allowed_phrase_blob}".strip()
        grounding_corpora.append(_grounding_corpus if _raw_chunk else "")
        _unanchored_jargon = IBM_UNANCHORED_JARGON
        _arch_signals = [
            str(sig).strip()
            for sig in slot_own_signals(plan, bundle_id, bundle.get("architecture_scope_signals"))
            if str(sig).strip()
            and not (
                _raw_chunk
                and any(
                    tok in str(sig).lower() and tok not in _grounding_corpus
                    for tok in _unanchored_jargon
                )
            )
        ]
        if _arch_signals:
            lines.append("  architecture_scope_signals:")
            for sig in _arch_signals:
                lines.append(f"    - {sig}")
        lines.append(f"  operating_context: {bundle.get('operating_context')}")
        for _result in _results_without_figure:
            lines.append(
                f"  verified_result_without_figure: {mask_unallocated_figures(_result, frozenset())} "
                "(this slot states no figure: state this result in words without its number)"
            )
        lines.append(
            "  bullet_intent: Compose a bullet grounded in slot_fact_story that says what was done and what it was for. "
            "This slot has no approved result: state none, and no number."
            if is_qualitative_slot and slot_id in _resultless_slots
            else "  bullet_intent: Compose a qualitative, outcome-oriented bullet grounded in slot_fact_story with NO numeric metric."
            if is_qualitative_slot
            else f"  bullet_intent: {slot_own_intent(plan, bundle_id, bundle.get('bullet_intent'))}"
        )
        lines.append("  graph_bundle_story:")
        lines.append(f"    claim_action: {bundle.get('claim_action')}")
        lines.append(f"    claim_scope: {bundle.get('claim_scope')}")
        lines.append(f"    claim_outcome: {_slot_outcome}")
        _story = str(_slot_fact.get("claim_text") or "").strip()
        if _story or _raw_chunk:
            lines.append(
                "  slot_fact_story (X1D GRADING ANCHOR — this bullet MUST restate THIS activity "
                "and name ONLY technical mechanisms that bound_skills.allowed_phrases or the "
                "verbatim_grounding_anchor/raw_chunk below name, said in plain words (RESTATE SOURCE WORDING PLAINLY); "
                "NEVER invent ungrounded technical sub-phrases such as 'dimensional BI semantic views' or 'metadata "
                "lineage controls' that nothing below names. EVERY bullet must ALSO satisfy ALL of: "
                "(1) open with an active executive verb that claims no more ownership than this slot's evidence "
                "states (a delivery verb such as Built, Delivered, Designed or Architected; Led, Directed or Owned "
                "only for what a statement says the candidate led, directed or owned, with the object that "
                "statement gives: owning a role within an effort is not owning the effort; never "
                "the ledger's weak verb like 'Conducted'); (2) carry an organizational scale signal "
                "(enterprise/portfolio/cross-functional); (3) name >=1 concrete technology or "
                "mechanism that the evidence below names — a bullet with zero named tech fails "
                "the deterministic specificity gate even when the story is faithful):"
            )
            # The writer is never handed a held figure this slot may not state (the hold gate's own
            # match and slot exemptions); the anchor shows the placeholder in its place.
            if _story:
                lines.append(f"    activity: {redact_ibm_held_figures(_story, slot_id=slot_id)[:400]}")
            if _raw_chunk:
                lines.append(
                    f"    verbatim_grounding_anchor (raw_chunk): {redact_ibm_held_figures(_raw_chunk, slot_id=slot_id)[:600]}"
                )
            _mr = str(_slot_fact.get("metric_raw") or "").strip()
            # Only a quantified allocated metric is the slot's mandatory metric proof (the C0.3
            # allocation froze the proof on the plan fact); a mechanism-label metric is a delivery detail.
            _proof_kind, _proof_text = experience_bullet_mandatory_proof(_slot_fact)
            if _mr and _proof_kind == BULLET_PROOF_QUANTIFIED_METRIC:
                _wordings = ibm_approved_result_wordings(_mr)
                lines.append(
                    f"    approved_metric: {_wordings[0] if _wordings else _mr} ({bullet_quantified_proof_note(_mr, _wordings[0] if _wordings else '')})"
                )
            elif _mr:
                lines.append(f"    approved_metric: {_mr} ({bullet_unquantified_metric_note(_mr, _proof_text)})")
                if _proof_kind == BULLET_PROOF_BUSINESS_OUTCOME and _proof_text:
                    lines.append(f"    {bullet_business_outcome_proof_rule(_proof_text)}")
            else:
                lines.append("    approved_metric: (none — qualitative bullet)")
            if _sibling_rule := bullet_sibling_figures_rule(_slot_fact.get(BULLET_SIBLING_FIGURES_KEY)):
                lines.append(f"    {_sibling_rule}")

        if skill_ids:
            lines.append("  bound_skills (graph authority — allowed_phrases anchors only):")
            for sid in skill_ids:
                sk = skill_index.get(sid) or {}
                phrases = redact_ibm_held_figures(", ".join(list(sk.get("allowed_phrases") or [])[:5]), slot_id=slot_id)
                lines.append(f"    - {sid} | allowed_phrases: {phrases}")
        lines.append("  proof_atoms (structured tokens only — no prose):")
        if vocab:
            _filtered_vocab = [
                tok
                for tok in vocab
                if not (
                    _raw_chunk
                    and any(
                        uj in str(tok).lower() and uj not in _grounding_corpus
                        for uj in _unanchored_jargon
                    )
                )
            ]
            if _filtered_vocab:
                lines.append(f"    - mechanism_vocab: {_filtered_vocab}")

        slot_blocks.append("\n".join(lines))

    from apps_rg.runtime.judges.judge_evidence_statements import (
        judge_evidence_statements,
        render_judge_evidence_block,
        section_redactor,
    )
    from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence
    from apps_rg.runtime.judges.section_role_needs_block import render_writer_role_needs_block, section_role_needs
    from apps_rg.runtime.sections.ibm_bullets.metric_repairs import ibm_bullets_judge_fact_packet

    header_row = runtime_payload.get("ibm_header")
    statements = judge_evidence_statements(
        attach_episode_evidence(
            ibm_bullets_judge_fact_packet(
                ibm_facts=[dict(f) for f in plan.get("facts") or [] if isinstance(f, dict)],
                ibm_header=dict(header_row) if isinstance(header_row, dict) else {},
            )
        ),
        redact=section_redactor(section_id, plan),
    )
    # The writer view leaves out a statement whose specialist term (dimensional models, semantic views,
    # lineage controls) no slot's source chunk or bound skill phrases state: the slot cannot claim it,
    # so offering it would invite an unanchored claim. The judges still read it; it is never stated.
    corpus = " ".join(grounding_corpora)
    statements = tuple(
        st for st in statements
        if not (corpus and any(tok in st.text.lower() and tok not in corpus for tok in IBM_UNANCHORED_JARGON))
    )
    judge_block = render_judge_evidence_block(
        statements,
        role_needs_block=render_writer_role_needs_block(section_id, section_role_needs(section_id, plan)),
        bullet_lane=section_id.endswith("_bullets"),
    )
    out = header + "\n\n" + "\n\n".join(slot_blocks) + (f"\n\n{judge_block}" if judge_block else "")
    assert_ibm_role_episode_evidence_pack_has_no_forbidden_leaks(out)
    return out


def _format_narrative_bundle_block(
    bundle_record: dict[str, Any],
    *,
    skill_index: dict[str, dict[str, Any]],
) -> str:
    bid = bundle_record.get("role_episode_bundle_id", "")
    lines = [
        f"ROLE_EPISODE_BUNDLE {bid}:",
        f"  employer: {bundle_record.get('employer')} | time_window: {bundle_record.get('time_window') or employment_time_window(IBM_EMPLOYER_NODE_ID)}",
        f"  title: {bundle_record.get('title')}",
        f"  graph_skill_node_ids: {bundle_record.get('graph_skill_node_ids')}",
        f"  linked_source_fact_ids: {bundle_record.get('linked_source_fact_ids')}",
        f"  allowed_metric_outcome_ids: {[_metric_label(str(mid)) for mid in (bundle_record.get('allowed_metric_outcome_ids') or [])]}",
        f"  operating_context: {bundle_record.get('operating_context')}",
        f"  bullet_intent: {bundle_record.get('bullet_intent')}",
        f"  graph_bundle_story: {bundle_record.get('graph_bundle_story')}",
        "  Synthesize one IBM role arc sentence from these bundles — do not recap each bullet line.",
    ]
    bound = bundle_record.get("bound_skills") or []
    if bound:
        lines.append("  bound_skills (graph authority — vocabulary anchors only):")
        for sk in bound:
            if not isinstance(sk, dict):
                continue
            sid = str(sk.get("skill_id") or "")
            phrases = redact_ibm_held_figures(", ".join(list(sk.get("allowed_phrases") or [])[:5]))
            lines.append(f"    - {sid} | allowed_phrases: {phrases}")
    return "\n".join(lines)


def scan_forbidden_metrics_in_text(text: str, *, slot_id: str = "") -> list[str]:
    """The held IBM figures ``text`` states (canonical spelling), minus ``slot_id``'s own exemptions.

    The one matcher every IBM hold gate, the IBM prompt redaction and the model-free preflight use
    (``metric_lexical_primitives.scan_ibm_held_figures``).
    """
    return scan_ibm_held_figures(text, slot_id=slot_id)


# Backward-compatible alias used by ibm_bullets_graph_evidence / PA.
def format_ibm_graph_bullet_evidence_pack(runtime_payload: dict[str, Any]) -> str:
    return format_ibm_role_episode_evidence_pack(runtime_payload, section_id="ibm_bullets")


__all__ = [
    "GRAPH_BULLET_EVIDENCE_PACK_MARKER",
    "IBM_BULLET_SLOT_BUNDLE_MAP",
    "IBM_BULLET_SLOT_IDS",
    "IBM_METRIC_PROTECTED_BULLET_SLOT_IDS",
    "IBM_ROLE_EPISODE_EVIDENCE_MARKER",
    "PROMOTABLE_METRIC_OUTCOME_IDS",
    "FORBIDDEN_METRIC_SUBSTRINGS",
    "attach_role_episode_bundles_to_proof_pool_metadata",
    "assert_ibm_role_episode_evidence_pack_has_no_forbidden_leaks",
    "assert_ibm_section_may_consume_graph_context",
    "build_ibm_role_episode_section_packet",
    "format_ibm_graph_bullet_evidence_pack",
    "format_ibm_role_episode_evidence_pack",
    "is_flat_skill_only_graph_packet",
    "resolve_ibm_bullet_slot_bundle_map",
    "resolve_ibm_bullet_slot_bundle_map_with_fallback",
    "scan_forbidden_metrics_in_text",
]
