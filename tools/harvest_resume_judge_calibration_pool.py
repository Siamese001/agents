"""Balance, verify, and safely extend the Executive Summary calibration pool (v3).

The pool holds our own summaries for a human to label with the live resume judge's questions. It is
balanced so no company dominates (``MAX_SUMMARIES_PER_COMPANY``), each company sits in one partition
(calibration or final_holdout), and every card shows its facts' full source statements.
"""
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
from tools.resume_calibration_card_evidence import CareerData, SavedFacts

SCHEMA_VERSION_POOL = "ide-judge-blind-sample-pool:2.0.0"
SCHEMA_VERSION_LEDGER = "ide-judge-external-human-labels:2.0.0"
EXTERNAL_RUBRIC_ID = "external_judge_rubric_v2"
EXTERNAL_RUBRIC_SHA256 = "cee3eb227656f0fd09255f6dbd93d7aab3e7a38fbe2bb5e08f8c47eeb3bd6e91"
SURFACE_RUBRIC_ID = "resume_exec_summary_human_rubric_v3"
JUDGE_SURFACE = "resume_engine:executive_summary"
DEFAULT_PRESENTATION_SEED = 20261222
MAX_SUMMARIES_PER_COMPANY = 3
REPEAT_ANCHOR_COUNT = 2
BALANCED_CASE_PREFIX = "es_set_"
PARTITIONS: tuple[str, str] = ("calibration", "final_holdout")
STUDIO_BATCH_SIZE = 10

DEFAULT_POOL_REL = Path("artifacts/eval_harness/blind_packets/resume_exec_summary_pool_v3.json")
# Git-ignored (.gitignore blind_packets/* rule); live runs append here instead of the tracked pool.
DEFAULT_LIVE_QUEUE_REL = Path("artifacts/eval_harness/blind_packets/resume_exec_summary_live_queue_v3.json")
DEFAULT_LEDGER_REL = Path("evals/ide_judge_resume_exec_summary_human_labels_v3.json")
DEFAULT_SEEDS_REL = Path("evals/resume_exec_summary_seed_candidates_v3.json")
SURFACE_RUBRICS_REL = Path("config/governance/surface_human_rubrics_v3.json")
RESUME_ENGINE_REL = Path("resume_graph_engine")
REFRESH_COMMAND = "python -m tools.harvest_resume_judge_calibration_pool --refresh-evidence"
# Git-ignored saved runs in the primary checkout; their judge packets name the facts each summary used.
SAVED_RUNS_RELS: tuple[Path, ...] = (
    Path("artifacts/archives/saved_runs"),
    Path("resume_graph_engine/artifacts/apps_rg/runtime_proofs"),
)
GENERIC_MANDATE = "Enterprise AI delivery and governance"
# What each role asks for, condensed from its job posting, for cards queued before runs recorded it.
POSTING_MANDATES: dict[str, str] = {
    "SteerSuite": (
        "AI strategy and agent architecture, building and improving agents, AI security and compliance, "
        "and leading partners and developers"
    ),
    "FairSquare": (
        "company technology and AI strategy, risk-tiered AI use cases, AI governance and model risk, "
        "infrastructure, and leading software, data and IT teams"
    ),
    "Brown & Brown": (
        "a multi-year IT strategy tied to growth, the AI and data innovation agenda, enterprise architecture, "
        "and leading technologists"
    ),
}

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
            "target_mandate": str(target_mandate).strip() or GENERIC_MANDATE,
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


def surface_rubric_sha256(repo_root: Path | None = None) -> str:
    """Digest of the human question set these cards are labeled with (the live judge's questions)."""
    doc = _read_json((repo_root or _default_repo_root()) / SURFACE_RUBRICS_REL)
    return str(doc["surfaces"][SURFACE_RUBRIC_ID]["rubric_sha256"])


def build_initial_v3_ledger(repo_root: Path | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION_LEDGER,
        "external_rubric_id": EXTERNAL_RUBRIC_ID,
        "external_rubric_sha256": EXTERNAL_RUBRIC_SHA256,
        "surface_rubric_id": SURFACE_RUBRIC_ID,
        "surface_rubric_sha256": surface_rubric_sha256(repo_root),
        "record_count": 0,
        "records": [],
        "quarantined_count": 0,
        "quarantined_records": [],
    }
    body["store_digest"] = _canonical_sha256(body)
    return body


def _company(item: Mapping[str, Any]) -> str:
    return str((item.get("target_job_card") or {}).get("target_company") or "")


def _default_prompt(company: str, role: str, mandate: str) -> str:
    return (
        f"Evaluate this Executive Summary for {company} ({role}, focusing on {mandate}) "
        "on factual grounding and positioning."
    )


def _with_full_card(item: Mapping[str, Any], facts: SavedFacts) -> dict[str, Any] | None:
    """The card's builder fields with full source statements and a real mandate; None when its facts are lost."""
    fields = _item_fields_from_blind_item(item)
    excerpts = facts.full_excerpts(item)
    if excerpts is None:
        return None
    fields["source_evidence_excerpts"] = excerpts
    posting = POSTING_MANDATES.get(fields["target_company"], "")
    if fields["target_mandate"] == GENERIC_MANDATE and posting:
        fields["target_mandate"] = posting
        fields["prompt_text"] = _default_prompt(fields["target_company"], fields["target_role"], posting)
    return fields


def select_balanced(candidates: Sequence[dict[str, Any]], *, seed: int) -> list[dict[str, Any]]:
    """At most ``MAX_SUMMARIES_PER_COMPANY`` per company, spread over that company's oldest-to-newest cards.

    Each company's cards are cut into equal runs by age and one is drawn per run. The draw never looks
    at a card's text, facts or history, so it cannot favor good or bad summaries.
    """
    by_company: dict[str, list[dict[str, Any]]] = {}
    for fields in candidates:
        by_company.setdefault(fields["target_company"], []).append(fields)
    chosen: list[dict[str, Any]] = []
    for company, rows in sorted(by_company.items()):
        rng, parts = random.Random(f"{seed}:{company}"), min(MAX_SUMMARIES_PER_COMPANY, len(rows))
        for part in range(parts):
            chosen.append(rng.choice(rows[part * len(rows) // parts : (part + 1) * len(rows) // parts]))
    return chosen


def _partition_by_company(chosen: Sequence[Mapping[str, Any]], *, seed: int) -> dict[str, str]:
    """Put whole companies in calibration or final_holdout, keeping the two halves even."""
    counts: dict[str, int] = {}
    for fields in chosen:
        counts[fields["target_company"]] = counts.get(fields["target_company"], 0) + 1
    companies = sorted(counts)
    random.Random(seed).shuffle(companies)
    load = dict.fromkeys(PARTITIONS, 0)
    placed: dict[str, str] = {}
    for company in sorted(companies, key=lambda c: -counts[c]):
        placed[company] = min(PARTITIONS, key=lambda part: load[part])
        load[placed[company]] += counts[company]
    return placed


def _longest_company_run(items: Sequence[Mapping[str, Any]]) -> int:
    longest = run = 1 if items else 0
    for prev, cur in zip(items, items[1:]):
        run = run + 1 if _company(prev) == _company(cur) else 1
        longest = max(longest, run)
    return longest


def _order_with_repeats(chosen: Sequence[dict[str, Any]], placed: Mapping[str, str], *, seed: int) -> list[dict[str, Any]]:
    """Shuffle so no company appears twice in a row and each repeat card sits a batch away from its original."""
    for offset in range(5000):
        rng = random.Random(seed + offset)
        order: list[tuple[dict[str, Any], int | None]] = [(fields, None) for fields in chosen]
        rng.shuffle(order)
        repeats = [
            rng.choice([i for i, (f, _) in enumerate(order[: len(order) // 2]) if placed[f["target_company"]] == part] or [-1])
            for part in PARTITIONS[:REPEAT_ANCHOR_COUNT]
        ]
        if -1 in repeats:
            continue
        for original in repeats:
            earliest = min(len(order), max(STUDIO_BATCH_SIZE, len(order) - 4))
            order.insert(rng.randrange(earliest, len(order) + 1), (order[original][0], original))
        items = []
        for pos, (fields, original) in enumerate(order, start=1):
            repeat_of = None if original is None else f"{BALANCED_CASE_PREFIX}{original + 1:02d}"
            items.append(
                _build_blind_item(
                    case_id=f"{BALANCED_CASE_PREFIX}{pos:02d}",
                    partition=placed[fields["target_company"]],
                    canonical_case_id=repeat_of,
                    is_repeat_anchor=repeat_of is not None,
                    **fields,
                )
            )
        if _longest_company_run(items) == 1:
            return items
    raise RuntimeError("No card order keeps every company apart; add companies or lower the per-company cap")


def _refuse_if_labeled(ledger: Path, advice: str) -> None:
    saved = _read_json(ledger) if ledger.is_file() else {}
    if saved.get("records") or saved.get("quarantined_records"):
        raise ValueError(f"{ledger} already holds labels; {advice}")


def refresh_pool_evidence(
    *,
    repo_root: Path | None = None,
    pool_path: Path | None = None,
    ledger_path: Path | None = None,
    facts: SavedFacts | None = None,
) -> dict[str, Any]:
    """Restate every card's evidence in today's career wording; summaries, order and halves stay as they are.

    Run after a career fact is held, restored or reworded. Refuses once labels exist: a label answers for
    the evidence its card showed.
    """
    root = (repo_root or _default_repo_root()).resolve()
    pool = (pool_path or root / DEFAULT_POOL_REL).resolve()
    _refuse_if_labeled((ledger_path or root / DEFAULT_LEDGER_REL).resolve(), "their evidence can no longer change")
    facts = facts or load_saved_facts(root)
    changed: list[str] = []

    def _refresh(cur: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        items = []
        for item in cur.get("items") or ():
            excerpts = facts.full_excerpts(item)
            if excerpts is None:
                raise ValueError(f"{item.get('case_id')}: a fact it shows is no longer in the career data; use --rebalance")
            if excerpts != item["source_evidence_excerpts"]:
                changed.append(str(item["case_id"]))
            sha = _canonical_sha256(excerpts)
            items.append({**item, "source_evidence_excerpts": excerpts, "evidence_context_sha256": sha})
        return {**cur, "items": items}, bool(changed)

    updated, _ = locked_read_modify_write_json(pool, _refresh, indent=2, sort_keys=False)
    return {"status": "refreshed", "changed": len(changed), "sample_count": len(updated.get("items") or ())}


def rebalance_pool(
    *,
    repo_root: Path | None = None,
    pool_path: Path | None = None,
    ledger_path: Path | None = None,
    queue_path: Path | None = None,
    facts: SavedFacts | None = None,
    seed: int = DEFAULT_PRESENTATION_SEED,
) -> dict[str, Any]:
    """Rebuild the pool from the current pool plus the live queue (read only), before any labeling.

    Refuses when the ledger already holds labels: new case ids would orphan them.
    """
    root = (repo_root or _default_repo_root()).resolve()
    pool = (pool_path or root / DEFAULT_POOL_REL).resolve()
    ledger = (ledger_path or root / DEFAULT_LEDGER_REL).resolve()
    queue = (queue_path or default_live_queue_path(root)).resolve()
    _refuse_if_labeled(ledger, "use --promote-live-queue to add cards without renumbering")
    facts = facts or load_saved_facts(root)

    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    dropped = 0
    for source in (pool, queue):
        for item in (_read_json(source).get("items") or ()) if source.is_file() else ():
            sha = _sha256_text(str(item.get("core_answer_text") or "").strip())
            if sha in seen:
                continue
            seen.add(sha)
            fields = _with_full_card(item, facts)
            if fields is None:
                dropped += 1
            else:
                candidates.append(fields)
    chosen = select_balanced(candidates, seed=seed)
    placed = _partition_by_company(chosen, seed=seed)
    items = _order_with_repeats(chosen, placed, seed=seed)
    payload = {
        **_empty_pool_payload(),
        "presentation_seed": int(seed),
        "partition": "mixed_calibration_and_final_holdout",
        "max_summaries_per_company": MAX_SUMMARIES_PER_COMPANY,
        "canonical_count": len(chosen),
        "repeat_anchor_count": len(items) - len(chosen),
        "sample_count": len(items),
        "items": items,
    }
    locked_read_modify_write_json(pool, lambda _cur: (payload, True), indent=2, sort_keys=False)
    new_ledger = build_initial_v3_ledger(root)
    locked_read_modify_write_json(ledger, lambda _cur: (new_ledger, True), indent=2, sort_keys=False)
    return {
        "status": "rebalanced",
        "distinct_summaries": len(seen),
        "without_full_source_facts": dropped,
        "canonical_count": len(chosen),
        "sample_count": len(items),
    }


def load_saved_facts(repo_root: Path) -> SavedFacts:
    primary = _primary_checkout_root(repo_root)
    hand_reviewed = _read_json(repo_root / DEFAULT_SEEDS_REL).get("candidates") or ()
    return SavedFacts(
        [primary / rel for rel in SAVED_RUNS_RELS], CareerData(repo_root / RESUME_ENGINE_REL), hand_reviewed
    )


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


def _verify_with_session_contract(pool_path: Path, ledger_path: Path, *, item_count: int, rubric_sha256: str) -> list[str]:
    """Render every batch through the installed studio: card counts, blindness, and the question set it asks."""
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

    for start in range(0, item_count, STUDIO_BATCH_SIZE):
        batch_idx, expected_n = start // STUDIO_BATCH_SIZE + 1, min(STUDIO_BATCH_SIZE, item_count - start)
        state = sc.build_judge_v3_6check_ui_state(
            pool_path,
            ledger_path,
            batch_index=batch_idx,
            repo_label="Agents · Resume",
            project_id="agents-resume",
        )
        sc.verify_blind_payload_purity(state)
        cases = state.get("cases") or []
        if len(cases) != expected_n:
            errors.append(f"Studio batch {batch_idx} rendered {len(cases)} cases, expected {expected_n}")
        asked = (state.get("surface_rubric_id"), state.get("surface_rubric_sha256"))
        if asked != (SURFACE_RUBRIC_ID, rubric_sha256):
            errors.append(f"Studio batch {batch_idx} asks question set {asked}, expected {(SURFACE_RUBRIC_ID, rubric_sha256)}")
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

    per_company: dict[str, int] = {}
    partitions: dict[str, set[str]] = {}
    for it in items:
        partitions.setdefault(_company(it), set()).add(str(it.get("partition") or ""))
        if not it.get("is_repeat_anchor"):
            per_company[_company(it)] = per_company.get(_company(it), 0) + 1
    for company, count in sorted(per_company.items()):
        if count > MAX_SUMMARIES_PER_COMPANY:
            errors.append(f"{company}: {count} summaries exceeds the cap of {MAX_SUMMARIES_PER_COMPANY}")
        if len(partitions[company]) != 1 or not partitions[company] <= set(PARTITIONS):
            errors.append(f"{company}: must sit in exactly one of {PARTITIONS}, found {sorted(partitions[company])}")
    balanced = [it for it in items if str(it.get("case_id") or "").startswith(BALANCED_CASE_PREFIX)]
    if _longest_company_run(balanced) > 1:
        errors.append("Company order appears clustered: one company fills two cards in a row")

    # Ledger validation
    if ledger.get("schema_version") != SCHEMA_VERSION_LEDGER:
        errors.append("Ledger schema_version mismatch")
    if ledger.get("external_rubric_sha256") != EXTERNAL_RUBRIC_SHA256:
        errors.append("Ledger external_rubric_sha256 mismatch")
    rubric_sha = surface_rubric_sha256(root)
    for name, doc in (("Pool", pool), ("Ledger", ledger)):
        if doc.get("surface_rubric_id") != SURFACE_RUBRIC_ID:
            errors.append(f"{name} surface_rubric_id mismatch")
    if ledger.get("surface_rubric_sha256") != rubric_sha:
        errors.append("Ledger surface_rubric_sha256 mismatch")
    records = ledger.get("records")
    if not isinstance(records, list) or ledger.get("record_count") != len(records):
        errors.append("Ledger record_count mismatch")
    l_body = {k: v for k, v in ledger.items() if k != "store_digest"}
    if ledger.get("store_digest") != _canonical_sha256(l_body):
        errors.append("Ledger store_digest mismatch")

    if not records:  # a labeled card keeps the evidence its label answered for
        for cid, sentences in CareerData(root / RESUME_ENGINE_REL).sentences_not_stated(items).items():
            errors.append(f"{cid}: evidence not in today's career data (run {REFRESH_COMMAND}): {sentences[0]!r}")
    errors.extend(_validate_with_repo_graders(items, root))
    errors.extend(
        _verify_with_session_contract(target_pool, target_ledger, item_count=len(items), rubric_sha256=rubric_sha)
    )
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
        "target_mandate": str(card.get("target_mandate") or GENERIC_MANDATE),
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
        mandate = str(target_mandate or GENERIC_MANDATE).strip()
        fields = {
            "target_company": co,
            "target_role": ro,
            "target_mandate": mandate,
            "prompt_text": str(prompt_text or "").strip() or _default_prompt(co, ro, mandate),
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
    *,
    queue_path: Path | str | None = None,
    pool_path: Path | str | None = None,
    repo_root: Path | str | None = None,
    facts: SavedFacts | None = None,
) -> dict[str, Any]:
    """Move queued live samples into the tracked pool (dedupe + renumber) without unbalancing it.

    A sample whose company already has ``MAX_SUMMARIES_PER_COMPANY`` cards, or (with ``facts``) whose
    source facts cannot be shown in full, stays in the queue.
    """
    root = (Path(repo_root) if repo_root else _default_repo_root()).resolve()
    queue = Path(queue_path).resolve() if queue_path else default_live_queue_path(root)
    pool = Path(pool_path).resolve() if pool_path else (root / DEFAULT_POOL_REL).resolve()
    stats = {"promoted": 0, "duplicates": 0, "held": 0}
    if not queue.is_file():
        return {"status": "empty_queue", **stats}

    def _drain(cur: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        queued = [it for it in (cur.get("items") or []) if isinstance(it, Mapping)] if isinstance(cur, Mapping) else []
        held: list[Mapping[str, Any]] = []

        def _merge(pool_cur: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            merged, changed = dict(pool_cur or {}), False
            for item in queued:
                cards = [it for it in merged.get("items") or () if not it.get("is_repeat_anchor")]
                if str(item.get("core_answer_sha256")) in {str(it.get("core_answer_sha256")) for it in cards}:
                    stats["duplicates"] += 1
                    continue
                same = [it for it in cards if _company(it) == _company(item)]
                fields = _with_full_card(item, facts) if facts else _item_fields_from_blind_item(item)
                if fields is None or len(same) >= MAX_SUMMARIES_PER_COMPANY:
                    held.append(item)
                    continue
                load = {part: sum(1 for it in cards if it.get("partition") == part) for part in PARTITIONS}
                part = str(same[0]["partition"]) if same else min(PARTITIONS, key=lambda name: load[name])
                merged, _ = _append_blind_item(merged, item_fields={**fields, "partition": part})
                stats["promoted"] += 1
                changed = True
            return merged, changed

        locked_read_modify_write_json(pool, _merge, indent=2, sort_keys=False)
        stats["held"] = len(held)
        drained = dict(cur) if isinstance(cur, Mapping) else _empty_pool_payload()
        drained.update(items=held, sample_count=len(held), canonical_count=len(held))
        return drained, len(held) != len(queued)

    locked_read_modify_write_json(queue, _drain, indent=2, sort_keys=False)
    return {"status": "promoted", **stats, "pool_path": str(pool), "queue_path": str(queue)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Balance and verify the Executive Summary calibration pool (v3).")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--verify", action="store_true", help="Verify existing v3 pool, v3 ledger, and v2 baselines.")
    action.add_argument(
        "--refresh-evidence",
        action="store_true",
        help="Restate the unlabeled cards' evidence in today's career wording; the cards stay the same.",
    )
    action.add_argument(
        "--rebalance",
        action="store_true",
        help="Rebuild the unlabeled pool from the pool and live queue, capped per company (the queue is only read).",
    )
    action.add_argument(
        "--promote-live-queue",
        action="store_true",
        help="Move queued live samples into the tracked v3 pool up to the per-company cap; the rest stay queued.",
    )
    parser.add_argument("--pool-path", type=Path, default=None, help="Override target v3 pool JSON path.")
    parser.add_argument("--ledger-path", type=Path, default=None, help="Override target v3 human labels ledger path.")
    parser.add_argument("--seed", type=int, default=DEFAULT_PRESENTATION_SEED, help="Deterministic selection seed.")
    args = parser.parse_args(argv)

    root = _default_repo_root()
    for rel in ("resume_graph_engine/src", "."):
        sys.path.insert(0, str((root / rel).resolve()))
    if args.promote_live_queue:
        print(json.dumps(promote_live_queue(pool_path=args.pool_path, repo_root=root, facts=load_saved_facts(root))))
        return 0
    if args.rebalance:
        res = rebalance_pool(
            repo_root=root,
            pool_path=args.pool_path,
            ledger_path=args.ledger_path,
            seed=args.seed,
        )
        print(json.dumps(res))
    if args.refresh_evidence:
        print(json.dumps(refresh_pool_evidence(repo_root=root, pool_path=args.pool_path, ledger_path=args.ledger_path)))
    errs = verify_pool_and_ledger(repo_root=root, pool_path=args.pool_path, ledger_path=args.ledger_path)
    if errs:
        for e in errs:
            print(f"VERIFY_FAIL: {e}", file=sys.stderr)
        return 1
    print("VERIFY_PASS: resume_exec_summary_pool_v3.json & ledger verified cleanly (v2 unchanged).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
