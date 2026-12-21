"""Brief-grounded provenance scoping for research source envelopes.

Retrieval admits documents by lexical company-name match, so same-name
organizations (homonyms) enter the findings alongside the target entity. The
targeting-brief synthesis disambiguates the entity in prose, but the source
envelope handed to C0 lineage and the Judge v3 provenance check previously
carried every retrieved source, including off-entity ones.

This module scopes that envelope to evidence records whose distinctive content
is reflected in the synthesized brief. The decision is derived only from runtime
inputs (retrieved findings, the sealed brief text, the JD text, and the company
name); it carries no company, domain, or URL constants.

Distinctive terms are record tokens that are not stopwords, not company-name
tokens, not JD vocabulary (the brief echoes the JD regardless of entity), not
pure numbers, and not the record's own publisher name. Brief sentences that
describe excluded homonyms are negative evidence and are not used for grounding.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from apps_research.engines.company_brief.operator_briefing import OPERATOR_BRIEFING_CLAIM_PREFIX

MIN_GROUNDING_OVERLAP = 2
MIN_GROUNDING_RATIO = 0.4
STRONG_GROUNDING_OVERLAP = 6
# Consecutive content words a record must share with the brief (outside the JD) to count as grounding.
SHARED_PHRASE_WORDS = 3
# How much of a record the judge is shown when the brief prints nothing past this point of it.
_EVIDENCE_EXCERPT_CHARS = 320

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:['’][a-z]+)?")
# The link closes the line, so its own parentheses ("/wiki/Name_(company)") belong to it.
_RECORD_LINE_RE = re.compile(r"^-\s+(?P<body>.*?)(?:\s+\((?P<url>https?://\S+)\))?\s*$")
_BARE_URL_RE = re.compile(r"^https?://\S+$")
_PUBLISHER_RE = re.compile(r"\bSource:\s*(?P<name>[^.]{1,120})\.")
_FEED_BOILERPLATE_RE = re.compile(
    r"\bSource:\s*[^.]{1,120}\.\s*\(Article published[^)]*\)\.?",
    re.IGNORECASE,
)
_EXCLUSION_SENTENCE_RE = re.compile(
    r"\b(?:homonyms?|unrelated|ignor(?:e|es|ed|ing)|disambiguat\w*|"
    r"not\s+to\s+be\s+confused|same[-\s]name|sharing\s+the\s+\S+\s+name)\b",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_STOPWORDS = frozenset(
    """
    a about above after again against all also an and any are as at be been before
    being below between both but by can could did do does doing done down during each
    either few for from further had has have having he her here hers him his how if in
    into is it its itself just may might more most must neither new nor not now of off
    on once one only or other our ours out over own per said same says shall she should
    so some such than that the their theirs them then there these they this those
    through to too two under until up upon very via was we were what when where which
    while who whom why will with would yet you your yours
    """.split()
)


@dataclass(frozen=True)
class EvidenceRecord:
    """One retrieved evidence item parsed from a findings blob."""

    family: str
    text: str
    url: str = ""


@dataclass
class SourceScope:
    """Outcome of scoping evidence records to the synthesized brief."""

    mode: str
    kept: list[EvidenceRecord] = field(default_factory=list)
    excluded: list[EvidenceRecord] = field(default_factory=list)

    @property
    def kept_urls(self) -> list[str]:
        return _unique(record.url for record in self.kept)

    @property
    def excluded_urls(self) -> list[str]:
        kept = set(self.kept_urls)
        return [url for url in _unique(r.url for r in self.excluded) if url not in kept]

    def summary(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "kept_record_count": len(self.kept),
            "excluded_record_count": len(self.excluded),
            "excluded_source_urls": self.excluded_urls,
        }


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


def plain_dashes(text: str) -> str:
    """``text`` with typographic dashes as plain hyphens and runs of spaces collapsed; no word changes."""
    spaced = re.sub(r"\s*\u2014\s*|\s+--\s+", " - ", str(text or "")).replace("\u2013", "-")
    return re.sub(r"\s+", " ", spaced).strip()


def _shown_in(record: EvidenceRecord, shown_facts: Sequence[Mapping[str, Any]]) -> list[str]:
    """The texts of ``shown_facts`` that were taken word for word from this record."""
    texts = [str(fact.get("text") or "") for fact in shown_facts if fact.get("url") == record.url]
    source = plain_dashes(record.text) if texts else ""
    return [text for text in texts if text and text in source]


def _stem(token: str) -> str:
    token = token.replace("’", "'")
    if token.endswith("'s"):
        token = token[:-2]
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _content_sequence(text: str) -> list[str]:
    out: list[str] = []
    for raw in _TOKEN_RE.findall(str(text or "").casefold()):
        token = _stem(raw)
        if len(token) < 3 or token in _STOPWORDS or token.isdigit():
            continue
        out.append(token)
    return out


def _content_terms(text: str) -> set[str]:
    return set(_content_sequence(text))


def content_phrases(text: str, *, size: int = SHARED_PHRASE_WORDS) -> set[tuple[str, ...]]:
    """Runs of ``size`` consecutive content words (stopwords and numbers skipped)."""
    seq = _content_sequence(text)
    return {tuple(seq[i : i + size]) for i in range(len(seq) - size + 1)}


def parse_evidence_records(findings: Mapping[str, str]) -> list[EvidenceRecord]:
    """Parse retrieval findings blobs into evidence records.

    Supports the V2 chunk shape (``- {title}: {snippet} ({url})`` followed by a
    bare URL line) and the legacy shape (``{title}: {snippet}`` followed by a
    bare URL line). Contextual-retrieval wrapper tags are ignored.
    """
    records: list[EvidenceRecord] = []
    for family, blob in findings.items():
        fam = str(family)
        pending_text = ""
        for raw_line in str(blob or "").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("<document>", "<chunk_context>")):
                continue
            if _BARE_URL_RE.match(line):
                if pending_text:
                    records.append(EvidenceRecord(fam, pending_text, line))
                    pending_text = ""
                elif not (records and records[-1].family == fam and records[-1].url == line):
                    records.append(EvidenceRecord(fam, "", line))
                continue
            if pending_text:
                records.append(EvidenceRecord(fam, pending_text, ""))
                pending_text = ""
            match = _RECORD_LINE_RE.match(line)
            if match and match.group("url"):
                records.append(EvidenceRecord(fam, match.group("body").strip(), match.group("url")))
            else:
                pending_text = line[2:].strip() if line.startswith("- ") else line
        if pending_text:
            records.append(EvidenceRecord(fam, pending_text, ""))
    return records


def _record_distinctive_terms(record: EvidenceRecord, *, excluded_terms: set[str]) -> set[str]:
    publisher_terms: set[str] = set()
    for match in _PUBLISHER_RE.finditer(record.text):
        publisher_terms |= _content_terms(match.group("name"))
    text = _FEED_BOILERPLATE_RE.sub(" ", record.text)
    return _content_terms(text) - excluded_terms - publisher_terms


def _brief_claim_text(brief_text: str) -> str:
    """Brief sentences that make claims, dropping sentences that describe excluded homonyms."""
    return "\n".join(
        sentence
        for sentence in _SENTENCE_SPLIT_RE.split(str(brief_text or ""))
        if sentence.strip() and not _EXCLUSION_SENTENCE_RE.search(sentence)
    )


def brief_grounding_terms(brief_text: str) -> set[str]:
    """Content terms of the brief, excluding sentences that describe excluded homonyms."""
    return _content_terms(_brief_claim_text(brief_text))


def record_is_grounded(distinctive: set[str], brief_terms: set[str]) -> bool:
    """Whether a record's distinctive content is reflected in the brief.

    Records with no distinctive terms consist only of company/JD vocabulary and
    cannot indicate a different entity, so they are retained.
    """
    if not distinctive:
        return True
    overlap = len(distinctive & brief_terms)
    if overlap >= STRONG_GROUNDING_OVERLAP:
        return True
    return overlap >= MIN_GROUNDING_OVERLAP and overlap / len(distinctive) >= MIN_GROUNDING_RATIO


def scope_sources_to_brief(
    findings: Mapping[str, str],
    *,
    brief_text: str,
    company_name: str,
    jd_text: str = "",
    shown_facts: Sequence[Mapping[str, Any]] = (),
) -> SourceScope:
    """Partition retrieved evidence into brief-grounded and off-entity records.

    ``shown_facts`` are the facts the brief prints word for word (``url`` and ``text``); the record a
    shown fact came from is always kept.

    Returns ``mode="unscoped"`` with every record kept when there is no brief
    text or when no record is grounded, so the envelope is never silently
    emptied; the downstream judge then sees the full retrieval as before.
    """
    records = parse_evidence_records(findings)
    if not str(brief_text or "").strip() or not records:
        return SourceScope(mode="unscoped", kept=records)

    brief_terms = brief_grounding_terms(brief_text)
    excluded_terms = _content_terms(company_name) | _content_terms(jd_text)
    # JD vocabulary cannot tell entities apart, so it is removed from term overlap; but a phrase
    # the brief shares with a record and the JD does not contain is the brief quoting that record.
    brief_phrases = content_phrases(_brief_claim_text(brief_text)) - content_phrases(jd_text)

    def _grounded(record: EvidenceRecord) -> bool:
        # Scoping drops records about a different entity that shares the name. An operator briefing
        # line is the operator's cited claim about the target company itself, so it is never
        # off-entity: the brief may paraphrase it, and the judge must see what it paraphrased.
        if record.text.lstrip("-*• ").startswith(OPERATOR_BRIEFING_CLAIM_PREFIX):
            return True
        if _shown_in(record, shown_facts):
            return True
        return bool(content_phrases(record.text) & brief_phrases) or record_is_grounded(
            _record_distinctive_terms(record, excluded_terms=excluded_terms),
            brief_terms,
        )

    grounded_by_url: dict[str, bool] = {}
    for record in records:
        if record.text and record.url:
            grounded = _grounded(record)
            grounded_by_url[record.url] = grounded_by_url.get(record.url, False) or grounded

    kept: list[EvidenceRecord] = []
    excluded: list[EvidenceRecord] = []
    for record in records:
        if record.url and record.url in grounded_by_url:
            grounded = grounded_by_url[record.url]
        elif record.text:
            grounded = _grounded(record)
        else:
            grounded = True
        (kept if grounded else excluded).append(record)

    if not any(record.text for record in kept):
        return SourceScope(mode="unscoped", kept=records)
    return SourceScope(mode="brief_grounded", kept=kept, excluded=excluded)


def verified_external_sources(
    scope: SourceScope,
    *,
    limit: int = 30,
    shown_facts: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, str]]:
    """Judge-facing evidence entries for kept records, deduplicated by (URL, text).

    Distinct claims that cite the same page (common for a company's own site)
    each reach the judge; only exact duplicates collapse. Records the brief shows a fact from come
    first and are never cut by ``limit``; such a record is given whole when the fact stands past the
    excerpt, so the judge can always read the sentence the brief repeats.
    """
    shown_in = {id(record): _shown_in(record, shown_facts) for record in scope.kept}
    ordered = sorted(scope.kept, key=lambda record: not shown_in[id(record)])
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for record in ordered:
        if not record.text:
            continue
        if len(out) >= limit and not shown_in[id(record)]:
            break
        key = (record.url, record.text)
        if key in seen:
            continue
        seen.add(key)
        excerpt = record.text[:_EVIDENCE_EXCERPT_CHARS]
        if any(text not in plain_dashes(excerpt) for text in shown_in[id(record)]):
            excerpt = record.text
        entry = {"family": record.family, "evidence": excerpt}
        if record.url:
            entry["url"] = record.url
        out.append(entry)
    return out


__all__ = [
    "EvidenceRecord",
    "SourceScope",
    "brief_grounding_terms",
    "content_phrases",
    "parse_evidence_records",
    "plain_dashes",
    "record_is_grounded",
    "scope_sources_to_brief",
    "verified_external_sources",
]
