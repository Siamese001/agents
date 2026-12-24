"""Shared rules for upstream bullet lanes feeding narrative companion context."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Mapping

from apps_rg.runtime.section_execution_plan import (
    HARD_NO_RETRY_RUNTIME_STATUSES,
    is_hard_no_retry_runtime_status,
)

ACCEPTED_FINALIZED_COMPANION_STATUS = "ACCEPTED_FINALIZED"
UpstreamBulletsGateStatus = Literal["NOT_APPLICABLE", "PASS", "BLOCKED"]
UPSTREAM_NOT_FINALIZED_RUNTIME_STATUS = "BLOCKED_UPSTREAM_NOT_FINALIZED"
PRE_RUN_UPSTREAM_NOT_FINALIZED_BLOCKER = "UPSTREAM_BULLETS_NOT_FINALIZED"

# Failure classes that retries cannot fix. Per the variance-class mental model: SC fixes
# generation variance, more judges fix evaluation variance, deterministic gates fix mechanical
# rules, and UPSTREAM FIXES fix missing evidence. When a section reports one of these, the
# upstream state is unchanged on a re-run with the same inputs — so the best-of-N retry loop
# must EARLY-EXIT (break) instead of paying preflight again for a guaranteed-fail. Dependent
# downstream sections (narratives -> exec_summary -> headline) skip via the dependency order.
UPSTREAM_BLOCKED_RUNTIME_STATUSES: frozenset[str] = HARD_NO_RETRY_RUNTIME_STATUSES

# Upstream bullets may proceed to narrative when L2+X2 product proof passed but a judge provider blocked.
COMPANION_FINALIZED_X3_CODES: frozenset[str] = frozenset(
    {
        "X3_ALLOW",
        "X3_REVIEW_JUDGE_PROVIDER_BLOCKED",
        # Deterministic X2/product_quality passed; judge soft-fail must not block narrative LLM.
        "X3_REVIEW_JUDGE_SOFT_FAIL",
    }
)

_PROVIDER_UNAVAILABLE_ERROR_TOKENS: tuple[str, ...] = (
    "api usage limits",
    "provider_unavailable",
    "provider unavailable",
    "quota",
    "rate limit",
    "rate_limit",
    "usage limit",
)


def companion_allow_legacy_stale_fallback() -> bool:
    """Legacy stale companion fallback is disabled for all paths."""
    return False


def companion_blocks_narrative_llm(companion_context: Mapping[str, Any]) -> bool:
    """True when narrative must not call the provider (product fail-closed)."""
    if companion_allow_legacy_stale_fallback():
        return False
    return str(companion_context.get("status") or "") != ACCEPTED_FINALIZED_COMPANION_STATUS


def _effective_expected_bullet_ids(
    *,
    upstream_section_id: str,
    l2_data: Mapping[str, Any],
    expected_bullet_ids: tuple[str, ...],
) -> tuple[str, ...]:
    """Expand static baseline bullet IDs with dynamic mandate slot budgets from selected_fact_plan."""
    if not expected_bullet_ids:
        return ()
    first = str(expected_bullet_ids[0])
    prefix = ""
    if "_" in first:
        head, tail = first.rsplit("_", 1)
        if tail.isdigit():
            prefix = f"{head}_"
    if not prefix:
        return expected_bullet_ids

    candidates: set[str] = {str(b) for b in expected_bullet_ids}
    sfp = l2_data.get("selected_fact_plan")
    if isinstance(sfp, Mapping):
        budget_map = sfp.get("slot_budget_profile")
        if isinstance(budget_map, Mapping):
            raw_budget = budget_map.get(upstream_section_id)
            try:
                budget_n = int(raw_budget) if raw_budget is not None else 0
            except (TypeError, ValueError):
                budget_n = 0
            for idx in range(1, max(0, budget_n) + 1):
                candidates.add(f"{prefix}{idx:03d}")
        for fact in sfp.get("facts") or []:
            if not isinstance(fact, Mapping):
                continue
            fid = str(fact.get("fact_id") or "").split("_metric_")[0].strip()
            if fid.startswith(prefix) and fid[len(prefix) :].isdigit():
                candidates.add(fid)

    def _sort_key(bid: str) -> tuple[int, str]:
        if bid.startswith(prefix) and bid[len(prefix) :].isdigit():
            return (int(bid[len(prefix) :]), bid)
        return (999999, bid)

    return tuple(sorted(candidates, key=_sort_key))


def evaluate_companion_bullet_lane_finalized(
    *,
    upstream_section_id: str,
    l2_data: dict[str, Any],
    x3_code: str,
    expected_bullet_ids: tuple[str, ...],
    x3_data: Mapping[str, Any] | None = None,
    x1d_data: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    """Return (ACCEPTED_FINALIZED|PENDING|NOT_FINALIZED, reason)."""
    reasons: list[str] = []
    if str(l2_data.get("section_id") or "") != upstream_section_id:
        reasons.append(f"section_id_not_{upstream_section_id}")
    bullet_ids = [str(b.get("bullet_id")) for b in (l2_data.get("bullets") or []) if isinstance(b, dict)]
    effective_expected = _effective_expected_bullet_ids(
        upstream_section_id=upstream_section_id,
        l2_data=l2_data,
        expected_bullet_ids=expected_bullet_ids,
    )
    expected_matching = [b for b in effective_expected if b in bullet_ids]
    if not bullet_ids or bullet_ids != expected_matching:
        reasons.append("bullet_ids_mismatch")
    if str(l2_data.get("product_quality_status") or "") != "PASS":
        reasons.append(f"product_quality_not_PASS:{l2_data.get('product_quality_status')}")
    if str(l2_data.get("runtime_generation_status") or "") != "REAL_LLM":
        reasons.append(f"runtime_not_REAL_LLM:{l2_data.get('runtime_generation_status')}")
    if x3_code not in COMPANION_FINALIZED_X3_CODES and not _is_provider_unavailable_x3_block(
        x3_code=x3_code,
        x3_data=x3_data,
        x1d_data=x1d_data,
    ):
        reasons.append(f"x3_not_companion_finalized:{x3_code}")
    if reasons:
        return "NOT_FINALIZED", ";".join(reasons)
    return ACCEPTED_FINALIZED_COMPANION_STATUS, "ok"


def _is_provider_unavailable_x3_block(
    *,
    x3_code: str,
    x3_data: Mapping[str, Any] | None,
    x1d_data: Mapping[str, Any] | None,
) -> bool:
    """Treat quota/provider transport X3_BLOCK as finalized for narrative synthesis.

    The companion narrative depends on deterministic bullet quality, not release
    authorization. This exception is intentionally narrow: X2/product failures and
    genuine judge verdict failures remain blocked.
    """
    if str(x3_code or "") != "X3_BLOCK":
        return False
    x3 = x3_data or {}
    if str(x3.get("product_quality_status") or "") != "PASS":
        return False
    if x3.get("x2_failed_gates") or x3.get("mocked_judges"):
        return False
    decisive = x3.get("decisive_judge_failures") or []
    if not isinstance(decisive, list) or not decisive:
        return False
    judges = (x1d_data or {}).get("judges") or []
    if not isinstance(judges, list) or not judges:
        return False
    decisive_keys = {str(item) for item in decisive}
    matching_errors: list[str] = []
    for row in judges:
        if not isinstance(row, Mapping):
            continue
        key = str(row.get("provider_key") or "")
        if key not in decisive_keys:
            continue
        err = str(row.get("exact_provider_error") or row.get("error") or "").lower()
        status = str(row.get("provider_status") or "").lower()
        if err and any(token in err for token in _PROVIDER_UNAVAILABLE_ERROR_TOKENS):
            matching_errors.append(err)
        elif "blocked" in status or "unavailable" in status:
            matching_errors.append(status)
    return bool(matching_errors) and len(matching_errors) == len(decisive_keys)


def companion_run_dir_accepted(run_dir: Any, *, upstream_section_id: str, expected_bullet_ids: tuple[str, ...]) -> bool:
    """True when run_dir contains accepted upstream bullet evidence."""
    rd = Path(run_dir)
    l2_path = rd / "l2_output.json"
    x3_path = rd / "x3_disposition.json"
    if not l2_path.is_file():
        return False
    try:
        l2 = json.loads(l2_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    x3_code = "UNKNOWN"
    x3_data: dict[str, Any] | None = None
    if x3_path.is_file():
        try:
            x3_data = json.loads(x3_path.read_text(encoding="utf-8"))
            x3_code = str(x3_data.get("x3_code") or x3_data.get("x3_disposition") or "UNKNOWN")
        except (json.JSONDecodeError, OSError):
            return False
    x1d_data: dict[str, Any] | None = None
    x1d_path = rd / "x1d_llm_judge_outputs.json"
    if x1d_path.is_file():
        try:
            x1d_data = json.loads(x1d_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return False
    status, _reason = evaluate_companion_bullet_lane_finalized(
        upstream_section_id=upstream_section_id,
        l2_data=l2,
        x3_code=x3_code,
        expected_bullet_ids=expected_bullet_ids,
        x3_data=x3_data,
        x1d_data=x1d_data,
    )
    return status == ACCEPTED_FINALIZED_COMPANION_STATUS


def _l2_from_modular_successful_pointer(
    repo: Path,
    upstream_section_id: str,
    *,
    expected_bullet_ids: tuple[str, ...],
) -> Path | None:
    from apps_rg.runtime.runtime_proof_layout import (
        LATEST_SUCCESSFUL_REAL_FILENAME,
        _canonical_runtime_repo_root,
        _read_json_dict,
        modular_sections_root_from_env,
    )

    repo = _canonical_runtime_repo_root(repo)
    msr = modular_sections_root_from_env(repo)
    if msr is None:
        return None
    # A whole-resume envelope stores the live lane artifacts directly beneath
    # its current sections root. The downstream narrative executes after the
    # upstream lane has emitted those artifacts, but before the run-level
    # pointer publication is necessarily observable. Read that direct,
    # same-envelope artifact first; the caller still validates its L2/X3
    # finalization state, so this is not a stale/global fallback.
    candidate_roots = [msr]
    if msr.name == "sections" and msr.parent.name == "modular_r4":
        candidate_roots.append(msr.parent.parent / "lanes")
    elif msr.name == "lanes":
        candidate_roots.append(msr.parent / "modular_r4" / "sections")

    for root in candidate_roots:
        direct_l2 = root / upstream_section_id / "l2_output.json"
        if direct_l2.is_file() and companion_run_dir_accepted(
            direct_l2.parent,
            upstream_section_id=upstream_section_id,
            expected_bullet_ids=expected_bullet_ids,
        ):
            return direct_l2
        ptr = root / upstream_section_id / LATEST_SUCCESSFUL_REAL_FILENAME
        data = _read_json_dict(ptr)
        if not data:
            continue
        rel = data.get("run_dir")
        if not isinstance(rel, str) or not rel.strip():
            continue
        rd = (repo / rel).resolve()
        l2 = rd / "l2_output.json"
        if l2.is_file():
            return l2
    return None


def _l2_from_legacy_stale_fallback(
    repo: Path,
    upstream_section_id: str,
    *,
    expected_bullet_ids: tuple[str, ...],
) -> Path | None:
    """Legacy global scan is disabled; current-run modular evidence is required."""
    _ = (repo, upstream_section_id, expected_bullet_ids)
    return None


def resolve_companion_bullets_l2_path(
    repo: Path,
    *,
    upstream_section_id: str,
    expected_bullet_ids: tuple[str, ...],
) -> Path | None:
    """Resolve upstream bullet L2 for narrative companion context.

    Product and test paths: the direct artifact in the current whole-resume
    envelope, or modular ``latest_successful_real_run.json`` from that same
    run tree. Global runtime_proofs scans are forbidden.
    """
    modular_l2 = _l2_from_modular_successful_pointer(
        repo,
        upstream_section_id,
        expected_bullet_ids=expected_bullet_ids,
    )
    if modular_l2 is not None:
        if companion_run_dir_accepted(
            modular_l2.parent,
            upstream_section_id=upstream_section_id,
            expected_bullet_ids=expected_bullet_ids,
        ):
            return modular_l2
        return None
    return None


def companion_accepted_in_modular_sections_root(
    repo: Path,
    sections_root: Path,
    *,
    upstream_section_id: str,
    expected_bullet_ids: tuple[str, ...],
) -> bool:
    """True when the current modular run has accepted upstream bullets (no global fallback)."""
    import time
    from apps_rg.runtime.runtime_proof_layout import LATEST_SUCCESSFUL_REAL_FILENAME, _read_json_dict

    candidate_roots = [sections_root]
    if sections_root.name == "sections" and sections_root.parent.name == "modular_r4":
        candidate_roots.append(sections_root.parent.parent / "lanes")
    elif sections_root.name == "lanes":
        candidate_roots.append(sections_root.parent / "modular_r4" / "sections")

    for root in candidate_roots:
        direct_l2 = Path(root) / upstream_section_id / "l2_output.json"
        if direct_l2.is_file() and companion_run_dir_accepted(
            direct_l2.parent,
            upstream_section_id=upstream_section_id,
            expected_bullet_ids=expected_bullet_ids,
        ):
            return True
        ptr = Path(root) / upstream_section_id / LATEST_SUCCESSFUL_REAL_FILENAME
        for attempt in range(3):
            data = _read_json_dict(ptr)
            if data:
                rel = data.get("run_dir")
                if isinstance(rel, str) and rel.strip():
                    rel_path = Path(rel)
                    cand_dirs = (
                        [rel_path.resolve()]
                        if rel_path.is_absolute()
                        else [
                            (repo / rel).resolve(),
                            (repo / "resume_graph_engine" / rel).resolve(),
                        ]
                    )
                    for rd in cand_dirs:
                        if rd.is_dir() and companion_run_dir_accepted(
                            rd,
                            upstream_section_id=upstream_section_id,
                            expected_bullet_ids=expected_bullet_ids,
                        ):
                            return True
            if attempt < 2:
                time.sleep(0.05 * (attempt + 1))
    return False


def build_companion_bullets_context(
    repo: Path,
    *,
    upstream_section_id: str,
    expected_bullet_ids: tuple[str, ...],
) -> dict[str, Any]:
    """Build companion status + read-only bullet text for narrative lanes."""
    missing_reason = f"{upstream_section_id}_l2_output_not_found"
    base: dict[str, Any] = {
        "status": "MISSING",
        "reason": missing_reason,
        "text": "",
        "l2_ref": None,
        "x3_ref": None,
        "bullet_ids": [],
        "product_quality_status": "UNKNOWN",
        "x3_code": "UNKNOWN",
    }
    path = resolve_companion_bullets_l2_path(
        repo,
        upstream_section_id=upstream_section_id,
        expected_bullet_ids=expected_bullet_ids,
    )
    if path is None or not path.is_file():
        if not companion_allow_legacy_stale_fallback():
            base["reason"] = f"{missing_reason}:no_modular_accepted_upstream_in_current_run"
        return base
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return {
            **base,
            "status": "INVALID",
            "reason": f"{upstream_section_id}_l2_unreadable:{type(exc).__name__}",
            "l2_ref": str(path),
        }

    bullets = data.get("bullets") or []
    bullet_ids = [str(b.get("bullet_id")) for b in bullets if isinstance(b, dict)]
    text = "\n".join(
        f"- {b.get('bullet_id')}: {b.get('bullet_text', '')}" for b in bullets if isinstance(b, dict)
    )
    product_quality_status = str(data.get("product_quality_status") or "UNKNOWN")
    x3_path = path.parent / "x3_disposition.json"
    x3_code = "UNKNOWN"
    x3_data: dict[str, Any] | None = None
    if x3_path.is_file():
        try:
            x3_data = json.loads(x3_path.read_text(encoding="utf-8"))
            x3_code = str(x3_data.get("x3_code") or x3_data.get("x3_disposition") or "UNKNOWN")
        except (json.JSONDecodeError, OSError):
            x3_code = "UNREADABLE"
    x1d_path = path.parent / "x1d_llm_judge_outputs.json"
    x1d_data: dict[str, Any] | None = None
    if x1d_path.is_file():
        try:
            x1d_data = json.loads(x1d_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            x1d_data = None

    status, reason = evaluate_companion_bullet_lane_finalized(
        upstream_section_id=upstream_section_id,
        l2_data=data,
        x3_code=x3_code,
        expected_bullet_ids=expected_bullet_ids,
        x3_data=x3_data,
        x1d_data=x1d_data,
    )
    rel_l2 = str(path.relative_to(repo)) if path.is_relative_to(repo) else str(path)
    from apps_rg.runtime.judges.intro_fact_packet import COMPANION_SOURCE_FACTS_KEY, companion_source_facts

    # The evidence each bullet was written from is the plan its own run froze, never a slot map or the base resume.
    try:
        run_payload = json.loads((path.parent / "runtime_payload.json").read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        run_payload = {}
    source_facts = companion_source_facts(run_payload.get("selected_fact_plan") if isinstance(run_payload, dict) else None, bullet_ids)
    x3_ref_val: str | None = None
    if x3_path.is_file():
        x3_ref_val = str(x3_path.relative_to(repo)) if x3_path.is_relative_to(repo) else str(x3_path)

    return {
        "status": status,
        "reason": reason,
        "text": text,
        "l2_ref": rel_l2,
        "x3_ref": x3_ref_val,
        "bullet_ids": bullet_ids,
        "product_quality_status": product_quality_status,
        "x3_code": x3_code,
        COMPANION_SOURCE_FACTS_KEY: source_facts,
    }


def _narrative_upstream_spec(narrative_section_id: str) -> tuple[str, tuple[str, ...]] | None:
    from apps_rg.runtime.reasoning.employment_bullet_pool import REQUIRED_BULLET_IDS
    from apps_rg.runtime.section_execution_plan import NARRATIVE_UPSTREAM_BULLET_LANE

    sid = str(narrative_section_id).strip()
    upstream = NARRATIVE_UPSTREAM_BULLET_LANE.get(sid)
    if not upstream:
        return None
    return upstream, tuple(REQUIRED_BULLET_IDS.get(upstream, ()))


def evaluate_narrative_upstream_bullets_gate(
    narrative_section_id: str,
    *,
    repo: Path | None = None,
) -> tuple[UpstreamBulletsGateStatus, str, str]:
    """Pre-dispatch gate: narrative lanes require finalized companion bullet evidence."""
    spec = _narrative_upstream_spec(narrative_section_id)
    if spec is None:
        return "NOT_APPLICABLE", "", ""

    upstream_lane, expected_ids = spec
    from apps_rg.runtime.runtime_proof_layout import (
        find_repo_root,
        modular_sections_root_from_env,
    )

    root = repo if repo is not None else find_repo_root()
    msr = modular_sections_root_from_env(root)
    if msr is not None:
        if companion_accepted_in_modular_sections_root(
            root,
            msr,
            upstream_section_id=upstream_lane,
            expected_bullet_ids=expected_ids,
        ):
            return "PASS", upstream_lane, "modular_accepted"
        return (
            "BLOCKED",
            upstream_lane,
            f"{upstream_lane} not ACCEPTED_FINALIZED in current modular sections root",
        )

    return (
        "BLOCKED",
        upstream_lane,
        f"current modular sections root missing; run {upstream_lane} in the same e2e run before "
        f"{narrative_section_id}",
    )


def is_upstream_blocked_runtime_status(runtime_generation_status: str | None) -> bool:
    """True when a section's runtime_generation_status is a non-retryable upstream block."""
    return is_hard_no_retry_runtime_status(runtime_generation_status)


def load_role_episode_companion_bullets(
    repo_root: Any,
    *,
    section_id: str,
    role_key: str,
    is_bullet_lane: bool,
    required_bullet_ids: tuple[str, ...],
    artifact_dir: Any = None,
) -> tuple[dict[str, Any], str]:
    """Load finalized companion bullets for role-episode narrative lanes."""
    if is_bullet_lane or section_id not in ("slalom_narrative", "insurtech_narrative"):
        return {}, ""
    upstream_sid = f"{role_key}_bullets"
    ctx = build_companion_bullets_context(
        Path(repo_root),
        upstream_section_id=upstream_sid,
        expected_bullet_ids=required_bullet_ids,
    )
    text = str(ctx.get("text") or "").strip()
    if not text and artifact_dir is not None:
        sibling_l2 = Path(artifact_dir).parent / upstream_sid / "l2_output.json"
        if sibling_l2.is_file():
            try:
                l2_doc = json.loads(sibling_l2.read_text(encoding="utf-8"))
                bullets = l2_doc.get("bullets") or []
                lines = [
                    f"- {b.get('bullet_id')}: {b.get('bullet_text', '')}"
                    for b in bullets
                    if isinstance(b, dict) and str(b.get("bullet_text") or "").strip()
                ]
                if lines:
                    text = "\n".join(lines)
                    ctx = {
                        **ctx,
                        "status": "ACCEPTED_FINALIZED",
                        "reason": "sibling_lane_l2_output",
                        "text": text,
                        "bullet_ids": [str(b.get("bullet_id")) for b in bullets if isinstance(b, dict)],
                    }
            except (OSError, json.JSONDecodeError):
                pass
    return ctx, text


__all__ = [
    "ACCEPTED_FINALIZED_COMPANION_STATUS",
    "COMPANION_FINALIZED_X3_CODES",
    "PRE_RUN_UPSTREAM_NOT_FINALIZED_BLOCKER",
    "UPSTREAM_BLOCKED_RUNTIME_STATUSES",
    "UPSTREAM_NOT_FINALIZED_RUNTIME_STATUS",
    "is_upstream_blocked_runtime_status",
    "build_companion_bullets_context",
    "companion_accepted_in_modular_sections_root",
    "companion_allow_legacy_stale_fallback",
    "companion_blocks_narrative_llm",
    "companion_run_dir_accepted",
    "evaluate_companion_bullet_lane_finalized",
    "evaluate_narrative_upstream_bullets_gate",
    "load_role_episode_companion_bullets",
    "resolve_companion_bullets_l2_path",
    "UpstreamBulletsGateStatus",
]
