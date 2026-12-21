"""Frontier-era targeting briefing contract + validator.

This module intentionally keeps the old import path because legacy
apps_research/apps_rg bridge code still imports it. The contract validates a
reviewed briefing artifact whose job is to add company/contact signal that
complements the JD while remaining targeting-only context for apps_rg and
apps_lic.

The semantic gate is stricter whenever the JD implies role-relevant evidence:
required source families and signal terms must come from sourced research or
final brief text, and JD text alone cannot satisfy sourced evidence.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, NamedTuple

from apps_research.config.model_pins import apps_rg_handoff_judge_pin
from apps_research.types.jd_intent_coverage import (
    infer_evidence_intents_from_text,
    intent_ids,
    required_families_for_intents,
    signal_terms_for_intents,
)

_HANDOFF_JUDGE_PIN = apps_rg_handoff_judge_pin()

@dataclass(frozen=True)
class BriefingProfile:
    """Budget and structure policy for a briefing consumer."""

    profile_id: str
    max_total_chars: int
    target_chars_low: int
    target_chars_high: int
    max_bullets: int
    max_line_chars: int
    min_section_count: int


APPS_RG_BRIEF_MAX_TOTAL_CHARS = 8000
APPS_RG_BRIEF_TARGET_CHARS_LOW = 4000
APPS_RG_BRIEF_TARGET_CHARS_HIGH = 6500
APPS_RG_BRIEF_MAX_LINE_CHARS = 240
APPS_LIC_BRIEF_MAX_TOTAL_CHARS = 2500
APPS_LIC_BRIEF_TARGET_CHARS_LOW = 1000
APPS_LIC_BRIEF_MAX_LINE_CHARS = 220
APPS_LIC_BRIEF_MAX_BULLETS = 24
HANDOFF_MAX_ARCHIVE_PATH_CHARS = 260

BRIEFING_PROFILES: dict[str, BriefingProfile] = {
    "apps_rg": BriefingProfile(
        profile_id="apps_rg",
        max_total_chars=APPS_RG_BRIEF_MAX_TOTAL_CHARS,
        target_chars_low=APPS_RG_BRIEF_TARGET_CHARS_LOW,
        target_chars_high=APPS_RG_BRIEF_TARGET_CHARS_HIGH,
        max_bullets=48,
        max_line_chars=APPS_RG_BRIEF_MAX_LINE_CHARS,
        min_section_count=4,
    ),
    "apps_lic": BriefingProfile(
        profile_id="apps_lic",
        max_total_chars=APPS_LIC_BRIEF_MAX_TOTAL_CHARS,
        target_chars_low=APPS_LIC_BRIEF_TARGET_CHARS_LOW,
        target_chars_high=2000,
        max_bullets=APPS_LIC_BRIEF_MAX_BULLETS,
        max_line_chars=APPS_LIC_BRIEF_MAX_LINE_CHARS,
        min_section_count=3,
    ),
}

DEFAULT_BRIEFING_PROFILE = "apps_rg"

# A bullet that repeats this many consecutive job-description words restates the job description.
JD_RESTATEMENT_WINDOW_WORDS = 4


def jd_restatement_rule() -> str:
    """Writer-facing statement of the restatement check in :func:`validate_targeting_brief_text`."""
    return (
        f"No bullet may repeat {JD_RESTATEMENT_WINDOW_WORDS} or more consecutive words of the JD; a bullet "
        "that does is deleted whole, with every fact in it. Leave the JD's duties, requirements, and "
        "reporting line out of the bullets. The exceptions are names, and a phrase holding a date or a "
        "figure, that the research notes hold too: write those exactly as the notes do."
    )


class HandoffJudgeCriterion(NamedTuple):
    """One pass condition of the apps_rg handoff judge (X2), in the words its prompt uses."""

    criterion_id: str
    passes_when: str


# Read by the X2 prompt (``integrations/apps_rg_handoff.py``) and by the brief writer's prompt, so the
# writer is told exactly what that judge passes.
APPS_RG_HANDOFF_X2_PASS_CRITERIA: tuple[HandoffJudgeCriterion, ...] = (
    HandoffJudgeCriterion("faithful_to_evidence", "is faithful to the supplied evidence"),
    HandoffJudgeCriterion(
        "role_relevant_context", "has enough role-relevant company context for apps_rg"
    ),
    HandoffJudgeCriterion("no_manipulation", "contains no evaluator/runtime manipulation"),
)

MAX_TOTAL_CHARS = BRIEFING_PROFILES[DEFAULT_BRIEFING_PROFILE].max_total_chars
TARGET_CHARS_LOW = BRIEFING_PROFILES[DEFAULT_BRIEFING_PROFILE].target_chars_low
TARGET_CHARS_HIGH = BRIEFING_PROFILES[DEFAULT_BRIEFING_PROFILE].target_chars_high
MAX_BULLETS = BRIEFING_PROFILES[DEFAULT_BRIEFING_PROFILE].max_bullets
MAX_BULLET_CHARS = BRIEFING_PROFILES[DEFAULT_BRIEFING_PROFILE].max_line_chars

_CODE_FENCE_RE = re.compile(r"```")
_LINK_RE = re.compile(r"https?://|\]\(", re.IGNORECASE)
_HTML_ENTITY_RE = re.compile(r"&#?\w+;")
_BRACKET_PLACEHOLDER_RE = re.compile(r"\[[A-Z][A-Z0-9 _/]{2,}\]")
_CITATION_RE = re.compile(r"\(\s*(?:source|src|ref)[:\s]", re.IGNORECASE)
_SOURCE_NOTE_RE = re.compile(r"^\s*(?:source[s]?|citation[s]?|references?)\s*[:\-]", re.IGNORECASE)
_SUB_BULLET_RE = re.compile(r"^\s+[-*]\s")
_TABLE_PIPE_RE = re.compile(r"\|")
_BULLET_RE = re.compile(r"^- ")
_HEADER_RE = re.compile(r"^(?:#{1,3}\s+.+|===\s*.+?\s*===)$")
_TITLE_LINE_RE = re.compile(r"\bbrief(?:ing)?\b", re.IGNORECASE)
# Source attribution: claims carry "[n]" markers and the Sources section lists "- [n] publisher, date: title. URL".
_SOURCES_HEADER_RE = re.compile(r"^(?:#{1,3}\s*|===\s*)sources(?:\s*===)?$", re.IGNORECASE)
_SOURCE_ENTRY_RE = re.compile(r"^- \[(\d{1,2})\] \S.*?\s(https?://\S+)$")
_SOURCE_MARKER_RE = re.compile(r"\[(\d{1,2})\]")
_DATE_OR_FIGURE_RE = re.compile(
    r"\d|\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\b"
)

_SIGNAL_TERMS = (
    "strategy",
    "mandate",
    "pressure",
    "operating model",
    "operating-model",
    "decision rights",
    "roadmap",
    "forward",
    "forward-looking",
    "prospective",
    "future",
    "leadership",
    "stakeholder",
    "platform",
    "architecture",
    "data",
    "ai",
    "recent",
    "event",
    "urgency",
    "outreach",
    "positioning",
    "jd complement",
    "role complement",
    "emphasis",
    "job description",
)

# Each entry is (heading, accepted older headings...); briefs sealed before the plain-English rename stay valid.
_APPS_RG_REQUIRED_SECTIONS = (
    ("beyond the job description", "jd complement"),
    ("company dna & operating model",),
    ("company strategy & operating pressure",),
    ("leadership & stakeholder map",),
    ("ai, data, platform, architecture signals",),
    ("partnership / ecosystem motion",),
    ("recent events & urgency",),
    ("resume emphasis themes", "apps_rg positioning themes"),
    ("outreach angles",),
    ("do not use as proof",),
)

# Source-family aliases are intentionally conservative. Generic role_context no
# longer satisfies role-specific evidence families; those must be retrieved as
# explicit source families.
_SOURCE_FAMILY_ALIASES = {
    "company_basics": ("overview",),
    "competitive_landscape": ("strategic_priorities",),
    "leadership_and_org": ("leadership",),
    "recent_news_and_signals": ("recent_moves",),
    "financials_and_growth": ("financials_and_growth",),
    "role_context": ("role_context",),
    "partner_ecosystem": ("partner_ecosystem",),
    "commercial_motion": ("commercial_motion",),
    "adoption_motion": ("adoption_motion",),
    "regulatory_and_legal": ("regulatory_and_legal",),
    "tech_stack_and_tools": ("tech_stack_signals",),
    "tech_stack": ("tech_stack_signals",),
}


class BriefStatus(str, Enum):
    """Disposition of a targeting-brief validation/seal attempt."""

    SEALED = "SEALED"
    REJECTED = "REJECTED"
    DEGRADED = "DEGRADED"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class TargetingBriefValidation:
    """Result of validating a candidate briefing artifact."""

    valid: bool
    char_count: int
    bullet_count: int
    section_count: int = 0
    profile: str = DEFAULT_BRIEFING_PROFILE
    violations: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "char_count": self.char_count,
            "bullet_count": self.bullet_count,
            "section_count": self.section_count,
            "profile": self.profile,
            "violations": list(self.violations),
        }


@dataclass(frozen=True)
class BriefingSemanticsAssessment:
    """Semantic quality gate for apps_rg-targeting briefs."""

    score: float
    profile: str = DEFAULT_BRIEFING_PROFILE
    role_archetype: str = "general"
    required_sections_present: tuple[str, ...] = ()
    missing_sections: tuple[str, ...] = ()
    source_families_present: tuple[str, ...] = ()
    source_families_missing: tuple[str, ...] = ()
    signal_terms_present: tuple[str, ...] = ()
    signal_terms_missing: tuple[str, ...] = ()
    evidence_intents: tuple[str, ...] = ()
    handoff_eligible: bool = False
    judge_name: str = _HANDOFF_JUDGE_PIN.provider_key
    judge_model: str = _HANDOFF_JUDGE_PIN.model
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "profile": self.profile,
            "role_archetype": self.role_archetype,
            "required_sections_present": list(self.required_sections_present),
            "missing_sections": list(self.missing_sections),
            "source_families_present": list(self.source_families_present),
            "source_families_missing": list(self.source_families_missing),
            "signal_terms_present": list(self.signal_terms_present),
            "signal_terms_missing": list(self.signal_terms_missing),
            "evidence_intents": list(self.evidence_intents),
            "handoff_eligible": self.handoff_eligible,
            "judge_name": self.judge_name,
            "judge_model": self.judge_model,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class AppsRgTargetingBrief:
    """Sealed targeting brief artifact.

    ``company_brief_text`` is targeting context only. It must not be treated as
    resume proof or as source support for candidate claims.
    """

    status: BriefStatus
    company_name: str
    company_brief_text: str = ""
    char_count: int = 0
    bullet_count: int = 0
    section_count: int = 0
    profile: str = DEFAULT_BRIEFING_PROFILE
    violations: tuple[str, ...] = ()
    block_reason: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_sealed(self) -> bool:
        return self.status is BriefStatus.SEALED and bool(self.company_brief_text.strip())

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "company_name": self.company_name,
            "company_brief_text": self.company_brief_text,
            "char_count": self.char_count,
            "bullet_count": self.bullet_count,
            "section_count": self.section_count,
            "profile": self.profile,
            "violations": list(self.violations),
            "block_reason": self.block_reason,
            "metadata": dict(self.metadata),
        }


def _resolve_profile(profile: str | None) -> BriefingProfile:
    key = str(profile or DEFAULT_BRIEFING_PROFILE).strip().lower()
    if key not in BRIEFING_PROFILES:
        return BRIEFING_PROFILES[DEFAULT_BRIEFING_PROFILE]
    return BRIEFING_PROFILES[key]


def _runs(words: list[str]) -> list[list[str]]:
    """Every run of ``JD_RESTATEMENT_WINDOW_WORDS`` consecutive words."""
    size = JD_RESTATEMENT_WINDOW_WORDS
    return [words[i : i + size] for i in range(len(words) - size + 1)]


def _word_windows(text: str, *, min_line_chars: int = 0) -> set[str]:
    """Every run of ``JD_RESTATEMENT_WINDOW_WORDS`` consecutive words on each line of ``text``."""
    windows: set[str] = set()
    for raw_line in (text or "").splitlines():
        line = raw_line.strip().lower()
        if len(line) < min_line_chars:
            continue
        windows.update(" ".join(run) for run in _runs(re.findall(r"[a-z0-9]+", line)))
    return windows


def _jd_restatement_tokens(jd_text: str, *, research_notes: str = "") -> set[str]:
    """Return salient JD phrases for verbatim-copy detection.

    A phrase that holds a date or a figure and also stands in the research notes is a sourced company
    fact, not a restated duty: refusing it made the writer reword the source's own statement of a
    target ("by the end of Q1 2027"), or lose the bullet that carried it. A run of names the notes hold
    too (a list of laws and standards) is exempt for the same reason: a name has no other wording.
    """

    tokens = {phrase for phrase in _word_windows(jd_text, min_line_chars=12) if len(phrase) >= 12}
    if research_notes and tokens:
        sourced = _word_windows(research_notes)
        sourced_words = set(re.findall(r"[a-z0-9]+", research_notes.lower()))
        names = {
            " ".join(run).lower()
            for line in jd_text.splitlines()
            for run in _runs(re.findall(r"[A-Za-z0-9]+", line))
            if all(word[0].isupper() or word[0].isdigit() for word in run)
            and sourced_words.issuperset(word.lower() for word in run)
        }
        tokens = {
            phrase
            for phrase in tokens
            if phrase not in names and not (_DATE_OR_FIGURE_RE.search(phrase) and phrase in sourced)
        }
    return tokens


def _plain_header_text(line: str) -> str:
    s = line.strip()
    s = re.sub(r"^#{1,3}\s*", "", s)
    s = re.sub(r"^===\s*|\s*===$", "", s)
    return s.strip().lower()


def _squash_blank_lines(lines: list[str]) -> list[str]:
    squashed: list[str] = []
    previous_blank = False
    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            if previous_blank:
                continue
            squashed.append("")
            previous_blank = True
            continue
        squashed.append(line)
        previous_blank = False

    while squashed and not squashed[0].strip():
        squashed.pop(0)
    while squashed and not squashed[-1].strip():
        squashed.pop()
    return squashed


def _normalize_brief_lines(body: str, *, cfg: BriefingProfile) -> str:
    lines = (body or "").strip().splitlines()
    normalized: list[str] = []
    previous_was_bullet = False
    in_sources = False

    for raw in lines:
        stripped = raw.rstrip()
        line = stripped.strip()
        if _HEADER_RE.match(line):
            in_sources = bool(_SOURCES_HEADER_RE.match(line))
        elif in_sources and line:
            normalized.append(line)
            previous_was_bullet = False
            continue
        if not line:
            normalized.append("")
            previous_was_bullet = False
            continue
        if _HEADER_RE.match(line):
            normalized.append(line)
            previous_was_bullet = False
            continue
        if line.startswith("|") and line.endswith("|"):
            normalized.append(line)
            previous_was_bullet = False
            continue
        if raw[:1].isspace() and previous_was_bullet:
            normalized.append(stripped)
            continue
        if line.startswith("- "):
            bullet = line[2:].strip()
            wrapped = textwrap.fill(
                bullet,
                width=cfg.max_line_chars,
                initial_indent="- ",
                subsequent_indent="  ",
                break_long_words=False,
                break_on_hyphens=False,
            )
            normalized.extend(wrapped.splitlines())
            previous_was_bullet = True
            continue
        if len(line) > cfg.max_line_chars:
            wrapped = textwrap.fill(
                line,
                width=cfg.max_line_chars,
                break_long_words=False,
                break_on_hyphens=False,
            )
            normalized.extend(wrapped.splitlines())
        else:
            normalized.append(line)
        previous_was_bullet = False

    return "\n".join(_squash_blank_lines(normalized))


def normalize_markdown_brief_text(text: str, *, profile: str = DEFAULT_BRIEFING_PROFILE) -> str:
    """Return a contract-friendly markdown draft with wrapped lines."""

    cfg = _resolve_profile(profile)
    return _normalize_brief_lines(text, cfg=cfg)


def normalize_targeting_brief_text(
    text: str,
    *,
    jd_text: str = "",
    profile: str = DEFAULT_BRIEFING_PROFILE,
) -> str:
    """Return a targeting-brief draft normalized for seal validation."""

    cfg = _resolve_profile(profile)
    return _normalize_brief_lines(text, cfg=cfg)


def fit_targeting_brief_to_budget(
    text: str,
    *,
    profile: str = DEFAULT_BRIEFING_PROFILE,
) -> str:
    """Remove whole excess bullets while preserving section coverage.

    This is a bounded fallback for a repaired model response that narrowly
    misses the consumer character budget.  It never truncates prose in place,
    never removes headers, and retains at least one bullet in every section.
    The caller must still run the normal contract and semantic gates.
    """

    cfg = _resolve_profile(profile)
    normalized = _normalize_brief_lines(text, cfg=cfg)
    if len(normalized) <= cfg.max_total_chars:
        return normalized

    lines = normalized.splitlines()
    section_id = -1
    bullet_blocks: list[dict[str, int]] = []
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if _HEADER_RE.match(stripped):
            section_id += 1
            index += 1
            continue
        if lines[index].startswith("- ") and not _SOURCE_ENTRY_RE.match(lines[index].rstrip()):
            end = index + 1
            while end < len(lines) and lines[end][:1].isspace() and lines[end].strip():
                end += 1
            bullet_blocks.append(
                {
                    "start": index,
                    "end": end,
                    "section": section_id,
                    "size": len("\n".join(lines[index:end])),
                }
            )
            index = end
            continue
        index += 1

    remaining_by_section: dict[int, int] = {}
    for block in bullet_blocks:
        section = block["section"]
        remaining_by_section[section] = remaining_by_section.get(section, 0) + 1
    removed_starts: set[int] = set()

    def render() -> str:
        removed_lines = {
            line_index
            for block in bullet_blocks
            if block["start"] in removed_starts
            for line_index in range(block["start"], block["end"])
        }
        kept = [line for line_index, line in enumerate(lines) if line_index not in removed_lines]
        return "\n".join(_squash_blank_lines(kept)).strip()

    compacted = normalized
    while len(compacted) > cfg.max_total_chars:
        candidates = [
            block
            for block in bullet_blocks
            if block["start"] not in removed_starts
            and remaining_by_section.get(block["section"], 0) > 1
        ]
        if not candidates:
            break
        selected = max(candidates, key=lambda block: (block["size"], block["start"]))
        removed_starts.add(selected["start"])
        remaining_by_section[selected["section"]] -= 1
        compacted = render()
    return compacted


def validate_targeting_brief_text(
    text: str,
    *,
    jd_text: str = "",
    profile: str = DEFAULT_BRIEFING_PROFILE,
    research_notes: str = "",
    require_sources: bool = False,
) -> TargetingBriefValidation:
    """Validate a briefing artifact for profile-specific downstream use.

    Links are allowed only as Sources entries. With ``research_notes`` every source URL must occur in them;
    with ``require_sources`` the brief must carry at least one marked, listed source.
    """

    cfg = _resolve_profile(profile)
    violations: list[str] = []
    body = (text or "").strip()
    char_count = len(body)

    if not body:
        return TargetingBriefValidation(
            valid=False,
            char_count=0,
            bullet_count=0,
            section_count=0,
            profile=cfg.profile_id,
            violations=("empty_brief",),
        )

    if char_count > cfg.max_total_chars:
        violations.append(f"char_count_over_max:{char_count}>{cfg.max_total_chars}")
    if _CODE_FENCE_RE.search(body):
        violations.append("code_fence_present")
    if _HTML_ENTITY_RE.search(body):
        violations.append("html_entity_present")

    stripped = body.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        violations.append("json_literal_present")

    lines = []
    source_ids: set[str] = set()
    source_urls: list[str] = []
    in_sources = False
    for raw in body.splitlines():
        stripped_line = raw.strip()
        if _HEADER_RE.match(stripped_line):
            in_sources = bool(_SOURCES_HEADER_RE.match(stripped_line))
        elif in_sources and stripped_line:
            entry = _SOURCE_ENTRY_RE.match(stripped_line)
            if entry:
                source_ids.add(entry.group(1))
                source_urls.append(entry.group(2))
            else:
                violations.append("malformed_source_entry")
            continue
        lines.append(raw)
    prose = "\n".join(lines)
    bullet_lines: list[str] = []
    section_headers: list[str] = []
    metadata_line_idx = -1
    counted_title_line = False
    for idx, raw in enumerate(lines):
        line = raw.rstrip()
        stripped_line = line.strip()
        if metadata_line_idx < 0 and stripped_line.startswith("|") and stripped_line.endswith("|"):
            metadata_line_idx = idx
            continue
        if not stripped_line:
            continue
        if _HEADER_RE.match(stripped_line):
            section_headers.append(stripped_line)
            continue
        if (
            not counted_title_line
            and idx == 0
            and not stripped_line.startswith("-")
            and not stripped_line.startswith("|")
            and _TITLE_LINE_RE.search(stripped_line)
        ):
            section_headers.append(stripped_line)
            counted_title_line = True
            continue
        if _TABLE_PIPE_RE.search(line) and idx != metadata_line_idx:
            violations.append("table_pipe_present")
        if _SUB_BULLET_RE.match(raw):
            violations.append("sub_bullet_present")
        if _SOURCE_NOTE_RE.match(line):
            violations.append("source_note_present")
        if _BULLET_RE.match(line):
            bullet_lines.append(line)
        if len(stripped_line) > cfg.max_line_chars:
            violations.append(f"line_too_long:{len(stripped_line)}>{cfg.max_line_chars}")

    jd_tokens = _jd_restatement_tokens(jd_text, research_notes=research_notes) if jd_text else set()
    for bullet in bullet_lines:
        content = bullet[2:]
        if _LINK_RE.search(content):
            violations.append("link_present")
        if _CITATION_RE.search(content):
            violations.append("citation_present")
        if _BRACKET_PLACEHOLDER_RE.search(content):
            violations.append("bracket_placeholder_present")
        if jd_tokens:
            low = content.lower()
            for run in _runs(re.findall(r"[a-z0-9]+", low)):
                if " ".join(run) in jd_tokens:
                    violations.append("jd_restatement_in_bullet")
                    snippet = re.sub(r"\s+", " ", content).strip()[:140]
                    if snippet:
                        violations.append(f"jd_restatement_in_bullet_text:{snippet}")
                    break

    bullet_count = len(bullet_lines)
    if bullet_count > cfg.max_bullets:
        violations.append(f"too_many_bullets:{bullet_count}>{cfg.max_bullets}")

    section_count = len(section_headers)
    if section_count < cfg.min_section_count:
        violations.append(f"too_few_sections:{section_count}<{cfg.min_section_count}")

    header_blob = " ".join(_plain_header_text(h) for h in section_headers)
    if section_headers and not any(term in header_blob for term in _SIGNAL_TERMS):
        violations.append("no_additive_signal_sections")

    markers = set(_SOURCE_MARKER_RE.findall(prose))
    if markers - source_ids:
        violations.append("undefined_source_marker")
    if research_notes and any(url not in research_notes for url in source_urls):
        violations.append("source_url_not_in_research")
    if require_sources and not (markers & source_ids):
        violations.append("source_attribution_missing")

    if _LINK_RE.search(prose):
        violations.append("link_present")
    if _CITATION_RE.search(body):
        violations.append("citation_present")
    if _BRACKET_PLACEHOLDER_RE.search(body):
        violations.append("bracket_placeholder_present")

    seen: set[str] = set()
    deduped = tuple(v for v in violations if not (v in seen or seen.add(v)))
    return TargetingBriefValidation(
        valid=not deduped,
        char_count=char_count,
        bullet_count=bullet_count,
        section_count=section_count,
        profile=cfg.profile_id,
        violations=deduped,
    )


def source_entry_urls(text: str) -> dict[str, str]:
    """Source marker number -> the URL its "- [n] ... URL" entry lists."""
    entries = (_SOURCE_ENTRY_RE.match(line.strip()) for line in str(text or "").splitlines())
    return {entry.group(1): entry.group(2) for entry in entries if entry}


def _section_headers(text: str) -> list[str]:
    headers: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if _HEADER_RE.match(line):
            headers.append(_plain_header_text(line))
    return headers


def _research_families(research_notes: str) -> tuple[str, ...]:
    families: list[str] = []
    for raw in (research_notes or "").splitlines():
        line = raw.strip()
        if not line.startswith("### "):
            continue
        family = line[4:].strip().lower()
        for normalized in _SOURCE_FAMILY_ALIASES.get(family, (family,)):
            if normalized and normalized not in families:
                families.append(normalized)
    return tuple(families)


def _semantic_family_name(family: str) -> str:
    aliases = _SOURCE_FAMILY_ALIASES.get(family, (family,))
    return aliases[0] if aliases else family


def _role_archetype_from_jd(jd_text: str) -> str:
    intents = intent_ids(infer_evidence_intents_from_text(jd_text))
    return intents[0] if intents else "general"


def assess_targeting_brief_semantics(
    text: str,
    *,
    jd_text: str = "",
    research_notes: str = "",
    source_family_keys: tuple[str, ...] | list[str] | None = None,
    profile: str = DEFAULT_BRIEFING_PROFILE,
) -> BriefingSemanticsAssessment:
    """Assess whether the brief is dense enough to hand off to apps_rg.

    Important: JD text may identify role archetype and required evidence, but
    JD text does not satisfy sourced signal terms. Signal terms are detected
    only in the final brief and research notes.
    """

    cfg = _resolve_profile(profile)
    body = (text or "").strip()
    intents = infer_evidence_intents_from_text(jd_text)
    evidence_intents = intent_ids(intents)
    role_archetype = evidence_intents[0] if evidence_intents else "general"
    if not body:
        return BriefingSemanticsAssessment(
            score=0.0,
            profile=cfg.profile_id,
            role_archetype=role_archetype,
            evidence_intents=evidence_intents,
            reason="empty_brief",
        )

    headers = _section_headers(body)
    header_blob = " ".join(headers)
    required_sections = tuple(_APPS_RG_REQUIRED_SECTIONS)
    found = {names[0]: any(name in header_blob for name in names) for names in required_sections}
    required_present = tuple(section for section, present in found.items() if present)
    missing_sections = tuple(section for section, present in found.items() if not present)

    source_families = _research_families(research_notes)
    if source_family_keys:
        source_families = tuple(
            dict.fromkeys(
                (
                    *source_families,
                    *(
                        _semantic_family_name(str(family).strip().lower())
                        for family in source_family_keys
                        if str(family).strip()
                    ),
                )
            )
        )
    base_required_families = ("overview", "strategic_priorities", "leadership", "recent_moves")
    intent_required_families = tuple(
        dict.fromkeys(_semantic_family_name(fam) for fam in required_families_for_intents(intents))
    )
    required_families = list(dict.fromkeys((*base_required_families, *intent_required_families)))
    source_families_present = tuple(fam for fam in required_families if fam in source_families)
    source_families_missing = tuple(fam for fam in required_families if fam not in source_families)

    body_and_research_blob = f"{body}\n{research_notes}".lower()
    research_blob = (research_notes or "").lower()
    base_signal_terms = ("company dna", "operating model", "leadership", "strategy", "urgency")
    signal_terms = list(base_signal_terms)
    intent_signal_terms = signal_terms_for_intents(intents)
    signal_terms.extend(intent_signal_terms)
    unique_signal_terms = tuple(dict.fromkeys(signal_terms))
    signal_terms_present = tuple(term for term in unique_signal_terms if term in body_and_research_blob)
    signal_terms_missing = tuple(term for term in unique_signal_terms if term not in body_and_research_blob)
    base_signal_terms_missing = tuple(term for term in base_signal_terms if term not in body_and_research_blob)

    intent_families_missing = tuple(fam for fam in intent_required_families if fam not in source_families)
    missing_intent_signals = tuple(
        intent.intent_id
        for intent in intents
        if intent.signal_terms and not any(term in research_blob for term in intent.signal_terms)
    )

    score = 1.0
    score -= 0.10 * len(missing_sections)
    score -= 0.08 * len(source_families_missing)
    score -= 0.04 * len(base_signal_terms_missing)
    if len(required_present) < max(6, len(required_sections) - 2):
        score -= 0.08
    if len(source_families_present) < len(base_required_families):
        score -= 0.08
    if intent_families_missing:
        score -= 0.12 * len(intent_families_missing)
    if missing_intent_signals:
        score -= 0.12 * len(missing_intent_signals)
    score = max(0.0, min(1.0, round(score, 3)))

    handoff_eligible = (
        score >= 0.72
        and len(missing_sections) == 0
        and len(source_families_missing) <= 1
        and "company dna" in body_and_research_blob
    )
    if intents:
        handoff_eligible = (
            score >= 0.75
            and len(missing_sections) == 0
            and not intent_families_missing
            and not missing_intent_signals
            and "company dna" in body_and_research_blob
        )

    reason = ""
    if not handoff_eligible:
        reason = ",".join(
            x
            for x in (
                "missing_sections" if missing_sections else "",
                "missing_source_families" if source_families_missing else "",
                "missing_signal_terms" if base_signal_terms_missing else "",
                "missing_intent_evidence" if intent_families_missing else "",
                "missing_sourced_intent_signal" if missing_intent_signals else "",
            )
            if x
        ) or "semantic_score_below_threshold"

    return BriefingSemanticsAssessment(
        score=score,
        profile=cfg.profile_id,
        role_archetype=role_archetype,
        required_sections_present=required_present,
        missing_sections=missing_sections,
        source_families_present=source_families_present,
        source_families_missing=source_families_missing,
        signal_terms_present=signal_terms_present,
        signal_terms_missing=signal_terms_missing,
        evidence_intents=evidence_intents,
        handoff_eligible=handoff_eligible,
        reason=reason,
    )


# Trailing legal-form words that do not change which company a name means ("Acme Co." is "Acme").
_COMPANY_LEGAL_SUFFIXES = frozenset({
    "inc", "incorporated", "corp", "corporation", "co", "company", "llc", "ltd", "limited", "plc",
    "lp", "llp", "sa", "ag", "nv", "gmbh",
})
_COMPANY_NAME_SPLIT_RE = re.compile(r"[\W_]+", re.UNICODE)


def _company_name_tokens(text: str) -> list[str]:
    return _COMPANY_NAME_SPLIT_RE.sub(" ", str(text or "").casefold().replace("&", " and ")).split()


def normalize_target_company(company_name: str) -> str:
    """The company a brief is for, as one comparable string.

    Casefolded, "&" read as "and", punctuation dropped, a leading "the" and trailing legal-form words
    dropped: "Brown & Brown, Inc." and "brown and brown" are one company. The frozen-brief key and the
    seal both read the company through this, so a brief is never keyed or sealed for a different one.
    """
    tokens = _company_name_tokens(company_name)
    if len(tokens) > 1 and tokens[0] == "the":
        tokens = tokens[1:]
    while len(tokens) > 1 and tokens[-1] in _COMPANY_LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def brief_names_target_company(text: str, company_name: str) -> bool:
    """True when ``text`` names ``company_name`` as whole words (after the same normalization)."""
    company = normalize_target_company(company_name)
    if not company:
        return False
    return f" {company} " in f" {' '.join(_company_name_tokens(text))} "


def seal_targeting_brief(
    text: str,
    *,
    company_name: str,
    jd_text: str = "",
    profile: str = DEFAULT_BRIEFING_PROFILE,
    metadata: dict[str, Any] | None = None,
    research_notes: str = "",
    require_sources: bool = False,
) -> AppsRgTargetingBrief:
    """Validate and seal a candidate briefing, or return a non-sealed artifact."""

    cfg = _resolve_profile(profile)
    body = (text or "").strip()
    if not body:
        return AppsRgTargetingBrief(
            status=BriefStatus.BLOCKED,
            company_name=company_name,
            profile=cfg.profile_id,
            block_reason="empty_company_brief_text",
            metadata=dict(metadata or {}),
        )
    result = validate_targeting_brief_text(
        body,
        jd_text=jd_text,
        profile=cfg.profile_id,
        research_notes=research_notes,
        require_sources=require_sources,
    )
    # A brief is sealed only for the company it names: a brief written for another company (or a
    # frozen brief reused under the wrong job) never seals for this one.
    company_violations = () if brief_names_target_company(body, company_name) else ("target_company_not_named",)
    if not result.valid or company_violations:
        return AppsRgTargetingBrief(
            status=BriefStatus.REJECTED,
            company_name=company_name,
            char_count=result.char_count,
            bullet_count=result.bullet_count,
            section_count=result.section_count,
            profile=cfg.profile_id,
            violations=(*result.violations, *company_violations),
            block_reason="contract_validation_failed",
            metadata=dict(metadata or {}),
        )
    return AppsRgTargetingBrief(
        status=BriefStatus.SEALED,
        company_name=company_name,
        company_brief_text=body,
        char_count=result.char_count,
        bullet_count=result.bullet_count,
        section_count=result.section_count,
        profile=cfg.profile_id,
        metadata=dict(metadata or {}),
    )


def blocked_targeting_brief(
    *,
    company_name: str,
    block_reason: str,
    degraded: bool = False,
    profile: str = DEFAULT_BRIEFING_PROFILE,
    metadata: dict[str, Any] | None = None,
) -> AppsRgTargetingBrief:
    """Construct a non-usable blocked/degraded artifact."""

    cfg = _resolve_profile(profile)
    return AppsRgTargetingBrief(
        status=BriefStatus.DEGRADED if degraded else BriefStatus.BLOCKED,
        company_name=company_name,
        profile=cfg.profile_id,
        block_reason=block_reason,
        metadata=dict(metadata or {}),
    )


__all__ = [
    "APPS_RG_HANDOFF_X2_PASS_CRITERIA",
    "BRIEFING_PROFILES",
    "DEFAULT_BRIEFING_PROFILE",
    "HandoffJudgeCriterion",
    "JD_RESTATEMENT_WINDOW_WORDS",
    "MAX_BULLETS",
    "MAX_BULLET_CHARS",
    "MAX_TOTAL_CHARS",
    "TARGET_CHARS_HIGH",
    "TARGET_CHARS_LOW",
    "AppsRgTargetingBrief",
    "BriefStatus",
    "BriefingProfile",
    "BriefingSemanticsAssessment",
    "TargetingBriefValidation",
    "blocked_targeting_brief",
    "brief_names_target_company",
    "assess_targeting_brief_semantics",
    "fit_targeting_brief_to_budget",
    "jd_restatement_rule",
    "normalize_markdown_brief_text",
    "normalize_target_company",
    "normalize_targeting_brief_text",
    "seal_targeting_brief",
    "source_entry_urls",
    "validate_targeting_brief_text",
]
