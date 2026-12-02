"""Thin L0 bridge binding `agents` to centralized core-governance and eval-flywheel SSOTs via importlib."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import threading
from types import ModuleType
from typing import Sequence

from infrastructure.config.env_loader import get_env_bool, get_env_optional_path

_LOADER_LOCK = threading.RLock()
_DEFAULT_MCP_DIR = Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / "mcp"
_MCP_DIR = (get_env_optional_path("CORE_GOVERNANCE_MCP_DIR") or _DEFAULT_MCP_DIR).resolve()
_DEFAULT_EVAL_FLYWHEEL_CANDIDATES = (
    Path.home() / ".gemini" / "config" / "plugins" / "loop-eval-flywheel" / "mcp",
    Path.home() / ".gemini" / "config" / "plugins" / "eval-flywheel" / "mcp",
)
_DEFAULT_EVAL_FLYWHEEL_MCP_DIR = next(
    (p for p in _DEFAULT_EVAL_FLYWHEEL_CANDIDATES if p.is_dir()),
    _DEFAULT_EVAL_FLYWHEEL_CANDIDATES[0],
)
_EVAL_FLYWHEEL_MCP_DIR = (
    get_env_optional_path("EVAL_FLYWHEEL_MCP_DIR") or _DEFAULT_EVAL_FLYWHEEL_MCP_DIR
).resolve()
_FORCE_STANDALONE = get_env_bool("CORE_GOVERNANCE_FORCE_STANDALONE", False)


def _load_plugin_module(name: str, search_dirs: Sequence[Path]) -> ModuleType:
    with _LOADER_LOCK:
        existing = sys.modules.get(name)
        if existing is not None:
            return existing
        candidates = [d / f"{name}.py" for d in search_dirs]
        target = next((p for p in candidates if p.is_file()), candidates[0])
        if not target.is_file():
            raise FileNotFoundError(f"Unable to load centralized module {name} from {target}")
        spec = importlib.util.spec_from_file_location(name, target)
        if spec is None or spec.loader is None:
            raise ImportError(f"Unable to load centralized module {name} from {target}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod


if not _FORCE_STANDALONE and _MCP_DIR.is_dir() and _EVAL_FLYWHEEL_MCP_DIR.is_dir():
    for _dep in (
        "atomic_concurrency",
        "qrels_taxonomy_registry",
        "judge_v3_rigor_engine",
        "workspace_parity_engine",
        "session_contract",
    ):
        _load_plugin_module(_dep, (_MCP_DIR,))

    for _dep in (
        "atomic_io",
        "eval_flywheel_lifecycle",
        "eval_flywheel_longitudinal",
        "eval_flywheel_store",
        "eval_flywheel_harvester",
        "eval_flywheel_hitl_calibration",
        "eval_flywheel_qrels_loop",
        "eval_flywheel_return_loops",
        "eval_flywheel_shield_core",
        "eval_flywheel_scorecard",
    ):
        _load_plugin_module(_dep, (_EVAL_FLYWHEEL_MCP_DIR, _MCP_DIR))

    _life = _load_plugin_module("eval_flywheel_lifecycle", (_EVAL_FLYWHEEL_MCP_DIR, _MCP_DIR))
    _store = _load_plugin_module("eval_flywheel_store", (_EVAL_FLYWHEEL_MCP_DIR, _MCP_DIR))
    _harv = _load_plugin_module("eval_flywheel_harvester", (_EVAL_FLYWHEEL_MCP_DIR, _MCP_DIR))
    _hcal = _load_plugin_module("eval_flywheel_hitl_calibration", (_EVAL_FLYWHEEL_MCP_DIR, _MCP_DIR))
    _rloop = _load_plugin_module("eval_flywheel_return_loops", (_EVAL_FLYWHEEL_MCP_DIR, _MCP_DIR))
    _shld = _load_plugin_module("eval_flywheel_shield_core", (_EVAL_FLYWHEEL_MCP_DIR, _MCP_DIR))
    _scor = _load_plugin_module("eval_flywheel_scorecard", (_EVAL_FLYWHEEL_MCP_DIR, _MCP_DIR))
else:
    import evals._standalone_flywheel_core as _fw_core
    import evals._standalone_flywheel_harvester as _fw_harv
    import evals._standalone_flywheel_scorecard as _fw_scor
    import evals._standalone_flywheel_shield as _fw_shld

    _life = _fw_core
    _store = _fw_core
    _harv = _fw_harv
    _hcal = _fw_scor
    _rloop = _fw_harv
    _shld = _fw_shld
    _scor = _fw_scor

PEAK_EROSION_FLOOR_PCT = _life.PEAK_EROSION_FLOOR_PCT
POST_FIX_BASELINE_CLEAN_STREAK = _life.POST_FIX_BASELINE_CLEAN_STREAK
SHIELD_SLA_SECONDS = _life.SHIELD_SLA_SECONDS
STALE_APPROVED_HOURS = _life.STALE_APPROVED_HOURS
UNIVERSAL_FLYWHEEL_POLICY = _life.UNIVERSAL_FLYWHEEL_POLICY
collect_stale_approved_findings = _life.collect_stale_approved_findings
evaluate_dual_anchor_rolling_drift = _life.evaluate_dual_anchor_rolling_drift
load_universal_flywheel_policy = _life.load_universal_flywheel_policy
normalize_iso_z = _life.normalize_iso_z
resolve_lifecycle_transition = _life.resolve_lifecycle_transition
resolve_runtime_version_stamps = _life.resolve_runtime_version_stamps
select_post_fix_baseline_scores = _life.select_post_fix_baseline_scores
stamp_resolution_watermark = _life.stamp_resolution_watermark
verify_finding_closeout_proof = _life.verify_finding_closeout_proof

CentralizedFindingsQueue = getattr(_store, "CentralizedFindingsQueue", None)
compute_finding_fingerprint = _store.compute_finding_fingerprint
core_compute_impact_score = getattr(_store, "compute_impact_score", None) or getattr(_store, "core_compute_impact_score")
extract_correction_source_id = _store.extract_correction_source_id

collect_judge_and_aux_drift_findings = _harv.collect_judge_and_aux_drift_findings
harvest_borderline_candidates = _harv.harvest_borderline_candidates
harvest_failed_retrieval_queries = _harv.harvest_failed_retrieval_queries
harvest_judge_disagreement_candidates = _harv.harvest_judge_disagreement_candidates
verify_judge_drift_receipt = _harv.verify_judge_drift_receipt

classify_hitl_semantics = _hcal.classify_hitl_semantics
evaluate_hitl_confidence_calibration = _hcal.evaluate_hitl_confidence_calibration
ingest_hitl_calibration_into_flywheel = getattr(_hcal, "ingest_hitl_calibration_into_flywheel", None)
apply_flywheel_audit_verdict_writeback = getattr(_rloop, "apply_flywheel_audit_verdict_writeback", None)
sync_all_inbound_return_loops = getattr(_rloop, "sync_all_inbound_return_loops", None)
compute_native_flywheel_scorecard = _scor.compute_native_flywheel_scorecard
harvest_high_confidence_and_outcome_candidates = getattr(_scor, "harvest_high_confidence_and_outcome_candidates", None)

expand_reverse_python_importers = _shld.expand_reverse_python_importers
verify_unmocked_runtime_environment = _shld.verify_unmocked_runtime_environment

__all__ = [
    "CentralizedFindingsQueue", "PEAK_EROSION_FLOOR_PCT", "POST_FIX_BASELINE_CLEAN_STREAK",
    "SHIELD_SLA_SECONDS", "STALE_APPROVED_HOURS", "UNIVERSAL_FLYWHEEL_POLICY",
    "apply_flywheel_audit_verdict_writeback", "classify_hitl_semantics", "collect_judge_and_aux_drift_findings",
    "collect_stale_approved_findings", "compute_finding_fingerprint",
    "compute_native_flywheel_scorecard", "core_compute_impact_score",
    "evaluate_dual_anchor_rolling_drift", "evaluate_hitl_confidence_calibration",
    "expand_reverse_python_importers", "extract_correction_source_id",
    "harvest_borderline_candidates", "harvest_failed_retrieval_queries",
    "harvest_high_confidence_and_outcome_candidates", "harvest_judge_disagreement_candidates",
    "ingest_hitl_calibration_into_flywheel", "load_universal_flywheel_policy",
    "normalize_iso_z", "resolve_lifecycle_transition", "resolve_runtime_version_stamps",
    "select_post_fix_baseline_scores", "stamp_resolution_watermark",
    "sync_all_inbound_return_loops", "verify_finding_closeout_proof",
    "verify_judge_drift_receipt", "verify_unmocked_runtime_environment",
]
