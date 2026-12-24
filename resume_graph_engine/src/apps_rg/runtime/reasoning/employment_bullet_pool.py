"""Employment bullet lanes (Unify / IBM): model pool -> Claude top-N with score floor + regen."""

from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from apps_rg.runtime.contracts.selector_skip_contract import (
    SELECTOR_NO_VERDICT,
    SKIP_NO_RECEIPT,
    is_selector_skipped,
    is_skipped_selection_row,
    selector_skip_receipt,
    skip_reason_text,
)
from apps_rg.runtime.judges.employment_bullet_judge_rubric import (
    EMPLOYMENT_BULLET_RUBRIC_VERSION,
    pool_selector_dimension_ids,
)
from apps_rg.runtime.reasoning.competencies_graph_pool import (
    COMPETENCIES_SC_PATH_COUNT,
    competencies_initial_sc_path_count,
    competencies_max_sc_path_count,
)
from apps_rg.runtime.section_execution_plan import (
    BULLET_LANES,
    DEFAULT_ACTIVE_SC_PATHS,
    MAX_SECTION_ATTEMPTS,
)
from apps_rg.runtime.section_model_limits import (
    SectionModelSSOTError,
    resolve_selector_provider_model,
    selector_role_for_section,
)
from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS
from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS

SLALOM_BULLET_IDS: Final[tuple[str, ...]] = (
    "bul_slalom_001",
    "bul_slalom_002",
    "bul_slalom_003",
    "bul_slalom_004",
)

EMPLOYMENT_BULLET_LANES: Final[frozenset[str]] = frozenset(BULLET_LANES)

# Employment bullets: Claude is the advisory pool selector, not an X1D proof judge.
EMPLOYMENT_BULLET_SELECTOR_PROVIDERS: Final[tuple[str, ...]] = ("anthropic_claude",)
# Backward-compatible name for code that still imports the symbol; validators must not use it
# as a proof-provider roster.
EMPLOYMENT_BULLET_JUDGE_PROVIDERS: Final[tuple[str, ...]] = EMPLOYMENT_BULLET_SELECTOR_PROVIDERS

# Variance-class alignment (2026-06): bullet lanes generate over a FIXED slot count
# (unify=6, ibm=5, insurtech=3, ey=3, slalom=4). Generation variance is handled by the Claude pool
# selector + min_selection_score floor + employment X2 metric/anchor gates, NOT by
# brute-force sampling. Unify/IBM are adaptive: start with 2 paths and expand to 4 only
# when the selector gate reports missing slots or below-threshold winners. EY/InsurTech/Slalom
# run the 2-path SC pool directly.
EMPLOYMENT_BULLET_SC_PATHS: Final[int] = 2
EMPLOYMENT_BULLET_WIDE_MAX_SC_PATHS: Final[int] = DEFAULT_ACTIVE_SC_PATHS
ADAPTIVE_EMPLOYMENT_BULLET_LANES: Final[frozenset[str]] = frozenset(
    {"unify_bullets", "ibm_bullets"}
)
SC_PATH_COUNT_BY_LANE: Final[dict[str, int]] = {
    "slalom_bullets": EMPLOYMENT_BULLET_SC_PATHS,
    "unify_bullets": EMPLOYMENT_BULLET_SC_PATHS,
    "ibm_bullets": EMPLOYMENT_BULLET_SC_PATHS,
    "insurtech_bullets": EMPLOYMENT_BULLET_SC_PATHS,
    "ey_bullets": EMPLOYMENT_BULLET_SC_PATHS,
    "early_career_bullets": EMPLOYMENT_BULLET_SC_PATHS,
}
MAX_SC_PATH_COUNT_BY_LANE: Final[dict[str, int]] = {
    "slalom_bullets": EMPLOYMENT_BULLET_SC_PATHS,
    "unify_bullets": EMPLOYMENT_BULLET_WIDE_MAX_SC_PATHS,
    "ibm_bullets": EMPLOYMENT_BULLET_WIDE_MAX_SC_PATHS,
    "insurtech_bullets": EMPLOYMENT_BULLET_SC_PATHS,
    "ey_bullets": EMPLOYMENT_BULLET_SC_PATHS,
    "early_career_bullets": EMPLOYMENT_BULLET_SC_PATHS,
}

REGEN_EXTRA_PATHS_BY_LANE: Final[dict[str, int]] = {
    lane: 3 for lane in BULLET_LANES
} | {"unify_bullets": 2, "ibm_bullets": 2, "competencies": 4, "ey_bullets": 3, "early_career_bullets": 3}

FINAL_BULLET_COUNT: Final[dict[str, int]] = {
    "slalom_bullets": len(SLALOM_BULLET_IDS),
    "unify_bullets": len(UNIFY_BULLET_IDS),
    "ibm_bullets": len(IBM_BULLET_IDS),
    "insurtech_bullets": 2,
    "ey_bullets": 2,
    "early_career_bullets": 2,
}

CORE_EXPERIENCE_2017_PLUS_EMPLOYERS: Final[tuple[str, ...]] = ("Slalom", "Unify Consulting", "IBM")
PEDIGREE_CAPSULE_PRE_2017_EMPLOYERS: Final[tuple[str, ...]] = ("InsurTech Cloud Solutions", "Ernst & Young / Early Career Roles")
CSUITE_EXPERIENCE_SPACE_SPLIT: Final[dict[str, float]] = {"core_2017_plus": 0.85, "pedigree_capsule_pre_2017": 0.15}

PROOF_UNIQUE_SOURCE_FACT_LANES: Final[frozenset[str]] = frozenset(
    {"insurtech_bullets", "ey_bullets", "early_career_bullets"}
)

REQUIRED_BULLET_IDS: Final[dict[str, tuple[str, ...]]] = {
    "slalom_bullets": SLALOM_BULLET_IDS,
    "unify_bullets": UNIFY_BULLET_IDS,
    "ibm_bullets": IBM_BULLET_IDS,
    "insurtech_bullets": ("bul_insurtech_001", "bul_insurtech_002"),
    "ey_bullets": ("bul_ey_001", "bul_ey_002"),
    "early_career_bullets": ("bul_early_career_001", "bul_early_career_002"),
}

DEFAULT_MIN_SELECTION_SCORE: Final[float] = 0.86


@dataclass(frozen=True)
class EmploymentSelectionGate:
    ok: bool
    section_lane: str
    final_bullet_count: int
    min_score_threshold: float
    slots_passing: tuple[str, ...]
    slots_below_threshold: tuple[str, ...]
    slots_missing: tuple[str, ...]
    bullets_in_merged: int
    unique_source_fact_ids: tuple[str, ...] = ()
    duplicate_source_fact_ids: tuple[str, ...] = ()
    slots_missing_source_fact_ids: tuple[str, ...] = ()
    proof_unique_source_fact_gate_active: bool = False
    #: Filled slots no selector model scored. They count toward ``ok`` as filled, never as a pass.
    slots_selector_skipped: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "section_lane": self.section_lane,
            "final_bullet_count": self.final_bullet_count,
            "min_score_threshold": self.min_score_threshold,
            "slots_passing": list(self.slots_passing),
            "slots_below_threshold": list(self.slots_below_threshold),
            "slots_missing": list(self.slots_missing),
            "bullets_in_merged": self.bullets_in_merged,
            "unique_source_fact_ids": list(self.unique_source_fact_ids),
            "unique_source_fact_count": len(self.unique_source_fact_ids),
            "duplicate_source_fact_ids": list(self.duplicate_source_fact_ids),
            "slots_missing_source_fact_ids": list(self.slots_missing_source_fact_ids),
            "proof_unique_source_fact_gate_active": self.proof_unique_source_fact_gate_active,
            "slots_selector_skipped": list(self.slots_selector_skipped),
        }


def is_employment_bullet_lane(section_lane: str) -> bool:
    return str(section_lane or "").strip().lower() in EMPLOYMENT_BULLET_LANES


def self_consistency_path_override() -> int | None:
    """Explicit operator override for self-consistency sample path count."""

    raw = get_runtime_env_str("APPS_RG_SELF_CONSISTENCY_PATHS", "").strip()
    if not raw:
        return None
    try:
        return max(1, int(raw))
    except ValueError:
        return None


def self_consistency_path_cap() -> int | None:
    """Optional operator ceiling across every provider self-consistency lane."""

    raw = get_runtime_env_str("APPS_RG_SELF_CONSISTENCY_PATH_CAP", "").strip()
    if not raw:
        return None
    try:
        return max(1, int(raw))
    except ValueError:
        return None


def _apply_self_consistency_path_cap(requested: int) -> int:
    cap = self_consistency_path_cap()
    return min(requested, cap) if cap is not None else requested


def ide_cli_frozen_single_draft_active(
    *,
    frozen_allocation_materialized: bool | None = None,
) -> bool:
    """Return True when keyless ide_cli generation should run single-draft passthrough.

    Activates when `uses_ide_cli_generation()` is True, a frozen whole-resume graph
    allocation binds slot contracts (either explicitly flagged or via
    `APPS_RG_RESUME_GRAPH_ALLOCATION_PLAN`), and the caller did not explicitly pin
    `APPS_RG_SELF_CONSISTENCY_PATHS`.
    """
    if self_consistency_path_override() is not None:
        return False
    from apps_rg.runtime.c0.allocation.contracts_and_validation import ALLOCATION_PLAN_ENV

    frozen = (
        bool(frozen_allocation_materialized)
        if frozen_allocation_materialized is not None
        else bool(str(get_runtime_env_str(ALLOCATION_PLAN_ENV, "") or "").strip())
    )
    if not frozen:
        return False
    from apps_rg.runtime.providers.ide_cli_generation import uses_ide_cli_generation

    return uses_ide_cli_generation()


def sc_path_count_for_lane(
    section_lane: str,
    *,
    frozen_allocation_materialized: bool | None = None,
) -> int:
    override = self_consistency_path_override()
    if override is not None:
        return _apply_self_consistency_path_cap(override)
    if ide_cli_frozen_single_draft_active(
        frozen_allocation_materialized=frozen_allocation_materialized
    ):
        return 1
    lane = str(section_lane or "").strip().lower()
    if lane in SC_PATH_COUNT_BY_LANE:
        requested = SC_PATH_COUNT_BY_LANE[lane]
    elif lane == "competencies":
        requested = competencies_initial_sc_path_count()
    else:
        from apps_rg.runtime.reasoning.section_reasoning_intensity import (
            profile_to_requested_kw,
            section_reasoning_profile,
        )

        raw = profile_to_requested_kw(section_reasoning_profile(lane)).get(
            "self_consistency_samples", 1.0
        )
        try:
            requested = max(1, int(float(raw)))
        except (TypeError, ValueError):
            requested = 1
    return _apply_self_consistency_path_cap(requested)


def adaptive_sc_enabled_for_lane(section_lane: str) -> bool:
    lane = str(section_lane or "").strip().lower()
    return lane in ADAPTIVE_EMPLOYMENT_BULLET_LANES


def max_sc_path_count_for_lane(
    section_lane: str,
    *,
    frozen_allocation_materialized: bool | None = None,
) -> int:
    override = self_consistency_path_override()
    if override is not None:
        return _apply_self_consistency_path_cap(override)
    if ide_cli_frozen_single_draft_active(
        frozen_allocation_materialized=frozen_allocation_materialized
    ):
        return 1
    lane = str(section_lane or "").strip().lower()
    if lane in MAX_SC_PATH_COUNT_BY_LANE:
        requested = MAX_SC_PATH_COUNT_BY_LANE[lane]
    elif lane == "competencies":
        requested = competencies_max_sc_path_count()
    else:
        requested = sc_path_count_for_lane(lane)
    return _apply_self_consistency_path_cap(requested)


def regen_extra_path_count_for_lane(section_lane: str) -> int:
    lane = str(section_lane or "").strip().lower()
    if lane == "competencies":
        from apps_rg.runtime.reasoning.competencies_graph_pool import (
            competencies_regen_extra_path_count,
        )

        return competencies_regen_extra_path_count()
    return REGEN_EXTRA_PATHS_BY_LANE.get(lane, 5)


def max_employment_regen_rounds() -> int:
    raw = get_runtime_env_str(
        "APPS_RG_EMPLOYMENT_BULLET_MAX_REGEN_ROUNDS",
        str(max(0, MAX_SECTION_ATTEMPTS - 1)),
    ).strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 2


def min_selection_score_for_lane(section_lane: str) -> float:
    lane = str(section_lane or "").strip().lower().replace("-", "_")
    env_key = f"APPS_RG_{lane.upper()}_MIN_SELECTION_SCORE"
    override = get_runtime_env_str(env_key, "").strip()
    if not override:
        override = get_runtime_env_str("APPS_RG_EMPLOYMENT_BULLET_MIN_SELECTION_SCORE", "").strip()
    if override:
        try:
            return max(0.0, min(1.0, float(override)))
        except ValueError:  # guardian: allow-silent-swallow -- P2 burndown: fail-soft optional boundary
            pass
    return DEFAULT_MIN_SELECTION_SCORE


def build_employment_targeting_context(
    runtime_payload: dict[str, Any],
    *,
    section_lane: str,
) -> dict[str, Any]:
    """JD + briefing + skills proof metadata for Claude selection (targeting only, not proof)."""
    from apps_rg.runtime.reasoning.bullet_fact_entailment import build_slot_entailment_corpus

    from apps_rg.runtime.c0.allocation.contracts_and_validation import ALLOCATION_PLAN_ENV

    pp = runtime_payload.get("proof_pool_metadata") or {}
    sfp = runtime_payload.get("selected_fact_plan") or {}
    lane = str(section_lane or "").strip().lower()
    allowed_fact_ids = [str(x) for x in (runtime_payload.get("allowed_fact_ids") or []) if str(x).strip()]
    frozen_materialized = bool(
        pp.get("frozen_allocation_materialized")
        or (isinstance(sfp, dict) and sfp.get("allocation_assignments"))
        or str(get_runtime_env_str(ALLOCATION_PLAN_ENV, "") or "").strip()
    )
    allocated_slot_count = 0
    if isinstance(sfp, dict):
        alloc_rows = [
            row
            for row in (sfp.get("allocation_assignments") or [])
            if isinstance(row, dict) and str(row.get("section_id") or "").strip() in ("", lane)
        ]
        if alloc_rows:
            allocated_slot_count = len(alloc_rows)
        else:
            slot_prefix = f"bul_{lane.removesuffix('_bullets')}_"
            plan_slot_ids = [
                str(f.get("fact_id") or "").strip()
                for f in (sfp.get("facts") or [])
                if isinstance(f, dict) and str(f.get("fact_id") or "").strip().startswith(slot_prefix)
            ]
            if plan_slot_ids:
                allocated_slot_count = len(dict.fromkeys(plan_slot_ids))
    ctx: dict[str, Any] = {
        "target_title": runtime_payload.get("target_title"),
        "target_company": runtime_payload.get("target_company"),
        "jd_text": (runtime_payload.get("jd_text") or "")[:4000],
        "briefing": (runtime_payload.get("briefing") or "")[:2500],
        "jd_used_as_proof": False,
        "briefing_used_as_proof": False,
        "skills_graph_ref": pp.get("graph_ref") or pp.get("augmented_skills_graph_ref"),
        "proof_pool_type": pp.get("proof_pool_type"),
        "frozen_allocation_materialized": frozen_materialized,
        "selection_method": sfp.get("selection_method") if isinstance(sfp, dict) else None,
        "pool_path_count": sc_path_count_for_lane(lane, frozen_allocation_materialized=frozen_materialized),
        "max_pool_path_count": max_sc_path_count_for_lane(lane, frozen_allocation_materialized=frozen_materialized),
        "adaptive_sc_enabled": adaptive_sc_enabled_for_lane(lane),
        "min_selection_score": min_selection_score_for_lane(lane),
        "final_bullet_count": allocated_slot_count or FINAL_BULLET_COUNT.get(lane, 0),
        "allowed_fact_ids": allowed_fact_ids,
        "selector_requires_valid_candidates": bool(allowed_fact_ids),
    }
    # W4.3 (G15/G17): per-slot numeric-entailment corpus from the C0-pool selected_fact_plan
    ctx["slot_entailment_corpus"] = build_slot_entailment_corpus(lane, sfp)
    ctx["slot_fact_anchors"] = {
        str(f.get("fact_id") or ""): dict(f.get("fact_anchor") or {})
        for f in (sfp.get("facts") or [])
        if isinstance(f, dict) and str(f.get("fact_id") or "") and isinstance(f.get("fact_anchor"), dict)
    }
    # The details this lane must leave to the executive summary: the selector drops candidates
    # that state one, with the same gate the lane's X2 runs (never shown to the selector model).
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        DETAIL_OWNERSHIP_SLICE_KEY,
        RESULTLESS_BULLET_SLOTS_KEY,
        resultless_bullet_slot_ids,
    )

    if resultless := sorted(resultless_bullet_slot_ids(sfp)):
        ctx[RESULTLESS_BULLET_SLOTS_KEY] = resultless

    if isinstance(sfp, dict) and isinstance(sfp.get(DETAIL_OWNERSHIP_SLICE_KEY), dict):
        ctx[DETAIL_OWNERSHIP_SLICE_KEY] = sfp[DETAIL_OWNERSHIP_SLICE_KEY]
    return ctx


def _selection_row_score(row: dict[str, Any]) -> float:
    try:
        return float(row.get("score", 0.0))
    except (TypeError, ValueError):
        return 0.0


def _selection_row_passes(row: dict[str, Any]) -> bool:
    if "passes" not in row:
        return True
    val = row.get("passes")
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("true", "1", "yes")


def _root_source_fact_id(value: Any) -> str:
    return str(value or "").strip().split("_metric_")[0]


def _bullet_source_fact_ids_by_slot(bullets: list[Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for row in bullets:
        if not isinstance(row, dict):
            continue
        bid = str(row.get("bullet_id") or "").strip()
        if not bid:
            continue
        ids: list[str] = []
        for raw in row.get("source_fact_ids") or []:
            fid = _root_source_fact_id(raw)
            if fid and fid not in ids:
                ids.append(fid)
        out[bid] = ids
    return out


def evaluate_employment_selection_quality(
    *,
    section_lane: str,
    required_bullet_ids: tuple[str, ...],
    selections: list[dict[str, Any]],
    merged_parsed: dict[str, Any],
    min_score: float | None = None,
) -> EmploymentSelectionGate:
    """Whether every slot is filled, and by a selection that is good enough where a model scored it.

    A slot no selector model scored has nothing to hold to the score floor. It is reported in
    ``slots_selector_skipped``, never in ``slots_passing``; its quality is for X2 and the X1D judges.
    """
    lane = str(section_lane or "").strip().lower()
    threshold = min_score if min_score is not None else min_selection_score_for_lane(lane)
    n_final = len(required_bullet_ids) if required_bullet_ids else FINAL_BULLET_COUNT.get(lane, 0)
    bullets = merged_parsed.get("bullets") or []
    bullets_n = len(bullets) if isinstance(bullets, list) else 0
    source_ids_by_slot = _bullet_source_fact_ids_by_slot(bullets if isinstance(bullets, list) else [])

    by_bullet: dict[str, dict[str, Any]] = {}
    for row in selections:
        if not isinstance(row, dict):
            continue
        bid = str(row.get("bullet_id") or "").strip()
        if bid:
            by_bullet[bid] = row

    passing: list[str] = []
    below: list[str] = []
    missing: list[str] = []
    skipped: list[str] = []
    slots_missing_source_fact_ids: list[str] = []

    for bid in required_bullet_ids:
        sel = by_bullet.get(bid)
        bullet_present = any(
            isinstance(b, dict) and str(b.get("bullet_id") or "").strip() == bid for b in (bullets or [])
        )
        slot_skipped = is_skipped_selection_row(sel)
        if sel is None or not (slot_skipped or _selection_row_passes(sel)):
            missing.append(bid)
            continue
        if not slot_skipped and _selection_row_score(sel) < threshold:
            below.append(bid)
        elif bullet_present:
            (skipped if slot_skipped else passing).append(bid)
            if lane in PROOF_UNIQUE_SOURCE_FACT_LANES and not source_ids_by_slot.get(bid):
                slots_missing_source_fact_ids.append(bid)
        else:
            missing.append(bid)

    unique_source_fact_ids: list[str] = []
    duplicate_source_fact_ids: list[str] = []
    if lane in PROOF_UNIQUE_SOURCE_FACT_LANES:
        for bid in required_bullet_ids:
            for fid in source_ids_by_slot.get(bid, []):
                if fid in unique_source_fact_ids:
                    if fid not in duplicate_source_fact_ids:
                        duplicate_source_fact_ids.append(fid)
                    continue
                unique_source_fact_ids.append(fid)

    proof_unique_ok = True
    if lane in PROOF_UNIQUE_SOURCE_FACT_LANES:
        proof_unique_ok = (
            len(unique_source_fact_ids) >= n_final
            and not duplicate_source_fact_ids
            and not slots_missing_source_fact_ids
        )

    ok = (
        len(passing) + len(skipped) == n_final
        and bullets_n == n_final
        and not below
        and not missing
        and proof_unique_ok
    )
    return EmploymentSelectionGate(
        ok=ok,
        section_lane=lane,
        final_bullet_count=n_final,
        min_score_threshold=threshold,
        slots_passing=tuple(passing),
        slots_below_threshold=tuple(below),
        slots_missing=tuple(missing),
        bullets_in_merged=bullets_n,
        unique_source_fact_ids=tuple(unique_source_fact_ids),
        duplicate_source_fact_ids=tuple(duplicate_source_fact_ids),
        slots_missing_source_fact_ids=tuple(slots_missing_source_fact_ids),
        proof_unique_source_fact_gate_active=lane in PROOF_UNIQUE_SOURCE_FACT_LANES,
        slots_selector_skipped=tuple(skipped),
    )


def is_employment_pool_generation(gen_meta: dict[str, Any] | None) -> bool:
    mode = str((gen_meta or {}).get("generation_mode") or "")
    return mode.startswith("model_employment_pool") or mode.startswith(
        "retired_provider_employment_pool"
    )


def _load_selector_receipt_and_selections(
    artifact_dir: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The selector's own receipt (``{}`` when none is on disk) and the slot rows it was used for."""
    receipt: dict[str, Any] = {}
    judge_path = artifact_dir / "bullet_pool_claude_selector_judge.json"
    if judge_path.is_file():
        loaded = json.loads(judge_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            receipt = dict(loaded)
    selections: list[dict[str, Any]] = []
    sel_path = artifact_dir / "bullet_pool_selection.json"
    if sel_path.is_file():
        sel_doc = json.loads(sel_path.read_text(encoding="utf-8"))
        if isinstance(sel_doc, dict):
            selections = [s for s in (sel_doc.get("selections") or []) if isinstance(s, dict)]
    return receipt, selections


def _selector_row_without_verdict(
    receipt: dict[str, Any],
    selections: list[dict[str, Any]],
    *,
    lane: str,
    judge_role: str,
    selection_mode: str,
    gate_ok: bool,
    threshold: float,
) -> dict[str, Any] | None:
    """The X1D row of a selector that gave no verdict, or ``None`` when a model really answered.

    No receipt on disk means no call can be shown, so it is a skip, never a pass read off the routing pin.
    A call that failed keeps its own model and error, and still has no pass and no score.
    """
    if not receipt or is_selector_skipped(receipt):
        if not receipt:
            row_reason = next(
                (str(s.get("skip_reason") or "") for s in selections if is_skipped_selection_row(s)), ""
            )
            receipt = selector_skip_receipt(
                section_id=lane, judge_role=judge_role, reason=row_reason or SKIP_NO_RECEIPT
            )
        row = dict(receipt)
        what = f"skipped ({skip_reason_text(row)})"
    elif str(receipt.get("evaluator_mode") or "") != "MODEL_BACKED":
        row = {
            **receipt,
            "evaluator_mode": SELECTOR_NO_VERDICT,
            "provider_status": SELECTOR_NO_VERDICT,
            "selector_call_status": str(receipt.get("provider_status") or receipt.get("evaluator_mode") or ""),
            "decisive_failure": False,
            "normalized_score": None,
            "score": None,
            "pass": None,
        }
        what = f"called and gave no verdict ({row['selector_call_status']})"
    else:
        return None
    row.update(
        section_id=lane,
        judge_role=judge_role,
        advisory_only=True,
        proof_eligible_judge=False,
        threshold=threshold,
        normalized_threshold=threshold,
        selection_mode=selection_mode,
        selection_gate_ok=gate_ok,
        findings=[
            f"Pool selector {what}: {len(selections)} slots filled without a model score, gate_ok={gate_ok}"
        ],
    )
    row.pop("pass_", None)
    return row


def _selector_model_row(section_id: str, *, slot_kind: str) -> tuple[str, str, str]:
    from apps_rg.runtime.reasoning.bullet_pool_sync_helpers import resolve_selector_model_for_slot
    return resolve_selector_model_for_slot(section_id, slot_kind=slot_kind)


def competencies_pool_x1d_judge_rows(
    *,
    artifact_dir: Path,
    section_id: str,
    gen_meta: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Selector receipt row for the competencies graph pool.

    This is the pool-selection receipt, not the formal competencies X1D proof judge. The
    competencies proof judge is model-backed OpenAI and is wired separately in the lane runtime.
    """
    from apps_rg.runtime.judges.competencies_x1d import JUDGE_RUBRIC_VERSION
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        COMPETENCIES_FINAL_CATEGORY_COUNT,
        COMPETENCIES_MIN_CATEGORY_COUNT,
        min_competencies_selection_score,
    )

    lane = str(section_id or "").strip().lower() or "competencies"
    gate = dict((gen_meta or {}).get("selection_gate") or {})
    gate_ok = bool(gate.get("ok"))
    threshold = min_competencies_selection_score()
    n_min = COMPETENCIES_MIN_CATEGORY_COUNT
    n_max = COMPETENCIES_FINAL_CATEGORY_COUNT

    row, selections = _load_selector_receipt_and_selections(artifact_dir)

    # E2E-08 guard: distinguish EMPTY selection input from below-threshold quality failure.
    empty_selection = not selections
    selection_file_present = (artifact_dir / "bullet_pool_selection.json").is_file()
    empty_diagnostic: dict[str, Any] = {}
    if empty_selection:
        # Truthful diagnostic: this is an upstream selector/data condition, not a model
        # judge-quality failure. Stamp an explicit reason so it cannot be mistaken for one.
        diagnostic_reason = (
            "selector_returned_no_candidates" if selection_file_present else "no_selection_input_artifact"
        )
        empty_diagnostic = {
            "provider_status": "BLOCKED_NO_SELECTION",
            "diagnostic_reason": diagnostic_reason,
            "findings": [
                f"Competencies graph pool selector BLOCKED: {diagnostic_reason} "
                f"(0 category selections, selection_file_present={selection_file_present}, "
                f"gate_ok={gate_ok}, target_emit={n_min}-{n_max}). Upstream selector/data condition, "
                f"not a model-quality judge failure."
            ],
        }

    no_verdict = _selector_row_without_verdict(
        row,
        selections,
        lane=lane,
        judge_role="competencies_graph_pool_selector",
        selection_mode=str((gen_meta or {}).get("selection_mode") or "competencies_selector_without_verdict"),
        gate_ok=gate_ok,
        threshold=threshold,
    )
    if no_verdict is not None:
        no_verdict["final_category_count"] = int(gate.get("categories_in_merged") or len(selections))
        no_verdict["empty_selection"] = empty_selection
        no_verdict["selection_file_present"] = selection_file_present
        if empty_selection:
            # Nothing was selected at all, which is a block to look at and not a harmless skip.
            no_verdict["evaluator_mode"] = SELECTOR_NO_VERDICT
            no_verdict.update(empty_diagnostic)
        return [no_verdict]

    from apps_rg.runtime.reasoning.bullet_pool_sync_helpers import apply_selector_mean_and_min_scores
    min_score = apply_selector_mean_and_min_scores(row, selections)
    # A verdict needs at least one category the model itself scored; governed completions carry their own score.
    model_scored = any(not is_skipped_selection_row(s) for s in selections)
    categories_ok = model_scored and all(float(s.get("score") or 0.0) >= threshold for s in selections)
    passed = gate_ok and categories_ok and n_min <= len(selections) <= n_max

    selector_provider_key, selector_model, selector_model_source = _selector_model_row(lane, slot_kind="competencies")
    selector_provider_name = "Anthropic Claude" if selector_provider_key == "anthropic_claude" else "OpenAI ChatGPT"
    row.setdefault("judge_id", f"x1d_{selector_provider_key}_{lane}_pool")
    row.setdefault("provider_name", selector_provider_name)
    # Only the receipt can say which model answered; the routing pin says which one should have.
    row["model_name"] = str(row.get("model_name") or "")
    row["model_requested"] = str(row.get("model_requested") or selector_model)
    row["model_source"] = str(row.get("model_source") or selector_model_source)
    row["provider_key"] = str(row.get("provider_key") or selector_provider_key)
    row["section_id"] = lane
    row["evaluator_mode"] = "MODEL_BACKED"
    row["provider_available"] = True
    row["provider_blocked"] = False
    row["threshold"] = threshold
    row["normalized_threshold"] = threshold
    row["pass"] = passed
    row["pass_"] = passed
    row["decisive_failure"] = not passed
    row["provider_status"] = "MODEL_BACKED_PASS" if passed else "MODEL_BACKED_FAIL"
    row["proof_eligible_judge"] = False
    row["advisory_only"] = True
    row["judge_role"] = "competencies_graph_pool_selector"
    row["rubric_ref"] = "apps_rg/runtime/judges/competencies_x1d.py#graph_pool"
    row["rubric_version"] = JUDGE_RUBRIC_VERSION
    row["selection_mode"] = str(
        (gen_meta or {}).get("selection_mode")
        or "competencies_advisory_selector_required_eight_pass"
    )
    row["min_category_count"] = n_min
    row["max_category_count"] = n_max
    row["final_category_count"] = int(gate.get("categories_in_merged") or len(selections))
    if empty_selection:
        row["empty_selection"] = True
        row["selection_file_present"] = selection_file_present
        row.update(empty_diagnostic)
    else:
        row["empty_selection"] = False
        row["findings"] = [
            (
                f"Competencies graph pool selector: {len(selections)} category selections, "
                f"min_score={min_score:.2f}, threshold={threshold:.2f}, gate_ok={gate_ok}, "
                f"target_emit={n_min}-{n_max}"
            )
        ]
    return [row]


def employment_pool_x1d_judge_rows(
    *,
    artifact_dir: Path,
    section_id: str,
    gen_meta: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Single X1D row from Claude pool selection (multi-path model pool -> top-N pass)."""
    lane = str(section_id or "").strip().lower()
    gate = dict((gen_meta or {}).get("selection_gate") or {})
    gate_ok = bool(gate.get("ok"))
    threshold = min_selection_score_for_lane(lane)

    row, selections = _load_selector_receipt_and_selections(artifact_dir)
    no_verdict = _selector_row_without_verdict(
        row,
        selections,
        lane=lane,
        judge_role="employment_bullet_pool_selector",
        selection_mode=str((gen_meta or {}).get("selection_mode") or "employment_selector_without_verdict"),
        gate_ok=gate_ok,
        threshold=threshold,
    )
    if no_verdict is not None:
        return [no_verdict]

    # The verdict covers the slots the model scored; a slot whose text was replaced afterwards has none.
    scored = [s for s in selections if not is_skipped_selection_row(s)]
    scores = [float(s.get("score") or 0.0) for s in scored if s.get("passes", True) is not False]
    min_score = min(scores) if scores else 0.0
    mean_score = round(sum(scores) / len(scores), 2) if scores else 0.0
    slots_ok = bool(scored) and all(float(s.get("score") or 0.0) >= threshold for s in scored)
    passed = gate_ok and slots_ok

    selector_provider_key, selector_model, selector_model_source = _selector_model_row(
        lane,
        slot_kind="bullets",
    )
    row.setdefault("judge_id", f"x1d_{selector_provider_key}_{lane}_pool")
    row.setdefault(
        "provider_name",
        "Anthropic Claude" if selector_provider_key == "anthropic_claude" else selector_provider_key,
    )
    # Only the receipt can say which model answered; the routing pin says which one should have.
    row["model_name"] = str(row.get("model_name") or "")
    row["model_requested"] = str(row.get("model_requested") or selector_model)
    row["model_source"] = str(row.get("model_source") or selector_model_source)
    row["provider_key"] = str(row.get("provider_key") or selector_provider_key)
    row["section_id"] = lane
    row["evaluator_mode"] = "MODEL_BACKED"
    row["provider_available"] = True
    row["provider_blocked"] = False
    row["score_scale"] = "0_to_1"
    row["score"] = mean_score
    row["normalized_score"] = mean_score
    row["min_slot_score"] = min_score
    row["threshold"] = threshold
    row["normalized_threshold"] = threshold
    row["pass"] = passed
    row["pass_"] = passed
    row["decisive_failure"] = not passed
    row["provider_status"] = "MODEL_BACKED_PASS" if passed else "MODEL_BACKED_FAIL"
    row["proof_eligible_judge"] = False
    row["advisory_only"] = True
    row["judge_role"] = "employment_bullet_pool_selector"
    row["rubric_ref"] = f"apps_rg/runtime/judges/employment_bullet_judge_rubric.py#{lane}"
    row["rubric_version"] = EMPLOYMENT_BULLET_RUBRIC_VERSION
    row["pool_selector_dimensions"] = list(pool_selector_dimension_ids(lane))
    row["selection_mode"] = str(
        (gen_meta or {}).get("selection_mode") or "provider_employment_top_n_pass"
    )
    row["findings"] = [
        (
            f"Employment pool selector: {len(selections)} slots, {len(scored)} model-scored, "
            f"min_score={min_score:.2f}, threshold={threshold:.2f}, gate_ok={gate_ok}"
        )
    ]
    return [row]


__all__ = [
    "ADAPTIVE_EMPLOYMENT_BULLET_LANES",
    "COMPETENCIES_SC_PATH_COUNT",
    "CORE_EXPERIENCE_2017_PLUS_EMPLOYERS",
    "CSUITE_EXPERIENCE_SPACE_SPLIT",
    "DEFAULT_MIN_SELECTION_SCORE",
    "EMPLOYMENT_BULLET_SELECTOR_PROVIDERS",
    "EMPLOYMENT_BULLET_JUDGE_PROVIDERS",
    "EMPLOYMENT_BULLET_LANES",
    "EMPLOYMENT_BULLET_SC_PATHS",
    "EMPLOYMENT_BULLET_WIDE_MAX_SC_PATHS",
    "EmploymentSelectionGate",
    "MAX_SC_PATH_COUNT_BY_LANE",
    "PEDIGREE_CAPSULE_PRE_2017_EMPLOYERS",
    "competencies_pool_x1d_judge_rows",
    "employment_pool_x1d_judge_rows",
    "FINAL_BULLET_COUNT",
    "REGEN_EXTRA_PATHS_BY_LANE",
    "REQUIRED_BULLET_IDS",
    "SC_PATH_COUNT_BY_LANE",
    "build_employment_targeting_context",
    "adaptive_sc_enabled_for_lane",
    "evaluate_employment_selection_quality",
    "ide_cli_frozen_single_draft_active",
    "is_employment_bullet_lane",
    "is_employment_pool_generation",
    "max_employment_regen_rounds",
    "max_sc_path_count_for_lane",
    "min_selection_score_for_lane",
    "regen_extra_path_count_for_lane",
    "sc_path_count_for_lane",
    "self_consistency_path_cap",
    "self_consistency_path_override",
]
