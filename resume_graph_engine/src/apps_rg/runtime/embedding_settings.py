"""apps_rg SSOT embedding / BGE / Chroma vector-DB settings (fail-closed).

Terminology:
- embedding_model: BGE via explicit local SentenceTransformer path (never HF hub slug at runtime).
- embedding_function: explicit SentenceTransformer callable; never Chroma DefaultEmbeddingFunction.
- vector_db: Chroma persistence for pre-embedded collections or governed R1B projection only.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from apps_rg.runtime.core_model_catalog import (
    BGE_M3_EMBEDDING_DIMENSION,
    BGE_M3_MODEL_ID,
)
from apps_rg.runtime.vector_cache_paths import default_chroma_dir

_logger = logging.getLogger(__name__)

EMBEDDING_SETTINGS_RECEIPT_NAME = "apps_rg_embedding_settings.json"
CANONICAL_BGE_HF_ID = BGE_M3_MODEL_ID
BGE_M3_DIMENSION = BGE_M3_EMBEDDING_DIMENSION
DEFAULT_EMBEDDING_MODEL_ID_SLUG = "bge-m3-v1"

EmbeddingModelSource = Literal[
    "local",
    "pre_provisioned",
    "unavailable",
    "not_applicable",
]
FailureMode = Literal["fail_closed", "mark_ineligible", "not_applicable"]
RouteResult = Literal["CONTINUE_WITH_NON_EMBEDDING_PATH", "FAIL_CLOSED"]


class AppsRgEmbeddingFailClosedError(RuntimeError):
    """Dense retrieval or required embedding route cannot proceed without BGE."""


@dataclass(frozen=True)
class AppsRgEmbeddingSettings:
    embeddings_enabled: bool
    embedding_required: bool
    embedding_model_name: str | None
    embedding_model_path: str | None
    embedding_model_resolved: bool
    embedding_model_source: EmbeddingModelSource
    vector_db: Literal["chroma", "none"]
    semantic_cache_enabled: bool
    dense_retrieval_enabled: bool
    chroma_default_ef_allowed: bool
    chroma_default_ef_used: bool
    failure_mode: FailureMode
    semantic_cache_ineligible: bool
    dense_retrieval_ineligible: bool
    route_result: RouteResult
    decisive_reason: str
    chroma_persist_dir: str | None = None

    def to_receipt_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["embedding_function"] = "explicit_sentence_transformer_bge" if self.embedding_model_resolved else None
        d["forbidden_chroma_default_ef"] = True
        return d


def _env_truthy(name: str, *, default: str = "") -> bool:
    raw = os.environ.get(name, default).strip().lower()
    return raw in ("1", "true", "yes")


def _chroma_persist_dir(explicit: str | None = None) -> str | None:
    p = (explicit or os.environ.get("CHROMA_PERSIST_DIR") or "").strip()
    return p or None


def _embedding_explicitly_disabled() -> bool:
    for name in ("EMBEDDING_ENABLED", "APPS_RG_EMBEDDING_ENABLED"):
        raw = os.environ.get(name, "").strip().lower()
        if raw in ("0", "false", "no"):
            return True
    return False


def _embedding_env_unset() -> bool:
    for name in ("EMBEDDING_ENABLED", "APPS_RG_EMBEDDING_ENABLED"):
        if os.environ.get(name, "").strip():
            return False
    return True


def _sync_embedding_enabled_aliases(applied: dict[str, str]) -> None:
    """Populate a missing compatibility alias without rewriting operator intent.

    Some legacy lower-level paths read ``EMBEDDING_ENABLED`` while current
    apps_rg entrypoints set ``APPS_RG_EMBEDDING_ENABLED``.  A one-sided enable
    must therefore be visible to both readers.  Explicitly supplied values
    (including a conflict) are deliberately left untouched; callers retain the
    existing fail-closed behavior for an explicit disable.
    """
    legacy = os.environ.get("EMBEDDING_ENABLED", "").strip()
    apps_rg = os.environ.get("APPS_RG_EMBEDDING_ENABLED", "").strip()
    if legacy and not apps_rg:
        os.environ["APPS_RG_EMBEDDING_ENABLED"] = legacy
        applied["APPS_RG_EMBEDDING_ENABLED"] = legacy
    elif apps_rg and not legacy:
        os.environ["EMBEDDING_ENABLED"] = apps_rg
        applied["EMBEDDING_ENABLED"] = apps_rg


def _hf_hub_bge_snapshot_dir(model_id: str) -> Path | None:
    """Resolve HuggingFace hub cache snapshot by pinned revision (local-files-only; no download)."""
    # A governed whole run must never use a user-profile cache as an implicit
    # model input.  The runtime boundary supplies an explicit repo-local model
    # path; absence of that path is an ordinary fail-closed readiness result.
    if os.environ.get("APPS_RG_RUNTIME_BOUNDARY_ENFORCED", "").strip() == "1":
        return None
    hf_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
    hub_root = hf_home / "hub"
    cache_name = f"models--{model_id.replace('/', '--')}"
    snaps = hub_root / cache_name / "snapshots"
    if not snaps.is_dir():
        return None

    # Exact pinned revision lookup from model registry
    pinned_revision: str | None = None
    try:
        from apps_rg.runtime.model_registry import resolve

        resolved_embedding = resolve("embedding.bge_m3")
        pinned_revision = resolved_embedding.hf_revision or resolved_embedding.snapshot_id
    except Exception:
        pinned_revision = None

    if pinned_revision:
        exact_snap = snaps / pinned_revision
        if exact_snap.is_dir() and (
            (exact_snap / "config.json").is_file() or (exact_snap / "modules.json").is_file()
        ):
            return exact_snap
        return None

    return None


def _bge_search_roots(repo: Path) -> list[Path]:
    """The checkout, then (from a linked worktree) the primary checkout that holds the model bytes."""
    roots = [repo]
    try:
        from infrastructure.config.env_loader import get_main_repo_root
    except ImportError:
        return roots
    try:
        main_root = get_main_repo_root(repo)
    except (OSError, ValueError):
        return roots
    if main_root.is_dir() and main_root.resolve() not in roots:
        roots.append(main_root.resolve())
    return roots


def _bge_dir_usable(path: Path) -> bool:
    return path.is_dir() and any(path.iterdir())


def resolve_bge_m3_model_dir(
    model_path: Path | str | None = None,
    *,
    model_id: str = CANONICAL_BGE_HF_ID,
    repo_root: Path | str | None = None,
) -> tuple[Path | None, EmbeddingModelSource]:
    """The one BGE-M3 folder resolver: every caller that loads, tags or hashes BGE uses this folder.

    An explicit ``model_path`` and then ``APPS_RG_EMBEDDING_MODEL_PATH`` are authoritative: when
    named and unusable the result is unavailable, never another folder. Otherwise the pre-provisioned
    repo layouts of this checkout, then of the primary checkout, then the pinned Hugging Face
    snapshot. No download.
    """
    explicit = str(model_path or "").strip() or os.environ.get("APPS_RG_EMBEDDING_MODEL_PATH", "").strip()
    if explicit:
        path = Path(explicit)
        if _bge_dir_usable(path):
            return path.resolve(), "local"
        return None, "unavailable"

    model_rel = (model_id or CANONICAL_BGE_HF_ID).replace("/", os.sep)
    named = bool(model_id) and ("/" in model_id or model_id.startswith("BAAI"))
    for repo in _bge_search_roots(_resolve_bootstrap_repo_root(repo_root)):
        candidates: list[Path] = []
        if named:
            candidates.append(repo / "artifacts" / "models" / model_rel)
            candidates.append(repo / "models" / model_rel)
        candidates.append(repo / "artifacts" / "models" / "BAAI" / "bge-m3")
        candidates.append(repo / "artifacts" / "models" / "bge-m3")
        candidates.append(repo / "resume_graph_engine" / "artifacts" / "models" / "BAAI" / "bge-m3")
        for cand in candidates:
            if _bge_dir_usable(cand):
                return cand.resolve(), "pre_provisioned"

    hf_snap = _hf_hub_bge_snapshot_dir(model_id or CANONICAL_BGE_HF_ID)
    if hf_snap is not None:
        return hf_snap.resolve(), "pre_provisioned"
    return None, "unavailable"


def _resolve_local_bge_path(
    model_id: str,
    repo_root: Path | str | None = None,
) -> tuple[str | None, bool, EmbeddingModelSource]:
    """Resolve BGE to an on-disk path only (no download), through :func:`resolve_bge_m3_model_dir`."""
    path, source = resolve_bge_m3_model_dir(model_id=model_id, repo_root=repo_root)
    if path is None:
        return None, False, "unavailable"
    return str(path), True, source


def _resolve_bootstrap_repo_root(repo_root: Path | str | None = None) -> Path:
    if repo_root is not None:
        return Path(repo_root).resolve()
    env_root = (
        os.environ.get("APPS_RG_REPO_ROOT", "").strip()
        or os.environ.get("AGENTIC_REPO_ROOT", "").strip()
    )
    if env_root:
        return Path(env_root).resolve()
    from apps_rg.runtime.runtime_proof_layout import find_repo_root

    return find_repo_root()


def bootstrap_apps_rg_embedding_env(
    repo_root: Path | str | None = None,
) -> dict[str, str]:
    """Apply apps_rg SSOT defaults for Chroma + BGE on every CLI invocation.

    Defaults (no manual env required):
    - ``CHROMA_PERSIST_DIR`` → ``<repo>/data/cache/chromadb`` (an isolated gate or test run substitutes its own folder)
    - ``EMBEDDING_ENABLED`` / ``APPS_RG_EMBEDDING_ENABLED`` → ``true`` when not explicitly disabled
    - Local BGE path when HF cache or repo artifacts exist

    Opt-out: ``EMBEDDING_ENABLED=false`` (or ``0`` / ``no``). Override paths via env if needed.
    Does not download models; uses repo artifacts or HF hub cache snapshots only.
    """
    applied: dict[str, str] = {}
    repo = _resolve_bootstrap_repo_root(repo_root)
    if os.environ.get("APPS_RG_RUNTIME_BOUNDARY_ENFORCED", "").strip() == "1":
        from apps_rg.runtime.runtime_boundary import assert_apps_rg_runtime_boundary

        os.environ.setdefault("AGENTIC_REPO_ROOT", str(repo))
        assert_apps_rg_runtime_boundary(repo_root=repo)

    if _embedding_explicitly_disabled():
        return applied

    _sync_embedding_enabled_aliases(applied)

    if not os.environ.get("CHROMA_PERSIST_DIR", "").strip():
        os.environ["CHROMA_PERSIST_DIR"] = str(default_chroma_dir(repo).resolve())
        applied["CHROMA_PERSIST_DIR"] = os.environ["CHROMA_PERSIST_DIR"]

    if _embedding_env_unset():
        os.environ["EMBEDDING_ENABLED"] = "true"
        os.environ["APPS_RG_EMBEDDING_ENABLED"] = "true"
        applied["EMBEDDING_ENABLED"] = "true"
        applied["APPS_RG_EMBEDDING_ENABLED"] = "true"

    model_id = CANONICAL_BGE_HF_ID

    path, resolved, _source = _resolve_local_bge_path(model_id, repo_root=repo)
    if not resolved or not path:
        return applied

    if not os.environ.get("APPS_RG_EMBEDDING_MODEL_PATH", "").strip():
        os.environ["APPS_RG_EMBEDDING_MODEL_PATH"] = path
        applied["APPS_RG_EMBEDDING_MODEL_PATH"] = path

    os.environ.setdefault("SEMANTIC_CACHE_D2_ENABLED", "1")
    os.environ.setdefault("APPS_RG_R1B_SEMANTIC_PROOF", "ELIGIBLE")
    os.environ.setdefault("EMBEDDING_MODEL_ID", DEFAULT_EMBEDDING_MODEL_ID_SLUG)
    os.environ.setdefault("APPS_RG_EMBEDDING_MODEL_NAME", CANONICAL_BGE_HF_ID)
    if os.environ.get("CHROMA_PERSIST_DIR"):
        applied["APPS_RG_R1B_CHROMA_COLLECTION"] = "apps_rg_r1b_semantic_cache_projection"
    os.environ.setdefault("APPS_RG_C0_DENSE_SPARSE_MANDATORY", "1")
    os.environ.setdefault("APPS_RG_C0_SPARSE_ENABLED", "1")
    os.environ.setdefault("APPS_RG_C03_GRAPH_MANDATORY", "1")
    applied["APPS_RG_C0_DENSE_SPARSE_MANDATORY"] = "1"
    applied["APPS_RG_C03_GRAPH_MANDATORY"] = "1"
    return applied


def resolve_apps_rg_embedding_settings(
    *,
    route_section: str = "",
    chroma_persist_dir: str | None = None,
    embedding_required_override: bool | None = None,
    repo_root: Path | str | None = None,
) -> AppsRgEmbeddingSettings:
    """Single resolver for all apps_rg embedding-backed paths."""
    if os.environ.get("APPS_RG_RUNTIME_BOUNDARY_ENFORCED", "").strip() == "1":
        from apps_rg.runtime.runtime_boundary import assert_apps_rg_runtime_boundary

        assert_apps_rg_runtime_boundary()
    del route_section  # reserved for route-specific contracts; SRFS lanes do not require embeddings
    embeddings_enabled = _env_truthy("EMBEDDING_ENABLED") or _env_truthy("APPS_RG_EMBEDDING_ENABLED")
    chroma_dir = _chroma_persist_dir(chroma_persist_dir)
    dense_requested = bool(chroma_dir)

    if embedding_required_override is not None:
        embedding_required = embedding_required_override
    else:
        embedding_required = dense_requested

    model_id = (
        os.environ.get("APPS_RG_EMBEDDING_MODEL_NAME", "").strip()
        or os.environ.get("EMBEDDING_MODEL_ID", "").strip()
        or CANONICAL_BGE_HF_ID
    )
    if model_id == DEFAULT_EMBEDDING_MODEL_ID_SLUG:
        model_id = CANONICAL_BGE_HF_ID

    model_path: str | None = None
    model_resolved = False
    model_source: EmbeddingModelSource = "not_applicable"

    if embeddings_enabled:
        model_path, model_resolved, model_source = _resolve_local_bge_path(
            model_id, repo_root=repo_root
        )
        if not model_resolved:
            model_source = "unavailable"
    else:
        model_source = "not_applicable"

    if not embeddings_enabled:
        if dense_requested and embedding_required:
            return AppsRgEmbeddingSettings(
                embeddings_enabled=False,
                embedding_required=True,
                embedding_model_name=model_id,
                embedding_model_path=None,
                embedding_model_resolved=False,
                embedding_model_source="unavailable",
                vector_db="chroma" if chroma_dir else "none",
                semantic_cache_enabled=False,
                dense_retrieval_enabled=False,
                chroma_default_ef_allowed=False,
                chroma_default_ef_used=False,
                failure_mode="fail_closed",
                semantic_cache_ineligible=True,
                dense_retrieval_ineligible=True,
                route_result="FAIL_CLOSED",
                decisive_reason=(
                    "CHROMA_PERSIST_DIR configured but EMBEDDING_ENABLED is false; dense retrieval and Chroma query embeddings are forbidden. Set EMBEDDING_ENABLED=true and APPS_RG_EMBEDDING_MODEL_PATH to a local BGE directory for dense retrieval."
                ),
                chroma_persist_dir=chroma_dir,
            )
        return AppsRgEmbeddingSettings(
            embeddings_enabled=False,
            embedding_required=False,
            embedding_model_name=None,
            embedding_model_path=None,
            embedding_model_resolved=False,
            embedding_model_source="not_applicable",
            vector_db="none",
            semantic_cache_enabled=False,
            dense_retrieval_enabled=False,
            chroma_default_ef_allowed=False,
            chroma_default_ef_used=False,
            failure_mode="not_applicable",
            semantic_cache_ineligible=True,
            dense_retrieval_ineligible=True,
            route_result="CONTINUE_WITH_NON_EMBEDDING_PATH",
            decisive_reason="embeddings_enabled=false; no BGE/SentenceTransformer/Chroma default EF",
            chroma_persist_dir=chroma_dir,
        )

    # embeddings enabled
    d2_on = _env_truthy("SEMANTIC_CACHE_D2_ENABLED", default="1")
    semantic_cache_enabled = d2_on and model_resolved

    if embedding_required and not model_resolved:
        return AppsRgEmbeddingSettings(
            embeddings_enabled=True,
            embedding_required=True,
            embedding_model_name=model_id,
            embedding_model_path=None,
            embedding_model_resolved=False,
            embedding_model_source="unavailable",
            vector_db="chroma" if chroma_dir else "none",
            semantic_cache_enabled=False,
            dense_retrieval_enabled=dense_requested and model_resolved,
            chroma_default_ef_allowed=False,
            chroma_default_ef_used=False,
            failure_mode="fail_closed",
            semantic_cache_ineligible=not model_resolved,
            dense_retrieval_ineligible=True,
            route_result="FAIL_CLOSED",
            decisive_reason=(
                f"embeddings_enabled=true but APPS_RG_EMBEDDING_MODEL_PATH (or pre-provisioned artifacts/models/{CANONICAL_BGE_HF_ID}) is missing; no HF download permitted"
            ),
            chroma_persist_dir=chroma_dir,
        )

    return AppsRgEmbeddingSettings(
        embeddings_enabled=True,
        embedding_required=embedding_required,
        embedding_model_name=model_id,
        embedding_model_path=model_path,
        embedding_model_resolved=model_resolved,
        embedding_model_source=model_source,
        vector_db="chroma" if chroma_dir else "none",
        semantic_cache_enabled=semantic_cache_enabled,
        dense_retrieval_enabled=dense_requested and model_resolved,
        chroma_default_ef_allowed=False,
        chroma_default_ef_used=False,
        failure_mode="mark_ineligible" if not model_resolved else "not_applicable",
        semantic_cache_ineligible=not model_resolved,
        dense_retrieval_ineligible=not dense_requested,
        route_result="CONTINUE_WITH_NON_EMBEDDING_PATH",
        decisive_reason=(
            "explicit local BGE resolved"
            if model_resolved
            else "embeddings enabled but optional route — embedding-backed paths INELIGIBLE"
        ),
        chroma_persist_dir=chroma_dir,
    )


def apply_apps_rg_embedding_env_guards(
    settings: AppsRgEmbeddingSettings | None = None,
    *,
    route_section: str = "",
    chroma_persist_dir: str | None = None,
) -> AppsRgEmbeddingSettings:
    """Apply process env guards before any core L2 / apps_rg embedding init."""
    resolved = settings or resolve_apps_rg_embedding_settings(
        route_section=route_section,
        chroma_persist_dir=chroma_persist_dir,
    )
    if not resolved.embeddings_enabled:
        os.environ["SEMANTIC_CACHE_D2_ENABLED"] = "0"
        os.environ.setdefault("APPS_RG_R1B_SEMANTIC_PROOF", "INELIGIBLE")
    # Chroma is vector-store only; never allow Chroma/OpenAI default embedding functions.
    os.environ["APPS_RG_EMBEDDING_PROVIDER"] = "bge_local"
    os.environ["APPS_RG_FORBID_CHROMA_DEFAULT_EF"] = "1"
    os.environ.setdefault("CHROMA_DISABLE_DEFAULT_EMBEDDING", "1")
    if resolved.embedding_model_name:
        os.environ.setdefault("EMBEDDING_MODEL_ID", resolved.embedding_model_name)
    if resolved.embedding_model_path:
        os.environ.setdefault("APPS_RG_EMBEDDING_MODEL_PATH", resolved.embedding_model_path)
    os.environ.setdefault("APPS_RG_CHROMA_PRECOMPUTED_ONLY", "1")
    _logger.info(
        "apps_rg embedding settings: enabled=%s required=%s route=%s chroma_default_ef_used=%s",
        resolved.embeddings_enabled,
        resolved.embedding_required,
        resolved.route_result,
        resolved.chroma_default_ef_used,
    )
    return resolved


def assert_dense_retrieval_allowed(settings: AppsRgEmbeddingSettings) -> None:
    """Fail closed when dense C0 lane is configured but embeddings cannot run."""
    if settings.route_result == "FAIL_CLOSED":
        raise AppsRgEmbeddingFailClosedError(settings.decisive_reason)
    if settings.chroma_persist_dir and not settings.embeddings_enabled:
        raise AppsRgEmbeddingFailClosedError(settings.decisive_reason)
    if settings.dense_retrieval_enabled and settings.embedding_required:
        if not settings.embedding_model_resolved:
            raise AppsRgEmbeddingFailClosedError(settings.decisive_reason)


def load_bge_sentence_transformer(settings: AppsRgEmbeddingSettings) -> Any:
    """Compatibility loader using the app-owned local BGE constructor."""
    if not settings.embeddings_enabled:
        raise AppsRgEmbeddingFailClosedError("SentenceTransformer/BGE load forbidden when embeddings_enabled=false")
    if not settings.embedding_model_resolved or not settings.embedding_model_path:
        raise AppsRgEmbeddingFailClosedError(settings.decisive_reason or "BGE path unresolved")
    try:
        from infrastructure.device.device_manager import resolve_optimal_device

        default_device = resolve_optimal_device()
    except ImportError:
        default_device = "cpu"

    device = (
        os.environ.get("APPS_RG_HYDRATION_DEVICE", "").strip()
        or os.environ.get("EMBEDDING_DEVICE", "").strip()
        or os.environ.get("VECTOR_DB_DEVICE", "").strip()
        or default_device
    ).lower()
    try:
        from apps_rg.runtime.bge_embedding import (
            BgeEmbeddingContractError,
            load_local_bge_model,
            resolve_bge_runtime_key,
        )

        key = resolve_bge_runtime_key(
            model_path=settings.embedding_model_path,
            device=device,
        )
        return load_local_bge_model(key)
    except (ImportError, BgeEmbeddingContractError) as exc:
        detail = str(exc)
        if "Application Control policy" in detail or "torch._C" in detail:
            raise AppsRgEmbeddingFailClosedError(
                "PyTorch blocked by Windows Smart App Control (unsigned .pyd). Use WSL: tools/apps_rg/Invoke-AppsRgSectionWsl.ps1, or disable SAC: docs/guides/windows_smart_app_control_apps_rg.md"
            ) from exc
        raise AppsRgEmbeddingFailClosedError(
            detail or "sentence-transformers required for BGE but not installed"
        ) from exc


def write_embedding_settings_receipt(
    artifact_dir: Path | str | None,
    settings: AppsRgEmbeddingSettings,
) -> Path | None:
    if not artifact_dir or not str(artifact_dir).strip():
        return None
    root = Path(artifact_dir)
    root.mkdir(parents=True, exist_ok=True)
    out = root / EMBEDDING_SETTINGS_RECEIPT_NAME
    from apps_rg.runtime.c02_chroma_lifecycle import resolve_proof_class
    from apps_rg.runtime.product_output_policy import product_fail_closed_runtime

    payload = settings.to_receipt_dict()
    payload["product_fail_closed"] = product_fail_closed_runtime()
    payload["proof_class"] = resolve_proof_class()
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return out


def semantic_cache_r1b_eligibility(
    settings: AppsRgEmbeddingSettings | None = None,
) -> dict[str, Any]:
    """Return the auditable R1B eligibility decision.

    ``APPS_RG_ENABLE_R1B_SEMANTIC_CACHE`` is the explicit reuse-authority switch.
    BGE/Chroma readiness can make R1B technically probeable, but it must not be
    collapsed with authorization to short-circuit a whole-run generation.
    """
    reuse_flag_enabled = _env_truthy("APPS_RG_ENABLE_R1B_SEMANTIC_CACHE")
    s = settings or resolve_apps_rg_embedding_settings()
    probeable = bool(s.embeddings_enabled and s.semantic_cache_enabled and not s.semantic_cache_ineligible)
    reason = "eligible"
    status = "eligible"
    if not reuse_flag_enabled:
        reason = "APPS_RG_ENABLE_R1B_SEMANTIC_CACHE_FALSE"
        status = "disabled_by_policy"
    elif not s.embeddings_enabled:
        reason = "embeddings_disabled"
        status = "ineligible"
    elif not s.semantic_cache_enabled:
        reason = "semantic_cache_disabled"
        status = "ineligible"
    elif s.semantic_cache_ineligible:
        reason = s.decisive_reason or "semantic_cache_ineligible"
        status = "ineligible"
    return {
        "schema_version": "apps_rg.r1b_semantic_cache_eligibility.v1",
        "eligible": bool(reuse_flag_enabled and probeable),
        "probeable": probeable,
        "status": status,
        "reason": reason,
        "reuse_authority_env": "APPS_RG_ENABLE_R1B_SEMANTIC_CACHE",
        "reuse_authority_enabled": reuse_flag_enabled,
        "embeddings_enabled": bool(s.embeddings_enabled),
        "embedding_model_resolved": bool(s.embedding_model_resolved),
        "semantic_cache_enabled": bool(s.semantic_cache_enabled),
        "semantic_cache_ineligible": bool(s.semantic_cache_ineligible),
        "dense_retrieval_enabled": bool(s.dense_retrieval_enabled),
        "chroma_persist_dir": s.chroma_persist_dir,
        "decisive_reason": s.decisive_reason,
    }


def semantic_cache_r1b_eligible(
    settings: AppsRgEmbeddingSettings | None = None,
) -> bool:
    return bool(semantic_cache_r1b_eligibility(settings).get("eligible"))


__all__ = [
    "AppsRgEmbeddingFailClosedError",
    "AppsRgEmbeddingSettings",
    "EMBEDDING_SETTINGS_RECEIPT_NAME",
    "bootstrap_apps_rg_embedding_env",
    "apply_apps_rg_embedding_env_guards",
    "assert_dense_retrieval_allowed",
    "load_bge_sentence_transformer",
    "resolve_apps_rg_embedding_settings",
    "resolve_bge_m3_model_dir",
    "semantic_cache_r1b_eligibility",
    "semantic_cache_r1b_eligible",
    "write_embedding_settings_receipt",
]
