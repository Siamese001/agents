"""Bind a section proof pool to the active frozen resume-graph allocation."""
from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str, get_runtime_environ
import json
import os
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator, Mapping

from apps_rg.repository_layout import repository_root
from apps_rg.runtime.c0.graph_skill_embedding_allocation import (
    GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV,
    graph_skill_embeddings_required,
    load_lane_embedding_allowlists,
    validate_lane_embedding_allowlist_authority,
)
from apps_rg.runtime.c0.resume_graph_allocation import (
    ALLOCATION_PLAN_ENV,
    ALLOCATION_USAGE_LEDGER_ENV,
    SECTION_EVIDENCE_CONTRACTS_ENV,
    SECTION_SOURCE_PLANS_ENV,
    WholeResumeAllocationUnboundError,
    build_whole_resume_graph_allocation,
    load_resume_graph_allocation_plan,
    slice_section_plan_for_allocation,
    write_whole_resume_graph_allocation_bundle,
)
from apps_rg.runtime.sections.graph_evidence_contract import (
    build_allowed_fact_ids_for_plan_facts,
    plan_fact_to_employment_bullet_row,
)


def _load_contracts(path: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"section final graph evidence contracts unavailable: {path}") from exc
    if not isinstance(raw, dict):
        raise ValueError("section final graph evidence contracts must be a JSON object")
    return {
        str(section_id): dict(contract)
        for section_id, contract in raw.items()
        if isinstance(contract, Mapping)
    }


def _load_source_section_plans(path: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"frozen C0.3 source section plans unavailable: {path}") from exc
    if not isinstance(raw, dict):
        raise ValueError("frozen C0.3 source section plans must be a JSON object")
    return {
        str(section_id): dict(plan)
        for section_id, plan in raw.items()
        if isinstance(plan, Mapping)
    }


def _active_whole_resume_inputs(
    section_id: str,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    plan_ref = str(get_runtime_env_str(ALLOCATION_PLAN_ENV) or "").strip()
    contracts_ref = str(get_runtime_env_str(SECTION_EVIDENCE_CONTRACTS_ENV) or "").strip()
    if not plan_ref and not contracts_ref:
        return None
    if not plan_ref or not contracts_ref:
        raise ValueError(
            f"{section_id}: incomplete whole-resume graph allocation environment binding"
        )
    plan = load_resume_graph_allocation_plan(Path(plan_ref))
    contracts = _load_contracts(Path(contracts_ref))
    contract = contracts.get(section_id)
    if not contract:
        raise ValueError(f"{section_id}: missing frozen final graph evidence contract")
    return plan, contract


def load_frozen_whole_resume_source_plan(
    section_id: str,
) -> dict[str, Any] | None:
    """Load the exact C0.3 plan sealed by the active whole-resume allocation.

    Section lanes must consume this immutable source plan. Re-running selection
    after allocation can legitimately produce a different ranking or tie order,
    which is not an allowed way to satisfy a frozen whole-run contract.
    """

    active = _active_whole_resume_inputs(section_id)
    if active is None:
        return None
    allocation_plan, contract = active
    source_plans_ref = str(get_runtime_env_str(SECTION_SOURCE_PLANS_ENV) or "").strip()
    if not source_plans_ref:
        raise ValueError(
            f"{section_id}: frozen whole-resume source plan binding is unavailable"
        )
    source_plan = _load_source_section_plans(Path(source_plans_ref)).get(section_id)
    if not source_plan:
        raise ValueError(f"{section_id}: frozen whole-resume source plan is unavailable")

    allocation_digest = str(allocation_plan.get("allocation_plan_digest") or "").strip()
    if contract.get("pass") is not True:
        raise ValueError(f"{section_id}: frozen final evidence contract is not passing")
    if str(contract.get("allocation_plan_digest") or "").strip() != allocation_digest:
        raise ValueError(f"{section_id}: frozen allocation digest mismatch")
    expected_plan_id = str(contract.get("source_section_plan_id") or "").strip()
    expected_digest = str(contract.get("source_section_plan_digest") or "").strip()
    observed_plan_id = str(source_plan.get("plan_id") or "").strip()
    observed_digest = str(source_plan.get("plan_digest") or "").strip()
    if (
        not expected_digest
        or expected_digest != observed_digest
        or (expected_plan_id and expected_plan_id != observed_plan_id)
    ):
        raise ValueError(f"{section_id}: frozen source plan contract binding mismatch")

    assigned_roots = {
        str(row.get("root_id") or "").strip()
        for row in allocation_plan.get("assignments") or []
        if isinstance(row, Mapping)
        and str(row.get("section_id") or "") == section_id
        and str(row.get("root_id") or "").strip()
    }
    # ``facts`` is the compact selected projection.  The allocation may
    # reserve another pre-authorized candidate from the C0.3 traversal
    # universe, so checking assignments against only that compact list rejects
    # valid sealed allocations.  Verify against the authority-bearing decision
    # ledger instead; ``slice_section_plan_for_allocation`` subsequently
    # verifies each exact root/skill/fact/metric path before using it.
    source_authorized_roots = {
        str(row.get("root_id") or row.get("candidate_id") or "").strip()
        for row in source_plan.get("graph_candidate_decision_ledger") or []
        if isinstance(row, Mapping)
        and str(row.get("candidate_type") or "") == "role_episode_root"
        and isinstance(row.get("authority"), Mapping)
        and row["authority"].get("authority_pass") is True
        and str(row.get("root_id") or row.get("candidate_id") or "").strip()
    }
    if (not assigned_roots and section_id not in ("ey_bullets", "ey_narrative")) or not assigned_roots.issubset(source_authorized_roots):
        raise ValueError(f"{section_id}: frozen source-plan authority coverage mismatch")
    return source_plan


def _active_embedding_binding(
    section_id: str,
    *,
    allocation_plan: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    required = graph_skill_embeddings_required()
    allowlists_ref = str(
        get_runtime_env_str(GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV) or ""
    ).strip()
    if not required and not allowlists_ref:
        return None
    if not allowlists_ref:
        raise ValueError(
            f"{section_id}: mandatory graph skill embedding allowlists are unavailable"
        )
    payload = load_lane_embedding_allowlists(Path(allowlists_ref))
    allocation_digest = str(allocation_plan.get("allocation_plan_digest") or "")
    if str(payload.get("allocation_plan_digest") or "") != allocation_digest:
        raise ValueError(
            f"{section_id}: embedding allowlist allocation digest mismatch"
        )
    lane = validate_lane_embedding_allowlist_authority(
        payload,
        repo_root=repository_root(Path(__file__)),
        allocation_plan=allocation_plan,
        section_id=section_id,
    )
    return payload, lane


def _assert_embedding_allocation_parity(
    section_id: str,
    *,
    sliced_plan: Mapping[str, Any],
    lane_binding: Mapping[str, Any],
) -> None:
    allowlists = lane_binding.get("allowlists")
    if not isinstance(allowlists, Mapping):
        raise ValueError(f"{section_id}: embedding allowlist payload is malformed")

    def values(rows: Any, key: str) -> set[str]:
        return {
            str(row.get(key) or "").strip()
            for row in rows or []
            if isinstance(row, Mapping) and str(row.get(key) or "").strip()
        }

    assignments = sliced_plan.get("allocation_assignments") or []
    expected = {
        "skill_ids": values(assignments, "skill_id"),
        "fact_ids": values(assignments, "fact_id"),
        "metric_ids": values(assignments, "metric_outcome_id"),
    }
    for key, expected_values in expected.items():
        observed = {str(value) for value in allowlists.get(key) or []}
        if observed != expected_values:
            raise ValueError(f"{section_id}: embedding {key} allocation parity mismatch")
    assertion_ids = {str(value) for value in allowlists.get("assertion_ids") or []}
    bindings = [
        row
        for row in lane_binding.get("accepted_assertion_bindings") or []
        if isinstance(row, Mapping)
    ]
    if not assertion_ids or assertion_ids != values(bindings, "assertion_id"):
        raise ValueError(f"{section_id}: embedding assertion binding parity mismatch")
    if values(bindings, "skill_id") != expected["skill_ids"]:
        raise ValueError(f"{section_id}: embedding assertion/skill parity mismatch")


def bind_proof_pool_to_resume_graph_allocation(pool: Any) -> Any:
    """Return a new frozen ``SectionProofPool`` narrowed to its allocation slice.

    The slice comes only from the whole-resume allocation the run froze. A lane with no
    allocation bound stops here, before any prompt is compiled or model called, in every mode
    (``WholeResumeAllocationUnboundError``): there is no section-only fallback plan.
    """
    section_id = str(pool.section or "")
    source_plan = dict(pool.selected_fact_plan)
    active = _active_whole_resume_inputs(section_id)
    if active is None:
        raise WholeResumeAllocationUnboundError(section_id)
    allocation_plan, contract = active
    sliced = slice_section_plan_for_allocation(
        section_plan=source_plan,
        allocation_plan=allocation_plan,
        final_evidence_contract=contract,
        section_id=section_id,
    )
    embedding_active = _active_embedding_binding(
        section_id,
        allocation_plan=allocation_plan,
    )
    if embedding_active is not None:
        embedding_payload, embedding_lane = embedding_active
        _assert_embedding_allocation_parity(
            section_id,
            sliced_plan=sliced,
            lane_binding=embedding_lane,
        )
    else:
        embedding_payload, embedding_lane = {}, {}
    facts = [dict(row) for row in sliced.get("facts") or [] if isinstance(row, Mapping)]
    ordered, allowed = build_allowed_fact_ids_for_plan_facts(facts)
    bullet_rows = [plan_fact_to_employment_bullet_row(row) for row in facts]
    metadata = dict(pool.proof_pool_metadata)
    metadata.update(
        {
            "selected_graph_evidence_plan": sliced,
            "resume_graph_allocation_scope": allocation_plan["allocation_scope"],
            "resume_graph_allocation_plan_id": allocation_plan["allocation_plan_id"],
            "resume_graph_allocation_plan_digest": allocation_plan[
                "allocation_plan_digest"
            ],
            "resume_graph_global_uniqueness_claimed": allocation_plan[
                "global_uniqueness_claimed"
            ],
            "final_graph_evidence_contract": dict(contract),
            "final_graph_evidence_contract_digest": str(
                contract.get("contract_digest") or ""
            ),
            "durable_graph_state_mutated": False,
            "frozen_allocation_materialized": True,
            "graph_skill_embeddings_required": graph_skill_embeddings_required(),
            "graph_skill_embeddings_enabled": bool(embedding_lane),
        }
    )
    if embedding_lane:
        embedding_allowlists = dict(embedding_lane.get("allowlists") or {})
        metadata.update(
            {
                "graph_skill_embedding_authority": dict(
                    embedding_payload.get("authority") or {}
                ),
                "graph_skill_embedding_allowlists_digest": str(
                    embedding_payload.get("allowlists_digest") or ""
                ),
                "graph_skill_embedding_lane_allowlist_digest": str(
                    embedding_lane.get("lane_allowlist_digest") or ""
                ),
                "graph_skill_embedding_assertion_ids": list(
                    embedding_allowlists.get("assertion_ids") or []
                ),
                "graph_skill_embedding_skill_ids": list(
                    embedding_allowlists.get("skill_ids") or []
                ),
                "graph_skill_embedding_fact_ids": list(
                    embedding_allowlists.get("fact_ids") or []
                ),
                "graph_skill_embedding_metric_ids": list(
                    embedding_allowlists.get("metric_ids") or []
                ),
                "graph_skill_embedding_assertion_bindings": list(
                    embedding_lane.get("accepted_assertion_bindings") or []
                ),
                "graph_skill_embedding_similarity_is_claim_authority": False,
                "graph_skill_embedding_exact_rehydration_pass": True,
                "graph_skill_embedding_allocation_intersection_pass": True,
            }
        )
    # ``slice_section_plan_for_allocation`` preserves the canonical source
    # plan digest while narrowing its fact rows.  Re-hashing the sliced
    # serialization creates a second, non-authoritative identity and breaks
    # the W7 end-to-end digest chain.
    digest = str(sliced.get("plan_digest") or "").strip()
    if not digest:
        raise ValueError(f"{section_id}: sliced graph plan lacks canonical plan_digest")
    metadata["canonical_section_graph_plan_id"] = sliced.get("plan_id")
    metadata["canonical_section_graph_plan_digest"] = digest
    binding_receipt = metadata.get("graph_selection_binding_receipt")
    if isinstance(binding_receipt, Mapping):
        updated_binding_receipt = dict(binding_receipt)
        updated_binding_receipt.update(
            {
                "canonical_plan_id": sliced.get("plan_id"),
                "canonical_plan_digest": digest,
                "selected_fact_plan_digest": digest,
                "proof_pool_digest": digest,
                "selected_graph_plan_is_selected_fact_plan": True,
                "pass": True,
            }
        )
        metadata["graph_selection_binding_receipt"] = updated_binding_receipt
    assignment_fact_ids = [
        str(row.get("fact_id") or "").strip()
        for row in (sliced.get("allocation_assignments") or [])
        if isinstance(row, Mapping) and str(row.get("fact_id") or "").strip()
    ]
    post_slice_fact_ids = list(
        dict.fromkeys([*list(ordered), *assignment_fact_ids])
    )
    native = metadata.get("native_c03_final_evidence")
    if isinstance(native, Mapping) and post_slice_fact_ids:
        updated_native = dict(native)
        updated_native["selected_source_fact_ids"] = list(
            dict.fromkeys([*list(native.get("selected_source_fact_ids") or []), *post_slice_fact_ids])
        )
        metadata["native_c03_final_evidence"] = updated_native
    c03_pa_meta = metadata.get("c03_pa_metadata")
    if isinstance(c03_pa_meta, Mapping) and post_slice_fact_ids:
        updated_c03_pa = dict(c03_pa_meta)
        updated_c03_pa["c03_allowed_fact_ids"] = list(
            dict.fromkeys([*list(c03_pa_meta.get("c03_allowed_fact_ids") or []), *post_slice_fact_ids])
        )
        metadata["c03_pa_metadata"] = updated_c03_pa
    return replace(
        pool,
        proof_pool_digest=digest,
        selected_fact_plan=sliced,
        allowed_fact_ids_ordered=ordered,
        allowed_fact_ids=allowed,
        bullet_rows=bullet_rows,
        proof_pool_metadata=metadata,
    )


@contextmanager
def bound_whole_resume_graph_allocation(
    *,
    repo_root: Path,
    target_role: str | None = None,
    jd_text: str = "",
    briefing_text: str = "",
) -> Iterator[dict[str, str]]:
    """Bind a frozen whole-resume allocation for an offline audit that resolves lane pools.

    A lane's pool binds only to a whole-resume allocation. Inside a run one is already bound and
    is used as is (yields ``{}``). Outside a run (a closeout audit), this freezes one the way
    Phase 1 does, with the production builder and writer, into a temporary directory, binds it
    for the duration and restores the previous bindings after.
    """
    environ = get_runtime_environ()
    if str(environ.get(ALLOCATION_PLAN_ENV) or "").strip() or str(
        environ.get(SECTION_EVIDENCE_CONTRACTS_ENV) or ""
    ).strip():
        yield {}
        return
    bundle = build_whole_resume_graph_allocation(
        repo_root=Path(repo_root),
        target_role=str(target_role or ""),
        jd_text=jd_text,
        briefing_text=briefing_text,
    )
    names = (
        ALLOCATION_PLAN_ENV,
        ALLOCATION_USAGE_LEDGER_ENV,
        SECTION_EVIDENCE_CONTRACTS_ENV,
        SECTION_SOURCE_PLANS_ENV,
        GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV,
    )
    saved = {name: environ.get(name) for name in names}
    with tempfile.TemporaryDirectory(prefix="whole_resume_allocation_") as scratch:
        refs = write_whole_resume_graph_allocation_bundle(bundle, output_dir=Path(scratch))
        try:
            environ[ALLOCATION_PLAN_ENV] = refs["allocation_plan"]
            environ[ALLOCATION_USAGE_LEDGER_ENV] = refs["usage_ledger"]
            environ[SECTION_EVIDENCE_CONTRACTS_ENV] = refs["section_final_evidence_contracts"]
            environ[SECTION_SOURCE_PLANS_ENV] = refs["section_plans"]
            environ.pop(GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV, None)
            yield refs
        finally:
            for name, value in saved.items():
                if value is None:
                    environ.pop(name, None)
                else:
                    environ[name] = value


__all__ = [
    "bind_proof_pool_to_resume_graph_allocation",
    "bound_whole_resume_graph_allocation",
    "load_frozen_whole_resume_source_plan",
]
