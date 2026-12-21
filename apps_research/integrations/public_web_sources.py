"""Keyless direct public web retrieval feeds for ``apps_research``.

Replaces mandatory local Docker/SearXNG infrastructure with direct, zero-API-key
retrieval across open, structured public web sources:
  * Google News RSS (fresh announcements, leadership, deployments, partnerships, regulation)
  * Wikipedia Search & Extracts API (authoritative company overview, history, scale)
  * Wikidata Entity Lookup + SSRF-safe Official Company Website fetch (primary-source grounding)
  * Official company newsroom articles (sitemap + same-host article pages, robots.txt honoured)
  * DuckDuckGo Instant Answer JSON API (entity abstract and official links)
  * SEC EDGAR Full-Text Search API (official 10-K/10-Q/8-K filings for public companies)
  * Hacker News Algolia Search API (technology, platform, engineering, and AI ecosystem signals)

All feeds obey strict fail-closed semantics: no synthetic or fabricated documents
are ever returned, private/loopback hosts are blocked on website fetches, and
per-host request pacing prevents burst rate-limiting under parallel V2 fan-out.
"""

from __future__ import annotations

import concurrent.futures
import html as html_lib
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Callable
from urllib.error import HTTPError, URLError

from bs4 import BeautifulSoup

_log = logging.getLogger("apps_research.public_web_sources")

_DEFAULT_USER_AGENT = "apps-research/2.0 (enterprise-research; +https://localhost/apps-research)"
_SEC_USER_AGENT = "apps-research/2.0 (contact: research-bot@agentic-workflow.local)"
_MAX_RESPONSE_BYTES = 1_500_000
_MAX_HTML_BYTES = 512_000
_MAX_SNIPPET_CHARS = 750
_ENTITY_CACHE_TTL_SECONDS = 300.0
_ENTITY_CACHE_MAX_ENTRIES = 128

DEFAULT_PUBLIC_WEB_FEEDS: tuple[str, ...] = (
    "google_news_rss",
    "wikipedia",
    "wikidata_official_site",
    "official_newsroom",
    "ddg_instant",
    "sec_edgar",
    "hn_algolia",
)

_HOST_MIN_INTERVAL_SECONDS: dict[str, float] = {
    "news.google.com": 0.65,
    "en.wikipedia.org": 0.15,
    "www.wikidata.org": 0.15,
    "api.duckduckgo.com": 0.25,
    "efts.sec.gov": 0.25,
    "hn.algolia.com": 0.15,
}

_HOST_PACE_GUARD = threading.Lock()
_HOST_LOCKS: dict[str, threading.Lock] = {}
_HOST_LAST_CALL: dict[str, float] = {}

_CACHE_LOCK = threading.Lock()
_ENTITY_CACHE: dict[tuple[str, str], tuple[float, Any]] = {}

# Trailing query-decomposer boilerplate keywords used to separate the company
# entity prefix from coverage-family intent terms.
_QUERY_INTENT_BOUNDARY_RE = re.compile(
    r"\b(?:"
    r"company\s+overview|founding|history|core\s+business|"
    r"official|technology|platform|architecture|deployments?|primary\s+sources|"
    r"enterprise|adoption|implementation|enablement|production|rollout|"
    r"regulatory|compliance|legal|filings?|litigation|risk|"
    r"news|2024|2025|2026|latest|announcements?|funding|valuation|acquisition|launch|"
    r"competitors?|alternatives?|market\s+positioning|"
    r"sales|commercial|motion|revenue|partners|executive\s+team|leadership|partner[\-\s]*led|co[\-\s]*sell|channel|partnerships?|alliances?|"
    r"executive\s+team|ceo|cto|leadership|board|"
    r"job\s+openings?|roles?|hiring|engineering|security|trust|product|strategy|gtm|applied\s+ai|"
    r"ai\s+technology|innovation|cloud\s+ecosystem|customer\s+deployment"
    r")\b",
    re.IGNORECASE,
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\-]*")

_SEC_TRIGGER_TERMS = frozenset(
    {
        "regulatory",
        "compliance",
        "legal",
        "filings",
        "filing",
        "litigation",
        "risk",
        "financial",
        "financials",
        "revenue",
        "funding",
        "valuation",
        "acquisition",
        "commercial",
        "sec",
        "10-k",
        "8-k",
        "overview",
        "growth",
        "metrics",
    }
)
_HN_TRIGGER_TERMS = frozenset(
    {
        "ai",
        "technology",
        "tech",
        "platform",
        "architecture",
        "engineering",
        "ml",
        "llm",
        "agent",
        "agentic",
        "cloud",
        "security",
        "product",
        "tools",
        "stack",
        "competitors",
        "innovation",
        "deployment",
    }
)


@dataclass(frozen=True)
class RawWebHit:
    """Normalized document record produced by a keyless public web feed."""

    url: str
    title: str
    snippet: str
    score: float
    engines: tuple[str, ...]


class PublicWebTransportError(RuntimeError):
    """Raised when a public web feed fails due to a transient network/rate-limit error."""


def clear_public_web_caches() -> None:
    """Clear in-process entity/feed caches (primarily for test isolation)."""
    with _CACHE_LOCK:
        _ENTITY_CACHE.clear()
    with _HOST_PACE_GUARD:
        _HOST_LAST_CALL.clear()


def _clean_text(raw: str, *, max_chars: int = _MAX_SNIPPET_CHARS) -> str:
    text = html_lib.unescape(str(raw or ""))
    text = _HTML_TAG_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    if len(text) > max_chars:
        window = text[:max_chars]
        # Prefer trimming at a complete sentence boundary so downstream synthesis
        # never has to guess what a mid-phrase truncated fragment meant.
        last_sent = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
        if last_sent >= max_chars // 2:
            text = window[: last_sent + 1].strip()
        else:
            last_space = window.rfind(" ")
            text = (window[:last_space] if last_space > 0 else window).rstrip(" ,;:/-")
    return text


def _pace_host(host: str) -> None:
    interval = _HOST_MIN_INTERVAL_SECONDS.get(host.lower(), 0.0)
    if interval <= 0.0:
        return
    with _HOST_PACE_GUARD:
        lock = _HOST_LOCKS.setdefault(host.lower(), threading.Lock())
    with lock:
        now = time.monotonic()
        last = _HOST_LAST_CALL.get(host.lower(), 0.0)
        wait_s = interval - (now - last)
        if wait_s > 0.0:
            time.sleep(wait_s)
        _HOST_LAST_CALL[host.lower()] = time.monotonic()


def _cache_get(namespace: str, key: str) -> tuple[bool, Any]:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _ENTITY_CACHE.get((namespace, key))
        if entry is None:
            return False, None
        expires_at, value = entry
        if now >= expires_at:
            _ENTITY_CACHE.pop((namespace, key), None)
            return False, None
        return True, value


def _cache_set(namespace: str, key: str, value: Any) -> None:
    now = time.monotonic()
    with _CACHE_LOCK:
        if len(_ENTITY_CACHE) >= _ENTITY_CACHE_MAX_ENTRIES:
            oldest = min(_ENTITY_CACHE.items(), key=lambda item: item[1][0])[0]
            _ENTITY_CACHE.pop(oldest, None)
        _ENTITY_CACHE[(namespace, key)] = (now + _ENTITY_CACHE_TTL_SECONDS, value)


def _is_non_public_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_public_http_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that ``url`` targets a public HTTP(S) host (fail-closed SSRF guard)."""
    cleaned = str(url or "").strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL missing hostname")
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal")):
        raise ValueError(f"Blocked non-public host: {host!r}")
    if _is_non_public_ip(host):
        raise ValueError(f"Blocked non-public IP literal: {host!r}")
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
        except OSError as exc:
            raise PublicWebTransportError(f"DNS lookup failed for {host}: {exc}") from exc
        for info in infos:
            sockaddr = info[4]
            if sockaddr and _is_non_public_ip(str(sockaddr[0])):
                raise ValueError(f"Blocked host resolving to non-public IP: {host!r}")
    return cleaned


def _http_get_bytes(
    url: str,
    *,
    timeout: float,
    headers: dict[str, str] | None = None,
    max_bytes: int = _MAX_RESPONSE_BYTES,
    retry_on_429: bool = False,
) -> bytes:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    req_headers = {"User-Agent": _DEFAULT_USER_AGENT}
    if headers:
        req_headers.update(headers)
    attempts = 2 if retry_on_429 else 1
    for attempt in range(attempts):
        _pace_host(host)
        request = urllib.request.Request(url, headers=req_headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read(max_bytes)
        except HTTPError as exc:
            if exc.code in {429, 503} and attempt + 1 < attempts:
                time.sleep(1.2)
                continue
            if exc.code in {429, 500, 502, 503, 504}:
                raise PublicWebTransportError(
                    f"Public feed {host} returned HTTP {exc.code}"
                ) from exc
            raise RuntimeError(f"Public feed {host} returned HTTP {exc.code}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise PublicWebTransportError(f"Public feed {host} request failed: {exc}") from exc
    raise PublicWebTransportError(f"Public feed {host} exhausted retries")


def extract_entity_phrase(sub_query: str) -> str:
    """Extract the leading organization/topic phrase from a decomposed query."""
    cleaned = _WS_RE.sub(" ", str(sub_query or "").strip().strip('"'))
    if not cleaned:
        return ""
    match = _QUERY_INTENT_BOUNDARY_RE.search(cleaned)
    if match and match.start() >= 2:
        prefix = cleaned[: match.start()].strip(" -:,;|/\"'")
        if len(prefix) >= 2:
            return prefix
    words = cleaned.split()
    return " ".join(words[: min(4, len(words))])


def build_compact_news_query(sub_query: str) -> str:
    """Shape verbose coverage-family queries for high-recall Google News RSS search."""
    cleaned = _WS_RE.sub(" ", str(sub_query or "").strip())
    entity = extract_entity_phrase(cleaned)
    if not entity:
        return cleaned
    remainder = cleaned[len(entity) :].strip() if cleaned.lower().startswith(entity.lower()) else ""
    entity_quoted = f'"{entity}"' if " " in entity and not entity.startswith('"') else entity
    if not remainder:
        return entity_quoted
    stop = {"the", "and", "for", "with", "from", "official", "primary", "sources"}
    raw_terms = [
        tok
        for tok in _WORD_TOKEN_RE.findall(remainder)
        if len(tok) >= 2 and tok.lower() not in stop
    ]
    terms = list(dict.fromkeys(raw_terms))[:5]
    if not terms:
        return entity_quoted
    if len(terms) == 1:
        return f"{entity_quoted} {terms[0]}"
    return f"{entity_quoted} (" + " OR ".join(terms) + ")"


def fetch_google_news_rss(
    sub_query: str,
    *,
    top_k: int = 8,
    timeout: float = 15.0,
) -> list[RawWebHit]:
    """Retrieve grounded news articles from Google News RSS."""
    news_q = build_compact_news_query(sub_query)
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": news_q, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    )
    raw = _http_get_bytes(
        url,
        timeout=timeout,
        headers={"Accept": "application/rss+xml, application/xml, text/xml"},
        retry_on_429=True,
    )
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise RuntimeError(f"Google News RSS XML parse failed: {exc}") from exc

    hits: list[RawWebHit] = []
    for index, item in enumerate(root.findall(".//item")):
        title = _clean_text(item.findtext("title") or "", max_chars=220)
        link = (item.findtext("link") or "").strip()
        if not link or not title:
            continue
        pub_date = _clean_text(item.findtext("pubDate") or "", max_chars=60)
        source_el = item.find("source")
        publisher = _clean_text(source_el.text if source_el is not None and source_el.text else "", max_chars=80)
        desc = _clean_text(item.findtext("description") or "", max_chars=500)
        parts: list[str] = []
        if publisher:
            parts.append(f"Source: {publisher}.")
        if pub_date:
            parts.append(f"(Article published {pub_date}.)")
        if desc and desc.lower() != title.lower():
            parts.append(desc)
        else:
            parts.append(title)
        snippet = _clean_text(" ".join(parts))
        hits.append(
            RawWebHit(
                url=link,
                title=title,
                snippet=snippet,
                score=round(max(0.55, 0.94 - index * 0.03), 4),
                engines=("google_news_rss",),
            )
        )
        if len(hits) >= top_k:
            break
    return hits


def fetch_wikipedia_docs(
    sub_query: str,
    *,
    top_k: int = 3,
    timeout: float = 15.0,
) -> list[RawWebHit]:
    """Retrieve authoritative encyclopedic summaries from the Wikipedia API."""
    entity = extract_entity_phrase(sub_query) or sub_query.strip()
    cache_key = entity.casefold()
    cached_ok, cached_val = _cache_get("wikipedia", cache_key)
    if cached_ok:
        return list(cached_val)[:top_k]

    search_url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {
            "action": "query",
            "list": "search",
            "srsearch": entity,
            "format": "json",
            "srlimit": max(1, min(top_k, 5)),
        }
    )
    raw = _http_get_bytes(search_url, timeout=timeout, headers={"Accept": "application/json"})
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Wikipedia search JSON decode failed: {exc}") from exc

    search_rows = payload.get("query", {}).get("search", []) if isinstance(payload, dict) else []
    titles = [str(row.get("title") or "").strip() for row in search_rows if isinstance(row, dict)]
    titles = [t for t in titles if t][:top_k]
    if not titles:
        _cache_set("wikipedia", cache_key, [])
        return []

    extract_url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {
            "action": "query",
            "prop": "extracts|info",
            "inprop": "url",
            "exintro": "1",
            "explaintext": "1",
            "exchars": "700",
            "titles": "|".join(titles),
            "format": "json",
        }
    )
    ext_raw = _http_get_bytes(extract_url, timeout=timeout, headers={"Accept": "application/json"})
    try:
        ext_payload = json.loads(ext_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Wikipedia extract JSON decode failed: {exc}") from exc

    pages = ext_payload.get("query", {}).get("pages", {}) if isinstance(ext_payload, dict) else {}
    by_title: dict[str, dict[str, Any]] = {}
    if isinstance(pages, dict):
        for page in pages.values():
            if isinstance(page, dict) and page.get("title"):
                by_title[str(page["title"])] = page

    hits: list[RawWebHit] = []
    for index, title in enumerate(titles):
        page = by_title.get(title) or {}
        page_url = str(page.get("fullurl") or "").strip()
        if not page_url:
            slug = urllib.parse.quote(title.replace(" ", "_"))
            page_url = f"https://en.wikipedia.org/wiki/{slug}"
        extract = _clean_text(str(page.get("extract") or ""))
        if not extract:
            fallback_row = next((r for r in search_rows if r.get("title") == title), {})
            extract = _clean_text(str(fallback_row.get("snippet") or ""))
        if not extract:
            continue
        hits.append(
            RawWebHit(
                url=page_url,
                title=f"{title} - Wikipedia",
                snippet=extract,
                score=round(max(0.60, 0.90 - index * 0.06), 4),
                engines=("wikipedia",),
            )
        )
    _cache_set("wikipedia", cache_key, hits)
    return hits[:top_k]


def _extract_html_summary(raw_html: bytes, *, fallback_title: str) -> tuple[str, str]:
    soup = BeautifulSoup(raw_html.decode("utf-8", errors="ignore"), "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()
    title = _clean_text(soup.title.get_text(" ", strip=True) if soup.title else fallback_title, max_chars=200)
    parts: list[str] = []
    meta_desc = soup.find("meta", attrs={"name": re.compile(r"^description$", re.IGNORECASE)})
    if meta_desc and meta_desc.get("content"):
        parts.append(_clean_text(str(meta_desc.get("content")), max_chars=280))
    for el in soup.select("main p, article p, h1, h2, p"):
        txt = _clean_text(el.get_text(" ", strip=True), max_chars=260)
        low = txt.lower()
        if any(skip in low for skip in ("cookie", "sign in", "log in", "visit our", "skip to main", "privacy policy")):
            continue
        if len(txt) >= 50 and txt not in parts:
            parts.append(txt)
        if sum(len(p) for p in parts) >= _MAX_SNIPPET_CHARS:
            break
    snippet = _clean_text(" ".join(parts))
    return title or fallback_title, snippet


def fetch_wikidata_official_site(
    sub_query: str,
    *,
    timeout: float = 15.0,
) -> list[RawWebHit]:
    """Resolve the entity's official website via Wikidata P856 and fetch clean summary text."""
    entity = extract_entity_phrase(sub_query) or sub_query.strip()
    cache_key = entity.casefold()
    cached_ok, cached_val = _cache_get("wikidata_official_site", cache_key)
    if cached_ok:
        return list(cached_val)

    search_url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
        {
            "action": "wbsearchentities",
            "search": entity,
            "language": "en",
            "format": "json",
            "limit": "3",
        }
    )
    raw = _http_get_bytes(search_url, timeout=timeout, headers={"Accept": "application/json"})
    try:
        search_data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Wikidata search JSON decode failed: {exc}") from exc

    candidates = search_data.get("search", []) if isinstance(search_data, dict) else []
    if not candidates or not isinstance(candidates[0], dict):
        _cache_set("wikidata_official_site", cache_key, [])
        return []

    first = candidates[0]
    qid = str(first.get("id") or "").strip()
    label = str(first.get("label") or entity).strip()
    description = _clean_text(str(first.get("description") or ""), max_chars=240)
    if not qid:
        _cache_set("wikidata_official_site", cache_key, [])
        return []

    entity_url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
        {
            "action": "wbgetentities",
            "ids": qid,
            "props": "claims|descriptions|labels",
            "languages": "en",
            "format": "json",
        }
    )
    ent_raw = _http_get_bytes(entity_url, timeout=timeout, headers={"Accept": "application/json"})
    try:
        ent_data = json.loads(ent_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Wikidata entity JSON decode failed: {exc}") from exc

    entity_obj = (ent_data.get("entities") or {}).get(qid, {}) if isinstance(ent_data, dict) else {}
    p856_claims = (entity_obj.get("claims") or {}).get("P856", [])
    official_urls: list[str] = []
    for claim in p856_claims:
        val = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(val, str) and val.strip():
            official_urls.append(val.strip())
    official_urls.sort(key=lambda u: (0 if u.startswith("https://") else 1, len(u)))

    hits: list[RawWebHit] = []
    for candidate_url in official_urls[:1]:
        try:
            safe_url = validate_public_http_url(candidate_url, resolve_dns=True)
            page_bytes = _http_get_bytes(
                safe_url,
                timeout=min(timeout, 10.0),
                headers={"Accept": "text/html,application/xhtml+xml"},
                max_bytes=_MAX_HTML_BYTES,
            )
            title, snippet = _extract_html_summary(page_bytes, fallback_title=f"{label} Official Website")
            if description and description.lower() not in snippet.lower():
                snippet = _clean_text(f"{label} ({description}). {snippet}")
            elif label.lower() not in snippet.lower():
                snippet = _clean_text(f"{label}: {snippet}")
            if snippet:
                hits.append(
                    RawWebHit(
                        url=safe_url,
                        title=title,
                        snippet=snippet,
                        score=0.96,
                        engines=("wikidata_official_site",),
                    )
                )
        except (ValueError, RuntimeError, PublicWebTransportError) as exc:
            _log.debug("[wikidata_official_site] Skipping official URL %r: %s", candidate_url, exc)
            if description and candidate_url.startswith(("http://", "https://")):
                hits.append(
                    RawWebHit(
                        url=candidate_url,
                        title=f"{label} Official Website",
                        snippet=_clean_text(f"{label}: {description} (official domain listed on Wikidata {qid})."),
                        score=0.82,
                        engines=("wikidata",),
                    )
                )

    _cache_set("wikidata_official_site", cache_key, hits)
    return hits


_NEWSROOM_SEGMENTS = ("/news/", "/newsroom/", "/press/", "/blog/")
_MAX_ROBOTS_BYTES = 200_000
_MAX_SITEMAP_BYTES = 3_000_000
_MAX_ARTICLE_BYTES = 2_000_000
_MAX_ARTICLE_CHARS = 3000
_MAX_ARTICLES = 4
_SLUG_SYNONYMS: dict[str, tuple[str, ...]] = {
    "partner": ("partner", "alliance", "network"),
    "ecosystem": ("partner", "alliance", "marketplace"),
    "leader": ("appoint", "joins", "naming", "chief", "managing"),
    "executive": ("appoint", "joins", "naming", "chief", "managing"),
    "enterprise": ("enterprise",),
    "adoption": ("enterprise", "customers", "partner"),
    "commercial": ("enterprise", "services", "marketplace"),
    "strateg": ("enterprise", "expan", "partner"),
    "news": ("announc", "launch", "partner", "appoint"),
}
_PUBLISHED_DATE_RE = re.compile(
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2}, \d{4}\b"
)
_TITLED_PERSON_RE = re.compile(r"\b(?:Head of|Chief|Vice President|Managing Director|President of|Global Lead)\b")


def _same_site(url: str, site: str) -> bool:
    def host(value: str) -> str:
        return (urllib.parse.urlparse(value).hostname or "").lower().removeprefix("www.")

    return bool(host(url)) and host(url) == host(site)


def _fetch_site_text(url: str, *, timeout: float, max_bytes: int) -> str:
    safe_url = validate_public_http_url(url, resolve_dns=True)
    raw = _http_get_bytes(safe_url, timeout=timeout, max_bytes=max_bytes)
    return raw.decode("utf-8", errors="ignore")


def _newsroom_index(site: str, *, timeout: float) -> list[tuple[str, str]]:
    """(url, lastmod) of newsroom articles in the site's sitemap that robots.txt allows."""
    root = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(site))
    cached_ok, cached_val = _cache_get("newsroom_index", root)
    if cached_ok:
        return list(cached_val)
    robots = urllib.robotparser.RobotFileParser()
    try:
        robots_text = _fetch_site_text(f"{root}/robots.txt", timeout=timeout, max_bytes=_MAX_ROBOTS_BYTES)
    except (ValueError, RuntimeError, PublicWebTransportError) as exc:
        _log.debug("[official_newsroom] no robots.txt, skipping %s: %s", root, exc)
        return []
    robots.parse(robots_text.splitlines())
    pending = [u for u in (robots.site_maps() or []) if _same_site(u, site)] or [f"{root}/sitemap.xml"]
    entries: list[tuple[str, str]] = []
    fetched = 0
    while pending and fetched < 4:
        sitemap_url = pending.pop(0)
        fetched += 1
        xml_text = _fetch_site_text(sitemap_url, timeout=timeout, max_bytes=_MAX_SITEMAP_BYTES)
        for block in re.findall(r"<(?:url|sitemap)>(.*?)</(?:url|sitemap)>", xml_text, re.DOTALL):
            loc = re.search(r"<loc>\s*(.*?)\s*</loc>", block, re.DOTALL)
            if not loc:
                continue
            url = html_lib.unescape(loc.group(1))
            if not _same_site(url, site):
                continue
            if url.endswith(".xml"):
                if re.search(r"news|press|blog|post", url, re.IGNORECASE):
                    pending.append(url)
                continue
            if any(seg in url for seg in _NEWSROOM_SEGMENTS) and robots.can_fetch(_DEFAULT_USER_AGENT, url):
                modified = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", block, re.DOTALL)
                entries.append((url, modified.group(1) if modified else ""))
    _cache_set("newsroom_index", root, entries)
    return entries


def _rank_newsroom_urls(sub_query: str, entries: list[tuple[str, str]]) -> list[str]:
    query = sub_query.lower()
    wanted = {stem for key, stems in _SLUG_SYNONYMS.items() if key in query for stem in stems}
    scored: list[tuple[int, str, str]] = []
    for url, modified in entries:
        slug = url.rstrip("/").rsplit("/", 1)[-1].lower()
        score = sum(1 for stem in wanted if stem in slug)
        if score:
            scored.append((score, modified, url))
    scored.sort(reverse=True)
    return [url for _, _, url in scored[:_MAX_ARTICLES]]


def _extract_article(raw_html: str) -> tuple[str, str, str]:
    """(headline, published date, body) with whole paragraphs only, named-leader paragraphs kept."""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "nav", "footer"]):
        tag.decompose()
    heading = soup.find("h1")
    headline = _clean_text(heading.get_text(" ", strip=True) if heading else "", max_chars=200)
    body = soup.find("article") or soup.find("main") or soup
    meta = soup.find("meta", attrs={"property": "article:published_time"})
    published = str(meta.get("content") or "")[:10] if meta else ""
    if not published:
        match = _PUBLISHED_DATE_RE.search(body.get_text(" ", strip=True))
        published = match.group(0) if match else ""
    for card in body.find_all("a"):
        # Link cards to other stories are not part of this article.
        if len(card.get_text(" ", strip=True)) >= 40 and card.find(["p", "h2", "h3", "h4", "div", "span"]):
            card.decompose()
    kept: list[str] = []
    used = 0
    leaders = 0
    for element in body.find_all(["p", "li"]):
        text = _WS_RE.sub(" ", element.get_text(" ", strip=True)).strip()
        if len(text) < 60 or text in kept:
            continue
        linked = sum(len(a.get_text(" ", strip=True)) for a in element.find_all("a"))
        if linked > len(text) * 0.6:
            continue
        names_leader = bool(_TITLED_PERSON_RE.search(text))
        if used + len(text) <= _MAX_ARTICLE_CHARS:
            kept.append(text)
            used += len(text)
        elif names_leader and leaders < 2:
            kept.append(text)
            leaders += 1
    return headline, published, " ".join(kept)


def fetch_official_newsroom(
    sub_query: str,
    *,
    timeout: float = 15.0,
) -> list[RawWebHit]:
    """Full text of the entity's own newsroom articles that match the query topic."""
    sites = fetch_wikidata_official_site(sub_query, timeout=timeout)
    if not sites:
        return []
    site = validate_public_http_url(sites[0].url, resolve_dns=True)
    hits: list[RawWebHit] = []
    for url in _rank_newsroom_urls(sub_query, _newsroom_index(site, timeout=timeout)):
        cached_ok, cached_val = _cache_get("newsroom_article", url)
        if cached_ok:
            article = cached_val[0]
        else:
            try:
                article = _extract_article(
                    _fetch_site_text(url, timeout=timeout, max_bytes=_MAX_ARTICLE_BYTES)
                )
            except (ValueError, RuntimeError, PublicWebTransportError) as exc:
                _log.debug("[official_newsroom] Skipping article %r: %s", url, exc)
                continue
            _cache_set("newsroom_article", url, [article])
        headline, published, body = article
        if not headline or not body:
            continue
        host = (urllib.parse.urlparse(url).hostname or "").removeprefix("www.")
        dated = f", {published}" if published else ""
        hits.append(
            RawWebHit(
                url=url,
                title=f"{headline} ({host}{dated})",
                snippet=body,
                score=round(0.97 - len(hits) * 0.01, 4),
                engines=("official_newsroom",),
            )
        )
    return hits


def fetch_ddg_instant(
    sub_query: str,
    *,
    top_k: int = 3,
    timeout: float = 15.0,
) -> list[RawWebHit]:
    """Retrieve structured entity abstract and official references from DuckDuckGo Instant API."""
    entity = extract_entity_phrase(sub_query) or sub_query.strip()
    cache_key = entity.casefold()
    cached_ok, cached_val = _cache_get("ddg_instant", cache_key)
    if cached_ok:
        return list(cached_val)[:top_k]

    url = "https://api.duckduckgo.com/?" + urllib.parse.urlencode(
        {"q": entity, "format": "json", "no_html": "1", "skip_disambig": "1"}
    )
    raw = _http_get_bytes(url, timeout=timeout, headers={"Accept": "application/json"})
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"DuckDuckGo Instant JSON decode failed: {exc}") from exc

    hits: list[RawWebHit] = []
    if isinstance(payload, dict):
        abstract = _clean_text(str(payload.get("AbstractText") or payload.get("Abstract") or ""))
        abstract_url = str(payload.get("AbstractURL") or "").strip()
        heading = _clean_text(str(payload.get("Heading") or entity), max_chars=200)
        if abstract and abstract_url:
            hits.append(
                RawWebHit(
                    url=abstract_url,
                    title=heading,
                    snippet=abstract,
                    score=0.88,
                    engines=("ddg_instant",),
                )
            )
        for index, result in enumerate(payload.get("Results") or []):
            if not isinstance(result, dict):
                continue
            r_url = str(result.get("FirstURL") or "").strip()
            r_text = _clean_text(str(result.get("Text") or ""))
            if r_url and r_text:
                hits.append(
                    RawWebHit(
                        url=r_url,
                        title=f"{heading}: {r_text[:100]}",
                        snippet=r_text,
                        score=round(max(0.65, 0.85 - index * 0.05), 4),
                        engines=("ddg_instant",),
                    )
                )
            if len(hits) >= top_k:
                break
    _cache_set("ddg_instant", cache_key, hits)
    return hits[:top_k]


def fetch_sec_edgar(
    sub_query: str,
    *,
    top_k: int = 4,
    timeout: float = 15.0,
) -> list[RawWebHit]:
    """Retrieve official SEC EDGAR 10-K/10-Q/8-K filings matching the company/query."""
    entity = extract_entity_phrase(sub_query) or sub_query.strip()
    query_str = f'"{entity}"' if " " in entity else entity
    url = "https://efts.sec.gov/LATEST/search-index?" + urllib.parse.urlencode(
        {"q": query_str, "forms": "10-K,10-Q,8-K"}
    )
    raw = _http_get_bytes(
        url,
        timeout=timeout,
        headers={"User-Agent": _SEC_USER_AGENT, "Accept": "application/json"},
    )
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"SEC EDGAR JSON decode failed: {exc}") from exc

    raw_hits = (payload.get("hits") or {}).get("hits", []) if isinstance(payload, dict) else []
    hits: list[RawWebHit] = []
    for index, entry in enumerate(raw_hits):
        if not isinstance(entry, dict):
            continue
        src = entry.get("_source") or {}
        if not isinstance(src, dict):
            continue
        ciks = src.get("ciks") or []
        adsh = str(src.get("adsh") or "").strip()
        form = str(src.get("form") or src.get("root_form") or "SEC Filing").strip()
        file_date = str(src.get("file_date") or "").strip()
        display_names = src.get("display_names") or []
        company_label = _clean_text(str(display_names[0] if display_names else entity), max_chars=140)
        if not ciks or not adsh:
            continue
        cik_num = str(ciks[0]).lstrip("0") or str(ciks[0])
        adsh_nodash = adsh.replace("-", "")
        filing_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{adsh_nodash}/{adsh}-index.htm"
        file_desc = _clean_text(str(src.get("file_description") or form), max_chars=240)
        snippet = _clean_text(
            f"SEC {form} filing by {company_label} (filed {file_date or 'N/A'}): {file_desc}."
        )
        hits.append(
            RawWebHit(
                url=filing_url,
                title=f"{company_label} - SEC Form {form} ({file_date})",
                snippet=snippet,
                score=round(max(0.65, 0.89 - index * 0.04), 4),
                engines=("sec_edgar",),
            )
        )
        if len(hits) >= top_k:
            break
    return hits


def fetch_hn_algolia(
    sub_query: str,
    *,
    top_k: int = 4,
    timeout: float = 15.0,
) -> list[RawWebHit]:
    """Retrieve technology/engineering ecosystem discussions from Hacker News Algolia API."""
    entity = extract_entity_phrase(sub_query) or sub_query.strip()
    tokens = [t for t in _WORD_TOKEN_RE.findall(sub_query) if t.lower() in _HN_TRIGGER_TERMS][:2]
    hn_q = " ".join([entity, *tokens]).strip()
    url = "https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode(
        {"query": hn_q, "tags": "story", "hitsPerPage": str(max(1, min(top_k, 8)))}
    )
    raw = _http_get_bytes(url, timeout=timeout, headers={"Accept": "application/json"})
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"HN Algolia JSON decode failed: {exc}") from exc

    hits: list[RawWebHit] = []
    for index, row in enumerate(payload.get("hits", []) if isinstance(payload, dict) else []):
        if not isinstance(row, dict):
            continue
        title = _clean_text(str(row.get("title") or ""), max_chars=200)
        obj_id = str(row.get("objectID") or "").strip()
        link = str(row.get("url") or "").strip() or (
            f"https://news.ycombinator.com/item?id={obj_id}" if obj_id else ""
        )
        if not title or not link:
            continue
        created = str(row.get("created_at") or "")[:10]
        points = row.get("points") or 0
        story_text = _clean_text(str(row.get("story_text") or ""), max_chars=420)
        snippet = _clean_text(
            f"{title}. Published {created or 'N/A'} (HN points: {points}). {story_text}".strip()
        )
        hits.append(
            RawWebHit(
                url=link,
                title=title,
                snippet=snippet,
                score=round(max(0.50, 0.78 - index * 0.04), 4),
                engines=("hn_algolia",),
            )
        )
        if len(hits) >= top_k:
            break
    return hits


def select_feeds_for_query(
    sub_query: str,
    *,
    enabled_feeds: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    """Choose active public feeds suited to ``sub_query`` without unnecessary fan-out."""
    allowed = tuple(enabled_feeds) if enabled_feeds is not None else DEFAULT_PUBLIC_WEB_FEEDS
    lower_tokens = {tok.lower() for tok in _WORD_TOKEN_RE.findall(sub_query)}
    selected: list[str] = []
    for feed in allowed:
        if feed in {
            "google_news_rss",
            "wikipedia",
            "wikidata_official_site",
            "official_newsroom",
            "ddg_instant",
        }:
            selected.append(feed)
        elif feed == "sec_edgar" and (lower_tokens & _SEC_TRIGGER_TERMS):
            selected.append(feed)
        elif feed == "hn_algolia" and (lower_tokens & _HN_TRIGGER_TERMS):
            selected.append(feed)
    return tuple(selected)


def retrieve_direct_public_web(
    sub_query: str,
    *,
    top_k: int = 10,
    timeout: float = 15.0,
    enabled_feeds: tuple[str, ...] | None = None,
) -> list[RawWebHit]:
    """Fan out across keyless public web feeds, deduplicate by URL, and fail closed if all feeds error."""
    selected = select_feeds_for_query(sub_query, enabled_feeds=enabled_feeds)
    if not selected:
        raise RuntimeError("No public web retrieval feeds are enabled")

    dispatchers: dict[str, Callable[[], list[RawWebHit]]] = {
        "google_news_rss": lambda: fetch_google_news_rss(sub_query, top_k=max(6, top_k), timeout=timeout),
        "wikipedia": lambda: fetch_wikipedia_docs(sub_query, top_k=3, timeout=timeout),
        "wikidata_official_site": lambda: fetch_wikidata_official_site(sub_query, timeout=timeout),
        "official_newsroom": lambda: fetch_official_newsroom(sub_query, timeout=timeout),
        "ddg_instant": lambda: fetch_ddg_instant(sub_query, top_k=2, timeout=timeout),
        "sec_edgar": lambda: fetch_sec_edgar(sub_query, top_k=3, timeout=timeout),
        "hn_algolia": lambda: fetch_hn_algolia(sub_query, top_k=3, timeout=timeout),
    }

    collected: list[RawWebHit] = []
    errors: list[tuple[str, BaseException]] = []
    succeeded = 0

    def _run_feed(feed_name: str) -> tuple[str, list[RawWebHit] | None, BaseException | None]:
        fn = dispatchers.get(feed_name)
        if fn is None:
            return feed_name, None, ValueError(f"Unknown public web feed: {feed_name!r}")
        try:
            return feed_name, fn(), None
        except (PublicWebTransportError, RuntimeError, ValueError) as exc:
            return feed_name, None, exc

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
        for feed_name, hits, exc in pool.map(_run_feed, selected):
            if exc is not None:
                errors.append((feed_name, exc))
                _log.debug("[direct_public_web] feed=%s failed: %s", feed_name, exc)
            else:
                succeeded += 1
                if hits:
                    collected.extend(hits)

    if succeeded == 0 and errors:
        detail = "; ".join(f"{name}: {exc}" for name, exc in errors[:4])
        if any(isinstance(exc, PublicWebTransportError) for _, exc in errors):
            raise PublicWebTransportError(f"All direct public web feeds failed: {detail}")
        raise RuntimeError(f"All direct public web feeds failed: {detail}")

    # Deduplicate by normalized URL, preserving highest score and merging provenance engines.
    by_url: dict[str, RawWebHit] = {}
    for hit in sorted(collected, key=lambda h: h.score, reverse=True):
        key = hit.url.strip().rstrip("/").casefold()
        if not key:
            continue
        existing = by_url.get(key)
        if existing is None:
            by_url[key] = hit
        else:
            merged_engines = tuple(dict.fromkeys((*existing.engines, *hit.engines)))
            better_snippet = existing.snippet if len(existing.snippet) >= len(hit.snippet) else hit.snippet
            by_url[key] = RawWebHit(
                url=existing.url,
                title=existing.title,
                snippet=better_snippet,
                score=max(existing.score, hit.score),
                engines=merged_engines,
            )

    deduped = sorted(by_url.values(), key=lambda h: h.score, reverse=True)
    return deduped[:top_k]


__all__ = [
    "DEFAULT_PUBLIC_WEB_FEEDS",
    "PublicWebTransportError",
    "RawWebHit",
    "build_compact_news_query",
    "clear_public_web_caches",
    "extract_entity_phrase",
    "fetch_ddg_instant",
    "fetch_google_news_rss",
    "fetch_hn_algolia",
    "fetch_official_newsroom",
    "fetch_sec_edgar",
    "fetch_wikidata_official_site",
    "fetch_wikipedia_docs",
    "retrieve_direct_public_web",
    "select_feeds_for_query",
    "validate_public_http_url",
]
