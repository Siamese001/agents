"""Unhinted Prompt Validator, Stratified 16/32 Partitioner, and 6-Card Repeat Anchor Injector for Judge Calibration Studio."""
from __future__ import annotations

import hashlib
import hmac
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_eval.graders.judge._core_governance_bridge import get_judge_v3_rigor_engine
from apps_eval.graders.judge.blind_pool_deduplicator import (
    deduplicate_blind_candidates,
    split_prompt_core_and_lineage,
)
from apps_eval.graders.judge.external_rubric_store import load_and_verify_external_rubric_v2
from apps_eval.graders.judge.frontier_rubric_contract import (
    extract_sanitized_evidence_excerpts,
    shuffle_pool_items_seeded,
)

DEFECT_HINT_PROMPT_RE = re.compile(
    r"(?:\bintroduces?\s+unverified\b|\bfabricat(?:e|es|ed|ing)\b|\bmisattribut(?:e|es|ed|ing)\b|"
    r"\bswaps?\s+and\s+blends?\b|\bspeculat(?:e|es|ing)\s+about\b|\bleaking\s+raw\s+markdown\b|"
    r"\bviolat(?:e|es|ing)\s+(?:factual|metric|peer|clarity)\b|\binflat(?:e|es|ing)\b|"
    r"\binverts?\s+the\s+executive\b|\bdoes\s+this\b[^?]*\bfail\b|\beven\s+though\b|"
    r"\bdespite\s+(?:a\s+light|accurate|opening|omitting)\b|\bsalary\s+demands?\b|"
    r"\bdumping\s+every\s+career\s+metric\b|\bdemanding\s+a\s+45-minute\b)",
    flags=re.IGNORECASE,
)


def _hmac_hex(seed: str, label: str) -> str:
    return hmac.new(seed.encode("utf-8"), label.encode("utf-8"), hashlib.sha256).hexdigest()


def validate_unhinted_blind_prompts(records: Sequence[Any], *, engine: str = "") -> list[str]:
    """Fail-closed check rejecting prompts that telegraph planted defects or pass/fail labels."""
    errors: list[str] = []
    prefix = f"{engine}: " if engine else ""
    for rec in records:
        cid = str(getattr(rec, "item_id", None) or (rec.get("case_id") if isinstance(rec, Mapping) else ""))
        prompt = str(
            getattr(rec, "target_context", None)
            or (rec.get("prompt_text") or rec.get("target_context") if isinstance(rec, Mapping) else "")
        )
        m = DEFECT_HINT_PROMPT_RE.search(prompt)
        if m:
            errors.append(
                f"{prefix}item {cid} prompt leaks defect/verdict hint {m.group(0)!r}: {prompt!r}"
            )
    return errors


def assign_stratified_16_32_partitions(records: Sequence[Any]) -> dict[str, str]:
    """Assign 1 pass + 1 fail per surface to 'dev' (16 total across 8 surfaces) and remaining 32 to 'final_holdout'."""
    by_surface: dict[tuple[str, str], list[Any]] = {}
    for rec in records:
        key = (str(rec.engine), str(rec.judge_family))
        by_surface.setdefault(key, []).append(rec)

    partitions: dict[str, str] = {}
    for _surf, group in sorted(by_surface.items()):
        picked_pass = False
        picked_fail = False
        for rec in group:
            if bool(rec.expected_pass) and not picked_pass:
                partitions[str(rec.item_id)] = "dev"
                picked_pass = True
            elif (not bool(rec.expected_pass)) and not picked_fail:
                partitions[str(rec.item_id)] = "dev"
                picked_fail = True
            else:
                partitions[str(rec.item_id)] = "final_holdout"
    return partitions


def inject_blinded_repeat_anchors(
    pool_items: Sequence[Mapping[str, Any]],
    records_by_id: Mapping[str, Any],
    *,
    seed: int = 20260417,
    repeats_per_engine: int = 3,
) -> list[dict[str, Any]]:
    """Weave seeded blinded repeat-anchor cards into distant batches (>= 20 slots apart) from final_holdout."""
    base_items = [dict(it) for it in pool_items]
    seed_str = str(seed)
    anchors_to_insert: list[tuple[int, dict[str, Any]]] = []

    for engine, prefix in (("resume_engine", "rg_cal_r"), ("outreach_engine", "lic_cal_r")):
        holdout_indices = [
            (idx, it)
            for idx, it in enumerate(base_items)
            if str(it.get("partition")) == "final_holdout"
            and str(it.get("judge_surface", "")).startswith(f"{engine}:")
        ]
        by_tier: dict[str, list[tuple[int, dict[str, Any]]]] = {
            "clean_pass": [],
            "borderline": [],
            "subtle_defect": [],
        }
        for idx, it in holdout_indices:
            rec = records_by_id.get(str(it["case_id"]))
            tier = str(getattr(rec, "expected_tier", "clean_pass"))
            if tier in by_tier:
                by_tier[tier].append((idx, it))

        chosen_pairs: list[tuple[int, dict[str, Any]]] = []
        for tier in ("clean_pass", "borderline", "subtle_defect"):
            if len(chosen_pairs) >= repeats_per_engine:
                break
            bucket = by_tier.get(tier) or []
            if bucket:
                picked = sorted(bucket, key=lambda p: _hmac_hex(seed_str, f"rep::{p[1]['case_id']}"))[0]
                chosen_pairs.append(picked)

        for r_num, (orig_idx, orig_item) in enumerate(chosen_pairs, start=1):
            clone = dict(orig_item)
            clone["case_id"] = f"{prefix}{r_num:02d}"
            clone["canonical_case_id"] = str(orig_item["case_id"])
            clone["is_repeat_anchor"] = True
            target_pos = (orig_idx + 24) % max(1, len(base_items))
            anchors_to_insert.append((target_pos, clone))

    merged = list(base_items)
    for pos, clone in sorted(anchors_to_insert, key=lambda x: x[0], reverse=True):
        merged.insert(pos, clone)
    return merged


def build_combined_54_studio_pools(
    rg_records: Sequence[Any],
    lic_records: Sequence[Any],
    *,
    presentation_seed: int = 20260417,
    repo_root: Path | str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the 54-card (`16` dev + `32` holdout + `6` repeats) Studio pool and 16-card `dev` pool under `external_judge_rubric_v2`."""
    root = Path(repo_root).resolve() if repo_root is not None else Path(__file__).resolve().parents[3]
    rubric_payload = load_and_verify_external_rubric_v2(
        root / "config" / "governance" / "external_judge_rubric_v2.json"
    )
    rubric_sha = str(rubric_payload["rubric_sha256"])
    all_records = [*rg_records, *lic_records]
    hint_errs = validate_unhinted_blind_prompts(all_records)
    if hint_errs:
        raise ValueError("; ".join(hint_errs))

    part_map = assign_stratified_16_32_partitions(all_records)
    rec_by_id = {str(r.item_id): r for r in all_records}
    canonical_items: list[dict[str, Any]] = []
    for r in all_records:
        prompt_text, core_body, lineage_footer = split_prompt_core_and_lineage(
            r.candidate_text, explicit_prompt=r.target_context
        )
        excerpts, ev_sha = extract_sanitized_evidence_excerpts(r.source_evidence_excerpts())
        lineage_text = lineage_footer or (
            f"### Evidence & Graph Lineage\n"
            f"- Engine: `{r.engine}` | Surface: `{r.judge_family}` | Channel: `{r.channel}` | Recipient: `{r.recipient_class}`\n"
            f"- Evidence Context Digest: `{ev_sha[:16]}` ({len(excerpts)} governed facts)"
        )
        canonical_items.append(
            {
                "case_id": r.item_id,
                "judge_surface": f"{r.engine}:{r.judge_family}",
                "partition": part_map[str(r.item_id)],
                "topic_family": r.topic_family or f"{r.engine}_{r.item_id}",
                "prompt_text": prompt_text,
                "target_job_card": r.target_job_card(),
                "core_answer_text": core_body,
                "lineage_footer_text": lineage_text,
                "source_evidence_excerpts": excerpts,
                "evidence_context_sha256": ev_sha,
                "artifact_sha256": r.item_digest(),
                "blinded_text": core_body,
            }
        )

    deduped, dedup_stats = deduplicate_blind_candidates(
        canonical_items, max_prompt_jaccard=0.40, max_body_jaccard=0.35
    )
    if len(deduped) != len(all_records):
        raise ValueError(f"Combined 48-item deduplicator kept {len(deduped)}/{len(all_records)}: {dedup_stats}")

    shuffled_48 = shuffle_pool_items_seeded(deduped, seed=presentation_seed)
    with_repeats_54 = inject_blinded_repeat_anchors(
        shuffled_48, rec_by_id, seed=presentation_seed, repeats_per_engine=3
    )
    dev_16 = [dict(it) for it in shuffled_48 if it.get("partition") == "dev"]

    base_meta = {
        "schema_version": "ide-judge-blind-sample-pool:2.0.0",
        "external_rubric_id": "external_judge_rubric_v2",
        "external_rubric_sha256": rubric_sha,
        "judge_surface": "combined_resume_and_outreach",
        "presentation_seed": presentation_seed,
        "deduplication_stats": dedup_stats,
    }
    combined_doc = {
        **base_meta,
        "partition": "mixed_dev_and_final_holdout",
        "canonical_count": len(shuffled_48),
        "dev_count": len(dev_16),
        "final_holdout_count": sum(1 for it in shuffled_48 if it.get("partition") == "final_holdout"),
        "repeat_anchor_count": len(with_repeats_54) - len(shuffled_48),
        "sample_count": len(with_repeats_54),
        "items": with_repeats_54,
    }
    dev_doc = {
        **base_meta,
        "partition": "dev",
        "sample_count": len(dev_16),
        "items": dev_16,
    }
    return combined_doc, dev_doc


def stratify_54_pool_to_standardized_30(combined_54_doc: Mapping[str, Any]) -> dict[str, Any]:
    """Stratify a 54-card pool into an INV-CENTRALIZED-COHORT-PARITY 30-card (3x10) Studio cohort."""
    all_items = [dict(it) for it in (combined_54_doc.get("items") or []) if isinstance(it, Mapping)]
    repeats = [it for it in all_items if it.get("is_repeat_anchor")]
    canonical_items = [it for it in all_items if not it.get("is_repeat_anchor")]
    rep_canon_ids = [str(it["canonical_case_id"]) for it in repeats if it.get("canonical_case_id")]

    target_canon = max(1, 30 - len(repeats))
    strat_doc, _archived = get_judge_v3_rigor_engine().stratify_judge_pool_to_target(
        {"items": canonical_items},
        target_cases=target_canon,
        preserved_case_ids=rep_canon_ids,
    )
    strat_canon = [dict(it) for it in strat_doc["items"]]
    canon_by_id = {str(it["case_id"]): it for it in strat_canon}
    rep_canon_set = set(rep_canon_ids)
    repeat_sources = [canon_by_id[cid] for cid in rep_canon_ids if cid in canon_by_id]
    active_repeats = [it for it in repeats if str(it.get("canonical_case_id")) in canon_by_id]
    other_canon = [it for it in strat_canon if str(it["case_id"]) not in rep_canon_set]

    # Place the 6 repeat-source cards at [0, 2, 4, 6, 8, 9] and their 6 repeat clones at
    # [20, 22, 24, 26, 28, 29] so every pair spans >= 20 slots across Batches 1 and 3.
    items_30: list[dict[str, Any]]
    if len(repeat_sources) == 6 and len(active_repeats) == 6 and len(other_canon) == 18:
        items_30 = [
            repeat_sources[0],
            other_canon[0],
            repeat_sources[1],
            other_canon[1],
            repeat_sources[2],
            other_canon[2],
            repeat_sources[3],
            other_canon[3],
            repeat_sources[4],
            repeat_sources[5],
            *other_canon[4:14],
            active_repeats[0],
            other_canon[14],
            active_repeats[1],
            other_canon[15],
            active_repeats[2],
            other_canon[16],
            active_repeats[3],
            other_canon[17],
            active_repeats[4],
            active_repeats[5],
        ]
    else:
        items_30 = [*repeat_sources, *other_canon, *active_repeats][:30]

    out_doc = dict(combined_54_doc)
    out_doc.update(
        {
            "partition": "mixed_dev_and_final_holdout",
            "canonical_count": len(strat_canon),
            "dev_count": sum(1 for it in strat_canon if it.get("partition") == "dev"),
            "final_holdout_count": sum(1 for it in strat_canon if it.get("partition") == "final_holdout"),
            "repeat_anchor_count": len(active_repeats),
            "sample_count": len(items_30),
            "canonical_target_cases": 30,
            "stratified_from_count": len(all_items),
            "items": items_30,
        }
    )
    return out_doc


def build_standardized_30_studio_pool(
    rg_records: Sequence[Any],
    lic_records: Sequence[Any],
    *,
    presentation_seed: int = 20260417,
    repo_root: Path | str | None = None,
) -> dict[str, Any]:
    """Build the standardized 30-card (`24` canonical + `6` repeats = 3x10) Studio cohort."""
    combined_54, _dev_16 = build_combined_54_studio_pools(
        rg_records,
        lic_records,
        presentation_seed=presentation_seed,
        repo_root=repo_root,
    )
    return stratify_54_pool_to_standardized_30(combined_54)


def build_engine_30_studio_pool(
    records: Sequence[Any],
    *,
    engine: str,
    presentation_seed: int = 20260417,
    repo_root: Path | str | None = None,
    pin_batch1_case_id: str | None = None,
) -> dict[str, Any]:
    """Build a dedicated 30-card (`24` unique + `6` repeat anchors = 3x10) Studio pool for a single engine."""
    if engine not in ("resume_engine", "outreach_engine"):
        raise ValueError(f"Unsupported engine {engine!r}; expected 'resume_engine' or 'outreach_engine'.")
    root = Path(repo_root).resolve() if repo_root is not None else Path(__file__).resolve().parents[3]
    rubric_payload = load_and_verify_external_rubric_v2(
        root / "config" / "governance" / "external_judge_rubric_v2.json"
    )
    rubric_sha = str(rubric_payload["rubric_sha256"])
    hint_errs = validate_unhinted_blind_prompts(records, engine=engine)
    if hint_errs:
        raise ValueError("; ".join(hint_errs))

    part_map = assign_stratified_16_32_partitions(records)
    rec_by_id = {str(r.item_id): r for r in records}
    canonical_items: list[dict[str, Any]] = []
    for r in records:
        if str(r.engine) != engine:
            raise ValueError(f"Cross-engine contamination in {engine} pool: item {r.item_id} has engine {r.engine!r}")
        prompt_text, core_body, lineage_footer = split_prompt_core_and_lineage(
            r.candidate_text, explicit_prompt=r.target_context
        )
        excerpts, ev_sha = extract_sanitized_evidence_excerpts(r.source_evidence_excerpts())
        lineage_text = lineage_footer or (
            f"### Evidence & Graph Lineage\n"
            f"- Engine: `{r.engine}` | Surface: `{r.judge_family}` | Channel: `{r.channel}` | Recipient: `{r.recipient_class}`\n"
            f"- Evidence Context Digest: `{ev_sha[:16]}` ({len(excerpts)} governed facts)"
        )
        canonical_items.append(
            {
                "case_id": str(r.item_id),
                "judge_surface": f"{r.engine}:{r.judge_family}",
                "partition": part_map[str(r.item_id)],
                "topic_family": r.topic_family or f"{r.engine}_{r.item_id}",
                "prompt_text": prompt_text,
                "target_job_card": r.target_job_card(),
                "core_answer_text": core_body,
                "lineage_footer_text": lineage_text,
                "source_evidence_excerpts": excerpts,
                "evidence_context_sha256": ev_sha,
                "artifact_sha256": r.item_digest(),
                "blinded_text": core_body,
            }
        )

    deduped, dedup_stats = deduplicate_blind_candidates(
        canonical_items, max_prompt_jaccard=0.40, max_body_jaccard=0.35
    )
    if len(deduped) != len(records):
        raise ValueError(f"{engine} 24-item deduplicator kept {len(deduped)}/{len(records)}: {dedup_stats}")

    shuffled_24 = shuffle_pool_items_seeded(deduped, seed=presentation_seed)
    seed_str = str(presentation_seed)
    prefix = "rg_cal_r" if engine == "resume_engine" else "lic_cal_r"

    holdouts = [it for it in shuffled_24 if str(it.get("partition")) == "final_holdout"]
    by_tier: dict[str, list[dict[str, Any]]] = {"clean_pass": [], "borderline": [], "subtle_defect": []}
    for it in holdouts:
        tier = str(getattr(rec_by_id.get(str(it["case_id"])), "expected_tier", "clean_pass"))
        if tier in by_tier:
            by_tier[tier].append(it)

    repeat_sources: list[dict[str, Any]] = []
    for tier in ("clean_pass", "borderline", "subtle_defect"):
        ranked = sorted(by_tier[tier], key=lambda item: _hmac_hex(seed_str, f"split_rep::{engine}::{item['case_id']}"))
        repeat_sources.extend(ranked[:2])
    if len(repeat_sources) < 6:
        used_ids = {str(x["case_id"]) for x in repeat_sources}
        extras = [it for it in holdouts if str(it["case_id"]) not in used_ids]
        repeat_sources.extend(extras[: 6 - len(repeat_sources)])
    repeat_sources = repeat_sources[:6]

    rep_ids = {str(it["case_id"]) for it in repeat_sources}
    other_canon = [it for it in shuffled_24 if str(it["case_id"]) not in rep_ids]
    if pin_batch1_case_id:
        if any(str(it["case_id"]) == pin_batch1_case_id for it in repeat_sources):
            repeat_sources.sort(key=lambda it: 0 if str(it["case_id"]) == pin_batch1_case_id else 1)
        elif any(str(it["case_id"]) == pin_batch1_case_id for it in other_canon):
            other_canon.sort(key=lambda it: 0 if str(it["case_id"]) == pin_batch1_case_id else 1)

    active_repeats: list[dict[str, Any]] = []
    for r_num, src in enumerate(repeat_sources, start=1):
        clone = dict(src)
        clone["case_id"] = f"{prefix}{r_num:02d}"
        clone["canonical_case_id"] = str(src["case_id"])
        clone["is_repeat_anchor"] = True
        active_repeats.append(clone)

    if len(repeat_sources) == 6 and len(active_repeats) == 6 and len(other_canon) == 18:
        items_30 = [
            repeat_sources[0],
            other_canon[0],
            repeat_sources[1],
            other_canon[1],
            repeat_sources[2],
            other_canon[2],
            repeat_sources[3],
            other_canon[3],
            repeat_sources[4],
            repeat_sources[5],
            *other_canon[4:14],
            active_repeats[0],
            other_canon[14],
            active_repeats[1],
            other_canon[15],
            active_repeats[2],
            other_canon[16],
            active_repeats[3],
            other_canon[17],
            active_repeats[4],
            active_repeats[5],
        ]
        if pin_batch1_case_id and str(items_30[0]["case_id"]) != pin_batch1_case_id and str(items_30[1]["case_id"]) == pin_batch1_case_id:
            items_30[0], items_30[1] = items_30[1], items_30[0]
    else:
        items_30 = [*repeat_sources, *other_canon, *active_repeats][:30]

    surface_rubric_id = "outreach_human_rubric_v3" if engine == "outreach_engine" else "external_judge_rubric_v2"
    return {
        "schema_version": "ide-judge-blind-sample-pool:2.0.0",
        "external_rubric_id": "external_judge_rubric_v2",
        "external_rubric_sha256": rubric_sha,
        "surface_rubric_id": surface_rubric_id,
        "judge_surface": engine,
        "presentation_seed": presentation_seed,
        "deduplication_stats": dedup_stats,
        "partition": "mixed_dev_and_final_holdout",
        "canonical_count": len(shuffled_24),
        "dev_count": sum(1 for it in shuffled_24 if it.get("partition") == "dev"),
        "final_holdout_count": sum(1 for it in shuffled_24 if it.get("partition") == "final_holdout"),
        "repeat_anchor_count": len(active_repeats),
        "sample_count": len(items_30),
        "canonical_target_cases": 30,
        "items": items_30,
    }


def build_split_30_studio_pools(
    rg_records: Sequence[Any],
    lic_records: Sequence[Any],
    *,
    presentation_seed: int = 20260417,
    repo_root: Path | str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build independent 30-card (`3x10`) Studio calibration pools for Resume Engine and Outreach Engine."""
    resume_30 = build_engine_30_studio_pool(
        rg_records,
        engine="resume_engine",
        presentation_seed=presentation_seed,
        repo_root=repo_root,
        pin_batch1_case_id="rg_gold_007",
    )
    outreach_30 = build_engine_30_studio_pool(
        lic_records,
        engine="outreach_engine",
        presentation_seed=presentation_seed,
        repo_root=repo_root,
    )
    return resume_30, outreach_30
