"""Deterministic X2 gates for the competencies section lane (8 ATS-oriented categories)."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    COMPETENCIES_TERM_MAX_WORDS,
    COMPETENCIES_TERM_MIN_WORDS,
    COMPETENCY_GROUNDING_FRAME_WORDS as _GROUNDING_FRAME_WORDS,
    COMPETENCY_GROUNDING_PREFIX_LEN,
    COMPETENCY_MAX_CONTENT_WORD_REPEAT,
    COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES,
    COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE,
    COMPETENCY_ENGINE_COMPONENT_PHRASES,
    COMPETENCY_SLASH_SHORTHAND_RE,
    competency_phrase_echoes,
    competency_term_repeats_heading,
    competency_shared_qualifying_phrases,
)
from apps_rg.runtime.contracts.stopword_vocab_ssot import COMPETENCY_TERM_STOPWORDS
from apps_rg.runtime.offline_contract_status import OFFLINE_CONTRACT_STUB_RUNTIME_STATUS
from apps_rg.runtime.validators.competencies_proof_markers import scan_mock_fixture_markers
from apps_rg.runtime.validators.executive_summary_x2 import (
    EM_DASH,
    FIRST_PERSON_PATTERN,
    INLINE_SOURCE_PATTERN,
    check_json_parse_valid,
    check_judge_schema_valid,
    copied_phrase_stated_in,
    has_jd_phrase_copy,
)

# The Skills term length is one rule (prompt_validator_vocab_ssot.competencies_term_word_rule).
COMPETENCY_TERM_MAX_WORDS = COMPETENCIES_TERM_MAX_WORDS
COMPETENCY_BULLET_RESTATEMENT_MIN_CHARS = 36
COMPETENCY_CANDIDATE_PHRASE_MAX_CHARS = 56
COMPETENCY_CATEGORY_LABEL_MAX_CHARS = 72
COMPETENCY_SOURCE_FRAGMENT_MAX_CHARS = 96

_STOPWORDS = COMPETENCY_TERM_STOPWORDS

# Common ATS hallucinations unless they appear in resume/support blob.
_TOOL_HALLUCINATION_TOKENS = (
    "pytorch",
    "tensorflow",
    "keras",
    "langchain",
    "langgraph",
    "huggingface",
    "kubernetes",
    "terraform",
    "ansible",
    "jenkins",
    "circleci",
    "gitlab ci",
    "react",
    "angular",
    "vue.js",
    "nodejs",
    "node.js",
    "nestjs",
    "django",
    "flask",
    "spring boot",
    "mysql",
    "mongodb",
    "postgresql",
    "postgres",
    "elasticsearch",
    "splunk",
    "snowflake",
    "tableau",
    "power bi",
    "lakehouse",
    "data mesh",
    "data fabric",
    "data warehouse",
)

# Quarantined synthetic vendor tokens never supported in experience bullets (aligned with executive_summary_v2).
_FORBIDDEN_SYNTHETIC_VENDOR_TOKENS = (
    "confluent",
    "kafka",
)

# Opaque internal runtime/pipeline shorthand that must never leak into executive-facing competencies.
_OPAQUE_INTERNAL_SHORTHAND_PHRASES = (
    "direct durable writes",
    "bounded execution without direct durable writes",
    "bounded l2 execution",
    "without direct durable writes",
    "from tools or exit",
    "runtime control gates",
    "llm judge rubric",
    "relationship grounding for knowledge synthesis",
    "exit enforcement",
    "bounded execution spine",
    "runtime spine",
)

# Cloud-infrastructure strategy & insurer security/standards readiness belong in
# ccb_distributed_systems_engineering or ccb_runtime_governance, never ccb_engineering_leadership.
_ENGINEERING_LEADERSHIP_FORBIDDEN_CLOUD_SECURITY_PHRASES = (
    "public-versus-private cloud",
    "public-vs-private cloud",
    "public vs private cloud",
    "cloud strategy",
    "insurer security",
    "standards readiness",
    "cloud adoption standards",
)
_ENGINEERING_LEADERSHIP_FORBIDDEN_CLOUD_SECURITY_FIDS = (
    "reb_insurtech_public_vs_private_cloud_strategy",
    "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
    "skill_private_cloud_complexity_objection_handling",
    "skill_insurance_regulator_cloud_adoption_engagement",
)

# High-signal target-company operating vocabulary that must not leak from briefing/JD without C0 proof.
_TARGET_OPERATING_LEAK_PHRASES = (
    "field adoption",
    "agent distribution",
    "advisor copilot",
    "field force",
    "agency channel",
)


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


_STYLE_HYGIENE_GATE_IDS = frozenset(
    {
        "x2_no_inline_source_tags",
        "x2_no_first_person",
        "x2_no_em_dash",
        "x2_no_bullet_format",
        "x2_no_full_sentences",
        "x2_no_mock_fixture_markers_in_real_llm_output",
    }
)

_ALLOWED_STYLE_PASS_STRINGS = frozenset({"ok", "absent", "skipped_not_real_llm", "no_mock_fixture_language"})


def resolve_competencies_provider_transport_x2(
    *,
    cli_provider: str,
    runtime_generation_status: str,
    live_preflight_blocked: bool,
) -> tuple[bool, str, str]:
    """Return (transport_ok, cli_label, attempted_transport_label)."""
    cli = str(cli_provider).strip().lower()
    rgs = str(runtime_generation_status).strip()
    if live_preflight_blocked:
        return False, cli, "blocked_http_models_preflight"
    if cli == "external_claude":
        if rgs == "REAL_LLM":
            return True, cli, "external_provider_http"
        if rgs == OFFLINE_CONTRACT_STUB_RUNTIME_STATUS:
            return True, cli, "offline_contract_stub"
        if rgs == "BLOCKED":
            return False, cli, "external_provider_transport_blocked"
        if rgs == "MOCKED":
            return False, cli, "mocked_generation"
        return False, cli, rgs.lower()
    if cli == "mock":
        return True, cli, rgs.lower()
    return True, cli, rgs.lower()


def _style_hygiene_pass_observed_ok(gate_id: str, passed: bool, observed: Any) -> bool:
    if not passed or gate_id not in _STYLE_HYGIENE_GATE_IDS:
        return True
    if observed is True or observed is False or observed == 0:
        return True
    if isinstance(observed, list) and len(observed) == 0:
        return True
    if isinstance(observed, str):
        olow = observed.strip().lower()
        if olow in _ALLOWED_STYLE_PASS_STRINGS:
            return True
        forbidden = (
            "em dash",
            "first person",
            "bullet",
            "sentence",
            "mock",
            "fixture",
            "inline",
            "present",
            "leading bullet",
        )
        if any(x in olow for x in forbidden):
            return False
        return True
    return True


def competencies_x2_gate_rows_internally_consistent(gates: list[X2GateResult]) -> tuple[bool, list[str]]:
    consistency_bad: list[str] = []
    for row in gates:
        rd = row.to_dict()
        gid = str(rd.get("gate_id") or "")
        passed = bool(rd.get("pass"))
        fr = rd.get("failure_reason")
        obs = rd.get("observed_value")
        if passed and fr is not None and str(fr).strip() != "":
            consistency_bad.append(gid)
        if not passed and (fr is None or str(fr).strip() == ""):
            consistency_bad.append(gid)
        if not _style_hygiene_pass_observed_ok(gid, passed, obs):
            consistency_bad.append(gid)
    return len(consistency_bad) == 0, consistency_bad


def _term_phrase(raw: Any) -> str:
    if isinstance(raw, dict):
        return str(raw.get("text") or raw.get("phrase") or raw.get("term") or "").strip()
    return str(raw).strip()


def check_canonical_competency_terms(
    competencies: list[dict[str, Any]],
    allowed_fact_ids: set[str],
) -> tuple[bool, str | None]:
    """Persisted proof shape: every term is ``{text, source_fact_id, source_fact_ids[]}``.

    ``source_fact_id`` must appear in ``source_fact_ids``. All ids must be allowed bul_* rows.
    Optional ``jd_signal_ids`` must be a list when present.
    """
    for i, cat in enumerate(competencies):
        if not isinstance(cat, dict):
            continue
        terms_raw = cat.get("terms") or []
        for j, t in enumerate(terms_raw):
            if not isinstance(t, dict):
                return False, f"category {i} term {j} must be canonical structured object (got non-object)"
            phrase = _term_phrase(t)
            sid = t.get("source_fact_id")
            sids_raw = t.get("source_fact_ids")
            if t.get("jd_signal_ids") is not None and not isinstance(t.get("jd_signal_ids"), list):
                return False, f"category {i} term {j}: jd_signal_ids must be an array when present"
            skill_ids = [str(x) for x in (t.get("source_skill_ids") or []) if str(x).strip()]
            if not phrase:
                return False, f"category {i} term {j} missing text"
            if not isinstance(sids_raw, list):
                sids_raw = []
            if not sids_raw and not skill_ids:
                return False, f"category {i} term {j} missing source_fact_ids or source_skill_ids"
            if sid is not None and str(sid).strip() == "" and not skill_ids:
                return False, f"category {i} term {j} missing source_fact_id"
            if sids_raw:
                pid = str(sid or sids_raw[0]).split("_metric_")[0]
                norm_ids = [str(x).split("_metric_")[0] for x in sids_raw]
                if sid is not None and str(sid).strip() and pid not in norm_ids:
                    return False, f"category {i} term {j}: source_fact_id not listed in source_fact_ids"
                for fid in norm_ids:
                    if fid not in allowed_fact_ids:
                        return False, f"{fid} not allowed at category {i} term {j}"
    return True, None


def check_structured_term_primary_facts(
    competencies: list[dict[str, Any]],
    allowed_fact_ids: set[str],
) -> tuple[bool, str | None]:
    """Backward-compatible alias — canonical structured term enforcement."""
    return check_canonical_competency_terms(competencies, allowed_fact_ids)


def term_primary_support_overlap(term_text: str, primary_fid: str, resume_blob_lower: str) -> bool:
    """Expose resume-overlap heuristic for deterministic post-processing outside this module."""

    return _term_primary_support_ok(term_text, primary_fid, resume_blob_lower)


def _term_primary_support_ok(term_text: str, primary_fid: str, resume_blob_lower: str) -> bool:
    """Light check: at least one substantive token from the term appears in resume support blob."""
    tl = term_text.lower()
    for w in re.findall(r"[a-z][a-z0-9+/-]{3,}", tl):
        if w in _STOPWORDS:
            continue
        if w in resume_blob_lower:
            return True
    return False


def term_supports_resume_or_graph(
    term: dict[str, Any],
    *,
    allowed_fact_ids: set[str],
    allowed_skill_ids: set[str],
    resume_support_blob_lower: str,
) -> bool:
    """Graph-backed terms may pass without exact resume text overlap."""
    from apps_rg.runtime.sections.competencies_v3_contract import (
        SUPPORT_CLASS_FACT_AND_SKILL_GRAPH,
        SUPPORT_CLASS_FACT_ONLY,
        SUPPORT_CLASS_SKILL_GRAPH_ONLY,
    )

    skill_ids = [str(x).strip() for x in (term.get("source_skill_ids") or []) if str(x).strip()]
    raw_fids = list(term.get("source_fact_ids") or [])
    if not raw_fids and str(term.get("source_fact_id") or "").strip():
        raw_fids = [term.get("source_fact_id")]
    sids = [str(x).split("_metric_")[0].strip() for x in raw_fids if str(x).strip()]
    support_class = str(term.get("support_class") or "").strip()
    phrase = _term_phrase(term)
    if support_class in (SUPPORT_CLASS_SKILL_GRAPH_ONLY, SUPPORT_CLASS_FACT_AND_SKILL_GRAPH):
        if skill_ids and all(s in allowed_skill_ids for s in skill_ids):
            return True
    if skill_ids and all(s in allowed_skill_ids for s in skill_ids):
        return True
    if sids and all(fid in allowed_fact_ids or fid in allowed_skill_ids for fid in sids):
        if skill_ids or any(fid in allowed_skill_ids for fid in sids):
            return True
        if all(fid in allowed_fact_ids for fid in sids):
            primary = sids[0]
            if phrase and _term_primary_support_ok(phrase, primary, resume_support_blob_lower):
                return True
            if support_class == SUPPORT_CLASS_FACT_ONLY and primary in allowed_fact_ids:
                return True
    return False


_GROUNDING_TOKEN_RE = re.compile(r"[a-z0-9]+")
# Prefix length and unsupported-word share come from the SSOT, which the writer table and both
# bounded rewrite prompts read too. A term fails when MORE than the share of its content words is
# absent from its own cited evidence. Calibrated on prior multi-JD runs: allocated claim terms
# almost never exceed it, while terms paraphrased from authored vocabulary anchors (e.g. stretching
# a routing skill into "multi-agent orchestration") routinely do.


def competencies_cited_evidence_text_by_id(proof_pool_metadata: dict[str, Any] | None) -> dict[str, str]:
    """Verified wording per cited ID from the section's graph decision ledger.

    Skill IDs map to the skill's own graph wording; role-episode roots map to their verified
    claim text; source facts map to the claim text of every root that binds them.
    """
    ledger = (proof_pool_metadata or {}).get("graph_candidate_decision_ledger") or []
    root_text: dict[str, str] = {}
    texts: dict[str, list[str]] = {}
    fact_roots: dict[str, set[str]] = {}
    for row in ledger:
        if not isinstance(row, dict) or row.get("authority_pass") is not True:
            continue
        cid = str(row.get("candidate_id") or "").strip()
        ctype = str(row.get("candidate_type") or "")
        if not cid:
            continue
        if ctype == "role_episode_root":
            root_text[cid] = " ".join(
                str(row.get(k) or "")
                for k in ("claim_text", "claim_action", "claim_scope", "claim_outcome", "bundle_theme")
            )
        elif ctype == "leaf_skill":
            texts.setdefault(cid, []).append(
                " ".join(
                    [cid, str(row.get("skill_label") or ""), str(row.get("skill_text") or "")]
                    + [str(ref) for ref in row.get("source_refs") or [] if " " in str(ref)]
                )
            )
        elif ctype == "source_fact":
            fact_roots.setdefault(cid, set()).add(str(row.get("root_id") or ""))
    # Every skill's graph-authored wording (capability, allowed phrases, verified archive
    # snippets) and, through its fact links, the snippets that evidence each source fact.
    fact_snippets: dict[str, list[str]] = {}
    for srow in _graph_skill_rows():
        sid = str(srow.get("skill_id") or "").strip()
        if not sid:
            continue
        surface = _skill_row_surface_text(srow)
        texts.setdefault(sid, []).append(f"{sid} {surface}")
        for fid in srow.get("fact_id_links") or []:
            fact_snippets.setdefault(str(fid).strip(), []).extend(
                str(v) for v in srow.get("source_snippets") or [] if str(v).strip()
            )
    out = {cid: " ".join(parts) for cid, parts in texts.items()}
    out.update(root_text)
    for fid in set(fact_roots) | set(fact_snippets):
        out[fid] = " ".join(
            [root_text.get(r, "") for r in sorted(fact_roots.get(fid, ()))] + fact_snippets.get(fid, [])
        )
    return out


def _graph_skill_rows() -> list[dict[str, Any]]:
    try:
        from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

        rows = load_augmented_skills_graph().get("skill_rows") or []
    except (OSError, ValueError, KeyError):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _skill_row_surface_text(row: dict[str, Any]) -> str:
    from apps_rg.runtime.sections.graph_role_episode_selector import _skill_surface_text

    return _skill_surface_text(row)


def _grounding_tokens(text: str) -> list[str]:
    return [
        tok
        for tok in _GROUNDING_TOKEN_RE.findall(str(text or "").lower().replace("_", " "))
        if len(tok) > 2 and tok not in _STOPWORDS and tok not in _GROUNDING_FRAME_WORDS
    ]


_HYPHEN_COMPOUND_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")


def unsupported_term_tokens(phrase: str, cited_text: str) -> list[str]:
    """Content tokens of ``phrase`` with no prefix match in its own cited evidence text.

    A hyphenated compound whose initials appear in the evidence (human-in-the-loop -> hitl)
    counts as supported, so a spelled-out acronym is not mistaken for an unsupported claim.
    """
    evidence_tokens = set(_GROUNDING_TOKEN_RE.findall(cited_text.lower().replace("_", " ")))
    evidence_prefixes = {tok[:COMPETENCY_GROUNDING_PREFIX_LEN] for tok in evidence_tokens}
    expanded: set[str] = set()
    for compound in _HYPHEN_COMPOUND_RE.findall(str(phrase or "").lower()):
        parts = compound.split("-")
        if "".join(part[0] for part in parts) in evidence_tokens:
            expanded.update(parts)
    return [
        tok
        for tok in _grounding_tokens(phrase)
        if tok not in expanded and tok[:COMPETENCY_GROUNDING_PREFIX_LEN] not in evidence_prefixes
    ]


def _cited_evidence_ids(ids: Iterable[Any]) -> list[str]:
    return [str(x).split("_metric_")[0].strip() for x in ids if str(x).strip()]


def _term_grounding_failure(raw_t: dict[str, Any], text_by_id: Mapping[str, str]) -> dict[str, Any] | None:
    """The grounding gate's verdict for one term: a failure row, or None when the term passes.

    An allocated term (one carrying ``allocation_claim_unit_id``) whose cited ids have no verified
    text fails closed: nothing shows it is worded from evidence. A term outside the allocation keeps
    the older rule and is not scored when its ids have no text.
    """
    phrase = _term_phrase(raw_t)
    unit_id = str(raw_t.get("allocation_claim_unit_id") or "").strip()
    cited = _cited_evidence_ids(list(raw_t.get("source_skill_ids") or []) + list(raw_t.get("source_fact_ids") or []))
    cited_text = " ".join(text_by_id.get(cid, "") for cid in cited)
    content = _grounding_tokens(phrase)
    if not phrase or not content:
        return None
    if not cited_text.strip():
        if not unit_id:
            return None
        return {
            "term": phrase,
            "unsupported_tokens": content,
            "cited_ids": cited,
            "allocation_claim_unit_id": unit_id,
            "no_cited_evidence": True,
        }
    missing = unsupported_term_tokens(phrase, cited_text)
    if len(missing) > COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE * len(content):
        row: dict[str, Any] = {"term": phrase, "unsupported_tokens": missing, "cited_ids": cited}
        if unit_id:
            row["allocation_claim_unit_id"] = unit_id
        return row
    return None


def _grounding_failure_detail(failure: Mapping[str, Any]) -> str:
    if failure.get("no_cited_evidence"):
        return (
            f"{failure.get('allocation_claim_unit_id')} has no verified evidence text for its cited ids "
            f"{list(failure.get('cited_ids') or [])}"
        )
    return f"words not in its own evidence: {failure.get('unsupported_tokens')}"


def check_competency_terms_grounded_in_cited_evidence(
    competencies: list[dict[str, Any]],
    proof_pool_metadata: dict[str, Any] | None,
) -> tuple[bool, str | None, list[dict[str, Any]]]:
    """Each visible term must be worded from the evidence it cites, not merely cite allowlisted IDs.

    ``term_supports_resume_or_graph`` proves the IDs are allowed; this proves the phrase is what
    those IDs say. A term fails when more than ``COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE`` of
    its content words appear nowhere in the wording of its own cited skills and facts. An allocated
    term fails closed when its cited ids have no verified text (including an empty evidence map).
    """
    text_by_id = competencies_cited_evidence_text_by_id(proof_pool_metadata)
    failures: list[dict[str, Any]] = []
    for cat in competencies or []:
        if not isinstance(cat, dict):
            continue
        for raw_t in cat.get("terms") or []:
            if not isinstance(raw_t, dict):
                continue
            failure = _term_grounding_failure(raw_t, text_by_id)
            if failure is not None:
                failures.append(failure)
    if failures:
        first = failures[0]
        if first.get("no_cited_evidence"):
            return False, f"allocated term {first['term'][:60]!r}: {_grounding_failure_detail(first)}", failures
        return False, f"term not worded from its cited evidence: {first['term'][:60]!r} unsupported={first['unsupported_tokens']}", failures
    return True, None, []


def competency_unit_evidence_text(row: Mapping[str, Any], text_by_id: Mapping[str, str]) -> str:
    """Verified root-claim text for one allocated unit, only when the grounding gate scores it.

    Returns the row's ``root_claim_text`` when that exact text (whitespace-normalized, on word
    boundaries) is contained in the gate's own evidence for the row's skill and fact ids
    (``competencies_cited_evidence_text_by_id``), and "" otherwise. Writer and rewrite prompts
    render only this text, so the evidence a prompt shows is a subset of the evidence
    x2_competency_term_grounded_in_cited_evidence scores the unit's term against (fail closed).
    """
    claim = " ".join(str(row.get("root_claim_text") or "").split())
    if not claim:
        return ""
    cited = _cited_evidence_ids([row.get("skill_id"), row.get("fact_id")])
    gate_text = " ".join(" ".join(str(text_by_id.get(cid) or "").split()) for cid in cited)
    return claim if f" {claim} " in f" {gate_text} " else ""


def check_competencies_all_terms_allocated(
    competencies: list[dict[str, Any]],
    proof_pool_metadata: dict[str, Any] | None,
) -> tuple[bool, str | None, dict[str, Any]]:
    """Allocated-only competencies: the visible section is exactly the bundle-bound allocation.

    Active when the section's allocation assignments carry ``competency_bundle_id``. Every visible
    term must carry an allocated ``allocation_claim_unit_id``, each unit must appear exactly once,
    and each unit must sit in the category of its assigned bundle. Inert otherwise.
    """
    plan = (proof_pool_metadata or {}).get("selected_graph_evidence_plan") or {}
    rows = [r for r in (plan.get("allocation_assignments") or []) if isinstance(r, dict)]
    bundle_by_unit = {
        str(r.get("claim_unit_id") or ""): str(r.get("competency_bundle_id") or "")
        for r in rows
        if str(r.get("section_id") or "competencies") == "competencies" and str(r.get("competency_bundle_id") or "").strip()
    }
    if not bundle_by_unit:
        return True, None, {"mode": "inactive"}
    seen: dict[str, int] = {}
    unallocated: list[str] = []
    misplaced: list[str] = []
    for cat in competencies or []:
        if not isinstance(cat, dict):
            continue
        cat_bundle = str(cat.get("competency_bundle_id") or "").strip()
        for raw_t in cat.get("terms") or []:
            phrase = _term_phrase(raw_t)
            unit = str(raw_t.get("allocation_claim_unit_id") or "").strip() if isinstance(raw_t, dict) else ""
            if unit not in bundle_by_unit:
                unallocated.append(phrase[:60])
                continue
            seen[unit] = seen.get(unit, 0) + 1
            if cat_bundle and cat_bundle != bundle_by_unit[unit]:
                misplaced.append(f"{unit}->{cat_bundle} (assigned {bundle_by_unit[unit]})")
    missing = sorted(u for u in bundle_by_unit if u not in seen)
    duplicated = sorted(u for u, n in seen.items() if n > 1)
    observed = {
        "allocated_unit_count": len(bundle_by_unit),
        "unallocated_terms": unallocated,
        "missing_units": missing,
        "duplicated_units": duplicated,
        "misplaced_units": misplaced,
    }
    ok = not (unallocated or missing or duplicated or misplaced)
    reason = None if ok else (
        f"unallocated={len(unallocated)} missing={len(missing)} duplicated={len(duplicated)} misplaced={len(misplaced)}"
    )
    return ok, reason, observed


def _one_token_technical_cap_ok(term: str) -> bool:
    """Heuristic: acronym / product token shapes (GraphRAG, AWS, external model, ChromaDB)."""
    p = term.strip()
    if len(p) < 2:
        return False
    if re.match(r"^[A-Z0-9]{2,}$", p):
        return True
    if re.match(r"^[A-Za-z][A-Za-z0-9./+\-]*(?:[A-Z][a-z0-9]*)+$", p):
        return True
    if re.search(r"\d", p) and re.match(r"^[A-Za-z0-9./+\-]+$", p):
        return True
    return False


def _term_compact_phrase_ok(
    phrase: str,
    *,
    primary_fact_id: str,
    proof_blob_lower: str,
) -> tuple[bool, str | None]:
    """Compact phrase policy (``competencies_term_word_rule``): COMPETENCIES_TERM_MIN_WORDS to
    COMPETENCIES_TERM_MAX_WORDS words; a single token only when grounded or a technical token."""
    p = phrase.strip()
    if not p:
        return False, "empty"
    wc = len(p.split())
    if wc > COMPETENCIES_TERM_MAX_WORDS:
        return False, "over_max_words"
    if wc >= COMPETENCIES_TERM_MIN_WORDS:
        return True, None
    if wc > 1:
        return False, "under_min_words"
    pid = str(primary_fact_id).split("_metric_")[0]
    if pid and _term_primary_support_ok(p, pid, proof_blob_lower):
        return True, None
    if _one_token_technical_cap_ok(p):
        return True, None
    return False, "unsupported_one_token_generic"


def check_competency_schema_top_level(parsed_output: dict[str, Any] | None) -> tuple[bool, str | None]:
    if not parsed_output or not isinstance(parsed_output, dict):
        return False, "missing parsed output"
    if "categories" not in parsed_output and "competencies" not in parsed_output:
        return False, "missing categories or competencies"
    required = ("selected_fact_plan", "claim_ledger", "jd_alignment")
    for k in required:
        if k not in parsed_output:
            return False, f"missing {k}"
    jd = parsed_output.get("jd_alignment")
    if isinstance(jd, dict):
        if jd.get("targeting_only") is not True:
            return False, "jd_alignment.targeting_only must be true"
        if jd.get("jd_used_as_proof") is True:
            return False, "jd_used_as_proof must not be true"
        if jd.get("briefing_used_as_proof") is True:
            return False, "briefing_used_as_proof must not be true"
        if jd.get("companion_context_used_as_proof") is True:
            return False, "companion_context_used_as_proof must not be true"
    else:
        return False, "jd_alignment must be object"
    return True, None


def _ledger_fact_ids(claim_ledger: list[dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    for claim in claim_ledger:
        for fid in claim.get("source_fact_ids") or []:
            ids.add(str(fid).split("_metric_")[0])
        if claim.get("source_fact_id"):
            ids.add(str(claim["source_fact_id"]).split("_metric_")[0])
    return ids


def _flatten_terms(competencies: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for cat in competencies:
        for t in cat.get("terms") or []:
            p = _term_phrase(t)
            if p:
                out.append(p)
    return out


SIBLING_PHRASE_GATE_ID = "x2_competencies_no_shared_qualifying_phrase"


def competency_sibling_phrase_repeats(competencies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Terms that share more qualifying phrases with an earlier term of their own category than allowed.

    The prompt rule is ``COMPETENCY_SIBLING_PHRASE_RULE``: two terms of one category share at most
    ``COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES`` qualifying phrases. The later term of the pair is the
    one charged (as the duplicate-variant gates charge the later term). Each row names the term, its
    unit id, the earlier sibling and the shared phrases.
    """
    out: list[dict[str, Any]] = []
    for cat in competencies or []:
        if not isinstance(cat, Mapping):
            continue
        earlier: list[str] = []
        for raw_t in cat.get("terms") or []:
            phrase = _term_phrase(raw_t)
            if not phrase:
                continue
            for sibling in earlier:
                shared = competency_shared_qualifying_phrases(phrase, sibling)
                if len(shared) > COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES:
                    out.append({
                        "term": phrase,
                        "allocation_claim_unit_id": (
                            str(raw_t.get("allocation_claim_unit_id") or "").strip() if isinstance(raw_t, Mapping) else ""
                        ),
                        "sibling": sibling,
                        "shared": shared,
                    })
                    break
            earlier.append(phrase)
    return out


def _sibling_phrase_detail(row: Mapping[str, Any]) -> str:
    shared = ", ".join(f"'{p}'" for p in row.get("shared") or ())
    return (
        f"shares the qualifying phrases {shared} with the earlier term {row.get('sibling')!r} of its category "
        f"(at most {COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES} allowed); word it from its own row's skill "
        "wording and verified evidence"
    )


ECHO_GATE_ID = "x2_competencies_no_heading_or_term_echo"


def competency_heading_and_term_echoes(competencies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Terms and headings that say what another heading or term of the grid already says.

    The prompt rule is ``COMPETENCY_ECHO_RULE``. Every term is compared with every printed heading, its own
    category's first, and with every earlier term; the later term of a pair is charged. Every heading is
    compared with every earlier heading. A one-word overlap is no repeat between two terms or two headings
    ("Analytics" may stand in both). Rows name the phrase, its unit id ("" for a heading), what it repeats
    and whether that is a ``heading`` or a ``term``.
    """
    from apps_rg.runtime.sections.competency_category_labels import printed_category_heading

    cats = [c for c in competencies or [] if isinstance(c, Mapping)]
    headings = [printed_category_heading(c) for c in cats]
    out: list[dict[str, Any]] = []

    def repeats(a: str, b: str) -> bool:
        return competency_phrase_echoes(a, b, min_shared=2) or competency_phrase_echoes(b, a, min_shared=2)

    def add(phrase: str, uid: str, kind: str, of: str) -> None:
        out.append({"phrase": phrase, "allocation_claim_unit_id": uid, "repeats": of, "repeats_kind": kind})

    earlier: list[str] = []
    for idx, cat in enumerate(cats):
        same = next((h for h in headings[:idx] if repeats(headings[idx], h)), None)
        if same is not None:
            add(headings[idx], "", "heading", same)
        others = [h for i, h in enumerate(headings) if i != idx]
        for raw_t in cat.get("terms") or []:
            phrase = _term_phrase(raw_t)
            if not phrase:
                continue
            uid = str(raw_t.get("allocation_claim_unit_id") or "").strip() if isinstance(raw_t, Mapping) else ""
            heading = next((h for h in [headings[idx], *others] if competency_term_repeats_heading(phrase, h)), None)
            sibling = next((t for t in earlier if repeats(phrase, t)), None)
            if heading is not None:
                add(phrase, uid, "heading", heading)
            elif sibling is not None:
                add(phrase, uid, "term", sibling)
            earlier.append(phrase)
    return out


def _echo_detail(row: Mapping[str, Any]) -> str:
    return (
        f"repeats the {row.get('repeats_kind')} {row.get('repeats')!r}; name what this row's skill adds beyond it, "
        "from its own skill wording or verified evidence"
    )


def _bullet_restatement(term: str, bullet_lower: list[str]) -> bool:
    tn = term.lower().strip()
    if len(tn) < COMPETENCY_BULLET_RESTATEMENT_MIN_CHARS:
        return False
    for b in bullet_lower:
        if tn in b:
            return True
    return False


def _sentence_like_term(term: str) -> bool:
    """x2_no_full_sentences per-term predicate: sentence punctuation, 10+ words, or an article opener."""
    tl = term.strip()
    if re.search(r"[.!?]\s", tl) or (tl.endswith(".") and len(tl) > 1):
        return True
    if len(tl.split()) > 9:
        return True
    return bool(re.match(r"^(the|a|an)\s+\w+", tl, re.I))


def _bullet_marker_term(term: str) -> bool:
    """x2_no_bullet_format per-term predicate."""
    return term.strip().startswith(("-", "*", "•", "·"))


def _jd_only_phrase(term: str, jd_text: str, proof_blob_lower: str) -> str | None:
    """x2_no_jd_only_skills per-term predicate: the JD phrase the term lifts without C0 support."""
    copied, phrase = has_jd_phrase_copy(term, jd_text, max_words=3)
    if copied and phrase and not copied_phrase_stated_in(phrase, proof_blob_lower):
        return phrase
    return None


def _briefing_only_phrase(term: str, briefing: str, jd_text: str, proof_blob_lower: str) -> str | None:
    """x2_no_briefing_only_skills per-term predicate: the briefing/target phrase lifted without C0 support."""
    if briefing:
        copied, phrase = has_jd_phrase_copy(term, briefing, max_words=3)
        if copied and phrase and not copied_phrase_stated_in(phrase, proof_blob_lower):
            return phrase
    t_low = term.lower()
    br_and_jd_low = f"{briefing} {jd_text}".lower()
    for leak_phrase in _TARGET_OPERATING_LEAK_PHRASES:
        if leak_phrase in t_low and leak_phrase in br_and_jd_low and leak_phrase not in proof_blob_lower:
            return leak_phrase
    return None


def keyword_stuffing_words(term: str) -> list[str]:
    """The words of one term that x2_no_keyword_stuffing counts (3+ letters, not a stopword)."""
    return [w for w in re.findall(r"[a-z]{3,}", str(term or "").lower()) if w not in _STOPWORDS]


def keyword_stuffing_word_counts(competencies: list[dict[str, Any]]) -> dict[str, int]:
    freq: dict[str, int] = {}
    for t in _flatten_terms(competencies if isinstance(competencies, list) else []):
        for w in keyword_stuffing_words(t):
            freq[w] = freq.get(w, 0) + 1
    return freq


def keyword_stuffing_overloaded_words(competencies: list[dict[str, Any]]) -> list[tuple[str, int]]:
    """Words over the x2_no_keyword_stuffing limit, most repeated first (what a repair must cut)."""
    freq = keyword_stuffing_word_counts(competencies)
    return sorted(
        ((w, n) for w, n in freq.items() if n > COMPETENCY_MAX_CONTENT_WORD_REPEAT),
        key=lambda kv: (-kv[1], kv[0]),
    )


def _tool_unsupported(term: str, resume_blob: str) -> str | None:
    low = term.lower()
    for tok in _FORBIDDEN_SYNTHETIC_VENDOR_TOKENS:
        if re.search(rf"\b{re.escape(tok)}\b", low):
            return tok
    blob = resume_blob.lower()
    for tok in _TOOL_HALLUCINATION_TOKENS:
        if tok in low and tok not in blob:
            return tok
    return None


def find_opaque_internal_shorthand(term: str, proof_text: str = "") -> str | None:
    """Return the matched opaque internal runtime/pipeline shorthand, or None if executive-readable.

    Besides the fixed shorthand phrases, a term may not spell a name coined inside the candidate's
    engine: the same names that keep a skill out of the Skills section
    (``competency_skill_clarity.coined_internal_name_in``), so the producer and this gate share one rule.
    A name the verified proof text (``proof_text``) itself writes is resume vocabulary, not coined.
    The engine component phrases the writer is told to leave out (``COMPETENCY_ENGINE_COMPONENT_PHRASES``)
    are refused whatever the proof text writes: the skill row's own engine note is what spells them. So are two
    ordinary words joined by a slash (``COMPETENCY_SLASH_RULE``).
    """
    from apps_rg.runtime.sections.competency_skill_clarity import coined_internal_name_in

    low = " ".join(str(term or "").strip().lower().split())
    if not low:
        return None
    for phrase in _OPAQUE_INTERNAL_SHORTHAND_PHRASES:
        if phrase in low:
            return phrase
    slash = COMPETENCY_SLASH_SHORTHAND_RE.search(str(term or ""))
    if slash:
        return slash.group(0)
    coined = coined_internal_name_in(str(term or ""), public_text=proof_text)
    if coined:
        return coined
    plain = low.replace("-", " ")
    return next((phrase for phrase in COMPETENCY_ENGINE_COMPONENT_PHRASES if phrase in plain), None)


def check_engineering_leadership_category_routing(
    competencies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    """Fail closed if ccb_engineering_leadership receives cloud-infrastructure strategy or insurer security/standards readiness."""
    for cat in competencies if isinstance(competencies, list) else []:
        if not isinstance(cat, dict):
            continue
        bid = str(cat.get("competency_bundle_id") or "").strip().lower()
        disp = str(cat.get("resume_display_label") or cat.get("category_label") or "").strip().lower()
        if bid != "ccb_engineering_leadership" and disp != "executive ai & engineering leadership":
            continue
        for raw_t in cat.get("terms") or []:
            phrase = _term_phrase(raw_t)
            low = " ".join(phrase.lower().split())
            for bad_phrase in _ENGINEERING_LEADERSHIP_FORBIDDEN_CLOUD_SECURITY_PHRASES:
                if bad_phrase in low:
                    return (
                        False,
                        f"ccb_engineering_leadership misrouted cloud/security term ({bad_phrase!r}): {phrase!r} "
                        "(route to ccb_distributed_systems_engineering or ccb_runtime_governance)",
                    )
            if isinstance(raw_t, dict):
                cited_ids = {
                    str(x).strip().lower()
                    for x in [
                        raw_t.get("source_fact_id"),
                        *(raw_t.get("source_fact_ids") or []),
                        *(raw_t.get("source_skill_ids") or []),
                        *(raw_t.get("graph_skill_node_ids") or []),
                    ]
                    if str(x or "").strip()
                }
                bad_fids = sorted(
                    cid for cid in cited_ids if cid in _ENGINEERING_LEADERSHIP_FORBIDDEN_CLOUD_SECURITY_FIDS
                )
                if bad_fids:
                    return (
                        False,
                        f"ccb_engineering_leadership misrouted cloud/security source_id ({bad_fids[0]!r}): {phrase!r} "
                        "(route to ccb_distributed_systems_engineering or ccb_runtime_governance)",
                    )
    return True, None


def find_bullet_restatement_term(
    competencies: list[dict[str, Any]],
    bullet_texts_lower: list[str],
) -> str | None:
    for t in _flatten_terms(competencies):
        if _bullet_restatement(t, bullet_texts_lower):
            return t
    return None


# X2 gates whose table verdict is one predicate per visible term (evaluated with the term's own
# category as context): the table passes such a gate exactly when every term passes it. A unit
# "passes every per-term gate" when its own term passes them all; the bounded Skills rewrite freezes
# exactly those units. The credential gates' category-label part is category-level, not per term.
COMPETENCY_PER_TERM_GATE_IDS: tuple[str, ...] = (
    "x2_competencies_no_reserved_certification_category",
    "x2_competencies_no_credential_relisting",
    "x2_competencies_no_low_rigor_two_word_items",
    "x2_competencies_no_metrics_as_skills_without_capability_context",
    "x2_competencies_no_fragment_or_one_word_terms",
    "x2_competencies_no_all_generic_skill_phrase",
    "x2_competency_term_compact_word_count",
    "x2_no_full_sentences",
    "x2_no_bullet_format",
    "x2_competency_term_supported",
    "x2_competency_term_grounded_in_cited_evidence",
    "x2_no_jd_only_skills",
    "x2_competency_jd_mirroring_within_limit",
    "x2_no_briefing_only_skills",
    "x2_no_bullet_outcome_restatement",
    "x2_no_unsupported_tools_frameworks_models",
    "x2_competencies_no_opaque_internal_shorthand",
    "x2_competencies_engineering_leadership_routing",
)
# Grid-wide repetition gates: a unit is charged with one when its term carries a word over the limit.
COMPETENCY_REPETITION_GATE_IDS: tuple[str, ...] = (
    "x2_competencies_keyword_repetition_limit",
    "x2_no_keyword_stuffing",
)
# Pairwise duplicate gates: the later term of a duplicate or containing pair is charged.
COMPETENCY_DUPLICATE_GATE_IDS: tuple[str, ...] = (
    "x2_duplicate_variants_collapsed",
    "x2_competency_duplicate_variant_absent",
)
# Sibling-phrase gate: the later term of a same-category pair that shares too many qualifying phrases.
COMPETENCY_SIBLING_PHRASE_GATE_IDS: tuple[str, ...] = (SIBLING_PHRASE_GATE_ID,)
# Echo gate: a term that repeats a heading, or an earlier term, is charged; two headings are section-level.
COMPETENCY_ECHO_GATE_IDS: tuple[str, ...] = (ECHO_GATE_ID,)
# Section overlap gate: a rare signature term (or figure) named by more terms than the overlap policy
# allows is charged to the holders that must drop it (``competency_overlap_unit_charges``).
COMPETENCY_OVERLAP_GATE_IDS: tuple[str, ...] = ("x2_overlap_engine",)
# Allocation-structure gates: placement and membership are allocation facts, rebuilt from the
# allocation (``competency_term_slots.competency_allocation_structure``) and never sent to the
# model for rewording; an allocated unit with no term is sent so the model can phrase it.
COMPETENCY_ALLOCATION_STRUCTURE_GATE_IDS: tuple[str, ...] = (
    "x2_competencies_all_terms_allocated",
    "x2_resume_graph_claim_binding",
)


def competency_overlap_unit_charges(
    competencies: list[dict[str, Any]],
    *,
    charged_unit_ids: Iterable[str] = (),
) -> tuple[dict[str, list[str]], bool]:
    """``x2_overlap_engine`` findings charged to units: (details per unit id, all findings attributed).

    The gate fails when a rare signature term (or a figure) appears in more terms than the overlap
    policy allows (``max_signature_term_occurrences_per_resume``). Rule: the first ``cap`` holders in
    section order keep it, preferring holders not in ``charged_unit_ids`` (units already sent for
    another failure, whose rewrite may drop the term anyway); every other holder is charged with
    dropping it. Keeping one holder instead of charging all of them leaves the term in the section
    exactly as often as the cap allows and rewords the fewest units: holders reworded independently
    cannot agree on which of them keeps it. The flag is False when a finding is not a repeated term or
    figure held by allocated units; the caller then treats the gate as section-level.
    """
    from apps_rg.runtime.quality.overlap_engine import (
        competency_term_slot_id,
        evaluate_competencies_section_overlap,
        load_default_overlap_policy,
    )

    report = evaluate_competencies_section_overlap(competencies if isinstance(competencies, list) else [])
    if report.passed:
        return {}, True
    unit_by_slot: dict[str, str] = {}
    for c_idx, cat in enumerate(competencies or (), start=1):
        if not isinstance(cat, Mapping):
            continue
        for t_idx, raw in enumerate(cat.get("terms") or (), start=1):
            uid = str(raw.get("allocation_claim_unit_id") or "").strip() if isinstance(raw, Mapping) else ""
            if uid:
                unit_by_slot[competency_term_slot_id(c_idx, t_idx)] = uid
    policy = load_default_overlap_policy()
    already = {str(u) for u in charged_unit_ids}
    charges: dict[str, list[str]] = {}
    attributed = all(
        f.finding_type in {"REPEATED_SIGNATURE_TERM", "REPEATED_NUMBER_UNIT"} for f in report.findings
    )
    for repeated, cap, kind in (
        (report.repeated_signature_terms, policy.max_signature_term_occurrences_per_resume, "signature term"),
        (report.repeated_numbers, policy.max_number_unit_occurrences_per_resume, "figure"),
    ):
        for token, slots in sorted(repeated.items()):
            holders = [unit_by_slot.get(slot, "") for slot in slots]
            if not all(holders):
                attributed = False
                continue
            holders = list(dict.fromkeys(holders))
            keepers = sorted(holders, key=lambda u: (u in already, holders.index(u)))[: max(0, int(cap))]
            for uid in holders:
                if uid in keepers:
                    continue
                charges.setdefault(uid, []).append(
                    f"names the {kind} {token!r}, which {', '.join(keepers) or 'another term'} already "
                    f"name(s); at most {cap} term(s) may name it, so drop it from this term"
                )
    return charges, attributed


def competency_section_level_failures(
    failed_gates: Iterable[Any],
    unit_failures: Mapping[str, list[Mapping[str, str]]],
) -> list[dict[str, str]]:
    """Failing X2 gates that no single unit is charged with: the section as a whole fails them.

    ``failed_gates`` are X2 rows (dicts with ``gate_id``/``pass``/``failure_reason`` or gate
    results); ``unit_failures`` is ``competency_unit_gate_failures`` output. A failing gate is
    section-level when no unit is charged with it, except the allocation-structure gates (rebuilt
    from the allocation) and the judge-row gates (``x2_x1d_*``, not wording). Role alignment, the
    rigor and technical-density floors, labels and any gate added later all land here, so the
    bounded rewrite sends every unit rather than freezing the units that cause the failure.
    """
    charged = {str(row.get("gate_id") or "") for rows in unit_failures.values() for row in rows}
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for gate in failed_gates or []:
        if isinstance(gate, Mapping):
            gid = str(gate.get("gate_id") or "")
            passed = bool(gate.get("pass", gate.get("pass_", False)))
            reason = gate.get("failure_reason") or gate.get("observed_value")
        else:
            gid = str(getattr(gate, "gate_id", "") or "")
            passed = bool(getattr(gate, "pass_", False))
            reason = getattr(gate, "failure_reason", None) or getattr(gate, "observed_value", None)
        if (
            passed
            or not gid
            or gid in seen
            or gid.startswith("x2_x1d_")
            or gid in COMPETENCY_ALLOCATION_STRUCTURE_GATE_IDS
            or gid in charged
        ):
            continue
        seen.add(gid)
        out.append({"gate_id": gid, "reason": " ".join(str(reason or "fails").split())[:240]})
    return out


def competency_unit_gate_failures(
    competencies: list[dict[str, Any]],
    *,
    proof_pool_metadata: dict[str, Any] | None,
    resume_support_blob: str = "",
    c0_proof_blob: str | None = None,
    jd_text: str = "",
    briefing_text: str = "",
    bullet_texts_lower: list[str] | None = None,
    allowed_fact_ids: set[str] | None = None,
    evidence_text_by_id: Mapping[str, str] | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Per allocated unit, the X2 gates its own visible term fails; units that pass every gate are absent.

    Takes the same inputs as ``run_competencies_x2_gates``. Each per-term gate
    (``COMPETENCY_PER_TERM_GATE_IDS``) runs the same predicate X2 applies to every term, on this
    unit's term with its category's context. Grid-wide gates are charged to the units that cause
    them: the repetition gates (``COMPETENCY_REPETITION_GATE_IDS``) to every term carrying a word
    over the limit, the duplicate-variant gates and the sibling-phrase gate to the later term of the
    pair, the echo gate to the term that repeats a heading or an earlier term, and
    ``x2_overlap_engine`` to the holders that must drop a repeated signature term or figure
    (``competency_overlap_unit_charges``; nothing is charged when a finding cannot be attributed,
    so ``competency_section_level_failures`` reports the gate as section-level). Rows are
    ``{"gate_id", "detail"}``; ``x2_competency_term_supported`` runs only when ``allowed_fact_ids``
    is given. ``evidence_text_by_id`` reuses a precomputed ``competencies_cited_evidence_text_by_id``.
    """
    from apps_rg.runtime.sections.competencies_certification_contract import is_credential_competency_term
    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_no_all_generic_skill_phrase,
        check_competencies_no_fragment_or_one_word_terms,
        check_competencies_no_low_rigor_two_word_items,
        check_competencies_no_metrics_as_skills_without_capability_context,
        competency_content_words,
        competency_overloaded_words,
    )

    cats = [c for c in competencies or [] if isinstance(c, dict)]
    text_by_id = (
        evidence_text_by_id
        if evidence_text_by_id is not None
        else competencies_cited_evidence_text_by_id(proof_pool_metadata)
    )
    blob = (c0_proof_blob if c0_proof_blob is not None else resume_support_blob or "").lower()
    briefing = str(briefing_text or "").strip()
    jd = str(jd_text or "")
    bullets = list(bullet_texts_lower or [])
    skill_allow = {
        str(sid).strip()
        for sid in ((proof_pool_metadata or {}).get("c03_selected_skill_ids") or [])
        if str(sid).strip()
    }
    over_content = dict(competency_overloaded_words(cats))
    over_stuffing = dict(keyword_stuffing_overloaded_words(cats))
    probe_checks = (
        ("x2_competencies_no_low_rigor_two_word_items", check_competencies_no_low_rigor_two_word_items),
        (
            "x2_competencies_no_metrics_as_skills_without_capability_context",
            check_competencies_no_metrics_as_skills_without_capability_context,
        ),
        ("x2_competencies_no_fragment_or_one_word_terms", check_competencies_no_fragment_or_one_word_terms),
        ("x2_competencies_no_all_generic_skill_phrase", check_competencies_no_all_generic_skill_phrase),
        ("x2_competencies_engineering_leadership_routing", check_engineering_leadership_category_routing),
    )
    out: dict[str, list[dict[str, str]]] = {}
    sibling_repeats = {row["allocation_claim_unit_id"]: row for row in competency_sibling_phrase_repeats(cats)}
    echoes = {
        row["allocation_claim_unit_id"]: row
        for row in competency_heading_and_term_echoes(cats)
        if row["allocation_claim_unit_id"]
    }
    seen_lower: list[str] = []
    for cat in cats:
        context = {k: v for k, v in cat.items() if k != "terms"}
        for raw_t in cat.get("terms") or []:
            phrase = _term_phrase(raw_t)
            if not phrase:
                continue
            low = phrase.lower().strip()
            dup_of = next(
                (a for a in seen_lower if a == low or (len(a) >= 10 and len(low) >= 10 and (a in low or low in a))),
                None,
            )
            seen_lower.append(low)
            uid = str(raw_t.get("allocation_claim_unit_id") or "").strip() if isinstance(raw_t, dict) else ""
            if not uid:
                continue
            rows: list[dict[str, str]] = []

            def fail(gate_id: str, detail: str) -> None:
                rows.append({"gate_id": gate_id, "detail": detail})

            if is_credential_competency_term(phrase):
                for gate_id in ("x2_competencies_no_reserved_certification_category", "x2_competencies_no_credential_relisting"):
                    fail(gate_id, "names a credential; credentials belong to the certifications section")
            probe = [{**context, "terms": [raw_t]}]
            for gate_id, check in probe_checks:
                ok, why = check(probe)
                if not ok:
                    fail(gate_id, str(why or "fails"))
            pid = str(raw_t.get("source_fact_id") or "").split("_metric_")[0]
            ok_w, why_w = _term_compact_phrase_ok(phrase, primary_fact_id=pid, proof_blob_lower=blob)
            if not ok_w:
                fail("x2_competency_term_compact_word_count", f"{why_w} ({len(phrase.split())} words)")
            if _sentence_like_term(phrase):
                fail("x2_no_full_sentences", "reads as a sentence, not a noun phrase")
            if _bullet_marker_term(phrase):
                fail("x2_no_bullet_format", "starts with a bullet marker")
            if allowed_fact_ids is not None and not term_supports_resume_or_graph(
                raw_t,
                allowed_fact_ids=allowed_fact_ids,
                allowed_skill_ids=skill_allow,
                resume_support_blob_lower=blob,
            ):
                fail("x2_competency_term_supported", "its cited ids do not support it")
            grounding = _term_grounding_failure(raw_t, text_by_id)
            if grounding is not None:
                fail("x2_competency_term_grounded_in_cited_evidence", _grounding_failure_detail(grounding))
            jd_hit = _jd_only_phrase(phrase, jd, blob)
            if jd_hit:
                for gate_id in ("x2_no_jd_only_skills", "x2_competency_jd_mirroring_within_limit"):
                    fail(gate_id, f"lifts the job-description phrase {jd_hit!r}, which no verified fact states")
            if briefing or jd:
                br_hit = _briefing_only_phrase(phrase, briefing, jd, blob)
                if br_hit:
                    fail("x2_no_briefing_only_skills", f"lifts the target phrase {br_hit!r}, which no verified fact states")
            if _bullet_restatement(phrase, bullets):
                fail("x2_no_bullet_outcome_restatement", "restates an experience bullet")
            tool_hit = _tool_unsupported(phrase, blob)
            if tool_hit:
                fail("x2_no_unsupported_tools_frameworks_models", f"names {tool_hit!r}, which no verified fact states")
            shorthand_hit = find_opaque_internal_shorthand(phrase, blob)
            if shorthand_hit:
                fail("x2_competencies_no_opaque_internal_shorthand", f"internal shorthand {shorthand_hit!r}")
            if dup_of is not None:
                for gate_id in ("x2_duplicate_variants_collapsed", "x2_competency_duplicate_variant_absent"):
                    fail(gate_id, f"duplicates or contains the earlier term {dup_of!r}")
            if uid in sibling_repeats:
                fail(SIBLING_PHRASE_GATE_ID, _sibling_phrase_detail(sibling_repeats[uid]))
            if uid in echoes:
                fail(ECHO_GATE_ID, _echo_detail(echoes[uid]))
            for word in dict.fromkeys(competency_content_words(phrase)):
                if word in over_content:
                    fail(
                        "x2_competencies_keyword_repetition_limit",
                        f"repeats {word!r} ({over_content[word]}x in the section, max {COMPETENCY_MAX_CONTENT_WORD_REPEAT}x)",
                    )
            for word in dict.fromkeys(keyword_stuffing_words(phrase)):
                if word in over_stuffing:
                    fail(
                        "x2_no_keyword_stuffing",
                        f"repeats {word!r} ({over_stuffing[word]}x in the section, max {COMPETENCY_MAX_CONTENT_WORD_REPEAT}x)",
                    )
            if rows:
                out[uid] = rows
    overlap_charges, overlap_attributed = competency_overlap_unit_charges(cats, charged_unit_ids=out)
    if overlap_attributed:
        for uid, details in overlap_charges.items():
            out.setdefault(uid, []).extend({"gate_id": "x2_overlap_engine", "detail": d} for d in details)
    return out


def run_competencies_x2_gates(
    *,
    competencies: list[dict[str, Any]],
    parsed_output: dict[str, Any] | None,
    claim_ledger: list[dict[str, Any]],
    jd_text: str,
    briefing_text: str = "",
    bullet_texts_lower: list[str],
    resume_support_blob: str,
    c0_proof_blob: str | None = None,
    allowed_fact_ids: set[str],
    runtime_generation_status: str,
    cli_provider: str | None = None,
    live_preflight_blocked: bool = False,
    provider_requested: str | None = None,
    provider_attempted: str | None = None,
    model_name: str | None = None,
    raw_output: str | None = None,
    x1d_judges: list[dict[str, Any]] | None = None,
    artifacts_dir: Any | None = None,
    text_claim_coverage: dict[str, Any] | None = None,
    srfs_source_fact_slice_gate_active: bool = False,
    proof_pool_metadata: dict[str, Any] | None = None,
    proof_pool_ref: str = "",
    proof_pool_digest: str = "",
) -> list[X2GateResult]:
    gates: list[X2GateResult] = []
    proof_blob = (c0_proof_blob if c0_proof_blob is not None else resume_support_blob).lower()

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

    n_cats = len(competencies) if isinstance(competencies, list) else 0
    from apps_rg.runtime.sections.competencies_certification_contract import (
        check_competencies_no_reserved_certification_category,
    )

    cert_cat_ok, cert_cat_reason = check_competencies_no_reserved_certification_category(competencies)
    add(
        "x2_competencies_no_reserved_certification_category",
        cert_cat_ok,
        cert_cat_reason or "ok",
        "no_cert_credentials_category_or_terms",
        None if cert_cat_ok else cert_cat_reason,
    )

    from apps_rg.runtime.sections.competencies_rigor import (
        MAX_CATEGORY_COUNT,
        MAX_ITEMS_PER_CATEGORY,
        MIN_CATEGORY_COUNT,
        MIN_ITEMS_PER_CATEGORY,
        allocated_competency_term_counts,
        check_competencies_category_count,
        check_competencies_min_items_per_category,
        competency_category_min_items,
        check_competencies_no_credential_relisting,
        check_competencies_no_low_rigor_two_word_items,
        check_competencies_no_metric_ids_in_source_fact_ids,
        check_competencies_no_metrics_as_skills_without_capability_context,
        check_competencies_no_all_generic_skill_phrase,
        check_competencies_visible_terms_svp_agentic_richness,
        check_competencies_keyword_repetition_limit,
        check_competencies_role_alignment_terms,
    )

    cat_ok, cat_reason = check_competencies_category_count(competencies)
    add(
        "x2_competencies_min_category_count",
        cat_ok,
        n_cats,
        f"{MIN_CATEGORY_COUNT}-{MAX_CATEGORY_COUNT}",
        None if cat_ok else cat_reason,
    )

    # The allocation's planned terms per bundle set a shrunk category's floor (competency_category_min_items).
    allocated_term_counts = allocated_competency_term_counts(
        ((proof_pool_metadata or {}).get("selected_graph_evidence_plan") or {}).get("allocation_assignments")
    )
    items_ok, items_reason = check_competencies_min_items_per_category(
        competencies, allocated_term_counts=allocated_term_counts
    )
    shrunk_floors = {
        bundle_id: count for bundle_id, count in sorted(allocated_term_counts.items()) if count < MIN_ITEMS_PER_CATEGORY
    }
    add(
        "x2_competencies_min_items_per_category",
        items_ok,
        items_reason or "ok",
        f"{MIN_ITEMS_PER_CATEGORY}-{MAX_ITEMS_PER_CATEGORY}"
        + (f" (allocation-planned floors: {shrunk_floors})" if shrunk_floors else ""),
        None if items_ok else items_reason,
    )

    cred_ok, cred_reason = check_competencies_no_credential_relisting(competencies)
    add(
        "x2_competencies_no_credential_relisting",
        cred_ok,
        cred_reason or "ok",
        "no_credential_names_in_competencies",
        None if cred_ok else cred_reason,
    )

    rigor_ok, rigor_reason = check_competencies_no_low_rigor_two_word_items(competencies)
    add(
        "x2_competencies_no_low_rigor_two_word_items",
        rigor_ok,
        rigor_reason or "ok",
        "no_generic_two_word_scraps",
        None if rigor_ok else rigor_reason,
    )

    role_ok, role_reason = check_competencies_role_alignment_terms(competencies)
    add(
        "x2_competencies_role_alignment_terms",
        role_ok,
        role_reason or "ok",
        "min_distinct_executive_platform_terms",
        None if role_ok else role_reason,
    )

    metrics_ok, metrics_reason = check_competencies_no_metrics_as_skills_without_capability_context(
        competencies
    )
    add(
        "x2_competencies_no_metrics_as_skills_without_capability_context",
        metrics_ok,
        metrics_reason or "ok",
        "metrics_need_capability_context",
        None if metrics_ok else metrics_reason,
    )

    metric_ids_ok, metric_ids_reason = check_competencies_no_metric_ids_in_source_fact_ids(competencies)
    add(
        "x2_competencies_no_metric_ids_in_source_fact_ids",
        metric_ids_ok,
        metric_ids_reason or "ok",
        "no_metric_ids_in_competency_source_fact_ids",
        None if metric_ids_ok else metric_ids_reason,
    )

    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_approved_category_labels,
        check_competencies_no_fragment_or_one_word_terms,
        check_competencies_term_support_ids_present,
    )

    label_ok, label_reason = check_competencies_approved_category_labels(competencies)
    add(
        "x2_competencies_approved_category_labels",
        label_ok,
        label_reason or "ok",
        "taxonomy_labels_only",
        None if label_ok else label_reason,
    )

    ids_ok, ids_reason = check_competencies_term_support_ids_present(competencies)
    add(
        "x2_competencies_term_support_ids_present",
        ids_ok,
        ids_reason or "ok",
        "source_fact_ids_or_source_skill_ids",
        None if ids_ok else ids_reason,
    )

    frag_ok, frag_reason = check_competencies_no_fragment_or_one_word_terms(competencies)
    add(
        "x2_competencies_no_fragment_or_one_word_terms",
        frag_ok,
        frag_reason or "ok",
        "no_fragments_bare_verbs_one_word",
        None if frag_ok else frag_reason,
    )

    generic_ok, generic_reason = check_competencies_no_all_generic_skill_phrase(competencies)
    add(
        "x2_competencies_no_all_generic_skill_phrase",
        generic_ok,
        generic_reason or "ok",
        "no_all_generic_token_phrases",
        None if generic_ok else generic_reason,
    )

    richness_ok, richness_reason = check_competencies_visible_terms_svp_agentic_richness(competencies)
    add(
        "x2_competencies_visible_terms_svp_agentic_richness",
        richness_ok,
        richness_reason or "ok",
        "visible terms are 5+ word SVP/agentic mechanism phrases, not mundane skill scraps",
        None if richness_ok else richness_reason,
    )

    repeat_ok, repeat_reason = check_competencies_keyword_repetition_limit(competencies)
    add(
        "x2_competencies_keyword_repetition_limit",
        repeat_ok,
        repeat_reason or "ok",
        "<=3 repeat per substantive token",
        None if repeat_ok else repeat_reason,
    )

    format_ok = True
    fmt_reason = None
    if not cat_ok:
        format_ok = False
        fmt_reason = "wrong category count"
    else:
        for i, cat in enumerate(competencies):
            if not isinstance(cat, dict):
                format_ok = False
                fmt_reason = f"category {i} not object"
                break
            label = str(cat.get("category_label", "")).strip()
            terms = cat.get("terms")
            sf = cat.get("source_fact_ids")
            if not label or len(label) > 72 or ":" in label or "\n" in label:
                format_ok = False
                fmt_reason = f"bad category_label idx {i}"
                break
            if (
                not isinstance(terms, list)
                or len(terms) < competency_category_min_items(cat, allocated_term_counts)
                or len(terms) > MAX_ITEMS_PER_CATEGORY
            ):
                format_ok = False
                fmt_reason = f"terms count idx {i}"
                break
            if not isinstance(sf, list) or not sf:
                format_ok = False
                fmt_reason = f"source_fact_ids idx {i}"
                break
            for t in terms:
                if not isinstance(t, dict) or not _term_phrase(t):
                    format_ok = False
                    fmt_reason = f"terms must be structured objects idx {i}"
                    break
            if not format_ok:
                break
    add(
        "x2_competency_format_category_colon_terms",
        format_ok,
        fmt_reason or "ok",
        "label+terms[]+source_fact_ids[]",
        None if format_ok else fmt_reason,
    )

    claim_nonempty_ok = True
    claim_nonempty_reason: str | None = None
    for i, row in enumerate(claim_ledger):
        if not isinstance(row, dict):
            claim_nonempty_ok = False
            claim_nonempty_reason = f"claim_ledger row {i} not object"
            break
        ct = str(row.get("claim_text", "") or "").strip()
        if not ct:
            claim_nonempty_ok = False
            claim_nonempty_reason = f"claim_ledger row {i} empty claim_text"
            break
    add(
        "x2_claim_ledger_claim_text_non_empty",
        claim_nonempty_ok,
        claim_nonempty_reason or "ok",
        "non_empty_claim_text",
        None if claim_nonempty_ok else claim_nonempty_reason,
    )

    word_ok = True
    word_bad = None
    for cat in competencies if isinstance(competencies, list) else []:
        if not isinstance(cat, dict):
            continue
        for raw_t in cat.get("terms") or []:
            phrase = _term_phrase(raw_t)
            pid = ""
            if isinstance(raw_t, dict):
                pid = str(raw_t.get("source_fact_id") or "").split("_metric_")[0]
            ok_w, _why = _term_compact_phrase_ok(
                phrase,
                primary_fact_id=pid,
                proof_blob_lower=proof_blob,
            )
            if not ok_w:
                word_ok = False
                word_bad = phrase
                break
        if not word_ok:
            break
    add(
        "x2_competency_term_compact_word_count",
        word_ok,
        word_bad or "ok",
        "5-7 words typical; 1-token only when resume-grounded or technical/acronym token; hard max 7 words",
        None if word_ok else "Term violates compact phrase policy (too long or unsupported one-token).",
    )

    all_text = " ".join(
        [str(c.get("category_label", "")) for c in competencies]
        + _flatten_terms(competencies)
        if isinstance(competencies, list)
        else []
    )
    sentence_like = False
    reason_sn = None
    for t in _flatten_terms(competencies):
        if _sentence_like_term(t):
            sentence_like = True
            reason_sn = t
            break
    add(
        "x2_no_full_sentences",
        not sentence_like,
        reason_sn or "ok",
        "short noun phrases",
        None if not sentence_like else "Sentence-like term or label.",
    )

    bullet_fmt_bad = None
    for t in _flatten_terms(competencies):
        if _bullet_marker_term(t):
            bullet_fmt_bad = t
            break
    add(
        "x2_no_bullet_format",
        bullet_fmt_bad is None,
        bullet_fmt_bad or "ok",
        "no leading bullet chars",
        None if bullet_fmt_bad is None else "Bullet marker in term.",
    )

    ids_ok = True
    ids_reason = None
    flat_ids: set[str] = set()
    for i, cat in enumerate(competencies):
        if not isinstance(cat, dict):
            continue
        for fid in cat.get("source_fact_ids") or []:
            fs = str(fid).split("_metric_")[0]
            flat_ids.add(fs)
            if fs not in allowed_fact_ids:
                ids_ok = False
                ids_reason = f"{fs} not allowed idx {i}"
                break
        if not ids_ok:
            break
    ledger_ids = _ledger_fact_ids(claim_ledger)
    ledger_subset = ledger_ids <= allowed_fact_ids if ledger_ids else False
    terms = _flatten_terms(competencies)
    term_to_ledger = {str(e.get("claim_text", "")).strip().lower() for e in claim_ledger if isinstance(e, dict)}
    terms_mapped = all(t.lower() in term_to_ledger for t in terms) if terms and claim_ledger else False
    mapping_ok = ids_ok and ledger_subset and terms_mapped and bool(terms)
    add(
        "x2_all_terms_source_fact_ids",
        mapping_ok,
        ids_reason or ("ledger" if not ledger_subset else "term_map" if not terms_mapped else "ok"),
        "active_proof_pool_membership + claim_ledger rows per term",
        None if mapping_ok else (ids_reason or "claim_ledger must list each term with source_fact_ids."),
    )

    canonical_terms_ok, canonical_terms_reason = check_canonical_competency_terms(
        competencies if isinstance(competencies, list) else [],
        allowed_fact_ids,
    )
    add(
        "x2_structured_term_primary_facts",
        canonical_terms_ok,
        canonical_terms_reason or "ok",
        "canonical_term_objects",
        None if canonical_terms_ok else canonical_terms_reason,
    )
    add(
        "x2_competency_terms_canonical_structured",
        canonical_terms_ok,
        canonical_terms_reason or "ok",
        "text+source_fact_id+source_fact_ids",
        None if canonical_terms_ok else canonical_terms_reason,
    )
    add(
        "x2_competency_term_primary_fact_present",
        canonical_terms_ok,
        canonical_terms_reason or "ok",
        "primary_declared",
        None if canonical_terms_ok else canonical_terms_reason,
    )
    add(
        "x2_competency_term_primary_fact_unique",
        canonical_terms_ok,
        canonical_terms_reason or "ok",
        "primary_in_source_fact_ids_list",
        None if canonical_terms_ok else canonical_terms_reason,
    )

    schema_ok, schema_reason = check_competency_schema_top_level(
        parsed_output if isinstance(parsed_output, dict) else None
    )
    add(
        "x2_competency_schema_valid",
        schema_ok,
        schema_reason or "ok",
        "top_level_keys+jdsafe",
        None if schema_ok else schema_reason,
    )

    blob_lower = proof_blob
    skill_allow: set[str] = set()
    if isinstance(proof_pool_metadata, dict):
        for sid in proof_pool_metadata.get("c03_selected_skill_ids") or []:
            if str(sid).strip():
                skill_allow.add(str(sid).strip())
    support_ok = True
    support_reason: str | None = None
    for cat in competencies:
        if not isinstance(cat, dict):
            continue
        for raw_t in cat.get("terms") or []:
            if isinstance(raw_t, dict):
                phrase = _term_phrase(raw_t)
                if not phrase:
                    support_ok = False
                    support_reason = "empty term phrase"
                    break
                if not term_supports_resume_or_graph(
                    raw_t,
                    allowed_fact_ids=allowed_fact_ids,
                    allowed_skill_ids=skill_allow,
                    resume_support_blob_lower=blob_lower,
                ):
                    support_ok = False
                    support_reason = f"term not fact/graph supported: {phrase[:40]!r}"
                    break
        if not support_ok:
            break
    add(
        "x2_competency_term_supported",
        support_ok,
        support_reason or "ok",
        "resume_or_graph_skill_support",
        None if support_ok else support_reason,
    )

    alloc_only_ok, alloc_only_reason, alloc_only_observed = check_competencies_all_terms_allocated(
        competencies if isinstance(competencies, list) else [],
        proof_pool_metadata if isinstance(proof_pool_metadata, dict) else None,
    )
    add(
        "x2_competencies_all_terms_allocated",
        alloc_only_ok,
        alloc_only_observed,
        "every_visible_term_is_exactly_one_bundle_bound_allocation_unit",
        alloc_only_reason,
    )

    grounded_ok, grounded_reason, grounded_failures = check_competency_terms_grounded_in_cited_evidence(
        competencies if isinstance(competencies, list) else [],
        proof_pool_metadata if isinstance(proof_pool_metadata, dict) else None,
    )
    add(
        "x2_competency_term_grounded_in_cited_evidence",
        grounded_ok,
        grounded_failures or "ok",
        f"unsupported_content_token_share<={COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE}_vs_own_cited_skill_and_fact_text",
        None if grounded_ok else grounded_reason,
    )

    jd_only = False
    jd_hit = None
    for t in _flatten_terms(competencies):
        jd_phrase = _jd_only_phrase(t, jd_text, proof_blob)
        if jd_phrase:
            jd_only = True
            jd_hit = jd_phrase
            break
    add(
        "x2_no_jd_only_skills",
        not jd_only,
        jd_hit or "ok",
        "no jd-only lift",
        None if not jd_only else "JD phrase in term without resume support.",
    )
    add(
        "x2_competency_jd_mirroring_within_limit",
        not jd_only,
        jd_hit or "ok",
        "<=4w jd mirror or grounded",
        None if not jd_only else "JD mirroring exceeds allowed grounding.",
    )

    briefing_only = False
    br_hit = None
    br = str(briefing_text or "").strip()
    if br or jd_text:
        for t in _flatten_terms(competencies):
            leak_hit = _briefing_only_phrase(t, br, jd_text, proof_blob)
            if leak_hit:
                briefing_only = True
                br_hit = leak_hit
                break
    add(
        "x2_no_briefing_only_skills",
        not briefing_only,
        br_hit or "ok",
        "no briefing-only lift",
        None if not briefing_only else "Briefing phrase in term without C0 resume support.",
    )

    jd_al = (parsed_output or {}).get("jd_alignment") if isinstance(parsed_output, dict) else {}
    companion_pf_ok = (
        isinstance(jd_al, dict)
        and jd_al.get("jd_used_as_proof") is not True
        and jd_al.get("briefing_used_as_proof") is not True
        and jd_al.get("companion_context_used_as_proof") is not True
    )
    add(
        "x2_competency_companion_context_not_proof",
        companion_pf_ok,
        jd_al if isinstance(jd_al, dict) else "missing",
        "proof_flags_false",
        None if companion_pf_ok else "jd_used_as_proof, briefing_used_as_proof, and companion_context_used_as_proof must be false.",
    )

    lowered = [t.lower().strip() for t in _flatten_terms(competencies)]
    dup_bad = None
    for i, a in enumerate(lowered):
        for j in range(i + 1, len(lowered)):
            b = lowered[j]
            if a == b:
                dup_bad = a
                break
            if len(a) >= 10 and len(b) >= 10 and (a in b or b in a):
                dup_bad = f"{a}|{b}"
                break
        if dup_bad:
            break
    add(
        "x2_duplicate_variants_collapsed",
        dup_bad is None,
        dup_bad or "ok",
        "unique terms",
        None if dup_bad is None else "Duplicate or near-duplicate terms.",
    )
    add(
        "x2_competency_duplicate_variant_absent",
        dup_bad is None,
        dup_bad or "ok",
        "no_dup_variants",
        None if dup_bad is None else "Duplicate competency variants present.",
    )

    sibling_rows = competency_sibling_phrase_repeats(competencies if isinstance(competencies, list) else [])
    add(
        SIBLING_PHRASE_GATE_ID,
        not sibling_rows,
        [f"{r['term']} | {r['sibling']} -> {r['shared']}" for r in sibling_rows] or "ok",
        f"two terms of one category share <= {COMPETENCY_MAX_SHARED_QUALIFYING_PHRASES} qualifying phrase",
        "; ".join(f"{r['term']!r}: {_sibling_phrase_detail(r)}" for r in sibling_rows) or None,
    )

    echo_rows = competency_heading_and_term_echoes(competencies if isinstance(competencies, list) else [])
    add(
        ECHO_GATE_ID,
        not echo_rows,
        [f"{r['phrase']} | {r['repeats_kind']}: {r['repeats']}" for r in echo_rows] or "ok",
        "every term adds to every heading and every other term; no two headings say the same",
        "; ".join(f"{r['phrase']!r}: {_echo_detail(r)}" for r in echo_rows) or None,
    )

    restate_bad = None
    for t in _flatten_terms(competencies):
        if _bullet_restatement(t, bullet_texts_lower):
            restate_bad = t
            break
    add(
        "x2_no_bullet_outcome_restatement",
        restate_bad is None,
        restate_bad or "ok",
        "no long bullet substring",
        None if restate_bad is None else "Term restates bullet text.",
    )

    tool_bad = None
    for t in _flatten_terms(competencies):
        hit = _tool_unsupported(t, proof_blob)
        if hit:
            tool_bad = f"{t}:{hit}"
            break
    add(
        "x2_no_unsupported_tools_frameworks_models",
        tool_bad is None,
        tool_bad or "ok",
        "resume-supported tools only",
        None if tool_bad is None else "Unsupported tool or framework token.",
    )

    shorthand_bad = None
    for t in _flatten_terms(competencies):
        sh_hit = find_opaque_internal_shorthand(t, proof_blob)
        if sh_hit:
            shorthand_bad = f"{t}:{sh_hit}"
            break
    add(
        "x2_competencies_no_opaque_internal_shorthand",
        shorthand_bad is None,
        shorthand_bad or "ok",
        "executive-readable plain-English capability phrases with zero internal runtime jargon",
        None
        if shorthand_bad is None
        else f"Opaque internal runtime shorthand in competency term ({shorthand_bad}); replace with executive-readable capability phrasing.",
    )

    lead_route_ok, lead_route_reason = check_engineering_leadership_category_routing(
        competencies if isinstance(competencies, list) else []
    )
    add(
        "x2_competencies_engineering_leadership_routing",
        lead_route_ok,
        lead_route_reason or "ok",
        "ccb_engineering_leadership focuses on AI/engineering org scale, executive strategy, and operating-model delivery (not cloud strategy or insurer security/standards readiness)",
        None if lead_route_ok else lead_route_reason,
    )

    freq = keyword_stuffing_word_counts(competencies)
    over = max(freq.values()) if freq else 0
    stuffing_ok = over <= COMPETENCY_MAX_CONTENT_WORD_REPEAT
    add(
        "x2_no_keyword_stuffing",
        stuffing_ok,
        over,
        f"<={COMPETENCY_MAX_CONTENT_WORD_REPEAT} repeat non-stopword",
        None
        if stuffing_ok
        else "Keyword repetition across terms: "
        + ", ".join(f"{w}({n}x)" for w, n in keyword_stuffing_overloaded_words(competencies)),
    )

    serialized = json.dumps(parsed_output or {}, sort_keys=True)
    inl = INLINE_SOURCE_PATTERN.search(serialized)
    add(
        "x2_no_inline_source_tags",
        inl is None,
        (inl.group(0)[:120] if inl else "ok"),
        "absent",
        None if inl is None else "Inline source tags in payload.",
    )
    fp_hit = FIRST_PERSON_PATTERN.search(all_text)
    add(
        "x2_no_first_person",
        fp_hit is None,
        (fp_hit.group(0)[:120] if fp_hit else "ok"),
        "absent",
        None if fp_hit is None else "First person in competencies.",
    )
    em_hit = EM_DASH in all_text
    add(
        "x2_no_em_dash",
        not em_hit,
        "present" if em_hit else "ok",
        "absent",
        None if not em_hit else "Em dash in competencies.",
    )

    json_ok, json_reason = check_json_parse_valid(parsed_output, raw_output)
    add(
        "x2_json_parse_valid",
        json_ok,
        json_reason if not json_ok else "ok",
        None,
        None if json_ok else json_reason,
    )

    cli_effective = str(cli_provider or provider_requested or "external_claude").strip().lower()
    provider_ok, req_lbl, att_lbl = resolve_competencies_provider_transport_x2(
        cli_provider=cli_effective,
        runtime_generation_status=str(runtime_generation_status),
        live_preflight_blocked=live_preflight_blocked,
    )
    add(
        "x2_provider_requested_attempted",
        provider_ok,
        f"{req_lbl}->{att_lbl}",
        "cli_intent_matches_transport_surface",
        None
        if provider_ok
        else "Provider transport does not match CLI intent (substitution, blocked TCP preflight, or mock).",
    )
    no_silent_mock = not (cli_effective == "external_claude" and runtime_generation_status == "MOCKED")
    add(
        "x2_no_silent_mock_fallback",
        no_silent_mock,
        runtime_generation_status,
        "REAL_LLM",
        None if no_silent_mock else "Silent mock fallback detected.",
    )

    proof_blob_scan = "\n".join(
        [
            raw_output or "",
            serialized,
        ]
    )
    marker_hits = scan_mock_fixture_markers(proof_blob_scan) if runtime_generation_status == "REAL_LLM" else []
    markers_clean = len(marker_hits) == 0
    marker_gate_pass = (runtime_generation_status != "REAL_LLM") or markers_clean
    marker_observed: Any = (
        "skipped_not_real_llm" if runtime_generation_status != "REAL_LLM" else (marker_hits or "ok")
    )
    add(
        "x2_no_mock_fixture_markers_in_real_llm_output",
        marker_gate_pass,
        marker_observed,
        "no_mock_fixture_language",
        None
        if marker_gate_pass
        else f"Forbidden mock/test markers in REAL_LLM artifacts: {', '.join(marker_hits)}",
    )

    x1d_present = bool(x1d_judges)
    x1d_provider_keys = [
        str(j.get("provider_key") or "").strip()
        for j in (x1d_judges or [])
        if isinstance(j, dict) and str(j.get("provider_key") or "").strip()
    ]
    add(
        "x2_x1d_required_judges_present",
        x1d_present,
        x1d_provider_keys if x1d_provider_keys else "no_judges_emitted",
        [],
        None if x1d_present else "No X1D judge rows emitted for competencies.",
    )

    if x1d_judges:
        blocked_invalid = []
        for judge in x1d_judges:
            if str(judge.get("evaluator_mode", "")).startswith("BLOCKED_"):
                schema_ok2, _ = check_judge_schema_valid(judge)
                if not schema_ok2:
                    blocked_invalid.append(judge.get("provider_key"))
        schema_blocked_ok = not blocked_invalid
        add(
            "x2_x1d_schema_valid",
            schema_blocked_ok,
            blocked_invalid if not schema_blocked_ok else "ok",
            [],
            None if schema_blocked_ok else f"Blocked judges invalid schema: {blocked_invalid}",
        )
    else:
        add(
            "x2_x1d_schema_valid",
            True,
            "no_advisory_judges",
            [],
            None,
        )

    from apps_rg.runtime.validators.section_input_usage_x2 import append_section_input_usage_x2_gates

    if srfs_source_fact_slice_gate_active or proof_pool_metadata:
        from apps_rg.runtime.sections import graph_evidence_contract as _graph_evidence
        from apps_rg.runtime.validators.proof_pool_source_fact_validation import (
            evaluate_proof_pool_source_fact_gate,
            proof_pool_x2_gate_id,
        )

        coll_co = _graph_evidence.collect_source_fact_ids_from_competencies_struct(competencies, claim_ledger)
        ok_co, env_co, fail_co = evaluate_proof_pool_source_fact_gate(
            section_id="competencies",
            collected_ids=coll_co,
            allowed_fact_ids=set(allowed_fact_ids),
            proof_pool_metadata=proof_pool_metadata,
            proof_pool_ref=proof_pool_ref,
            proof_pool_digest=proof_pool_digest,
        )
        add(
            proof_pool_x2_gate_id(
                "competencies",
                proof_pool_metadata=proof_pool_metadata,
                srfs_slice_gate_active=srfs_source_fact_slice_gate_active,
            ),
            ok_co,
            env_co,
            "active_proof_pool_allowlist_exact",
            fail_co,
        )

    append_section_input_usage_x2_gates(
        gates,
        artifacts_dir=artifacts_dir or Path("artifacts/apps_rg/runtime_proofs/competencies"),
        allowed_fact_ids=allowed_fact_ids,
        claim_ledger=claim_ledger,
        text_claim_coverage=text_claim_coverage,
    )

    # -----------------------------------------------------------------------
    # Competencies capability family coverage / authority / anti-leakage gates
    # -----------------------------------------------------------------------
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_competencies_base_ngram_overlap,
        check_competencies_capability_family_coverage,
        check_competencies_e0_ngram_overlap,
        check_competencies_generic_category_has_graph_terms,
        check_competencies_no_default_fid_proof,
        competencies_to_text_blob,
    )

    # Gate: capability family coverage (WARN mode — calibrate before promoting)
    fam_r = check_competencies_capability_family_coverage(competencies, min_families=5)
    add(
        fam_r.gate_id,
        True,  # WARN mode: always pass in lane; record signal via observed_value
        fam_r.observed_value,
        fam_r.threshold,
        None,
    )

    # Gate: no default_fid laundered proof (WARN mode)
    dfid_r = check_competencies_no_default_fid_proof(competencies)
    add(
        dfid_r.gate_id,
        True,  # WARN mode
        dfid_r.observed_value,
        dfid_r.threshold,
        None,
    )

    # Gate: generic category must have ≥3 graph-backed terms (HARD FAIL on blocklist hit with no graph terms)
    gen_r = check_competencies_generic_category_has_graph_terms(competencies)
    add(
        gen_r.gate_id,
        gen_r.passed,
        gen_r.observed_value,
        gen_r.threshold,
        gen_r.failure_reason,
    )

    # Gate: E0 n-gram overlap (WARN mode)
    comp_text = competencies_to_text_blob(competencies)
    e0_comp_r = check_competencies_e0_ngram_overlap(comp_text, [], warn_only=True)
    add(
        e0_comp_r.gate_id,
        e0_comp_r.passed,
        e0_comp_r.observed_value,
        e0_comp_r.threshold,
        e0_comp_r.failure_reason,
    )

    # Gate: base resume competencies n-gram overlap (WARN mode)
    base_comp_texts: list[str] = []
    if parsed_output and isinstance(parsed_output, dict):
        _rp = parsed_output.get("_runtime_payload_ref") or {}
        if isinstance(_rp, dict):
            _base_comp = _rp.get("base_resume", {}) or {}
            _base_comp_blob = str(_base_comp.get("competencies_text", "")).strip()
            if _base_comp_blob:
                base_comp_texts = [_base_comp_blob]
    base_comp_r = check_competencies_base_ngram_overlap(comp_text, base_comp_texts, warn_only=True)
    add(
        base_comp_r.gate_id,
        base_comp_r.passed,
        base_comp_r.observed_value,
        base_comp_r.threshold,
        base_comp_r.failure_reason,
    )

    # -----------------------------------------------------------------------
    # Competency capability bundle gates (HARD when bundle consumption active)
    # -----------------------------------------------------------------------
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_capability_bundles_in_proof_pool,
        check_competencies_archive_ngram_overlap,
        check_competencies_graph_granularity_gates,
        check_competencies_graph_traversal_sufficiency,
        check_competency_bundle_id_per_category,
        check_competency_rigor_floor,
        competency_rigor_floor_terms,
        check_default_fid_only_support_forbidden,
        check_generic_taxonomy_only_category_forbidden,
        check_graph_skill_node_ids_per_category,
        check_jd_only_skill_forbidden,
        check_partner_architecture_bundle_present,
        check_partner_architecture_terms_require_bundle,
        check_partner_terms_source_roots,
        check_per_category_confidence_nonconstant,
        check_competencies_rejected_neighbor_audit_present,
        check_required_capability_families_covered,
        check_source_fact_ids_or_graph_lineage_per_category,
        check_source_fact_concentration_limit,
        check_technical_density_floor,
        competency_bundle_consumption_active,
        required_capability_family_floor,
        selected_graph_evidence_depth_result,
    )

    bundle_mode = competency_bundle_consumption_active(proof_pool_metadata)
    if bundle_mode:
        comps_list = competencies if isinstance(competencies, list) else []
        for res in (
            check_capability_bundles_in_proof_pool(proof_pool_metadata),
            check_competency_bundle_id_per_category(comps_list),
            check_graph_skill_node_ids_per_category(comps_list),
            check_source_fact_ids_or_graph_lineage_per_category(comps_list),
            check_default_fid_only_support_forbidden(comps_list),
            check_generic_taxonomy_only_category_forbidden(comps_list),
            check_jd_only_skill_forbidden(comps_list, jd_text),
            check_partner_architecture_bundle_present(comps_list, proof_pool_metadata),
            check_partner_architecture_terms_require_bundle(comps_list, proof_pool_metadata),
            check_partner_terms_source_roots(comps_list, proof_pool_metadata),
            check_competency_rigor_floor(
                comps_list, min_distinct_terms=competency_rigor_floor_terms(allocated_term_counts)
            ),
            check_technical_density_floor(comps_list),
            check_required_capability_families_covered(
                comps_list, min_families=required_capability_family_floor(proof_pool_metadata)
            ),
            check_source_fact_concentration_limit(comps_list),
            check_per_category_confidence_nonconstant(comps_list),
            check_competencies_rejected_neighbor_audit_present(parsed_output, proof_pool_metadata),
            check_competencies_graph_traversal_sufficiency(
                comps_list,
                proof_pool_metadata,
                parsed_output,
                jd_text=jd_text,
                briefing_text=briefing_text,
                x1d_judges=x1d_judges,
            ),
            check_competencies_graph_granularity_gates(
                comps_list,
                proof_pool_metadata,
                parsed_output,
                jd_text=jd_text,
                briefing_text=briefing_text,
                x1d_judges=x1d_judges,
            ),
        ):
            add(res.gate_id, res.passed, res.observed_value, res.threshold, res.failure_reason)

        depth_r = selected_graph_evidence_depth_result(proof_pool_metadata)
        if depth_r is not None:
            add(
                depth_r.gate_id,
                depth_r.passed,
                depth_r.observed_value,
                depth_r.threshold,
                depth_r.failure_reason,
            )

        # Archive overlap (anti-hydration) — WARN unless archive prose provided.
        archive_texts: list[str] = []
        if isinstance(parsed_output, dict):
            _rp = parsed_output.get("_runtime_payload_ref") or {}
            if isinstance(_rp, dict):
                _arch = _rp.get("archive_competencies_text")
                if isinstance(_arch, str) and _arch.strip():
                    archive_texts = [_arch.strip()]
        arch_r = check_competencies_archive_ngram_overlap(
            competencies_to_text_blob(competencies if isinstance(competencies, list) else []),
            archive_texts,
            warn_only=True,
        )
        add(arch_r.gate_id, arch_r.passed, arch_r.observed_value, arch_r.threshold, arch_r.failure_reason)

    from apps_rg.runtime.quality.overlap_engine import evaluate_competencies_section_overlap

    comp_ov = evaluate_competencies_section_overlap(
        competencies if isinstance(competencies, list) else [],
    )
    add(
        "x2_overlap_engine",
        comp_ov.passed,
        comp_ov.to_dict(),
        "zero duplicate signature terms or figures across competency items",
        None if comp_ov.passed else comp_ov.diagnostic_summary(section_id="competencies"),
    )

    from apps_rg.runtime.validators.allocation_jd_alignment_gate import append_allocation_jd_alignment_x2_gate
    append_allocation_jd_alignment_x2_gate(add, section_id="competencies", candidate_text=comp_text, jd_text=str(jd_text or ""), briefing_text=str(briefing_text or ""))

    consistency_ok, consistency_bad = competencies_x2_gate_rows_internally_consistent(gates)
    add(
        "x2_gate_rows_are_internally_consistent", consistency_ok, consistency_bad or "ok",
        "pass_rows_have_null_failure_and_fail_rows_have_reason_and_style_observed_values",
        None if consistency_ok else f"Inconsistent gate rows: {', '.join(consistency_bad)}",
    )

    return gates


__all__ = [
    "COMPETENCY_ALLOCATION_STRUCTURE_GATE_IDS",
    "COMPETENCY_DUPLICATE_GATE_IDS",
    "COMPETENCY_OVERLAP_GATE_IDS",
    "COMPETENCY_PER_TERM_GATE_IDS",
    "COMPETENCY_REPETITION_GATE_IDS",
    "check_canonical_competency_terms",
    "check_competency_terms_grounded_in_cited_evidence",
    "check_engineering_leadership_category_routing",
    "check_structured_term_primary_facts",
    "competencies_cited_evidence_text_by_id",
    "competencies_x2_gate_rows_internally_consistent",
    "competency_overlap_unit_charges",
    "competency_section_level_failures",
    "competency_unit_evidence_text",
    "competency_unit_gate_failures",
    "find_bullet_restatement_term",
    "keyword_stuffing_overloaded_words",
    "keyword_stuffing_word_counts",
    "keyword_stuffing_words",
    "find_opaque_internal_shorthand",
    "resolve_competencies_provider_transport_x2",
    "run_competencies_x2_gates",
    "term_primary_support_overlap",
    "X2GateResult",
]
