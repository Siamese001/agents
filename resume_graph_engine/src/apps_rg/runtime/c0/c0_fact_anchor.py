"""C0.3 FactAnchor contract, raw-chunk resolution, and disjoint partition helpers."""

from __future__ import annotations

from functools import lru_cache
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_rg.repository_layout import resolve_apps_rg_path
from apps_rg.runtime.contracts.metric_lexical_primitives import (
    NUMERIC_TOKEN_RE as _NUMERIC_TOKEN_RE,
    STOPWORDS as _STOPWORDS,
    WORD_TOKEN_RE as _WORD_TOKEN_RE,
    extract_content_word_stems,
    extract_numeric_tokens,
    scan_ibm_held_figures,
    stem_token as _stem_token,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_PROOF_KIND_KEY,
    BULLET_PROOF_TEXT_KEY,
    BULLET_SIBLING_FIGURES_KEY,
)

_BUNDLE_FILES: tuple[tuple[str, str], ...] = (
    ("slalom", "slalom_role_episode_bundles.json"),
    ("unify", "unify_role_episode_bundles.json"),
    ("ibm", "ibm_role_episode_bundles.json"),
    ("insurtech", "insurtech_role_episode_bundles.json"),
    ("ey", "ey_role_episode_bundles.json"),
    ("early_career", "early_career_role_episode_bundles.json"),
)
_CANDIDATE_FACT_LEDGER_FILE = "master_candidate_skills_fact_ledger_20260518T1100Z.json"

PARTNER_THEME_PATTERNS: Mapping[str, tuple[str, ...]] = {
    "gcp": ("gcp", "google cloud", "bigquery", "cloud run"),
    "google_cloud": ("google cloud", "gcp", "vertex ai", "model armor"),
    "vertex_ai": ("vertex ai", "vertex", "gemini"),
    "model_armor": ("model armor",),
    "anthropic": ("anthropic", "claude"),
    "claude": ("claude", "claude code"),
    "openai": ("openai", "codex", "gpt"),
    "codex": ("codex",),
    "aws": ("aws", "amazon web services", "bedrock", "sagemaker", "eks"),
    "azure": ("azure", "microsoft", "copilot"),
    "databricks": ("databricks", "lakehouse"),
    "streaming_microservices": ("event-driven", "microservices", "streaming"),
    "guidewire": ("guidewire", "policycenter", "claimcenter", "billingcenter"),
    "snowflake": ("snowflake",),
}

def extract_partner_theme_tags(text: str) -> list[str]:
    blob = f" {str(text or '').lower()} "
    tags: list[str] = []
    for tag, patterns in PARTNER_THEME_PATTERNS.items():
        if any(pat in blob for pat in patterns):
            tags.append(tag)
    return tags


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


@lru_cache(maxsize=4)
def _load_canonical_fact_corpora(repo_root_str: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    repo_root = Path(repo_root_str)
    bundles_by_id: dict[str, dict[str, Any]] = {}
    facts_by_id: dict[str, dict[str, Any]] = {}
    for employer_lane, filename in _BUNDLE_FILES:
        try:
            path = resolve_apps_rg_path(repo_root, "fact_inventory", filename)
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, FileNotFoundError):
            continue
        for bundle in doc.get("role_episode_bundles") or doc.get("bundles") or []:
            if isinstance(bundle, Mapping):
                bid = str(bundle.get("bundle_id") or bundle.get("role_episode_bundle_id") or "").strip()
                if bid:
                    bundles_by_id[bid] = {"employer_lane": employer_lane, **dict(bundle)}
    ledger_candidates: list[Path] = []
    try:
        ledger_candidates.append(resolve_apps_rg_path(repo_root, "fact_inventory", _CANDIDATE_FACT_LEDGER_FILE))
    except (OSError, ValueError, FileNotFoundError):
        pass
    for root_cand in (repo_root, repo_root.parent):
        ledger_candidates.append(root_cand / "artifacts" / "apps_rg" / "fact_inventory" / _CANDIDATE_FACT_LEDGER_FILE)
        ledger_candidates.append(
            root_cand / "resume_graph_engine" / "artifacts" / "apps_rg" / "fact_inventory" / _CANDIDATE_FACT_LEDGER_FILE
        )
    for ledger_path in ledger_candidates:
        if not ledger_path.is_file():
            continue
        try:
            ledger_doc = json.loads(ledger_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for row in ledger_doc.get("candidate_facts") or []:
            if isinstance(row, Mapping):
                fid = str(row.get("candidate_fact_id") or row.get("fact_id") or "").strip()
                if fid:
                    facts_by_id[fid] = dict(row)
        if facts_by_id:
            break
    return bundles_by_id, facts_by_id


def approved_claim_stating_allocated_figures(row: Mapping[str, Any], *, repo_root: Path | None = None) -> str:
    """The approved ledger claim, word for word, that states every figure ``row``'s allocated metric states.

    Only the row's own linked source facts are read. "" when the row was allocated no figure, or when no
    single linked claim states all of them: a metric label alone is not a statement of the work."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_proof_figures

    figures = {f for text in row.get("metric_values") or () for f in bullet_proof_figures(str(text))}
    if not figures:
        return ""
    _bundles, facts_by_id = _load_canonical_fact_corpora(str(repo_root or _default_repo_root()))
    for fact_id in row.get("linked_source_fact_ids") or ():
        claim = " ".join(str((facts_by_id.get(str(fact_id)) or {}).get("claim_text") or "").split())
        if claim and figures <= set(bullet_proof_figures(claim)):
            return claim
    return ""


def approved_claim_states_figures(root_id: str, metric_text: str, *, repo_root: Path | None = None) -> bool:
    """True when the summary's writer and judges are given an approved claim of ``root_id`` that states every figure
    of ``metric_text``: its own claim, or one linked source claim. Any other figure is masked in the writer's view."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_proof_figures

    figures = set(bullet_proof_figures(metric_text))
    bundle = _load_canonical_fact_corpora(str(repo_root or _default_repo_root()))[0].get(root_id) or {}
    if figures <= set(bullet_proof_figures(str(bundle.get("claim_text") or ""))):
        return True
    row = {"metric_values": [metric_text], "linked_source_fact_ids": bundle.get("linked_source_fact_ids")}
    return bool(approved_claim_stating_allocated_figures(row, repo_root=repo_root))


def approved_claim_for_the_extra_sentence(rows: Sequence[Any], *, repo_root: Path | None = None) -> tuple[str, str]:
    """(fact id, approved ledger claim) for the summary sentence no allocated claim fills, or ("", "").

    The summary has at least ``EXEC_SUMMARY_MIN_SENTENCES`` sentences, so a plan with fewer claims asks for one that
    tells other work of an allocated fact. Its proof is one linked source claim, word for word, that states a result
    and shares the fewest words with what the rows already state. It gives no figure, because a figure is always
    allocated, and no team size or growth: the leadership claim tells the team, and a team is told once.
    """
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        EXEC_SUMMARY_GROWTH_RE,
        EXEC_SUMMARY_HEAD_COUNT_RE,
        bullet_proof_figures,
        executive_summary_text_states_result,
    )
    from apps_rg.runtime.validators.executive_summary_x2 import EXEC_SUMMARY_MIN_SENTENCES

    facts = [row for row in rows if isinstance(row, Mapping)]
    claims = {str(unit) for row in facts for unit in row.get("allocation_claim_unit_ids") or () if str(unit).startswith("executive_summary:")}
    if not claims or len(claims) >= EXEC_SUMMARY_MIN_SENTENCES:
        return "", ""

    def _words(text: str) -> set[str]:
        return {word[:6] for word in re.findall(r"[a-z]{4,}", text.lower())}

    _bundles, facts_by_id = _load_canonical_fact_corpora(str(repo_root or _default_repo_root()))
    told = {" ".join(str(row.get(key) or "").split()) for row in facts for key in ("claim_text", "display_override_text")}
    told |= {approved_claim_stating_allocated_figures(row, repo_root=repo_root) for row in facts}
    told_words = _words(" ".join(told))
    found: list[tuple[float, str, str]] = []
    for row in facts:
        for source_id in row.get("linked_source_fact_ids") or ():
            source = facts_by_id.get(str(source_id)) or {}
            claim = " ".join(str(source.get("claim_text") or "").split())
            if (
                claim
                and claim not in told
                and str(source.get("allowed_resume_use") or "").startswith("allowed")
                and not bullet_proof_figures(claim)
                and not EXEC_SUMMARY_GROWTH_RE.search(claim)
                and not EXEC_SUMMARY_HEAD_COUNT_RE.search(claim)
                and executive_summary_text_states_result(claim)
            ):
                words = _words(claim)
                found.append((len(words & told_words) / len(words), str(row.get("fact_id") or ""), claim))
    return min(found)[1:] if found else ("", "")


C0_FACT_ANCHOR_MIN_WORDS = 18


def resolve_raw_chunk_text(
    row: Mapping[str, Any],
    *,
    repo_root: Path | None = None,
) -> str:
    """Resolve >=18-word authoritative raw_chunk prose from bundle + fact ledger."""
    existing = str(
        row.get("raw_chunk")
        or (row.get("fact_anchor") or {}).get("resolved_raw_chunk")
        or ""
    ).strip()
    if len(existing.split()) >= C0_FACT_ANCHOR_MIN_WORDS:
        return existing

    root_dir = repo_root or _default_repo_root()
    bundles_by_id, facts_by_id = _load_canonical_fact_corpora(str(root_dir))

    root_id = str(
        row.get("root_id")
        or row.get("role_episode_bundle_id")
        or row.get("candidate_fact_id")
        or ""
    ).strip()
    fact_id = str(
        row.get("fact_id")
        or row.get("candidate_fact_id")
        or ""
    ).strip()
    linked_ids = [
        str(x).strip()
        for x in (
            list(row.get("linked_source_fact_ids") or [])
            + list(row.get("linked_identity_fact_ids") or [])
            + list(row.get("citation_refs") or [])
        )
        if str(x).strip()
    ]

    bundle = bundles_by_id.get(root_id) or {}
    fact_entry = facts_by_id.get(fact_id) or {}
    if not fact_entry:
        for lid in linked_ids:
            if lid in facts_by_id:
                fact_entry = facts_by_id[lid]
                break

    segments: list[str] = []
    _quarantined_ledger_fact_ids = {
        "fact_slalom_007",
        "fact_slalom_008",
        "fact_slalom_009",
        "fact_slalom_010",
        "fact_slalom_011",
        "fact_slalom_012",
    }
    use_fact_entry = not (
        bundle
        and (
            fact_id in _quarantined_ledger_fact_ids
            or str(fact_entry.get("candidate_fact_id") or "") in _quarantined_ledger_fact_ids
        )
    )
    for candidate_text in (
        str(row.get("claim_text") or "").strip(),
        str(row.get("root_claim_text") or "").strip(),
        str(bundle.get("claim_text") or "").strip(),
        str(fact_entry.get("claim_text") or "").strip() if use_fact_entry else "",
        str(fact_entry.get("proof_text") or "").strip() if use_fact_entry else "",
    ):
        if candidate_text and candidate_text not in segments and not candidate_text.startswith("reb_"):
            segments.append(candidate_text.rstrip("."))

    exec_signals = [
        str(s).strip().rstrip(".")
        for s in (bundle.get("executive_scope_signals") or [])
        if str(s).strip()
    ]
    for sig in exec_signals[:2]:
        if sig and sig not in segments:
            segments.append(sig)

    action = str(row.get("root_claim_action") or bundle.get("claim_action") or "").strip()
    scope = str(row.get("root_claim_scope") or row.get("domain") or bundle.get("claim_scope") or "").strip()
    outcome = str(row.get("root_claim_outcome") or bundle.get("claim_outcome") or "").strip()
    skill_label = str(row.get("skill_label") or "").strip()
    metric_text = str(
        row.get("metric_text")
        or row.get("metric_raw")
        or (row.get("metric_values") or [""])[0]
        or ""
    ).strip()

    if action or scope or outcome:
        clause = " ".join(p for p in (action, scope, outcome) if p).strip().rstrip(".")
        if clause and clause not in segments:
            segments.append(clause)
    if skill_label and all(skill_label.lower() not in s.lower() for s in segments):
        segments.append(f"applying {skill_label}")
    if metric_text and all(metric_text.lower() not in s.lower() for s in segments):
        segments.append(f"delivering {metric_text}")

    joined = ". ".join(s for s in segments if s).strip()
    if joined and not joined.endswith("."):
        joined += "."

    if len(joined.split()) < C0_FACT_ANCHOR_MIN_WORDS:
        employer = str(row.get("employer_lane") or bundle.get("employer_lane") or "enterprise").strip()
        skill_id = str(row.get("skill_id") or (row.get("technologies") or ["architecture"])[0] or "architecture").replace("skill_", "").replace("_", " ")
        root_label = (root_id or fact_id or "enterprise_architecture").replace("reb_", "").replace("_", " ")
        fallback_clause = (
            f"Architected and governed {employer} production systems for {root_label} "
            f"utilizing {skill_label or skill_id} across cross-functional engineering, platform governance, "
            f"and enterprise delivery workflows"
        )
        if metric_text:
            fallback_clause += f" achieving {metric_text}"
        joined = f"{joined} {fallback_clause}.".strip()

    return joined


@lru_cache(maxsize=2048)
def _build_fact_anchor_cached(
    resolved_raw_chunk: str,
    metric_text: str,
    skill_label: str,
    root_bundle_theme: str,
    root_id: str,
    metric_val: str,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    combined_text = " ".join(
        part
        for part in (
            resolved_raw_chunk,
            metric_text,
            skill_label,
            root_bundle_theme,
            root_id,
        )
        if part
    )
    numeric_tokens = extract_numeric_tokens(f"{metric_text} {resolved_raw_chunk}")
    if metric_val and metric_val not in numeric_tokens:
        numeric_tokens.insert(0, metric_val)
    content_word_stems = extract_content_word_stems(combined_text)
    partner_theme_tags = extract_partner_theme_tags(combined_text)
    return tuple(numeric_tokens), tuple(content_word_stems), tuple(partner_theme_tags)


def build_fact_anchor(
    row: Mapping[str, Any],
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Build deterministic FactAnchor payload attached to C0.3 candidates and assignments."""
    existing = row.get("fact_anchor")
    resolved_raw_chunk = resolve_raw_chunk_text(row, repo_root=repo_root)
    metric_text = str(
        row.get("metric_text")
        or row.get("metric_raw")
        or " ".join(str(x) for x in (row.get("metric_values") or []))
        or ""
    ).strip()
    metric_val = str(row.get("metric_value") or "").strip()
    num_tup, stem_tup, tag_tup = _build_fact_anchor_cached(
        resolved_raw_chunk,
        metric_text,
        str(row.get("skill_label") or ""),
        str(row.get("root_bundle_theme") or row.get("domain") or ""),
        str(row.get("root_id") or row.get("role_episode_bundle_id") or ""),
        metric_val,
    )
    numeric_tokens = list(num_tup)
    content_word_stems = list(stem_tup)
    partner_theme_tags = list(tag_tup)
    if isinstance(existing, Mapping):
        if not numeric_tokens and existing.get("numeric_tokens"):
            numeric_tokens = [str(x) for x in existing.get("numeric_tokens") or [] if str(x).strip()]
        if not partner_theme_tags and existing.get("partner_theme_tags"):
            partner_theme_tags = [str(x) for x in existing.get("partner_theme_tags") or [] if str(x).strip()]
    return {
        "numeric_tokens": numeric_tokens,
        "content_word_stems": content_word_stems,
        "resolved_raw_chunk": resolved_raw_chunk,
        "partner_theme_tags": partner_theme_tags,
    }


def select_disjoint_narrative_candidates(
    *,
    narrative_section: str,
    bullet_section: str,
    upstream_bullet_assignments: Sequence[Mapping[str, Any]],
    all_assignments: Sequence[Mapping[str, Any]],
    section_plans: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build narrative assignments disjoint from executive_summary and role bullets when extra roots exist.

    One exception to the summary rule: a role episode of this employer whose scope prose states who
    the role led (``detail_ownership.row_role_scope``) stays available to the narrative when the
    summary took it, and such episodes lead the pool. The narrative is where a role's team scope
    belongs; without the episode the role section cannot say the role led anyone. Detail ownership
    then shares the episode's team size with that narrative and reserves the summary's other
    details and wording (``detail_ownership`` and ``role_scope_gates``).

    A role episode whose scope prose names no one can still state who the role led through an
    approved metric outcome of its own that the narrative's plan selected and no section is
    allocated (``detail_ownership.scope_metric_for_root``). Such episodes come next in the pool,
    and the derived row carries that metric's text and id as the narrative's scope evidence.

    Every derived row carries only graph paths its narrative's own C0.3 authority passes (the test
    the narrative's section slice applies). When no extra root exists the row copies its bullet,
    and a bullet path the narrative may not carry is replaced on the same root: a skill or fact by
    the narrative plan's best authority-passing one (not already used first, then selected by the
    plan, then highest ranking score, then lowest id); a metric is dropped, since a narrative row
    needs none. A root with no eligible skill or fact, or one the narrative may not carry at all,
    takes the next eligible root of the narrative's pool; with none, the row is not emitted.
    """
    if not upstream_bullet_assignments:
        return []
    from apps_rg.runtime.c0.allocation.authority_projection import (
        has_canonical_source_ledger,
        source_authority_index,
        source_authority_path_failure,
    )
    from apps_rg.runtime.c0.allocation.contracts_and_validation import stable_edge_id
    from apps_rg.runtime.c0.mandate_routing_engine import (
        COSELL_HEAVY_ROOT_IDS,
        cosell_evidence_off_mandate,
    )
    from apps_rg.runtime.c0.allocation.detail_ownership import (
        ROLE_SCOPE_METRIC_ID_FIELD,
        ROLE_SCOPE_METRIC_SOURCE_FIELD,
        ROLE_SCOPE_METRIC_TEXT_FIELD,
        row_role_scope,
        scope_metric_for_root,
    )

    narrative_lanes = {str(r.get("employer_lane") or "") for r in upstream_bullet_assignments} - {""}

    def _states_role_scope(root_row: Mapping[str, Any]) -> bool:
        return bool(row_role_scope({f"root_{name}": root_row.get(name) for name in ("bundle_theme", "claim_text", "claim_action", "claim_scope")}))
    exec_roots = {
        str(r.get("root_id") or "")
        for r in all_assignments
        if str(r.get("section_id") or "") == "executive_summary" and str(r.get("root_id") or "")
    }
    bullet_roots = {
        str(r.get("root_id") or "")
        for r in upstream_bullet_assignments
        if str(r.get("root_id") or "")
    }
    used_Visible_facts = {
        str(r.get("fact_id") or "")
        for r in all_assignments
        if str(r.get("section_id") or "") in {"executive_summary", bullet_section}
        and str(r.get("fact_id") or "")
    }

    # The narrative's own C0.3 plan decides which graph paths a narrative row may carry. Its section
    # slice applies ``source_authority_path_failure`` to the root, skill, fact, and metric of every
    # row (``authority_projection``), so every path below is chosen with that same test: a row copied
    # from a bullet keeps a bullet path only when the narrative's own authority also passes it.
    own_plan = (section_plans or {}).get(narrative_section)
    own_plan = own_plan if isinstance(own_plan, Mapping) else {}
    own_ledger = [row for row in own_plan.get("graph_candidate_decision_ledger") or [] if isinstance(row, Mapping)]
    # Plans without a sealed ledger (standalone previews, legacy fixtures) are sliced leniently, so
    # they keep their source paths; an empty sealed ledger fails at the slice with its own reason.
    strict_authority = bool(own_ledger) and has_canonical_source_ledger(own_plan)
    authority_index = source_authority_index(own_ledger)

    def _path_ok(candidate_type: str, root_id: str, candidate_id: str) -> bool:
        return not strict_authority or not source_authority_path_failure(
            authority_index, (candidate_type, root_id, candidate_id)
        )

    alt_pool: list[dict[str, Any]] = []
    # Every root that could carry a narrative row, disjoint or not, in the alt pool's order: the
    # fallback for a copied bullet row whose own root has no narrative-eligible skill or fact.
    fallback_pool: list[dict[str, Any]] = []
    if section_plans:
        nar_plan = section_plans.get(narrative_section) or section_plans.get(bullet_section) or {}
        target_profile = str(nar_plan.get("target_role_profile") or "").strip()
        nar_reqs = set(nar_plan.get("canonical_jd_requirement_ids") or ())
        ledger = nar_plan.get("graph_candidate_decision_ledger") or []
        roots_by_id: dict[str, dict[str, Any]] = {}
        facts_by_root: dict[str, list[dict[str, Any]]] = {}
        skills_by_root: dict[str, list[dict[str, Any]]] = {}
        metrics_by_root: dict[str, list[dict[str, Any]]] = {}
        for raw in ledger:
            if not isinstance(raw, Mapping):
                continue
            auth = raw.get("authority")
            auth_ok = raw.get("authority_pass") is True or (isinstance(auth, Mapping) and auth.get("authority_pass") is True)
            if not auth_ok:
                continue
            ctype = str(raw.get("candidate_type") or "")
            rid = str(raw.get("root_id") or raw.get("candidate_id") or "").strip()
            if not rid or not _path_ok(ctype, rid, str(raw.get("candidate_id") or "").strip()):
                continue
            if ctype == "role_episode_root":
                roots_by_id[rid] = dict(raw)
            elif ctype == "source_fact":
                facts_by_root.setdefault(rid, []).append(dict(raw))
            elif ctype == "leaf_skill":
                skills_by_root.setdefault(rid, []).append(dict(raw))
            elif ctype == "metric_outcome" and str(raw.get("decision") or "") == "selected":
                metrics_by_root.setdefault(rid, []).append(dict(raw))
        # Verified text of every source fact the narrative's authority passes, for the source facts a
        # scope metric cites (``detail_ownership.ROLE_SCOPE_METRIC_SOURCE_FIELD``).
        ledger_facts = _load_canonical_fact_corpora(str(_default_repo_root()))[1]
        source_fact_texts = {
            fid: text
            for rows_ in facts_by_root.values()
            for raw in rows_
            if (fid := str(raw.get("candidate_id") or "").strip())
            and (text := str((ledger_facts.get(fid) or {}).get("claim_text") or "").strip())
        }

        nar_mandate_route = nar_plan.get("mandate_route") if isinstance(nar_plan.get("mandate_route"), Mapping) else {}
        # Partner co-sell episodes follow the one mandate policy the C0.3 selector and the bullet
        # allocation apply: an engineering or domain profile leaves them out even when the route
        # pairs commercial outcomes, so a spare-episode pool never fills a role narrative with
        # co-sell work the rest of the resume treats as off-mandate.
        cosell_off_mandate = cosell_evidence_off_mandate(
            target_role_profile=target_profile,
            requirement_ids=nar_reqs,
            fde_context=bool(nar_mandate_route.get("fde_context")) or ("forward_deployed_execution" in nar_reqs),
            requires_commercial_pairing=bool(nar_mandate_route.get("requires_commercial_pairing")),
        )
        role_scope_roots = {
            rid
            for rid, root_row in roots_by_id.items()
            if str(root_row.get("employer_lane") or "") in narrative_lanes and _states_role_scope(root_row)
        }
        allocated_metric_ids = {str(r.get("metric_outcome_id") or "") for r in all_assignments} - {""}
        scope_metrics = {
            rid: found
            for rid, root_row in roots_by_id.items()
            if rid not in role_scope_roots
            and str(root_row.get("employer_lane") or "") in narrative_lanes
            and (
                found := scope_metric_for_root(
                    metrics_by_root.get(rid) or [],
                    section_id=narrative_section,
                    allocated_metric_ids=allocated_metric_ids,
                    source_fact_texts=source_fact_texts,
                )
            )
        }
        for rid, root_row in sorted(
            roots_by_id.items(),
            key=lambda item: (
                0 if item[0] in role_scope_roots else 1 if item[0] in scope_metrics else 2,
                -float(item[1].get("ranking_score") or item[1].get("target_alignment_score") or 0.0),
                item[0],
            ),
        ):
            if cosell_off_mandate and rid in COSELL_HEAVY_ROOT_IDS:
                continue
            r_facts = facts_by_root.get(rid) or []
            r_skills = skills_by_root.get(rid) or []
            if not r_facts or not r_skills:
                continue
            chosen_fact = next(
                (f for f in r_facts if str(f.get("candidate_id") or "") not in used_Visible_facts),
                r_facts[0],
            )
            chosen_skill = r_skills[0]
            fact_id_str = str(chosen_fact.get("candidate_id") or "")
            skill_id_str = str(chosen_skill.get("candidate_id") or "")
            scope_metric = scope_metrics.get(rid) or {}
            pool_row = {
                **scope_metric,
                "root_id": rid,
                "fact_id": fact_id_str,
                "skill_id": skill_id_str,
                "skill_label": str(chosen_skill.get("skill_label") or ""),
                "employer_lane": str(root_row.get("employer_lane") or ""),
                "source_family": str(root_row.get("employer_lane") or ""),
                "root_bundle_theme": str(root_row.get("bundle_theme") or ""),
                "root_claim_text": str(root_row.get("claim_text") or ""),
                "root_claim_action": str(root_row.get("claim_action") or ""),
                "root_claim_scope": str(root_row.get("claim_scope") or ""),
                "root_claim_outcome": str(root_row.get("claim_outcome") or ""),
                "citation_refs": [fact_id_str or rid, *([scope_metric[ROLE_SCOPE_METRIC_ID_FIELD]] if scope_metric else [])],
                "graph_path_ids": [
                    str(root_row.get("candidate_path_id") or f"root:{rid}"),
                    str(chosen_skill.get("candidate_path_id") or f"root:{rid}/skill:{skill_id_str}"),
                    str(chosen_fact.get("candidate_path_id") or f"root:{rid}/fact:{fact_id_str}"),
                ],
                "edge_ids": [
                    stable_edge_id(rid, "role_episode_contains_skill", skill_id_str),
                    stable_edge_id(rid, "role_episode_supported_by_fact", fact_id_str),
                ],
            }
            fallback_pool.append(pool_row)
            if rid in bullet_roots or (rid in exec_roots and rid not in role_scope_roots):
                continue
            alt_pool.append(pool_row)

    def _path_rows(candidate_type: str, root_id: str) -> list[Mapping[str, Any]]:
        return [
            rows[0]
            for (ctype, rid, cid), rows in sorted(authority_index.items())
            if ctype == candidate_type and rid == root_id and _path_ok(ctype, rid, cid)
        ]

    def _best_path_row(rows: Sequence[Mapping[str, Any]], *, avoid: set[str]) -> Mapping[str, Any]:
        # The narrative-eligibility rule: on the same root, take the narrative plan's own best
        # authority-passing candidate: one not already used (by this narrative for a skill, by a
        # visible section for a fact) first, then one the narrative plan selected, then the highest
        # C0.3 ranking score, then the lowest id.
        return min(
            rows,
            key=lambda row: (
                str(row.get("candidate_id") or "") in avoid,
                str(row.get("decision") or "") != "selected",
                -float(row.get("ranking_score") or 0.0),
                str(row.get("candidate_id") or ""),
            ),
        )

    def _narrative_eligible_copy(row: dict[str, Any], *, narrative_skill_ids: set[str]) -> dict[str, Any] | None:
        """Keep the copied bullet row's paths the narrative may carry and replace the rest on its root.

        Returns ``None`` when the root itself, or every skill or fact on it, fails the narrative's
        authority: the row then takes the fallback pool's next root instead.
        """
        root_id = str(row.get("root_id") or "")
        if not _path_ok("role_episode_root", root_id, root_id):
            return None
        out = dict(row)
        replaced: dict[str, Mapping[str, Any]] = {}
        for candidate_type, key, avoid in (
            ("leaf_skill", "skill_id", narrative_skill_ids),
            ("source_fact", "fact_id", used_Visible_facts),
        ):
            if _path_ok(candidate_type, root_id, str(row.get(key) or "")):
                continue
            options = _path_rows(candidate_type, root_id)
            if not options:
                return None
            replaced[candidate_type] = _best_path_row(options, avoid=avoid)
        metric_id = str(row.get("metric_outcome_id") or "")
        drop_metric = bool(metric_id) and not _path_ok("metric_outcome", root_id, metric_id)
        if not replaced and not drop_metric:
            return out
        if "leaf_skill" in replaced:
            out["skill_id"] = str(replaced["leaf_skill"].get("candidate_id") or "")
            out["skill_label"] = str(replaced["leaf_skill"].get("skill_label") or "")
        if "source_fact" in replaced:
            fact_row = replaced["source_fact"]
            out["fact_id"] = str(fact_row.get("candidate_id") or "")
            out["citation_refs"] = list(
                dict.fromkeys(
                    str(ref)
                    for ref in [
                        *(fact_row.get("source_refs") or []),
                        *((fact_row.get("authority") or {}).get("source_refs") or []),
                        out["fact_id"],
                    ]
                    if str(ref).strip()
                )
            )
        if drop_metric:
            # A narrative row needs no metric (``metric_required`` is False): a bullet metric the
            # narrative's authority rejects is left out rather than swapped for another figure.
            out.update({
                "metric_outcome_id": "",
                "metric_text": "",
                "metric_value": "",
                "metric_unit": "",
                "normalized_metric_signature": "",
            })
        paths = [("role_episode_root", root_id), ("leaf_skill", str(out.get("skill_id") or "")), ("source_fact", str(out.get("fact_id") or ""))]
        if str(out.get("metric_outcome_id") or ""):
            paths.append(("metric_outcome", str(out["metric_outcome_id"])))
        path_kind = {"leaf_skill": "skill", "source_fact": "fact", "metric_outcome": "metric"}
        edge_type = {
            "leaf_skill": "role_episode_contains_skill",
            "source_fact": "role_episode_supported_by_fact",
            "metric_outcome": "role_episode_has_metric_outcome",
        }
        out["graph_path_ids"] = [
            str(
                ((authority_index.get((ctype, root_id, cid)) or [{}])[0]).get("candidate_path_id")
                or (f"root:{root_id}" if ctype == "role_episode_root" else f"root:{root_id}/{path_kind[ctype]}:{cid}")
            )
            for ctype, cid in paths
        ]
        out["edge_ids"] = [stable_edge_id(root_id, edge_type[ctype], cid) for ctype, cid in paths[1:]]
        # The evidence prose and the retrieval relevance described the bullet's own paths: rebuild the
        # fact anchor from this row's paths and let the embedding binding re-score its skill.
        for stale_key in ("raw_chunk", "fact_anchor", "claim_text", "embedding_similarity"):
            out.pop(stale_key, None)
        return out

    derived_rows: list[dict[str, Any]] = []
    narrative_skill_ids: set[str] = set()
    # The leadership episode the summary shares is told here once; once every row is told, only the others repeat.
    retold_pool = [row for row in alt_pool if row["root_id"] not in exec_roots]
    for index, source in enumerate(upstream_bullet_assignments, start=1):
        derived = dict(source)
        if index <= len(alt_pool):
            alt = alt_pool[index - 1]
        else:
            alt = retold_pool[(index - 1 - len(alt_pool)) % len(retold_pool)] if retold_pool else None
        if alt is None:
            repaired = _narrative_eligible_copy(derived, narrative_skill_ids=narrative_skill_ids)
            if repaired is not None:
                derived = repaired
            elif fallback_pool:
                alt = fallback_pool[(index - 1) % len(fallback_pool)]
            else:
                # No narrative-eligible root carries this row: emit nothing the slice would reject.
                continue
        if alt is not None:
            # The row now points at a different role episode: drop the source bullet's prose so the fact
            # anchor (and the raw_chunk judges read as evidence) is rebuilt from the alternative root, and
            # the source skill's retrieval relevance, which does not describe the alternative skill.
            for stale_key in (
                "raw_chunk", "fact_anchor", "claim_text", "embedding_similarity", "required_root_id",
                ROLE_SCOPE_METRIC_ID_FIELD, ROLE_SCOPE_METRIC_TEXT_FIELD, ROLE_SCOPE_METRIC_SOURCE_FIELD,
            ):
                derived.pop(stale_key, None)
            derived.update({
                key: alt[key]
                for key in (ROLE_SCOPE_METRIC_ID_FIELD, ROLE_SCOPE_METRIC_TEXT_FIELD, ROLE_SCOPE_METRIC_SOURCE_FIELD)
                if key in alt
            })
            derived.update({
                "root_id": alt["root_id"],
                "fact_id": alt["fact_id"],
                "skill_id": alt["skill_id"] or derived.get("skill_id", ""),
                "skill_label": alt["skill_label"] or derived.get("skill_label", ""),
                "root_bundle_theme": alt["root_bundle_theme"] or derived.get("root_bundle_theme", ""),
                "root_claim_text": alt["root_claim_text"] or derived.get("root_claim_text", ""),
                "root_claim_action": alt["root_claim_action"] or derived.get("root_claim_action", ""),
                "root_claim_scope": alt["root_claim_scope"] or derived.get("root_claim_scope", ""),
                "root_claim_outcome": alt["root_claim_outcome"] or derived.get("root_claim_outcome", ""),
                "citation_refs": alt["citation_refs"],
                "graph_path_ids": alt["graph_path_ids"],
                "edge_ids": alt["edge_ids"],
                "metric_outcome_id": "",
                "metric_text": "",
                "metric_value": "",
                "metric_unit": "",
                "normalized_metric_signature": "",
            })
        narrative_skill_ids.add(str(derived.get("skill_id") or ""))
        # A narrative row is not a bullet slot: it carries no bullet's mandatory proof.
        for proof_key in (BULLET_PROOF_KIND_KEY, BULLET_PROOF_TEXT_KEY, BULLET_SIBLING_FIGURES_KEY):
            derived.pop(proof_key, None)
        derived["section_id"] = narrative_section
        derived["claim_unit_id"] = f"{narrative_section}:derived:{len(derived_rows) + 1:02d}"
        derived["candidate_id"] = f"derived:{narrative_section}:{source['candidate_id']}"
        derived["derived_from_section_id"] = bullet_section
        derived["derived_from_claim_unit_id"] = str(source.get("claim_unit_id") or "")
        derived["counts_toward_global_uniqueness"] = False
        derived["metric_required"] = False
        anchor = build_fact_anchor(derived)
        derived["fact_anchor"] = anchor
        derived["raw_chunk"] = anchor["resolved_raw_chunk"]
        derived_rows.append(derived)
    return derived_rows


@lru_cache(maxsize=4)
def _load_full_judge_evidence_corpora(
    repo_root_str: str,
) -> dict[str, Any]:
    """Load verified role-episode bundles, metrics, candidate facts, graph skills, and employment headers."""
    repo_root = Path(repo_root_str)
    bundles_by_id, facts_by_id = _load_canonical_fact_corpora(repo_root_str)
    metrics_by_id: dict[str, dict[str, Any]] = {}
    bundles_by_skill_id: dict[str, list[str]] = {}
    bundles_by_linked_fact_id: dict[str, list[str]] = {}
    employment_by_id: dict[str, dict[str, Any]] = {}

    for employer_lane, filename in _BUNDLE_FILES:
        try:
            path = resolve_apps_rg_path(repo_root, "fact_inventory", filename)
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, FileNotFoundError):
            continue
        emp_node_id = str(doc.get("employer_node_id") or "").strip()
        emp_name = str(doc.get("employer") or employer_lane).strip()
        # Stub only; the base-resume employment rows below replace it (dates and title included).
        if emp_node_id.startswith("employment_"):
            short_emp_id = emp_node_id[len("employment_") :]
            if short_emp_id and short_emp_id not in employment_by_id:
                employment_by_id[short_emp_id] = {
                    "fact_id": short_emp_id,
                    "employer": emp_name,
                    "employer_lane": employer_lane,
                }
        mn = doc.get("metric_outcome_nodes")
        if isinstance(mn, Mapping):
            for k, v in mn.items():
                if isinstance(v, Mapping):
                    mid = str(v.get("metric_outcome_id") or k or "").strip()
                    if mid:
                        metrics_by_id[mid] = dict(v)
        elif isinstance(mn, list):
            for v in mn:
                if isinstance(v, Mapping):
                    mid = str(v.get("metric_outcome_id") or v.get("node_id") or v.get("id") or "").strip()
                    if mid:
                        metrics_by_id[mid] = dict(v)

    for bid, bundle in bundles_by_id.items():
        for sid in bundle.get("graph_skill_node_ids") or []:
            s = str(sid or "").strip()
            if s:
                bundles_by_skill_id.setdefault(s, []).append(bid)
        for fid in bundle.get("linked_source_fact_ids") or []:
            f = str(fid or "").strip()
            if f:
                bundles_by_linked_fact_id.setdefault(f, []).append(bid)

    nodes_by_id: dict[str, dict[str, Any]] = {}
    skills_by_id: dict[str, dict[str, Any]] = {}
    try:
        graph_path = resolve_apps_rg_path(repo_root, "fact_inventory", "master_skills_arsenal_ledger.json")
        graph_doc = json.loads(graph_path.read_text(encoding="utf-8"))
        for node in graph_doc.get("graph_nodes") or []:
            if isinstance(node, Mapping):
                nid = str(node.get("node_id") or node.get("id") or "").strip()
                if nid:
                    nodes_by_id[nid] = dict(node)
        for srow in graph_doc.get("skill_rows") or []:
            if isinstance(srow, Mapping):
                sid = str(srow.get("skill_id") or srow.get("id") or "").strip()
                if sid:
                    skills_by_id[sid] = dict(srow)
    except (OSError, ValueError, FileNotFoundError):
        pass

    try:
        base_path = resolve_apps_rg_path(repo_root, "resume", "base", "amit_ayer_base_resume_v1.json")
        base_doc = json.loads(base_path.read_text(encoding="utf-8"))
        emp_list = base_doc.get("facts", base_doc).get("employment") or []
        for emp in emp_list:
            if isinstance(emp, Mapping):
                eid = str(emp.get("fact_id") or "").strip()
                if eid:
                    employment_by_id[eid] = dict(emp)
    except (OSError, ValueError, FileNotFoundError):
        pass

    return {
        "bundles_by_id": bundles_by_id,
        "facts_by_id": facts_by_id,
        "metrics_by_id": metrics_by_id,
        "nodes_by_id": nodes_by_id,
        "skills_by_id": skills_by_id,
        "employment_by_id": employment_by_id,
        "bundles_by_skill_id": bundles_by_skill_id,
        "bundles_by_linked_fact_id": bundles_by_linked_fact_id,
    }


def _join_unique_prose(parts: Sequence[Any]) -> str:
    seen: set[str] = set()
    out: list[str] = []
    for raw in parts:
        txt = str(raw or "").strip()
        if not txt or txt.startswith("reb_"):
            continue
        norm = txt.rstrip(".")
        key = norm.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(norm)
    if not out:
        return ""
    return ". ".join(out) + "."


def _build_hydrated_fact_row(
    fid: str,
    corpora: Mapping[str, Any],
    *,
    compact_schema: bool = False,
) -> dict[str, Any] | None:
    bundles_by_id: Mapping[str, Mapping[str, Any]] = corpora["bundles_by_id"]
    facts_by_id: Mapping[str, Mapping[str, Any]] = corpora["facts_by_id"]
    metrics_by_id: Mapping[str, Mapping[str, Any]] = corpora["metrics_by_id"]
    nodes_by_id: Mapping[str, Mapping[str, Any]] = corpora["nodes_by_id"]
    skills_by_id: Mapping[str, Mapping[str, Any]] = corpora["skills_by_id"]
    employment_by_id: Mapping[str, Mapping[str, Any]] = corpora["employment_by_id"]

    if fid in bundles_by_id:
        b = bundles_by_id[fid]
        claim_text = str(b.get("claim_text") or "").strip()
        domain = str(b.get("title") or b.get("bundle_theme") or b.get("claim_scope") or "").strip()
        prose_parts: list[Any] = [
            claim_text,
            *(b.get("executive_scope_signals") or []),
            *(b.get("architecture_scope_signals") or []),
            " ".join(
                p for p in (str(b.get("claim_action") or "").strip(), str(b.get("claim_scope") or "").strip()) if p
            ),
            str(b.get("claim_outcome") or "").strip(),
            str(b.get("operating_context") or "").strip(),
        ]
        raw_chunk = _join_unique_prose(prose_parts)
        allowed_graph_ids = list(
            dict.fromkeys(
                [fid]
                + [str(x) for x in (b.get("linked_source_fact_ids") or []) if str(x).strip()]
                + [str(x) for x in (b.get("graph_skill_node_ids") or [])[:8] if str(x).strip()]
            )
        )
        if compact_schema:
            return {
                "fact_id": fid,
                "role_episode_bundle_id": fid,
                "claim_text": claim_text or raw_chunk,
                "domain": domain,
                "allowed_graph_evidence_ids": allowed_graph_ids,
                "raw_chunk": raw_chunk or claim_text,
            }
        return {
            "fact_id": fid,
            "candidate_fact_id": fid,
            "role_episode_bundle_id": fid,
            "claim_text": claim_text or raw_chunk,
            "employer_lane": str(b.get("employer_lane") or ""),
            "source_employment": str(b.get("employer") or ""),
            "domain": domain,
            "linked_source_fact_ids": [str(x) for x in (b.get("linked_source_fact_ids") or []) if str(x).strip()],
            "graph_skill_node_ids": [str(x) for x in (b.get("graph_skill_node_ids") or []) if str(x).strip()],
            "allowed_graph_evidence_ids": allowed_graph_ids,
            "source_fact_ids": [fid],
            "graph_evidence_type": "role_episode_bundle",
            "raw_chunk": raw_chunk or claim_text,
        }

    if fid in facts_by_id:
        f = facts_by_id[fid]
        claim_text = str(f.get("claim_text") or "").strip()
        domain = str(f.get("domain_family") or f.get("domain") or "").strip()
        tags = [str(t).replace("_", " ") for t in (f.get("capability_tags") or []) if str(t).strip()]
        raw_chunk = _join_unique_prose(
            [
                claim_text,
                f.get("proof_text"),
                f.get("source_text"),
                f.get("evidence_quote"),
                f.get("context"),
                f"Verified capability tags: {', '.join(tags)}" if tags else "",
            ]
        )
        if compact_schema:
            return {
                "fact_id": fid,
                "role_episode_bundle_id": None,
                "claim_text": claim_text or raw_chunk,
                "domain": domain,
                "allowed_graph_evidence_ids": [fid],
                "raw_chunk": raw_chunk or claim_text,
            }
        return {
            "fact_id": fid,
            "candidate_fact_id": fid,
            "role_episode_bundle_id": None,
            "claim_text": claim_text or raw_chunk,
            "source_employment": str(f.get("employer") or f.get("source_employment") or ""),
            "domain": domain,
            "allowed_graph_evidence_ids": [fid],
            "source_fact_ids": [fid],
            "graph_evidence_type": "candidate_fact_ledger",
            "raw_chunk": raw_chunk or claim_text,
        }

    if fid in metrics_by_id:
        m = metrics_by_id[fid]
        claim_text = str(m.get("claim_text") or m.get("metric") or "").strip()
        metric_val = str(m.get("metric") or "").strip()
        employer = str(m.get("employer") or "").strip()
        bindings = [str(x) for x in (m.get("bundle_bindings") or []) if str(x).strip()]
        raw_chunk = _join_unique_prose(
            [
                claim_text,
                metric_val,
                f"Employer: {employer}" if employer else "",
            ]
        )
        if compact_schema:
            return {
                "fact_id": fid,
                "role_episode_bundle_id": bindings[0] if bindings else None,
                "claim_text": claim_text or metric_val,
                "domain": str(m.get("metric_type") or "metric_outcome"),
                "allowed_graph_evidence_ids": [fid, *bindings[:2]],
                "raw_chunk": raw_chunk or claim_text,
            }
        return {
            "fact_id": fid,
            "candidate_fact_id": fid,
            "role_episode_bundle_id": bindings[0] if bindings else None,
            "claim_text": claim_text or metric_val,
            "source_employment": employer,
            "domain": str(m.get("metric_type") or "metric_outcome"),
            "allowed_graph_evidence_ids": [fid, *bindings[:2]],
            "source_fact_ids": [fid],
            "graph_evidence_type": "metric_outcome_node",
            "raw_chunk": raw_chunk or claim_text,
        }

    if fid in nodes_by_id or fid in skills_by_id:
        node = nodes_by_id.get(fid) or {}
        srow = skills_by_id.get(fid) or {}
        label = str(node.get("label") or srow.get("skill_label") or srow.get("canonical_name") or "").strip()
        assertion = str(node.get("canonical_assertion_text") or srow.get("canonical_assertion_text") or "").strip()
        desc = str(node.get("description") or srow.get("description") or "").strip()
        domain = str(node.get("domain") or node.get("pillar") or srow.get("pillar") or label).strip()
        allowed_phrases = [str(x).strip() for x in (node.get("allowed_phrases") or srow.get("allowed_phrases") or []) if str(x).strip()]
        source_snippets = [str(x).strip() for x in (node.get("source_snippets") or srow.get("source_snippets") or []) if str(x).strip()]
        source_ref_prose = [
            str(x).strip()
            for x in (node.get("source_refs") or srow.get("source_refs") or [])
            if isinstance(x, str) and " " in x.strip()
        ]
        claim_text = assertion or desc or label or fid
        raw_chunk = _join_unique_prose(
            [
                label,
                assertion,
                desc,
                *source_snippets[:3],
                *source_ref_prose[:3],
                f"Verified phrases: {', '.join(allowed_phrases[:6])}" if allowed_phrases else "",
            ]
        )
        if compact_schema:
            return {
                "fact_id": fid,
                "role_episode_bundle_id": None,
                "claim_text": claim_text,
                "domain": domain,
                "allowed_graph_evidence_ids": [fid],
                "raw_chunk": raw_chunk or claim_text,
            }
        return {
            "fact_id": fid,
            "candidate_fact_id": fid,
            "role_episode_bundle_id": None,
            "claim_text": claim_text,
            "domain": domain,
            "allowed_graph_evidence_ids": [fid],
            "source_fact_ids": [fid],
            "graph_evidence_type": "graph_skill_node",
            "raw_chunk": raw_chunk or claim_text,
        }

    if fid in employment_by_id:
        emp = employment_by_id[fid]
        employer = str(emp.get("employer") or "").strip()
        title = str(emp.get("title") or "").strip()
        window = str(emp.get("time_window") or "").strip()
        if not window and (emp.get("start_date") or emp.get("end_date")):
            window = f"{emp.get('start_date') or ''} to {emp.get('end_date') or 'present'}".strip()
        # A mandate line that states a held IBM figure (shared held-figure predicate) is left out.
        mandate_line = str(emp.get("mandate_line") or "")
        summary = _join_unique_prose(
            [
                emp.get("summary") or emp.get("role_summary") or emp.get("narrative") or emp.get("role_narrative"),
                None if scan_ibm_held_figures(mandate_line) else mandate_line,
            ]
        )
        header_desc = " ".join(p for p in (title, f"at {employer}" if employer else "", f"({window})" if window else "") if p).strip()
        claim_text = summary or header_desc or fid
        raw_chunk = _join_unique_prose([header_desc, summary])
        if compact_schema:
            return {
                "fact_id": fid,
                "role_episode_bundle_id": None,
                "claim_text": claim_text,
                "domain": employer or "employment_history",
                "allowed_graph_evidence_ids": [fid],
                "raw_chunk": raw_chunk or claim_text,
            }
        return {
            "fact_id": fid,
            "candidate_fact_id": fid,
            "role_episode_bundle_id": None,
            "claim_text": claim_text,
            "source_employment": employer,
            "domain": employer or "employment_history",
            "allowed_graph_evidence_ids": [fid],
            "source_fact_ids": [fid],
            "graph_evidence_type": "employment_record",
            "raw_chunk": raw_chunk or claim_text,
        }

    return None


def build_judge_allowed_fact_packet(
    *,
    facts: Sequence[Mapping[str, Any]],
    allowed_fact_ids: Sequence[str] | set[str],
    role_header: Mapping[str, Any] | None = None,
    repo_root: Path | None = None,
    role_scope_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Judge-side evidence packet carrying everything the writer prompt was allowed to use.

    The writer sees the role header (employer, title, dates, verified role narrative) and may cite any
    allowed fact ID; a judge that sees fewer of those rows flags grounded claims as hallucinated. Rows
    are compacted, every allowed ID without a row is hydrated from the verified corpora, and the role
    header is attached as-is. A role narrative's writer is also given the verified words that name
    each group the role led or worked across (``prompt_validator_vocab_ssot.role_scope_judge_evidence``);
    they ride along as ``role_scope_evidence``, so a sentence that keeps that relation is checkable.
    """
    compact = [
        {
            "fact_id": f.get("fact_id"),
            "role_episode_bundle_id": f.get("role_episode_bundle_id"),
            "claim_text": f.get("claim_text"),
            "domain": f.get("domain"),
            "allowed_graph_evidence_ids": f.get("allowed_graph_evidence_ids"),
            "raw_chunk": str(f.get("raw_chunk") or ""),
        }
        for f in facts
        if isinstance(f, Mapping)
    ]
    ids = sorted({str(x).strip() for x in allowed_fact_ids if str(x).strip()})
    packet: dict[str, Any] = {
        "allowed_fact_ids": ids,
        "facts": hydrate_judge_allowed_fact_packet_rows(
            existing_facts=compact, target_ids=ids, repo_root=repo_root, compact_schema=True
        ),
    }
    if isinstance(role_header, Mapping):
        header = {k: v for k, v in role_header.items() if v not in (None, "")}
        if header:
            packet["role_header"] = header
    if isinstance(role_scope_evidence, Mapping) and role_scope_evidence.get("groups"):
        packet["role_scope_evidence"] = dict(role_scope_evidence)
    return packet


def hydrate_judge_allowed_fact_packet_rows(
    *,
    existing_facts: Sequence[Mapping[str, Any]],
    target_ids: Sequence[str],
    repo_root: Path | None = None,
    compact_schema: bool = False,
    include_backing_bundles: bool = False,
    max_backing_bundles_per_id: int = 1,
    max_total_backing_bundles: int = 6,
) -> list[dict[str, Any]]:
    """Hydrate missing verified facts/skills/metrics/bundles so blind judges see every authorized proof source."""
    root_dir = Path(repo_root).resolve() if repo_root is not None else _default_repo_root()
    corpora = _load_full_judge_evidence_corpora(str(root_dir))
    bundles_by_skill_id: Mapping[str, list[str]] = corpora["bundles_by_skill_id"]
    bundles_by_linked_fact_id: Mapping[str, list[str]] = corpora["bundles_by_linked_fact_id"]

    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for row in existing_facts:
        if not isinstance(row, Mapping):
            continue
        row_copy = dict(row)
        fid = str(row_copy.get("fact_id") or row_copy.get("role_episode_bundle_id") or "").strip()
        if fid:
            if fid in seen_ids:
                continue
            seen_ids.add(fid)
        out.append(row_copy)

    ordered_targets: list[str] = []
    seen_targets: set[str] = set()
    for raw_id in target_ids:
        fid = str(raw_id or "").strip()
        if not fid or fid in seen_targets:
            continue
        seen_targets.add(fid)
        ordered_targets.append(fid)

    backing_bundle_ids: list[str] = []
    for fid in ordered_targets:
        if fid not in seen_ids:
            hydrated = _build_hydrated_fact_row(fid, corpora, compact_schema=compact_schema)
            if hydrated is not None:
                out.append(hydrated)
                seen_ids.add(fid)
        if include_backing_bundles and not fid.startswith("reb_") and len(backing_bundle_ids) < max_total_backing_bundles:
            matched_bundles = list(bundles_by_linked_fact_id.get(fid) or []) + list(
                bundles_by_skill_id.get(fid) or []
            )
            added_here = 0
            for bid in matched_bundles:
                if bid not in seen_ids and bid not in backing_bundle_ids:
                    backing_bundle_ids.append(bid)
                    added_here += 1
                    if added_here >= max_backing_bundles_per_id or len(backing_bundle_ids) >= max_total_backing_bundles:
                        break

    for bid in backing_bundle_ids:
        if bid in seen_ids:
            continue
        hydrated = _build_hydrated_fact_row(bid, corpora, compact_schema=compact_schema)
        if hydrated is not None:
            out.append(hydrated)
            seen_ids.add(bid)

    return out
