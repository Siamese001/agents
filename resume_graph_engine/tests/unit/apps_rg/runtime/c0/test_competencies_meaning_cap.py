"""apps-test-model: LAW. Two Skills terms that mean the same thing never both fill the section.

Runs ea8f794a4f80 and 53623f556818 filled two Skills slots with "Automated release pipelines with
code scanning" and "DevSecOps security scanning within development pipelines". The terms cite
different facts and share no rare theme word, so the theme cap let them through; the judge flagged
the pair both times. Allocation now marks the competencies skills whose own evidence wording (the
row's skill wording less the segments other skills of the pool also carry, such as graph template
sentences) reaches a BGE-M3 dense cosine of COMPETENCY_MEANING_SIMILARITY_FLOOR, and the solver
keeps one term per close-meaning pair. Like the theme cap it is a preference ranked first: with no
other row the allocation still succeeds and records the pair.
"""
from __future__ import annotations

import math
import sqlite3
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.bge_multi_head import BGE_DENSE_DIM
from apps_rg.runtime.c0.allocation import jd_relevance
from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.jd_relevance import annotate_jd_relevance
from apps_rg.runtime.c0.allocation.solver import COMPETENCIES_MAX_TERMS_PER_MEANING, allocate_candidate_sets
from apps_rg.runtime.sections.competency_term_slots import (
    COMPETENCY_MEANING_NEIGHBORS_KEY,
    COMPETENCY_MEANING_SIMILARITY,
    COMPETENCY_MEANING_SIMILARITY_FLOOR,
    annotate_competency_meaning_neighbors,
    competency_meaning_neighbors,
    competency_meaning_texts,
)

_TAG = "bge_m3_v2:test-model"


def _at_cosine(cosine: float, side: float = 1.0) -> list[float]:
    """A unit vector whose cosine with (1, 0) is ``cosine`` (``side`` -1 mirrors it below the axis)."""
    return [cosine, side * math.sqrt(1.0 - cosine * cosine)]


# --- Neighbors from vectors --------------------------------------------------------------------


def test_the_floor_is_inclusive_and_pairs_are_symmetric() -> None:
    assert COMPETENCY_MEANING_SIMILARITY_FLOOR == 0.77
    neighbors, pairs = competency_meaning_neighbors(
        {
            "skill_release": [1.0, 0.0],
            "skill_devsecops": _at_cosine(0.77),
            "skill_strategy": _at_cosine(0.7699, side=-1.0),
        }
    )
    assert neighbors["skill_release"] == ("skill_devsecops",)
    assert neighbors["skill_devsecops"] == ("skill_release",)
    assert neighbors["skill_strategy"] == ()
    assert pairs == [{"skill_ids": ["skill_devsecops", "skill_release"], "similarity": 0.77}]


# --- The wording compared ----------------------------------------------------------------------


def test_template_and_shared_evidence_segments_are_left_out_and_the_label_stays() -> None:
    texts, dropped = competency_meaning_texts(
        {
            # Two skills written from one graph template: the template sentence names the label, so
            # the segments differ, but they open the same way.
            "skill_dr_planning": "Rto Rpo Dr Planning | Platform CTO 2014-2017 role episode skill: Rto Rpo Dr Planning.",
            "skill_loss_ratio": "Pricing Loss Ratio Reporting | Platform CTO 2014-2017 role episode skill: Pricing Loss Ratio Reporting.",
            # One evidence sentence two skills cite, and a phrase only one skill carries.
            "skill_release": "Automated Release Pipelines | integrated code scanning | Built a global delivery program from inception.",
            "skill_channel": "Partner Channel Programs | Built a global delivery program from inception.",
            "skill_blank": "",
        }
    )
    assert texts == {
        "skill_channel": "Partner Channel Programs",
        "skill_dr_planning": "Rto Rpo Dr Planning",
        "skill_loss_ratio": "Pricing Loss Ratio Reporting",
        "skill_release": "Automated Release Pipelines | integrated code scanning",
    }
    assert dropped == 4


def test_a_label_another_skill_shows_as_a_phrase_is_kept() -> None:
    texts, dropped = competency_meaning_texts(
        {"skill_devsecops": "DevSecOps | pipeline security", "skill_release": "Release Pipelines | DevSecOps"}
    )
    assert texts == {"skill_devsecops": "DevSecOps | pipeline security", "skill_release": "Release Pipelines | DevSecOps"}
    assert dropped == 0


def test_neighbors_do_not_depend_on_vector_order_or_length() -> None:
    vectors = {"skill_b": [2.0, 0.0], "skill_a": [x * 5.0 for x in _at_cosine(0.9)], "skill_c": [0.0, 0.0]}
    forward = competency_meaning_neighbors(vectors)
    backward = competency_meaning_neighbors(dict(reversed(list(vectors.items()))))
    assert forward == backward
    assert forward[0] == {"skill_a": ("skill_b",), "skill_b": ("skill_a",), "skill_c": ()}


def test_only_competencies_rows_are_annotated() -> None:
    sets = {
        "competencies:skill:01": [{"skill_id": "skill_a"}, {"skill_id": "skill_z"}],
        "headline:skill:01": [{"skill_id": "skill_a"}],
    }
    out = annotate_competency_meaning_neighbors(
        sets,
        {"competencies:skill:01": "competencies", "headline:skill:01": "headline"},
        {"skill_a": ("skill_b",)},
    )
    assert [row[COMPETENCY_MEANING_NEIGHBORS_KEY] for row in out["competencies:skill:01"]] == [["skill_b"], []]
    assert COMPETENCY_MEANING_NEIGHBORS_KEY not in out["headline:skill:01"][0]
    assert COMPETENCY_MEANING_NEIGHBORS_KEY not in sets["competencies:skill:01"][0]


# --- Solver preference -------------------------------------------------------------------------


def _row(slot_id: str, bundle: str, skill: str, *, fact: str, align: float, label: str, close: list[str] | None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "candidate_id": f"cand:{slot_id}:{skill}",
        "section_id": "competencies",
        "claim_unit_id": slot_id,
        "competency_bundle_id": bundle,
        "skill_id": skill,
        "skill_label": label,
        "fact_id": fact,
        "metric_outcome_id": "",
        "root_id": f"reb_{skill}",
        "authority_pass": True,
        "proof_strength_raw": 1.0,
        "target_alignment_score": align,
        "path_confidence_raw": 1.0,
        "source_independence_score": 1.0,
        "employer_lane": "lane_a",
        "source_family": "lane_a",
        "graph_path_ids": [f"skill:{skill}", f"fact:{fact}"],
        "edge_ids": [f"edge:{skill}:{fact}"],
        "citation_refs": [fact],
    }
    if close is not None:
        row[COMPETENCY_MEANING_NEIGHBORS_KEY] = close
    return row


# Labels share no word, and every skill cites its own fact, so only meaning links the first two.
_POOL = [
    ("skill_release", "fact_a", 9.0, "Automated release pipelines"),
    ("skill_devsecops", "fact_b", 8.9, "Secure delivery scanning"),
    ("skill_strategy", "fact_c", 7.0, "Technology strategy roadmaps"),
    ("skill_hiring", "fact_d", 6.0, "Engineering talent growth"),
]
_CLOSE = {"skill_release": ["skill_devsecops"], "skill_devsecops": ["skill_release"]}


def _allocate(pool: list[tuple[str, str, float, str]], *, annotated: bool = True) -> dict[str, Any]:
    slots: list[dict[str, Any]] = []
    candidates: dict[str, list[dict[str, Any]]] = {}
    for n in range(1, 4):
        slot_id = f"competencies:skill:{n:02d}"
        bundle = f"ccb_{n}"
        slots.append({"slot_id": slot_id, "section_id": "competencies", "metric_required": False, "competency_bundle_id": bundle})
        candidates[slot_id] = [
            _row(slot_id, bundle, skill, fact=fact, align=align, label=label, close=_CLOSE.get(skill, []) if annotated else None)
            for skill, fact, align, label in pool
        ]
    return allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=slots,
        graph_digest="g" * 64,
        policy_digest="p" * 64,
        max_fact_reuse=3,
        max_source_family_share=1.0,
    )


def _picked(plan: dict[str, Any]) -> set[str]:
    return {row["skill_id"] for row in plan["assignments"] if row["section_id"] == "competencies"}


def test_a_close_meaning_pair_gives_way_to_a_distinct_capability() -> None:
    assert COMPETENCIES_MAX_TERMS_PER_MEANING == 1
    without = _allocate(_POOL, annotated=False)
    assert _picked(without) == {"skill_release", "skill_devsecops", "skill_strategy"}
    assert without["solver_metadata"]["competencies_meaning_cap"]["rows_annotated"] is False

    plan = _allocate(_POOL)
    assert _picked(plan) == {"skill_release", "skill_strategy", "skill_hiring"}
    meta = plan["solver_metadata"]["competencies_meaning_cap"]
    assert meta["rows_annotated"] is True and meta["relaxed_pairs"] == []
    assert meta["similarity"] == COMPETENCY_MEANING_SIMILARITY
    assert meta["similarity_floor"] == COMPETENCY_MEANING_SIMILARITY_FLOOR


def test_with_no_other_capability_the_pair_fills_and_is_recorded() -> None:
    plan = _allocate(_POOL[:3])
    assert _picked(plan) == {"skill_release", "skill_devsecops", "skill_strategy"}
    relaxed = plan["solver_metadata"]["competencies_meaning_cap"]["relaxed_pairs"]
    assert len(relaxed) == 1 and relaxed[0]["skill_ids"] == ["skill_devsecops", "skill_release"]
    assert sorted(relaxed[0]["slot_ids"]) == sorted(
        row["claim_unit_id"]
        for row in plan["assignments"]
        if row["skill_id"] in {"skill_release", "skill_devsecops"}
    )


def test_the_meaning_cap_is_input_order_independent() -> None:
    assert _picked(_allocate(list(reversed(_POOL)))) == _picked(_allocate(_POOL))


# --- Annotation wiring -------------------------------------------------------------------------


# Each skill's graph wording, the skill wording its rows carry, and the vector the fake model gives
# the wording the meaning check compares (the template sentence the two pipeline skills share is
# left out of it).
_TEMPLATE = "Platform employer-bound skill: {}."
_SKILLS = {
    "skill_release": ("Automated release pipelines", "Release automation with code scanning."),
    "skill_devsecops": ("DevSecOps pipeline security", "Security scanning across delivery pipelines."),
    "skill_strategy": ("Technology strategy", "Multi-year technology roadmaps."),
}
_ROW_WORDING = {
    "skill_release": "Automated release pipelines | integrated code scanning | " + _TEMPLATE.format("release"),
    "skill_devsecops": "DevSecOps pipeline security | security scanning in pipelines | " + _TEMPLATE.format("devsecops"),
    "skill_strategy": "Technology strategy | multi-year roadmaps",
}
_MEANING_WORDING = {
    "skill_release": "Automated release pipelines | integrated code scanning",
    "skill_devsecops": "DevSecOps pipeline security | security scanning in pipelines",
    "skill_strategy": "Technology strategy | multi-year roadmaps",
}
_VECTORS = {"skill_release": [1.0, 0.0], "skill_devsecops": _at_cosine(0.83), "skill_strategy": _at_cosine(0.2)}
_JD_LINES = ("Lead platform engineering teams", "Own the technology roadmap", "Grow the delivery organization")
_JD = "".join(f"- {line}\n" for line in _JD_LINES)


def _vector(values: list[float]) -> list[float]:
    return [*values, *([0.0] * (BGE_DENSE_DIM - len(values)))]


def _graph(tmp_path: Path) -> Path:
    path = tmp_path / "graph.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE semantic_unit (unit_id TEXT, unit_type TEXT, root_node_id TEXT, external_eligible INTEGER, text TEXT)")
    conn.execute("CREATE TABLE unit_vectors (unit_id TEXT, model_manifest_sha TEXT, vector BLOB)")
    conn.execute("CREATE TABLE graph_nodes (node_id TEXT, node_type TEXT, label TEXT, description TEXT, external_eligible INTEGER)")
    for i, (skill, (label, description)) in enumerate(_SKILLS.items()):
        unit = f"skill_evidence_cluster:{i:04d}"
        conn.execute("INSERT INTO semantic_unit VALUES (?, 'skill_evidence_cluster', ?, 1, ?)", (unit, skill, skill))
        conn.execute("INSERT INTO unit_vectors VALUES (?, ?, ?)", (unit, _TAG, struct.pack(f"<{BGE_DENSE_DIM}f", *_vector([1.0]))))
        conn.execute("INSERT INTO graph_nodes VALUES (?, 'skill', ?, ?, 1)", (skill, label, description))
    conn.commit()
    conn.close()
    return path


def _settings(*, required: bool) -> Any:
    return SimpleNamespace(
        route_result="CONTINUE_WITH_NON_EMBEDDING_PATH",
        decisive_reason="explicit local BGE resolved",
        embeddings_enabled=True,
        embedding_model_resolved=True,
        embedding_model_path="/models/bge-m3",
        embedding_required=required,
    )


@pytest.fixture()
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH", str(_graph(tmp_path)))
    monkeypatch.setattr(jd_relevance, "_live_model_tag", lambda model_path: _TAG)
    monkeypatch.setattr(
        jd_relevance,
        "_run_quad_retrieval",
        lambda conn, graph_db, query_text, *, use_live_bge: {"results": [], "dense_executed": True, "bm25_executed": True},
    )
    return []


def _encoder(calls: list[list[str]], *, fail: bool = False):
    from apps_rg.runtime.c0.allocation.jd_requirement_coverage import skill_own_text

    by_text = {skill_own_text(label, description): _vector([0.0, 0.0, 0.0, 0.0, 1.0]) for label, description in _SKILLS.values()}
    by_text.update({_MEANING_WORDING[skill]: _vector(vector) for skill, vector in _VECTORS.items()})
    for i, line in enumerate(_JD_LINES):
        by_text[line] = _vector([0.0, 0.0, *([0.0] * i), 1.0])

    def encode(texts: list[str], model_path: str) -> tuple[str, list[list[float]]]:
        calls.append(list(texts))
        if fail:
            raise RuntimeError("MPS backend out of memory")
        return _TAG, [by_text[text] for text in texts]

    return encode


def _annotate(
    tmp_path: Path, jd_text: str, encoder: Any, *, required: bool = True, wording: dict[str, str] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    wording = _ROW_WORDING if wording is None else wording
    rows = [{"skill_id": skill, "root_id": "reb_x", "skill_text": wording.get(skill, "")} for skill in _SKILLS]
    sets, _, coverage = annotate_jd_relevance(
        candidate_sets={"competencies:skill:01": rows, "headline:skill:01": [dict(rows[0])]},
        slot_specs=[
            {"slot_id": "competencies:skill:01", "section_id": "competencies"},
            {"slot_id": "headline:skill:01", "section_id": "headline"},
        ],
        repo_root=tmp_path,
        target_role="Head of Platform",
        jd_text=jd_text,
        run_live_retrieval=True,
        settings=_settings(required=required),
        encode_lines=encoder,
    )
    return sets, coverage


def test_meaning_compares_each_skill_on_its_own_evidence_wording(tmp_path: Path, calls: list[list[str]]) -> None:
    sets, coverage = _annotate(tmp_path, _JD, _encoder(calls))
    assert coverage["line_count"] == 3
    # The coverage call embeds the graph wording; the meaning call embeds the row wording without
    # the template sentence and never the graph description.
    assert len(calls) == 2
    assert calls[1] == [_MEANING_WORDING[skill] for skill in sorted(_SKILLS)]
    assert not any("employer-bound" in text or "Release automation" in text for text in calls[1])
    receipt = coverage["competencies_meaning_neighbors"]
    assert receipt["status"] == "active" and receipt["embedded_skill_count"] == 3
    assert receipt["shared_segments_left_out"] == 2
    assert receipt["similarity"] == COMPETENCY_MEANING_SIMILARITY
    assert receipt["close_pairs"] == [{"skill_ids": ["skill_devsecops", "skill_release"], "similarity": 0.83}]
    close = {row["skill_id"]: row[COMPETENCY_MEANING_NEIGHBORS_KEY] for row in sets["competencies:skill:01"]}
    assert close == {"skill_release": ["skill_devsecops"], "skill_devsecops": ["skill_release"], "skill_strategy": []}
    assert COMPETENCY_MEANING_NEIGHBORS_KEY not in sets["headline:skill:01"][0]


def test_meaning_runs_when_the_jd_has_no_requirement_lines(tmp_path: Path, calls: list[list[str]]) -> None:
    sets, coverage = _annotate(tmp_path, "", _encoder(calls))
    assert coverage["status"] == "no_requirement_lines"
    assert calls == [[_MEANING_WORDING[skill] for skill in sorted(_SKILLS)]]
    assert coverage["competencies_meaning_neighbors"]["status"] == "active"
    assert {row["skill_id"]: row[COMPETENCY_MEANING_NEIGHBORS_KEY] for row in sets["competencies:skill:01"]}["skill_release"] == [
        "skill_devsecops"
    ]


def test_required_embeddings_fail_closed_when_the_wording_cannot_be_embedded(tmp_path: Path, calls: list[list[str]]) -> None:
    with pytest.raises(ResumeGraphAllocationError, match="MPS backend out of memory") as caught:
        _annotate(tmp_path, "", _encoder(calls, fail=True))
    assert caught.value.receipt["unsatisfied_constraints"] == ["competencies_meaning_embedded"]


def test_optional_embeddings_leave_rows_unannotated_and_do_not_retry_a_failed_model(
    tmp_path: Path, calls: list[list[str]]
) -> None:
    sets, coverage = _annotate(tmp_path, _JD, _encoder(calls, fail=True), required=False)
    assert len(calls) == 1  # the coverage call failed; the meaning check does not call the model again
    receipt = coverage["competencies_meaning_neighbors"]
    assert receipt["status"] == "unavailable" and "MPS backend out of memory" in receipt["reason"]
    assert all(COMPETENCY_MEANING_NEIGHBORS_KEY not in row for row in sets["competencies:skill:01"])


def test_rows_without_skill_wording_fail_closed_only_when_embeddings_are_required(
    tmp_path: Path, calls: list[list[str]]
) -> None:
    with pytest.raises(ResumeGraphAllocationError, match="no skill wording") as caught:
        _annotate(tmp_path, "", _encoder(calls), wording={})
    assert caught.value.receipt["unsatisfied_constraints"] == ["competencies_meaning_embedded"]
    sets, coverage = _annotate(tmp_path, "", _encoder(calls), required=False, wording={})
    assert coverage["competencies_meaning_neighbors"]["status"] == "unavailable"
    assert all(COMPETENCY_MEANING_NEIGHBORS_KEY not in row for row in sets["competencies:skill:01"])
