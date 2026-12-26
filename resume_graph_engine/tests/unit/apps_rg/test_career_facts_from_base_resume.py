"""The engine reads the candidate's employment identity from the base résumé, never from a restatement.

Operator rulings (12/20/2026) the base résumé already states and the engine must follow:
Unify Consulting ended (no "to present"); the IBM title is the base résumé's; Ernst & Young and
the early-career roles are one combined entry.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from apps_rg.repository_layout import apps_rg_package_root
from apps_rg.runtime.base_resume_employment import (
    BaseResumeEmploymentError,
    base_resume_employment,
    employment_header,
    employment_identity,
    employment_node_id,
    employment_time_window,
)

REPO = Path(__file__).resolve().parents[3]
APP_ROOT = apps_rg_package_root(REPO)
BASE_RESUME = APP_ROOT / "resume" / "base" / "amit_ayer_base_resume_v1.json"
FACT_INVENTORY = APP_ROOT / "fact_inventory"
TEMPLATES = APP_ROOT / "prompt_assembly" / "templates"


def _base_rows() -> dict[str, dict]:
    doc = json.loads(BASE_RESUME.read_text(encoding="utf-8"))
    return {str(e["fact_id"]): e for e in doc["facts"]["employment"]}


def _window(row: dict) -> str:
    end = "present" if row.get("is_current") else row["end_date"]
    return f"{row['start_date']} to {end}"


def test_helper_returns_the_base_resume_rows_verbatim() -> None:
    rows = _base_rows()
    assert [r["fact_id"] for r in base_resume_employment()] == list(rows)
    for fact_id, row in rows.items():
        ident = employment_identity(fact_id)
        assert ident == employment_identity(employment_node_id(fact_id))
        for field in ("employer", "title", "location", "start_date", "end_date", "is_current"):
            assert ident[field] == row[field]
        assert employment_time_window(fact_id) == _window(row)
        header = employment_header(fact_id)
        assert header["title"] == row["title"] and header["employer"] == row["employer"]


def test_unknown_employment_id_fails_closed() -> None:
    with pytest.raises(BaseResumeEmploymentError):
        employment_identity("exp_not_in_base_001")


def test_unify_window_is_the_base_resume_window_not_present() -> None:
    row = _base_rows()["exp_unify_001"]
    assert row["is_current"] is False and row["end_date"] != "present"
    assert employment_time_window("employment_exp_unify_001") == _window(row)
    assert not employment_time_window("employment_exp_unify_001").endswith("present")


@pytest.mark.parametrize("employer", ["unify", "ibm", "slalom", "insurtech", "ey", "early_career"])
def test_role_episode_bundle_files_restate_no_dates(employer: str) -> None:
    doc = json.loads((FACT_INVENTORY / f"{employer}_role_episode_bundles.json").read_text(encoding="utf-8"))
    assert "time_window" not in doc
    assert all("time_window" not in b for b in doc["bundles"])
    employment_identity(doc["employer_node_id"])  # the bundle file names a base-resume entry


@pytest.mark.parametrize(
    "section_id,builder",
    [
        ("unify_bullets", "apps_rg.runtime.sections.unify_role_episode_evidence"),
        ("ibm_bullets", "apps_rg.runtime.sections.ibm_role_episode_evidence"),
    ],
)
def test_role_episode_evidence_stamps_the_base_resume_window(section_id: str, builder: str) -> None:
    import importlib

    mod = importlib.import_module(builder)
    packet_fn = next(
        getattr(mod, name)
        for name in dir(mod)
        if name.startswith("build_") and name.endswith("_role_episode_section_packet")
    )
    packet = packet_fn(section_id)
    assert packet["time_window"] == employment_time_window(packet["employer_node_id"])
    for record in packet["role_episode_bundles"]:
        assert record["time_window"] == packet["time_window"]


def test_c0_fact_anchor_employment_rows_are_the_base_resume_rows() -> None:
    from apps_rg.runtime.c0.c0_fact_anchor import _load_full_judge_evidence_corpora

    employment = _load_full_judge_evidence_corpora(str(REPO))["employment_by_id"]
    for fact_id, row in _base_rows().items():
        anchored = employment[fact_id]
        assert "time_window" not in anchored
        for field in ("employer", "title", "start_date", "end_date", "is_current"):
            assert anchored[field] == row[field]


@pytest.mark.parametrize(
    "template",
    [
        "unify_bullet_tailor_v1.yaml",
        "unify_position_narrative_v1.yaml",
        "ibm_bullet_tailor_v1.yaml",
        "ibm_position_narrative_v1.yaml",
    ],
)
def test_template_role_headers_name_the_base_resume_field_and_restate_no_value(template: str) -> None:
    doc = yaml.safe_load((TEMPLATES / template).read_text(encoding="utf-8"))
    fields = doc["role_header_fields"]
    assert set(fields) == {"company", "location", "historical_title", "dates"}
    for spec in fields.values():
        assert "value" not in spec
        assert str(spec["source"]).startswith("canonical_json.employment[")


def test_prompt_authority_stub_headers_are_the_base_resume_headers() -> None:
    from apps_rg.runtime.sections.section_prompt_authority_ssot import _legacy_i0_stub

    assert _legacy_i0_stub("unify_bullets")["unify_header"] == employment_header("exp_unify_001")
    assert _legacy_i0_stub("unify_narrative")["unify_header"] == employment_header("exp_unify_001")
    assert _legacy_i0_stub("ibm_bullets")["ibm_header"] == employment_header("exp_ibm_001")


def test_ibm_title_is_the_base_resume_title_everywhere_it_is_rendered() -> None:
    from apps_rg.runtime.base_resume_employment import role_episode_bundle_title
    from apps_rg.runtime.sections.ibm_role_episode_evidence import build_ibm_role_episode_section_packet

    title = _base_rows()["exp_ibm_001"]["title"]
    doc = json.loads((FACT_INVENTORY / "ibm_role_episode_bundles.json").read_text(encoding="utf-8"))
    assert all("title" not in b for b in doc["bundles"])  # the bundle file restates no title
    assert {role_episode_bundle_title(b) for b in doc["bundles"]} == {title}
    packet = build_ibm_role_episode_section_packet("ibm_bullets")
    assert {r["title"] for r in packet["role_episode_bundles"]} == {title}
    for name in ("ibm_bullet_tailor_v1.yaml", "ibm_position_narrative_v1.yaml"):
        assert "Lead Client Partner operating remit" not in (TEMPLATES / name).read_text(encoding="utf-8")


def test_bundle_without_title_and_unknown_employer_fails_closed() -> None:
    from apps_rg.runtime.base_resume_employment import role_episode_bundle_title

    assert role_episode_bundle_title({"title": "Own role label", "employer_node_id": "x"}) == "Own role label"
    with pytest.raises(BaseResumeEmploymentError):
        role_episode_bundle_title({"employer_node_id": "employment_exp_not_in_base_001"})


# Ruling 3 (12/20/2026): Ernst & Young and the early-career roles are ONE combined base-resume entry.


def test_ernst_and_young_is_not_a_separate_base_resume_job() -> None:
    rows = _base_rows()
    assert "exp_ey_001" not in rows
    combined = rows["exp_early_career_001"]
    assert combined["employer"].startswith("Ernst & Young")
    with pytest.raises(BaseResumeEmploymentError):
        employment_identity("employment_exp_ey_001")


def test_ey_role_episodes_bind_to_the_combined_early_career_entry() -> None:
    doc = json.loads((FACT_INVENTORY / "ey_role_episode_bundles.json").read_text(encoding="utf-8"))
    assert doc["employer_node_id"] == employment_node_id("exp_early_career_001")
    for bundle in doc["bundles"]:
        assert bundle["employer_node_id"] == employment_node_id("exp_early_career_001")
        assert "exp_ey_001" not in bundle["linked_source_fact_ids"]
        assert "exp_early_career_001" in bundle["linked_source_fact_ids"]


def test_skills_ledger_has_one_employment_node_per_base_resume_entry() -> None:
    from apps_rg.fact_inventory.master_skills_arsenal_ledger import (
        default_arsenal_ledger_path,
        load_master_skills_arsenal_ledger,
    )

    ledger = load_master_skills_arsenal_ledger(path=default_arsenal_ledger_path(REPO))
    employment = {
        n["node_id"]: n for n in ledger["graph_nodes"] if n.get("node_type") == "employment"
    }
    assert set(employment) == {employment_node_id(fid) for fid in _base_rows()}
    for fid, row in _base_rows().items():
        node = employment[employment_node_id(fid)]
        for field in ("employer", "start_date", "end_date"):
            assert node[field] == row[field], (fid, field)
        assert node["title"] == row["title"], fid
        assert node["label"] == f"{row['employer']} — {row['title']}", fid
    edge_ends = {
        e[k] for e in ledger["graph_edges"] for k in ("source_node_id", "target_node_id")
    }
    assert "employment_exp_ey_001" not in edge_ends


def test_topology_employment_table_is_derived_from_the_base_resume() -> None:
    from apps_rg.fact_inventory.skills_graph.topology_normalization import (
        EMPLOYMENT_DATES_AND_TITLES,
        FACT_TO_EMPLOYMENT_MAP,
        normalize_employment_id,
    )

    assert set(EMPLOYMENT_DATES_AND_TITLES) == {employment_node_id(fid) for fid in _base_rows()}
    for fid, row in _base_rows().items():
        entry = EMPLOYMENT_DATES_AND_TITLES[employment_node_id(fid)]
        assert entry["title"] == row["title"]
        assert entry["employer"] == row["employer"]
        assert entry["start_date"] == row["start_date"]
    assert normalize_employment_id("exp_ey_001") == "employment_exp_early_career_001"
    assert "employment_exp_ey_001" not in set(FACT_TO_EMPLOYMENT_MAP.values())


def _count_resume_reads(monkeypatch: pytest.MonkeyPatch, **changed_ibm_fields: str) -> list[int]:
    """Count reads of the job list; with fields given, the IBM job reads back with those values changed."""
    import apps_rg.runtime.base_resume_employment as reader

    reads: list[int] = []

    def read(*, repo_root: Path | None = None) -> tuple[dict, ...]:
        reads.append(1)
        rows = base_resume_employment(repo_root=repo_root)
        return tuple(row | changed_ibm_fields if row["fact_id"] == "exp_ibm_001" else row for row in rows)

    monkeypatch.setattr(reader, "base_resume_employment", read)
    return reads


def test_looping_over_the_employment_table_reads_the_resume_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.fact_inventory.skills_graph.topology_normalization import EMPLOYMENT_DATES_AND_TITLES

    expected = {job: EMPLOYMENT_DATES_AND_TITLES[job] for job in EMPLOYMENT_DATES_AND_TITLES}
    reads = _count_resume_reads(monkeypatch)
    assert dict(EMPLOYMENT_DATES_AND_TITLES.items()) == expected
    assert len(reads) == 1
    assert list(EMPLOYMENT_DATES_AND_TITLES.values()) == list(expected.values())
    assert len(reads) == 2


def test_graph_build_does_not_reread_the_resume_per_skill_and_the_next_build_sees_a_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never one read per skill or metric, and nothing kept between builds."""
    import sqlite3

    from apps_rg.fact_inventory import semantic_units
    from apps_rg.fact_inventory.augmented_skills_graph_sqlite import materialize_augmented_skills_graph_sqlite
    from apps_rg.fact_inventory.skills_graph.topology_engagements import build_engagement_nodes_and_edges

    db_path = tmp_path / "graph.sqlite"
    reads = _count_resume_reads(monkeypatch)
    materialize_augmented_skills_graph_sqlite(db_path=db_path)
    # The engagement step still reads once per career record: its file is under the career fact freeze (12/26/2026).
    records = sum(
        len(json.loads(path.read_text(encoding="utf-8"))["bundles"])
        for path in Path(semantic_units.__file__).parent.glob("*_role_episode_bundles.json")
    )
    assert 0 < len(reads) <= 10 + records, f"one graph build read the resume {len(reads)} times"

    ibm = employment_node_id("exp_ibm_001")

    def ibm_skill_units(conn: sqlite3.Connection) -> int:
        units = semantic_units.build_skill_evidence_clusters(conn, "run", "digest")
        assert len(units) > 100
        return sum(any(m.member_id == ibm and m.role == "context" for m in unit.members) for unit in units)

    def ibm_episode_starts() -> set[str]:
        nodes, _edges = build_engagement_nodes_and_edges(repo_root=REPO, ts="", build_run_id="run", bundles_dir=FACT_INVENTORY)
        return {n["start_date"] for n in nodes.values() if n["employer"] == "IBM"}

    conn = sqlite3.connect(db_path)
    try:
        assert ibm_skill_units(conn) > 0
        assert ibm_episode_starts() == {_base_rows()["exp_ibm_001"]["start_date"]}

        reads = _count_resume_reads(monkeypatch, employer="A Renamed Employer", start_date="1999-01")
        assert ibm_skill_units(conn) == 0  # the graph still says IBM, which the changed resume no longer names
        assert ibm_episode_starts() == {"1999-01"}
        assert len(reads) == 1 + records  # one for the units, one per record in the frozen engagement step
    finally:
        conn.close()


def test_final_resume_renders_no_separate_ernst_and_young_job() -> None:
    from apps_rg.runtime.assembly.full_resume_text import BASE_ROLE_HEADER_KEYS

    assert "ey" not in BASE_ROLE_HEADER_KEYS
    assert len(BASE_ROLE_HEADER_KEYS) == len(_base_rows())


# Ruling 5 (12/20/2026): the withheld $15M alliance figure is not part of the Skills category.


def test_hyperscaler_skills_category_states_no_withheld_alliance_figure() -> None:
    doc = json.loads(BASE_RESUME.read_text(encoding="utf-8"))
    found = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if node.get("category") == "Regulated Enterprise & Hyperscaler Ecosystems":
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(doc)
    assert len(found) == 1
    category = found[0]
    for text in [category["summary"], *category["terms"]]:
        assert "$15M" not in text, text
    assert category["summary"].startswith("AWS, Azure, and Databricks co-sell motions, plus")
    assert category["terms"][0] == "AWS, Azure, and Databricks co-sell motions"


def test_career_graph_states_no_withdrawn_insurtech_title() -> None:
    """Ruling 7 (12/20): the InsurTech title is the base resume's; the graph keeps no CTO copy.

    Source-document filenames ("Chief Technology Officer - Amit Ayer.docx") are provenance and stay.
    """
    import re

    app = apps_rg_package_root()
    role_cto = re.compile(r"\b(?:InsurTech|Insurtech) CTO\b")
    for rel in (
        "fact_inventory/master_skills_arsenal_ledger.json",
        "fact_inventory/competency_capability_bundles.json",
        "fact_inventory/skills_graph/skill_seniority_proposals.json",
    ):
        text = (app / rel).read_text(encoding="utf-8")
        assert not role_cto.search(text), rel
        without_filenames = re.sub(r"Chief Technology Officer - Amit Ayer\.(?:docx|txt)", "", text)
        assert "Chief Technology Officer" not in without_filenames, rel
