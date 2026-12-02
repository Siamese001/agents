"""apps-test-model: APP CONTRACT.

Tests for apps_research.integrations.search_retrieval and public_web_sources.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest

from apps_research.integrations import public_web_sources as pws
from apps_research.integrations.search_retrieval import (
    DEFAULT_SEARCH_PROVIDER,
    RetrievedDoc,
    RetryableRetrievalTransportError,
    active_search_provider,
    is_retrieval_configured,
    retrieve,
    retrieval_config_snapshot,
)


class _FakeResponse:
    def __init__(self, payload=None, *, raw_bytes: bytes | None = None, json_error: bool = False):
        self._payload = payload if payload is not None else {}
        self._raw_bytes = raw_bytes
        self._json_error = json_error

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit: int = -1):
        if self._raw_bytes is not None:
            return self._raw_bytes
        if self._json_error:
            return b"{"
        return json.dumps(self._payload).encode("utf-8")


@pytest.fixture(autouse=True)
def _clear_caches():
    pws.clear_public_web_caches()
    yield
    pws.clear_public_web_caches()


# ---------------------------------------------------------------------------
# Default provider: keyless direct_public_web
# ---------------------------------------------------------------------------


def test_default_provider_is_direct_public_web(monkeypatch):
    monkeypatch.delenv("APPS_RESEARCH_SEARCH_PROVIDER", raising=False)
    monkeypatch.delenv("SEARXNG_BASE_URL", raising=False)
    assert active_search_provider() == DEFAULT_SEARCH_PROVIDER == "direct_public_web"
    assert is_retrieval_configured() is True
    snapshot = retrieval_config_snapshot(query_families=["company_basics"])
    assert snapshot["provider"] == "direct_public_web"
    assert snapshot["provider_profile"] == "direct_public_web_feeds"
    assert snapshot["base_url_configured"] is True
    assert "google_news_rss" in snapshot["enabled_feeds"]
    assert "wikipedia" in snapshot["enabled_feeds"]


def test_disabled_provider_fails_closed_and_ignores_tavily_key(monkeypatch):
    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "disabled")
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")
    assert is_retrieval_configured() is False
    with pytest.raises(RuntimeError) as exc_info:
        retrieve("Anthropic partnerships", top_k=3)
    msg = str(exc_info.value)
    assert "disabled" in msg
    assert "Tavily is not an apps_research fallback provider" in msg


def test_unsupported_provider_fails_closed(monkeypatch):
    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "tavily")
    with pytest.raises(RuntimeError, match="Unsupported APPS_RESEARCH_SEARCH_PROVIDER"):
        retrieve("Anthropic partnerships", top_k=3)


def test_empty_subquery_raises(monkeypatch):
    monkeypatch.delenv("APPS_RESEARCH_SEARCH_PROVIDER", raising=False)
    with pytest.raises(ValueError, match="sub_query"):
        retrieve("", top_k=5)


def test_invalid_top_k_raises(monkeypatch):
    monkeypatch.delenv("APPS_RESEARCH_SEARCH_PROVIDER", raising=False)
    with pytest.raises(ValueError, match="top_k"):
        retrieve("query", top_k=0)


def test_direct_public_web_normalizes_and_deduplicates_multi_feeds(monkeypatch):
    monkeypatch.delenv("APPS_RESEARCH_SEARCH_PROVIDER", raising=False)
    monkeypatch.setenv(
        "APPS_RESEARCH_PUBLIC_WEB_FEEDS",
        "google_news_rss,wikipedia,ddg_instant",
    )

    rss_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b"<rss><channel>"
        b"<item>"
        b"<title>Acme AI Launches Enterprise Platform</title>"
        b"<link>https://news.example.com/acme-ai</link>"
        b"<pubDate>Mon, 01 Dec 2026 12:00:00 GMT</pubDate>"
        b"<source>TechWire</source>"
        b"<description>Acme AI announced its enterprise agentic AI platform.</description>"
        b"</item>"
        b"</channel></rss>"
    )
    wiki_search = {"query": {"search": [{"title": "Acme AI", "snippet": "Acme AI overview"}]}}
    wiki_extract = {
        "query": {
            "pages": {
                "1": {
                    "title": "Acme AI",
                    "fullurl": "https://en.wikipedia.org/wiki/Acme_AI",
                    "extract": "Acme AI is an enterprise software company.",
                }
            }
        }
    }
    ddg_json = {
        "Heading": "Acme AI",
        "AbstractText": "Acme AI builds enterprise artificial intelligence systems.",
        "AbstractURL": "https://en.wikipedia.org/wiki/Acme_AI",
        "Results": [],
    }

    def _fake_urlopen(request, *, timeout):
        url = request.full_url
        if "news.google.com/rss/search" in url:
            return _FakeResponse(raw_bytes=rss_xml)
        if "en.wikipedia.org/w/api.php" in url and "list=search" in url:
            return _FakeResponse(wiki_search)
        if "en.wikipedia.org/w/api.php" in url and "prop=extracts" in url:
            return _FakeResponse(wiki_extract)
        if "api.duckduckgo.com" in url:
            return _FakeResponse(ddg_json)
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("apps_research.integrations.public_web_sources._pace_host", lambda _h: None)
    monkeypatch.setattr("apps_research.integrations.public_web_sources.urllib.request.urlopen", _fake_urlopen)

    docs = retrieve("Acme AI enterprise platform architecture", top_k=5)
    assert len(docs) == 2
    by_url = {d.url: d for d in docs}
    assert "https://news.example.com/acme-ai" in by_url
    assert by_url["https://news.example.com/acme-ai"].engines == ("google_news_rss",)
    assert "TechWire" in by_url["https://news.example.com/acme-ai"].snippet
    assert "https://en.wikipedia.org/wiki/Acme_AI" in by_url
    assert set(by_url["https://en.wikipedia.org/wiki/Acme_AI"].engines) == {"wikipedia", "ddg_instant"}


def test_direct_public_web_all_feeds_transport_error_raises_retryable(monkeypatch):
    monkeypatch.delenv("APPS_RESEARCH_SEARCH_PROVIDER", raising=False)
    monkeypatch.setenv("APPS_RESEARCH_PUBLIC_WEB_FEEDS", "google_news_rss,wikipedia")

    def _fail_urlopen(request, *, timeout):
        raise TimeoutError("network unreachable")

    monkeypatch.setattr("apps_research.integrations.public_web_sources._pace_host", lambda _h: None)
    monkeypatch.setattr("apps_research.integrations.public_web_sources.urllib.request.urlopen", _fail_urlopen)

    with pytest.raises(RetryableRetrievalTransportError, match="All direct public web feeds failed"):
        retrieve("Acme AI company overview", top_k=5)


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "http://localhost:8080/admin",
        "http://127.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "https://service.local/status",
    ],
)
def test_ssrf_guard_blocks_non_public_urls(bad_url):
    with pytest.raises(ValueError):
        pws.validate_public_http_url(bad_url, resolve_dns=False)


def test_query_shaping_extracts_entity_and_compacts_news_query():
    raw = "Cincinnati Children's Hospital company overview founding history core business"
    assert pws.extract_entity_phrase(raw) == "Cincinnati Children's Hospital"
    compact = pws.build_compact_news_query(raw)
    assert compact.startswith('"Cincinnati Children\'s Hospital"')
    assert " OR " in compact


# ---------------------------------------------------------------------------
# Explicit opt-in provider: searxng
# ---------------------------------------------------------------------------


def test_missing_base_url_raises(monkeypatch):
    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "searxng")
    monkeypatch.delenv("SEARXNG_BASE_URL", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SEARXNG_BASE_URL"):
        retrieve("Blend360 agentic AI")


def test_missing_searxng_ignores_tavily_key(monkeypatch):
    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "searxng")
    monkeypatch.delenv("SEARXNG_BASE_URL", raising=False)
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")

    with pytest.raises(RuntimeError) as exc_info:
        retrieve("Anthropic partnerships", top_k=3)

    message = str(exc_info.value)
    assert "SEARXNG_BASE_URL" in message
    assert "Tavily is not an apps_research fallback provider" in message


def test_retrieve_normalizes_searxng_results(monkeypatch):
    captured = {}

    def _fake_urlopen(request, *, timeout):
        parsed = urllib.parse.urlparse(request.full_url)
        captured["url"] = urllib.parse.urlunparse(parsed._replace(query=""))
        captured["params"] = dict(urllib.parse.parse_qsl(parsed.query))
        captured["timeout"] = timeout
        return _FakeResponse(
            {
                "results": [
                    {
                        "url": "https://example.com/a",
                        "title": "A",
                        "content": "alpha",
                        "score": 0.7,
                        "engines": ["bing", "mojeek", "bing"],
                    },
                    {
                        "url": "https://example.com/b",
                        "title": "B",
                        "content": "beta",
                    },
                    {"title": "missing url", "content": "ignored"},
                ]
            }
        )

    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "searxng")
    monkeypatch.setenv("SEARXNG_BASE_URL", "https://search.example/")
    monkeypatch.setenv("SEARXNG_TIMEOUT_SECONDS", "7")
    monkeypatch.setattr("apps_research.integrations.search_retrieval.urllib.request.urlopen", _fake_urlopen)

    docs = retrieve("Blend360 agentic AI", top_k=5)

    assert captured["url"] == "https://search.example/search"
    assert captured["params"] == {"q": "Blend360 agentic AI", "format": "json"}
    assert captured["timeout"] == 7.0
    assert docs == [
        RetrievedDoc(
            url="https://example.com/a",
            title="A",
            snippet="alpha",
            score=0.7,
            engines=("bing", "mojeek"),
        ),
        RetrievedDoc(url="https://example.com/b", title="B", snippet="beta", score=0.99),
    ]


def test_retrieve_passes_optional_categories_and_engines(monkeypatch):
    captured = {}

    def _fake_urlopen(request, *, timeout):
        captured["params"] = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(request.full_url).query))
        return _FakeResponse({"results": []})

    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "searxng")
    monkeypatch.setenv("SEARXNG_BASE_URL", "https://search.example")
    monkeypatch.setenv("SEARXNG_CATEGORIES", "general,news")
    monkeypatch.setenv("SEARXNG_ENGINES", "duckduckgo,brave")
    monkeypatch.setattr("apps_research.integrations.search_retrieval.urllib.request.urlopen", _fake_urlopen)

    assert retrieve("query", top_k=1) == []
    assert captured["params"]["categories"] == "general,news"
    assert captured["params"]["engines"] == "duckduckgo,brave"


def test_forbidden_response_explains_json_format(monkeypatch):
    def _fake_urlopen(request, *, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", hdrs=None, fp=io.BytesIO())

    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "searxng")
    monkeypatch.setenv("SEARXNG_BASE_URL", "https://search.example")
    monkeypatch.setattr("apps_research.integrations.search_retrieval.urllib.request.urlopen", _fake_urlopen)

    with pytest.raises(RuntimeError, match="JSON output"):
        retrieve("query")


def test_request_error_raises_runtime_error(monkeypatch):
    def _fake_urlopen(request, *, timeout):
        raise TimeoutError("slow")

    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "searxng")
    monkeypatch.setenv("SEARXNG_BASE_URL", "https://search.example")
    monkeypatch.setattr("apps_research.integrations.search_retrieval.urllib.request.urlopen", _fake_urlopen)

    with pytest.raises(RuntimeError, match="request failed"):
        retrieve("query")


def test_invalid_json_raises_runtime_error(monkeypatch):
    def _fake_urlopen(request, *, timeout):
        return _FakeResponse(json_error=True)

    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "searxng")
    monkeypatch.setenv("SEARXNG_BASE_URL", "https://search.example")
    monkeypatch.setattr("apps_research.integrations.search_retrieval.urllib.request.urlopen", _fake_urlopen)

    with pytest.raises(RuntimeError, match="not valid JSON"):
        retrieve("query")
