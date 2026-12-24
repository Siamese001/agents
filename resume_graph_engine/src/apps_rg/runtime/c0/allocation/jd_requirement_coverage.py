"""JD requirement coverage for the competencies section and the executive summary's gap-fill claim.

The competencies section is a capability index for one job description. Its terms are chosen to
cover the JD's own requirement lines, not preset keyword themes:

1. ``extract_jd_requirement_lines`` reads the requirement lines from the JD text by its layout
   (list markers, then indented list items, then short plain lines, then sentences).
2. Each line and each candidate skill's own wording (its graph label and description,
   ``load_skill_own_texts``) are embedded together by the live BGE-M3 dense head, and every
   verified, externally eligible skill is scored against every line by cosine similarity
   (``assign_requirement_coverage``). The skill's own wording, not its stored
   ``skill_evidence_cluster`` vector: a cluster also carries the outcomes and claims of the facts
   linked to the skill, so a narrow mechanism ("retry and thrash guard design") inherited its parent
   platform fact's similarity to a strategy line ("own the AI strategy and agent architecture") and
   won that line's coverage pick over the architecture skill the line asks for.
3. A skill covers a line when its similarity is within ``JD_REQUIREMENT_COVERAGE_MARGIN`` of the
   best eligible skill for that line and at least ``JD_REQUIREMENT_MATCH_FLOOR``. A line whose best
   skill stays under the floor is unmatched: no skill covers it, so it can never force a weak pick.
4. ``annotate_requirement_rows`` copies each skill's coverage onto a section's candidate rows.
   Inside each competencies slot the solver prefers a competitive row that covers a line with no
   pick yet, ranked by its similarity to that line; a row is competitive when its target alignment
   is at least ``COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR`` of the slot's best. Once every line in the
   slot's reach has a pick, the objective (alignment, then retrieval relevance) decides: a second
   pick per line would favour the lines that many skills cover, which are mostly generic or trait
   lines, over the strongest remaining terms.
5. The executive summary scores its own skill pool the same way. Its fourth claim is an optional
   slot with ``JD_REQUIREMENT_GAP_FILL_RULE``: the solver fills it right after the summary's
   required claims, only with a row from an employer lane and role episode the summary does not use
   yet. A row that names a credential the mandate route elevates from the JD, and that no required
   claim carries (see ``credential_ids_named_by_row``), wins: the section's X2 credential gate then
   requires the summary to surface that credential, so the claim is not optional. Otherwise the row
   must cover a JD line the required claims leave uncovered, its alignment must clear the
   summary's competitive floor, and it must state an approved result, because the summary's writer
   has to state one in every sentence; when no row does, the slot is dropped and the summary keeps
   its required claims. The plan receipt names each line the summary leaves unmet and the sections
   whose picks cover it (``unmet_requirements``).

The two similarity constants are BGE-M3 dense cosine values, so they only hold for vectors from that
model; lines and skill wording are encoded by the same live model call, and its tag must equal the
model tag the route resolved.
Calibration on skill own wording (13 JDs under ``config/targeting`` plus run 53623f556818, 284
extracted lines, the 187 externally eligible competencies skills): the three lines whose best skill
scored under 0.51 were two degree lines and one personal trait, and the weakest capability line
("industry experience in programming languages") scored 0.513, so the 0.51 floor keeps its role. Own
wording spreads a line's skills further apart than cluster vectors did: the median gap between a
line's best and fifth-best skill is 0.044 (0.020 on the stored clusters), so the margin is 0.04 to
keep a typical line's four or so near-equivalent covering skills. The earlier cluster-vector
calibration (10 JDs, 208 lines) set the same floor and a 0.02 margin for a 0.022 median gap. Dense
similarity on short lines also rewards one shared surface word: trait and degree lines score
0.53-0.62 against unrelated skills that share a single word with them. Those skills sit far below
their slot's best alignment, which is what the competitive floor screens. Measured over the 10 JDs
(matchable lines with a pick / hand-labeled surface-word picks): no floor 194/24, 0.5 188/10,
0.55 179/5, 0.6 174/4, 0.7 168/2, and 154/1 before requirement coverage; 0.55 is the knee. At that
floor a 0.01 or 0.03 margin, or a 0.50-0.53 match floor, moves the surface-word picks by at most two.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

JD_REQUIREMENT_COVERAGE_SCHEMA_VERSION = "jd_requirement_coverage_v1"
JD_REQUIREMENT_MATCH_FLOOR = 0.51
JD_REQUIREMENT_COVERAGE_MARGIN = 0.04
JD_REQUIREMENT_SIMILARITY = "bge_m3_dense_cosine_vs_skill_own_wording"
# Requirement similarity spreads and ranks strong candidates; it never lifts a competencies row whose
# target alignment is under this fraction of its slot's best eligible alignment (see calibration).
COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR = 0.55
JD_REQUIREMENT_SOLVER_PREFERENCE = "per_slot_first_pick_per_requirement_by_similarity_then_objective_v3"
# An optional slot with this fill rule (the executive summary's fourth claim) is filled after its
# section's required slots, only by a row that covers a requirement none of them covers.
JD_REQUIREMENT_GAP_FILL_RULE = "jd_requirement_gap_fill"
# The fourth claim of a partnerships summary is the leadership episode, so no gap fill decides it.
LEADERSHIP_FOURTH_CLAIM_RULE = "leadership_claim_takes_the_fourth"
JD_REQUIREMENT_GAP_FILL_POLICY = (
    "after_section_required_slots_unused_lane_and_root_uncovered_elevated_credential_else_"
    "uncovered_line_clearing_alignment_floor_vs_mean_required_claim_and_stating_a_result_v2"
)
# Candidate-row text a summary sentence built on the row can ground a credential in.
_CREDENTIAL_EVIDENCE_FIELDS: tuple[str, ...] = ("root_claim_text", "root_bundle_theme", "metric_text")

# A list needs at least this many items before its layout is trusted as the requirement list.
_MIN_LIST_ITEMS = 3
# A plain line or sentence needs this many words to read as a requirement rather than a label.
_MIN_PLAIN_REQUIREMENT_WORDS = 4
# Indentation (in spaces, tabs expanded to 4) that marks a list item under a flush-left heading.
_MIN_ITEM_INDENT = 2
# A plain line with more sentences than this is a narrative paragraph (an "about us" or role
# overview), not a requirement item.
_MAX_ITEM_SENTENCES = 2

_LIST_MARKER_RE = re.compile(
    r"^(?P<indent>[ ]*)"
    r"(?:[-*+•‣⁃∙·▪▫●◦■□–—➔➢]"
    r"|\(?\d{1,2}[.)]|\(?[a-z]\))"
    r"[ ]+(?P<body>\S.*)$"
)
_ALPHA_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(“])")


@dataclass(frozen=True)
class JdRequirementLine:
    """One requirement line of the JD, identified by a digest of its normalized text."""

    requirement_id: str
    ordinal: int
    text: str

    def as_dict(self) -> dict[str, Any]:
        return {"requirement_id": self.requirement_id, "ordinal": self.ordinal, "text": self.text}


@dataclass(frozen=True)
class JdRequirementExtraction:
    mode: str
    lines: tuple[JdRequirementLine, ...]


@dataclass(frozen=True)
class RequirementCoverage:
    """Which skills cover which requirement lines, with the evidence for each decision."""

    lines: tuple[JdRequirementLine, ...]
    best_similarity: Mapping[str, float]
    best_skill_id: Mapping[str, str]
    matchable_ids: frozenset[str]
    covering: Mapping[str, tuple[tuple[str, float], ...]]
    skill_requirements: Mapping[str, Mapping[str, float]]
    skill_relevance: Mapping[str, float]
    match_floor: float
    coverage_margin: float


def _clean(text: str) -> str:
    return " ".join(str(text or "").split())


def _word_count(text: str) -> int:
    return len(_ALPHA_WORD_RE.findall(text))


def _is_heading(text: str) -> bool:
    return _clean(text).endswith(":")


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT_RE.split(_clean(text)) if part.strip()]


def _requirement_id(text: str) -> str:
    return "jdreq:" + hashlib.sha256(_clean(text).casefold().encode("utf-8")).hexdigest()[:12]


def _bulleted_items(raw_lines: Sequence[str]) -> list[str]:
    """Marker-led list items; a deeper-indented line right after an item continues it."""
    items: list[list[str]] = []
    current: list[str] | None = None
    current_indent = -1
    for raw in raw_lines:
        line = raw.expandtabs(4).rstrip()
        if not line.strip():
            current = None
            continue
        match = _LIST_MARKER_RE.match(line)
        if match:
            current = [match.group("body")]
            items.append(current)
            current_indent = len(match.group("indent"))
            continue
        indent = len(line) - len(line.lstrip())
        if current is not None and indent > current_indent:
            current.append(line.strip())
            continue
        current = None
    out = [_clean(" ".join(parts)) for parts in items]
    return [item for item in out if _word_count(item) >= 1 and not _is_heading(item)]


def _indented_items(raw_lines: Sequence[str]) -> list[str]:
    """Lines indented under flush-left headings (list layout without markers)."""
    nonempty = [raw.expandtabs(4).rstrip() for raw in raw_lines if raw.strip()]
    if not nonempty:
        return []
    indents = [len(line) - len(line.lstrip()) for line in nonempty]
    base = min(indents)
    items = [
        _clean(line)
        for line, indent in zip(nonempty, indents)
        if indent >= base + _MIN_ITEM_INDENT and _word_count(line) >= 1 and not _is_heading(line)
    ]
    return items if len(items) < len(nonempty) else []


def extract_jd_requirement_lines(jd_text: str) -> JdRequirementExtraction:
    """Requirement lines of a JD, read from its layout (no vocabulary, no company-specific rules).

    Tiers, first that yields at least three items wins: marker-led list items; indented list items;
    plain lines of one or two sentences (longer lines are narrative such as an "about us" paragraph);
    otherwise every sentence. Headings (text ending with a colon) are never requirements. Lines are
    de-duplicated by normalized text and keep their first position.
    """
    raw_lines = str(jd_text or "").splitlines()
    mode = ""
    items: list[str] = []
    bullets = _bulleted_items(raw_lines)
    if len(bullets) >= _MIN_LIST_ITEMS:
        mode, items = "bulleted", bullets
    else:
        indented = _indented_items(raw_lines)
        if len(indented) >= _MIN_LIST_ITEMS:
            mode, items = "indented", indented
        else:
            plain = [
                _clean(raw)
                for raw in raw_lines
                if raw.strip() and not _is_heading(raw) and _word_count(raw) >= _MIN_PLAIN_REQUIREMENT_WORDS
            ]
            line_items = [line for line in plain if len(_sentences(line)) <= _MAX_ITEM_SENTENCES]
            if len(line_items) >= _MIN_LIST_ITEMS:
                mode, items = "line_items", line_items
            else:
                mode = "sentences"
                items = [
                    sentence
                    for line in plain
                    for sentence in _sentences(line)
                    if _word_count(sentence) >= _MIN_PLAIN_REQUIREMENT_WORDS
                ]
    lines: list[JdRequirementLine] = []
    seen: set[str] = set()
    for text in items:
        requirement_id = _requirement_id(text)
        if requirement_id in seen:
            continue
        seen.add(requirement_id)
        lines.append(JdRequirementLine(requirement_id=requirement_id, ordinal=len(lines) + 1, text=text))
    return JdRequirementExtraction(mode=mode if lines else "none", lines=tuple(lines))


def skill_own_text(label: Any, description: Any) -> str:
    """A skill's own wording: its label, then its description unless the description restates it."""
    head = " ".join(str(label or "").split())
    body = " ".join(str(description or "").split())
    if not body:
        return head
    if not head or body.lower().startswith(head.lower()):
        return body
    return f"{head}. {body}"


def load_skill_own_texts(conn: sqlite3.Connection, skill_ids: Sequence[str]) -> dict[str, str]:
    """Each externally eligible skill's own wording (``skill_own_text``) keyed by skill id.

    Read-only, from the graph's skill nodes. A skill the graph does not mark externally eligible, or
    with no wording, is absent from the result (it gets no requirement similarity).
    """
    wanted = sorted({str(skill_id) for skill_id in skill_ids if str(skill_id)})
    texts: dict[str, str] = {}
    for start in range(0, len(wanted), 500):
        chunk = wanted[start : start + 500]
        rows = conn.execute(
            "SELECT node_id, label, description FROM graph_nodes "
            "WHERE node_type = 'skill' AND COALESCE(external_eligible, 0) = 1 "
            f"AND node_id IN ({','.join('?' * len(chunk))}) ORDER BY node_id",
            chunk,
        ).fetchall()
        for node_id, label, description in rows:
            if text := skill_own_text(label, description):
                texts[str(node_id)] = text
    return texts


def _unit(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(math.fsum(float(v) * float(v) for v in vector))
    return [float(v) / norm for v in vector] if norm > 0.0 else [0.0 for _ in vector]


def assign_requirement_coverage(
    lines: Sequence[JdRequirementLine],
    line_vectors: Sequence[Sequence[float]],
    skill_vectors: Mapping[str, Sequence[float]],
    *,
    match_floor: float = JD_REQUIREMENT_MATCH_FLOOR,
    coverage_margin: float = JD_REQUIREMENT_COVERAGE_MARGIN,
) -> RequirementCoverage:
    """Score every skill against every requirement line and mark coverage.

    Similarities are rounded to 6 decimals before any comparison, and ties break on skill id, so the
    result does not depend on the order skills or vectors arrive in.
    """
    import numpy as np

    if len(lines) != len(line_vectors):
        raise ValueError("one vector per requirement line is required")
    skills = sorted(skill_vectors)
    by_line: dict[str, dict[str, float]] = {line.requirement_id: {} for line in lines}
    if lines and skills:
        queries = np.array([_unit(vec) for vec in line_vectors], dtype=np.float64)
        matrix = np.array([_unit(skill_vectors[skill]) for skill in skills], dtype=np.float64)
        sims = queries @ matrix.T
        for i, line in enumerate(lines):
            by_line[line.requirement_id] = {
                skill: round(float(sims[i, j]), 6) for j, skill in enumerate(skills)
            }
    best_similarity: dict[str, float] = {}
    best_skill_id: dict[str, str] = {}
    covering: dict[str, tuple[tuple[str, float], ...]] = {}
    matchable: set[str] = set()
    skill_requirements: dict[str, dict[str, float]] = {}
    for line in lines:
        scores = by_line[line.requirement_id]
        ranked = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))
        best = ranked[0][1] if ranked else 0.0
        best_similarity[line.requirement_id] = best
        best_skill_id[line.requirement_id] = ranked[0][0] if ranked else ""
        if not ranked or best < match_floor:
            covering[line.requirement_id] = ()
            continue
        matchable.add(line.requirement_id)
        threshold = max(float(match_floor), round(best - float(coverage_margin), 6))
        covered = tuple((skill, sim) for skill, sim in ranked if sim >= threshold)
        covering[line.requirement_id] = covered
        for skill, sim in covered:
            skill_requirements.setdefault(skill, {})[line.requirement_id] = sim
    skill_relevance = {
        skill: max(
            (by_line[requirement_id][skill] for requirement_id in matchable),
            default=0.0,
        )
        for skill in skills
    }
    return RequirementCoverage(
        lines=tuple(lines),
        best_similarity=best_similarity,
        best_skill_id=best_skill_id,
        matchable_ids=frozenset(matchable),
        covering=covering,
        skill_requirements={skill: dict(sorted(reqs.items())) for skill, reqs in skill_requirements.items()},
        skill_relevance=skill_relevance,
        match_floor=float(match_floor),
        coverage_margin=float(coverage_margin),
    )


def annotate_requirement_rows(
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_sections: Mapping[str, str],
    coverage: RequirementCoverage,
    *,
    section_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """Copy each skill's requirement coverage onto one section's candidate rows.

    ``jd_requirement_ids`` / ``jd_requirement_similarities`` name the lines the skill covers;
    ``jd_requirement_similarity`` records the skill's best similarity to any matchable line (for the
    receipts; the solver ranks on the similarity to the line a pick would cover). Other sections are
    returned unchanged.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for slot_id, rows in candidate_sets.items():
        if slot_sections.get(slot_id) != section_id:
            out[slot_id] = [dict(row) for row in rows]
            continue
        annotated: list[dict[str, Any]] = []
        for raw in rows:
            row = dict(raw)
            skill_id = str(row.get("skill_id") or "")
            covered = coverage.skill_requirements.get(skill_id) or {}
            row["jd_requirement_ids"] = sorted(covered)
            row["jd_requirement_similarities"] = {req: float(covered[req]) for req in sorted(covered)}
            row["jd_requirement_similarity"] = float(coverage.skill_relevance.get(skill_id, 0.0))
            annotated.append(row)
        out[slot_id] = annotated
    return out


def credential_ids_named_by_row(row: Mapping[str, Any], credential_ids: Sequence[str]) -> list[str]:
    """The credentials (of ``credential_ids``) that a candidate row's evidence names.

    The evidence is the role episode's claim text and theme plus the row's metric text, matched with
    the same surface markers the executive-summary credential gate reads in the display text, so a
    row that names a credential is one a summary sentence can ground that credential in.
    """
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        EXECUTIVE_SUMMARY_CREDENTIAL_SURFACE_MARKERS,
    )

    text = " ".join(str(row.get(field) or "") for field in _CREDENTIAL_EVIDENCE_FIELDS).lower()
    named: list[str] = []
    for credential_id in credential_ids:
        markers = EXECUTIVE_SUMMARY_CREDENTIAL_SURFACE_MARKERS.get(str(credential_id), ())
        if any(re.search(rf"\b{re.escape(marker)}\b", text) for marker in markers):
            named.append(str(credential_id))
    return named


def requirement_coverage_receipt(
    *,
    status: str,
    reason: str,
    extraction: JdRequirementExtraction | None,
    coverage: RequirementCoverage | None = None,
    model_manifest_tag: str = "",
    pool_skill_ids: Sequence[str] = (),
    skills_without_vectors: Sequence[str] = (),
) -> dict[str, Any]:
    """Plan-level record of the requirement lines and how skills cover them (before allocation)."""
    lines = list(extraction.lines) if extraction is not None else []
    receipt: dict[str, Any] = {
        "schema_version": JD_REQUIREMENT_COVERAGE_SCHEMA_VERSION,
        "status": status,
        "reason": reason,
        "extraction_mode": extraction.mode if extraction is not None else "none",
        "rule": {
            "similarity": JD_REQUIREMENT_SIMILARITY,
            "match_floor": JD_REQUIREMENT_MATCH_FLOOR if coverage is None else coverage.match_floor,
            "coverage_margin": JD_REQUIREMENT_COVERAGE_MARGIN if coverage is None else coverage.coverage_margin,
            "solver_preference": JD_REQUIREMENT_SOLVER_PREFERENCE,
            "competitive_alignment_floor": COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR,
        },
        "model_manifest_tag": model_manifest_tag,
        "pool_skill_count": len(set(pool_skill_ids)),
        "skills_without_vectors": sorted(set(skills_without_vectors)),
        "line_count": len(lines),
    }
    rows: list[dict[str, Any]] = []
    for line in lines:
        row = line.as_dict()
        if coverage is not None:
            row["best_similarity"] = float(coverage.best_similarity.get(line.requirement_id, 0.0))
            row["best_skill_id"] = coverage.best_skill_id.get(line.requirement_id, "")
            row["matchable"] = line.requirement_id in coverage.matchable_ids
            row["covering_skills"] = [
                {"skill_id": skill, "similarity": float(sim)}
                for skill, sim in coverage.covering.get(line.requirement_id, ())
            ]
        rows.append(row)
    receipt["requirement_lines"] = rows
    if coverage is not None:
        receipt["matchable_line_count"] = len(coverage.matchable_ids)
        receipt["unmatched_requirement_ids"] = sorted(
            line.requirement_id for line in lines if line.requirement_id not in coverage.matchable_ids
        )
        receipt["covering_skill_count"] = len(coverage.skill_requirements)
    return receipt


def _record_section_picks(
    receipt: Mapping[str, Any],
    assignments: Sequence[Mapping[str, Any]],
    *,
    section_id: str,
    pick_fields: Sequence[str],
) -> dict[str, Any]:
    out = dict(receipt)
    picks = sorted(
        (
            {
                "claim_unit_id": str(row.get("claim_unit_id") or ""),
                "skill_id": str(row.get("skill_id") or ""),
                **{field: str(row.get(field) or "") for field in pick_fields},
                "jd_requirement_ids": list(row.get("jd_requirement_ids") or ()),
                "jd_requirement_similarity": float(row.get("jd_requirement_similarity") or 0.0),
                "jd_requirement_decision": dict(row.get("jd_requirement_decision") or {}),
            }
            for row in assignments
            if isinstance(row, Mapping) and str(row.get("section_id") or "") == section_id
        ),
        key=lambda pick: pick["claim_unit_id"],
    )
    picked_by_line: dict[str, list[str]] = {}
    for pick in picks:
        for requirement_id in pick["jd_requirement_ids"]:
            picked_by_line.setdefault(requirement_id, []).append(pick["skill_id"])
    lines = []
    for row in receipt.get("requirement_lines") or []:
        line = dict(row)
        line["picked_skill_ids"] = sorted(picked_by_line.get(str(line.get("requirement_id") or ""), []))
        lines.append(line)
    out["requirement_lines"] = lines
    out["picks"] = picks
    covered = {requirement_id for requirement_id, skills in picked_by_line.items() if skills}
    matchable = [line for line in lines if line.get("matchable")]
    out["covered_line_count"] = len(covered)
    out["uncovered_matchable_requirement_ids"] = sorted(
        str(line.get("requirement_id") or "") for line in matchable if str(line.get("requirement_id") or "") not in covered
    )
    return out


def _unmet_requirements(receipt: Mapping[str, Any], assignments: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The matchable lines the summary leaves uncovered, each with the other sections that pick a skill covering it."""
    summary = receipt["executive_summary"]
    covering: dict[str, set[str]] = {}
    for line in [*(receipt.get("requirement_lines") or ()), *(summary.get("requirement_lines") or ())]:
        covering.setdefault(str(line.get("requirement_id") or ""), set()).update(
            str(skill.get("skill_id") or "") for skill in line.get("covering_skills") or ()
        )
    text = {str(line.get("requirement_id") or ""): str(line.get("text") or "") for line in summary["requirement_lines"]}
    return [
        {
            "requirement_id": requirement_id,
            "text": text.get(requirement_id, ""),
            "covered_by_sections": sorted(
                {
                    str(row.get("section_id") or "")
                    for row in assignments
                    if str(row.get("section_id") or "") != "executive_summary"
                    and str(row.get("skill_id") or "") in covering.get(requirement_id, ())
                }
            ),
        }
        for requirement_id in summary["uncovered_matchable_requirement_ids"]
    ]


def record_requirement_coverage_picks(
    receipt: Mapping[str, Any],
    assignments: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Add the allocated picks and the lines they cover to the coverage receipt.

    The plan-level receipt records the competencies terms; its ``executive_summary`` block records
    the summary's claims, including the gap-fill claim's decision, and each line they leave unmet
    with the sections whose picks cover it (an empty list: no section does).
    """
    out = _record_section_picks(receipt, assignments, section_id="competencies", pick_fields=("competency_bundle_id",))
    summary = receipt.get("executive_summary")
    if isinstance(summary, Mapping):
        out["executive_summary"] = _record_section_picks(
            summary, assignments, section_id="executive_summary", pick_fields=("root_id", "employer_lane")
        )
        out["executive_summary"]["unmet_requirements"] = _unmet_requirements(out, assignments)
    return out


__all__ = [
    "COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR",
    "JD_REQUIREMENT_COVERAGE_MARGIN",
    "JD_REQUIREMENT_COVERAGE_SCHEMA_VERSION",
    "JD_REQUIREMENT_GAP_FILL_POLICY",
    "JD_REQUIREMENT_GAP_FILL_RULE",
    "LEADERSHIP_FOURTH_CLAIM_RULE",
    "JD_REQUIREMENT_MATCH_FLOOR",
    "JD_REQUIREMENT_SOLVER_PREFERENCE",
    "JdRequirementExtraction",
    "JdRequirementLine",
    "RequirementCoverage",
    "annotate_requirement_rows",
    "assign_requirement_coverage",
    "credential_ids_named_by_row",
    "extract_jd_requirement_lines",
    "load_skill_own_texts",
    "skill_own_text",
    "record_requirement_coverage_picks",
    "requirement_coverage_receipt",
]
