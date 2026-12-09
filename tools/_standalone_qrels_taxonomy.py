"""Auto-synced standalone two-layer QRELS diagnostic taxonomy fallback."""

from __future__ import annotations

import re
from typing import Any, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "ee0beee54e76073612aa30dc9a60c51df146738834d5cf1daf2c1f88c9eb1a86"

SCORE_BAND_HOTKEYS: dict[int, tuple[str, ...]] = {2: ("q", "w", "e"), 1: ("q", "w", "e", "r"), 0: ("q", "w", "e", "r")}

_RAW_CANONICAL_SPECS: tuple[tuple[str, int, str, float, str], ...] = (
    ("MISSING_SCOPE", 2, "q", 0.60, "Right topic or entity, but misses a required scope constraint, condition, or causal hop."),
    ("MISSING_PROOF", 2, "w", 0.70, "Right claim direction, but lacks concrete metrics, SOW/KPI proof, or verbatim quote."),
    ("IMPRECISE_BOUNDARY", 2, "e", 0.65, "Substantive partial evidence with blurred role/era, ratification status, or counterweight."),
    ("ADJACENT_SUBTOPIC", 1, "q", 1.00, "Shares broad entity, program, or motif without answering the specific prompt."),
    ("ERA_OR_ROLE_TRANSFER", 1, "w", 0.90, "Related capability or motif drawn from a different company, meeting phase, or chapter era."),
    ("STRUCTURAL_STUB", 1, "e", 1.15, "Bare skill, topology edge, or structural shell without standalone substance."),
    ("RAW_FRAGMENT_OR_SURFACE", 1, "r", 0.85, "Wrong target surface, raw speech fragment, or editorial summary where scene voice is needed."),
    ("WRONG_ENTITY_OR_SCOPE", 0, "q", 1.60, "Different company, workstream charter, or memoir timeline/person than requested."),
    ("KEYWORD_TRAP", 0, "w", 1.85, "Superficial lexical word overlap on an unrelated engagement, meeting, or scene."),
    ("OUT_OF_SCOPE_QUERY", 0, "e", 1.25, "Unanswerable prompt asking for facts outside the repository corpus."),
    ("GUARDRAIL_OR_INELIGIBLE", 0, "r", 1.50, "Policy-restricted record, superseded attendance noise, or prohibited causal leap."),
)

CANONICAL_QRELS_TAG_SPECS: tuple[dict[str, Any], ...] = tuple(
    {"canonical_id": c, "score": s, "hotkey": k, "severity_alpha": a, "description": d} for c, s, k, a, d in _RAW_CANONICAL_SPECS
)
CANONICAL_TAG_IDS: tuple[str, ...] = tuple(s["canonical_id"] for s in CANONICAL_QRELS_TAG_SPECS)
CANONICAL_SPEC_BY_ID: dict[str, dict[str, Any]] = {s["canonical_id"]: dict(s) for s in CANONICAL_QRELS_TAG_SPECS}
CANONICAL_SCORE_BY_ID: dict[str, int] = {s["canonical_id"]: int(s["score"]) for s in CANONICAL_QRELS_TAG_SPECS}
CANONICAL_ALPHA_BY_ID: dict[str, float] = {s["canonical_id"]: float(s["severity_alpha"]) for s in CANONICAL_QRELS_TAG_SPECS}
_RAW_PROJECT_META: dict[str, tuple[str, str, str]] = {
    "agents-resume": ("Agents · Resume", "Resume Evidence", "Search resume query, claim, or employer..."),
    "agents-outreach": ("Agents · Outreach", "Executive Outreach", "Search prospect bottleneck, proof, or metric..."),
    "die": ("DIE", "Decision Intelligence", "Search query, claim, meeting, or workstream..."),
    "long-goodbye": ("Long Goodbye", "Manuscript Graph", "Search query, scene, motif, or chapter..."),
}

_RAW_PROJECT_TAGS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "agents-resume": (
        ("Missing Scope", "Proves part of the requirement, not all of it", "INSUFFICIENT_EVIDENCE"),
        ("Missing Proof", "Right work, no concrete result or metric", "INSUFFICIENT_EVIDENCE"),
        ("Unclear Ownership", "Right work, unclear the candidate owned it", "WRONG_EMPLOYER"),
        ("Adjacent Work", "Same area, proves a different requirement", "INSUFFICIENT_EVIDENCE"),
        ("Older or Indirect", "Related skill, dated or indirect experience", "WRONG_EMPLOYER"),
        ("Generic Stub", "Skill name only, no specifics", "BOILERPLATE_STUB"),
        ("Surface Mismatch", "Fits another surface (resume vs outreach)", "SECTION_MISMATCH"),
        ("Different Work", "Unrelated discipline or problem", "WRONG_EMPLOYER"),
        ("Keyword Trap", "Shares words with the requirement, different work", "LEXICAL_CONFOUNDER_TRAP"),
        ("Not in Career Record", "Candidate has no record of this requirement", "INSUFFICIENT_EVIDENCE"),
        ("Policy Restricted", "Held or clearance-ineligible record", "POLICY_RESTRICTED"),
    ),
    "agents-outreach": (
        ("Partial Bottleneck Fit", "Relevant work, misses prospect bottleneck fit", "INSUFFICIENT_EVIDENCE"),
        ("Missing Outcome Metric", "Right capability, lacks quantified outcome proof", "INSUFFICIENT_EVIDENCE"),
        ("Narrow Role Scope", "Scale or executive ownership narrower than need", "SECTION_MISMATCH"),
        ("Adjacent Capability", "Related domain, weak lever for cold outreach", "INSUFFICIENT_EVIDENCE"),
        ("Distant Context", "Dated or tangential role, indirect transfer", "SECTION_MISMATCH"),
        ("Generic Bio Stub", "Bare title or broad bio without specific hook", "BOILERPLATE_STUB"),
        ("Internal Audit Phrasing", "Reads like resume bullet, not outreach proof", "SECTION_MISMATCH"),
        ("No Bottleneck Fit", "Unrelated discipline or wrong prospect problem", "SECTION_MISMATCH"),
        ("Buzzword Overlap Trap", "Shared buzzwords without real operating match", "LEXICAL_CONFOUNDER_TRAP"),
        ("Out-of-Scope Prospect", "Prospect need outside career proof corpus", "INSUFFICIENT_EVIDENCE"),
        ("Confidential or Restricted", "Client-confidential or restricted record", "POLICY_RESTRICTED"),
    ),
    "die": (
        ("Missing Scope", "Right workstream, misses owner/date/condition", "MISSING_SCOPE"),
        ("Missing Proof", "Right claim, lacks concrete SOW/KPI proof", "MISSING_PROOF"),
        ("Unratified Proposal", "Open proposal, not ratified decision", "IMPRECISE_BOUNDARY"),
        ("Adjacent Workstream", "Same program, different decision topic", "ADJACENT_SUBTOPIC"),
        ("Other Meeting", "Related context from different cadence/phase", "ERA_OR_ROLE_TRANSFER"),
        ("Bare Graph Edge", "Bare topology edge or entity stub only", "STRUCTURAL_STUB"),
        ("Speech Fragment", "Raw utterance lacking standalone context", "RAW_FRAGMENT_OR_SURFACE"),
        ("Wrong Workstream", "Different charter, system, or stakeholder", "WRONG_ENTITY_OR_SCOPE"),
        ("Keyword Trap", "Shared terms in unrelated meeting/news", "KEYWORD_TRAP"),
        ("Out-of-Scope Query", "Prompt absent from DIE corpus", "OUT_OF_SCOPE_QUERY"),
        ("Stale / Noise", "Superseded snapshot or attendance stub", "GUARDRAIL_OR_INELIGIBLE"),
    ),
    "long-goodbye": (
        ("Missing Arc/Hop", "Right scene, misses required causal hop", "QUARANTINED_OR_UNGROUNDED_SOURCE"),
        ("Missing Quote/Date", "Right claim, lacks verbatim quote/locator", "QUARANTINED_OR_UNGROUNDED_SOURCE"),
        ("Counterweight/Voice", "Misses counterweight or blurs voice", "PERSPECTIVE_MISATTRIBUTION"),
        ("Theme Only", "Broad motif without specific scene", "BARE_STRUCTURAL_STUB"),
        ("Other Chapter/Era", "Related motif in different chapter/year", "CHRONOLOGY_MISMATCH"),
        ("Structural Stub", "Bare phase/bridge/legacy node shell", "BARE_STRUCTURAL_STUB"),
        ("Voice Blur", "Editorial summary where scene voice needed", "PERSPECTIVE_MISATTRIBUTION"),
        ("Wrong Epoch/Scene", "Wrong chapter, person, or timeline", "CHRONOLOGY_MISMATCH"),
        ("Keyword Trap", "Shared words in unrelated scene/edge", "LEXICAL_CONFOUNDER_TRAP"),
        ("Out-of-Scope Query", "Prompt outside manuscript archive", "QUARANTINED_OR_UNGROUNDED_SOURCE"),
        ("Causal Leap", "Prohibited clinical leap or quarantined source", "PROHIBITED_CAUSAL_LEAP"),
    ),
}

_RAW_RUBRIC_CARDS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "agents-resume": (
        ("3", "3 · Proves It", "Shows the candidate doing what the job requirement asks, with a concrete result. Any employer counts."),
        ("2", "2 · Partly Proves (Keys Q · W · E)", "Right kind of work, but covers only part of the requirement, lacks a result, or ownership is unclear."),
        ("1", "1 · Related Only (Keys Q · W · E · R)", "Same area, older or indirect experience, or a bare skill name; does not show the candidate doing this."),
        ("0", "0 · Unrelated (Keys Q · W · E · R)", "Different work, shared words only, no record of this requirement, or a policy-restricted record."),
    ),
    "agents-outreach": (
        ("3", "3 · Transferable Bottleneck Proof", "Directly proves how the candidate solved this exact type of prospect bottleneck with concrete mechanism and quantified outcome (cross-company transfer expected)."),
        ("2", "2 · Partial Transfer (Keys Q · W · E)", "Strong related capability lacking exact bottleneck fit, quantified outcome proof, or executive scale."),
        ("1", "1 · Weak Context (Keys Q · W · E · R)", "Adjacent capability, distant context, generic bio stub, or internal resume phrasing unsuitable for outreach."),
        ("0", "0 · No Bottleneck Fit (Keys Q · W · E · R)", "Unrelated problem, superficial buzzword overlap, out-of-scope prospect ask, or confidential record."),
    ),
    "die": (
        ("3", "3 · Ratified Answer + Proof", "Directly answers the decision or workstream query with named owner, date, and concrete SOW/KPI grounding."),
        ("2", "2 · Partial Support (Keys Q · W · E)", "Right workstream claim missing owner/date/condition, concrete KPI proof, or still an unratified proposal."),
        ("1", "1 · Background Signal (Keys Q · W · E · R)", "Adjacent program topic, other meeting cadence, bare graph topology edge, or raw speech fragment."),
        ("0", "0 · Off-Charter or Trap (Keys Q · W · E · R)", "Wrong workstream/stakeholder, lexical keyword trap, out-of-scope query, or superseded/attendance noise."),
    ),
    "long-goodbye": (
        ("3", "3 · Grounded Scene + Dual Truth", "Directly resolves the narrative query with verbatim scene/quote grounding, accurate epoch, and intact voice/counterweight."),
        ("2", "2 · Partial Narrative Match (Keys Q · W · E)", "Right scene or mechanism missing a required causal hop, verbatim quote/locator, or counterweight/voice boundary."),
        ("1", "1 · Thematic Background (Keys Q · W · E · R)", "Broad motif only, related chapter/era, bare phase/bridge node shell, or editorial summary lacking scene voice."),
        ("0", "0 · Wrong Epoch or Guardrail (Keys Q · W · E · R)", "Wrong chapter/person, shared-word trap, out-of-archive prompt, or prohibited clinical/causal leap."),
    ),
}

PROJECT_LAYER2_BINDINGS: dict[str, dict[str, Any]] = {
    pid: {
        "project_id": pid, "repo_label": lbl, "default_surface_label": surf, "search_placeholder": ph,
        "tags": {cid: {"tag": t, "brief": b, "native_tag_id": n} for cid, (t, b, n) in zip(CANONICAL_TAG_IDS, _RAW_PROJECT_TAGS[pid])},
        "rubric_cards": tuple({"score": s, "title": ti, "body": bo} for s, ti, bo in _RAW_RUBRIC_CARDS[pid]),
    }
    for pid, (lbl, surf, ph) in _RAW_PROJECT_META.items()
}

_PROJECT_ALIASES: dict[str, str] = {
    "agents": "agents-resume", "agent": "agents-resume", "agents-resume": "agents-resume", "agents_resume": "agents-resume",
    "agents resume": "agents-resume", "resume-engine": "agents-resume", "resume_graph_engine": "agents-resume",
    "agents-outreach": "agents-outreach", "agents_outreach": "agents-outreach", "agents outreach": "agents-outreach",
    "outreach-engine": "agents-outreach", "outreach_engine": "agents-outreach", "die": "die",
    "decision-intelligence-engine": "die", "decision_intelligence_engine": "die", "decision intelligence": "die",
    "long-goodbye": "long-goodbye", "long_goodbye": "long-goodbye", "long goodbye": "long-goodbye", "lg": "long-goodbye",
}
_OUTREACH_PATH_TOKENS: tuple[str, ...] = ("/agents/", "agents_outreach", "outreach_hitl_qrels", "outreach_qrels", "outreach_blind_pool")

def _match_taxonomy_queue_path(low_p: str) -> str:
    if "decision-intelligence-engine" in low_p or "/die/" in low_p:
        return "die"
    if "long-goodbye" in low_p or "bge_m3" in low_p:
        return "long-goodbye"
    if "outreach" in low_p and any(tok in low_p for tok in _OUTREACH_PATH_TOKENS):
        return "agents-outreach"
    return "agents-resume"

def normalize_taxonomy_project_id(raw_project: str | None = None, queue_path: str | None = None) -> str:
    """Resolve project token or queue path to canonical 'agents-resume', 'agents-outreach', 'die', or 'long-goodbye'."""
    low_p = str(queue_path).replace("\\", "/").lower() if queue_path and str(queue_path).strip() else ""
    if raw_project and str(raw_project).strip():
        tok = str(raw_project).strip().lower()
        slug = re.sub(r"[^a-z0-9]+", "-", tok).strip("-")
        if slug in ("agents", "agent") and "outreach" in low_p:
            return "agents-outreach"
        resolved = _PROJECT_ALIASES.get(tok) or _PROJECT_ALIASES.get(slug)
        if resolved:
            return resolved
    return _match_taxonomy_queue_path(low_p) if low_p else "agents-resume"

def _build_global_alias_index() -> dict[str, str]:
    idx: dict[str, str] = {}
    for spec in CANONICAL_QRELS_TAG_SPECS:
        cid = spec["canonical_id"]
        idx[cid.lower()] = idx[cid.lower().replace("_", " ")] = cid
    for proj_spec in PROJECT_LAYER2_BINDINGS.values():
        for cid, t_spec in proj_spec["tags"].items():
            idx[str(t_spec["tag"]).strip().lower()] = cid
            idx.setdefault(str(t_spec["native_tag_id"]).strip().lower(), cid)
    idx.update({
        "lexical_confounder_trap": "KEYWORD_TRAP", "boilerplate_stub": "STRUCTURAL_STUB", "bare_structural_stub": "STRUCTURAL_STUB",
        "section_mismatch": "RAW_FRAGMENT_OR_SURFACE", "policy_restricted": "GUARDRAIL_OR_INELIGIBLE", "prohibited_causal_leap": "GUARDRAIL_OR_INELIGIBLE",
        "chronology_mismatch": "WRONG_ENTITY_OR_SCOPE", "perspective_misattribution": "IMPRECISE_BOUNDARY", "quarantined_or_ungrounded_source": "MISSING_PROOF",
        "insufficient_evidence": "MISSING_PROOF", "out of scope query": "OUT_OF_SCOPE_QUERY", "out-of-scope": "OUT_OF_SCOPE_QUERY", "wrong employer": "WRONG_ENTITY_OR_SCOPE", "role/era blur": "IMPRECISE_BOUNDARY", "other role/era": "ERA_OR_ROLE_TRANSFER",
    })
    return idx

_GLOBAL_ALIAS_TO_CANONICAL: dict[str, str] = _build_global_alias_index()
_SCORE_TAG_DISAMBIG: dict[tuple[int, str], str] = {
    (2, "insufficient_evidence"): "MISSING_PROOF", (2, "quarantined_or_ungrounded_source"): "MISSING_PROOF",
    (1, "wrong_employer"): "ERA_OR_ROLE_TRANSFER", (1, "chronology_mismatch"): "ERA_OR_ROLE_TRANSFER",
    (1, "perspective_misattribution"): "RAW_FRAGMENT_OR_SURFACE", (0, "insufficient_evidence"): "OUT_OF_SCOPE_QUERY",
    (0, "quarantined_or_ungrounded_source"): "OUT_OF_SCOPE_QUERY",
}

def normalize_tag_to_canonical_id(raw_tag: str, *, project_id: str | None = None, score: int | None = None) -> str | None:
    cleaned = str(raw_tag or "").strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    for cid, spec in PROJECT_LAYER2_BINDINGS[normalize_taxonomy_project_id(project_id)]["tags"].items():
        if str(spec["tag"]).strip().lower() == low:
            return cid
    if score is not None and (score, low) in _SCORE_TAG_DISAMBIG:
        return _SCORE_TAG_DISAMBIG[(score, low)]
    return _GLOBAL_ALIAS_TO_CANONICAL.get(low)

def canonical_id_to_display_tag(canonical_id: str, project_id: str | None = None) -> str:
    entry = PROJECT_LAYER2_BINDINGS[normalize_taxonomy_project_id(project_id)]["tags"].get(canonical_id)
    return str(entry["tag"]) if entry else canonical_id

def canonical_id_to_native_rubric_tag(canonical_id: str, project_id: str | None = None) -> str:
    entry = PROJECT_LAYER2_BINDINGS[normalize_taxonomy_project_id(project_id)]["tags"].get(canonical_id)
    return str(entry["native_tag_id"]) if entry else canonical_id

def resolve_project_taxonomy(project_id: str | None = None, *, queue_path: str | None = None) -> dict[str, Any]:
    pid = normalize_taxonomy_project_id(project_id, queue_path=queue_path)
    proj = PROJECT_LAYER2_BINDINGS[pid]
    defs, by_score, pills = [], {"2": [], "1": [], "0": []}, []
    for base in CANONICAL_QRELS_TAG_SPECS:
        cid, score_int = base["canonical_id"], int(base["score"])
        l2 = proj["tags"][cid]
        item = {
            "canonical_id": cid, "tag": str(l2["tag"]), "score": score_int, "hotkey": str(base["hotkey"]),
            "brief": str(l2["brief"]), "severity_alpha": float(base["severity_alpha"]), "native_tag_id": str(l2["native_tag_id"]),
        }
        defs.append(item)
        by_score[str(score_int)].append(dict(item))
        pills.append(str(l2["tag"]))
    return {
        "project_id": pid, "repo_label": str(proj["repo_label"]), "default_surface_label": str(proj["default_surface_label"]),
        "search_placeholder": str(proj["search_placeholder"]), "oos_canonical_id": "OUT_OF_SCOPE_QUERY",
        "oos_tag": str(proj["tags"]["OUT_OF_SCOPE_QUERY"]["tag"]), "failure_taxonomy_pills": pills,
        "failure_tag_definitions": defs, "failure_taxonomy_by_score": by_score, "rubric_cards": [dict(c) for c in proj["rubric_cards"]],
    }

def normalize_and_filter_tags_for_score(
    raw_tags: Sequence[str] | None, grade: int | str | None, *, project_id: str | None = None, queue_path: str | None = None
) -> tuple[list[str], list[str]]:
    if not (isinstance(grade, int) and not isinstance(grade, bool) and grade in (0, 1, 2)):
        return [], []
    pid = normalize_taxonomy_project_id(project_id, queue_path=queue_path)
    display_out, canonical_out = [], []
    for raw in raw_tags or ():
        cid = normalize_tag_to_canonical_id(str(raw), project_id=pid, score=grade)
        if cid is not None and CANONICAL_SCORE_BY_ID.get(cid) == grade and cid not in canonical_out:
            canonical_out.append(cid)
            display_out.append(canonical_id_to_display_tag(cid, pid))
    return display_out, canonical_out
