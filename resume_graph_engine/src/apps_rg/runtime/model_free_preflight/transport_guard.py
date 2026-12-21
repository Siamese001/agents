"""The preflight's model tripwire.

The preflight runs inside ``ZeroProviderReplayGuard`` (``post_runtime_replay``): provider
credentials are removed, every socket and child process raises, and importing a model SDK or a
local model library raises. Drafting (Claude CLI), judging (OpenAI CLI) and HTTP providers all need a
child process or a socket, so none of them can run. Every blocked attempt is counted, and a
non-zero count turns the preflight into a FAIL (``guard_rows``); a stage that catches the block
cannot hide it.

Embeddings are models too. The pipeline reads them through the embedding settings, so the guard
turns them off; allocation then takes the code's own no-embedding route and records it. The X2
overlap check scores prose pairs with a dense BGE channel: inside the guard that channel gets
mutually orthogonal vectors (every dense pair scores 0), so the check's lexical channels run in full
and the dense channel is reported as not replayed.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from apps_rg.config.runtime_env import get_runtime_environ
from apps_rg.runtime.post_runtime_replay import ZeroProviderReplayGuard

# SDKs and local model libraries. Importing any of them while the guard is active raises and is
# counted. Model weights load only through these libraries (torch, transformers,
# sentence_transformers, FlagEmbedding), so the app's own BGE modules stay importable: the
# keyword-only retrieval route imports their vector helpers without loading a model, and blocking
# them would push the replay off the route a live run takes with embeddings off. Modules already
# imported (for example by a test harness) stay importable; calling them still needs a socket, a
# child process or model weights.
MODEL_IMPORT_PREFIXES: tuple[str, ...] = (
    "anthropic",
    "openai",
    "litellm",
    "google.generativeai",
    "google.genai",
    "sentence_transformers",
    "transformers",
    "torch",
    "FlagEmbedding",
    "vllm",
    "llama_cpp",  # ssot: exempt(HARDCODED_MODEL_LITERAL)
    "apps_research.integrations.llm_client",
    "apps_research.integrations.provider_gateway",
    "apps_research.integrations.ide_cli_research_gateway",
    "apps_research.engines",
)

# Settings for the replay: every embedding-backed path off (``embedding_settings``), and L0 route
# evidence recorded as unsigned, since the guard removes the route signing secret and nothing the
# preflight builds is published.
PREFLIGHT_ENV: Mapping[str, str | None] = {
    "EMBEDDING_ENABLED": "0",
    "APPS_RG_EMBEDDING_ENABLED": "0",
    "CHROMA_PERSIST_DIR": None,
    "APPS_RG_GRAPH_SKILL_EMBEDDINGS_REQUIRED": "0",
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "APPS_RG_ROUTE_SIGNING_POSTURE": "unsigned_test",
}

DENSE_CHANNEL_NOTE = "x2 overlap dense BGE channel not replayed (model-backed); lexical channels replayed"


def orthogonal_dense_vectors(texts: Sequence[str]) -> list[list[float]]:
    """One unit vector per text, pairwise orthogonal: every dense cosine is 0, so no dense finding."""
    count = len(texts)
    return [[1.0 if column == row else 0.0 for column in range(count)] for row in range(count)]


@contextmanager
def _env_override(values: Mapping[str, str | None]) -> Iterator[None]:
    environ = get_runtime_environ()
    saved = {key: environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value is None:
                environ.pop(key, None)
            else:
                environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                environ.pop(key, None)
            else:
                environ[key] = value


@contextmanager
def _dense_channel_substituted() -> Iterator[None]:
    from apps_rg.runtime.quality import overlap_engine

    original = overlap_engine._default_dense_embedder
    overlap_engine._default_dense_embedder = orthogonal_dense_vectors
    try:
        yield
    finally:
        overlap_engine._default_dense_embedder = original


@contextmanager
def model_free_guard() -> Iterator[ZeroProviderReplayGuard]:
    """Activate the tripwire, embedding-off settings and the dense-channel substitution."""
    guard = ZeroProviderReplayGuard(forbidden_import_prefixes=MODEL_IMPORT_PREFIXES)
    with _env_override(PREFLIGHT_ENV), guard, _dense_channel_substituted():
        yield guard


def guard_attempts(guard: ZeroProviderReplayGuard) -> dict[str, int]:
    return {key: int(value) for key, value in guard.counters.to_dict().items() if int(value)}


def source_tree_stamp(root: Path) -> dict[str, tuple[int, int]]:
    """Size and modification time of every file under a saved run (cheap immutability check)."""
    stamp: dict[str, tuple[int, int]] = {}
    for current, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            path = Path(current) / name
            try:
                info = path.lstat()
            except OSError:
                continue
            stamp[str(path.relative_to(root))] = (int(info.st_size), int(info.st_mtime_ns))
    return stamp


def stamp_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, list[str]]:
    return {
        "added": sorted(set(after) - set(before)),
        "removed": sorted(set(before) - set(after)),
        "changed": sorted(key for key in set(before) & set(after) if before[key] != after[key]),
    }


__all__ = [
    "DENSE_CHANNEL_NOTE",
    "MODEL_IMPORT_PREFIXES",
    "PREFLIGHT_ENV",
    "guard_attempts",
    "model_free_guard",
    "orthogonal_dense_vectors",
    "source_tree_stamp",
    "stamp_delta",
]
