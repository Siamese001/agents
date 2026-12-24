"""Deterministic X2 gates for ibm_narrative runtime slice (single IBM role sentence)."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from apps_rg.runtime.contracts.writer_limits_ssot import ROLE_NARRATIVE_MAX_COMMAS, narrative_bullet_cosine_max
from apps_rg.runtime.contracts.metric_lexical_primitives import ibm_held_metric_figures_label
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import employer_team_relation_gates, reserved_detail_gates
from apps_rg.runtime.validators.narrative_mandate_scope_x2 import narrative_team_mandate_scope_gates
from apps_rg.runtime.validators.executive_summary_x2 import (
    EM_DASH,
    FIRST_PERSON_PATTERN,
    GENERIC_FILLER,
    INLINE_SOURCE_PATTERN,
    REQUIRED_JUDGE_PROVIDERS,
    check_claim_ledger_claim_text_non_empty,
    check_json_parse_valid,
    check_judge_rows_present,
    check_judge_schema_valid,
    has_jd_phrase_copy,
    split_sentences,
)
from apps_rg.runtime.offline_contract_status import offline_contract_stub_enabled
from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS, UNIFY_RUNTIME_TERM_PATTERNS
from apps_rg.runtime.validators.narrative_identity_x2 import narrative_leaks_candidate_name_tokens
from apps_rg.runtime.sections.section_product_shape_ssot import (
    NARRATIVE_MAX_CHARS,
    NARRATIVE_MAX_WORDS,
)
from apps_rg.runtime.validators.resume_narrative_display_x2 import (
    ACCEPTED_FINALIZED_COMPANION_STATUS,
    career_bridge_phrase_hits,
    check_ibm_narrative_no_meta_disclaimer_in_display,
)


def _narrative_word_count(text: str) -> int:
    return len(text.split())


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


def _iter_source_fact_id_tokens(raw: Any) -> list[str]:
    """Normalize ``source_fact_ids`` to discrete fact-id tokens.

    L2 output may emit a single id as a string (``\"bul_ibm_001\"``); iterating
    that string character-wise is invalid. Lists/tuples/sets iterate elements.
    Comma-separated strings split safely after strip (empty parts dropped).
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        if "," in s:
            return [p.strip() for p in s.split(",") if p.strip()]
        return [s]
    if isinstance(raw, (list, tuple, set)):
        out: list[str] = []
        for x in raw:
            sx = str(x).strip()
            if sx:
                out.append(sx)
        return out
    sx = str(raw).strip()
    return [sx] if sx else []


def _ledger_fact_ids(claim_ledger: list[dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    for claim in claim_ledger:
        for fid in _iter_source_fact_id_tokens(claim.get("source_fact_ids")):
            ids.add(str(fid).split("_metric_")[0])
        if claim.get("source_fact_id"):
            ids.add(str(claim["source_fact_id"]).split("_metric_")[0])
    return ids


def ibm_narrative_mechanism_support_observation(
    narrative_sentence: str,
    claim_ledger: list[dict[str, Any]],
    companion_bullet_texts: str,
) -> dict[str, Any]:
    """Return the exact cited-companion mechanism support used by X2 and repair."""
    from apps_rg.runtime.validators.narrative_quality_x2 import MECHANISM_VOCAB

    if not str(companion_bullet_texts or "").strip():
        return {
            "mechanisms": [],
            "cited_companion_ids": [],
            "unsupported_mechanisms": [],
            "support_by_mechanism": {},
            "checked": False,
        }

    narrative_tokens = set(
        re.findall(r"[a-z0-9]+", str(narrative_sentence or "").lower())
    )
    mechanism_hits = narrative_tokens.intersection(MECHANISM_VOCAB)
    companion_by_id: dict[str, set[str]] = {}
    for line in str(companion_bullet_texts or "").splitlines():
        match = re.search(r"\b(bul_ibm_\d{3})\b\s*:\s*(.*)", line, re.I)
        if match:
            companion_by_id[match.group(1).lower()] = set(
                re.findall(r"[a-z0-9]+", match.group(2).lower())
            )
    cited_ids = {value.lower() for value in _ledger_fact_ids(claim_ledger)}
    cited_tokens = (
        set().union(*(companion_by_id.get(value, set()) for value in cited_ids))
        if cited_ids
        else set()
    )
    support_by_mechanism = {
        mechanism: sorted(
            bullet_id
            for bullet_id, tokens in companion_by_id.items()
            if mechanism in tokens
        )
        for mechanism in sorted(mechanism_hits)
    }
    return {
        "mechanisms": sorted(mechanism_hits),
        "cited_companion_ids": sorted(cited_ids),
        "unsupported_mechanisms": sorted(mechanism_hits - cited_tokens),
        "support_by_mechanism": support_by_mechanism,
        "checked": True,
    }


def _count_metric_hits(narrative: str) -> int:
    """IBM metric anchors in the narrative, counted as the metric-cap gate counts them."""
    from apps_rg.runtime.validators.narrative_mechanical_x2 import (
        IBM_NARRATIVE_METRIC_PATTERNS,
        count_narrative_metric_hits,
    )

    return count_narrative_metric_hits(narrative, metric_patterns=IBM_NARRATIVE_METRIC_PATTERNS)


REAL_L2_MOCK_LANGUAGE_BANNED_SUBSTRINGS: tuple[str, ...] = (
    "mocked_runtime_slice",
    "provider not requested",
    "mock fallback",
    "mocked judge",
    "plumbing only",
    "test-only",
    "plumbing_only",
)

IBM_NARRATIVE_THEME_TRIGGERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "bul_ibm_001",
        (
            "regulated financial",
            "financial services",
            "analytics platform",
            "enterprise reliability",
            "enterprise-scale",
            "financial-sector",
            "regulated sector",
        ),
    ),
    (
        "bul_ibm_002",
        (
            "migration",
            "modernization",
            "modernizing",
            "migrating",
            "cloud modernization",
            "infrastructure modernization",
        ),
    ),
    (
        "bul_ibm_003",
        (
            "reusable platform",
            "shared services",
            "lifecycle management",
            "operational burden",
        ),
    ),
    (
        "bul_ibm_004",
        (
            "lineage",
            "observability",
            "instrumentation",
            "distributed data",
        ),
    ),
    (
        "bul_ibm_005",
        (
            "partnership",
            "partner",
            "hyperscaler",
            "hyperscalers",
            "alliance",
            "co-sell",
            "cosell",
            "ecosystems",
            "ecosystem",
        ),
    ),
)


def _ledger_row_bul_ibm_roots(row: dict[str, Any]) -> set[str]:
    roots: set[str] = set()
    for fid in _iter_source_fact_id_tokens(row.get("source_fact_ids")):
        base = str(fid).split("_metric_")[0]
        if base.startswith("bul_ibm_"):
            roots.add(base)
    return roots


def check_ibm_narrative_claim_ledger_clause_decomposition(
    narrative_sentence: str,
    claim_ledger: list[dict[str, Any]],
) -> tuple[bool, dict[str, Any]]:
    """Clause-level ledger: no loose 3+ bul_ibm unions; multi-clause sentences need multiple rows."""
    detail: dict[str, Any] = {}
    narrative = str(narrative_sentence or "").strip()
    if not narrative:
        detail["reason"] = "empty_narrative"
        return False, detail

    bridge_hits = career_bridge_phrase_hits(narrative)
    for row in claim_ledger:
        if isinstance(row, dict):
            bridge_hits.extend(career_bridge_phrase_hits(str(row.get("claim_text") or "")))
    if bridge_hits:
        detail["reason"] = "career_bridge_phrase_without_allowed_fact_class"
        detail["hits"] = sorted(set(bridge_hits))
        return False, detail

    parts = re.split(r",\s+(?=establishing\b)", narrative, maxsplit=1, flags=re.I)
    multi_clause = len(parts) >= 2
    rows = [r for r in claim_ledger if isinstance(r, dict) and str(r.get("claim_text") or "").strip()]
    if multi_clause and len(rows) < 2:
        detail["reason"] = "multi_clause_sentence_requires_multiple_ledger_rows"
        detail["clause_count"] = len(parts)
        detail["ledger_rows"] = len(rows)
        return False, detail

    loose_rows: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        roots = _ledger_row_bul_ibm_roots(row)
        if len(roots) > 2:
            loose_rows.append({"ledger_idx": i, "roots": sorted(roots)})
        ct = str(row.get("claim_text") or "").strip()
        if narrative.lower() in ct.lower() and len(roots) >= 3:
            loose_rows.append({"ledger_idx": i, "reason": "whole_sentence_union", "roots": sorted(roots)})

    if loose_rows:
        detail["reason"] = "loose_source_fact_id_union"
        detail["violations"] = loose_rows
        return False, detail

    detail["reason"] = "ok"
    detail["ledger_rows"] = len(rows)
    return True, detail


def ibm_narrative_material_fact_ids_for_sentence(
    narrative_sentence: str,
    companion_bullet_texts: str | None = None,
) -> frozenset[str]:
    nl = re.sub(r"[-_/]+", " ", narrative_sentence.lower().strip())
    ids: set[str] = set()
    companion_rows: dict[str, str] = {}
    for line in str(companion_bullet_texts or "").splitlines():
        match = re.search(r"\b(bul_ibm_\d{3})\b\s*:\s*(.*)", line, re.I)
        if match:
            companion_rows[match.group(1).lower()] = re.sub(
                r"[-_/]+", " ", match.group(2).lower()
            )
    for fid, phrases in IBM_NARRATIVE_THEME_TRIGGERS:
        for phrase in phrases:
            normalized_phrase = re.sub(r"[-_/]+", " ", phrase.lower())
            if normalized_phrase not in nl:
                continue
            if not companion_rows:
                ids.add(fid)
                break
            # Theme phrases are synonyms within one family. A current bullet
            # that says "alliance" supports a narrative that says
            # "partnership" even when it does not repeat that exact token.
            # Exact-phrase-only matching produced an impossible
            # unsupported_companion_theme marker after the IBM allocation
            # moved alliance execution from the legacy static slot.
            normalized_family_phrases = {normalized_phrase}
            if fid == "bul_ibm_001" and normalized_phrase in {
                "enterprise scale",
                "regulated financial",
                "financial services",
                "financial sector",
                "regulated sector",
            }:
                normalized_family_phrases = {
                    "enterprise scale",
                    "regulated financial",
                    "financial services",
                    "financial institutions",
                    "regulated banking",
                    "banking and insurance",
                    "insurance portfolios",
                    "decision support",
                }
            elif fid == "bul_ibm_002" and normalized_phrase in {
                "cloud modernization",
                "infrastructure modernization",
                "modernization",
                "migration",
                "modernizing",
                "migrating",
            }:
                normalized_family_phrases = {
                    "cloud modernization",
                    "aws modernization",
                    "infrastructure modernization",
                    "modernization",
                    "migration",
                    "modernizing",
                    "migrating",
                    "cloud native",
                    "hybrid cloud",
                    "cloud platform",
                    "cloud platforms",
                    "devsecops",
                    "release resilience",
                }
            elif fid == "bul_ibm_005" and normalized_phrase in {
                "partnership",
                "partner",
                "alliance",
                "hyperscaler",
                "hyperscalers",
                "ecosystem",
                "ecosystems",
                "co sell",
                "cosell",
            }:
                normalized_family_phrases = {
                    "partnership",
                    "partner",
                    "alliance",
                    "hyperscaler",
                    "hyperscalers",
                    "ecosystem",
                    "ecosystems",
                    "co sell",
                    "cosell",
                    "ibm aws",
                }
            matching_companion_ids = {
                bullet_id
                for bullet_id, bullet_text in companion_rows.items()
                if any(
                    family_phrase in bullet_text
                    for family_phrase in normalized_family_phrases
                )
            }
            if matching_companion_ids:
                # One visible theme needs one supporting finalized bullet, not
                # every bullet that happens to repeat the same generic phrase.
                # Prefer the theme's canonical slot when it still contains the
                # phrase; otherwise choose the first current companion match.
                # Expanding to all matches made a single phrase such as
                # "financial services" consume three unrelated graph roots.
                ids.add(
                    fid.lower()
                    if fid.lower() in matching_companion_ids
                    else sorted(matching_companion_ids)[0]
                )
            else:
                ids.add("unsupported_companion_theme:" + normalized_phrase.replace(" ", "_"))
    return frozenset(ids)


def ibm_narrative_mechanism_fact_ids_for_sentence(
    narrative_sentence: str,
    companion_bullet_texts: str | None,
) -> frozenset[str]:
    """Resolve each visible mechanism to one current finalized bullet.

    Ledger decomposition and the mechanism gate must use the same companion
    evidence. Repeated generic mechanisms need one deterministic support root;
    unsupported mechanisms intentionally return no id and remain X2 failures.
    """
    if not companion_bullet_texts:
        return frozenset()
    from apps_rg.runtime.validators.narrative_quality_x2 import MECHANISM_VOCAB

    narrative_tokens = set(re.findall(r"[a-z0-9]+", str(narrative_sentence).lower()))
    mechanisms = sorted(narrative_tokens.intersection(MECHANISM_VOCAB))
    companion_by_id: dict[str, set[str]] = {}
    for line in str(companion_bullet_texts).splitlines():
        match = re.search(r"\b(bul_ibm_\d{3})\b\s*:\s*(.*)", line, re.I)
        if match:
            companion_by_id[match.group(1).lower()] = set(
                re.findall(r"[a-z0-9]+", match.group(2).lower())
            )
    support_ids: set[str] = set()
    for mechanism in mechanisms:
        matching = sorted(
            bullet_id
            for bullet_id, tokens in companion_by_id.items()
            if mechanism in tokens
        )
        if matching:
            support_ids.add(matching[0])
    return frozenset(support_ids)


IBM_RESUME_JARGON_BANNED_PHRASES: tuple[str, ...] = (
    "concentrated enterprise",
    "reliability posture",
    "migration cadence",
    "client-facing instrumentation",
    "stayed predictable",
    "client leadership",
    "guide compliant enterprise decisions",
    "partner remit",
)


def _product_fields_haystack_for_mock_language_gate(
    *,
    narrative_sentence: str,
    parsed_output: dict[str, Any] | None,
    claim_ledger: list[dict[str, Any]],
) -> str:
    parts: list[str] = [str(narrative_sentence or "")]
    if isinstance(parsed_output, dict):
        for key in ("change_log", "gap_notes", "self_check"):
            parts.append(json.dumps(parsed_output.get(key), sort_keys=True, default=str))
    for row in claim_ledger or []:
        if isinstance(row, dict):
            parts.append(str(row.get("claim_text") or ""))
            parts.append(json.dumps(row, sort_keys=True, default=str))
    return "\n".join(parts).lower()


def _companion_ibm_bullets_have_metrics(companion_bullet_texts: str) -> bool:
    c = companion_bullet_texts.lower()
    return (
        ("$15m" in c or "$15 m" in c)
        and "99.9%" in c
        and "30%" in c
        and "25%" in c
        and "50%" in c
    )


def run_ibm_narrative_x2_gates(
    *,
    narrative_sentence: str,
    parsed_output: dict[str, Any] | None,
    claim_ledger: list[dict[str, Any]],
    jd_text: str,
    runtime_generation_status: str,
    companion_bullet_texts: str | None,
    companion_bullets_status: str | None = None,
    companion_bullets_reason: str | None = None,
    companion_aware: bool = True,
    candidate_name: str = "",
    provider_requested: str | None = None,
    provider_attempted: str | None = None,
    model_name: str | None = None,
    raw_output: str | None = None,
    x1d_judges: list[dict[str, Any]] | None = None,
    allowed_fact_ids: list[str] | None = None,
    test_only_mock_provider: bool = False,
    artifacts_dir: Any | None = None,
    text_claim_coverage: dict[str, Any] | None = None,
    srfs_source_fact_slice_gate_active: bool = False,
    proof_pool_metadata: dict[str, Any] | None = None,
    proof_pool_ref: str = "",
    proof_pool_digest: str = "",
) -> list[X2GateResult]:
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

    sentences = split_sentences(narrative_sentence.strip())
    exactly_one = len(sentences) == 1 and bool(narrative_sentence.strip())
    add(
        "x2_ibm_narrative_exactly_one_sentence",
        exactly_one,
        len(sentences),
        1,
        "Must be exactly one sentence.",
    )

    from apps_rg.runtime.validators.narrative_mechanical_x2 import (
        IBM_NARRATIVE_METRIC_PATTERNS,
        register_narrative_mechanical_x2_gates,
    )

    register_narrative_mechanical_x2_gates(
        add,
        narrative_sentence,
        lane_prefix="ibm",
        companion_bullet_texts=companion_bullet_texts or "",
        metric_patterns=IBM_NARRATIVE_METRIC_PATTERNS,
        max_metrics=2,
    )

    stripped_narrative = narrative_sentence.strip()
    wc = _narrative_word_count(stripped_narrative)
    budget_ok = wc <= NARRATIVE_MAX_WORDS and len(stripped_narrative) <= NARRATIVE_MAX_CHARS
    add(
        "x2_ibm_narrative_word_budget",
        budget_ok,
        {"word_count": wc, "char_len": len(stripped_narrative)},
        f"<={NARRATIVE_MAX_WORDS} words and <={NARRATIVE_MAX_CHARS} chars",
        None if budget_ok else "IBM narrative exceeds word or character budget.",
    )

    leaks_name, name_hit = narrative_leaks_candidate_name_tokens(narrative_sentence, candidate_name)
    add(
        "x2_ibm_narrative_no_candidate_name_tokens",
        not leaks_name,
        name_hit or "none",
        "absent",
        "Candidate name must not appear in the role narrative sentence.",
    )

    meta_ok, meta_hits = check_ibm_narrative_no_meta_disclaimer_in_display(narrative_sentence)
    add(
        "x2_ibm_narrative_no_meta_disclaimer_in_display",
        meta_ok,
        meta_hits or "none",
        "absent",
        None
        if meta_ok
        else f"Meta-disclaimer language belongs in prompt-only boundary, not display text: {meta_hits}",
    )

    from apps_rg.runtime.validators.proof_pool_source_fact_validation import (
        is_id_in_active_proof_pool,
        proof_source_from_metadata,
        scope_ids_membership_only,
    )

    ledger_ids = _ledger_fact_ids(claim_ledger)
    proof_source = proof_source_from_metadata(proof_pool_metadata)
    allow_runtime_set = {str(x).strip() for x in (allowed_fact_ids or []) if str(x).strip()}
    if proof_source in ("srfs", "broad_skills_ledger"):
        supported = bool(claim_ledger) and bool(ledger_ids)
        supported = supported and all(is_id_in_active_proof_pool(s, allow_runtime_set) for s in ledger_ids)
        supported_threshold = "active_proof_pool_membership"
        supported_fail = "claim_ledger must cite facts from the active IBM proof pool."
    else:
        ibm_roots = set(IBM_BULLET_IDS)
        supported = bool(claim_ledger) and bool(ledger_ids)
        supported = supported and ledger_ids <= ibm_roots
        supported = supported and all(str(fid).startswith("bul_ibm_") for fid in ledger_ids)
        supported_threshold = "bul_ibm_*"
        supported_fail = "claim_ledger must map to IBM bullet facts only."
    add(
        "x2_ibm_narrative_source_supported",
        supported,
        sorted(ledger_ids),
        supported_threshold,
        supported_fail,
    )

    allow_runtime = {str(x).strip() for x in (allowed_fact_ids or []) if str(x).strip()}
    bad_allow_tokens: list[str] = []
    if allowed_fact_ids is None:
        add(
            "x2_claim_ledger_source_fact_ids_allow_list",
            True,
            "skipped_no_runtime_allow_list",
            "invoke_with_runtime_allowed_fact_ids",
            None,
        )
    elif not allow_runtime:
        add(
            "x2_claim_ledger_source_fact_ids_allow_list",
            False,
            "empty_allow_list",
            "non_empty_allow_list",
            "runtime_payload allowed_fact_ids was empty",
        )
    else:
        for claim in claim_ledger:
            if not isinstance(claim, dict):
                continue
            for tok in _iter_source_fact_id_tokens(claim.get("source_fact_ids")):
                st = str(tok).strip()
                if st and st not in allow_runtime:
                    bad_allow_tokens.append(st)
        allow_ok = not bad_allow_tokens
        add(
            "x2_claim_ledger_source_fact_ids_allow_list",
            allow_ok,
            bad_allow_tokens or "all_tokens_in_allowed_fact_ids",
            sorted(allow_runtime),
            None
            if allow_ok
            else f"claim_ledger source_fact_ids outside runtime allow-list: {bad_allow_tokens}",
        )

    ledger_text_ok, ledger_text_reason = check_claim_ledger_claim_text_non_empty(claim_ledger)
    add(
        "x2_claim_ledger_claim_text_non_empty",
        ledger_text_ok,
        ledger_text_reason or "all_rows_non_empty",
        "non_empty_claim_text_each_row",
        ledger_text_reason,
    )

    # Leakage scan excludes the model's free-form ``self_check`` attestation (W5,
    # apps-rg-aig-remaining-lanes-closeout-d4e1f7): an attestation key naming the forbidden
    # marker false-trips the substring scan.
    serialized = json.dumps(
        {k: v for k, v in (parsed_output or {}).items() if k != "self_check"},
        sort_keys=True,
    ).lower()
    if proof_source in ("srfs", "broad_skills_ledger"):
        scope_ids = _ledger_fact_ids(claim_ledger)
    else:
        scope_ids = _ledger_fact_ids(claim_ledger) | set(re.findall(r"bul_ibm_\d{3}", serialized))
    if proof_source in ("srfs", "broad_skills_ledger"):
        scope_ok, _, forbidden_hits, not_in_pool = scope_ids_membership_only(
            scope_ids,
            allowed_fact_ids=allow_runtime_set,
            forbidden_prefixes=("bul_unify_", "bul_insurtech_", "bul_ey_", "bul_early_career_"),
        )
        scope_threshold = "active_proof_pool_membership"
        scope_fail = "Non-IBM fact scope in payload."
        if forbidden_hits or not_in_pool:
            scope_fail += f" forbidden={forbidden_hits} out_of_pool={not_in_pool}"
    else:
        scope_ok = all(s.startswith("bul_ibm_") for s in scope_ids) and not any(
            p in serialized for p in ("bul_unify_", "bul_insurtech_", "bul_ey_", "bul_early_career_")
        )
        scope_threshold = "bul_ibm_*"
        scope_fail = "Non-IBM fact scope in payload."
    from apps_rg.runtime.sections.ibm_role_episode_evidence import (
        is_flat_skill_only_graph_packet,
        scan_forbidden_metrics_in_text,
    )

    pp_meta = dict(proof_pool_metadata or {})
    bundles_present = bool(pp_meta.get("role_episode_bundles"))
    flat_only = is_flat_skill_only_graph_packet(pp_meta) and not bundles_present
    add(
        "x2_ibm_narrative_role_episode_bundles_in_proof_pool",
        bundles_present and not flat_only,
        {"bundles_present": bundles_present, "flat_skill_only": flat_only},
        "role_episode_bundles required for IBM narrative",
        "IBM narrative proof pool missing role_episode_bundles"
        if not bundles_present or flat_only
        else None,
    )

    change_log = list((parsed_output or {}).get("change_log") or [])
    narrative_bundle_ids = [
        str(e.get("role_episode_bundle_id"))
        for e in change_log
        if isinstance(e, dict) and e.get("role_episode_bundle_id")
    ]
    pool_bundle_ids = list(pp_meta.get("role_episode_bundle_ids") or [])
    # derive_from_cited_facts (dec_19e9c91073ae4b5ab; first-run wiring fix, plan
    # apps-rg-aig-remaining-lanes-closeout-d4e1f7 W4): a bundle is bound when the narrative's
    # claim_ledger cites that slot's bul_ibm_* id — the model rarely echoes bundle ids in
    # change_log, but the citations are the binding. Guarded by citations: a packet citing no
    # slot ids derives nothing and still fails.
    if not narrative_bundle_ids and ledger_ids:
        from apps_rg.runtime.sections.ibm_role_episode_evidence import (
            IBM_BULLET_SLOT_BUNDLE_MAP,
        )

        narrative_bundle_ids = sorted(
            {
                IBM_BULLET_SLOT_BUNDLE_MAP[sid]
                for sid in ledger_ids
                if sid in IBM_BULLET_SLOT_BUNDLE_MAP
                and (not pool_bundle_ids or IBM_BULLET_SLOT_BUNDLE_MAP[sid] in pool_bundle_ids)
            }
        )
    narrative_has_bundles = bool(narrative_bundle_ids) or bool(
        (parsed_output or {}).get("role_episode_bundle_ids")
    )
    add(
        "x2_ibm_narrative_role_episode_bundle_id_required",
        narrative_has_bundles and bool(pool_bundle_ids),
        {
            "change_log_bundle_ids": narrative_bundle_ids,
            "pool_bundle_ids": pool_bundle_ids[:6],
        },
        "narrative binds to role_episode_bundle_ids",
        "IBM narrative missing role_episode_bundle_id binding"
        if not narrative_has_bundles or not pool_bundle_ids
        else None,
    )

    forbidden_narr = scan_forbidden_metrics_in_text(narrative_sentence)
    add(
        "x2_ibm_narrative_hold_metric_forbidden",
        not forbidden_narr,
        forbidden_narr or "none",
        f"no HOLD/DO_NOT_PROMOTE metrics in narrative ({ibm_held_metric_figures_label()})",
        f"Forbidden metrics in narrative: {forbidden_narr}" if forbidden_narr else None,
    )

    add(
        "x2_ibm_narrative_ibm_only_fact_scope",
        scope_ok,
        sorted(scope_ids),
        scope_threshold,
        scope_fail,
    )

    add(
        "x2_no_unify_fact_leakage",
        "bul_unify_" not in serialized,
        "bul_unify_",
        "absent",
        "Unify bullet fact leakage detected.",
    )
    add("x2_no_insurtech_fact_leakage", "bul_insurtech_" not in serialized, "bul_insurtech_", "absent", "InsurTech leakage.")
    add("x2_no_ey_fact_leakage", "bul_ey_" not in serialized, "bul_ey_", "absent", "EY leakage.")

    jd_copy, jd_phrase = has_jd_phrase_copy(narrative_sentence, jd_text)
    add("x2_no_jd_only_claims", not jd_copy, jd_phrase or "none", "no long JD copy", "JD phrase copied as proof.")

    jargon_hits = [p for p in IBM_RESUME_JARGON_BANNED_PHRASES if p in narrative_sentence.lower()]
    add(
        "x2_ibm_narrative_weak_resume_jargon_phrases",
        not jargon_hits,
        jargon_hits or "none",
        "absent_durable_weak_phrases",
        None
        if not jargon_hits
        else f"Weak/consulting-stacked phrasing not allowed in sentence: {jargon_hits}",
    )

    theme_required = ibm_narrative_material_fact_ids_for_sentence(
        narrative_sentence,
        companion_bullet_texts,
    )
    if proof_source in ("srfs", "broad_skills_ledger"):
        theme_ok = (not theme_required) or bool(
            ledger_ids and all(is_id_in_active_proof_pool(s, allow_runtime_set) for s in ledger_ids)
        )
        theme_obs = {
            "themes_detected": sorted(theme_required),
            "ledger_ids": sorted(ledger_ids),
            "proof_source": proof_source,
        }
        theme_fail = (
            None
            if theme_ok
            else "Material themes require claim_ledger citations from the active IBM proof pool."
        )
    else:
        missing_themes = sorted(theme_required - ledger_ids)
        theme_ok = not missing_themes
        theme_obs = {"themes_detected": sorted(theme_required), "missing_in_ledger_union": missing_themes}
        theme_fail = (
            None
            if theme_ok
            else (
                "narrative_sentence material themes require matching bul_ibm_* in claim_ledger union; "
                f"missing: {missing_themes}"
            )
        )
    add(
        "x2_ibm_narrative_claim_theme_coverage",
        theme_ok,
        theme_obs,
        "ledger_covers_all_detected_themes",
        theme_fail,
    )

    if companion_bullet_texts:
        mechanism_observation = ibm_narrative_mechanism_support_observation(
            narrative_sentence,
            claim_ledger,
            companion_bullet_texts,
        )
        unsupported_mechanisms = list(
            mechanism_observation["unsupported_mechanisms"]
        )
        add(
            "x2_ibm_narrative_mechanisms_supported_by_cited_companion_bullets",
            not unsupported_mechanisms,
            mechanism_observation,
            "every visible mechanism occurs in a cited finalized companion bullet",
            (
                None
                if not unsupported_mechanisms
                else "Narrative mechanism is absent from cited finalized IBM bullets: "
                + ", ".join(unsupported_mechanisms)
            ),
        )

    clause_ok, clause_detail = check_ibm_narrative_claim_ledger_clause_decomposition(
        narrative_sentence, claim_ledger
    )
    add(
        "x2_ibm_narrative_claim_ledger_clause_decomposition",
        clause_ok,
        clause_detail,
        "per-clause rows; max 2 bul_ibm roots per row; no career-bridge phrasing",
        None if clause_ok else str(clause_detail.get("reason")),
    )

    from apps_rg.runtime.validators.companion_bullet_finalization import (
        UPSTREAM_NOT_FINALIZED_RUNTIME_STATUS,
        companion_allow_legacy_stale_fallback,
    )

    companion = companion_bullet_texts or ""
    skip_finalized_gate = runtime_generation_status == "MOCKED" and companion_allow_legacy_stale_fallback()
    if runtime_generation_status == UPSTREAM_NOT_FINALIZED_RUNTIME_STATUS:
        add(
            "x2_ibm_narrative_requires_finalized_bullets",
            False,
            {
                "status": companion_bullets_status or "UNKNOWN",
                "reason": companion_bullets_reason or "",
                "has_companion_text": bool(companion.strip()),
                "runtime_generation_status": runtime_generation_status,
            },
            "provider blocked before LLM",
            "Narrative LLM skipped: upstream IBM bullets not finalized.",
        )
    elif skip_finalized_gate:
        add(
            "x2_ibm_narrative_requires_finalized_bullets",
            True,
            {
                "status": companion_bullets_status or "UNKNOWN",
                "reason": companion_bullets_reason or "",
                "has_companion_text": bool(companion.strip()),
                "skipped": "MOCKED_runtime_plumbing",
            },
            "skipped for MOCKED provider",
            None,
        )
    elif not companion_aware and companion_allow_legacy_stale_fallback():
        add(
            "x2_ibm_narrative_requires_finalized_bullets",
            True,
            {
                "status": "STANDALONE",
                "reason": "companion_aware_disabled",
                "has_companion_text": bool(companion.strip()),
            },
            "standalone run receipt",
            None,
        )
    else:
        finalized_dependency_ok = (
            bool(companion.strip()) and companion_bullets_status == ACCEPTED_FINALIZED_COMPANION_STATUS
        )
        add(
            "x2_ibm_narrative_requires_finalized_bullets",
            finalized_dependency_ok,
            {
                "status": companion_bullets_status or "UNKNOWN",
                "reason": companion_bullets_reason or "",
                "has_companion_text": bool(companion.strip()),
            },
            ACCEPTED_FINALIZED_COMPANION_STATUS,
            "IBM narrative must run after ACCEPTED_FINALIZED IBM bullets when companion-aware.",
        )

    metric_hits = _count_metric_hits(narrative_sentence)
    if companion and _companion_ibm_bullets_have_metrics(companion):
        repetition_ok = metric_hits == 0
        add(
            "x2_no_metric_repetition_unless_justified",
            repetition_ok,
            metric_hits,
            "0_when_companion_carries_full_IBM_metric_bundle",
            "Do not replay bullet metric tokens when companion IBM bullets include the full KPI bundle.",
        )
    else:
        add(
            "x2_no_metric_repetition_unless_justified",
            True,
            "no companion IBM bullets artifact",
            "skipped",
            None,
        )

    structure_copy = False
    if companion:
        for line in companion.splitlines():
            if ":" not in line:
                continue
            text = line.split(":", 1)[-1].strip()
            words = re.findall(r"[A-Za-z0-9%$]+", text.lower())
            if len(words) >= 5:
                prefix = " ".join(words[:5])
                if prefix and prefix in narrative_sentence.lower():
                    structure_copy = True
                    break
    add(
        "x2_no_bullet_sentence_structure_copy",
        not structure_copy,
        structure_copy,
        False,
        "Narrative copies a bullet-leading phrase.",
    )

    comma_count = narrative_sentence.count(",")
    stacked_summary = comma_count > ROLE_NARRATIVE_MAX_COMMAS or narrative_sentence.count(";") >= 2
    add(
        "x2_no_five_bullet_roll_up_tone",
        not stacked_summary,
        comma_count,
        f"<{ROLE_NARRATIVE_MAX_COMMAS + 1} commas",
        f"Reads like stacked bullet summary: {comma_count} commas, at most {ROLE_NARRATIVE_MAX_COMMAS} allowed.",
    )

    add(
        "x2_no_inline_source_tags",
        not INLINE_SOURCE_PATTERN.search(narrative_sentence),
        "tags",
        "absent",
        "Inline source tags in narrative.",
    )
    add(
        "x2_no_first_person",
        not FIRST_PERSON_PATTERN.search(narrative_sentence),
        "first person",
        "absent",
        "First person in narrative.",
    )
    add("x2_no_em_dash", EM_DASH not in narrative_sentence, "em dash", "absent", "Em dash found.")
    filler_hit = next((f for f in GENERIC_FILLER if f.lower() in narrative_sentence.lower()), None)
    add("x2_no_generic_filler", filler_hit is None, filler_hit or "none", "absent", "Generic filler.")

    term_hits = [pat for pat in UNIFY_RUNTIME_TERM_PATTERNS if re.search(pat, narrative_sentence, re.I)]
    add(
        "x2_no_unify_runtime_terms",
        not term_hits,
        term_hits,
        [],
        "Unify runtime vocabulary leaked into IBM narrative.",
    )

    json_ok, json_reason = check_json_parse_valid(parsed_output, raw_output)
    add("x2_json_parse_valid", json_ok, json_reason, None, json_reason)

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

    # Per-lane roster from section_judge_policy (W4, apps-rg-aig-remaining-lanes-closeout-d4e1f7):
    # narratives run the recalibrated single-judge panel (slot1_judge); the global exec-summary
    # roster fallback demanded openai_chatgpt the lane policy never runs (W0-A class drift).
    from apps_rg.runtime.section_judge_policy import get_section_judge_policy

    _required = list(get_section_judge_policy("ibm_narrative").required_judge_providers)
    judges_ok, judges_reason = check_judge_rows_present(x1d_judges, required_providers=_required)
    add("x2_x1d_required_judges_present", judges_ok, judges_reason, _required, judges_reason)

    if x1d_judges:
        blocked_invalid = []
        for judge in x1d_judges:
            if str(judge.get("evaluator_mode", "")).startswith("BLOCKED_"):
                schema_ok, _ = check_judge_schema_valid(judge)
                if not schema_ok:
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

    skip_mock_language_gate = bool(offline_contract_stub_enabled())
    active_mock_language_gate = (
        runtime_generation_status == "REAL_LLM"
        and not test_only_mock_provider
        and not skip_mock_language_gate
    )

    if not active_mock_language_gate:
        add(
            "x2_no_mock_or_plumbing_language_in_real_l2_output",
            True,
            "not_applicable",
            "skipped",
            None,
        )
    else:
        haystack = _product_fields_haystack_for_mock_language_gate(
            narrative_sentence=narrative_sentence,
            parsed_output=parsed_output,
            claim_ledger=claim_ledger,
        )
        offenders = [tok for tok in REAL_L2_MOCK_LANGUAGE_BANNED_SUBSTRINGS if tok in haystack]
        mock_lang_failure = (
            f"L2 payload contains test/plumbing/mock phrasing tokens: {offenders}"
            if offenders
            else None
        )
        add(
            "x2_no_mock_or_plumbing_language_in_real_l2_output",
            not offenders,
            offenders if offenders else "no_stale_mock_terms_detected",
            "no_mock_plumbing_lexicon_tokens",
            mock_lang_failure,
        )

    from apps_rg.runtime.validators.section_input_usage_x2 import append_section_input_usage_x2_gates

    if (srfs_source_fact_slice_gate_active or proof_pool_metadata) and allowed_fact_ids:
        from apps_rg.runtime.sections import graph_evidence_contract as _graph_evidence
        from apps_rg.runtime.validators.proof_pool_source_fact_validation import (
            evaluate_proof_pool_source_fact_gate,
            proof_pool_x2_gate_id,
        )

        coll_inr = _graph_evidence.collect_source_fact_ids_from_claim_ledger(claim_ledger)
        allow_inr = {str(x).strip() for x in allowed_fact_ids if str(x).strip()}
        ok_inr, env_inr, fail_inr = evaluate_proof_pool_source_fact_gate(
            section_id="ibm_narrative",
            collected_ids=coll_inr,
            allowed_fact_ids=allow_inr,
            proof_pool_metadata=proof_pool_metadata,
            proof_pool_ref=proof_pool_ref,
            proof_pool_digest=proof_pool_digest,
        )
        add(
            proof_pool_x2_gate_id(
                "ibm_narrative",
                proof_pool_metadata=proof_pool_metadata,
                srfs_slice_gate_active=srfs_source_fact_slice_gate_active,
            ),
            ok_inr,
            env_inr,
            "active_proof_pool_allowlist_exact",
            fail_inr,
        )

    _allow = set(str(x) for x in (allowed_fact_ids or [])) or set(IBM_BULLET_IDS)
    append_section_input_usage_x2_gates(
        gates,
        artifacts_dir=artifacts_dir or Path("artifacts/apps_rg/runtime_proofs/ibm_narrative"),
        allowed_fact_ids=_allow,
        claim_ledger=claim_ledger,
        text_claim_coverage=text_claim_coverage,
    )

    # -----------------------------------------------------------------------
    # Narrative alignment quality gates (seniority, consulting blocklist, specificity, etc.)
    # -----------------------------------------------------------------------
    from apps_rg.runtime.validators.narrative_quality_x2 import (
        check_narrative_base_prose_ngram_overlap, check_narrative_bullet_cosine_similarity,
        check_narrative_e0_ngram_overlap, check_narrative_no_consulting_language,
        check_narrative_not_bullet_recap, check_narrative_seniority_floor,
        check_narrative_technical_specificity, check_narrative_upstream_graph_proof_bundle,
    )

    # Gate: seniority floor (HARD FAIL)
    sen_r = check_narrative_seniority_floor(narrative_sentence)
    add(sen_r.gate_id, sen_r.passed, sen_r.observed_value, sen_r.threshold, sen_r.failure_reason)

    # Gate: no consulting language (HARD FAIL)
    consult_r = check_narrative_no_consulting_language(narrative_sentence)
    add(consult_r.gate_id, consult_r.passed, consult_r.observed_value, consult_r.threshold, consult_r.failure_reason)

    # Gate: technical specificity floor (HARD FAIL)
    spec_r = check_narrative_technical_specificity(narrative_sentence)
    add(spec_r.gate_id, spec_r.passed, spec_r.observed_value, spec_r.threshold, spec_r.failure_reason)

    # Gate: not bullet recap (WARN mode)
    companion_bullets_list = [line.strip() for line in (companion_bullet_texts or "").split("\n") if line.strip()]
    recap_r = check_narrative_not_bullet_recap(narrative_sentence, companion_bullets_list, warn_only=True)
    add(recap_r.gate_id, recap_r.passed, recap_r.observed_value, recap_r.threshold, recap_r.failure_reason)
    from apps_rg.runtime.quality.overlap_engine import evaluate_narrative_section_overlap

    ibm_n_ov = evaluate_narrative_section_overlap(
        narrative_sentence,
        companion_bullets_list,
        section_id="ibm_narrative",
        employer="ibm",
    )
    add(
        "x2_overlap_engine",
        ibm_n_ov.passed,
        ibm_n_ov.to_dict(),
        "zero repeated signature terms/figures; pairwise IDF/dense/3-gram similarity within bounds",
        None if ibm_n_ov.passed else ibm_n_ov.diagnostic_summary(section_id="ibm_narrative"),
    )
    if companion_bullets_list:
        add(
            "x2_narrative_bullet_overlap",
            ibm_n_ov.passed,
            {
                "max_pairwise_content_cosine": ibm_n_ov.max_narrative_to_bullet_idf_cosine,
                "verdict": ibm_n_ov.verdict,
                "failing_channels": [] if ibm_n_ov.passed else list(ibm_n_ov.failing_channels(section_id="ibm_narrative")),
            },
            {"max_pairwise_cosine": narrative_bullet_cosine_max()},
            None if ibm_n_ov.passed else ibm_n_ov.diagnostic_summary(section_id="ibm_narrative"),
        )

    # Gate: upstream graph proof required (WARN mode)
    upstream_x2 = [
        {"gate_id": g.gate_id, "pass_": g.pass_}
        for g in gates
        if "graph_skill_node_ids" in (g.gate_id or "")
    ]
    upstream_r = check_narrative_upstream_graph_proof_bundle(upstream_x2, warn_only=True)
    add(
        upstream_r.gate_id,
        upstream_r.passed,
        upstream_r.observed_value,
        upstream_r.threshold,
        upstream_r.failure_reason,
    )

    # Gate: base prose n-gram overlap (WARN mode)
    base_narrative_texts: list[str] = []
    if parsed_output and isinstance(parsed_output, dict):
        _rp = parsed_output.get("_runtime_payload_ref") or {}
        if isinstance(_rp, dict):
            _role_narrative = str(
                (_rp.get("base_resume", {}) or {}).get("role_narrative", "")
            ).strip()
            if _role_narrative:
                base_narrative_texts = [_role_narrative]
    base_narr_r = check_narrative_base_prose_ngram_overlap(
        narrative_sentence, base_narrative_texts, warn_only=True
    )
    add(
        base_narr_r.gate_id,
        base_narr_r.passed,
        base_narr_r.observed_value,
        base_narr_r.threshold,
        base_narr_r.failure_reason,
    )

    # Gate: E0 n-gram overlap (WARN mode)
    e0_narr_r = check_narrative_e0_ngram_overlap(narrative_sentence, [], warn_only=True)
    add(
        e0_narr_r.gate_id,
        e0_narr_r.passed,
        e0_narr_r.observed_value,
        e0_narr_r.threshold,
        e0_narr_r.failure_reason,
    )

    section_plan = (proof_pool_metadata or {}).get("selected_graph_evidence_plan")
    for row in [
        *reserved_detail_gates(narrative_sentence or "", section_plan),
        *employer_team_relation_gates(narrative_sentence or "", "ibm_narrative"),
        *narrative_team_mandate_scope_gates(
            narrative_sentence or "", section_plan, (parsed_output or {}).get("claim_ledger")
        ),
    ]:
        add(row["gate_id"], row["pass"], row["observed_value"], row["threshold"], row["failure_reason"])
    return gates


def count_ibm_narrative_metric_hits(narrative: str) -> int:
    return _count_metric_hits(narrative)


def companion_ibm_bullets_have_full_metric_bundle(companion_bullet_texts: str) -> bool:
    return _companion_ibm_bullets_have_metrics(companion_bullet_texts)


__all__ = [
    "IBM_NARRATIVE_THEME_TRIGGERS",
    "IBM_RESUME_JARGON_BANNED_PHRASES",
    "check_ibm_narrative_claim_ledger_clause_decomposition",
    "check_ibm_narrative_no_meta_disclaimer_in_display",
    "run_ibm_narrative_x2_gates",
    "count_ibm_narrative_metric_hits",
    "companion_ibm_bullets_have_full_metric_bundle",
    "ibm_narrative_material_fact_ids_for_sentence",
    "ibm_narrative_mechanism_fact_ids_for_sentence",
    "ibm_narrative_mechanism_support_observation",
]
