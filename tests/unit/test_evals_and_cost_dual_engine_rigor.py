"""Unit tests for Wave 4 symmetric Evals/Judge and dual-engine Cost/Token probes."""

from __future__ import annotations

from pathlib import Path
import subprocess

from tools.cost_token_budget_auditor import run_eight_pillar_cost_token_audit
from tools.validate_eval_rubrics import (
    CONFIG_ROOTS,
    DATA_ROOTS,
    _LOCAL_ONLY_DERIVED_DATA,
    _RUNTIME_BINARY_SIDE_SUFFIXES,
    _RUNTIME_CACHE_DIR_PARTS,
    _check_git_ignored_holdout_files,
    validate_eval_rubrics,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_validate_eval_rubrics_covers_all_five_config_roots_and_every_data_file() -> None:
    rep = validate_eval_rubrics(REPO_ROOT)
    assert rep["is_clean"] is True, rep["violations"]
    assert rep["config_roots_audited"] == list(CONFIG_ROOTS)
    # Every tracked data file is audited, plus the known local-only pools when this checkout has them.
    counts = rep["data_counts_by_root"]
    assert set(counts) == {"data", "outreach_engine/data", "resume_graph_engine/data"}
    for data_root, audited in counts.items():
        listing = subprocess.run(
            ["git", "ls-files", "--", data_root], cwd=REPO_ROOT, capture_output=True, text=True, timeout=30, check=True
        ).stdout.splitlines()
        tracked = [
            f for f in listing
            if not (set(Path(f).parts[:-1]) & _RUNTIME_CACHE_DIR_PARTS) and not f.endswith(_RUNTIME_BINARY_SIDE_SUFFIXES)
        ]
        local_only = [f for f in _LOCAL_ONLY_DERIVED_DATA if f.startswith(f"{data_root}/") and (REPO_ROOT / f).is_file()]
        assert tracked and audited == len(set(tracked) | set(local_only)), data_root
    assert rep["data_file_count"] == sum(counts.values()) >= 326
    assert rep["eval_module_count"] >= 250
    assert rep["validated_schema_count"] >= 30


def test_validate_eval_rubrics_fails_closed_on_subsystem_data_and_rubric_defects(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    for droot in DATA_ROOTS:
        (tmp_path / droot).mkdir(parents=True)

    # 1. Malformed dataset inside outreach_engine/data and empty dataset in resume_graph_engine/data
    (tmp_path / "outreach_engine" / "data" / "broken.json").write_text("{not-json", encoding="utf-8")
    (tmp_path / "resume_graph_engine" / "data" / "empty.jsonl").write_text("", encoding="utf-8")

    # 2. Empty judge module without 'eval' in its filename inside outreach_engine/src
    judge_py = tmp_path / "outreach_engine" / "src" / "apps_lic" / "domain" / "broken_judge.py"
    judge_py.parent.mkdir(parents=True)
    judge_py.write_text("# comment only judge file\n", encoding="utf-8")

    # 3. Broken outreach lens weight sum and broken apps_eval informational_only weight
    lic_rub = tmp_path / "outreach_engine" / "config" / "rubrics"
    lic_rub.mkdir(parents=True)
    (lic_rub / "bad_outreach.yaml").write_text(
        "rubric_id: bad_outreach\n"
        "lenses:\n"
        "  l1: {weight: 0.6, threshold: 0.7}\n"
        "  l2: {weight: 0.6, threshold: 0.7}\n",
        encoding="utf-8",
    )

    eval_rub = tmp_path / "apps_eval" / "rubrics"
    eval_rub.mkdir(parents=True)
    (eval_rub / "bad_app_eval.yaml").write_text(
        "rubric_id: bad_app_eval\n"
        "dimensions:\n"
        "  - id: core_fit\n"
        "    weight: 0.8\n"
        "  - id: advisory_tell\n"
        "    weight: 0.2\n"
        "    informational_only: true\n",
        encoding="utf-8",
    )

    res_rub = tmp_path / "apps_research" / "config" / "domain_contract"
    res_rub.mkdir(parents=True)
    (res_rub / "eval_rubrics.yaml").write_text(
        "- eval_rubric_id: aer_bad\n"
        "  score_dimensions:\n"
        "    - dimension_id: d1\n"
        "      weight: 0.9\n"
        "      min_required_score: 0.8\n"
        "    - dimension_id: d2\n"
        "      weight: 0.3\n"
        "      min_required_score: 0.8\n",
        encoding="utf-8",
    )

    rep = validate_eval_rubrics(tmp_path)
    assert rep["is_clean"] is False
    vtext = "\n".join(rep["violations"])
    assert "outreach_engine/data/broken.json" in vtext
    assert "resume_graph_engine/data/empty.jsonl" in vtext
    assert "broken_judge.py" in vtext
    assert "outreach lenses weights sum to 1.2000 != 1.0" in vtext
    assert "informational_only dimension must have weight 0.0" in vtext
    assert "score_dimensions weights sum to 1.2000 != 1.0" in vtext


def test_cost_token_budget_auditor_verifies_outreach_repair_governor_and_inline_hygiene() -> None:
    report = run_eight_pillar_cost_token_audit(REPO_ROOT)
    assert report["is_clean"] is True, report["pillars"]
    assert report["pillars_passing"] == 8
    assert report["roi_benchmark"]["roi_multiple"] >= 2.5

    p5 = next(p for p in report["pillars"] if p["pillar"].startswith("5_"))
    assert p5["status"] == "PASS"
    assert p5["live_metrics"]["outreach_prompt_templates_verified"] >= 8
    assert p5["live_metrics"]["outreach_repair_verified"] is True

    p7 = next(p for p in report["pillars"] if p["pillar"].startswith("7_"))
    assert p7["status"] == "PASS"
    assert p7["gaps"] == []


def test_check_git_ignored_holdout_files_catches_untracked_ignored_jsonl(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True, timeout=10)
    (tmp_path / ".gitignore").write_text("*.jsonl\n", encoding="utf-8")
    holdout_dir = tmp_path / "outreach_engine" / "data" / "evals" / "holdout"
    holdout_dir.mkdir(parents=True)
    ignored_file = holdout_dir / "untracked_holdout.jsonl"
    ignored_file.write_text('{"item_id": "lic_holdout_001"}\n', encoding="utf-8")

    errs = _check_git_ignored_holdout_files(tmp_path)
    assert any("untracked_holdout.jsonl: holdout/benchmark data file is git-ignored" in e for e in errs)



def test_ignored_qrels_candidate_pools_are_exempt_but_other_ignored_data_is_not(tmp_path: Path) -> None:
    """The two >100 MB derived QRELS pools are local-only on purpose; any other ignored data still fails."""
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True, timeout=10)
    (tmp_path / ".gitignore").write_text("data/qrels/*_pool.v1.json\ndata/qrels/*.ignored.json\n", encoding="utf-8")
    qrels = tmp_path / "data" / "qrels"
    qrels.mkdir(parents=True)
    for name in ("qrels_authentic_candidate_pool.v1.json", "resume_qrels_authentic_candidate_pool.v1.json"):
        (qrels / name).write_text("{}\n", encoding="utf-8")
    (qrels / "holdout.ignored.json").write_text("{}\n", encoding="utf-8")

    errs = _check_git_ignored_holdout_files(tmp_path)
    assert errs == ["data/qrels/holdout.ignored.json: holdout/benchmark data file is git-ignored and untracked"], errs
