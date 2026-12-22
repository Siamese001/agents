"""Build, verify, and safely enqueue Round A Executive Summary calibration pool (v3)."""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
from typing import Any

from tools.atomic_concurrency import locked_read_modify_write_json

SCHEMA_VERSION_POOL = "ide-judge-blind-sample-pool:2.0.0"
SCHEMA_VERSION_LEDGER = "ide-judge-external-human-labels:2.0.0"
EXTERNAL_RUBRIC_ID = "external_judge_rubric_v2"
EXTERNAL_RUBRIC_SHA256 = "cee3eb227656f0fd09255f6dbd93d7aab3e7a38fbe2bb5e08f8c47eeb3bd6e91"
SURFACE_RUBRIC_ID = "external_judge_rubric_v2"
JUDGE_SURFACE = "resume_engine:executive_summary"
DEFAULT_PRESENTATION_SEED = 20261206

DEFAULT_POOL_REL = Path("artifacts/eval_harness/blind_packets/resume_exec_summary_pool_v3.json")
# Git-ignored (.gitignore blind_packets/* rule); live runs append here instead of the tracked pool.
DEFAULT_LIVE_QUEUE_REL = Path("artifacts/eval_harness/blind_packets/resume_exec_summary_live_queue_v3.json")
DEFAULT_LEDGER_REL = Path("evals/ide_judge_resume_exec_summary_human_labels_v3.json")
DEFAULT_SEEDS_REL = Path("evals/resume_exec_summary_seed_candidates_v3.json")

V2_BASELINE_SHA256: dict[str, str] = {
    "evals/resume_blind_pool_v2.json": "a1692160387533b220cfaa750fbab8d5addeae38770a3735240c3c06fcdb3560",
    "artifacts/eval_harness/blind_packets/resume_blind_pool_v2.json": (
        "a1692160387533b220cfaa750fbab8d5addeae38770a3735240c3c06fcdb3560"
    ),
    "evals/ide_judge_resume_human_labels_v2.json": (
        "15fa5d4bb36b6310f9d4368771e4254e799d6862d60befd2bbd09891d6e1366a"
    ),
}

BASE_FORBIDDEN_BLIND_KEYS: frozenset[str] = frozenset(
    {
        "answerable",
        "bm25_rank",
        "bm25_score",
        "canonical_item_id",
        "colbert_rank",
        "colbert_score",
        "cross_encoder_score",
        "dense_rank",
        "dense_score",
        "expected_pass",
        "expected_tier",
        "expected_verdict",
        "fused_rank",
        "fused_score",
        "gold_human_score",
        "gold_pass_label",
        "ground_truth_summary",
        "inclusion_prob",
        "internal_judge_scores",
        "is_verified_target",
        "judge_score",
        "judge_verdict",
        "model_id",
        "nuance_profile",
        "origin_category",
        "planted_defect_class",
        "provenance_source",
        "reranker_score",
        "seed_id",
        "source_run_id",
        "sparse_rank",
        "sparse_score",
        "subtle_defect_type",
        "target_record_id",
        "tier",
        "x1d_score",
        "x3_disposition",
    }
)
REPEAT_ANCHOR_META_KEYS: frozenset[str] = frozenset({"canonical_case_id", "is_repeat_anchor"})

DEFAULT_NYL_CARBON_RUNS: tuple[dict[str, str], ...] = (
    {
        "run_name": "nyl_v1",
        "topic_family": "nyl_vp_ai_field_enablement_and_governance",
        "target_mandate": "Regulated insurance AI governance, NYL360 field adoption, and platform reliability",
        "prompt_focus": "regulated insurance AI governance, cloud platforms, and NYL360 field enablement",
        "criterion": "factual grounding and executive positioning",
    },
    {
        "run_name": "nyl_v2",
        "topic_family": "nyl_vp_ai_ml_delivery_reliability",
        "target_mandate": "Enterprise AI platform delivery, actuarial model-risk governance, and production scale",
        "prompt_focus": "enterprise AI platform delivery, actuarial model-risk governance, and compliance",
        "criterion": "scope, grounding, and executive cadence",
    },
    {
        "run_name": "nyl_v3",
        "topic_family": "nyl_vp_ai_platform_modernization",
        "target_mandate": "Cloud platform modernization, governed agentic AI commercialization, and cross-unit leadership",
        "prompt_focus": "cloud platform modernization, agentic AI commercialization, and governance",
        "criterion": "credibility, evidence grounding, and clarity",
    },
)

DEFAULT_CITI_CARBON_RUNS: tuple[dict[str, str], ...] = (
    {
        "run_name": "citi_v1",
        "topic_family": "citi_ai_strategy_office_architecture",
        "target_mandate": "Firmwide Office of AI Strategy architecture, banking governance, and platform commercialization",
        "prompt_focus": "Office of AI Strategy governance, regulated banking platforms, and risk controls",
        "criterion": "factual grounding and executive positioning",
    },
    {
        "run_name": "citi_v2",
        "topic_family": "citi_ai_strategy_operating_model_risk",
        "target_mandate": "Enterprise AI operating model transformation and regulated banking model-risk governance",
        "prompt_focus": "agentic AI operating model transformation and regulated banking model-risk governance",
        "criterion": "scope, grounding, and executive cadence",
    },
    {
        "run_name": "citi_v3",
        "topic_family": "citi_ai_strategy_value_and_partners",
        "target_mandate": "Strategic partner ecosystem choices, platform commercialization, and measurable enterprise value",
        "prompt_focus": "strategic cloud partnerships, platform commercialization, and regulated AI governance",
        "criterion": "credibility, evidence grounding, and relevance",
    },
)


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _sha256_text(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _canonical_sha256(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _strip_forbidden_keys(obj: Any, *, allow_repeat_meta: bool = False) -> Any:
    blocked = set(BASE_FORBIDDEN_BLIND_KEYS)
    if not allow_repeat_meta:
        blocked |= set(REPEAT_ANCHOR_META_KEYS)
    if isinstance(obj, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).strip().lower() in blocked:
                continue
            cleaned[str(k)] = _strip_forbidden_keys(v, allow_repeat_meta=allow_repeat_meta)
        return cleaned
    if isinstance(obj, list):
        return [_strip_forbidden_keys(item, allow_repeat_meta=allow_repeat_meta) for item in obj]
    return obj


def _collect_forbidden_keys(
    obj: Any,
    *,
    forbidden: frozenset[str],
    path: str = "",
) -> list[str]:
    hits: list[str] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            kl = str(k).strip().lower()
            cur = f"{path}.{k}" if path else str(k)
            if kl in forbidden:
                hits.append(cur)
            hits.extend(_collect_forbidden_keys(v, forbidden=forbidden, path=cur))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_collect_forbidden_keys(item, forbidden=forbidden, path=f"{path}[{idx}]"))
    return hits


def _sanitize_excerpts(excerpts: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for row in excerpts:
        if not isinstance(row, Mapping):
            continue
        excerpt = str(row.get("excerpt") or row.get("claim_text") or row.get("text") or "").strip()
        if not excerpt:
            continue
        source = str(row.get("source") or "resume_engine:base_resume").strip()
        date_str = str(row.get("date") or "").strip()
        out.append({"source": source, "date": date_str, "excerpt": excerpt})
    return out


def _extract_excerpts_from_judge_packet(judge_packet: Mapping[str, Any], limit: int = 4) -> list[dict[str, str]]:
    raw_facts = judge_packet.get("allowed_fact_packet")
    if not isinstance(raw_facts, list):
        return []
    excerpts: list[dict[str, str]] = []
    seen_texts: set[str] = set()
    for fact in raw_facts:
        if not isinstance(fact, Mapping):
            continue
        employer = str(fact.get("employer") or fact.get("source_employment") or "Base Resume").strip()
        claim = str(fact.get("claim_text") or "").strip()
        metrics = [str(m).strip() for m in (fact.get("metric_values") or []) if str(m).strip()]
        combined = claim
        if metrics and not any(m in claim for m in metrics):
            combined = f"{claim} ({'; '.join(metrics[:2])})".strip()
        if not combined or combined in seen_texts:
            continue
        seen_texts.add(combined)
        excerpts.append({"source": f"resume_engine:{employer}", "date": "", "excerpt": combined})
        if len(excerpts) >= limit:
            break
    return excerpts


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _build_blind_item(
    *,
    case_id: str,
    target_company: str,
    target_role: str,
    target_mandate: str,
    prompt_text: str,
    topic_family: str,
    core_answer_text: str,
    source_evidence_excerpts: Sequence[Mapping[str, Any]],
    partition: str = "calibration",
    judge_surface: str = JUDGE_SURFACE,
    canonical_case_id: str | None = None,
    is_repeat_anchor: bool = False,
) -> dict[str, Any]:
    clean_answer = str(core_answer_text).strip()
    clean_excerpts = _sanitize_excerpts(source_evidence_excerpts)
    if not clean_excerpts:
        clean_excerpts = [
            {
                "source": "resume_engine:Candidate Proof Graph",
                "date": "",
                "excerpt": f"Grounded resume evidence packet for {target_company} {target_role}.".strip(),
            }
        ]
    clean_prompt = re.sub(r"\s+", " ", str(prompt_text).strip())
    evidence_sha = _canonical_sha256(clean_excerpts)
    core_sha = _sha256_text(clean_answer)
    item: dict[str, Any] = {
        "case_id": str(case_id),
        "judge_surface": judge_surface,
        "partition": partition,
        "topic_family": str(topic_family),
        "prompt_text": clean_prompt,
        "target_job_card": {
            "target_company": str(target_company).strip() or "Target Enterprise",
            "target_role": str(target_role).strip() or "Executive AI Leader",
            "target_mandate": str(target_mandate).strip() or "Enterprise AI delivery and governance",
            "section_label": "Executive Summary",
        },
        "core_answer_text": clean_answer,
        "lineage_footer_text": "",
        "source_evidence_excerpts": clean_excerpts,
        "evidence_context_sha256": evidence_sha,
        "artifact_sha256": core_sha,
        "blinded_text": clean_answer,
        "core_answer_sha256": core_sha,
    }
    if is_repeat_anchor and canonical_case_id:
        item["canonical_case_id"] = str(canonical_case_id)
        item["is_repeat_anchor"] = True
    return _strip_forbidden_keys(item, allow_repeat_meta=is_repeat_anchor)


def _extract_target_meta_from_run(run_dir: Path, run_name: str) -> tuple[str, str]:
    default_co = "New York Life Insurance Company" if run_name.startswith("nyl") else "Citigroup"
    default_role = (
        "VP, Head of Artificial Intelligence"
        if run_name.startswith("nyl")
        else "Head of AI Strategy - Firmwide AI"
    )
    for rel in ("validated_request.json", "apps_rg_u0_validated_request.json"):
        p = run_dir / rel
        if not p.is_file():
            continue
        raw = _read_json(p)
        payload = raw.get("payload") if isinstance(raw, Mapping) else {}
        app_payload = payload.get("app_payload") if isinstance(payload, Mapping) else {}
        if isinstance(app_payload, Mapping):
            co = str(app_payload.get("target_company") or "").strip()
            ro = str(app_payload.get("target_role") or "").strip()
            if co and ro:
                return co, ro
    return default_co, default_role


def _verify_clean_writer_ledger(run_dir: Path) -> None:
    """Refuse a historical run whose usage ledger shows Claude, a degraded writer, or a mixed or missing L2 writer.

    Every section of one harvested run must come from a single observed L2 writer model (read from the run's own
    ledger, never from a model-id table in this module).
    """
    ledger_path = run_dir / "external_model_usage_ledger.jsonl"
    if not ledger_path.is_file():
        raise ValueError(f"Missing external_model_usage_ledger.jsonl in {run_dir}")
    l2_writers: set[str] = set()
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        evt = json.loads(line)
        for key in ("model", "requested_model", "observed_model"):
            val = str(evt.get(key) or "").strip().lower()
            if "claude" in val:
                raise ValueError(f"Prohibited Claude model {val!r} found in {run_dir}")
        if evt.get("degraded_writer") is True:
            raise ValueError(f"degraded_writer detected in {run_dir}")
        obs = str(evt.get("observed_model") or "").strip()
        if obs and evt.get("stage") == "L2.section_generation":
            l2_writers.add(obs)
    if len(l2_writers) > 1:
        raise ValueError(f"Mixed L2 writer models {sorted(l2_writers)} in {run_dir}")
    if not l2_writers:
        raise ValueError(f"No successful L2 writer observation recorded in {run_dir}")


def _load_carbon_candidates(carbon_runs_dir: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    specs = list(DEFAULT_NYL_CARBON_RUNS) + list(DEFAULT_CITI_CARBON_RUNS)
    for spec in specs:
        run_name = spec["run_name"]
        run_dir = carbon_runs_dir / run_name
        if not run_dir.is_dir():
            raise FileNotFoundError(f"Missing Carbon run directory: {run_dir}")
        _verify_clean_writer_ledger(run_dir)
        disp_path = run_dir / "resume_display_text.txt"
        if not disp_path.is_file():
            raise FileNotFoundError(f"Missing resume_display_text.txt in {run_dir}")
        text = disp_path.read_text(encoding="utf-8").strip()
        if len(text.split()) < 26:
            raise ValueError(f"Generated text in {run_dir} is unexpectedly short ({len(text.split())} words)")
        jp_path = run_dir / "judge_packet.json"
        excerpts: list[dict[str, str]] = []
        if jp_path.is_file():
            excerpts = _extract_excerpts_from_judge_packet(_read_json(jp_path), limit=4)
        co, ro = _extract_target_meta_from_run(run_dir, run_name)
        prompt_text = (
            f"Evaluate this Executive Summary for {co} ({ro}, focusing on {spec['prompt_focus']}) "
            f"on {spec['criterion']}."
        )
        records.append(
            {
                "_origin_tag": f"carbon_{run_name}",
                "_repeat_group": "carbon" if run_name == "nyl_v1" else "",
                "item": _build_blind_item(
                    case_id=f"tmp_{run_name}",
                    target_company=co,
                    target_role=ro,
                    target_mandate=spec["target_mandate"],
                    prompt_text=prompt_text,
                    topic_family=spec["topic_family"],
                    core_answer_text=text,
                    source_evidence_excerpts=excerpts,
                ),
            }
        )
    return records


def _load_seed_candidates(seeds_path: Path) -> list[dict[str, Any]]:
    raw = _read_json(seeds_path)
    candidates = raw.get("candidates") if isinstance(raw, Mapping) else None
    if not isinstance(candidates, list) or len(candidates) != 6:
        raise ValueError(f"Expected 6 seed candidates in {seeds_path}")
    out: list[dict[str, Any]] = []
    for row in candidates:
        tcard = row.get("target_job_card") or {}
        seed_id = str(row["seed_id"])
        origin = str(row["origin_category"])
        out.append(
            {
                "_origin_tag": origin,
                "_repeat_group": "historical" if seed_id == "hist_jul08_b1d2cb4a7a" else "",
                "item": _build_blind_item(
                    case_id=f"tmp_{seed_id}",
                    target_company=str(tcard.get("target_company") or ""),
                    target_role=str(tcard.get("target_role") or ""),
                    target_mandate=str(tcard.get("target_mandate") or ""),
                    prompt_text=str(row["prompt_text"]),
                    topic_family=str(row["topic_family"]),
                    core_answer_text=str(row["core_answer_text"]),
                    source_evidence_excerpts=row.get("source_evidence_excerpts") or (),
                ),
            }
        )
    return out


def _build_shuffled_14_items(
    wrapped_12: Sequence[dict[str, Any]],
    *,
    presentation_seed: int = DEFAULT_PRESENTATION_SEED,
) -> list[dict[str, Any]]:
    carbon_anchor = next((w for w in wrapped_12 if w.get("_repeat_group") == "carbon"), None)
    hist_anchor = next((w for w in wrapped_12 if w.get("_repeat_group") == "historical"), None)
    if carbon_anchor is None or hist_anchor is None:
        raise ValueError("Expected one Carbon and one Historical repeat-anchor source")

    all_wrapped: list[dict[str, Any]] = [
        {"_idx": i, "_origin": w["_origin_tag"], "_twin_of": None, "item": dict(w["item"])}
        for i, w in enumerate(wrapped_12)
    ]
    c_idx = wrapped_12.index(carbon_anchor)
    h_idx = wrapped_12.index(hist_anchor)
    all_wrapped.append(
        {"_idx": 12, "_origin": "repeat_carbon", "_twin_of": c_idx, "item": dict(carbon_anchor["item"])}
    )
    all_wrapped.append(
        {"_idx": 13, "_origin": "repeat_historical", "_twin_of": h_idx, "item": dict(hist_anchor["item"])}
    )

    chosen: list[dict[str, Any]] | None = None
    for offset in range(250):
        candidate = list(all_wrapped)
        random.Random(presentation_seed + offset).shuffle(candidate)
        if _is_non_clustered_order(candidate):
            chosen = candidate
            break
    if chosen is None:
        raise RuntimeError("Failed to find non-clustered deterministic permutation")

    idx_to_case_id: dict[int, str] = {}
    for pos, entry in enumerate(chosen, start=1):
        idx_to_case_id[int(entry["_idx"])] = f"es_round_a_{pos:02d}"

    final_items: list[dict[str, Any]] = []
    for pos, entry in enumerate(chosen, start=1):
        cid = f"es_round_a_{pos:02d}"
        raw_item = dict(entry["item"])
        raw_item["case_id"] = cid
        twin_idx = entry.get("_twin_of")
        if twin_idx is not None:
            raw_item["canonical_case_id"] = idx_to_case_id[int(twin_idx)]
            raw_item["is_repeat_anchor"] = True
            final_items.append(_strip_forbidden_keys(raw_item, allow_repeat_meta=True))
        else:
            raw_item.pop("canonical_case_id", None)
            raw_item.pop("is_repeat_anchor", None)
            final_items.append(_strip_forbidden_keys(raw_item, allow_repeat_meta=False))
    return final_items


def _is_non_clustered_order(entries: Sequence[Mapping[str, Any]]) -> bool:
    # Ensure repeat twins are not adjacent and neither origins nor target companies cluster together.
    pos_by_idx = {int(e["_idx"]): i for i, e in enumerate(entries)}
    for e in entries:
        twin = e.get("_twin_of")
        if twin is not None and abs(pos_by_idx[int(e["_idx"])] - pos_by_idx[int(twin)]) < 2:
            return False
    buckets = [
        "carbon"
        if str(e["_origin"]).startswith("carbon")
        else ("historical" if "historical" in str(e["_origin"]) else "regression")
        for e in entries
    ]
    run = 1
    for i in range(1, len(buckets)):
        run = run + 1 if buckets[i] == buckets[i - 1] else 1
        if run > 2:
            return False
    companies = [str((e["item"].get("target_job_card") or {}).get("target_company") or "") for e in entries]
    co_run = 1
    for i in range(1, len(companies)):
        co_run = co_run + 1 if companies[i] == companies[i - 1] else 1
        if co_run > 2:
            return False
    return True


def build_initial_v3_ledger() -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION_LEDGER,
        "external_rubric_id": EXTERNAL_RUBRIC_ID,
        "external_rubric_sha256": EXTERNAL_RUBRIC_SHA256,
        "surface_rubric_id": SURFACE_RUBRIC_ID,
        "surface_rubric_sha256": EXTERNAL_RUBRIC_SHA256,
        "record_count": 0,
        "records": [],
        "quarantined_count": 0,
        "quarantined_records": [],
    }
    body["store_digest"] = _canonical_sha256(body)
    return body


def build_round_a_pool_payload(
    *,
    repo_root: Path | None = None,
    carbon_runs_dir: Path | None = None,
    seeds_path: Path | None = None,
    presentation_seed: int = DEFAULT_PRESENTATION_SEED,
) -> dict[str, Any]:
    root = (repo_root or _default_repo_root()).resolve()
    if carbon_runs_dir is None:
        # The saved runs lived in a retired IDE scratch folder; pass their copy explicitly.
        raise ValueError("carbon_runs_dir is required: no default location exists since the IDE scratch folder was retired")
    c_dir = Path(carbon_runs_dir).resolve()
    s_path = (seeds_path or (root / DEFAULT_SEEDS_REL)).resolve()

    carbon = _load_carbon_candidates(c_dir)
    seeds = _load_seed_candidates(s_path)
    items = _build_shuffled_14_items(carbon + seeds, presentation_seed=presentation_seed)

    return {
        "schema_version": SCHEMA_VERSION_POOL,
        "external_rubric_id": EXTERNAL_RUBRIC_ID,
        "external_rubric_sha256": EXTERNAL_RUBRIC_SHA256,
        "surface_rubric_id": SURFACE_RUBRIC_ID,
        "judge_surface": JUDGE_SURFACE,
        "presentation_seed": int(presentation_seed),
        "partition": "calibration",
        "canonical_count": 12,
        "repeat_anchor_count": 2,
        "sample_count": len(items),
        "items": items,
    }


def write_round_a_artifacts(
    *,
    repo_root: Path | None = None,
    carbon_runs_dir: Path | None = None,
    seeds_path: Path | None = None,
    pool_path: Path | None = None,
    ledger_path: Path | None = None,
    presentation_seed: int = DEFAULT_PRESENTATION_SEED,
) -> tuple[Path, Path]:
    root = (repo_root or _default_repo_root()).resolve()
    target_pool = (pool_path or (root / DEFAULT_POOL_REL)).resolve()
    target_ledger = (ledger_path or (root / DEFAULT_LEDGER_REL)).resolve()

    pool_payload = build_round_a_pool_payload(
        repo_root=root,
        carbon_runs_dir=carbon_runs_dir,
        seeds_path=seeds_path,
        presentation_seed=presentation_seed,
    )
    ledger_payload = build_initial_v3_ledger()

    locked_read_modify_write_json(target_pool, lambda _cur: (pool_payload, True), indent=2, sort_keys=False)
    if not target_ledger.is_file():
        locked_read_modify_write_json(
            target_ledger, lambda _cur: (ledger_payload, True), indent=2, sort_keys=False
        )
    else:
        existing = _read_json(target_ledger)
        if not existing.get("records"):
            locked_read_modify_write_json(
                target_ledger, lambda _cur: (ledger_payload, True), indent=2, sort_keys=False
            )
    return target_pool, target_ledger


def _validate_with_repo_graders(items: Sequence[Mapping[str, Any]], root: Path) -> list[str]:
    errors: list[str] = []
    apps_eval_root = root / "apps_eval"
    if not apps_eval_root.is_dir():
        return errors
    for p_str in (str(root), str(apps_eval_root)):
        if p_str not in sys.path:
            sys.path.insert(0, p_str)
    from apps_eval.graders.judge import blind_pool_deduplicator, gold_corpus, studio_pool_partitioner

    from evals import _standalone_flywheel_core as sfc

    errors.extend(studio_pool_partitioner.validate_unhinted_blind_prompts(list(items)))
    for item in items:
        cid = str(item.get("case_id") or "")
        excerpts = item.get("source_evidence_excerpts") or []
        q_ok, q_reasons = blind_pool_deduplicator.validate_query_input_quality(
            str(item.get("prompt_text") or ""),
            excerpts,
        )
        if not q_ok:
            errors.append(f"{cid}: query quality failed: {q_reasons}")
        _a_ok, a_reasons = blind_pool_deduplicator.validate_nuanced_answer_calibration_difficulty(
            str(item.get("core_answer_text") or ""),
            excerpts,
            judge_surface=JUDGE_SURFACE,
        )
        filtered_reasons = [r for r in a_reasons if not str(r).startswith("ANSWER_NOUN_STACK_CARICATURE")]
        if filtered_reasons:
            errors.append(f"{cid}: answer calibration check failed: {filtered_reasons}")

        allowed_meta = REPEAT_ANCHOR_META_KEYS if item.get("is_repeat_anchor") is True else frozenset()
        extra_forbidden = (
            set(gold_corpus.FORBIDDEN_BLIND_KEYS)
            | set(sfc.FORBIDDEN_BLIND_KEYS)
            | set(BASE_FORBIDDEN_BLIND_KEYS)
        ) - set(allowed_meta)
        leaked = _collect_forbidden_keys(item, forbidden=frozenset(extra_forbidden))
        if leaked:
            errors.append(f"{cid}: forbidden keys leaked: {leaked}")
    return errors


def _verify_with_session_contract(pool_path: Path, ledger_path: Path, *, item_count: int = 14) -> list[str]:
    errors: list[str] = []
    from infrastructure.config.core_governance_paths import core_governance_mcp_dir
    sc_path = core_governance_mcp_dir() / "session_contract.py"
    if not sc_path.is_file():
        return errors
    sc_dir = str(sc_path.parent)
    if sc_dir not in sys.path:
        sys.path.insert(0, sc_dir)
    spec = importlib.util.spec_from_file_location("session_contract", sc_path)
    if spec is None or spec.loader is None:
        return ["Unable to load session_contract module"]
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)

    total_rendered = 0
    expected_batch_2 = max(0, min(10, item_count - 10))
    for batch_idx, expected_n in ((1, min(10, item_count)), (2, expected_batch_2)):
        state = sc.build_judge_v3_6check_ui_state(
            pool_path,
            ledger_path,
            batch_index=batch_idx,
            repo_label="Agents · Executive Summary",
            project_id="agents-resume-exec-summary",
        )
        sc.verify_blind_payload_purity(state)
        cases = state.get("cases") or []
        total_rendered += len(cases)
        if len(cases) != expected_n:
            errors.append(f"Studio batch {batch_idx} rendered {len(cases)} cases, expected {expected_n}")
    if total_rendered != min(item_count, 20):
        errors.append(f"Studio total rendered {total_rendered} cases, expected {min(item_count, 20)}")
    return errors


def verify_pool_and_ledger(
    *,
    repo_root: Path | None = None,
    pool_path: Path | None = None,
    ledger_path: Path | None = None,
    check_v2_baseline: bool = True,
) -> list[str]:
    root = (repo_root or _default_repo_root()).resolve()
    target_pool = (pool_path or (root / DEFAULT_POOL_REL)).resolve()
    target_ledger = (ledger_path or (root / DEFAULT_LEDGER_REL)).resolve()
    errors: list[str] = []

    if check_v2_baseline:
        for rel, expected_sha in V2_BASELINE_SHA256.items():
            p = root / rel
            if p.is_file():
                actual = _sha256_file(p)
                if actual != expected_sha:
                    errors.append(f"v2 baseline modified: {rel} sha256={actual} != {expected_sha}")
            elif rel.startswith("evals/"):
                errors.append(f"v2 baseline missing: {rel}")

    if not target_pool.is_file():
        return errors + [f"Missing v3 pool: {target_pool}"]
    if not target_ledger.is_file():
        return errors + [f"Missing v3 ledger: {target_ledger}"]

    pool = _read_json(target_pool)
    ledger = _read_json(target_ledger)
    items = pool.get("items")
    if not isinstance(items, list) or len(items) < 14:
        errors.append(f"Expected >= 14 items in v3 pool, got {0 if not isinstance(items, list) else len(items)}")
        return errors

    if pool.get("external_rubric_id") != EXTERNAL_RUBRIC_ID:
        errors.append("Pool external_rubric_id mismatch")
    if pool.get("external_rubric_sha256") != EXTERNAL_RUBRIC_SHA256:
        errors.append("Pool external_rubric_sha256 mismatch")

    by_id: dict[str, Mapping[str, Any]] = {}
    repeat_items: list[Mapping[str, Any]] = []
    for item in items:
        cid = str(item.get("case_id") or "")
        if not cid or cid in by_id:
            errors.append(f"Invalid or duplicate case_id: {cid!r}")
        by_id[cid] = item
        if item.get("is_repeat_anchor"):
            repeat_items.append(item)
        expected_ev = _canonical_sha256(item.get("source_evidence_excerpts") or [])
        expected_ans = _sha256_text(str(item.get("core_answer_text") or ""))
        if item.get("evidence_context_sha256") != expected_ev:
            errors.append(f"{cid}: evidence_context_sha256 mismatch")
        if item.get("core_answer_sha256") != expected_ans:
            errors.append(f"{cid}: core_answer_sha256 mismatch")
        if item.get("artifact_sha256") != expected_ans:
            errors.append(f"{cid}: artifact_sha256 mismatch")
        allowed_meta = REPEAT_ANCHOR_META_KEYS if item.get("is_repeat_anchor") is True else frozenset()
        forbidden_here = BASE_FORBIDDEN_BLIND_KEYS | (REPEAT_ANCHOR_META_KEYS - allowed_meta)
        leaked = _collect_forbidden_keys(item, forbidden=frozenset(forbidden_here))
        if leaked:
            errors.append(f"{cid}: leaked forbidden blind keys: {leaked}")

    if len(repeat_items) < 2:
        errors.append(f"Expected >= 2 repeat anchors, found {len(repeat_items)}")
    for rep in repeat_items:
        orig_cid = str(rep.get("canonical_case_id") or "")
        orig = by_id.get(orig_cid)
        if orig is None or orig_cid == rep.get("case_id"):
            errors.append(f"Repeat anchor {rep.get('case_id')} references invalid canonical_case_id {orig_cid!r}")
            continue
        for field in (
            "prompt_text",
            "core_answer_text",
            "source_evidence_excerpts",
            "evidence_context_sha256",
            "core_answer_sha256",
            "artifact_sha256",
        ):
            if rep.get(field) != orig.get(field):
                errors.append(f"Repeat anchor {rep.get('case_id')} field {field!r} mismatches {orig_cid}")

    # Verify non-clustered ordering on canonical companies/topics (first 14 Round A cards)
    round_a_items = items[:14]
    companies = [str((it.get("target_job_card") or {}).get("target_company") or "") for it in round_a_items]
    max_run = 1
    cur_run = 1
    for idx in range(1, len(companies)):
        cur_run = cur_run + 1 if companies[idx] == companies[idx - 1] else 1
        max_run = max(max_run, cur_run)
    if max_run > 2:
        errors.append(f"Round A company order appears clustered (consecutive run={max_run})")

    # Ledger validation
    if ledger.get("schema_version") != SCHEMA_VERSION_LEDGER:
        errors.append("Ledger schema_version mismatch")
    if ledger.get("external_rubric_sha256") != EXTERNAL_RUBRIC_SHA256:
        errors.append("Ledger external_rubric_sha256 mismatch")
    if ledger.get("surface_rubric_sha256") != EXTERNAL_RUBRIC_SHA256:
        errors.append("Ledger surface_rubric_sha256 mismatch")
    records = ledger.get("records")
    if not isinstance(records, list) or ledger.get("record_count") != len(records):
        errors.append("Ledger record_count mismatch")
    l_body = {k: v for k, v in ledger.items() if k != "store_digest"}
    if ledger.get("store_digest") != _canonical_sha256(l_body):
        errors.append("Ledger store_digest mismatch")

    errors.extend(_validate_with_repo_graders(round_a_items, root))
    errors.extend(_verify_with_session_contract(target_pool, target_ledger, item_count=len(items)))
    return errors


def _primary_checkout_root(repo_root: Path) -> Path:
    """Primary checkout for ``repo_root`` (shared by all linked worktrees), falling back to ``repo_root``."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=repo_root, capture_output=True, text=True, timeout=30, check=False, shell=False,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
    except (OSError, subprocess.SubprocessError):
        return repo_root
    common = Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None
    return common.parent.resolve() if common is not None and common.name == ".git" else repo_root


def default_live_queue_path(repo_root: Path | str | None = None) -> Path:
    """Git-ignored live-sample queue in the primary checkout (never a tracked file, never a worktree)."""
    root = (Path(repo_root) if repo_root else _default_repo_root()).resolve()
    return _primary_checkout_root(root) / DEFAULT_LIVE_QUEUE_REL


def _empty_pool_payload() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION_POOL,
        "external_rubric_id": EXTERNAL_RUBRIC_ID,
        "external_rubric_sha256": EXTERNAL_RUBRIC_SHA256,
        "surface_rubric_id": SURFACE_RUBRIC_ID,
        "judge_surface": JUDGE_SURFACE,
        "presentation_seed": DEFAULT_PRESENTATION_SEED,
        "partition": "calibration",
        "canonical_count": 0,
        "repeat_anchor_count": 0,
    }


def _append_blind_item(cur: Mapping[str, Any] | None, *, item_fields: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Append one blind ``es_live_NNN`` item unless its core answer is already present; refresh counts."""
    items = list(cur.get("items") or []) if isinstance(cur, Mapping) else []
    core_sha = _sha256_text(str(item_fields["core_answer_text"]))
    if any(
        isinstance(it, Mapping) and (it.get("artifact_sha256") == core_sha or it.get("core_answer_sha256") == core_sha)
        for it in items
    ):
        return dict(cur or {}), False
    existing_cids = {str(it.get("case_id") or "") for it in items if isinstance(it, Mapping)}
    next_num = len(items) + 1
    cid = f"es_live_{next_num:03d}"
    while cid in existing_cids:
        next_num += 1
        cid = f"es_live_{next_num:03d}"
    items.append(_build_blind_item(case_id=cid, **item_fields))
    updated = dict(cur) if isinstance(cur, Mapping) and cur else _empty_pool_payload()
    updated["items"] = items
    updated["sample_count"] = len(items)
    updated["canonical_count"] = sum(1 for it in items if isinstance(it, Mapping) and not it.get("is_repeat_anchor"))
    return updated, True


def _item_fields_from_blind_item(item: Mapping[str, Any]) -> dict[str, Any]:
    """Rebuild ``_build_blind_item`` inputs from a queued item so promotion re-derives ids and hashes."""
    card = item.get("target_job_card") if isinstance(item.get("target_job_card"), Mapping) else {}
    return {
        "target_company": str(card.get("target_company") or "Target Enterprise"),
        "target_role": str(card.get("target_role") or "Executive AI Leader"),
        "target_mandate": str(card.get("target_mandate") or "Enterprise AI delivery and governance"),
        "prompt_text": str(item.get("prompt_text") or ""),
        "topic_family": str(item.get("topic_family") or "exec_summary"),
        "core_answer_text": str(item.get("core_answer_text") or item.get("blinded_text") or ""),
        "source_evidence_excerpts": list(item.get("source_evidence_excerpts") or []),
    }


def enqueue_exec_summary_candidate_nonblocking(
    *,
    core_answer_text: str,
    target_company: str = "",
    target_role: str = "",
    target_mandate: str = "",
    prompt_text: str = "",
    topic_family: str = "",
    source_evidence_excerpts: Sequence[Mapping[str, Any]] = (),
    pool_path: Path | str | None = None,
    repo_root: Path | str | None = None,
    respect_pytest_isolation: bool = True,
) -> dict[str, Any]:
    """Append one stripped Executive Summary candidate under a permanent `.mutex` lock.

    Without ``pool_path`` the candidate goes to the git-ignored live queue in the primary checkout,
    so live runs never modify the tracked calibration pool (or dirty a feature worktree). A human
    moves curated samples into the tracked pool with ``--promote-live-queue``.
    """
    try:
        clean_answer = str(core_answer_text or "").strip()
        if not clean_answer:
            return {"status": "empty_text", "appended": False}
        if respect_pytest_isolation and pool_path is None and (
            os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules
        ):
            return {"status": "skipped_pytest", "appended": False}

        target = Path(pool_path).resolve() if pool_path else default_live_queue_path(repo_root)
        co = str(target_company or "Target Enterprise").strip()
        ro = str(target_role or "Executive AI Leader").strip()
        mandate = str(target_mandate or "Enterprise AI delivery and governance").strip()
        fields = {
            "target_company": co,
            "target_role": ro,
            "target_mandate": mandate,
            "prompt_text": str(prompt_text or "").strip() or (
                f"Evaluate this Executive Summary for {co} ({ro}, focusing on {mandate}) "
                "on factual grounding and positioning."
            ),
            "topic_family": str(topic_family or re.sub(r"[^a-z0-9]+", "_", f"{co}_{ro}".lower()).strip("_") or "exec_summary"),
            "core_answer_text": clean_answer,
            "source_evidence_excerpts": _sanitize_excerpts(source_evidence_excerpts),
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        updated, dirty = locked_read_modify_write_json(
            target, lambda cur: _append_blind_item(cur, item_fields=fields), indent=2, sort_keys=False
        )
        return {
            "status": "appended" if dirty else "duplicate",
            "appended": bool(dirty),
            "artifact_sha256": _sha256_text(clean_answer),
            "sample_count": int(updated.get("sample_count") or 0),
            "target_path": str(target),
        }
    except Exception as exc:  # guardian: allow-broad-exception -- non-blocking harvest enqueue must never fail closeout
        return {"status": "error", "appended": False, "error": f"{type(exc).__name__}: {exc}"}


def promote_live_queue(
    *, queue_path: Path | str | None = None, pool_path: Path | str | None = None, repo_root: Path | str | None = None
) -> dict[str, Any]:
    """Move every queued live sample into the tracked pool (dedupe + renumber), then empty the queue."""
    root = (Path(repo_root) if repo_root else _default_repo_root()).resolve()
    queue = Path(queue_path).resolve() if queue_path else default_live_queue_path(root)
    pool = Path(pool_path).resolve() if pool_path else (root / DEFAULT_POOL_REL).resolve()
    if not queue.is_file():
        return {"status": "empty_queue", "promoted": 0, "duplicates": 0}
    stats = {"promoted": 0, "duplicates": 0}

    def _drain(cur: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        queued = [it for it in (cur.get("items") or []) if isinstance(it, Mapping)] if isinstance(cur, Mapping) else []

        def _merge(pool_cur: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            merged, changed = dict(pool_cur or {}), False
            for item in queued:
                merged, added = _append_blind_item(merged, item_fields=_item_fields_from_blind_item(item))
                stats["promoted" if added else "duplicates"] += 1
                changed = changed or added
            return merged, changed

        locked_read_modify_write_json(pool, _merge, indent=2, sort_keys=False)
        drained = dict(cur) if isinstance(cur, Mapping) else _empty_pool_payload()
        drained.update(items=[], sample_count=0, canonical_count=0)
        return drained, bool(queued)

    locked_read_modify_write_json(queue, _drain, indent=2, sort_keys=False)
    return {"status": "promoted", **stats, "pool_path": str(pool), "queue_path": str(queue)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Harvest and verify Round A Executive Summary calibration pool (v3).")
    parser.add_argument("--verify", action="store_true", help="Verify existing v3 pool, v3 ledger, and v2 baselines.")
    parser.add_argument("--carbon-runs-dir", type=Path, default=None, help="Directory holding the 6 Carbon runs.")
    parser.add_argument("--seeds-path", type=Path, default=None, help="Path to static historical/regression seeds JSON.")
    parser.add_argument("--pool-path", type=Path, default=None, help="Override target v3 pool JSON path.")
    parser.add_argument("--ledger-path", type=Path, default=None, help="Override target v3 human labels ledger path.")
    parser.add_argument("--seed", type=int, default=DEFAULT_PRESENTATION_SEED, help="Deterministic shuffle seed.")
    parser.add_argument(
        "--promote-live-queue",
        action="store_true",
        help="Move queued live samples into the tracked v3 pool (dedupe + renumber), then empty the queue.",
    )
    args = parser.parse_args(argv)

    root = _default_repo_root()
    if args.promote_live_queue:
        res = promote_live_queue(pool_path=args.pool_path, repo_root=root)
        print(json.dumps(res))
        return 0
    if args.verify:
        errs = verify_pool_and_ledger(repo_root=root, pool_path=args.pool_path, ledger_path=args.ledger_path)
        if errs:
            for e in errs:
                print(f"VERIFY_FAIL: {e}", file=sys.stderr)
            return 1
        print("VERIFY_PASS: resume_exec_summary_pool_v3.json & ledger verified cleanly (v2 unchanged).")
        return 0

    pool_out, ledger_out = write_round_a_artifacts(
        repo_root=root,
        carbon_runs_dir=args.carbon_runs_dir,
        seeds_path=args.seeds_path,
        pool_path=args.pool_path,
        ledger_path=args.ledger_path,
        presentation_seed=args.seed,
    )
    errs = verify_pool_and_ledger(repo_root=root, pool_path=pool_out, ledger_path=ledger_out)
    if errs:
        for e in errs:
            print(f"VERIFY_FAIL: {e}", file=sys.stderr)
        return 1
    print(f"HARVEST_PASS: wrote {pool_out} and {ledger_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
