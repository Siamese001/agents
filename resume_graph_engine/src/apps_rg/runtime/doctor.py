"""apps_rg ``doctor`` — fresh-checkout preflight diagnostics.

Plan: apps-rg-e2e-gap-remediation-7e2d9c (W1 — fail-loud / exit codes; gaps G1, G2-preflight, G5).

A clean checkout is missing the prerequisites a product run needs (a signed-in headless Claude CLI for
keyless drafting, a signed-in headless OpenAI CLI for keyless judging, a populated
``fact_vectors`` Chroma collection, a resolvable local BGE-m3 embedding model). Today those gaps only
surface deep inside C0.2 as an opaque ``REQUIRED_PROOF_ABSENT``. ``doctor`` checks each prerequisite
up front and reports a named status plus remediation. With ``--strict`` any *required* failure makes
the process exit non-zero (``EXIT_CONFIG_ERROR``) so the operator gets the exact missing-prerequisite
list instead of an empty resume later.

Invoked via ``python -m apps_rg doctor [--strict] [--json]`` (intercepted in ``apps_rg.__main__.main``).
"""

from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str
import argparse
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from apps_rg.runtime.core_model_catalog import BGE_M3_MODEL_ID
from apps_rg.runtime.cli_exit_codes import EXIT_CONFIG_ERROR, EXIT_SUCCESS

REQUIRED = "required"
RECOMMENDED = "recommended"

BOOTSTRAP_CMD = "python -m apps_rg bootstrap fact-vectors --strict"
FACT_VECTORS_COLLECTION = "fact_vectors"


@dataclass
class DoctorCheck:
    """One prerequisite verdict."""

    name: str
    ok: bool
    severity: str
    detail: str
    remediation: str = ""

    @property
    def is_blocking(self) -> bool:
        """A required check that failed — the reason ``--strict`` exits non-zero."""
        return (not self.ok) and self.severity == REQUIRED


def _repo_root() -> Path:
    from apps_rg.repository_layout import repository_root

    return repository_root(Path(__file__))


def _resolve_chroma_path() -> str:
    return (get_runtime_env_str("CHROMA_PERSIST_DIR", "") or "").strip()


def _check_ide_cli_generation() -> DoctorCheck:
    """Drafting runs on an approved Claude model through the signed-in, keyless headless Claude CLI."""
    from apps_rg.runtime.providers.ide_cli_generation import (
        CLI_DRAFTING_TRANSPORT,
        cli_drafting_models,
        cli_drafting_unavailable_reason,
        external_api_forbidden,
        generation_transport,
    )
    from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError

    try:
        transport = generation_transport()
    except ProviderGatewayError as exc:
        return DoctorCheck(
            "ide_cli_generation",
            False,
            REQUIRED,
            f"generation transport misconfigured: {exc}",
            f"Set ide_cli_generation.transport: {CLI_DRAFTING_TRANSPORT} in apps_rg/config/provider_profiles.yaml "
            "and unset APPS_RG_GENERATION_TRANSPORT.",
        )
    if transport != CLI_DRAFTING_TRANSPORT:
        return DoctorCheck(
            "ide_cli_generation",
            False,
            REQUIRED,
            f"generation transport is {transport!r}; apps_rg drafts keyless through {CLI_DRAFTING_TRANSPORT} only",
            f"Unset APPS_RG_GENERATION_TRANSPORT (or set it to {CLI_DRAFTING_TRANSPORT}).",
        )
    if not cli_drafting_models():
        return DoctorCheck(
            "ide_cli_generation",
            False,
            REQUIRED,
            "ide_cli_generation.drafting_models lists no approved Claude drafting model",
            "Pin Claude Sonnet 5.5 / Sonnet 5.6 / Opus 5.5 / Opus 5.6 / Haiku 4.5 / Haiku 5.5 ids in ide_cli_generation.drafting_models.",
        )
    reason = cli_drafting_unavailable_reason()
    if reason:
        return DoctorCheck(
            "ide_cli_generation",
            False,
            REQUIRED,
            f"headless Claude CLI unavailable for drafting: {reason}",
            "Install Claude Code, sign in with your Claude subscription (`claude` then /login), and put it on "
            "PATH, point CLAUDE_CLI_BIN at it, or install the Claude desktop app (its bundled build is used). "
            "No provider API key is needed or used.",
        )
    fail_closed = "on" if external_api_forbidden() else "OFF"
    return DoctorCheck(
        "ide_cli_generation",
        True,
        REQUIRED,
        f"headless Claude CLI ready for drafting (transport={CLI_DRAFTING_TRANSPORT}, "
        f"external API fail-closed={fail_closed})",
    )


def _check_ide_cli_judging() -> DoctorCheck:
    """Judges, selectors and reasoning reviewers run keyless on the headless OpenAI CLI (``codex exec``)."""
    from apps_rg.runtime.providers.openai_cli_transport import OPENAI_CLI_ENV_VAR
    from apps_rg.runtime.providers.ide_cli_generation import ide_cli_generation_unavailable_reason

    reason = ide_cli_generation_unavailable_reason()
    if reason:
        return DoctorCheck(
            "ide_cli_judging",
            False,
            REQUIRED,
            f"headless OpenAI CLI unavailable for judging: {reason}",
            "Install the ChatGPT app (its bundled OpenAI CLI, signed in with `codex login`) or point "
            f"{OPENAI_CLI_ENV_VAR} at an OpenAI CLI binary. No provider API key is needed or used.",
        )
    return DoctorCheck("ide_cli_judging", True, REQUIRED, "headless OpenAI CLI ready for judging")


def _check_chroma_path() -> DoctorCheck:
    path = _resolve_chroma_path()
    if path:
        return DoctorCheck(
            "chroma_persist_dir", True, REQUIRED, f"CHROMA_PERSIST_DIR={path}"
        )
    return DoctorCheck(
        "chroma_persist_dir",
        False,
        REQUIRED,
        "CHROMA_PERSIST_DIR unset (embedding env not bootstrapped, or EMBEDDING_ENABLED is false)",
        "Set EMBEDDING_ENABLED=true and CHROMA_PERSIST_DIR=./data/cache/chromadb in .env.",
    )


def _check_embedding_model() -> DoctorCheck:
    try:
        from apps_rg.runtime.embedding_settings import resolve_apps_rg_embedding_settings

        settings = resolve_apps_rg_embedding_settings(
            chroma_persist_dir=_resolve_chroma_path() or None
        )
    except Exception as exc:  # guardian: allow-broad-exception -- doctor reports resolver failure as a diagnostic; it must never crash the operator's preflight
        return DoctorCheck(
            "embedding_model",
            False,
            REQUIRED,
            f"embedding settings resolver failed: {exc}",
            "Check EMBEDDING_ENABLED / APPS_RG_EMBEDDING_MODEL_PATH in .env.",
        )
    if not getattr(settings, "embeddings_enabled", False):
        return DoctorCheck(
            "embedding_model",
            False,
            REQUIRED,
            f"embeddings disabled (route_result={getattr(settings, 'route_result', '')}; "
            f"{getattr(settings, 'decisive_reason', '')})",
            "Set EMBEDDING_ENABLED=true and provide the local BGE-m3 model path.",
        )
    if not getattr(settings, "embedding_model_resolved", False):
        return DoctorCheck(
            "embedding_model",
            False,
            REQUIRED,
            f"BGE model '{getattr(settings, 'embedding_model_name', '')}' not resolved "
            f"(source={getattr(settings, 'embedding_model_source', '')})",
            f"Set APPS_RG_EMBEDDING_MODEL_PATH to the local {BGE_M3_MODEL_ID} snapshot directory.",
        )
    return DoctorCheck(
        "embedding_model",
        True,
        REQUIRED,
        f"BGE model '{getattr(settings, 'embedding_model_name', '')}' resolved "
        f"(source={getattr(settings, 'embedding_model_source', '')})",
    )


def _check_fact_vectors() -> DoctorCheck:
    """Verify the fact_vectors Chroma collection exists AND is populated (G2)."""
    path = _resolve_chroma_path()
    if not path:
        return DoctorCheck(
            "fact_vectors_collection",
            False,
            REQUIRED,
            "cannot check fact_vectors: CHROMA_PERSIST_DIR is unset",
            f"Configure CHROMA_PERSIST_DIR, then build the collection: {BOOTSTRAP_CMD}.",
        )
    try:
        from apps_rg.runtime.chroma_precomputed_collection import (
            get_precomputed_embeddings_collection_for_query,
            persistent_chroma_client,
        )

        try:
            client = persistent_chroma_client(path)
        except Exception as exc:  # guardian: allow-broad-exception -- Chroma process cache may already hold the same path with default test settings
            if "different settings" not in str(exc):
                raise
            client = persistent_chroma_client(path, use_default_settings=True)
        collection = get_precomputed_embeddings_collection_for_query(
            client, FACT_VECTORS_COLLECTION
        )
        count = int(collection.count())
    except Exception as exc:  # guardian: allow-broad-exception -- Chroma collection-error taxonomy varies by version; doctor classifies any failure as a missing-prerequisite diagnostic
        return DoctorCheck(
            "fact_vectors_collection",
            False,
            REQUIRED,
            f"fact_vectors collection unavailable at {path!r}: {exc}",
            f"Build it from tracked graph/proof-pool sources: {BOOTSTRAP_CMD}.",
        )
    if count <= 0:
        return DoctorCheck(
            "fact_vectors_collection",
            False,
            REQUIRED,
            f"fact_vectors collection present but EMPTY (0 atoms) at {path!r}",
            f"Populate it: {BOOTSTRAP_CMD}.",
        )
    return DoctorCheck(
        "fact_vectors_collection",
        True,
        REQUIRED,
        f"fact_vectors present with {count} atoms at {path!r}",
    )


def _check_code_origin() -> DoctorCheck:
    """Verify apps_rg is imported from the checkout doctor runs in (worktree + shared .venv trap)."""
    from apps_rg.runtime.code_origin import detect_code_origin_mismatch

    mismatch = detect_code_origin_mismatch()
    if mismatch is not None:
        return DoctorCheck("code_origin", False, REQUIRED, mismatch.describe(), mismatch.remediation)
    from apps_rg.runtime.code_origin import imported_code_checkout

    return DoctorCheck("code_origin", True, REQUIRED, f"apps_rg imported from {imported_code_checkout()}")


def _check_skills_graph_sqlite() -> DoctorCheck:
    """Verify the gitignored augmented skills graph SQLite (C03 graph lane input) is materialized."""
    from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path

    path = default_graph_sqlite_path()
    if path.is_file() and path.stat().st_size > 0:
        return DoctorCheck(
            "skills_graph_sqlite", True, REQUIRED, f"{path} ({path.stat().st_size // 1_000_000} MB)"
        )
    return DoctorCheck(
        "skills_graph_sqlite",
        False,
        REQUIRED,
        f"augmented skills graph SQLite missing or empty at {path}",
        "Seed it in a worktree: python tools/pr_governance.py bootstrap <worktree>; or rebuild: "
        "python resume_graph_engine/src/apps_rg/fact_inventory/run_materialize_augmented_skills_graph_sqlite.py",
    )


def run_doctor(
    *, strict: bool, bootstrap_env: bool = True, repo_root: Path | None = None
) -> tuple[list[DoctorCheck], int]:
    """Run all prerequisite checks; return (checks, process_exit_code).

    ``bootstrap_env`` loads ``.env`` + embedding env so checks reflect the *effective* runtime
    state (tests pass ``False`` to control the environment deterministically).
    """
    if bootstrap_env:
        root = repo_root or _repo_root()
        try:
            from apps_rg.runtime.env_bootstrap import bootstrap_apps_rg_env

            bootstrap_apps_rg_env(repo_root=root)
        except Exception:  # guardian: allow-broad-exception -- doctor fail-soft: env bootstrap is best-effort; checks still run and report the gap
            pass
        try:
            from apps_rg.runtime.embedding_settings import bootstrap_apps_rg_embedding_env

            bootstrap_apps_rg_embedding_env(repo_root=root)
        except Exception:  # guardian: allow-broad-exception -- doctor fail-soft: embedding-env bootstrap is best-effort; checks still run and report the gap
            pass

    checks: list[DoctorCheck] = [
        _check_code_origin(),
        _check_skills_graph_sqlite(),
        _check_ide_cli_generation(),
        _check_ide_cli_judging(),
        _check_chroma_path(),
        _check_embedding_model(),
        _check_fact_vectors(),
    ]
    blocking = [c for c in checks if c.is_blocking]
    exit_code = EXIT_CONFIG_ERROR if (strict and blocking) else EXIT_SUCCESS
    return checks, exit_code


def _render(checks: list[DoctorCheck], *, strict: bool, exit_code: int) -> None:
    print("apps_rg doctor — fresh-checkout preflight", flush=True)
    print(f"mode={'strict' if strict else 'report'}  exit_code={exit_code}", flush=True)
    for check in checks:
        mark = "PASS" if check.ok else ("FAIL" if check.severity == REQUIRED else "WARN")
        print(f"  [{mark}] {check.name}: {check.detail}", flush=True)
        if not check.ok and check.remediation:
            print(f"         -> {check.remediation}", flush=True)
    blocking = [c for c in checks if c.is_blocking]
    if blocking:
        names = ", ".join(c.name for c in blocking)
        print(f"BLOCKED: missing required prerequisites: {names}", flush=True)
    else:
        print("OK: all required prerequisites satisfied", flush=True)


def run_doctor_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m apps_rg doctor",
        description="apps_rg fresh-checkout preflight diagnostics (plan apps-rg-e2e-gap-remediation-7e2d9c).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any required prerequisite is missing.",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON instead of a table."
    )
    namespace = parser.parse_args(argv)
    checks, exit_code = run_doctor(strict=namespace.strict)
    if namespace.json:
        import json

        print(
            json.dumps(
                {
                    "tool": "apps_rg.doctor",
                    "strict": namespace.strict,
                    "exit_code": exit_code,
                    "checks": [asdict(c) for c in checks],
                },
                indent=2,
            ),
            flush=True,
        )
    else:
        _render(checks, strict=namespace.strict, exit_code=exit_code)
    return exit_code


__all__ = [
    "BOOTSTRAP_CMD",
    "DoctorCheck",
    "run_doctor",
    "run_doctor_cli",
]
