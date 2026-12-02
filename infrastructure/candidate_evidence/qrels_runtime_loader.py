"""Live runtime QRELS v2 calibration bundle loader & conformal `tau_abstain` evaluator.

Zero upward imports: never import ``apps_lic``, ``apps_rg``, ``apps_research``, or ``apps_eval``.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import math
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SEALED_CALIBRATION_BUNDLE_SCHEMA = "urn:core-governance:qrels-calibration-bundle:2.0.0"
COMPAT_BUNDLE_SCHEMA_VERSIONS = frozenset(
    {
        SEALED_CALIBRATION_BUNDLE_SCHEMA,
        "qrels-calibration-bundle:2.0.0",
    }
)
QRELS_CHANNELS: tuple[str, ...] = ("dense", "sparse", "bm25", "colbert")
QRELS_QUERY_ROUTES: tuple[str, ...] = ("factual_metric", "multi_constraint", "entity_timeline")

DEFAULT_BUNDLE_REL_PATH = Path("data/qrels/calibration_bundle.v2.json")
SURFACE_BUNDLE_REL_PATHS: dict[str, Path] = {
    "outreach_engine": Path("data/qrels/outreach_calibration_bundle.v2.json"),
    "resume_graph_engine": Path("data/qrels/resume_calibration_bundle.v2.json"),
}
DEFAULT_MANIFEST_REL_PATH = Path("config/retrieval/calibration_manifest.yaml")
DEFAULT_GLOBAL_WEIGHTS: dict[str, float] = {
    "dense": 0.25,
    "sparse": 0.20,
    "bm25": 0.45,
    "colbert": 0.10,
}

_METRIC_ROUTE_RE = re.compile(
    r"\b(?:how\s+many|how\s+much|how\s+large|count|budget|dollar|revenue|sow|kpi|latency|percentage|rate|score|total|size)\b",
    re.IGNORECASE,
)
_TIMELINE_ROUTE_RE = re.compile(
    r"\b(?:when|timeline|chronolog|chapter|prologue|epilogue|scene|era|phase|year|date|meeting|cadence|speaker|who)\b",
    re.IGNORECASE,
)

_ACTIVE_BUNDLE_OVERRIDE: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "active_qrels_bundle_override",
    default=None,
)
_ACTIVE_SURFACE_BUNDLE_OVERRIDES: contextvars.ContextVar[dict[str, Path] | None] = contextvars.ContextVar(
    "active_surface_qrels_bundle_overrides",
    default=None,
)
_PROFILE_CACHE: dict[tuple[str, int, int, str, int], "QrelsRuntimeProfile"] = {}


@dataclass(frozen=True, slots=True)
class QrelsRuntimeProfile:
    """Resolved live QRELS calibration weights, route/surface profiles, RRF constant, and `tau_abstain`."""

    source: str
    schema: str
    bundle_path: str
    bundle_sha256: str
    corpus_digest: str
    rrf_k: int
    tau_abstain: float
    global_weights: dict[str, float]
    route_weights: dict[str, dict[str, float]]
    surface_weights: dict[str, dict[str, float]] = field(default_factory=dict)

    def weights_for_query(
        self,
        query_text: str = "",
        *,
        query_route: str | None = None,
        surface: str | None = None,
    ) -> dict[str, float]:
        """Return surface- and route-conditioned 4-channel weights when configured, else `global_weights`."""
        norm_surface = classify_qrels_query_surface(surface)
        surf_map = self.surface_weights.get(norm_surface) if norm_surface else None
        route = classify_qrels_query_route(query_text, explicit_route=query_route)
        route_map = self.route_weights.get(route)
        if surf_map and route_map:
            blended = {
                ch: 0.5 * float(surf_map[ch]) + 0.5 * float(route_map[ch])
                for ch in QRELS_CHANNELS
            }
            return _normalize_four_channel_weights(blended)
        if surf_map:
            return dict(surf_map)
        if route_map:
            return dict(route_map)
        return dict(self.global_weights)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "schema": self.schema,
            "bundle_path": self.bundle_path,
            "bundle_sha256": self.bundle_sha256,
            "corpus_digest": self.corpus_digest,
            "rrf_k": self.rrf_k,
            "tau_abstain": self.tau_abstain,
            "global_weights": dict(self.global_weights),
            "route_weights": {k: dict(v) for k, v in self.route_weights.items()},
            "surface_weights": {k: dict(v) for k, v in self.surface_weights.items()},
        }


@contextlib.contextmanager
def active_qrels_bundle_override(
    bundle_path: Path | str | None,
    *,
    surface: str | None = None,
) -> Iterator[None]:
    """Task-safe ContextVar override pointing runtime retrievers at a specific `calibration_bundle.v2.json`."""
    resolved = Path(bundle_path).expanduser().resolve() if bundle_path is not None else None
    norm_surface = classify_qrels_query_surface(surface) if surface is not None else ""
    if norm_surface:
        prior = dict(_ACTIVE_SURFACE_BUNDLE_OVERRIDES.get() or {})
        updated = dict(prior)
        if resolved is None:
            updated.pop(norm_surface, None)
        else:
            updated[norm_surface] = resolved
        token = _ACTIVE_SURFACE_BUNDLE_OVERRIDES.set(updated)
        try:
            yield
        finally:
            _ACTIVE_SURFACE_BUNDLE_OVERRIDES.reset(token)
        return
    token = _ACTIVE_BUNDLE_OVERRIDE.set(resolved)
    try:
        yield
    finally:
        _ACTIVE_BUNDLE_OVERRIDE.reset(token)


def classify_qrels_query_surface(surface: str | None) -> str:
    """Normalize a repository engine/surface alias into its canonical calibration surface key."""
    raw = str(surface or "").strip().lower()
    if not raw:
        return ""
    if raw in ("outreach", "apps_lic", "outreach_engine", "lic"):
        return "outreach_engine"
    if raw in ("resume", "apps_rg", "resume_graph_engine", "rg"):
        return "resume_graph_engine"
    if raw in ("research", "apps_research"):
        return "apps_research"
    return re.sub(r"[^a-z0-9_]+", "_", raw).strip("_")


def classify_qrels_query_route(query_text: str, *, explicit_route: str | None = None) -> str:
    """Deterministically map a query into `factual_metric`, `multi_constraint`, or `entity_timeline`."""
    raw = str(explicit_route or "").strip().lower()
    if raw in QRELS_QUERY_ROUTES:
        return raw
    if raw in ("factual", "metric"):
        return "factual_metric"
    if raw in ("timeline", "entity", "narrative"):
        return "entity_timeline"
    if raw in ("strategic", "architecture"):
        return "multi_constraint"
    text = str(query_text or "")
    if _METRIC_ROUTE_RE.search(text):
        return "factual_metric"
    if _TIMELINE_ROUTE_RE.search(text):
        return "entity_timeline"
    return "multi_constraint"


def _normalize_four_channel_weights(raw: Mapping[str, Any] | None) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        return dict(DEFAULT_GLOBAL_WEIGHTS)
    extracted: dict[str, float] = {}
    for ch in QRELS_CHANNELS:
        val = float(raw.get(ch, 0.0))
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"Invalid channel weight for '{ch}': {raw.get(ch)!r}")
        extracted[ch] = val
    total = math.fsum(extracted.values())
    if total <= 1e-12:
        raise ValueError("QRELS 4-channel weights sum to zero.")
    rounded = {ch: round(extracted[ch] / total, 6) for ch in QRELS_CHANNELS}
    residual = round(1.0 - math.fsum(rounded.values()), 6)
    if abs(residual) > 0.0:
        max_ch = max(QRELS_CHANNELS, key=lambda c: rounded[c])
        rounded[max_ch] = round(rounded[max_ch] + residual, 6)
    return rounded


def _compute_bundle_sha256(unsigned_payload: Mapping[str, Any], *, ensure_ascii: bool = True) -> str:
    canonical = json.dumps(
        dict(unsigned_payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=ensure_ascii,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def seal_qrels_calibration_bundle_v2(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Stamp canonical v2 schema and cryptographic `bundle_sha256` seal onto a bundle payload."""
    unsigned = {k: v for k, v in dict(payload).items() if k != "bundle_sha256"}
    unsigned.setdefault("schema", SEALED_CALIBRATION_BUNDLE_SCHEMA)
    digest = _compute_bundle_sha256(unsigned, ensure_ascii=True)
    return {**unsigned, "bundle_sha256": digest}


def _parse_route_weights_block(raw_routes: Any) -> dict[str, dict[str, float]]:
    if not isinstance(raw_routes, Mapping):
        return {}
    return {
        route: _normalize_four_channel_weights(raw_routes[route])
        for route in QRELS_QUERY_ROUTES
        if isinstance(raw_routes.get(route), Mapping) and raw_routes[route]
    }


def _parse_surface_weights_block(raw_surfaces: Any) -> dict[str, dict[str, float]]:
    if not isinstance(raw_surfaces, Mapping):
        return {}
    parsed: dict[str, dict[str, float]] = {}
    for raw_key, raw_val in raw_surfaces.items():
        norm_key = classify_qrels_query_surface(str(raw_key))
        if norm_key and isinstance(raw_val, Mapping) and raw_val:
            parsed[norm_key] = _normalize_four_channel_weights(raw_val)
    return parsed


def _extract_tau_abstain(raw: Mapping[str, Any]) -> float:
    abstain_block = raw.get("abstention_calibration")
    fallback_tau = abstain_block.get("tau_abstain", 0.0) if isinstance(abstain_block, Mapping) else 0.0
    tau_raw = raw.get("tau_abstain", fallback_tau)
    tau = float(tau_raw or 0.0)
    if not math.isfinite(tau) or tau < 0.0:
        raise ValueError(f"tau_abstain must be finite and non-negative, got {tau_raw!r}")
    return round(tau, 6)


def _verify_and_parse_bundle(raw: Mapping[str, Any], resolved_path: Path) -> QrelsRuntimeProfile:
    schema_val = str(raw.get("schema") or raw.get("schema_version") or "").strip()
    if schema_val not in COMPAT_BUNDLE_SCHEMA_VERSIONS:
        raise ValueError(
            f"Unsupported QRELS calibration bundle schema {schema_val!r}; "
            f"expected {SEALED_CALIBRATION_BUNDLE_SCHEMA!r}."
        )
    supplied_sha = str(raw.get("bundle_sha256") or "").strip().lower()
    if len(supplied_sha) != 64:
        raise ValueError("Unsealed QRELS calibration bundle: missing 64-hex bundle_sha256.")
    unsigned = {k: v for k, v in raw.items() if k != "bundle_sha256"}
    if supplied_sha not in (_compute_bundle_sha256(unsigned, ensure_ascii=True), _compute_bundle_sha256(unsigned, ensure_ascii=False)):
        raise ValueError(f"Tampered QRELS calibration bundle SHA-256 on '{resolved_path}'.")

    rrf_k = int(raw.get("rrf_k", 60))
    if rrf_k <= 0:
        raise ValueError(f"rrf_k must be positive, got {rrf_k}")
    return QrelsRuntimeProfile(
        source="sealed_bundle_v2",
        schema=SEALED_CALIBRATION_BUNDLE_SCHEMA,
        bundle_path=str(resolved_path),
        bundle_sha256=supplied_sha,
        corpus_digest=str(raw.get("corpus_digest") or ""),
        rrf_k=rrf_k,
        tau_abstain=_extract_tau_abstain(raw),
        global_weights=_normalize_four_channel_weights(raw.get("global_weights")),
        route_weights=_parse_route_weights_block(raw.get("route_weights")),
        surface_weights=_parse_surface_weights_block(raw.get("surface_weights")),
    )


def _read_yaml_runtime_defaults(manifest_path: Path) -> Mapping[str, Any] | None:
    if not manifest_path.is_file():
        return None
    with contextlib.suppress(Exception):
        import yaml  # type: ignore[import-untyped]

        doc = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        rt = doc.get("runtime_defaults") if isinstance(doc, Mapping) else None
        return rt if isinstance(rt, Mapping) else None
    return None


def _load_manifest_defaults(manifest_path: Path) -> QrelsRuntimeProfile:
    rt = _read_yaml_runtime_defaults(manifest_path)
    rrf_k = max(1, int(rt.get("rrf_k", 60))) if rt else 60
    tau = max(0.0, float(rt.get("tau_abstain", 0.0))) if rt else 0.0
    gw_raw = rt.get("global_weights") if rt else None
    global_w = _normalize_four_channel_weights(gw_raw) if isinstance(gw_raw, Mapping) else dict(DEFAULT_GLOBAL_WEIGHTS)
    route_w = _parse_route_weights_block(rt.get("route_weights") if rt else None)
    surf_w = _parse_surface_weights_block(rt.get("surface_weights") if rt else None)
    return QrelsRuntimeProfile(
        source="calibration_manifest_defaults",
        schema=SEALED_CALIBRATION_BUNDLE_SCHEMA,
        bundle_path="",
        bundle_sha256="",
        corpus_digest="",
        rrf_k=rrf_k,
        tau_abstain=round(tau, 6),
        global_weights=global_w,
        route_weights=route_w,
        surface_weights=surf_w,
    )


def _resolve_repo_root(repo_root: Path | str | None = None) -> Path:
    if repo_root is not None:
        return Path(repo_root).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def _stat_sig(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return 0, 0


def load_active_qrels_runtime_profile(
    bundle_path: Path | str | None = None,
    manifest_path: Path | str | None = None,
    *,
    repo_root: Path | str | None = None,
    surface: str | None = None,
) -> QrelsRuntimeProfile:
    """Load sealed `calibration_bundle.v2.json` (preferring surface-specific bundle when present), else manifest defaults."""
    root = _resolve_repo_root(repo_root)
    norm_surface = classify_qrels_query_surface(surface) if surface is not None else ""
    surf_overrides = _ACTIVE_SURFACE_BUNDLE_OVERRIDES.get() or {}
    surf_override = surf_overrides.get(norm_surface) if norm_surface else None
    ctx_override = _ACTIVE_BUNDLE_OVERRIDE.get()
    env_override = os.environ.get("AGENTS_QRELS_CALIBRATION_BUNDLE_PATH", "").strip()

    if bundle_path is not None:
        eff_bundle = Path(bundle_path).expanduser().resolve()
    elif surf_override is not None:
        eff_bundle = surf_override
    elif ctx_override is not None:
        eff_bundle = ctx_override
    elif env_override:
        eff_bundle = Path(env_override).expanduser().resolve()
    else:
        surf_rel = SURFACE_BUNDLE_REL_PATHS.get(norm_surface) if norm_surface else None
        surf_candidate = (root / surf_rel).resolve() if surf_rel is not None else None
        if surf_candidate is not None and surf_candidate.is_file():
            eff_bundle = surf_candidate
        else:
            eff_bundle = (root / DEFAULT_BUNDLE_REL_PATH).resolve()

    eff_manifest = (
        Path(manifest_path).expanduser().resolve()
        if manifest_path is not None
        else (root / DEFAULT_MANIFEST_REL_PATH).resolve()
    )

    b_mtime, b_size = _stat_sig(eff_bundle)
    m_mtime, _ = _stat_sig(eff_manifest)
    cache_key = (str(eff_bundle), b_mtime, b_size, str(eff_manifest), m_mtime)
    cached = _PROFILE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    if eff_bundle.is_file():
        raw = json.loads(eff_bundle.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise ValueError(f"QRELS calibration bundle must be a JSON object: {eff_bundle}")
        profile = _verify_and_parse_bundle(raw, eff_bundle)
    else:
        profile = _load_manifest_defaults(eff_manifest)

    if len(_PROFILE_CACHE) >= 64:
        _PROFILE_CACHE.clear()
    _PROFILE_CACHE[cache_key] = profile
    return profile


def _extract_channel_score(cand: Mapping[str, Any], channel: str) -> float | None:
    key_map = {
        "dense": ("dense_similarity", "dense_score", "vector_score"),
        "sparse": ("learned_sparse_score", "sparse_score"),
        "bm25": ("bm25_score", "lexical_score"),
        "colbert": ("colbert_score", "colbert_maxsim"),
    }
    for k in key_map.get(channel, ()):
        val = cand.get(k)
        if val is not None and not isinstance(val, bool):
            return float(val)
    return None


def _extract_channel_rank(cand: Mapping[str, Any], channel: str) -> int | None:
    key_map = {
        "dense": ("dense_rank",),
        "sparse": ("learned_sparse_rank", "sparse_rank"),
        "bm25": ("bm25_rank",),
        "colbert": ("colbert_rank",),
    }
    for k in key_map.get(channel, ()):
        val = cand.get(k)
        if val is not None and not isinstance(val, bool) and int(val) > 0:
            return int(val)
    return None


def _score_single_candidate_grounding(
    cand: Mapping[str, Any],
    weights: Mapping[str, float],
    k_val: float,
) -> float:
    raw_sum = 0.0
    raw_w = 0.0
    rrf_sum = 0.0
    for ch in QRELS_CHANNELS:
        w = float(weights.get(ch, 0.25))
        sc = _extract_channel_score(cand, ch)
        if sc is not None and math.isfinite(sc):
            norm_sc = (sc / (1.0 + sc)) if sc > 1.0 else max(0.0, sc)
            raw_sum += w * norm_sc
            raw_w += w
        rk = _extract_channel_rank(cand, ch)
        if rk is not None:
            rrf_sum += w * (k_val / (k_val + rk))
    return (0.65 * (raw_sum / raw_w) + 0.35 * rrf_sum) if raw_w > 1e-9 else rrf_sum


def compute_live_grounding_score(
    candidates: Sequence[Mapping[str, Any]],
    weights: Mapping[str, float],
    *,
    rrf_k: int = 60,
) -> float:
    """Compute cardinal top-1 retrieval grounding confidence `Z(q)` aligned with conformal calibration."""
    if not candidates:
        return 0.0
    k_val = float(max(1, int(rrf_k)))
    cand_scores = sorted(
        (_score_single_candidate_grounding(cand, weights, k_val) for cand in candidates),
        reverse=True,
    )
    margin = (cand_scores[0] - cand_scores[1]) if len(cand_scores) >= 2 else 0.0
    return round(cand_scores[0] + 0.15 * margin, 6)


def should_abstain_for_grounding(grounding_score: float, tau_abstain: float) -> bool:
    """Return True when calibrated `tau_abstain` is active (`> 0`) and `grounding_score < tau_abstain`."""
    return float(tau_abstain) > 0.0 and float(grounding_score) < float(tau_abstain)


__all__ = [
    "COMPAT_BUNDLE_SCHEMA_VERSIONS",
    "DEFAULT_BUNDLE_REL_PATH",
    "DEFAULT_GLOBAL_WEIGHTS",
    "DEFAULT_MANIFEST_REL_PATH",
    "QRELS_CHANNELS",
    "QRELS_QUERY_ROUTES",
    "QrelsRuntimeProfile",
    "SEALED_CALIBRATION_BUNDLE_SCHEMA",
    "SURFACE_BUNDLE_REL_PATHS",
    "active_qrels_bundle_override",
    "classify_qrels_query_route",
    "classify_qrels_query_surface",
    "compute_live_grounding_score",
    "load_active_qrels_runtime_profile",
    "seal_qrels_calibration_bundle_v2",
    "should_abstain_for_grounding",
]
