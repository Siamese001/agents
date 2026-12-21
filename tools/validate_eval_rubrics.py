#!/usr/bin/env python3
"""Deterministic evaluator, judge rubric, schema, and holdout dataset validator across all 5 config roots and 323 data files."""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.pr_governance_core.common import bootstrap_shared_venv

bootstrap_shared_venv(REPO_ROOT)

import yaml  # type: ignore  # noqa: E402
from tools._eval_rubrics_helpers import (  # noqa: E402
    CONFIG_ROOTS,
    DATA_ROOTS,
    _DEF_NODES,
    _probe_app_graders,
    _run_live_apps_eval_probes,
    _validate_eval_modules_ast_and_schemas,
)
from tools.hitl_governance import load_approved_provider_models  # noqa: E402
from tools.lint_production_purity import PRODUCTION_DIRECTORIES, check_file_production_purity  # noqa: E402


def _validate_exit_and_domain_rubrics(repo_root: Path) -> tuple[int, list[str]]:
    """Validate exit-eval rubrics and domain rubrics across all 5 configuration roots."""
    violations: list[str] = []
    count = 0

    for rub_rel in ("config/exit_eval_rubrics", "resume_graph_engine/config/exit_eval_rubrics"):
        rubrics_dir = repo_root / rub_rel
        if not rubrics_dir.is_dir():
            continue
        for yf in sorted(rubrics_dir.glob("*.yaml")):
            if yf.name.startswith("_"):
                continue
            count += 1
            rel = str(yf.relative_to(repo_root))
            try:
                doc = yaml.safe_load(yf.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as exc:
                violations.append(f"{rel}: YAML parse error: {exc}")
                continue
            if not isinstance(doc, dict):
                violations.append(f"{rel}: rubric root must be a mapping")
                continue

            if "aggregate_threshold" in doc:
                agg = float(doc["aggregate_threshold"])
                if not (0.0 <= agg <= 1.0):
                    violations.append(f"{rel}: aggregate_threshold {agg} outside [0.0, 1.0]")

            dims = doc.get("dimensions")
            if not isinstance(dims, list) or not dims:
                violations.append(f"{rel}: missing non-empty dimensions list")
                continue

            weight_sum = 0.0
            has_weights = False
            for dim in dims:
                if not isinstance(dim, dict):
                    continue
                dname = str(dim.get("name", "<unnamed>"))
                scale = dim.get("scale")
                if isinstance(scale, list) and len(scale) == 2:
                    lo, hi = float(scale[0]), float(scale[1])
                    if lo < 0.0 or hi > 1.0 or lo >= hi:
                        violations.append(f"{rel}::{dname}: invalid normalized scale {scale} (expected [0.0, 1.0])")
                if "threshold" in dim:
                    thr = float(dim["threshold"])
                    if not (0.0 <= thr <= 1.0):
                        violations.append(f"{rel}::{dname}: threshold {thr} outside [0.0, 1.0]")
                if "weight" in dim:
                    has_weights = True
                    w = float(dim["weight"])
                    if not (0.0 <= w <= 1.0):
                        violations.append(f"{rel}::{dname}: weight {w} outside [0.0, 1.0]")
                    weight_sum += w

            if doc.get("composition") == "weighted" and has_weights and abs(weight_sum - 1.0) > 1e-6:
                violations.append(f"{rel}: weighted dimensions sum to {weight_sum:.4f} != 1.0")

    # Validate outreach_engine/config/rubrics/*.yaml
    outreach_rub_dir = repo_root / "outreach_engine" / "config" / "rubrics"
    if outreach_rub_dir.is_dir():
        for yf in sorted(outreach_rub_dir.glob("*.yaml")):
            count += 1
            rel = str(yf.relative_to(repo_root))
            try:
                doc = yaml.safe_load(yf.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as exc:
                violations.append(f"{rel}: YAML parse error: {exc}")
                continue
            if not isinstance(doc, dict) or not doc.get("rubric_id"):
                violations.append(f"{rel}: missing rubric_id")
                continue
            prev_min = -1.0
            for band in doc.get("score_bands") or []:
                if isinstance(band, dict) and "min_score" in band:
                    ms = float(band["min_score"])
                    if not (0.0 <= ms <= 1.0) or ms < prev_min:
                        violations.append(f"{rel}: invalid or non-monotonic score_bands min_score {ms}")
                    prev_min = ms
            lenses = doc.get("lenses")
            if isinstance(lenses, dict) and lenses:
                wsum = 0.0
                for lname, lcfg in lenses.items():
                    if not isinstance(lcfg, dict):
                        continue
                    w, thr = float(lcfg.get("weight", 0.0)), float(lcfg.get("threshold", 0.0))
                    if not (0.0 <= w <= 1.0) or not (0.0 <= thr <= 1.0):
                        violations.append(f"{rel}::{lname}: lens weight/threshold outside [0.0, 1.0]")
                    wsum += w
                if abs(wsum - 1.0) > 1e-6:
                    violations.append(f"{rel}: outreach lenses weights sum to {wsum:.4f} != 1.0")

    apps_eval_rub_dir = repo_root / "apps_eval" / "rubrics"
    if apps_eval_rub_dir.is_dir():
        for yf in sorted(apps_eval_rub_dir.glob("*.yaml")):
            count += 1
            rel = str(yf.relative_to(repo_root))
            try:
                doc = yaml.safe_load(yf.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as exc:
                violations.append(f"{rel}: YAML parse error: {exc}")
                continue
            if not isinstance(doc, dict) or not isinstance(doc.get("dimensions"), list):
                violations.append(f"{rel}: missing dimensions list")
                continue
            wsum = 0.0
            for dim in doc["dimensions"]:
                if not isinstance(dim, dict):
                    continue
                did, w = str(dim.get("id", "<unnamed>")), float(dim.get("weight", 0.0))
                if not (0.0 <= w <= 1.0):
                    violations.append(f"{rel}::{did}: weight {w} outside [0.0, 1.0]")
                if dim.get("informational_only") is True and w > 0.0:
                    violations.append(f"{rel}::{did}: informational_only dimension must have weight 0.0, got {w}")
                wsum += w
            if abs(wsum - 1.0) > 1e-6:
                violations.append(f"{rel}: rubric dimensions sum to {wsum:.4f} != 1.0")

    res_rub = repo_root / "apps_research" / "config" / "domain_contract" / "eval_rubrics.yaml"
    if res_rub.is_file():
        count += 1
        rel = str(res_rub.relative_to(repo_root))
        try:
            items = yaml.safe_load(res_rub.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            violations.append(f"{rel}: YAML parse error: {exc}")
            items = None
        if not isinstance(items, list) or not items:
            violations.append(f"{rel}: expected non-empty list of eval rubrics")
        else:
            for item in (it for it in items if isinstance(it, dict)):
                rid, wsum = str(item.get("eval_rubric_id", "<unnamed>")), 0.0
                for sdim in (sd for sd in (item.get("score_dimensions") or []) if isinstance(sd, dict)):
                    w, mrs = float(sdim.get("weight", 0.0)), float(sdim.get("min_required_score", 0.0))
                    if not (0.0 <= w <= 1.0) or not (0.0 <= mrs <= 1.0):
                        violations.append(f"{rel}::{rid}: score_dimension weight/min_required_score outside [0.0, 1.0]")
                    wsum += w
                if abs(wsum - 1.0) > 1e-6:
                    violations.append(f"{rel}::{rid}: score_dimensions weights sum to {wsum:.4f} != 1.0")

    return count, violations


def _validate_judge_rubrics_and_profiles(repo_root: Path) -> list[str]:
    """Validate Clean-Slate Judge v3 rubrics, legacy rubric banks, and approved model pins."""
    violations: list[str] = []
    from tools.validate_judge_rubrics_v3 import validate_judge_rubrics_v3

    v3_ok, v3_errs, _ = validate_judge_rubrics_v3(
        repo_root / "config" / "governance" / "judge_rubrics_v3.json",
        repo_root / "config" / "governance" / "external_judge_rubric_v2.json",
    )
    if not v3_ok:
        violations.extend(v3_errs)

    for j_rel in ("config/judges/rubrics.yaml",):
        j_rubric = repo_root / j_rel
        if not j_rubric.is_file():
            continue
        try:
            doc = yaml.safe_load(j_rubric.read_text(encoding="utf-8")) or {}
            for dname, cfg in (doc.get("dimensions") or {}).items():
                if not isinstance(cfg, dict):
                    continue
                smin, smax = float(cfg.get("scale_min", 1)), float(cfg.get("scale_max", 5))
                warn_t, pass_t = float(cfg.get("warn_threshold", smin)), float(cfg.get("pass_threshold", smax))
                ubudget = float(cfg.get("unknown_budget", 0.0))
                if not (smin <= warn_t <= pass_t <= smax):
                    violations.append(f"{j_rel}::{dname}: invalid threshold ordering ({smin} <= {warn_t} <= {pass_t} <= {smax})")
                if not (0.0 <= ubudget <= 1.0):
                    violations.append(f"{j_rel}::{dname}: unknown_budget {ubudget} outside [0.0, 1.0]")
        except (OSError, yaml.YAMLError, ValueError, TypeError) as exc:
            violations.append(f"{j_rel}: failed parsing judge rubrics: {exc}")

    approved = load_approved_provider_models(repo_root)
    if not approved:
        return violations

    prof_path = repo_root / "config" / "provider_profiles.yaml"
    if prof_path.is_file():
        doc = yaml.safe_load(prof_path.read_text(encoding="utf-8")) or {}
        for tier, pmap in (doc.get("judge_models") or {}).items():
            if isinstance(pmap, dict):
                for prov, mid in pmap.items():
                    if str(mid).lower() not in approved:
                        violations.append(f"config/provider_profiles.yaml::judge_models.{tier}.{prov}: unapproved '{mid}'")

    outreach_prof = repo_root / "outreach_engine" / "config" / "provider_profiles.yaml"
    if outreach_prof.is_file():
        from infrastructure.sdks_mcps.drafting_model_ssot import (
            UnapprovedDraftingModelError,
            approved_drafting_model_label,
        )

        odoc = yaml.safe_load(outreach_prof.read_text(encoding="utf-8")) or {}
        for kname, kcfg in (odoc.get("profiles") or {}).items() if isinstance(odoc.get("profiles"), dict) else ():
            if not isinstance(kcfg, dict):
                continue
            omodel = str(kcfg.get("model") or "").strip()
            otransport = str(kcfg.get("transport") or "").strip().lower()
            if otransport == "claude_cli":
                try:
                    approved_drafting_model_label(omodel)
                except UnapprovedDraftingModelError:
                    violations.append(f"outreach_engine/config/provider_profiles.yaml::{kname}: unapproved drafting model '{omodel}'")
            elif "judge" in kname:
                violations.extend(_outreach_judge_violations(repo_root, kname, kcfg))
        for key in ("primary_judge_model", "rubric_panel_judge_model", "second_judge_by_writer_maker"):
            if (odoc.get("ide_cli_judging") or {}).get(key):
                violations.append(
                    f"outreach_engine/config/provider_profiles.yaml::ide_cli_judging.{key}: judge slugs live only in "
                    "the shared OpenAI CLI judge pairing (name pairing roles instead)"
                )

    for rel_p, top_key in (
        ("outreach_engine/config/provider_profiles.yaml", "profiles"),
        ("apps_research/config/domain_contract/provider_profile.company_brief.v1.yaml", "approved_model_lanes"),
    ):
        fp = repo_root / rel_p
        if fp.is_file():
            doc = yaml.safe_load(fp.read_text(encoding="utf-8")) or {}
            for kname, kcfg in (doc.get(top_key) or {}).items() if isinstance(doc.get(top_key), dict) else ():
                if isinstance(kcfg, dict) and kcfg.get("model") and str(kcfg["model"]).lower() not in approved:
                    violations.append(f"{rel_p}::{kname}: unapproved '{kcfg['model']}'")

    apps_eval_rub_dir = repo_root / "apps_eval" / "rubrics"
    if apps_eval_rub_dir.is_dir():
        for yf in sorted(apps_eval_rub_dir.glob("*.yaml")):
            doc = yaml.safe_load(yf.read_text(encoding="utf-8")) or {}
            pin = (doc.get("judge_model_pin") or {}) if isinstance(doc, dict) else {}
            if isinstance(pin, dict) and pin.get("model") and str(pin["model"]).lower() not in approved:
                violations.append(f"{yf.relative_to(repo_root)}::judge_model_pin: unapproved '{pin['model']}'")

    res_jprof = repo_root / "apps_research" / "config" / "domain_contract" / "judge_profile.company_brief.v1.yaml"
    if res_jprof.is_file():
        violations.extend(_research_judge_violations(repo_root, res_jprof))

    return violations


def _outreach_judge_violations(repo_root: Path, kname: str, kcfg: dict[str, Any]) -> list[str]:
    """An outreach judge profile names an OpenAI CLI pairing slot (never a slug) on the OpenAI CLI, outside the
    Claude writer's family."""
    from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing  # noqa: PLC0415
    from infrastructure.sdks_mcps.drafting_model_ssot import (  # noqa: PLC0415
        WRITER_MODEL_FAMILY,
        UnapprovedJudgeModelError,
        assert_openai_cli_judge_model,
    )

    where = f"outreach_engine/config/provider_profiles.yaml::{kname}"
    if kcfg.get("model"):
        return [f"{where}: names model '{kcfg['model']}'; an outreach judge names a pairing_role"]
    if str(kcfg.get("transport") or "").strip().lower() != "openai_cli":
        return [f"{where}: judge must run on the OpenAI CLI (openai_cli), got {kcfg.get('transport')!r}"]
    slot = str(kcfg.get("pairing_role") or "").strip().lower()
    tier = str(kcfg.get("judge_tier") or "standard").strip().lower()
    try:
        pairing = load_openai_cli_judge_pairing(repo_root / "config" / "provider_profiles.yaml")
        pins = {"slot1": lambda: pairing.slot1(tier), "slot2": pairing.slot2, "selector": pairing.selector}
        if slot not in pins:
            return [f"{where}: pairing_role must be one of {sorted(pins)}, got {slot!r}"]
        assert_openai_cli_judge_model(pins[slot]().model, writer_family=WRITER_MODEL_FAMILY, context=where)
    except UnapprovedJudgeModelError as exc:
        return [f"{where}: {exc}"]
    return []


def _research_judge_violations(repo_root: Path, res_jprof: Path) -> list[str]:
    """apps_research judges: an OpenAI CLI pairing slot (never a slug) on the OpenAI CLI, outside the writer's family.

    The brief writer is the drafting lane of the research provider profile; both judges must resolve to
    approved OpenAI CLI models from ``config/provider_profiles.yaml`` under ``repo_root``, on different pairing
    slots (two independent calls; both slots may use the same model, operator decision 12/20/2026).
    """
    from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing  # noqa: PLC0415
    from infrastructure.sdks_mcps.drafting_model_ssot import (  # noqa: PLC0415
        UnapprovedJudgeModelError,
        assert_openai_cli_judge_model,
        model_family,
    )

    rel = res_jprof.relative_to(repo_root)
    violations: list[str] = []
    doc = yaml.safe_load(res_jprof.read_text(encoding="utf-8")) or {}
    prov_path = res_jprof.with_name("provider_profile.company_brief.v1.yaml")
    prov = (yaml.safe_load(prov_path.read_text(encoding="utf-8")) or {}) if prov_path.is_file() else {}
    writer_model = str((((prov.get("approved_model_lanes") or {}).get("primary")) or {}).get("model") or "")
    writer = model_family(writer_model)
    judge_slots: list[str] = []
    for role in ("apps_rg_handoff_judge", "research_brief_judge"):
        row = doc.get(role) if isinstance(doc, dict) else None
        where = f"{rel}::{role}"
        if not isinstance(row, dict):
            violations.append(f"{where}: missing research judge row")
            continue
        if row.get("model"):
            violations.append(f"{where}: names model '{row['model']}'; a research judge names a pairing_role")
        if (row.get("provider"), row.get("provider_key")) != ("openai_cli", "openai_cli"):
            violations.append(f"{where}: judge must run on the OpenAI CLI (openai_cli), got {row.get('provider')!r}")
        slot = str(row.get("pairing_role") or "").strip().lower()
        if slot not in {"slot1", "slot2"}:
            violations.append(f"{where}: pairing_role must be slot1 or slot2, got {slot!r}")
            continue
        try:
            pairing = load_openai_cli_judge_pairing(repo_root / "config" / "provider_profiles.yaml")
            model = pairing.slot1().model if slot == "slot1" else pairing.slot2().model
            assert_openai_cli_judge_model(model, writer_family=writer, context=str(where))
            judge_slots.append(slot)
        except UnapprovedJudgeModelError as exc:
            violations.append(f"{where}: {exc}")
    if len(set(judge_slots)) != len(judge_slots):
        violations.append(f"{rel}: research judges must name different pairing slots, got {judge_slots}")
    return violations


def _validate_markdown_and_text_rubrics(repo_root: Path) -> tuple[int, list[str]]:
    """Discover and validate .md and .txt judge rubrics and system prompts across all config roots."""
    violations: list[str] = []
    seen_files: set[Path] = set()
    scan_roots = (*CONFIG_ROOTS, "resume_graph_engine/src/apps_rg/config")

    for cfg_rel in scan_roots:
        cfg_dir = repo_root / cfg_rel
        if not cfg_dir.is_dir():
            continue
        for fp in sorted(cfg_dir.rglob("*")):
            if not fp.is_file() or fp.suffix.lower() not in (".md", ".txt"):
                continue
            name_low = fp.name.lower()
            if not any(tok in name_low for tok in ("rubric", "judge", "system_prompt")):
                continue
            resolved = fp.resolve()
            if resolved in seen_files:
                continue
            seen_files.add(resolved)
            rel = fp.relative_to(repo_root).as_posix()
            try:
                raw_text = fp.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                violations.append(f"{rel}: unreadable markdown/text rubric ({exc})")
                continue
            if not raw_text.strip():
                violations.append(f"{rel}: empty markdown/text rubric")
                continue
            if "llm_judge_rubric" in name_low:
                for req_verdict in ("SAFE", "UNSAFE_DIFFERENT_INTENT", "UNSAFE_POLICY_DRIFT", "UNCERTAIN"):
                    if req_verdict not in raw_text:
                        violations.append(f"{rel}: missing required judge verdict class '{req_verdict}'")
                if "0.0" not in raw_text or "1.0" not in raw_text:
                    violations.append(f"{rel}: missing [0.0, 1.0] confidence range specification")
            elif name_low == "executive_positioning_rubric.txt":
                if "Score 0.85" not in raw_text or "Score 0.00" not in raw_text:
                    violations.append(f"{rel}: missing normalized [0.00, 1.00] score bands")

    canon_md = repo_root / "config" / "certification" / "llm_judge_rubric.md"
    mirror_md = repo_root / "resume_graph_engine" / "config" / "certification" / "llm_judge_rubric.md"
    if canon_md.is_file() and mirror_md.is_file():
        if canon_md.read_text(encoding="utf-8") != mirror_md.read_text(encoding="utf-8"):
            violations.append(
                "resume_graph_engine/config/certification/llm_judge_rubric.md: diverges from canonical config/certification/llm_judge_rubric.md"
            )

    return len(seen_files), violations


_RUNTIME_CACHE_DIR_PARTS: frozenset[str] = frozenset({"cache", "triage", "__pycache__", ".pytest_cache", ".ruff_cache"})
# `.mutex` = permanent zero-byte atomic_concurrency sentinels (gitignored, never unlinked), same class as `.lock`.
_RUNTIME_BINARY_SIDE_SUFFIXES: tuple[str, ...] = (
    "-wal",
    "-shm",
    "-journal",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".bin",
    ".lock",
    ".mutex",
)


def _validate_data_holdout_surface(repo_root: Path) -> tuple[int, dict[str, int], list[str]]:
    """Validate structural integrity across all 3 data roots (`data`, `outreach_engine/data`, `resume_graph_engine/data`)."""
    violations, file_count, counts_by_root = [], 0, {}
    resolved_repo = repo_root.resolve()
    for d_rel in DATA_ROOTS:
        data_dir = repo_root / d_rel
        if not data_dir.is_dir():
            continue
        root_count = 0
        for fp in sorted(data_dir.rglob("*")):
            if fp.is_dir() and not fp.is_symlink():
                continue
            rel_parts = fp.relative_to(data_dir).parts
            if any(p in _RUNTIME_CACHE_DIR_PARTS for p in rel_parts[:-1]) or fp.name.endswith(_RUNTIME_BINARY_SIDE_SUFFIXES):
                continue
            if fp.is_symlink():
                rel_sym = str(fp.relative_to(repo_root))
                if not fp.exists() or not fp.is_file():
                    violations.append(f"{rel_sym}: broken dataset symlink")
                    continue
                if not fp.resolve().is_relative_to(resolved_repo):
                    violations.append(f"{rel_sym}: dataset symlink escapes repository root")
                    continue
            elif not fp.is_file():
                continue
            file_count += 1
            root_count += 1
            if fp.name == ".gitkeep":
                continue
            rel = str(fp.relative_to(repo_root))
            if fp.stat().st_size == 0:
                violations.append(f"{rel}: empty benchmark/holdout data file")
                continue
            try:
                if fp.suffix == ".json":
                    json.loads(fp.read_text(encoding="utf-8"))
                elif fp.suffix == ".jsonl":
                    jsonl_rows = 0
                    for line in fp.read_text(encoding="utf-8").splitlines():
                        if line.strip():
                            json.loads(line)
                            jsonl_rows += 1
                    if (
                        "outreach_engine/data/evals/holdout/" in rel.replace("\\", "/")
                        or fp.name == "outreach_holdout_corpus.v1.jsonl"
                    ) and jsonl_rows < 50:
                        violations.append(
                            f"{rel}: outreach holdout JSONL has {jsonl_rows} rows (< 50 required)"
                        )
                elif fp.suffix == ".csv":
                    csv_rows = [
                        row
                        for row in csv.reader(fp.read_text(encoding="utf-8").splitlines())
                        if any(cell.strip() for cell in row)
                    ]
                    data_rows = max(0, len(csv_rows) - 1)
                    if (
                        "outreach_engine/data/evals/holdout/" in rel.replace("\\", "/")
                        and fp.name != "human_labels.outreach_quality.v1.csv"
                        and data_rows < 50
                    ):
                        violations.append(
                            f"{rel}: outreach holdout CSV has {data_rows} data rows (< 50 required)"
                        )
                elif fp.suffix in (".yaml", ".yml"):
                    yaml.safe_load(fp.read_text(encoding="utf-8"))
                elif fp.suffix.lower() in (".md", ".txt", ".jinja", ".j2"):
                    txt_payload = fp.read_text(encoding="utf-8")
                    if not txt_payload.strip():
                        violations.append(f"{rel}: whitespace-only markdown/text dataset file")
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, yaml.YAMLError, csv.Error) as exc:
                violations.append(f"{rel}: malformed dataset payload ({exc})")
        counts_by_root[d_rel] = root_count
    lic_holdout_dir = repo_root / "outreach_engine" / "data" / "evals" / "holdout"
    if lic_holdout_dir.is_dir():
        if not (lic_holdout_dir / "outreach_holdout_corpus.v1.jsonl").is_file():
            violations.append(
                "outreach_engine/data/evals/holdout/outreach_holdout_corpus.v1.jsonl: missing holdout corpus"
            )
        if not list(lic_holdout_dir.glob("*.csv")):
            violations.append(
                "outreach_engine/data/evals/holdout/*.csv: missing holdout CSV files"
            )
        hl_csv = lic_holdout_dir / "human_labels.outreach_quality.v1.csv"
        if hl_csv.is_file():
            from apps_eval.construct_validity import check_human_label_file_validity

            for v in check_human_label_file_validity(hl_csv):
                violations.append(f"outreach_engine/data/evals/holdout/{hl_csv.name}: {v['message']}")
    cal_dir = repo_root / "data" / "judge_calibration"
    if cal_dir.is_dir():
        from apps_eval.construct_validity import check_human_label_file_validity

        for ledger_fp in sorted(cal_dir.glob("*_human_gold.v1.jsonl")):
            for v in check_human_label_file_validity(ledger_fp):
                violations.append(f"data/judge_calibration/{ledger_fp.name}: {v['message']}")
    violations.extend(_check_git_ignored_holdout_files(repo_root))
    return file_count, counts_by_root, violations


# Derived QRELS candidate pools: regenerated by the QRELS builder and >100 MB (over GitHub's per-file limit),
# so they are gitignored on purpose and seeded into worktrees (pr_governance WORKTREE_RUNTIME_DATA).
_LOCAL_ONLY_DERIVED_DATA: frozenset[str] = frozenset({
    "data/qrels/qrels_authentic_candidate_pool.v1.json",
    "data/qrels/resume_qrels_authentic_candidate_pool.v1.json",
})


def _check_git_ignored_holdout_files(repo_root: Path) -> list[str]:
    """Fail closed if any holdout/benchmark data file on disk is git-ignored and untracked."""
    if not (repo_root / ".git").exists():
        return []
    candidates: list[str] = []
    for d_rel in DATA_ROOTS:
        data_dir = repo_root / d_rel
        if not data_dir.is_dir():
            continue
        for fp in sorted(data_dir.rglob("*")):
            if not fp.is_file() or fp.is_symlink() or fp.name == ".gitkeep":
                continue
            rel_parts = fp.relative_to(data_dir).parts
            if any(p in _RUNTIME_CACHE_DIR_PARTS for p in rel_parts[:-1]) or fp.name.endswith(_RUNTIME_BINARY_SIDE_SUFFIXES):
                continue
            rel_p = fp.relative_to(repo_root).as_posix()
            if rel_p in _LOCAL_ONLY_DERIVED_DATA:
                continue
            candidates.append(rel_p)
    if not candidates:
        return []
    try:
        ig_proc = subprocess.run(
            ["git", "-C", str(repo_root), "check-ignore", "--", *candidates],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        ignored = [ln.strip() for ln in ig_proc.stdout.splitlines() if ln.strip()]
        if not ignored:
            return []
        tr_proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "--", *ignored],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        tracked = {ln.strip() for ln in tr_proc.stdout.splitlines() if ln.strip()}
        return [
            f"{rel_p}: holdout/benchmark data file is git-ignored and untracked"
            for rel_p in ignored
            if rel_p not in tracked
        ]
    except (OSError, subprocess.SubprocessError):
        return []


def _validate_eval_harness_flywheel_health(repo_root: Path) -> list[str]:
    """Pillar 7: verify apps_eval named baselines, non-empty holdouts, triage packets, and calibration health."""
    violations: list[str] = []
    suites_path = repo_root / "apps_eval" / "registry" / "suites.yaml"
    if suites_path.is_file():
        try:
            suites_doc = json.loads(suites_path.read_text(encoding="utf-8"))
            suites = suites_doc.get("suites") or {}
            for holdout_id in ("apps_rg.holdout.resume_generation", "apps_lic.holdout.outreach_message"):
                sc = (suites.get(holdout_id) or {}).get("scenarios") or []
                if not sc:
                    violations.append(f"apps_eval/registry/suites.yaml: {holdout_id} has 0 holdout scenarios")
        except (OSError, json.JSONDecodeError) as exc:
            violations.append(f"apps_eval/registry/suites.yaml: parse error: {exc}")

    baselines_dir = repo_root / "apps_eval" / "baselines"
    try:
        from apps_eval.bootstrap_baselines import verify_named_baselines

        bres = verify_named_baselines(baseline_dir=baselines_dir)
        for missing_s in bres.get("missing") or []:
            violations.append(f"apps_eval/baselines: missing named baseline for {missing_s}")
        for inv in bres.get("invalid") or []:
            violations.append(f"apps_eval/baselines: invalid baseline {inv}")
    except (ImportError, OSError, ValueError) as exc:
        violations.append(f"apps_eval/baselines: verification error: {exc}")

    triage_dir = repo_root / "data" / "eval" / "triage"
    if triage_dir.is_dir():
        for pkt_path in sorted(triage_dir.rglob("*.json")):
            try:
                pkt = json.loads(pkt_path.read_text(encoding="utf-8"))
                if not isinstance(pkt, dict) or not pkt.get("candidate_id") or not pkt.get("app_id"):
                    violations.append(f"{pkt_path.relative_to(repo_root)}: malformed triage packet")
            except (OSError, json.JSONDecodeError) as exc:
                violations.append(f"{pkt_path.relative_to(repo_root)}: invalid triage JSON: {exc}")

    cal_path = repo_root / "artifacts" / "learning" / "judge_calibration_history.json"
    if cal_path.is_file():
        try:
            cal = json.loads(cal_path.read_text(encoding="utf-8"))
            dsum = cal.get("drift_summary") or {}
            for crit in ("g6_cohens_kappa", "g6_spearman_rho", "g6_clean_fpr", "g6_defect_tpr"):
                if isinstance(dsum.get(crit), dict) and dsum[crit].get("hard_floor_breach"):
                    violations.append(
                        f"artifacts/learning/judge_calibration_history.json: unresolved hard calibration breach on {crit}"
                    )
        except (OSError, json.JSONDecodeError) as exc:
            violations.append(f"artifacts/learning/judge_calibration_history.json: invalid JSON: {exc}")

    qrels_rubric_path = repo_root / "config" / "governance" / "external_qrels_rubric_v1.json"
    if qrels_rubric_path.is_file():
        try:
            from apps_eval.qrels.qrels_rubric_contract import load_and_verify_qrels_rubric

            load_and_verify_qrels_rubric(qrels_rubric_path)
        except (ImportError, OSError, ValueError, json.JSONDecodeError) as exc:
            violations.append(f"config/governance/external_qrels_rubric_v1.json: {exc}")

    return violations


def validate_eval_rubrics(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Audits evaluation modules, schemas, live graders, rubrics, judge profiles, holdouts, and purity."""
    root = repo_root.resolve()
    violations: list[str] = []

    if not (root / "tests").is_dir():
        violations.append("Missing mandatory tests/ directory for evaluation verification.")

    eval_mod_count, schema_count, mod_errs = _validate_eval_modules_ast_and_schemas(root)
    violations.extend(mod_errs)
    violations.extend(_run_live_apps_eval_probes(root))

    exit_rubric_count, rubric_errs = _validate_exit_and_domain_rubrics(root)
    violations.extend(rubric_errs)
    violations.extend(_validate_judge_rubrics_and_profiles(root))
    md_txt_rubric_count, md_txt_errs = _validate_markdown_and_text_rubrics(root)
    violations.extend(md_txt_errs)

    data_file_count, data_counts_by_root, data_errs = _validate_data_holdout_surface(root)
    violations.extend(data_errs)
    violations.extend(_validate_eval_harness_flywheel_health(root))

    purity_errs: list[str] = []
    for prod_dir in PRODUCTION_DIRECTORIES:
        d = root / prod_dir
        if d.exists():
            for py in sorted(d.rglob("*.py")):
                for lineno, cat, msg in check_file_production_purity(py, root):
                    purity_errs.append(f"{py.relative_to(root)}:{lineno}: [{cat}] {msg}")
    violations.extend(purity_errs)

    is_clean = len(violations) == 0
    return {
        "status": "PASS" if is_clean else "FAIL", "is_clean": is_clean,
        "config_roots_audited": [r for r in CONFIG_ROOTS if (root / r).is_dir()],
        "eval_module_count": eval_mod_count, "validated_schema_count": schema_count,
        "exit_rubric_count": exit_rubric_count, "markdown_text_rubric_count": md_txt_rubric_count,
        "data_file_count": data_file_count,
        "data_counts_by_root": data_counts_by_root, "purity_violation_count": len(purity_errs),
        "violations": violations,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Agents evaluation rubrics, judge bounds, and holdout data.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rep = validate_eval_rubrics(args.repo_root.resolve())
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"[{rep['status']}] Validated {rep['eval_module_count']} eval modules, {rep['validated_schema_count']} schemas, {rep['exit_rubric_count']} rubrics, and {rep['data_file_count']} data files ({len(rep['violations'])} violations).")
    return 0 if rep["is_clean"] else 1


__all__ = [
    "CONFIG_ROOTS",
    "DATA_ROOTS",
    "_DEF_NODES",
    "_probe_app_graders",
    "_run_live_apps_eval_probes",
    "_validate_data_holdout_surface",
    "_validate_eval_modules_ast_and_schemas",
    "_validate_exit_and_domain_rubrics",
    "_validate_judge_rubrics_and_profiles",
    "_validate_markdown_and_text_rubrics",
    "main",
    "validate_eval_rubrics",
]


if __name__ == "__main__":
    from tools.bounded_execution import install_stack_dump_handler  # R-TRIAGE: SIGUSR1 dumps all stacks

    install_stack_dump_handler()
    sys.exit(main())
