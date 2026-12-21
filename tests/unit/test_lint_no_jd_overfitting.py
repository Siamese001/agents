"""Unit and bilateral recall-precision tests for tools/lint_no_jd_overfitting.py."""

from __future__ import annotations

from pathlib import Path

from tools.lint_no_jd_overfitting import (
    check_file_no_jd_overfitting,
    collect_production_files,
    scan_files,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_detects_hardcoded_company_branch_in_production_module(tmp_path: Path) -> None:
    prod_file = tmp_path / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "bad_allocator.py"
    prod_file.parent.mkdir(parents=True)
    prod_file.write_text(
        "def allocate(jd_text: str) -> str:\n"
        "    if 'truist' in jd_text.lower():\n"
        "        return 'banking_override'\n"
        "    return 'default'\n",
        encoding="utf-8",
    )
    hits = check_file_no_jd_overfitting(prod_file, tmp_path)
    assert len(hits) == 1
    assert hits[0]["code"] == "JD_COMPANY_OVERFITTING_BRANCH"
    assert hits[0]["token"] == "truist"


def test_bilateral_precision_clean_role_profile_has_zero_hits(tmp_path: Path) -> None:
    clean_file = tmp_path / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "clean_allocator.py"
    clean_file.parent.mkdir(parents=True)
    clean_file.write_text(
        "def allocate(role_profile: str) -> str:\n"
        "    if role_profile == 'svp_agentic_engineering':\n"
        "        return 'career_band_core'\n"
        "    return 'balanced'\n",
        encoding="utf-8",
    )
    hits = check_file_no_jd_overfitting(clean_file, tmp_path)
    assert hits == []


def test_targeting_config_and_tests_are_allowlisted(tmp_path: Path) -> None:
    cfg_file = tmp_path / "resume_graph_engine" / "src" / "apps_rg" / "config" / "targeting" / "loader.py"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text("def pick(name):\n    return name == 'truist'\n", encoding="utf-8")
    assert check_file_no_jd_overfitting(cfg_file, tmp_path) == []


def test_repository_passes_with_baseline_ratchet() -> None:
    files = collect_production_files(REPO_ROOT)
    report = scan_files(files, REPO_ROOT, use_baseline=True)
    assert report["status"] == "PASS", f"Unbaselined overfitting violations: {report['violations']}"
    assert report["unbaselined_count"] == 0


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_flags_literal_money_and_percent_figures_in_agent_code(tmp_path: Path) -> None:
    """A lane theme with a candidate figure written in an agent's code is caught (the thesis-agent defect)."""
    agent = _write(
        tmp_path / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "reasoning" / "ThemeAgent.py",
        "def themes() -> dict:\n"
        "    return {'lane_a': ['Platform commercialization ($22M IP, 20% margin expansion)']}\n",
    )
    hits = check_file_no_jd_overfitting(agent, tmp_path)
    assert {(h["code"], h["token"]) for h in hits} == {
        ("AGENT_CODE_LITERAL_FIGURE", "$22M"),
        ("AGENT_CODE_LITERAL_FIGURE", "20%"),
    }
    assert scan_files([agent], tmp_path, use_baseline=False)["status"] == "FAIL"


def test_flags_figures_in_any_reasoning_module_and_agent_module(tmp_path: Path) -> None:
    reasoning = _write(
        tmp_path / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "reasoning" / "planner.py",
        "ANCHOR = f'Delivered $3,500,000 in savings for {1}'\n",
    )
    agent = _write(
        tmp_path / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "sections" / "RepairAgent.py",
        "HINT = 'scaled revenue to $1.5 billion'\n",
    )
    assert [h["token"] for h in check_file_no_jd_overfitting(reasoning, tmp_path)] == ["$3,500,000"]
    assert [h["token"] for h in check_file_no_jd_overfitting(agent, tmp_path)] == ["$1.5 billion"]


def test_figure_rule_spares_docstrings_non_agent_code_and_figure_free_literals(tmp_path: Path) -> None:
    agent = _write(
        tmp_path / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "reasoning" / "CleanAgent.py",
        '"""Module doc may cite an incident such as $22M or 20% for context."""\n'
        "def label(theme: str, share: float) -> str:\n"
        '    """Function doc: 20% is fine here."""\n'
        "    return f'{theme} ({share:.0%}) %d%%' + 'Version 2 of 3'\n",
    )
    validator = _write(
        tmp_path / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "validators" / "held.py",
        "HELD = ('$15M', '30%')\n",
    )
    assert check_file_no_jd_overfitting(agent, tmp_path) == []
    assert check_file_no_jd_overfitting(validator, tmp_path) == []


def test_live_thesis_agent_carries_no_literal_figure() -> None:
    agent = REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "reasoning" / "CareerThesisAlignmentAgent.py"
    assert check_file_no_jd_overfitting(agent, REPO_ROOT) == []
