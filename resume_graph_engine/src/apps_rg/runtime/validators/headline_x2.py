"""Deterministic X2 gates for headline runtime slice (Value-Prop Lead | X | Y)."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any

from apps_rg.runtime.reasoning.prompt_control_proof import reasoning_receipt_denies_quality_certification
from apps_rg.runtime.validators.executive_summary_x2 import (
    EM_DASH,
    FIRST_PERSON_PATTERN,
    INLINE_SOURCE_PATTERN,
    check_json_parse_valid,
    check_judge_rows_present,
    check_judge_schema_valid,
    check_target_title_inflation,
    copied_phrase_stated_in,
    has_jd_phrase_copy,
    required_judges_for_section,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    APPROVED_HEADLINE_SENIORITY_PREFIXES,
    HEADLINE_EXECUTIVE_ABSTRACTION_RE,
    HEADLINE_LEAD_MAX_WORDS,
    HEADLINE_LEAD_MIN_WORDS,
    HEADLINE_NO_HYPHEN_RULE,
    HEADLINE_PILLAR_MAX_WORDS,
    HEADLINE_PILLAR_MIN_WORDS,
    HEADLINE_PIPE_SEPARATORS,
    HEADLINE_SEGMENT_COUNT,
    headline_hyphenated_words,
    headline_words,
    HEADLINE_PILLAR_FRAME_WORDS,
    HEADLINE_PILLAR_GENERIC_ONLY_MIN_SUPPORTED_WORDS,
    HEADLINE_PILLAR_GROUNDING_EVIDENCE_FIELDS,
    INFLATED_HEADLINE_JOB_TITLE_RE,
    validate_headline_value_prop_segment1,
)
from apps_rg.runtime.contracts.stopword_vocab_ssot import HEADLINE_GROUNDING_FUNCTION_WORDS
from apps_rg.runtime.sections.section_product_shape_ssot import (
    HEADLINE_MAX_CHARS,
    HEADLINE_WORD_MAX,
    HEADLINE_WORD_MIN,
)

# Metrics and numeric proof patterns (headline must avoid all).
_METRIC_RE = re.compile(
    r"(\$\s*\d|\d+\s*%|%\d|\b\d{1,3}\s*m\b|\d+\s*→\s*\d+|\b99\.|\b\d{1,2}\.\d+\s*%)",
    re.IGNORECASE,
)

# Obvious ATS keyword-bag / stuffing patterns (deterministic reject; prefer false positives over stuffing).
_KEYWORD_STUFF_RE = re.compile(
    r"(?:\bai\s+ml\s+cloud\s+data\b|\bai\s+ml\s+cloud\b|\bdigital\s+transformation\b|"
    r"\binnovation\s+leadership\b|\btechnology\s+evangelist\b|\bthought\s+leader\b|\bai\s+evangelist\b|"
    r"\bstrategic\s+leader\b|\bvisionary\b|\bthought\s+leaders?\b|\bdigital\s+transformations?\b|"
    r"\binnovation\s+leaderships?\b|\btechnology\s+evangelists?\b|\bai\s+evangelists?\b)",
    re.IGNORECASE,
)

_SEGMENT_BANNED_FILLERS_RE = re.compile(
    r"(?:\bvisionary\b|\bthought\s+leader\b|\binnovation\s+leadership\b|\bdigital\s+transformation\b|"
    r"\bstrategic\s+leader\b|\bai\s+evangelist\b|\btechnology\s+evangelist\b)",
    re.IGNORECASE,
)

_EXTRA_HYPE_MARKERS_RE = re.compile(
    r"(?:\bFortune\s+500\b|\b10x\b|\b24x7\b|\b24/7\b)",
    re.IGNORECASE,
)

_VENDOR_OR_PRODUCT_TERM_RE = re.compile(
    r"(?:\bdatabricks\b|\blakehouse\b|\baws\b|\bamazon\s+web\s+services\b|\bazure\b|"
    r"\bgcp\b|\bgoogle\s+cloud\b|\bsnowflake\b|\bsalesforce\b|\bservicenow\b|"
    r"\bmulesoft\b|\bkafka\b|\bconfluent\b|\bkubernetes\b|\bk8s\b|\bterraform\b|"
    r"\bopenai\b|\banthropic\b|\bwatson\b|\bibm\b)",
    re.IGNORECASE,
)

_STANDALONE_VENDOR_ARCHITECTURE_RE = re.compile(
    r"(?:\bdatabricks\s+lakehouse\b|\baws\s+migration\s+factory\b|"
    r"\bazure\s+landing\s+zone\b|\bsnowflake\s+data\s+cloud\b|"
    r"\bwatson\s+studio\b)",
    re.IGNORECASE,
)

_EXECUTIVE_ABSTRACTION_RE = HEADLINE_EXECUTIVE_ABSTRACTION_RE

_PREFERRED_HEADLINE_ABSTRACTIONS: tuple[str, ...] = (
    "Enterprise AI Platforms", "Cloud Data Platforms", "Runtime Governance Architecture",
    "Partner AI Ecosystems", "Platform Commercialization", "Regulated AI Systems",
)

_HEADLINE_SCHEMA_KEYS = frozenset({
    "headline_line", "selected_fact_plan", "claim_ledger", "jd_alignment", "gap_notes", "change_log", "self_check",
})


def _model_jd_alignment_for_proof(parsed_output: dict[str, Any] | None) -> dict[str, Any] | None:
    """Prefer frozen ``raw_jd_alignment`` (pre-normalize model emission) for proof-boolean gates."""
    if not isinstance(parsed_output, dict):
        return None
    raw = parsed_output.get("raw_jd_alignment")
    if isinstance(raw, dict):
        return raw
    jd = parsed_output.get("jd_alignment")
    return jd if isinstance(jd, dict) else None


@dataclass
class X2GateResult:
    gate_id: str
    gate_type: str
    pass_: bool
    observed_value: Any
    threshold: Any
    failure_reason: str | None
    evidence_ref: str

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["pass"] = data.pop("pass_")
        return data


def _ledger_fact_ids(claim_ledger: list[Any]) -> set[str]:
    ids: set[str] = set()
    for claim in claim_ledger or []:
        if not isinstance(claim, dict):
            continue
        for fid in claim.get("source_fact_ids") or []:
            ids.add(str(fid).split("_metric_")[0])
    return ids


# Generic nouns and modifiers that never count as grounding; the function words the grounding
# tokenizer also drops come from the one stopword vocabulary (stopword_vocab_ssot).
_HEADLINE_GENERIC_TERMS: frozenset[str] = frozenset(
    {
        # Role-family / executive filler words \u2014 not specific enough to count as grounding.
        "ai", "ml", "platforms", "platform", "infrastructure", "infra", "systems", "system",
        "architecture", "engineering", "engineer", "engineered", "leadership", "strategy",
        "strategic", "innovation", "governance", "governed", "agentic", "agent", "agents",
        "enterprise", "enterprises", "scale", "scaling", "data", "delivery", "production",
        "runtime", "operations", "operational", "modern", "modernization", "transformation",
        "transformations", "transform", "lead", "leader", "led", "leading", "team", "teams",
        "team-based", "build", "built", "building", "manage", "managed", "managing",
        "established", "established",
        "based", "level", "levels", "wide", "broad", "high", "low", "small", "large",
        "great", "core", "key", "main", "common", "general", "specific", "various",
        "different", "same", "first", "second", "third", "last",
        "next", "new", "old", "early", "late", "current", "recent", "future", "past",
        "long", "short", "term", "terms",
        # Generic framing nouns that are legitimate filler in executive headlines but don't
        # carry specific claims on their own. Allowing them as filler prevents the strict
        # grounding rule from forcing PROVIDER_MODEL into awkward compositions.
        "workflows", "pipelines", "harness", "orchestration", "instrumentation",
        # ``reliability`` is an evidence-bearing operating property, not role
        # filler. Retry32 cited the exact root "Runtime reliability, ..." but
        # the stoplist erased every content token from that segment.
        "observability", "performance", "optimization", "programs",
        "services", "capabilities", "organizations", "functions", "foundations",
        "frameworks", "rigor", "discipline", "standards", "standardization",
        "practices", "methodology", "methodologies", "approach", "approaches",
        # NOTE: "catalogs" / "catalog" REMOVED from stoplist (Brown SVP run #14): ChatGPT
        # decisively rejects "Retrieval Telemetry Catalogs" as ungrounded because no cited
        # fact mentions catalogs. Requiring catalog/catalogs to be literally grounded lets
        # X2 catch this before regen, instead of relying on the judge to flag it.
        "registries", "registry", "controls", "patterns", "gate", "gates", "gated",
        "integration", "integrations", "integrated", "integrating", "integrator",
        "implementation", "implementations", "deployment", "deployments",
        "adoption", "adoptions", "rollout", "rollouts", "transformation",
        "transformations", "modernization", "modernizations", "migration", "migrations",
        "automation", "automations", "automated", "automating",
    }
)
_HEADLINE_GENERIC_NOUN_STOPLIST: frozenset[str] = _HEADLINE_GENERIC_TERMS | HEADLINE_GROUNDING_FUNCTION_WORDS


def _tokenize_for_grounding(text: str) -> set[str]:
    """Lowercase content tokens, drop generics, and normalize simple noun plurals.

    The gate compares short display phrases with prose evidence.  Treating ``pursuit`` and
    ``pursuits`` as different nouns creates a false negative without adding any grounding
    protection, so use a deliberately narrow terminal-``s`` normalization.  Avoid words whose
    singular form is not obtained that way (for example ``analysis`` or ``status``).
    """
    if not text:
        return set()
    raw = re.findall(r"[A-Za-z][A-Za-z\-]{3,}", text.lower())
    clean_raw: list[str] = []
    for tok in raw:
        if "-" in tok:
            for sub in tok.split("-"):
                if len(sub) >= 3:
                    clean_raw.append(sub)
        else:
            clean_raw.append(tok)
    content = {tok for tok in clean_raw if tok not in _HEADLINE_GENERIC_NOUN_STOPLIST}
    normalized = set(content)
    normalized.update(
        tok[:-1]
        for tok in content
        if len(tok) > 4 and tok.endswith("s") and not tok.endswith(("ss", "us", "is"))
    )
    return normalized


_HEADLINE_SEMANTIC_GROUNDING_GROUPS: dict[str, frozenset[str]] = {
    "governed": frozenset({"governed", "governance", "controls", "controlled", "policy", "policies", "egress"}),
    "governance": frozenset({"governed", "governance", "controls", "controlled", "policy", "policies", "egress"}),
    "runtime": frozenset({"runtime", "execution", "operational", "reliability", "traceable", "repeatable"}),
    "architecture": frozenset({"architecture", "architected", "engineering", "platform", "infrastructure", "design"}),
    "platforms": frozenset({"platform", "platforms", "engineering", "infrastructure"}),
    "platform": frozenset({"platform", "platforms", "engineering", "infrastructure"}),
    "enterprise": frozenset({"enterprise", "commercial", "organization", "organizations", "business"}),
    "partner": frozenset({"partner", "partners", "partnership", "partnerships", "co-sell", "cosell"}),
    "co-sell": frozenset({"co-sell", "cosell", "partner", "partners", "sell", "selling"}),
    "motions": frozenset({"motion", "motions", "co-sell", "cosell", "partner", "partners"}),
    "ecosystems": frozenset({"ecosystem", "ecosystems", "partner", "partners", "partnerships"}),
    "regulated": frozenset({"regulated", "regulatory", "controls", "governance", "compliance"}),
}


_HEADLINE_SEGMENT_THEME_FAMILIES: dict[str, frozenset[str]] = {
    "partner_ecosystem": frozenset(
        {
            "alliance",
            "alliances",
            "channel",
            "channels",
            "co-sell",
            "cosell",
            "ecosystem",
            "ecosystems",
            "hyperscaler",
            "hyperscalers",
            "partner",
            "partners",
            "partnership",
            "partnerships",
        }
    ),
    "governance_controls": frozenset(
        {
            "governance",
            "governed",
            "policy",
            "policies",
            "gated",
            "control",
            "controls",
            "compliance",
            "regulatory",
            "audit",
        }
    ),
}

_HEADLINE_REPEATED_POSITIONING_STEMS: dict[str, frozenset[str]] = {
    "runtime": frozenset({"runtime", "runtimes"}),
    "govern": frozenset({"governance", "governed", "govern", "governing"}),
    "policy": frozenset({"policy", "policies"}),
    "control": frozenset({"control", "controls", "controlling"}),
}


def headline_segment_theme_overlap_issues(segments: list[str]) -> list[str]:
    """Flag repeated high-signal theme families across X/Y headline segments."""
    issues: list[str] = []
    family_segments: dict[str, list[str]] = {}
    token_segments: dict[str, list[int]] = {}
    for idx, segment in enumerate(segments, start=2):
        tokens = set(re.findall(r"[A-Za-z][A-Za-z\-]{3,}", str(segment or "").lower()))
        # Repeating key positioning stems (e.g. runtime, govern, policy, control) in two visible
        # pillars makes multiple pillars describe the same operating domain instead of delivering
        # distinct executive capabilities.
        for stem_name, stem_tokens in _HEADLINE_REPEATED_POSITIONING_STEMS.items():
            if tokens & stem_tokens:
                token_segments.setdefault(stem_name, []).append(idx)
        for family_name, family_tokens in _HEADLINE_SEGMENT_THEME_FAMILIES.items():
            hits = sorted(tokens & family_tokens)
            if len(hits) >= 2:
                family_segments.setdefault(family_name, []).append(f"seg{idx}:{','.join(hits)}")
    for token, segment_indexes in sorted(token_segments.items()):
        if len(segment_indexes) >= 2:
            issues.append(
                f"repeated_positioning_token:{token}:"
                + ",".join(f"seg{index}" for index in segment_indexes)
            )
    for family_name, rows in sorted(family_segments.items()):
        if len(rows) >= 2:
            issues.append(f"semantic_theme_overlap:{family_name}:{';'.join(rows)}")
    return issues


_HEADLINE_PILLAR_FRAME_WORDS: frozenset[str] = frozenset(HEADLINE_PILLAR_FRAME_WORDS)


def _semantic_stoplist_grounding_support(segment: str, evidence_texts: list[str]) -> dict[str, Any]:
    """Ground all-stoplist executive phrases against cited graph skill/fact concepts."""
    raw_tokens = {
        tok
        for tok in re.findall(r"[A-Za-z][A-Za-z\-]{3,}", str(segment or "").lower())
        if tok not in {"engineering"}
    }
    evidence_tokens: set[str] = set()
    for text in evidence_texts:
        evidence_tokens.update(re.findall(r"[A-Za-z][A-Za-z\-]{3,}", str(text or "").lower()))
    # Hyphenated evidence ("multi-agent") also supports its parts, and a plural supports its singular.
    for tok in list(evidence_tokens):
        evidence_tokens.update(part for part in tok.split("-") if len(part) >= 4)
    evidence_tokens.update(
        tok[:-1] for tok in list(evidence_tokens) if len(tok) > 4 and tok.endswith("s") and not tok.endswith(("ss", "us", "is"))
    )
    supported: dict[str, list[str]] = {}
    for token in sorted(raw_tokens):
        # A capability name such as "Agent Orchestration" is made of words the lexical floor treats
        # as generic. Its own words appearing in the cited evidence ground it as directly as a
        # concept-group match does (HEADLINE_PILLAR_GROUNDING_RULE).
        forms = {token, *(part for part in token.split("-") if len(part) >= 4)}
        forms.update(form[:-1] for form in list(forms) if len(form) > 4 and form.endswith("s") and not form.endswith(("ss", "us", "is")))
        hits = sorted((_HEADLINE_SEMANTIC_GROUNDING_GROUPS.get(token) or frozenset()) & evidence_tokens)
        if not forms & _HEADLINE_PILLAR_FRAME_WORDS:
            hits = sorted(set(hits) | (forms & evidence_tokens))
        if hits:
            supported[token] = hits
    return {
        "semantic_grounding_pass": len(supported) >= HEADLINE_PILLAR_GENERIC_ONLY_MIN_SUPPORTED_WORDS,
        "supported_semantic_tokens": supported,
        "raw_segment_tokens": sorted(raw_tokens),
    }


_SKILL_ID_PREFIX_RE = re.compile(r"^skill_(?:sr_)?(?:w\d+_)?")


def _skill_id_to_grounding_text(skill_id: str) -> str:
    """Derive a skill's content nouns from its graph-node id for headline grounding.

    Graph skill nodes (skill_*) encode the real skill content the candidate holds, but
    selected_skills carries no display claim_text — so a headline segment citing a skill (e.g.
    "Lakehouse" -> skill_sr_w12_databricks_lakehouse_fundamentals) had no text to ground against
    (fact_text_known=False) and x2_headline_xyz_literal_grounding failed. Strip the skill_/
    seniority/window qualifiers and underscore-join so the segment can ground against the skill it
    cites (-> "databricks lakehouse fundamentals").
    """
    return _SKILL_ID_PREFIX_RE.sub("", str(skill_id or "")).replace("_", " ").strip()


def _extract_plan_fact_text_map(
    parsed_output: dict[str, Any] | None,
    fallback_facts: list[dict[str, Any]] | None = None,
    allowed_fact_ids: set[str] | list[str] | None = None,
    allowed_fact_packet: Any = None,
) -> dict[str, str]:
    """Each citable fact's text. ``allowed_fact_packet`` is the packet the writer was shown and the judges read:
    its statements count as their fact's text, so the check reads what the writer read."""
    out: dict[str, str] = {}
    facts: list[dict[str, Any]] = []
    sfp: dict[str, Any] | None = None
    if isinstance(parsed_output, dict):
        sfp = parsed_output.get("selected_fact_plan")
        if isinstance(sfp, dict):
            candidate = sfp.get("facts")
            if isinstance(candidate, list):
                facts = [f for f in candidate if isinstance(f, dict)]
    if not facts and fallback_facts:
        facts = [f for f in fallback_facts if isinstance(f, dict)]
    for f in facts:
        fid = str(f.get("fact_id") or "").strip()
        if not fid:
            continue
        # A pillar names the capability a fact proves, so it may ground in the fact's claim text or
        # in its verified capability theme: the same fields the writer's pillar contract names.
        text = " ".join(
            part
            for part in (str(f.get(field) or "").strip() for field in HEADLINE_PILLAR_GROUNDING_EVIDENCE_FIELDS)
            if part
        )
        skill_nodes = f.get("graph_skill_node_ids") or f.get("allowed_graph_evidence_ids") or []
        extra_skills = [
            _skill_id_to_grounding_text(str(s))
            for s in skill_nodes
            if str(s).startswith("skill_")
        ]
        if extra_skills:
            text = f"{text} {' '.join(extra_skills)}".strip()
        if text:
            out[fid] = text
            base = fid.split("_metric_")[0]
            if base != fid and base not in out:
                out[base] = text
    # Graph-era skill grounding (typed-edge guardrails): selected_fact_plan.facts carries
    # claim_text only for role-episode bundles (reb_*); skill_* graph nodes live in
    # selected_skills / selected_skill_ids with no display text. Derive their content nouns from
    # the id so a headline segment can ground against the graph skill it cites.
    skill_sources: list[str] = []
    if isinstance(sfp, dict):
        for sk in sfp.get("selected_skills") or []:
            sid = str(sk.get("skill_id") if isinstance(sk, dict) else sk or "").strip()
            if sid:
                skill_sources.append(sid)
        skill_sources.extend(str(s).strip() for s in (sfp.get("selected_skill_ids") or []))
        skill_sources.extend(str(s).strip() for s in (sfp.get("required_fact_ids") or []))
        skill_sources.extend(str(s).strip() for s in (sfp.get("allowed_graph_evidence_ids") or []))
    if allowed_fact_ids:
        skill_sources.extend(str(s).strip() for s in allowed_fact_ids)
    if isinstance(parsed_output, dict):
        for row in parsed_output.get("claim_ledger") or []:
            if isinstance(row, dict):
                for sid in row.get("source_fact_ids") or []:
                    skill_sources.append(str(sid).strip())
    for sid in skill_sources:
        if sid.startswith("skill_") and sid not in out:
            txt = _skill_id_to_grounding_text(sid)
            if txt:
                out[sid] = txt
    if allowed_fact_packet is not None:
        from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence
        from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_statements

        for statement in judge_evidence_statements(attach_episode_evidence(allowed_fact_packet)):
            out[statement.fact_id] = f"{out.get(statement.fact_id, '')} {statement.text}".strip()
    return out


def _keep_declared_statement_fact(row: dict[str, Any], before: list[str], after: list[str]) -> list[str]:
    """``after`` with the fact of the statement the writer declared for this pillar, when the row cited it:
    a re-citation adds better evidence and never contradicts the writer's own declaration."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import HEADLINE_PILLAR_STATEMENT_KEY

    declared = str(row.get(HEADLINE_PILLAR_STATEMENT_KEY) or "").strip().rsplit("#", 1)[0]
    return [*after, declared] if declared and declared in before and declared not in after else after


def repair_headline_segment_citations_for_grounding(
    *,
    headline_line: str,
    parsed_output: dict[str, Any] | None,
    claim_ledger: list[dict[str, Any]],
    fallback_facts: list[dict[str, Any]] | None = None,
    allowed_fact_ids: set[str] | None = None,
    allowed_fact_packet: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Re-cite each X/Y segment to the facts in selected_fact_plan whose claim_text shares
    the most content nouns with the segment. Closes Bug:HeadlineSegmentMiscitationByPROVIDER_MODEL
    (Brown SVP full_resume_01b4989c296a — PROVIDER_MODEL cited fact_quant_hpc_002 for "Microservices
    Telemetry" which shares zero content nouns, while fact_engineering_platform_005
    contained "microservices" and fact_engineering_platform_003 contained "telemetry").

    Strategy: for each segment, find facts with non-empty shared_tokens; pick the union of
    facts whose claim_texts together cover all (or the majority of) segment content nouns,
    preferring the smallest covering set. If no improvement is possible, leave the citation
    unchanged so the X2 grounding gate can still fail honestly.
    """
    receipt: dict[str, Any] = {"per_segment": [], "any_changed": False}
    h = (headline_line or "").strip()
    if not h:
        return list(claim_ledger or []), receipt
    parts = [p.strip() for p in h.split(" | ")]
    if len(parts) < HEADLINE_SEGMENT_COUNT:
        return list(claim_ledger or []), receipt
    xyz = parts[1:HEADLINE_SEGMENT_COUNT]

    fact_text_map = _extract_plan_fact_text_map(
        parsed_output,
        fallback_facts=fallback_facts,
        allowed_fact_ids=allowed_fact_ids,
        allowed_fact_packet=allowed_fact_packet,
    )
    if not fact_text_map:
        return list(claim_ledger or []), receipt

    selected_required_ids: set[str] = set()
    if isinstance(parsed_output, dict):
        sfp = parsed_output.get("selected_fact_plan")
        if isinstance(sfp, dict):
            selected_required_ids = {
                str(fid).strip()
                for fid in (sfp.get("required_fact_ids") or [])
                if str(fid).strip()
            }

    fact_tokens: dict[str, set[str]] = {
        fid: _tokenize_for_grounding(text) for fid, text in fact_text_map.items()
    }

    def _best_covering_fact_ids(seg_tokens: set[str], current_ids: list[str]) -> list[str]:
        """Greedy smallest set of facts whose union covers as many seg_tokens as possible."""
        if not seg_tokens:
            return current_ids
        remaining = set(seg_tokens)
        chosen: list[str] = []
        candidate_fids = sorted(
            fid for fid in fact_text_map.keys() if not selected_required_ids or fid in selected_required_ids
        )
        while remaining:
            best_fid = None
            best_cover: set[str] = set()
            for fid in candidate_fids:
                if fid in chosen:
                    continue
                cover = fact_tokens.get(fid, set()) & remaining
                if len(cover) > len(best_cover):
                    best_fid = fid
                    best_cover = cover
            if not best_fid or not best_cover:
                break
            chosen.append(best_fid)
            remaining -= best_cover
        return chosen or current_ids

    rows_by_segment: dict[str, dict[str, Any]] = {}
    other_rows: list[dict[str, Any]] = []
    for row in claim_ledger or []:
        if not isinstance(row, dict):
            other_rows.append(row)
            continue
        ct = str(row.get("claim_text") or "").strip().lower()
        if ct in {seg.lower() for seg in xyz}:
            rows_by_segment[ct] = dict(row)
        else:
            other_rows.append(row)

    new_rows: list[dict[str, Any]] = list(other_rows)
    for seg in xyz:
        seg_clean = seg.strip()
        seg_key = seg_clean.lower()
        seg_tokens = _tokenize_for_grounding(seg_clean)
        existing = rows_by_segment.get(seg_key) or {
            "claim_text": seg_clean,
            "source_fact_ids": [],
        }
        current_ids = [str(x).strip() for x in (existing.get("source_fact_ids") or []) if str(x).strip()]
        current_union = set().union(*(fact_tokens.get(fid, set()) for fid in current_ids))
        current_grounded = current_union & seg_tokens
        disallowed_current_ids = [
            fid for fid in current_ids if selected_required_ids and fid not in selected_required_ids
        ]
        per_seg = {
            "segment": seg_clean,
            "before_cited": current_ids,
            "before_grounded_tokens": sorted(current_grounded),
        }
        needs_repair = bool(seg_tokens) and (
            len(current_grounded) * 2 < len(seg_tokens)
            or not current_grounded
            or bool(disallowed_current_ids)
        )
        if needs_repair:
            covering = _keep_declared_statement_fact(existing, current_ids, _best_covering_fact_ids(seg_tokens, current_ids))
            after_union = set().union(*(fact_tokens.get(fid, set()) for fid in covering))
            after_grounded = after_union & seg_tokens
            if covering != current_ids and (len(after_grounded) > len(current_grounded) or disallowed_current_ids):
                existing["source_fact_ids"] = covering
                per_seg["after_cited"] = covering
                per_seg["after_grounded_tokens"] = sorted(after_grounded)
                per_seg["changed"] = True
                receipt["any_changed"] = True
            else:
                per_seg["changed"] = False
        else:
            per_seg["changed"] = False
        receipt["per_segment"].append(per_seg)
        new_rows.append(existing)

    return new_rows, receipt


def recite_canonical_segments_to_bundle_facts(
    *,
    headline_line: str,
    claim_ledger: list[dict[str, Any]],
    positioning_bundles: list[dict[str, Any]] | None,
    allowed_fact_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Re-cite each canonical positioning segment to its bound bundle's linked_source_fact_ids.

    PROVIDER_MODEL frequently emits the right positioning display phrases ("Agentic AI Platforms",
    "Distributed AI Infrastructure", "Runtime Governance") but cites the WRONG fact for each
    one — in the full_resume_7ec23069bce2 run every citation was shifted by one slot vs the
    registry, which both x2_headline_xyz_literal_grounding and the X1D judges flagged as
    misaligned. The positioning bundle registry is the citation authority for these canonical
    phrases, so this deterministic pre-X2 pass replaces the model's chosen fact_ids with the
    bundle's ``linked_source_fact_ids`` (restricted to facts present in the allowed proof
    pool). Non-canonical / free-synthesized segments are left untouched for the lexical
    grounding floor to judge.
    """
    receipt: dict[str, Any] = {"per_segment": [], "any_changed": False}
    h = (headline_line or "").strip()
    bundle_index = _positioning_bundle_grounding_index(positioning_bundles)
    if not h or not bundle_index:
        return list(claim_ledger or []), receipt
    parts = [p.strip() for p in h.split(" | ")]
    if len(parts) < HEADLINE_SEGMENT_COUNT:
        return list(claim_ledger or []), receipt
    xyz_keys = {p.strip().lower() for p in parts[1:HEADLINE_SEGMENT_COUNT]}
    pool = {str(f).strip() for f in (allowed_fact_ids or set()) if str(f).strip()}

    new_rows: list[dict[str, Any]] = []
    for row in claim_ledger or []:
        if not isinstance(row, dict):
            new_rows.append(row)
            continue
        seg_key = str(row.get("claim_text") or "").strip().lower()
        linked = bundle_index.get(seg_key)
        if seg_key in xyz_keys and linked:
            # Only re-cite to bundle facts that are in the allowed proof pool (FEC). The FEC
            # is the citation boundary; re-citing to an out-of-pool fact trips sibling
            # proof-pool gates.
            canonical = [f for f in linked if (not pool or f in pool)]
            before = [str(f).strip() for f in (row.get("source_fact_ids") or []) if str(f).strip()]
            canonical = _keep_declared_statement_fact(row, before, canonical) if canonical else canonical
            if canonical and set(canonical) != set(before):
                updated = dict(row)
                updated["source_fact_ids"] = list(canonical)
                receipt["per_segment"].append({
                    "segment": row.get("claim_text"),
                    "before_cited": before,
                    "after_cited": list(canonical),
                    "changed": True,
                })
                receipt["any_changed"] = True
                new_rows.append(updated)
                continue
        new_rows.append(row)
    return new_rows, receipt


def _positioning_bundle_grounding_index(
    positioning_bundles: list[dict[str, Any]] | None,
) -> dict[str, list[str]]:
    """Map a registered display_phrase_candidate (lowercased) -> its linked_source_fact_ids.

    These are the canonical, pre-approved positioning labels from
    ``apps_rg/fact_inventory/headline_positioning_bundles.json``. A segment that exactly
    equals a registered display phrase is grounded by the bundle registry (bundle id +
    graph_skill_node_ids + linked_source_fact_ids) — a STRONGER proof than lexical noun
    overlap — provided the bundle's linked facts are actually cited and present in the
    allowed proof pool. The lexical floor below still governs every non-canonical /
    free-synthesized phrase, so fabrication is still caught.
    """
    index: dict[str, list[str]] = {}
    for b in positioning_bundles or []:
        if not isinstance(b, dict):
            continue
        phrase = str(b.get("display_phrase_candidate") or "").strip().lower()
        if not phrase:
            continue
        linked = [
            str(f).strip()
            for f in (b.get("linked_source_fact_ids") or [])
            if str(f).strip()
        ]
        if linked:
            index[phrase] = linked
    return index


def check_headline_xyz_literal_grounding(
    *,
    headline_line: str,
    claim_ledger: list[dict[str, Any]],
    fact_id_to_text: dict[str, str],
    positioning_bundles: list[dict[str, Any]] | None = None,
    allowed_fact_ids: set[str] | None = None,
) -> tuple[bool, dict[str, Any], str | None]:
    """Each X/Y phrase must be grounded in its cited evidence.

    Two grounding proofs are accepted, in priority order:

    1. **Registry bundle binding (canonical positioning phrases).** When a segment exactly
       equals a registered ``headline_positioning_bundle.display_phrase_candidate`` AND that
       bundle's ``linked_source_fact_ids`` are cited in the claim_ledger row and present in
       the allowed proof pool, the segment is grounded by the registry. The positioning
       families (e.g. ``Agentic AI Platforms``, ``Runtime Governance``) are abstract,
       pre-approved labels whose authority is the bundle (graph skills + linked facts), not
       lexical token overlap — most of their words are intentionally in the generic stoplist.
       Requiring lexical overlap on these would be a permanent false-negative.

    2. **Lexical noun overlap (free-synthesized phrases).** Any segment that is NOT a
       registered display phrase must share >=1 non-generic content noun with its cited
       fact's claim_text, and the majority of its content nouns must be grounded. Closes
       Bug:HeadlineXYZPhrasesNotGroundedInFactText (Brown SVP full_resume_183cf9252e02):
       synthesized ``Governed Agentic Platforms`` cited to a microservices fact shared zero
       content nouns, so two X1D judges correctly flagged it — this floor catches that before
       the judges do. The lexical floor is unchanged for non-canonical phrases.
    """
    h = (headline_line or "").strip()
    if not h:
        return False, {"reason": "empty_headline"}, "headline_line empty; cannot check grounding."
    parts = [p.strip() for p in h.split(" | ")]
    if len(parts) < HEADLINE_SEGMENT_COUNT:
        return True, {"reason": "skipped_wrong_segment_count"}, None  # other gate covers shape
    xyz = parts[1:HEADLINE_SEGMENT_COUNT]

    bundle_index = _positioning_bundle_grounding_index(positioning_bundles)
    pool = {str(f).strip() for f in (allowed_fact_ids or set()) if str(f).strip()}

    ledger_by_text: dict[str, list[str]] = {}
    for row in claim_ledger or []:
        if not isinstance(row, dict):
            continue
        ct = str(row.get("claim_text") or "").strip().lower()
        if not ct:
            continue
        fids = [str(f).strip() for f in (row.get("source_fact_ids") or []) if str(f).strip()]
        if fids:
            ledger_by_text[ct] = fids

    per_segment: list[dict[str, Any]] = []
    failures: list[str] = []
    for seg in xyz:
        seg_clean = seg.strip()
        seg_key = seg_clean.lower()
        fids = ledger_by_text.get(seg_key, [])

        # Proof 1: canonical positioning bundle binding (registry proof).
        # The headline_positioning_bundles registry is a pre-approved, graph-skill-bound,
        # fact-linked proof authority for canonical display phrases. A segment that exactly
        # equals a registered display_phrase_candidate is grounded when it CITES that bundle's
        # linked_source_fact_ids. The registry's linked facts are themselves the authority, so
        # they do NOT also have to appear in the separately-selected citeable fact pool
        # (`allowed_fact_ids`) — requiring that would make every canonical positioning phrase a
        # permanent false-negative whenever the positioning fact is not also a bullet-citeable
        # fact. The lexical floor below still governs every non-canonical / free-synthesized
        # phrase, so fabrication is still caught.
        bundle_linked = bundle_index.get(seg_key)
        if bundle_linked:
            cited = set(fids)
            # The bundle's linked facts must be cited AND present in the allowed proof pool
            # (FEC). The FEC is the citation boundary — out-of-pool facts trip sibling
            # proof-pool gates — so registry grounding only applies when the linked fact is
            # genuinely citeable. Promoting a positioning fact into the headline FEC is a
            # separate upstream proof-pool change.
            linked_present = [f for f in bundle_linked if (not pool or f in pool)]
            if linked_present and set(linked_present) <= cited:
                per_segment.append({
                    "segment": seg_clean,
                    "ground_pass": True,
                    "reason": "grounded_via_positioning_bundle_registry",
                    "cited_fact_ids": sorted(cited),
                    "bundle_linked_source_fact_ids": linked_present,
                    "grounded_tokens": [],
                })
                continue
            # Registered phrase but its canonical linked facts are not cited / not in pool:
            # fall through to the lexical floor so the gate fails honestly.
        seg_tokens = _tokenize_for_grounding(seg_clean)
        # The tokenizer adds a plural's singular next to it. Count such a word once (by its
        # singular), or one ungrounded plural outvotes a grounded word in the majority rule.
        seg_tokens = {
            tok
            for tok in seg_tokens
            if not (len(tok) > 4 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")) and tok[:-1] in seg_tokens)
        }
        if not fids:
            per_segment.append({
                "segment": seg_clean,
                "ground_pass": False,
                "reason": "segment_has_no_claim_ledger_row",
                "cited_fact_ids": [],
                "shared_tokens": [],
            })
            failures.append(f"{seg_clean!r} has no claim_ledger row")
            continue
        # Hybrid rule (Wave F): require >=1 non-stoplist content noun grounded (deterministic
        # X2 floor) AND require the MAJORITY (>=50%) of non-stoplist content nouns to be
        # grounded. This lets common framing modifiers like "Integration", "Workflows" appear
        # in segments without forcing a regen loop, while still rejecting headlines where the
        # cited fact is mostly fictional cover. X1D LLM judges have semantic latitude to flag
        # nuance beyond this floor.
        per_fact_evidence: list[dict[str, Any]] = []
        union_grounded: set[str] = set()
        evidence_texts: list[str] = []
        for fid in fids:
            text = fact_id_to_text.get(fid) or fact_id_to_text.get(fid.split("_metric_")[0]) or ""
            if text:
                evidence_texts.append(text)
            fact_tokens = _tokenize_for_grounding(text)
            shared = sorted(seg_tokens & fact_tokens)
            per_fact_evidence.append({"fact_id": fid, "shared_tokens": shared, "fact_text_known": bool(text)})
            union_grounded.update(shared)
        ungrounded = sorted(seg_tokens - union_grounded)
        total = len(seg_tokens)
        grounded_count = len(union_grounded)
        majority_grounded = grounded_count * 2 >= total if total else False
        seg_pass = bool(union_grounded) and majority_grounded
        semantic_support: dict[str, Any] | None = None
        if not seg_tokens:
            semantic_support = _semantic_stoplist_grounding_support(seg_clean, evidence_texts)
            if semantic_support.get("semantic_grounding_pass") is True:
                seg_pass = True
        segment_row = {
            "segment": seg_clean,
            "ground_pass": seg_pass,
            "cited_fact_ids": fids,
            "evidence": per_fact_evidence,
            "ungrounded_tokens": ungrounded,
            "grounded_tokens": sorted(union_grounded),
            "majority_grounded": majority_grounded,
        }
        if semantic_support is not None:
            segment_row["semantic_support"] = semantic_support
        per_segment.append(segment_row)
        if not seg_tokens and not seg_pass:
            failures.append(
                f"{seg_clean!r} has zero non-generic content nouns (all words are in stoplist) \u2014 "
                "cannot prove grounding"
            )
        elif seg_tokens and not union_grounded:
            failures.append(
                f"{seg_clean!r} shares zero content nouns with cited fact(s) "
                f"{fids} \u2014 phrase is not lexically grounded in fact claim_text"
            )
        elif seg_tokens and not majority_grounded:
            failures.append(
                f"{seg_clean!r} grounds only {grounded_count}/{total} content noun(s) in cited "
                f"fact(s) {fids}; ungrounded={ungrounded} \u2014 majority of segment nouns must "
                "literally appear in the cited fact"
            )
    overall = not failures
    observed = {"segments": per_segment, "checked": len(per_segment)}
    failure = None if overall else "; ".join(failures)
    return overall, observed, failure


def _segment_content_tokens(segment: str) -> set[str]:
    tokens = _tokenize_for_grounding(segment)
    return {
        tok
        for tok in tokens
        if not (len(tok) > 4 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")) and tok[:-1] in tokens)
    }


def pillar_names_something_specific(pillar: str) -> bool:
    """True when ``pillar`` has a word that is not generic; the statement gate refuses every other pillar,
    so a prompt never recommends one."""
    return bool(_segment_content_tokens(pillar))


def check_headline_pillar_statement_binding(
    *, headline_line: str, claim_ledger: list[dict[str, Any]], allowed_fact_packet: Any
) -> tuple[bool, dict[str, Any], str | None]:
    """Each X/Y pillar names the one verified statement it comes from (``statement_id``).

    The statement must be one the headline judges read, state delivered work (not a capability
    label), belong to a fact the row cites, and hold most of the pillar's content words. A pillar
    made only of generic words names nothing a statement says was built, so it fails too.
    """
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import HEADLINE_PILLAR_STATEMENT_KEY
    from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence
    from apps_rg.runtime.judges.judge_evidence_statements import (
        is_capability_label,
        judge_evidence_statements,
        statement_ids,
    )

    parts = [p.strip() for p in str(headline_line or "").split(" | ")]
    if len(parts) < HEADLINE_SEGMENT_COUNT:
        return True, {"reason": "skipped_wrong_segment_count"}, None
    by_id = statement_ids(judge_evidence_statements(attach_episode_evidence(allowed_fact_packet)))
    rows = {
        str(r.get("claim_text") or "").strip().lower(): r for r in claim_ledger or [] if isinstance(r, dict)
    }
    per_segment: list[dict[str, Any]] = []
    failures: list[str] = []
    for seg in parts[1:HEADLINE_SEGMENT_COUNT]:
        row = rows.get(seg.lower()) or {}
        sid = str(row.get(HEADLINE_PILLAR_STATEMENT_KEY) or "").strip()
        statement = by_id.get(sid)
        cited = {str(f).strip() for f in row.get("source_fact_ids") or [] if str(f).strip()}
        tokens = _segment_content_tokens(seg)
        grounded = sorted(tokens & _tokenize_for_grounding(statement.text)) if statement else []
        if not sid:
            problem = "declares no statement_id"
        elif statement is None:
            problem = f"names {sid}, which is not a statement the judges read"
        elif is_capability_label(statement):
            problem = f"names {sid}, a capability label, not delivered work"
        elif statement.fact_id not in cited:
            problem = f"names {sid}, whose fact {statement.fact_id} the row does not cite"
        elif not tokens:
            problem = "is made only of generic words, so it names nothing its statement says was built"
        elif not grounded or len(grounded) * 2 < len(tokens):
            problem = f"shares {len(grounded)}/{len(tokens)} content words with {sid}"
        else:
            problem = ""
        per_segment.append(
            {"segment": seg, "statement_id": sid, "grounded_tokens": grounded, "content_tokens": sorted(tokens), "problem": problem}
        )
        if problem:
            failures.append(f"{seg!r} {problem}")
    observed = {"segments": per_segment, "statements_known": len(by_id)}
    return not failures, observed, ("; ".join(failures) or None)


def evaluate_headline_literal_grounding(
    *,
    headline_line: str,
    parsed_output: dict[str, Any] | None,
    claim_ledger: list[dict[str, Any]],
    proof_pool_metadata: dict[str, Any] | None,
    allowed_fact_ids: set[str],
    fallback_facts: list[dict[str, Any]] | None = None,
    allowed_fact_packet: Any = None,
) -> tuple[bool, dict[str, Any], str | None]:
    """Evaluate the exact literal-grounding predicate shared by X2 and repair."""

    bundles = (
        proof_pool_metadata.get("headline_positioning_bundles")
        if isinstance(proof_pool_metadata, dict)
        else None
    )
    return check_headline_xyz_literal_grounding(
        headline_line=headline_line,
        claim_ledger=claim_ledger,
        fact_id_to_text=_extract_plan_fact_text_map(
            parsed_output,
            fallback_facts=fallback_facts,
            allowed_fact_ids=allowed_fact_ids,
            allowed_fact_packet=allowed_fact_packet,
        ),
        positioning_bundles=bundles if isinstance(bundles, list) else None,
        allowed_fact_ids=allowed_fact_ids,
    )


def headline_executive_abstraction_report(headline_line: str) -> dict[str, Any]:
    """Return the exact executive-abstraction observation used by X2."""

    parts = [part.strip() for part in str(headline_line or "").split(" | ")]
    if len(parts) != HEADLINE_SEGMENT_COUNT:
        return {
            "skipped": True,
            "reason": "skipped_wrong_segment_count",
            "display_tier": "executive_positioning",
            "segments_missing_executive_abstraction": [],
        }
    return _headline_display_policy_report(parts[1:HEADLINE_SEGMENT_COUNT])


def headline_word_count(headline: str) -> int:
    """Words of the line; pipes are not words and a hyphenated pair is two."""
    return len(headline_words(headline))


def headline_shape_issues(headline_line: str) -> list[str]:
    """What a draft or a rewrite must fix before it is judged: the shape the final gates enforce."""
    h = (headline_line or "").strip()
    words = headline_word_count(h)
    issues: list[str] = []
    if h.count(" | ") != HEADLINE_PIPE_SEPARATORS:
        issues.append(f"segments={len(h.split(' | '))} (exactly {HEADLINE_SEGMENT_COUNT} needed)")
    if not has_valid_headline_prefix(h):
        issues.append("the first segment is not an accepted value-proposition lead")
    if not HEADLINE_WORD_MIN <= words <= HEADLINE_WORD_MAX:
        issues.append(f"word_count={words} (allowed {HEADLINE_WORD_MIN}-{HEADLINE_WORD_MAX})")
    if len(h) > HEADLINE_MAX_CHARS:
        issues.append(f"characters={len(h)} (max {HEADLINE_MAX_CHARS})")
    if hyphenated := headline_hyphenated_words(h):
        issues.append(f"hyphenated words {hyphenated}: {HEADLINE_NO_HYPHEN_RULE}")
    return issues


def validate_raw_headline_claim_ledger(parsed: dict[str, Any] | None) -> tuple[bool, str, Any]:
    """Schema for model-emitted JSON **before** lane normalization.

    ``claim_ledger`` must be a non-empty list of objects with non-empty ``claim_text`` and non-empty
    ``source_fact_ids`` lists. A flat list of ``bul_*`` strings is invalid for proof-eligible runs.
    """
    if not isinstance(parsed, dict):
        return False, "parsed_not_dict", None
    cl = parsed.get("claim_ledger", None)
    if cl is None:
        return False, "claim_ledger_key_missing", None
    if not isinstance(cl, list):
        return False, "claim_ledger_not_array", type(cl).__name__
    if len(cl) == 0:
        return False, "claim_ledger_empty_array", []
    if all(isinstance(x, str) for x in cl):
        return False, "claim_ledger_flat_string_fact_ids_invalid", cl
    if not all(isinstance(x, dict) for x in cl):
        return False, "claim_ledger_rows_must_be_objects", cl
    for i, row in enumerate(cl):
        ct = str(row.get("claim_text") or "").strip()
        if not ct:
            return False, f"row_{i}_missing_claim_text", row
        ids = row.get("source_fact_ids")
        if not isinstance(ids, list) or not bool(ids):
            return False, f"row_{i}_invalid_source_fact_ids", row
    return True, "ok", None


def has_valid_headline_prefix(headline_line: str) -> bool:
    """Check if Segment 1 is a valid capability-first executive value proposition (zero inflated job titles)."""
    h = (headline_line or "").strip()
    if " | " not in h:
        return False
    seg0 = h.split(" | ", 1)[0].strip()
    ok, _ = validate_headline_value_prop_segment1(seg0)
    return ok


def headline_runtime_self_check_truth(
    headline_line: str,
    *,
    target_company: str,
    employer_names_lower: list[str],
) -> dict[str, Any]:
    """Deterministic self-check slice comparable to model ``self_check`` JSON."""
    h = (headline_line or "").strip()
    hl_lower = h.lower()
    wc = headline_word_count(h)
    sep = " | "
    sep_count = h.count(sep)
    parts = [p.strip() for p in h.split(sep)] if sep_count >= HEADLINE_PIPE_SEPARATORS else []
    segment_count = len(parts) if sep_count == HEADLINE_PIPE_SEPARATORS else 0
    fixed_prefix = has_valid_headline_prefix(h)
    tc = (target_company or "").strip().lower()
    tc_bad = bool(tc) and len(tc) >= 6 and tc in hl_lower
    emp_hit = False
    for name in employer_names_lower:
        if len(name) >= 4 and name in hl_lower:
            emp_hit = True
            break
    return {
        "word_count": wc,
        "segment_count": segment_count,
        "separator_count": sep_count,
        "word_count_in_range": HEADLINE_WORD_MIN <= wc <= HEADLINE_WORD_MAX,
        "fixed_prefix": fixed_prefix,
        "no_metrics": _METRIC_RE.search(h) is None,
        "no_employer_names": not emp_hit,
        "no_company_names": not tc_bad,
    }


def _headline_display_policy_report(segments: list[str]) -> dict[str, Any]:
    """Classify X/Y display labels against the executive-positioning headline policy."""
    rows: list[dict[str, Any]] = []
    standalone_vendor_architecture: list[str] = []
    missing_abstraction: list[str] = []
    vendor_without_abstraction: list[str] = []

    for idx, seg in enumerate(segments, start=2):
        vendor_terms = sorted({m.group(0) for m in _VENDOR_OR_PRODUCT_TERM_RE.finditer(seg)})
        has_abstraction = _EXECUTIVE_ABSTRACTION_RE.search(seg) is not None
        standalone_vendor = bool(_STANDALONE_VENDOR_ARCHITECTURE_RE.search(seg)) and not has_abstraction
        if standalone_vendor:
            standalone_vendor_architecture.append(seg)
        if not has_abstraction:
            missing_abstraction.append(seg)
        if vendor_terms and not has_abstraction:
            vendor_without_abstraction.append(seg)
        rows.append(
            {
                "segment_index": idx,
                "segment": seg,
                "vendor_or_product_terms": vendor_terms,
                "has_executive_abstraction": has_abstraction,
                "standalone_vendor_architecture": standalone_vendor,
            }
        )

    return {
        "display_tier": "executive_positioning",
        "raw_vendor_architecture_as_segment": "forbid_by_default",
        "preferred_abstractions": list(_PREFERRED_HEADLINE_ABSTRACTIONS),
        "segments": rows,
        "standalone_vendor_architecture_segments": standalone_vendor_architecture,
        "segments_missing_executive_abstraction": missing_abstraction,
        "vendor_terms_without_executive_abstraction": vendor_without_abstraction,
    }


def polish_claim_text_when_headline_has_no_metrics(headline_line: str, claim_text: str) -> str:
    """Strip metric phrasing from ledger ``claim_text`` only when that row itself carries metric tokens.

    Headline_line stays metric-free; do not strip bare ``%`` from segment claims unless the row is metric-heavy
    (avoids decoupling ``claim_text`` from metric-bearing ``source_fact_ids``).
    """
    h = (headline_line or "").strip()
    t = str(claim_text or "").strip()
    if not t or _METRIC_RE.search(h) or not _METRIC_RE.search(t):
        return t
    out = re.sub(
        r"\s+operating\s+at\s+\d+(?:\.\d+)?%\s+uptime\b(?:\s+[^\.]*)?",
        "",
        t,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\bat\s+\d+(?:\.\d+)?%\s+uptime\b", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\d+(?:\.\d+)?\s*%", "", out)
    out = re.sub(r"\s+,", ",", out)
    out = re.sub(r"\s+\.", ".", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def run_headline_x2_gates(
    *,
    headline_line: str,
    parsed_output: dict[str, Any] | None,
    claim_ledger: list[dict[str, Any]],
    jd_text: str,
    target_company: str,
    target_title: str = "",
    resume_support_blob: str,
    employer_names_lower: list[str],
    allowed_fact_ids: set[str],
    runtime_generation_status: str,
    provider_requested: str | None = None,
    provider_attempted: str | None = None,
    model_name: str | None = None,
    raw_output: str | None = None,
    x1d_judges: list[dict[str, Any]] | None = None,
    companion_context: str = "",
    candidate_name_tokens: list[str] | None = None,
    raw_model_parsed_before_normalize: dict[str, Any] | None = None,
    reasoning_execution_receipt: dict[str, Any] | None = None,
    artifacts_dir: Any | None = None,
    text_claim_coverage: dict[str, Any] | None = None,
    srfs_source_fact_slice_gate_active: bool = False,
    proof_pool_metadata: dict[str, Any] | None = None,
    proof_pool_ref: str = "",
    proof_pool_digest: str = "",
    allowed_fact_packet: Any = None,
) -> list[X2GateResult]:
    """``allowed_fact_packet``: the packet the headline judges read; when given, each pillar must
    name the statement of it that it comes from (x2_headline_pillar_names_its_statement)."""
    gates: list[X2GateResult] = []

    def add(
        gate_id: str,
        passed: bool,
        observed: Any,
        threshold: Any = None,
        failure: str | None = None,
    ) -> None:
        gates.append(
            X2GateResult(
                gate_id=gate_id,
                gate_type="deterministic",
                pass_=passed,
                observed_value=observed,
                threshold=threshold,
                failure_reason=failure,
                evidence_ref=gate_id,
            )
        )

    h = (headline_line or "").strip()
    one_line = "\n" not in h and "\r" not in h
    add(
        "x2_headline_exactly_one_line",
        bool(h) and one_line,
        "newlines" if not one_line else "ok",
        "none",
        None if h and one_line else "Headline must be a single line.",
    )

    _sep = " | "
    pipe_ok = False
    segments_present = False
    pipe_reason = None
    if h.count(_sep) != HEADLINE_PIPE_SEPARATORS:
        pipe_reason = f'must have exactly {HEADLINE_PIPE_SEPARATORS} {_sep!r} separators ({HEADLINE_SEGMENT_COUNT} segments)'
    else:
        parts = [p.strip() for p in h.split(_sep)]
        if len(parts) != HEADLINE_SEGMENT_COUNT or not all(parts):
            pipe_reason = f"{HEADLINE_SEGMENT_COUNT} non-empty segments required when splitting on ' | '"
        else:
            segments_present = True
            seg0_ok, seg0_reason = validate_headline_value_prop_segment1(parts[0])
            if not seg0_ok:
                pipe_reason = seg0_reason or f'first segment must express executive value proposition (got {parts[0]!r})'
            else:
                pipe_ok = True
    add(
        "x2_headline_pipe_segments",
        pipe_ok,
        pipe_reason or "ok",
        "Value-Proposition Segment 1 | X | Y (a lead and two proofs, zero inflated job titles)",
        None if pipe_ok else pipe_reason,
    )

    seg_issues: list[str] = []
    if segments_present:
        parts = [p.strip() for p in h.split(_sep)]
        for si, seg in enumerate(parts):
            wc_seg = len(headline_words(seg))
            low, high = (
                (HEADLINE_LEAD_MIN_WORDS, HEADLINE_LEAD_MAX_WORDS)
                if si == 0
                else (HEADLINE_PILLAR_MIN_WORDS, HEADLINE_PILLAR_MAX_WORDS)
            )
            if not low <= wc_seg <= high:
                seg_issues.append(f"seg{si + 1}_words:{wc_seg}")
            if seg.count(",") >= 2:
                seg_issues.append(f"seg{si + 1}_comma_heavy")
            if _SEGMENT_BANNED_FILLERS_RE.search(seg):
                seg_issues.append(f"seg{si + 1}_banned_filler")
        if len({part.lower() for part in parts}) < len(parts):
            seg_issues.append("duplicate_segment_theme")
        seg_issues.extend(headline_segment_theme_overlap_issues(parts[1:HEADLINE_SEGMENT_COUNT]))
    add(
        "x2_headline_segments_quality",
        not seg_issues,
        seg_issues or "ok",
        f"lead {HEADLINE_LEAD_MIN_WORDS}-{HEADLINE_LEAD_MAX_WORDS} words, proofs {HEADLINE_PILLAR_MIN_WORDS}-{HEADLINE_PILLAR_MAX_WORDS} words, low comma load, no duplicate/overlapping themes, no banned fillers",
        None if not seg_issues else "Segment quality gate failed.",
    )

    if segments_present:
        display_policy = headline_executive_abstraction_report(h)
        standalone_vendor_segments = display_policy["standalone_vendor_architecture_segments"]
        vendor_without_abstraction_segments = display_policy["vendor_terms_without_executive_abstraction"]
    else:
        display_policy = {
            "skipped": True,
            "reason": "skipped_wrong_segment_count",
            "display_tier": "executive_positioning",
        }
        standalone_vendor_segments = []
        vendor_without_abstraction_segments = []
    add(
        "x2_headline_no_standalone_vendor_architecture",
        not standalone_vendor_segments,
        display_policy,
        "raw vendor/tool architecture not used as X/Y segment",
        None
        if not standalone_vendor_segments
        else "Vendor/tool architecture belongs in proof, not as a standalone headline segment.",
    )
    add(
        "x2_headline_vendor_terms_proof_only",
        not vendor_without_abstraction_segments,
        display_policy,
        "vendor/product terms require executive abstraction in display",
        None
        if not vendor_without_abstraction_segments
        else "Vendor/product terms may support proof, but display segments require an executive abstraction.",
    )

    digit_hit = re.search(r"\d", h)
    add(
        "x2_headline_no_digit_tokens",
        digit_hit is None,
        digit_hit.group(0) if digit_hit else "ok",
        "no ASCII digits",
        None if digit_hit is None else "Digit-bearing token in headline.",
    )

    curr_pct_hit = bool(re.search(r"[\$%]", h))
    add(
        "x2_headline_no_currency_percent_literals",
        not curr_pct_hit,
        "$ or %" if curr_pct_hit else "ok",
        "none",
        None if not curr_pct_hit else "$ or % literal in headline.",
    )

    hype_hit = _EXTRA_HYPE_MARKERS_RE.search(h)
    add(
        "x2_headline_no_hype_markers",
        hype_hit is None,
        hype_hit.group(0) if hype_hit else "ok",
        "no Fortune 500 / 10x / 24x7 patterns",
        None if hype_hit is None else "Banned hype/numeric-adjacent marker in headline.",
    )

    stuff_hit = _KEYWORD_STUFF_RE.search(h)
    add(
        "x2_headline_no_keyword_stuffing_heuristic",
        stuff_hit is None,
        stuff_hit.group(0) if stuff_hit else "ok",
        "no banned filler patterns",
        None if stuff_hit is None else "Keyword-stuffing or banned filler phrase detected in headline.",
    )

    wc = headline_word_count(h) if h else 0
    wc_ok = HEADLINE_WORD_MIN <= wc <= HEADLINE_WORD_MAX
    add(
        "x2_headline_word_count",
        wc_ok,
        wc,
        f"{HEADLINE_WORD_MIN}..{HEADLINE_WORD_MAX}",
        None if wc_ok else "Word count out of range (count words with pipes as spaces).",
    )

    hyphenated = headline_hyphenated_words(h)
    add(
        "x2_headline_no_hyphenated_words",
        not hyphenated,
        hyphenated or "ok",
        "none",
        None if not hyphenated else f"Hyphenated word(s) in headline: {', '.join(hyphenated)}.",
    )

    metric_hit = _METRIC_RE.search(h)
    add(
        "x2_headline_no_metrics",
        metric_hit is None,
        metric_hit.group(0) if metric_hit else "ok",
        "none",
        None if metric_hit is None else "Metric or numeric proof token in headline.",
    )

    hl = h.lower()
    blob = resume_support_blob.lower()
    company_hit = None
    for name in employer_names_lower:
        if len(name) >= 4 and name in hl:
            company_hit = name
            break
    add(
        "x2_headline_no_unsupported_employer_names",
        company_hit is None,
        company_hit or "ok",
        "no employers",
        None if company_hit is None else "Employer or company name appears in headline.",
    )

    name_tokens: set[str] = set()
    for raw_tok in candidate_name_tokens or []:
        t = str(raw_tok).strip()
        if len(t) >= 3:
            name_tokens.add(t.lower())
    rs = (resume_support_blob or "").strip()
    if not name_tokens and rs.startswith("{"):
        try:
            cand = json.loads(rs)
        except json.JSONDecodeError:
            cand = None
        if isinstance(cand, dict):
            cn = str(cand.get("candidate_name") or "").strip()
            hdr_nm = ""
            hdr_obj = cand.get("header")
            if isinstance(hdr_obj, dict):
                hdr_nm = str(hdr_obj.get("name") or "").strip()
            for nm in (cn, hdr_nm):
                if not nm:
                    continue
                for part in nm.split():
                    tok = re.sub(r"^[^\w]+|[^\w]+$", "", part)
                    if len(tok) >= 3:
                        name_tokens.add(tok.lower())
    leaked = sorted(
        t
        for t in name_tokens
        if t and re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", hl)
    )
    add(
        "x2_headline_no_candidate_name_tokens",
        len(leaked) == 0,
        leaked or "ok",
        "no personal-name tokens",
        None if not leaked else f"Personal name token(s) in headline: {leaked}",
    )

    fp_hit = FIRST_PERSON_PATTERN.search(h)
    fp_ok = fp_hit is None
    add(
        "x2_no_first_person",
        fp_ok,
        "absent" if fp_ok else "first_person_detected",
        "absent",
        None if fp_ok else "First person in headline.",
    )
    em_bad = EM_DASH in h
    add(
        "x2_no_em_dash",
        not em_bad,
        "absent" if not em_bad else "em_dash_present",
        "absent",
        None if not em_bad else "Em dash in headline.",
    )
    tag_hit = INLINE_SOURCE_PATTERN.search(h)
    tags_ok = tag_hit is None
    add(
        "x2_headline_no_inline_source_tags",
        tags_ok,
        "absent" if tags_ok else "inline_source_tag_detected",
        "absent",
        None if tags_ok else "Inline source tags in headline.",
    )

    tc = (target_company or "").strip().lower()
    tc_bad = bool(tc) and len(tc) >= 6 and tc in hl
    add(
        "x2_no_target_company_as_experience",
        not tc_bad,
        tc if tc_bad else "ok",
        "not in headline",
        None if not tc_bad else "Target company name appears in headline.",
    )

    jd_copy, jd_phrase = has_jd_phrase_copy(h, jd_text, max_words=4)
    jd_only = jd_copy and jd_phrase and not copied_phrase_stated_in(jd_phrase, blob)
    add(
        "x2_no_jd_only_claims",
        not jd_only,
        jd_phrase or "ok",
        "no jd-only",
        None if not jd_only else "JD phrase copied without resume support.",
    )

    ledger_rows = [cl for cl in (claim_ledger or []) if isinstance(cl, dict)]
    ledger_has_rows = bool(ledger_rows) and all(isinstance(cl.get("source_fact_ids"), list) for cl in ledger_rows)
    rows_have_ids = bool(ledger_rows) and all(bool(cl.get("source_fact_ids")) for cl in ledger_rows)
    add(
        "x2_headline_claim_ledger_rows_present",
        ledger_has_rows and rows_have_ids,
        len(ledger_rows),
        ">=1 dict rows with non-empty source_fact_ids",
        None
        if ledger_has_rows and rows_have_ids
        else "claim_ledger must contain dict rows with non-empty source_fact_ids (no fabrication).",
    )

    seg_decomp_ok = True
    seg_decomp_obs: Any = "n/a"
    if segments_present:
        parts_xyz = [p.strip() for p in h.split(_sep)][1:HEADLINE_SEGMENT_COUNT]
        expected_seg = {p.lower() for p in parts_xyz}
        matched: set[str] = set()
        for row in ledger_rows:
            ct = str(row.get("claim_text") or "").strip().lower()
            if ct in expected_seg:
                matched.add(ct)
        seg_decomp_ok = matched == expected_seg
        seg_decomp_obs = {
            "matched_segments": sorted(matched),
            "expected_segments": parts_xyz,
            "row_count": len(ledger_rows),
        }
    add(
        "x2_headline_claim_ledger_segment_decomposition",
        seg_decomp_ok,
        seg_decomp_obs,
        "one row with claim_text matching each of X and Y",
        None
        if seg_decomp_ok
        else "claim_ledger must include one row per positioning segment (X and Y).",
    )

    dropped_rows = 0
    if isinstance(parsed_output, dict):
        dropped_rows = int(parsed_output.get("_headline_ledger_rows_dropped") or 0)
    add(
        "x2_headline_claim_ledger_no_silent_row_drop",
        dropped_rows == 0,
        dropped_rows,
        0,
        None
        if dropped_rows == 0
        else f"{dropped_rows} claim_ledger row(s) removed during normalize (no allowed source_fact_ids).",
    )

    tcov = text_claim_coverage if isinstance(text_claim_coverage, dict) else None
    if tcov and tcov.get("schema") == "headline_text_claim_coverage_v1":
        tcov_ok = bool(tcov.get("overall_pass"))
        tcov_obs: Any = tcov.get("segments")
        tcov_fail = None if tcov_ok else "Segment-level text_claim_coverage failed."
    else:
        tcov_ok = False
        tcov_obs = "missing_or_invalid_text_claim_coverage"
        tcov_fail = "text_claim_coverage must be headline_text_claim_coverage_v1 with overall_pass"
    add(
        "x2_headline_text_claim_coverage_integrity",
        tcov_ok,
        tcov_obs,
        "each X/Y segment has matching claim_ledger support",
        tcov_fail,
    )

    ledger_ids = _ledger_fact_ids(claim_ledger)
    supported = bool(claim_ledger) and bool(ledger_ids) and ledger_ids <= allowed_fact_ids
    add(
        "x2_headline_source_supported",
        supported,
        sorted(ledger_ids),
        "source_fact_ids subset of active allowed_fact_ids",
        None if supported else "claim_ledger must cite active allowed_fact_ids only.",
    )

    sfp = parsed_output.get("selected_fact_plan") if isinstance(parsed_output, dict) else None
    fallback_facts = (
        sfp.get("facts")
        if isinstance(sfp, dict) and isinstance(sfp.get("facts"), list)
        else None
    )
    grounding_pass, grounding_obs, grounding_fail = evaluate_headline_literal_grounding(
        headline_line=h,
        parsed_output=parsed_output,
        claim_ledger=claim_ledger,
        proof_pool_metadata=proof_pool_metadata,
        allowed_fact_ids=allowed_fact_ids,
        fallback_facts=fallback_facts,
        allowed_fact_packet=allowed_fact_packet,
    )
    add(
        "x2_headline_xyz_literal_grounding",
        grounding_pass,
        grounding_obs,
        "each X/Y segment shares >=1 content noun with its cited fact's claim_text",
        grounding_fail,
    )
    if allowed_fact_packet is not None:
        from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import HEADLINE_PILLAR_STATEMENT_GATE_ID

        bind_pass, bind_obs, bind_fail = check_headline_pillar_statement_binding(
            headline_line=h, claim_ledger=claim_ledger, allowed_fact_packet=allowed_fact_packet
        )
        add(
            HEADLINE_PILLAR_STATEMENT_GATE_ID,
            bind_pass,
            bind_obs,
            "each X/Y names one delivered-work statement it is drawn from",
            bind_fail,
        )

    sfp = parsed_output.get("selected_fact_plan") if isinstance(parsed_output, dict) else None
    req_ids = set(sfp.get("required_fact_ids") or []) if isinstance(sfp, dict) else set()
    # Graph-era headline coherence (typed-edge guardrails): required_fact_ids is the deterministic
    # graph SELECTION (top-N role-episode bundles + skill nodes), but a headline is ONE LINE with
    # three segments and structurally cannot cite all N selected facts — it cites a prioritized subset.
    # So the integrity invariant is ledger ⊆ selection (every cited fact was selected — no
    # fabrication), NOT exact equality (which falsely failed good, prioritized headlines). Exact
    # equality additionally demanded "every selected fact is cited", impossible for the one-line
    # form; the subset check still blocks any cited-but-unselected (fabricated) fact.
    extra_cited = ledger_ids - req_ids
    plan_matches = bool(ledger_ids) and bool(req_ids) and not extra_cited
    add(
        "x2_headline_selected_fact_plan_matches_ledger",
        plan_matches,
        {
            "required_fact_ids": sorted(req_ids),
            "ledger_union": sorted(ledger_ids),
            "cited_but_not_selected": sorted(extra_cited),
        },
        "claim_ledger union is a non-empty subset of selected required_fact_ids (no fabricated citation)",
        None
        if plan_matches
        else f"claim_ledger cites fact(s) not in selected_fact_plan.required_fact_ids: {sorted(extra_cited)}"
        if extra_cited
        else "claim_ledger union empty or selected_fact_plan.required_fact_ids empty.",
    )

    json_ok, json_reason = check_json_parse_valid(parsed_output, raw_output)
    add("x2_json_parse_valid", json_ok, json_reason, None, json_reason)

    if runtime_generation_status != "REAL_LLM":
        add(
            "x2_headline_prompt_reasoning_receipt_clean",
            True,
            "n/a_not_real_llm",
            None,
            None,
        )
        add(
            "x2_headline_raw_model_schema_valid",
            True,
            "n/a_not_real_llm",
            None,
            None,
        )
        add(
            "x2_headline_self_check_consistent",
            True,
            "n/a_not_real_llm",
            None,
            None,
        )
    else:
        denied, deny_reasons = reasoning_receipt_denies_quality_certification(reasoning_execution_receipt)
        add(
            "x2_headline_prompt_reasoning_receipt_clean",
            not denied,
            deny_reasons or "ok",
            "no_aggregate_blocked_no_quality_denial",
            None if not denied else "reasoning_execution_receipt blocked certification for required controls",
        )
        raw_ok, raw_detail, raw_obs = validate_raw_headline_claim_ledger(raw_model_parsed_before_normalize)
        add(
            "x2_headline_raw_model_schema_valid",
            raw_ok,
            raw_detail if raw_ok else raw_obs,
            "dict_rows_with_claim_text_and_source_fact_ids",
            None if raw_ok else f"Raw model claim_ledger invalid: {raw_detail}",
        )
        sc_model = parsed_output.get("self_check") if isinstance(parsed_output, dict) else None
        rt_sc = headline_runtime_self_check_truth(
            h, target_company=target_company, employer_names_lower=employer_names_lower
        )
        sc_failures: list[str] = []
        if not isinstance(sc_model, dict):
            sc_failures.append("self_check_missing_or_not_object")
        else:
            comparable_keys = (
                "word_count",
                "segment_count",
                "separator_count",
                "word_count_in_range",
                "fixed_prefix",
                "no_metrics",
                "no_employer_names",
                "no_company_names",
            )
            for key in comparable_keys:
                if key not in sc_model:
                    sc_failures.append(f"model_missing:{key}")
                    continue
                mv = sc_model[key]
                rv = rt_sc[key]
                if key == "word_count":
                    try:
                        mv_int = int(float(mv))
                    except (TypeError, ValueError):
                        sc_failures.append(f"{key}:non_numeric_model_value")
                        continue
                    if mv_int != int(rv):
                        sc_failures.append(f"{key}:model={mv_int}_runtime={int(rv)}")
                    continue
                if isinstance(mv, bool) and isinstance(rv, bool):
                    if mv != rv:
                        sc_failures.append(f"{key}:model={mv}_runtime={rv}")
                    continue
                if mv != rv:
                    sc_failures.append(f"{key}:model={mv!r}_runtime={rv!r}")
        add(
            "x2_headline_self_check_consistent",
            not sc_failures,
            {"runtime": rt_sc, "model": sc_model if isinstance(sc_model, dict) else None},
            rt_sc,
            None if not sc_failures else "; ".join(sc_failures),
        )

    schema_ok = isinstance(parsed_output, dict) and _HEADLINE_SCHEMA_KEYS <= set(parsed_output.keys())
    missing = sorted(_HEADLINE_SCHEMA_KEYS - set(parsed_output.keys())) if isinstance(parsed_output, dict) else sorted(_HEADLINE_SCHEMA_KEYS)
    add(
        "x2_headline_schema_valid",
        schema_ok,
        "ok" if schema_ok else missing,
        sorted(_HEADLINE_SCHEMA_KEYS),
        None if schema_ok else f"Missing headline schema keys: {missing}",
    )

    provider_ok = provider_requested == provider_attempted if provider_requested else True
    add(
        "x2_provider_requested_attempted",
        provider_ok,
        f"{provider_requested}->{provider_attempted}",
        "match",
        "Provider mismatch.",
    )
    no_silent_mock = not (provider_requested == "external_claude" and runtime_generation_status == "MOCKED")
    add(
        "x2_no_silent_mock_fallback",
        no_silent_mock,
        runtime_generation_status,
        "REAL_LLM",
        "Silent mock fallback detected.",
    )

    _required_judges = required_judges_for_section("headline")
    judges_ok, judges_reason = check_judge_rows_present(x1d_judges, required_providers=_required_judges)
    add("x2_x1d_required_judges_present", judges_ok, judges_reason, _required_judges, judges_reason)

    if x1d_judges:
        blocked_invalid = []
        for judge in x1d_judges:
            if str(judge.get("evaluator_mode", "")).startswith("BLOCKED_"):
                judge_schema_ok, _ = check_judge_schema_valid(judge)
                if not judge_schema_ok:
                    blocked_invalid.append(judge.get("provider_key"))
        add(
            "x2_x1d_schema_valid",
            not blocked_invalid,
            blocked_invalid,
            [],
            f"Blocked judges invalid schema: {blocked_invalid}",
        )
    else:
        add("x2_x1d_schema_valid", False, "no judges", "present", "No judges.")


    exec_ok = bool(h) and len(h) <= HEADLINE_MAX_CHARS
    add(
        "x2_headline_executive_length",
        exec_ok,
        len(h),
        f"<={HEADLINE_MAX_CHARS} chars",
        None if exec_ok else "Headline too long for ATS headline slot.",
    )

    infl_ok, infl_reason = check_target_title_inflation(h, target_company, target_title or None)
    seg0_for_infl = h.split(" | ", 1)[0].strip() if " | " in h else h
    if infl_ok and INFLATED_HEADLINE_JOB_TITLE_RE.search(seg0_for_infl):
        infl_ok = False
        infl_reason = (
            f"Unverified/inflated corporate job title prefix in Segment 1 ({seg0_for_infl!r}); "
            "lead with executive capability/value proposition instead."
        )
    add(
        "x2_headline_no_title_inflation",
        infl_ok,
        infl_reason or "ok",
        "no unverified job-title inflation in headline",
        infl_reason,
    )

    proof_jd = _model_jd_alignment_for_proof(parsed_output if isinstance(parsed_output, dict) else None)
    jd_pf = isinstance(proof_jd, dict) and "jd_used_as_proof" in proof_jd and proof_jd.get("jd_used_as_proof") is False
    add(
        "x2_headline_jd_context_not_proof",
        jd_pf,
        proof_jd if isinstance(proof_jd, dict) else "missing",
        "jd_used_as_proof key present and false",
        None if jd_pf else "jd_used_as_proof must be present and exactly false",
    )

    br_pf = (
        isinstance(proof_jd, dict)
        and "briefing_used_as_proof" in proof_jd
        and proof_jd.get("briefing_used_as_proof") is False
    )
    add(
        "x2_headline_briefing_context_not_proof",
        br_pf,
        proof_jd if isinstance(proof_jd, dict) else "missing",
        "briefing_used_as_proof key present and false",
        None if br_pf else "briefing_used_as_proof must be present and exactly false",
    )

    cc = (companion_context or "").strip()
    cmp_raw = proof_jd.get("companion_used_as_proof") if isinstance(proof_jd, dict) else None
    if not cc:
        cmp_pf = cmp_raw is not True
        add(
            "x2_headline_companion_context_not_proof",
            cmp_pf,
            "no companion lanes",
            "companion_used_as_proof must not be true",
            None if cmp_pf else "companion_used_as_proof must not be true when no companion context exists",
        )
    else:
        cmp_pf = (
            isinstance(proof_jd, dict)
            and "companion_used_as_proof" in proof_jd
            and proof_jd.get("companion_used_as_proof") is False
        )
        add(
            "x2_headline_companion_context_not_proof",
            cmp_pf,
            proof_jd if isinstance(proof_jd, dict) else "missing",
            "companion_used_as_proof key present and false",
            None if cmp_pf else "companion_used_as_proof must be present and exactly false when companion exists",
        )

    from apps_rg.runtime.validators.section_input_usage_x2 import append_section_input_usage_x2_gates

    if srfs_source_fact_slice_gate_active or proof_pool_metadata:
        from apps_rg.runtime.sections import graph_evidence_contract as _graph_evidence
        from apps_rg.runtime.validators.proof_pool_source_fact_validation import (
            evaluate_proof_pool_source_fact_gate,
            proof_pool_x2_gate_id,
        )

        collected_srfs = _graph_evidence.collect_source_fact_ids_from_claim_ledger(claim_ledger)
        ok_srfs, env_srfs, fail_srfs = evaluate_proof_pool_source_fact_gate(
            section_id="headline",
            collected_ids=collected_srfs,
            allowed_fact_ids=set(allowed_fact_ids),
            proof_pool_metadata=proof_pool_metadata,
            proof_pool_ref=proof_pool_ref,
            proof_pool_digest=proof_pool_digest,
        )
        add(
            proof_pool_x2_gate_id(
                "headline",
                proof_pool_metadata=proof_pool_metadata,
                srfs_slice_gate_active=srfs_source_fact_slice_gate_active,
            ),
            ok_srfs,
            env_srfs,
            "active_proof_pool_allowlist_exact",
            fail_srfs,
        )

    if artifacts_dir is not None:
        append_section_input_usage_x2_gates(
            gates,
            artifacts_dir=artifacts_dir,
            allowed_fact_ids=allowed_fact_ids,
            claim_ledger=claim_ledger,
            text_claim_coverage=text_claim_coverage,
        )

    # -----------------------------------------------------------------------
    # Headline positioning / seniority / anti-leakage quality gates
    # -----------------------------------------------------------------------
    from apps_rg.runtime.validators.headline_quality_x2 import (
        HEADLINE_E0_REFERENCE_TEXTS,
        check_headline_base_ngram_overlap,
        check_headline_e0_ngram_overlap,
        check_headline_no_narrowing_it_labels,
        check_headline_positioning_families,
    )

    # Gate: no narrowing IT labels (HARD FAIL)
    narrowing_r = check_headline_no_narrowing_it_labels(h)
    add(
        narrowing_r.gate_id,
        narrowing_r.passed,
        narrowing_r.observed_value,
        narrowing_r.threshold,
        narrowing_r.failure_reason,
    )

    # Gate: positioning family preservation (WARN mode — calibrate then promote)
    positioning_r = check_headline_positioning_families(h, min_families=2)
    add(
        positioning_r.gate_id,
        True,  # WARN mode: always pass in lane; record violation via failure_reason
        positioning_r.observed_value,
        positioning_r.threshold,
        None if positioning_r.passed else positioning_r.failure_reason,
    )

    # Gate: E0 n-gram overlap (WARN mode)
    e0_r = check_headline_e0_ngram_overlap(h, HEADLINE_E0_REFERENCE_TEXTS, warn_only=True)
    add(
        e0_r.gate_id,
        e0_r.passed,
        e0_r.observed_value,
        e0_r.threshold,
        e0_r.failure_reason,
    )

    # Gate: base resume headline n-gram overlap (WARN mode)
    base_hl_texts: list[str] = []
    if parsed_output and isinstance(parsed_output, dict):
        _rp = parsed_output.get("_runtime_payload_ref") or {}
        _base_hl = str(
            (_rp.get("base_resume", {}) or {}).get("headline_line", "")
            if isinstance(_rp, dict)
            else ""
        ).strip()
        if _base_hl:
            base_hl_texts = [_base_hl]
    base_r = check_headline_base_ngram_overlap(h, base_hl_texts, warn_only=True)
    add(
        base_r.gate_id,
        base_r.passed,
        base_r.observed_value,
        base_r.threshold,
        base_r.failure_reason,
    )

    # -----------------------------------------------------------------------
    # Headline positioning bundle gates (active only in bundle-consumption mode)
    # -----------------------------------------------------------------------
    from apps_rg.runtime.validators.headline_positioning_x2 import (
        headline_positioning_consumption_active,
        run_headline_positioning_x2_gates,
    )

    if headline_positioning_consumption_active(proof_pool_metadata):
        for hp in run_headline_positioning_x2_gates(
            headline_line=h,
            parsed_output=parsed_output,
            proof_pool_metadata=proof_pool_metadata,
            jd_text=jd_text,
            base_headline_texts=base_hl_texts,
        ):
            add(hp.gate_id, hp.passed, hp.observed_value, hp.threshold, hp.failure_reason)

    from apps_rg.runtime.quality.overlap_engine import evaluate_headline_section_overlap

    hl_ov = evaluate_headline_section_overlap(
        h,
        reference_texts={"base_headline": base_hl_texts} if base_hl_texts else None,
    )
    add(
        "x2_overlap_engine",
        hl_ov.passed,
        hl_ov.to_dict(),
        "zero duplicate signature terms across headline segments; <=25% 4-gram overlap with base headline",
        None if hl_ov.passed else hl_ov.diagnostic_summary(section_id="headline"),
    )

    return gates


__all__ = [
    "check_headline_pillar_statement_binding",
    "pillar_names_something_specific",
    "check_headline_xyz_literal_grounding",
    "evaluate_headline_literal_grounding",
    "headline_executive_abstraction_report",
    "headline_segment_theme_overlap_issues",
    "has_valid_headline_prefix",
    "headline_runtime_self_check_truth",
    "headline_shape_issues",
    "headline_word_count",
    "polish_claim_text_when_headline_has_no_metrics",
    "recite_canonical_segments_to_bundle_facts",
    "repair_headline_segment_citations_for_grounding",
    "run_headline_x2_gates",
    "validate_raw_headline_claim_ledger",
    "X2GateResult",
]
