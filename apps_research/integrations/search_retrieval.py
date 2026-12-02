"""Web retrieval adapter for ``apps_research``.

Defaults to keyless direct public web retrieval (``direct_public_web``: Google
News RSS, Wikipedia API, Wikidata + official company website fetch, DuckDuckGo
Instant Answer API, SEC EDGAR filings, and Hacker News Algolia) with zero
Docker or commercial API-key requirements.

Self-hosted SearXNG remains available as an explicit opt-in via
``APPS_RESEARCH_SEARCH_PROVIDER=searxng`` (with ``SEARXNG_BASE_URL`` required),
and offline fail-closed execution is available via
``APPS_RESEARCH_SEARCH_PROVIDER=disabled``. Paid fallbacks such as Tavily are
strictly prohibited.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError

from apps_research.integrations.public_web_sources import (
    DEFAULT_PUBLIC_WEB_FEEDS,
    PublicWebTransportError,
    retrieve_direct_public_web,
)

_log = logging.getLogger("apps_research.search_retrieval")

_PROVIDER_ENV = "APPS_RESEARCH_SEARCH_PROVIDER"
_PUBLIC_FEEDS_ENV = "APPS_RESEARCH_PUBLIC_WEB_FEEDS"
_BASE_URL_ENV = "SEARXNG_BASE_URL"
_TIMEOUT_ENV = "SEARXNG_TIMEOUT_SECONDS"
_WEB_TIMEOUT_ENV = "APPS_RESEARCH_WEB_TIMEOUT_SECONDS"
_CATEGORIES_ENV = "SEARXNG_CATEGORIES"
_ENGINES_ENV = "SEARXNG_ENGINES"
_RETRIEVAL_V2_ENV = "APPS_RESEARCH_RETRIEVAL_V2"
_DEFAULT_TIMEOUT_SECONDS = 20.0

DEFAULT_SEARCH_PROVIDER = "direct_public_web"
SUPPORTED_SEARCH_PROVIDERS: tuple[str, ...] = (
    "direct_public_web",
    "searxng",
    "disabled",
)


def apply_contextual_prefix(
    chunk: str,
    *,
    doc_title: str = "",
    surrounding_text: str = "",
) -> str:
    """Wrap ``chunk`` with the contextual-retrieval template used by PA tests."""
    return (
        f"<document>{doc_title}</document>\n"
        f"<chunk_context>{surrounding_text}</chunk_context>\n"
        f"{chunk}"
    )


@dataclass(frozen=True)
class RetrievedDoc:
    """A single web search hit, normalized for downstream rerank."""

    url: str
    title: str
    snippet: str
    score: float
    engines: tuple[str, ...] = ()


class RetryableRetrievalTransportError(RuntimeError):
    """Web retrieval transport failed in a way that permits one bounded retry."""


def active_search_provider() -> str:
    """Resolve the active search backend (``direct_public_web`` by default)."""
    from infrastructure.config.env_loader import get_env_str

    raw = get_env_str(_PROVIDER_ENV, "").strip().lower()
    if not raw:
        return DEFAULT_SEARCH_PROVIDER
    if raw not in SUPPORTED_SEARCH_PROVIDERS:
        raise RuntimeError(
            f"Unsupported {_PROVIDER_ENV}={raw!r}. "
            f"Supported providers: {', '.join(SUPPORTED_SEARCH_PROVIDERS)}. "
            "Tavily is not an apps_research fallback provider."
        )
    return raw


def _configured_public_feeds() -> tuple[str, ...]:
    raw = _optional_csv_env(_PUBLIC_FEEDS_ENV)
    if not raw:
        return DEFAULT_PUBLIC_WEB_FEEDS
    feeds = tuple(dict.fromkeys(part.strip().lower() for part in raw.split(",") if part.strip()))
    unknown = [feed for feed in feeds if feed not in DEFAULT_PUBLIC_WEB_FEEDS]
    if unknown:
        raise RuntimeError(
            f"Unsupported {_PUBLIC_FEEDS_ENV} entries: {', '.join(unknown)}. "
            f"Allowed feeds: {', '.join(DEFAULT_PUBLIC_WEB_FEEDS)}"
        )
    return feeds


def is_retrieval_configured() -> bool:
    """Return True when the active search provider is ready for live retrieval."""
    from infrastructure.config.env_loader import get_env_str

    provider = active_search_provider()
    if provider == "disabled":
        return False
    if provider == "searxng":
        return bool(get_env_str(_BASE_URL_ENV, "").strip())
    return True


def _require_base_url() -> str:
    from infrastructure.config.env_loader import get_env_str

    base_url = get_env_str(_BASE_URL_ENV, "").strip()
    if not base_url:
        raise RuntimeError(
            f"{_BASE_URL_ENV} is not set. "
            "Set APPS_RESEARCH_SEARCH_PROVIDER=direct_public_web for keyless "
            "direct public web retrieval, or set SEARXNG_BASE_URL to your "
            "SearXNG instance base URL with JSON search output enabled. "
            "Tavily is not an apps_research fallback provider."
        )
    return base_url.rstrip("/")


def _timeout_seconds() -> float:
    from infrastructure.config.env_loader import get_env_str

    raw = get_env_str(_WEB_TIMEOUT_ENV, "").strip() or get_env_str(_TIMEOUT_ENV, "").strip()
    if not raw:
        return _DEFAULT_TIMEOUT_SECONDS
    try:
        return max(1.0, float(raw))
    except ValueError as exc:
        raise RuntimeError(
            f"{_WEB_TIMEOUT_ENV}/{_TIMEOUT_ENV} must be a numeric timeout in seconds"
        ) from exc


def _optional_csv_env(name: str) -> str | None:
    from infrastructure.config.env_loader import get_env_str

    value = get_env_str(name, "").strip()
    return value or None


def _flag_enabled(name: str) -> bool:
    from infrastructure.config.env_loader import get_env_bool

    return get_env_bool(name, False)


def _safe_base_url_origin(raw: str) -> str:
    parsed = urllib.parse.urlparse(raw.strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def retrieval_config_snapshot(*, query_families: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    """Return the effective retrieval config safe to persist in run artifacts.

    Records material routing/provenance inputs without leaking query text,
    credentials, or a full local URL path.
    """
    from infrastructure.config.env_loader import get_env_str

    provider = active_search_provider()
    families = list(dict.fromkeys(str(f) for f in query_families if str(f).strip()))
    if provider == "searxng":
        base_url = get_env_str(_BASE_URL_ENV, "").strip()
        return {
            "schema_version": "apps_research.retrieval_config_snapshot/v1",
            "provider": "searxng",
            "provider_profile": "searxng_json_search",
            "base_url_configured": bool(base_url),
            "base_url_origin": _safe_base_url_origin(base_url) if base_url else "",
            "timeout_seconds": _timeout_seconds(),
            "categories": _optional_csv_env(_CATEGORIES_ENV) or "",
            "engines": _optional_csv_env(_ENGINES_ENV) or "",
            "retrieval_v2_env_value": get_env_str(_RETRIEVAL_V2_ENV, "").strip(),
            "retrieval_v2_enabled": _flag_enabled(_RETRIEVAL_V2_ENV),
            "experimental_retrieval_v2": _flag_enabled(_RETRIEVAL_V2_ENV),
            "query_families": families,
        }
    if provider == "disabled":
        return {
            "schema_version": "apps_research.retrieval_config_snapshot/v1",
            "provider": "disabled",
            "provider_profile": "disabled_fail_closed",
            "base_url_configured": False,
            "base_url_origin": "",
            "timeout_seconds": _timeout_seconds(),
            "categories": "",
            "engines": "",
            "retrieval_v2_env_value": get_env_str(_RETRIEVAL_V2_ENV, "").strip(),
            "retrieval_v2_enabled": _flag_enabled(_RETRIEVAL_V2_ENV),
            "experimental_retrieval_v2": _flag_enabled(_RETRIEVAL_V2_ENV),
            "query_families": families,
        }
    feeds = _configured_public_feeds()
    return {
        "schema_version": "apps_research.retrieval_config_snapshot/v1",
        "provider": "direct_public_web",
        "provider_profile": "direct_public_web_feeds",
        "base_url_configured": True,
        "base_url_origin": "https://public-web-feeds",
        "timeout_seconds": _timeout_seconds(),
        "categories": "general,news,reference,filings",
        "engines": ",".join(feeds),
        "enabled_feeds": list(feeds),
        "retrieval_v2_env_value": get_env_str(_RETRIEVAL_V2_ENV, "").strip(),
        "retrieval_v2_enabled": _flag_enabled(_RETRIEVAL_V2_ENV),
        "experimental_retrieval_v2": _flag_enabled(_RETRIEVAL_V2_ENV),
        "query_families": families,
    }


def _coerce_score(hit: dict[str, Any], fallback: float) -> float:
    raw = hit.get("score")
    if raw is None:
        return fallback
    try:
        return float(raw)
    except (TypeError, ValueError):
        return fallback


def _normalize_engines(hit: dict[str, Any]) -> tuple[str, ...]:
    raw_engines = hit.get("engines")
    if isinstance(raw_engines, str):
        candidates = [raw_engines]
    elif isinstance(raw_engines, (list, tuple, set)):
        candidates = list(raw_engines)
    else:
        candidates = []
    if not candidates and hit.get("engine"):
        candidates = [hit["engine"]]
    return tuple(
        dict.fromkeys(
            str(engine).strip()
            for engine in candidates
            if str(engine).strip()
        )
    )


def _normalize_results(payload: Any, *, top_k: int) -> list[RetrievedDoc]:
    results = payload.get("results", []) if isinstance(payload, dict) else []
    docs: list[RetrievedDoc] = []
    for index, hit in enumerate(results):
        if not isinstance(hit, dict):
            continue
        url = str(hit.get("url") or "").strip()
        if not url:
            continue
        title = str(hit.get("title") or url).strip()
        snippet = str(hit.get("content") or hit.get("snippet") or "").strip()
        fallback_score = max(0.0, 1.0 - (index * 0.01))
        docs.append(
            RetrievedDoc(
                url=url,
                title=title,
                snippet=snippet,
                score=_coerce_score(hit, fallback_score),
                engines=_normalize_engines(hit),
            )
        )
        if len(docs) >= top_k:
            break
    return docs


def _load_searxng_json(url: str, *, params: dict[str, str | int], timeout: float) -> Any:
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{url}?{query}",
        headers={"Accept": "application/json"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _retrieve_via_searxng(query: str, *, top_k: int) -> list[RetrievedDoc]:
    base_url = _require_base_url()
    params: dict[str, str | int] = {
        "q": query,
        "format": "json",
    }
    categories = _optional_csv_env(_CATEGORIES_ENV)
    engines = _optional_csv_env(_ENGINES_ENV)
    if categories:
        params["categories"] = categories
    if engines:
        params["engines"] = engines

    url = f"{base_url}/search"
    try:
        payload = _load_searxng_json(url, params=params, timeout=_timeout_seconds())
    except HTTPError as exc:
        status_code = exc.code or "unknown"
        if status_code == 403:
            raise RuntimeError(
                "SEARXNG_HTTP_403_JSON_FORMAT_DISABLED: SearXNG returned 403. "
                "Confirm the instance enables JSON output for search.format=json."
            ) from exc
        raise RuntimeError(f"SearXNG search failed with HTTP status {status_code}") from exc
    except (TimeoutError, OSError) as exc:
        raise RetryableRetrievalTransportError(
            f"SearXNG search request failed: {exc}"
        ) from exc
    except (json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError("SearXNG search response was not valid JSON") from exc

    docs = _normalize_results(payload, top_k=top_k)
    _log.info("[searxng] sub_query=%r returned %d docs", query, len(docs))
    return docs


def _retrieve_via_direct_public_web(query: str, *, top_k: int) -> list[RetrievedDoc]:
    feeds = _configured_public_feeds()
    try:
        hits = retrieve_direct_public_web(
            query,
            top_k=top_k,
            timeout=_timeout_seconds(),
            enabled_feeds=feeds,
        )
    except PublicWebTransportError as exc:
        raise RetryableRetrievalTransportError(str(exc)) from exc
    docs = [
        RetrievedDoc(
            url=hit.url,
            title=hit.title,
            snippet=hit.snippet,
            score=hit.score,
            engines=hit.engines,
        )
        for hit in hits
    ]
    _log.info("[direct_public_web] sub_query=%r returned %d docs", query, len(docs))
    return docs


def retrieve(sub_query: str, top_k: int = 10) -> list[RetrievedDoc]:
    """Fetch up to ``top_k`` grounded web docs for ``sub_query``.

    Routes through keyless direct public web feeds by default
    (``APPS_RESEARCH_SEARCH_PROVIDER=direct_public_web``), or self-hosted
    SearXNG when explicitly opted in via ``APPS_RESEARCH_SEARCH_PROVIDER=searxng``.

    Raises:
        ValueError: if ``sub_query`` or ``top_k`` is invalid.
        RuntimeError: if retrieval is disabled, misconfigured, or all feeds fail.
    """
    query = (sub_query or "").strip()
    if not query:
        raise ValueError("sub_query must be non-empty")
    if top_k <= 0:
        raise ValueError("top_k must be positive")

    provider = active_search_provider()
    if provider == "disabled":
        raise RuntimeError(
            "APPS_RESEARCH_SEARCH_PROVIDER=disabled: web retrieval is disabled. "
            "Tavily is not an apps_research fallback provider."
        )
    if provider == "searxng":
        return _retrieve_via_searxng(query, top_k=top_k)
    return _retrieve_via_direct_public_web(query, top_k=top_k)


__all__ = [
    "DEFAULT_SEARCH_PROVIDER",
    "RetrievedDoc",
    "RetryableRetrievalTransportError",
    "SUPPORTED_SEARCH_PROVIDERS",
    "active_search_provider",
    "apply_contextual_prefix",
    "is_retrieval_configured",
    "retrieve",
    "retrieval_config_snapshot",
]
