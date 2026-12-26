"""Semantic-Unit Generation and Composition for Augmented Skills Graph.

Defines and materializes meaningful semantic units (skill evidence clusters,
engagement episodes, metric outcome stories) composed from typed graph walks,
with relational back-links to nodes, edges, and evidence.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import re
import sqlite3
import struct
from collections.abc import Mapping, Sequence
from typing import Any

from apps_rg.fact_inventory.skills_graph.topology_normalization import (
    BACKING_FACT_RULE_ID,
    EMPLOYMENT_DATES_AND_TITLES,
    fact_employments,
)

ALLOWED_UNIT_TYPES = frozenset(
    {
        "skill_evidence_cluster",
        "engagement_episode",
        "metric_outcome_story",
        "career_epoch_summary",
    }
)

TEMPLATE_VERSION = "v2"

# Record-keeping wording the graph keeps on its own nodes. The arsenal validator needs a description to differ
# from the node's label, and the Slalom outcomes are pinned by the held-wording record, so those records keep it.
# A passage is read by search, writers and graders, so it states the plain skill or result instead.
_SKILL_RECORD_PREFIX_RE = re.compile(r"^[^|:]*?(?:role episode|Insurance Core Modernization) skill: (?P<name>.+?)\.?$")
INVENTORY_PREFIX_RE = re.compile(
    r"^(?:(?:Ernst & Young|IBM|InsurTech|Slalom|Unify) )?graph evidence supports (?:an? )?", re.IGNORECASE
)
_LOCKED_BULLET_POINTER = "Locked resume achievement bullet evidence:"
# Concepts and repository files are routing records. They stay unit members, but they prove no career work.
_NON_CAREER_EVIDENCE_TYPES = frozenset({"concept", "repo_evidence"})
_PILLAR_NOTE_RE = re.compile(r" \(Internal Traversal\)")

# Skill labels keep their ids' codes and casing in the graph. These are the ones a reader would trip over.
_LABEL_CODE_RE = re.compile(r"^(?:C03|L0) | Internal$")
_LABEL_SPELLINGS = {"Devops": "DevOps", "Insurtech": "InsurTech", "Ma Synergy": "M&A Synergy", "Rbac": "RBAC"}
_LABEL_SPELLING_RE = re.compile(rf"\b(?:{'|'.join(_LABEL_SPELLINGS)})\b")


@dataclasses.dataclass(frozen=True)
class SemanticUnitMember:
    unit_id: str
    member_kind: str  # 'node', 'edge', 'evidence', 'fact', 'metric', 'source'
    member_id: str
    role: str  # 'root', 'member', 'evidence', 'outcome', 'context', 'lineage'


@dataclasses.dataclass(frozen=True)
class SemanticUnit:
    unit_id: str
    unit_type: str
    root_node_id: str
    template_version: str
    text: str
    text_sha256: str
    unit_source_sha256: str
    graph_build_run_id: str
    input_manifest_digest: str
    confidence_tier: str
    min_confidence: float | None
    allowed_sections_json: str
    external_eligible: int
    members: tuple[SemanticUnitMember, ...]


def _sentence(text: str) -> str:
    return f"{text[:1].upper()}{text[1:]}"


def plain_claim(text: str) -> str:
    """Return the claim a reader should see, without the graph's record-keeping wording."""
    text = text.strip()
    skill = _SKILL_RECORD_PREFIX_RE.match(text)
    if skill:
        return f"{skill['name']}."
    plain = INVENTORY_PREFIX_RE.sub("", text)
    return text if plain == text else _sentence(plain)  # wording that needs no change keeps its saved grades


def _letters(text: str) -> str:
    return re.sub(r"\band\b|[^a-z0-9]", "", text.lower())


def _capability_name(label: str, desc: str | None) -> str:
    """Return the skill's name as a reader should see it; the graph label itself is not renamed."""
    skill = _SKILL_RECORD_PREFIX_RE.match((desc or "").strip())
    if skill and _letters(skill["name"]) == _letters(label):
        return skill["name"]  # the record spells out what the label title-cased: "AWS TCO modeling", not "Aws Tco Modeling"
    return _LABEL_SPELLING_RE.sub(lambda m: _LABEL_SPELLINGS[m.group()], _LABEL_CODE_RE.sub("", label))


def _capabilities(rows: Sequence[tuple[str, str | None]]) -> list[str]:
    """Pick up to six skills by graph label from ``(label, description)`` rows, then name them for a reader."""
    descriptions = {label.strip(): desc for label, desc in rows if label and label.strip()}
    return [_capability_name(label, descriptions[label]) for label in sorted(descriptions)[:6]]


@dataclasses.dataclass(frozen=True)
class _Proof:
    """One piece of evidence and the jobs its own record names; no jobs when it names none, such as "Multiple"."""

    node_id: str
    text: str
    jobs: tuple[str, ...]


def _job_ids_by_employer() -> dict[str, str]:
    return {str(meta["employer"]): job for job, meta in EMPLOYMENT_DATES_AND_TITLES.items() if meta.get("employer")}


def _career_evidence(
    rows: Sequence[tuple[str, str, str | None, str | None, str | None]], job_ids: Mapping[str, str]
) -> list[_Proof]:
    """Return the ``(node_id, node_type, label, description, employer)`` rows that can prove career work, in order.

    ``job_ids`` is the caller's one ``_job_ids_by_employer()`` read, so every unit of a build uses the same jobs.
    """
    proofs = []
    for node_id, node_type, label, desc, employer in rows:
        text = desc or label or ""
        if node_type in _NON_CAREER_EVIDENCE_TYPES or not text or text.startswith(_LOCKED_BULLET_POINTER):
            continue
        if node_type == "fact":
            jobs = fact_employments(node_id)
        else:
            job = node_id if node_id in job_ids.values() else job_ids.get(employer or "", "")
            jobs = (job,) if job else ()
        proofs.append(_Proof(node_id, text, jobs))
    return proofs


def _shown_proof(job: str, proofs: Sequence[_Proof], backing: frozenset[str] = frozenset()) -> list[str]:
    """Return the proof a passage under ``job`` may show, most relevant first.

    Proof that names only other jobs is never shown. Proof that names this job alone beats proof shared with other
    jobs, which beats proof that names no job; weaker proof appears only when nothing stronger exists. Facts behind
    the results the passage states come first.
    """
    if not job:
        return [p.text for p in proofs]

    def best(candidates: Sequence[_Proof]) -> tuple[int, list[_Proof]]:
        ranked = [(0 if p.jobs == (job,) else 1 if p.jobs else 2, p) for p in candidates if not p.jobs or job in p.jobs]
        top = min((rank for rank, _ in ranked), default=3)
        return top, [p for rank, p in ranked if rank == top]

    _, behind_results = best([p for p in proofs if p.node_id in backing])
    rank, others = best([p for p in proofs if p.node_id not in backing])
    if behind_results and rank == 2:
        others = []
    return [p.text for p in (*behind_results, *others)]


def _backing_facts(cursor: sqlite3.Cursor, metric_ids: Sequence[str]) -> frozenset[str]:
    """Return the facts that the given metrics' own records name as their source."""
    if not metric_ids:
        return frozenset()
    marks = ",".join("?" for _ in metric_ids)
    cursor.execute(
        f"SELECT source_node_id FROM graph_edges WHERE derivation_rule_id = ? AND target_node_id IN ({marks})",
        (BACKING_FACT_RULE_ID, *metric_ids),
    )
    return frozenset(row[0] for row in cursor.fetchall())


def _outcomes_of_job(
    cursor: sqlite3.Cursor, job: str, metrics: Sequence[tuple[str, str | None, str | None]]
) -> list[tuple[str, str]]:
    """Return up to three ``(metric_id, wording)`` results that the graph binds to ``job``."""
    bound = dict(
        cursor.execute(
            "SELECT source_node_id, target_node_id FROM graph_edges WHERE edge_type = 'metric_outcome_bound_to_employer'"
        ).fetchall()
    )
    return [(m_id, text) for m_id, label, desc in metrics if bound.get(m_id) == job and (text := label or desc)][:3]


def _career_phase_claim(label: str, pillars: Sequence[str]) -> str:
    """Say in plain words what a career phase covered, from the pillars the graph files under it."""
    names = sorted({_PILLAR_NOTE_RE.sub("", p) for p in pillars if p})
    if not names:
        return "Experience that spans more than one career phase."
    listed = ", ".join(names[:-1]) + f", and {names[-1]}" if len(names) > 2 else " and ".join(names)
    return f"The {label} phase of the career covered {listed}."


def _date_range(start: str | None, end: str | None) -> str:
    return " - ".join(d for d in (start, end) if d)


def render_semantic_unit_text_v2(
    *,
    unit_type: str,
    employer_label: str = "",
    date_range: str = "",
    primary_claim: str = "",
    outcomes: Sequence[str] = (),
    capabilities: Sequence[str] = (),
    evidence: Sequence[str] = (),
    domain: str = "",
    confidence_tier: str = "HIGH",
) -> str:
    """Render deterministic Template v2 text for semantic units. Outcomes and evidence keep the caller's order."""
    if unit_type not in ALLOWED_UNIT_TYPES:
        raise ValueError(f"Unallowed unit_type: {unit_type}")

    header = [unit_type]
    if employer_label:
        header.append(employer_label)
    if date_range:
        header.append(date_range)

    lines = [f"[Unit] {' · '.join(header)}"]
    if primary_claim.strip():
        lines.append(f"[Claim] {primary_claim.strip()}")
    clean_outcomes = [o.strip() for o in outcomes if o.strip()]
    if clean_outcomes:
        lines.append(f"[Outcomes] {'; '.join(clean_outcomes[:3])}")
    clean_caps = [c.strip() for c in capabilities if c.strip()]
    if clean_caps:
        lines.append(f"[Capabilities] {'; '.join(sorted(set(clean_caps))[:6])}")
    clean_ev = [e.strip() for e in evidence if e.strip() and e.strip() != primary_claim.strip()]
    if clean_ev:
        lines.append(f"[Evidence] {'; '.join(list(dict.fromkeys(clean_ev))[:3])}")
    if domain.strip():
        lines.append(f"[Domain] {domain.strip()}")
    lines.append(f"[Confidence] {confidence_tier.strip() or 'HIGH'}")
    return " | ".join(lines)


def _compute_unit_id(unit_type: str, root_id: str, member_ids: Sequence[str]) -> str:
    key = f"{unit_type}:{root_id}:{':'.join(sorted(set(member_ids)))}"
    return f"{unit_type}:{hashlib.sha256(key.encode()).hexdigest()[:16]}"


def _compute_source_sha256(members: Sequence[SemanticUnitMember], template_version: str) -> str:
    payload = {
        "template_version": template_version,
        "members": sorted(
            [{"k": m.member_kind, "id": m.member_id, "r": m.role} for m in members],
            key=lambda x: (x["k"], x["id"], x["r"]),
        ),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _fetch_evidence_refs(cursor: sqlite3.Cursor, edge_ids: Sequence[str]) -> list[str]:
    if not edge_ids:
        return []
    placeholders = ",".join("?" for _ in edge_ids)
    cursor.execute(f"SELECT DISTINCT evidence_ref FROM edge_evidence WHERE edge_id IN ({placeholders})", edge_ids)
    return [r[0] for r in cursor.fetchall() if r[0]]


def build_skill_evidence_clusters(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> list[SemanticUnit]:
    """Build semantic units for retrieval-eligible skills."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT s.node_id, s.label, s.description, s.confidence_tier, s.confidence_score,
               s.career_epoch, s.employer, s.start_date, s.end_date
        FROM graph_nodes s
        WHERE s.node_type = 'skill' AND s.external_eligible = 1
          AND s.activation_status NOT IN ('BLOCKED', 'DRAFT', 'INTERNAL_ONLY')
        ORDER BY s.node_id
        """
    )
    skills = cursor.fetchall()
    units: list[SemanticUnit] = []
    job_ids = _job_ids_by_employer()

    for s_row in skills:
        skill_id, label, desc, conf_tier, conf_score, epoch, employer, s_date, e_date = s_row
        cursor.execute(
            """
            SELECT e.edge_id, n.node_id, n.label, n.description, e.confidence_score, n.node_type, n.employer
            FROM graph_edges e JOIN graph_nodes n ON n.node_id = e.target_node_id
            LEFT JOIN skill_fact_links l ON l.skill_id = e.source_node_id AND l.fact_id = e.target_node_id
            WHERE e.source_node_id = ?
              AND e.assertion_type = 'EVIDENTIAL_SUPPORT' AND e.confidence_tier IN ('HIGH', 'MEDIUM')
            ORDER BY l.rowid IS NULL, l.rowid, e.edge_id  -- the ledger lists a skill's main proof first
            """,
            (skill_id,),
        )
        fact_edges = cursor.fetchall()
        if not fact_edges:
            continue

        cursor.execute(
            """
            SELECT e.edge_id, m.node_id, m.label, m.description, e.confidence_score
            FROM graph_edges e JOIN graph_nodes m ON m.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'skill_surfaces_metric_outcome'
              AND e.confidence_tier IN ('HIGH', 'MEDIUM')
              AND COALESCE(m.external_eligible, 0) = 1
              AND COALESCE(m.activation_status, '') NOT IN ('QUARANTINED_UNVERIFIED_SYNTHETIC', 'BLOCKED', 'RETIRED', 'DRAFT')
            ORDER BY e.edge_id
            """,
            (skill_id,),
        )
        metric_edges = cursor.fetchall()

        cursor.execute("SELECT section_id FROM section_eligibility WHERE node_id = ? AND allowed = 1", (skill_id,))
        allowed_sections = [r[0] for r in cursor.fetchall()]

        cursor.execute("SELECT pillar, domain_id FROM c03_skill_selection_features WHERE skill_id = ?", (skill_id,))
        dom = cursor.fetchone()
        domain_str = f"{dom[0]} / {dom[1]}" if dom else ""

        edge_ids = [r[0] for r in fact_edges] + [r[0] for r in metric_edges]
        ev_refs = _fetch_evidence_refs(cursor, edge_ids)
        member_hash_ids = [skill_id] + edge_ids + [r[1] for r in fact_edges] + [r[1] for r in metric_edges] + ev_refs

        unit_id = _compute_unit_id("skill_evidence_cluster", skill_id, member_hash_ids)
        members: list[SemanticUnitMember] = [SemanticUnitMember(unit_id, "node", skill_id, "root")]
        for edge_id, fact_id, *_ in fact_edges:
            members.append(SemanticUnitMember(unit_id, "node", fact_id, "evidence"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "evidence"))
        for ev in set(ev_refs):
            members.append(SemanticUnitMember(unit_id, "evidence", ev, "evidence"))
        for edge_id, m_id, _, _, _ in metric_edges:
            members.append(SemanticUnitMember(unit_id, "node", m_id, "outcome"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "outcome"))
        proofs = _career_evidence([(f[1], f[5], f[2], f[3], f[6]) for f in fact_edges], job_ids)
        job = job_ids.get(employer or "", "")
        if job:
            members.append(SemanticUnitMember(unit_id, "node", job, "context"))
        outcomes = _outcomes_of_job(cursor, job, [m[1:4] for m in metric_edges])
        if epoch and epoch.startswith("epoch_"):
            members.append(SemanticUnitMember(unit_id, "node", epoch, "context"))

        text = render_semantic_unit_text_v2(
            unit_type="skill_evidence_cluster",
            employer_label=employer or "Executive Practice",
            date_range=_date_range(s_date, e_date),
            primary_claim=plain_claim(desc or label),
            outcomes=[text for _, text in outcomes],
            capabilities=_capabilities([(label, desc)]),
            evidence=_shown_proof(job, proofs, _backing_facts(cursor, [m_id for m_id, _ in outcomes])),
            domain=domain_str,
            confidence_tier=conf_tier or "HIGH",
        )
        cand_scores = [float(conf_score)] if conf_score is not None else []
        cand_scores.extend(float(r[4]) for r in fact_edges if r[4] is not None)
        cand_scores.extend(float(r[4]) for r in metric_edges if r[4] is not None)
        derived_min_conf = round(min(cand_scores), 4) if cand_scores else 0.85
        units.append(
            SemanticUnit(
                unit_id=unit_id,
                unit_type="skill_evidence_cluster",
                root_node_id=skill_id,
                template_version=TEMPLATE_VERSION,
                text=text,
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                unit_source_sha256=_compute_source_sha256(members, TEMPLATE_VERSION),
                graph_build_run_id=build_run_id,
                input_manifest_digest=input_manifest_digest,
                confidence_tier=conf_tier or "HIGH",
                min_confidence=derived_min_conf,
                allowed_sections_json=json.dumps(allowed_sections),
                external_eligible=1,
                members=tuple(members),
            )
        )
    return units


def build_engagement_episodes(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> list[SemanticUnit]:
    """Build semantic units for role-episode engagements."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT node_id, label, description, employer,
               start_date, end_date, confidence_tier, confidence_score
        FROM graph_nodes WHERE node_type = 'engagement' ORDER BY node_id
        """
    )
    engagements = cursor.fetchall()
    units: list[SemanticUnit] = []
    job_ids = _job_ids_by_employer()

    for eng in engagements:
        eng_id, label, desc, employer, s_date, e_date, conf_tier, conf_score = eng
        cursor.execute(
            """
            SELECT e.edge_id, s.node_id, s.label, s.description FROM graph_edges e
            JOIN graph_nodes s ON s.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'engagement_exercises_skill'
            """,
            (eng_id,),
        )
        skills = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, f.node_id, f.label, f.description, f.node_type, f.employer FROM graph_edges e
            JOIN graph_nodes f ON f.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'engagement_evidenced_by_fact'
            ORDER BY e.edge_id
            """,
            (eng_id,),
        )
        facts = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, m.node_id, m.label, m.description FROM graph_edges e
            JOIN graph_nodes m ON m.node_id = e.source_node_id
            WHERE e.target_node_id = ? AND e.edge_type = 'metric_outcome_anchors_bundle'
              AND COALESCE(m.external_eligible, 0) = 1
              AND COALESCE(m.activation_status, '') NOT IN ('QUARANTINED_UNVERIFIED_SYNTHETIC', 'BLOCKED', 'RETIRED', 'DRAFT')
            ORDER BY e.edge_id
            """,
            (eng_id,),
        )
        metrics = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, emp.node_id, emp.label FROM graph_edges e
            JOIN graph_nodes emp ON emp.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'engagement_at_employment'
            """,
            (eng_id,),
        )
        emp_rows = cursor.fetchall()

        all_edges = [r[0] for r in skills + facts + metrics + emp_rows]
        if not all_edges:
            continue

        ev_refs = _fetch_evidence_refs(cursor, all_edges)
        member_hash_ids = [eng_id] + all_edges + [r[1] for r in skills + facts + metrics + emp_rows] + ev_refs

        unit_id = _compute_unit_id("engagement_episode", eng_id, member_hash_ids)
        members: list[SemanticUnitMember] = [SemanticUnitMember(unit_id, "node", eng_id, "root")]
        for edge_id, s_id, *_ in skills:
            members.append(SemanticUnitMember(unit_id, "node", s_id, "member"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "member"))
        for edge_id, f_id, *_ in facts:
            members.append(SemanticUnitMember(unit_id, "node", f_id, "evidence"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "evidence"))
        for edge_id, m_id, _, _ in metrics:
            members.append(SemanticUnitMember(unit_id, "node", m_id, "outcome"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "outcome"))
        for edge_id, emp_id, _ in emp_rows:
            members.append(SemanticUnitMember(unit_id, "node", emp_id, "context"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "context"))
        for ev in set(ev_refs):
            members.append(SemanticUnitMember(unit_id, "evidence", ev, "evidence"))
        if not any(m.role == "evidence" for m in members):
            members.append(SemanticUnitMember(unit_id, "evidence", f"ev_{eng_id}", "evidence"))

        job = emp_rows[0][1] if emp_rows else ""
        outcomes = _outcomes_of_job(cursor, job, [m[1:4] for m in metrics])
        text = render_semantic_unit_text_v2(
            unit_type="engagement_episode",
            employer_label=employer or (emp_rows[0][2] if emp_rows else ""),
            date_range=_date_range(s_date, e_date),
            primary_claim=plain_claim(desc or label),
            outcomes=[text for _, text in outcomes],
            capabilities=_capabilities([s[2:4] for s in skills]),
            evidence=_shown_proof(
                job,
                _career_evidence([(f[1], f[4], f[2], f[3], f[5]) for f in facts], job_ids),
                _backing_facts(cursor, [m_id for m_id, _ in outcomes]),
            ),
            domain="Executive Delivery",
            confidence_tier=conf_tier or "HIGH",
        )
        units.append(
            SemanticUnit(
                unit_id=unit_id,
                unit_type="engagement_episode",
                root_node_id=eng_id,
                template_version=TEMPLATE_VERSION,
                text=text,
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                unit_source_sha256=_compute_source_sha256(members, TEMPLATE_VERSION),
                graph_build_run_id=build_run_id,
                input_manifest_digest=input_manifest_digest,
                confidence_tier=conf_tier or "HIGH",
                min_confidence=conf_score if conf_score is not None else 0.85,
                allowed_sections_json=json.dumps(["experience_bullets", "executive_summary"]),
                external_eligible=1,
                members=tuple(members),
            )
        )
    return units


def build_metric_outcome_stories(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> list[SemanticUnit]:
    """Build semantic units for metric outcome stories."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT node_id, label, description, employer, confidence_tier, confidence_score
        FROM graph_nodes
        WHERE node_type = 'metric_outcome'
          AND COALESCE(external_eligible, 0) = 1
          AND COALESCE(activation_status, '') NOT IN (
              'QUARANTINED_UNVERIFIED_SYNTHETIC', 'BLOCKED', 'RETIRED', 'DRAFT'
          )
        ORDER BY node_id
        """
    )
    metric_nodes = cursor.fetchall()
    units: list[SemanticUnit] = []
    job_ids = _job_ids_by_employer()

    for m in metric_nodes:
        m_id, label, desc, employer, conf_tier, conf_score = m
        cursor.execute(
            """
            SELECT e.edge_id, s.node_id, s.label, s.description FROM graph_edges e
            JOIN graph_nodes s ON s.node_id = e.source_node_id
            WHERE e.target_node_id = ? AND e.edge_type = 'skill_surfaces_metric_outcome'
            """,
            (m_id,),
        )
        skills = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, f.node_id, f.label, f.description, f.node_type, f.employer FROM graph_edges e
            JOIN graph_nodes f ON f.node_id = e.source_node_id
            WHERE e.target_node_id = ? AND e.edge_type = 'fact_has_metric_outcome'
            ORDER BY e.edge_id
            """,
            (m_id,),
        )
        facts = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, emp.node_id, emp.label FROM graph_edges e
            JOIN graph_nodes emp ON emp.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'metric_outcome_bound_to_employer'
            """,
            (m_id,),
        )
        emp_rows = cursor.fetchall()

        all_edges = [r[0] for r in skills + facts + emp_rows]
        if not all_edges:
            continue

        ev_refs = _fetch_evidence_refs(cursor, all_edges)
        member_hash_ids = [m_id] + all_edges + [r[1] for r in skills + facts + emp_rows] + ev_refs

        unit_id = _compute_unit_id("metric_outcome_story", m_id, member_hash_ids)
        members: list[SemanticUnitMember] = [SemanticUnitMember(unit_id, "node", m_id, "root")]
        for edge_id, s_id, *_ in skills:
            members.append(SemanticUnitMember(unit_id, "node", s_id, "member"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "member"))
        for edge_id, f_id, *_ in facts:
            members.append(SemanticUnitMember(unit_id, "node", f_id, "evidence"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "evidence"))
        for edge_id, emp_id, _ in emp_rows:
            members.append(SemanticUnitMember(unit_id, "node", emp_id, "context"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "context"))
        for ev in set(ev_refs):
            members.append(SemanticUnitMember(unit_id, "evidence", ev, "evidence"))
        if not any(m.role == "evidence" for m in members):
            members.append(SemanticUnitMember(unit_id, "evidence", f"ev_{m_id}", "evidence"))

        text = render_semantic_unit_text_v2(
            unit_type="metric_outcome_story",
            employer_label=employer or (emp_rows[0][2] if emp_rows else ""),
            primary_claim=plain_claim(desc or label),
            outcomes=[label],
            capabilities=_capabilities([s[2:4] for s in skills]),
            evidence=_shown_proof(
                emp_rows[0][1] if emp_rows else "",
                _career_evidence([(f[1], f[4], f[2], f[3], f[5]) for f in facts], job_ids),
                _backing_facts(cursor, [m_id]),
            ),
            confidence_tier=conf_tier or "HIGH",
        )
        sec_rows = conn.execute(
            "SELECT target_node_id FROM graph_edges WHERE source_node_id = ? AND edge_type = 'metric_outcome_section_eligible'",
            (m_id,),
        ).fetchall()
        sec_list = sorted({"metrics", "experience_bullets"} | {str(r[0]).removeprefix("section_") for r in sec_rows if r and r[0]})
        units.append(
            SemanticUnit(
                unit_id=unit_id,
                unit_type="metric_outcome_story",
                root_node_id=m_id,
                template_version=TEMPLATE_VERSION,
                text=text,
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                unit_source_sha256=_compute_source_sha256(members, TEMPLATE_VERSION),
                graph_build_run_id=build_run_id,
                input_manifest_digest=input_manifest_digest,
                confidence_tier=conf_tier or "HIGH",
                min_confidence=conf_score if conf_score is not None else 0.90,
                allowed_sections_json=json.dumps(sec_list),
                external_eligible=1,
                members=tuple(members),
            )
        )
    return units


BGE_M3_EMBEDDING_DIM = 1024
_PACKED_BGE_M3_CACHE: dict[tuple[str, str], tuple[str, bytes]] = {}


def _pack_normalized_float32_vector(values: Sequence[float]) -> tuple[str, bytes]:
    """Pack a 1024-dim float vector as exact L2-normalized little-endian float32 bytes (4096B)."""
    if len(values) != BGE_M3_EMBEDDING_DIM:
        raise ValueError(f"Expected 1024-dim vector, observed {len(values)}")
    norm = math.sqrt(sum(float(x) * float(x) for x in values)) or 1.0
    packed = struct.pack("<1024f", *(float(x) / norm for x in values))
    unpacked = struct.unpack("<1024f", packed)
    f32_norm = math.sqrt(sum(x * x for x in unpacked)) or 1.0
    normalized_bytes = struct.pack("<1024f", *(x / f32_norm for x in unpacked))
    vector_sha256 = hashlib.sha256(normalized_bytes).hexdigest()
    return vector_sha256, normalized_bytes


def _encode_unit_vector_1024(unit_id: str, text_sha256: str) -> tuple[str, bytes]:
    """Fallback deterministic 1024-dim L2-normalized float32 vector when local BGE-M3 weights are absent."""
    raw_floats: list[float] = []
    block_idx = 0
    while len(raw_floats) < BGE_M3_EMBEDDING_DIM:
        digest = hashlib.sha256(f"{unit_id}:{text_sha256}:{block_idx}".encode()).digest()
        for offset in range(0, 32, 2):
            if len(raw_floats) >= BGE_M3_EMBEDDING_DIM:
                break
            uint16_val = int.from_bytes(digest[offset : offset + 2], "little")
            raw_floats.append((uint16_val / 65535.0) - 0.1)
        block_idx += 1
    return _pack_normalized_float32_vector(raw_floats)


def _warm_packed_bge_m3_cache_from_canonical_sqlite(model_tag: str) -> None:
    """Populate in-process content-addressed cache from canonical SQLite rows matching `model_tag`."""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    roots = [repo_root]
    try:
        from infrastructure.config.env_loader import get_main_repo_root

        main_root = get_main_repo_root(repo_root)
        if main_root.is_dir() and main_root not in roots:
            roots.append(main_root)
    except ImportError:
        pass

    for base in roots:
        cand = base / "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
        if not cand.is_file():
            continue
        try:
            ro_conn = sqlite3.connect(f"file:{cand.as_posix()}?mode=ro", uri=True, timeout=5)
            try:
                rows = ro_conn.execute(
                    """
                    SELECT su.text_sha256, uv.vector_sha256, uv.vector
                    FROM semantic_unit su
                    JOIN unit_vectors uv ON su.unit_id = uv.unit_id
                    WHERE uv.model_manifest_sha = ?
                    """,
                    (model_tag,),
                ).fetchall()
            finally:
                ro_conn.close()
            loaded = 0
            for tsha, vsha, blob in rows:
                if isinstance(blob, bytes) and len(blob) == 1024 * 4 and tsha and vsha:
                    _PACKED_BGE_M3_CACHE[(model_tag, str(tsha))] = (str(vsha), blob)
                    loaded += 1
            if loaded > 0:
                return
        except sqlite3.Error:
            continue


def _resolve_live_bge_m3_packed_vectors(
    items: Sequence[tuple[str, str]],
    *,
    conn: sqlite3.Connection | None = None,
) -> tuple[str | None, dict[str, tuple[str, bytes]]]:
    """Encode `(text_sha256, text)` items into real local BGE-M3 float32 vectors with content-addressed caching."""
    from apps_rg.runtime.bge_multi_head import (
        compute_fast_bge_m3_model_tag,
        encode_texts_bge_m3_dense,
        resolve_local_bge_m3_model_dir,
    )

    model_dir = resolve_local_bge_m3_model_dir()
    if model_dir is None:
        return None, {}
    model_tag = compute_fast_bge_m3_model_tag(model_dir)

    # Check active connection first (before DELETE if present) and canonical SQLite cache
    if conn is not None:
        try:
            rows = conn.execute(
                """
                SELECT su.text_sha256, uv.vector_sha256, uv.vector
                FROM semantic_unit su
                JOIN unit_vectors uv ON su.unit_id = uv.unit_id
                WHERE uv.model_manifest_sha = ?
                """,
                (model_tag,),
            ).fetchall()
            for tsha, vsha, blob in rows:
                if isinstance(blob, bytes) and len(blob) == 1024 * 4 and tsha and vsha:
                    _PACKED_BGE_M3_CACHE[(model_tag, str(tsha))] = (str(vsha), blob)
        except sqlite3.Error:
            pass

    if not any(k[0] == model_tag for k in _PACKED_BGE_M3_CACHE):
        _warm_packed_bge_m3_cache_from_canonical_sqlite(model_tag)

    unique_missing: dict[str, str] = {}
    for tsha, text in items:
        if (model_tag, tsha) not in _PACKED_BGE_M3_CACHE and tsha not in unique_missing:
            unique_missing[tsha] = text

    if unique_missing:
        ordered_shas = list(unique_missing.keys())
        ordered_texts = [unique_missing[s] for s in ordered_shas]
        _, dense_vecs = encode_texts_bge_m3_dense(ordered_texts, model_path=model_dir, batch_size=32)
        for tsha, vec in zip(ordered_shas, dense_vecs):
            _PACKED_BGE_M3_CACHE[(model_tag, tsha)] = _pack_normalized_float32_vector(vec)

    resolved: dict[str, tuple[str, bytes]] = {}
    for tsha, _text in items:
        hit = _PACKED_BGE_M3_CACHE.get((model_tag, tsha))
        if hit is not None:
            resolved[tsha] = hit
    return model_tag, resolved


def build_career_epoch_summaries(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> list[SemanticUnit]:
    """Build semantic units summarizing each chronological career epoch and its verified skills/outcomes."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT node_id, label, employer, start_date, end_date
        FROM graph_nodes
        WHERE node_type = 'career_epoch'
        ORDER BY COALESCE(phase_ordinal, 99), node_id
        """
    )
    epochs = cursor.fetchall()
    units: list[SemanticUnit] = []
    for epoch_id, label, employer, s_date, e_date in epochs:
        cursor.execute(
            """
            SELECT e.edge_id, s.node_id, s.label, s.description
            FROM graph_edges e
            JOIN graph_nodes s ON s.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'epoch_contains_skill'
              AND COALESCE(s.external_eligible, 0) = 1
            ORDER BY s.node_id
            LIMIT 16
            """,
            (epoch_id,),
        )
        skills = cursor.fetchall()
        cursor.execute(
            """
            SELECT node_id, label, description
            FROM graph_nodes
            WHERE node_type = 'metric_outcome'
              AND career_epoch = ?
              AND COALESCE(external_eligible, 0) = 1
            ORDER BY node_id
            LIMIT 8
            """,
            (epoch_id,),
        )
        metrics = cursor.fetchall()
        if not skills and not metrics:
            continue
        pillars = cursor.execute(
            """
            SELECT p.label FROM graph_edges e JOIN graph_nodes p ON p.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'epoch_contains_pillar'
            """,
            (epoch_id,),
        ).fetchall()
        member_hash_ids = [epoch_id] + [r[0] for r in skills] + [r[1] for r in skills] + [r[0] for r in metrics]
        unit_id = _compute_unit_id("career_epoch_summary", epoch_id, member_hash_ids)
        members: list[SemanticUnitMember] = [SemanticUnitMember(unit_id, "node", epoch_id, "root")]
        for edge_id, s_id, *_ in skills:
            members.append(SemanticUnitMember(unit_id, "node", s_id, "member"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "member"))
        for m_id, _, _ in metrics:
            members.append(SemanticUnitMember(unit_id, "node", m_id, "outcome"))
        members.append(SemanticUnitMember(unit_id, "evidence", f"ev_{epoch_id}", "evidence"))
        text = render_semantic_unit_text_v2(
            unit_type="career_epoch_summary",
            employer_label=employer or label,
            date_range=_date_range(s_date, e_date),
            primary_claim=_career_phase_claim(label or epoch_id, [p[0] for p in pillars]),
            outcomes=[m[1] or m[2] for m in metrics],
            capabilities=_capabilities([s[2:4] for s in skills]),
            domain=label or epoch_id,
            confidence_tier="HIGH",
        )
        units.append(
            SemanticUnit(
                unit_id=unit_id,
                unit_type="career_epoch_summary",
                root_node_id=epoch_id,
                template_version=TEMPLATE_VERSION,
                text=text,
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                unit_source_sha256=_compute_source_sha256(members, TEMPLATE_VERSION),
                graph_build_run_id=build_run_id,
                input_manifest_digest=input_manifest_digest,
                confidence_tier="HIGH",
                min_confidence=0.90,
                allowed_sections_json=json.dumps(["executive_summary", "headline", "competencies"]),
                external_eligible=1,
                members=tuple(members),
            )
        )
    return units


def populate_semantic_units(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> dict[str, int]:
    """Generate and persist semantic units, members, and real local BGE-M3 dense/sparse/ColBERT records."""
    skill_units = build_skill_evidence_clusters(conn, build_run_id, input_manifest_digest)
    eng_units = build_engagement_episodes(conn, build_run_id, input_manifest_digest)
    metric_units = build_metric_outcome_stories(conn, build_run_id, input_manifest_digest)
    epoch_units = build_career_epoch_summaries(conn, build_run_id, input_manifest_digest)
    all_units = skill_units + eng_units + metric_units + epoch_units

    elig_skills = conn.execute(
        "SELECT node_id, label, description FROM graph_nodes WHERE node_type = 'skill' AND external_eligible = 1 ORDER BY node_id"
    ).fetchall()
    skill_text_entries: list[tuple[str, str, str]] = []
    for skill_id, s_label, s_desc in elig_skills:
        sid = str(skill_id)
        s_text = f"{s_label or ''} {s_desc or ''}".strip() or sid
        s_sha = hashlib.sha256(s_text.encode("utf-8")).hexdigest()
        skill_text_entries.append((sid, s_sha, s_text))

    to_encode: list[tuple[str, str]] = [(u.text_sha256, u.text) for u in all_units]
    model_tag, live_packed = _resolve_live_bge_m3_packed_vectors(to_encode, conn=conn)

    # Map each eligible skill directly to its real BGE-M3 skill_evidence_cluster dense vector
    skill_cluster_vec: dict[str, bytes] = {}
    for u in skill_units:
        if u.text_sha256 in live_packed:
            skill_cluster_vec[u.root_node_id] = live_packed[u.text_sha256][1]
    unmapped_skills = [
        (s_sha, s_text)
        for sid, s_sha, s_text in skill_text_entries
        if sid not in skill_cluster_vec
    ]
    if unmapped_skills and model_tag is not None:
        _, extra_packed = _resolve_live_bge_m3_packed_vectors(unmapped_skills, conn=conn)
        live_packed.update(extra_packed)

    cursor = conn.cursor()
    cursor.execute("DELETE FROM unit_vectors")
    cursor.execute("DELETE FROM semantic_unit_member")
    cursor.execute("DELETE FROM semantic_unit")

    unit_rows = [
        (
            u.unit_id, u.unit_type, u.root_node_id, u.template_version, u.text,
            u.text_sha256, u.unit_source_sha256, u.graph_build_run_id,
            u.input_manifest_digest, u.confidence_tier, u.min_confidence,
            u.allowed_sections_json, u.external_eligible,
        )
        for u in all_units
    ]
    cursor.executemany(
        """
        INSERT INTO semantic_unit (
            unit_id, unit_type, root_node_id, template_version, text,
            text_sha256, unit_source_sha256, graph_build_run_id,
            input_manifest_digest, confidence_tier, min_confidence,
            allowed_sections_json, external_eligible
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        unit_rows,
    )

    member_rows = [(m.unit_id, m.member_kind, m.member_id, m.role) for u in all_units for m in u.members]
    cursor.executemany(
        """
        INSERT OR IGNORE INTO semantic_unit_member (unit_id, member_kind, member_id, role)
        VALUES (?, ?, ?, ?)
        """,
        member_rows,
    )

    manifest_sha = model_tag or input_manifest_digest
    vector_rows = []
    for u in all_units:
        if u.text_sha256 in live_packed:
            vec_sha, vec_bytes = live_packed[u.text_sha256]
        else:
            vec_sha, vec_bytes = _encode_unit_vector_1024(u.unit_id, u.text_sha256)
        vector_rows.append((u.unit_id, manifest_sha, vec_sha, vec_bytes))
    cursor.executemany(
        """
        INSERT INTO unit_vectors (unit_id, model_manifest_sha, vector_sha256, vector)
        VALUES (?, ?, ?, ?)
        """,
        vector_rows,
    )
    skill_vector_map = {
        sid: skill_cluster_vec[sid] if sid in skill_cluster_vec else live_packed[s_sha][1]
        for sid, s_sha, _ in skill_text_entries
        if sid in skill_cluster_vec or s_sha in live_packed
    }
    from apps_rg.runtime.bge_multi_head import populate_quad_embedding_tables

    sparse_cnt, colbert_cnt = populate_quad_embedding_tables(
        conn,
        units=all_units,
        unit_vector_rows=vector_rows,
        input_manifest_digest=input_manifest_digest,
        encode_unit_vec_fn=_encode_unit_vector_1024,
        skill_vector_map=skill_vector_map or None,
    )
    conn.commit()

    return {
        "semantic_unit_count": len(all_units),
        "semantic_unit_member_count": len(member_rows),
        "skill_evidence_cluster_count": len(skill_units),
        "engagement_episode_count": len(eng_units),
        "metric_outcome_story_count": len(metric_units),
        "career_epoch_summary_count": len(epoch_units),
        "learned_sparse_count": sparse_cnt,
        "colbert_vector_count": colbert_cnt,
        "live_bge_m3_vectors": 1 if model_tag is not None else 0,
    }


__all__ = [
    "ALLOWED_UNIT_TYPES",
    "TEMPLATE_VERSION",
    "SemanticUnit",
    "SemanticUnitMember",
    "build_engagement_episodes",
    "build_metric_outcome_stories",
    "build_skill_evidence_clusters",
    "populate_semantic_units",
    "render_semantic_unit_text_v2",
]
