"""apps-test-model: LAW. JD relevance for C0.3 allocation: retrieval relevance reaches skills, the
embedding model runs when the settings say so (and fails closed when they require it), the
competencies terms spread across the JD's own requirement lines, and the executive summary's
optional fourth claim fills a requirement gap or is dropped.
"""
from __future__ import annotations

import random
import sqlite3
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.bge_multi_head import BGE_DENSE_DIM
from apps_rg.runtime.c0.allocation import jd_relevance
from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.jd_relevance import (
    annotate_jd_relevance,
    attach_skill_relevance,
    resolve_allocation_embedding_route,
    skill_scores_from_retrieval,
)
from apps_rg.runtime.c0.allocation.jd_requirement_coverage import (
    COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR,
    JD_REQUIREMENT_GAP_FILL_RULE,
    JD_REQUIREMENT_SOLVER_PREFERENCE,
    JdRequirementLine,
    annotate_requirement_rows,
    assign_requirement_coverage,
    extract_jd_requirement_lines,
    load_skill_own_texts,
    record_requirement_coverage_picks,
    requirement_coverage_receipt,
    skill_own_text,
)
from apps_rg.runtime.c0.allocation.slot_candidates import rank_candidate_pools
from apps_rg.runtime.c0.allocation.solver import EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR, allocate_candidate_sets

_TAG = "bge_m3_v2:test-model"

# --- Requirement-line extraction -------------------------------------------------------------


def test_bulleted_lines_are_the_requirements() -> None:
    jd = "\n".join(
        [
            "Head of Platform Engineering",
            "About us: we build software for logistics companies. We are growing fast.",
            "What you will do:",
            "- Own the platform architecture and its roadmap",
            "• Lead a team of twelve engineers",
            "  across three time zones",
            "1. Run vendor evaluations for observability tooling",
            "- Requirements:",
            "* Kubernetes",
        ]
    )
    extraction = extract_jd_requirement_lines(jd)
    assert extraction.mode == "bulleted"
    assert [line.text for line in extraction.lines] == [
        "Own the platform architecture and its roadmap",
        "Lead a team of twelve engineers across three time zones",
        "Run vendor evaluations for observability tooling",
        "Kubernetes",
    ]
    assert [line.ordinal for line in extraction.lines] == [1, 2, 3, 4]


def test_indented_items_without_markers() -> None:
    jd = "\n".join(
        [
            "Responsibilities",
            "",
            "    Design the data platform for regulated workloads.",
            "    Partner with security on access controls.",
            "",
            "Qualifications",
            "",
            "    Ten years building distributed systems.",
        ]
    )
    extraction = extract_jd_requirement_lines(jd)
    assert extraction.mode == "indented"
    assert [line.text for line in extraction.lines] == [
        "Design the data platform for regulated workloads.",
        "Partner with security on access controls.",
        "Ten years building distributed systems.",
    ]


def test_plain_lines_skip_headings_labels_and_narrative_paragraphs() -> None:
    jd = "\n".join(
        [
            "Senior Data Engineer",
            "Remote",
            "About the company",
            "We make tools for farmers. Our customers are in forty countries. We value curiosity.",
            "Responsibilities:",
            "Build streaming pipelines for sensor data",
            "Own data quality checks. Report issues to the product team",
            "Mentor two junior engineers on testing practice",
        ]
    )
    extraction = extract_jd_requirement_lines(jd)
    assert extraction.mode == "line_items"
    assert [line.text for line in extraction.lines] == [
        "Build streaming pipelines for sensor data",
        "Own data quality checks. Report issues to the product team",
        "Mentor two junior engineers on testing practice",
    ]


def test_paragraph_only_jd_falls_back_to_sentences() -> None:
    jd = (
        "We need an engineering leader who can scale our payments platform. You will own reliability "
        "for every service in the checkout path. You will hire and coach the team. Fluency with "
        "card network rules is a plus."
    )
    extraction = extract_jd_requirement_lines(jd)
    assert extraction.mode == "sentences"
    assert len(extraction.lines) == 4
    assert extraction.lines[1].text == "You will own reliability for every service in the checkout path."


def test_requirement_ids_follow_the_text_and_duplicates_collapse() -> None:
    first = extract_jd_requirement_lines("- Lead the platform team\n- Ship the data product\n- Lead the platform team\n- Hire well")
    moved = extract_jd_requirement_lines("- Hire well\n- Ship the data product\n- lead the  platform team")
    assert [line.text for line in first.lines] == ["Lead the platform team", "Ship the data product", "Hire well"]
    assert {line.requirement_id for line in first.lines} == {line.requirement_id for line in moved.lines}
    assert extract_jd_requirement_lines("").lines == ()
    assert extract_jd_requirement_lines("").mode == "none"


# --- Coverage assignment ---------------------------------------------------------------------


def _vec(*components: float) -> list[float]:
    return list(components)


def _lines(*texts: str) -> list[JdRequirementLine]:
    return [JdRequirementLine(requirement_id=f"jdreq:{i}", ordinal=i, text=text) for i, text in enumerate(texts, start=1)]


def test_margin_and_floor_decide_which_skills_cover_a_line() -> None:
    lines = _lines("orchestration", "governance", "salary band")
    # Unit vectors in 3-d; cosine similarity is the dot product.
    skills = {
        "skill_orch_a": _vec(0.80, 0.60, 0.0),
        "skill_orch_b": _vec(0.79, 0.613, 0.0),
        "skill_gov": _vec(0.0, 0.70, 0.714),
        "skill_misc": _vec(0.30, 0.20, 0.933),
    }
    line_vectors = [_vec(1.0, 0.0, 0.0), _vec(0.0, 0.6, 0.8), _vec(0.0, -1.0, 0.0)]
    coverage = assign_requirement_coverage(lines, line_vectors, skills, match_floor=0.5, coverage_margin=0.02)
    assert [skill for skill, _ in coverage.covering["jdreq:1"]] == ["skill_orch_a", "skill_orch_b"]
    assert [skill for skill, _ in coverage.covering["jdreq:2"]] == ["skill_gov"]
    # No skill reaches the floor for the third line: it is unmatched and cannot force a pick.
    assert coverage.covering["jdreq:3"] == ()
    assert coverage.matchable_ids == frozenset({"jdreq:1", "jdreq:2"})
    assert coverage.skill_requirements["skill_orch_a"] == {"jdreq:1": 0.8}
    # Relevance is the best (cosine) similarity to a matchable line only; the unmatched third line,
    # where skill_misc would score lower anyway, never counts.
    assert coverage.skill_relevance["skill_misc"] == pytest.approx(0.866188, abs=1e-6)


def test_coverage_does_not_depend_on_skill_order() -> None:
    lines = _lines("a", "b")
    rng = random.Random(7)
    skills = {f"skill_{i:02d}": _vec(rng.random(), rng.random(), rng.random()) for i in range(12)}
    shuffled = dict(sorted(skills.items(), key=lambda _: rng.random()))
    line_vectors = [_vec(1.0, 0.2, 0.1), _vec(0.1, 0.3, 1.0)]
    one = assign_requirement_coverage(lines, line_vectors, skills, match_floor=0.3, coverage_margin=0.05)
    two = assign_requirement_coverage(lines, line_vectors, shuffled, match_floor=0.3, coverage_margin=0.05)
    assert one.covering == two.covering
    assert one.skill_relevance == two.skill_relevance


def test_annotation_is_per_skill_and_per_section() -> None:
    lines = _lines("orchestration")
    coverage = assign_requirement_coverage(
        lines, [_vec(1.0, 0.0)], {"skill_a": _vec(1.0, 0.0), "skill_b": _vec(0.0, 1.0)}, match_floor=0.5, coverage_margin=0.02
    )
    rows = {
        "competencies:skill:01": [{"skill_id": "skill_a", "root_id": "reb_x"}, {"skill_id": "skill_b", "root_id": "reb_x"}],
        "headline:skill:01": [{"skill_id": "skill_a", "root_id": "reb_x"}],
    }
    out = annotate_requirement_rows(
        rows, {"competencies:skill:01": "competencies", "headline:skill:01": "headline"}, coverage, section_id="competencies"
    )
    by_skill = {row["skill_id"]: row for row in out["competencies:skill:01"]}
    # Two skills under one role-episode root keep their own coverage: nothing leaks through the root.
    assert by_skill["skill_a"]["jd_requirement_ids"] == ["jdreq:1"]
    assert by_skill["skill_b"]["jd_requirement_ids"] == []
    assert "jd_requirement_ids" not in out["headline:skill:01"][0]


# --- Retrieval relevance reaches skills ------------------------------------------------------


def test_cluster_units_map_to_their_skill_before_scoring() -> None:
    results = [
        {"record_id": "skill_evidence_cluster:aa11", "final_score": 0.02},
        {"record_id": "engagement_episode:bb22", "final_score": 0.03},
        {"record_id": "skill_direct_node", "final_score": 0.01},
        {"record_id": "skill_evidence_cluster:cc33", "final_score": 0.015},
    ]
    unit_to_root = {
        "skill_evidence_cluster:aa11": "skill_orchestration",
        "engagement_episode:bb22": "reb_platform",
        "skill_evidence_cluster:cc33": "skill_orchestration",
    }
    scores = skill_scores_from_retrieval(results, unit_to_root)
    assert scores == {"skill_orchestration": 0.02, "reb_platform": 0.03, "skill_direct_node": 0.01}
    assert not any(key.startswith("skill_evidence_cluster:") for key in scores)
    sets = {
        "competencies:skill:01": [{"skill_id": "skill_orchestration"}, {"skill_id": "skill_other"}],
        "headline:skill:01": [{"skill_id": "skill_direct_node"}],
    }
    annotated, counts = attach_skill_relevance(sets, scores)
    assert counts == {"candidate_skill_count": 3, "scored_skill_count": 2, "rows_total": 3, "rows_scored": 2}
    # Normalized against the best candidate skill, not a role-episode root.
    assert annotated["competencies:skill:01"][0]["embedding_similarity"] == 1.0
    assert annotated["headline:skill:01"][0]["embedding_similarity"] == 0.5
    assert "embedding_similarity" not in annotated["competencies:skill:01"][1]


# --- Model gating and fail-closed ------------------------------------------------------------


def _settings(*, enabled: bool = True, required: bool = True, route: str = "CONTINUE_WITH_NON_EMBEDDING_PATH") -> Any:
    return SimpleNamespace(
        route_result=route,
        decisive_reason="explicit local BGE resolved" if enabled else "embeddings_enabled=false",
        embeddings_enabled=enabled,
        embedding_model_resolved=enabled,
        embedding_model_path="/models/bge-m3" if enabled else None,
        embedding_required=required,
    )


def test_route_follows_the_resolved_settings() -> None:
    assert resolve_allocation_embedding_route(_settings()).model_enabled is True
    off = resolve_allocation_embedding_route(_settings(enabled=False, required=False))
    assert off.model_enabled is False and off.reason == "embeddings disabled by settings"
    with pytest.raises(ResumeGraphAllocationError, match="fail closed"):
        resolve_allocation_embedding_route(_settings(route="FAIL_CLOSED"))


def _unit_vector(index: int, weight: float = 1.0) -> list[float]:
    vec = [0.0] * BGE_DENSE_DIM
    vec[index] = weight
    return vec


# Each skill's own wording (graph label and description) and the encoder dimension it maps to.
_SKILL_WORDING = {
    "skill_orchestration": ("Agent orchestration", "Coordinates multi-agent workflows.", 0),
    "skill_governance": ("Model risk governance", "Model risk governance and control design.", 1),
    "skill_billing": ("Billing operations", "", 2),
}


def _graph_db(tmp_path: Path, tag: str = _TAG, *, cluster_index: dict[str, int] | None = None) -> Path:
    path = tmp_path / "graph.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE semantic_unit (unit_id TEXT, unit_type TEXT, root_node_id TEXT, external_eligible INTEGER, text TEXT)")
    conn.execute("CREATE TABLE unit_vectors (unit_id TEXT, model_manifest_sha TEXT, vector BLOB)")
    conn.execute(
        "CREATE TABLE graph_nodes (node_id TEXT, node_type TEXT, label TEXT, description TEXT, external_eligible INTEGER)"
    )
    for i, (skill, (label, description, _)) in enumerate(_SKILL_WORDING.items()):
        unit = f"skill_evidence_cluster:{i:04d}"
        conn.execute("INSERT INTO semantic_unit VALUES (?, 'skill_evidence_cluster', ?, 1, ?)", (unit, skill, skill))
        conn.execute(
            "INSERT INTO unit_vectors VALUES (?, ?, ?)",
            (unit, tag, struct.pack(f"<{BGE_DENSE_DIM}f", *_unit_vector((cluster_index or {}).get(skill, i)))),
        )
        conn.execute("INSERT INTO graph_nodes VALUES (?, 'skill', ?, ?, 1)", (skill, label, description))
    conn.commit()
    conn.close()
    return path


_JD = "- Build agent orchestration platforms\n- Govern model risk and controls\n- Annual salary band\n"


def _encoder(tag: str = _TAG):
    def encode(texts: list[str], model_path: str) -> tuple[str, list[list[float]]]:
        assert model_path == "/models/bge-m3"
        vectors = {
            "Build agent orchestration platforms": _unit_vector(0),
            "Govern model risk and controls": _unit_vector(1),
            "Annual salary band": _unit_vector(5),
        }
        for label, description, index in _SKILL_WORDING.values():
            vectors[skill_own_text(label, description)] = _unit_vector(index)
            # The competencies meaning check embeds each row's own skill wording.
            vectors[label] = _unit_vector(index)
        return tag, [vectors[text] for text in texts]

    return encode


def _sets() -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    rows = [
        {"skill_id": skill, "root_id": "reb_x", "skill_text": _SKILL_WORDING[skill][0]}
        for skill in ("skill_orchestration", "skill_governance", "skill_billing")
    ]
    return (
        {"competencies:skill:01": rows, "headline:skill:01": [dict(rows[0])]},
        [
            {"slot_id": "competencies:skill:01", "section_id": "competencies"},
            {"slot_id": "headline:skill:01", "section_id": "headline"},
        ],
    )


@pytest.fixture()
def wired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH", str(_graph_db(tmp_path)))
    monkeypatch.setattr(jd_relevance, "_live_model_tag", lambda model_path: _TAG)
    state: dict[str, Any] = {"calls": [], "dense_executed": True, "raise_with_model": None}

    def fake_retrieval(conn: sqlite3.Connection, graph_db: Path, query_text: str, *, use_live_bge: bool) -> dict[str, Any]:
        state["calls"].append(use_live_bge)
        if use_live_bge and state["raise_with_model"] is not None:
            raise state["raise_with_model"]
        return {
            "results": [{"record_id": "skill_evidence_cluster:0000", "final_score": 0.02}],
            "dense_executed": bool(use_live_bge and state["dense_executed"]),
            "bm25_executed": True,
        }

    monkeypatch.setattr(jd_relevance, "_run_quad_retrieval", fake_retrieval)
    state["repo_root"] = tmp_path
    return state


def _annotate(wired: dict[str, Any], settings: Any, encoder: Any = None) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    sets, specs = _sets()
    return annotate_jd_relevance(
        candidate_sets=sets,
        slot_specs=specs,
        repo_root=wired["repo_root"],
        target_role="Head of AI Platform",
        jd_text=_JD,
        run_live_retrieval=True,
        settings=settings,
        encode_lines=encoder or _encoder(),
    )


def test_model_runs_when_settings_enable_it(wired: dict[str, Any]) -> None:
    sets, quad, coverage = _annotate(wired, _settings())
    assert wired["calls"] == [True]
    assert quad["dense_executed"] is True and quad["rows_scored"] == 2 and quad["fallback_reason"] == ""
    assert coverage["status"] == "active"
    assert coverage["unmatched_requirement_ids"] == [coverage["requirement_lines"][2]["requirement_id"]]
    comp = {row["skill_id"]: row for row in sets["competencies:skill:01"]}
    assert comp["skill_orchestration"]["jd_requirement_ids"] == [coverage["requirement_lines"][0]["requirement_id"]]
    assert comp["skill_billing"]["jd_requirement_ids"] == []


def test_coverage_scores_the_skill_wording_not_its_evidence_cluster(
    wired: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The stored cluster vectors of orchestration and governance point at each other's line (a
    # cluster also carries the outcomes of the facts linked to the skill); the skill's own wording
    # still decides which line each covers.
    swapped = tmp_path / "swapped"
    swapped.mkdir()
    graph = _graph_db(swapped, cluster_index={"skill_orchestration": 1, "skill_governance": 0})
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH", str(graph))
    sets, _, coverage = _annotate(wired, _settings())
    ids = [line["requirement_id"] for line in coverage["requirement_lines"]]
    comp = {row["skill_id"]: row for row in sets["competencies:skill:01"]}
    assert comp["skill_orchestration"]["jd_requirement_ids"] == [ids[0]]
    assert comp["skill_governance"]["jd_requirement_ids"] == [ids[1]]
    assert coverage["rule"]["similarity"] == "bge_m3_dense_cosine_vs_skill_own_wording"


def test_skill_wording_joins_label_and_description_once() -> None:
    assert skill_own_text("Agent orchestration", "Coordinates  multi-agent\nworkflows.") == (
        "Agent orchestration. Coordinates multi-agent workflows."
    )
    # A description that already opens with the label is not prefixed again.
    assert skill_own_text("Model risk governance", "Model risk governance and controls.") == (
        "Model risk governance and controls."
    )
    assert skill_own_text("Billing operations", "") == "Billing operations"
    assert skill_own_text("", "") == ""


def test_skill_wording_comes_only_from_externally_eligible_skill_nodes() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE graph_nodes (node_id TEXT, node_type TEXT, label TEXT, description TEXT, external_eligible INTEGER)"
    )
    conn.executemany(
        "INSERT INTO graph_nodes VALUES (?, ?, ?, ?, ?)",
        [
            ("skill_public", "skill", "Public skill", "Shown on the resume.", 1),
            ("skill_held", "skill", "Held skill", "Held internal by the operator.", 0),
            ("skill_blank", "skill", "", "", 1),
            ("fact_public", "fact", "A fact", "Not a skill.", 1),
        ],
    )
    texts = load_skill_own_texts(conn, ["skill_public", "skill_held", "skill_blank", "fact_public", "skill_absent"])
    assert texts == {"skill_public": "Public skill. Shown on the resume."}


def test_model_stays_off_when_settings_disable_it(wired: dict[str, Any]) -> None:
    def never(texts: list[str], model_path: str) -> tuple[str, list[list[float]]]:
        raise AssertionError("the encoder must not run when embeddings are disabled")

    sets, quad, coverage = _annotate(wired, _settings(enabled=False, required=False), encoder=never)
    assert wired["calls"] == [False]
    assert quad["fallback_reason"] == "embeddings disabled by settings"
    assert quad["rows_scored"] == 2  # keyword relevance still reaches the skill rows
    assert coverage["status"] == "unavailable" and coverage["reason"] == "embeddings disabled by settings"
    assert all("jd_requirement_ids" not in row for row in sets["competencies:skill:01"])


def test_required_embeddings_fail_closed_when_lines_cannot_be_embedded(wired: dict[str, Any]) -> None:
    def broken(texts: list[str], model_path: str) -> tuple[str, list[list[float]]]:
        raise RuntimeError("MPS backend out of memory")

    with pytest.raises(ResumeGraphAllocationError, match="MPS backend out of memory") as caught:
        _annotate(wired, _settings(required=True), encoder=broken)
    assert caught.value.receipt["unsatisfied_constraints"] == ["requirement_lines_embedded"]


def test_optional_embeddings_record_the_fallback(wired: dict[str, Any]) -> None:
    def broken(texts: list[str], model_path: str) -> tuple[str, list[list[float]]]:
        raise RuntimeError("MPS backend out of memory")

    _, _, coverage = _annotate(wired, _settings(required=False), encoder=broken)
    assert coverage["status"] == "unavailable"
    assert "MPS backend out of memory" in coverage["reason"]


def test_required_embeddings_fail_closed_when_dense_channel_did_not_run(wired: dict[str, Any]) -> None:
    wired["dense_executed"] = False
    with pytest.raises(ResumeGraphAllocationError, match="dense retrieval channel did not run"):
        _annotate(wired, _settings(required=True))


def test_required_embeddings_fail_closed_on_model_vector_mismatch(wired: dict[str, Any]) -> None:
    with pytest.raises(ResumeGraphAllocationError, match="embedded by"):
        _annotate(wired, _settings(required=True), encoder=_encoder(tag="bge_m3_v2:other-build"))


def test_optional_neural_retrieval_failure_retries_keyword_only(wired: dict[str, Any]) -> None:
    wired["raise_with_model"] = OSError("model weights unreadable")
    _, quad, coverage = _annotate(wired, _settings(required=False))
    assert wired["calls"] == [True, False]
    assert "model weights unreadable" in quad["fallback_reason"] and quad["rows_scored"] == 2
    # The model failed once, so coverage does not try it again; the reason carries over.
    assert coverage["status"] == "unavailable" and "model weights unreadable" in coverage["reason"]


def test_missing_graph_fails_closed_only_when_required(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH", str(tmp_path / "absent.sqlite"))
    sets, specs = _sets()
    kwargs = dict(candidate_sets=sets, slot_specs=specs, repo_root=tmp_path, target_role="r", jd_text=_JD, run_live_retrieval=True)
    with pytest.raises(ResumeGraphAllocationError, match="graph sqlite not found"):
        annotate_jd_relevance(settings=_settings(required=True), **kwargs)
    _, quad, coverage = annotate_jd_relevance(settings=_settings(required=False), **kwargs)
    assert quad["executed"] is False and "graph sqlite not found" in quad["fallback_reason"]
    assert coverage["status"] == "unavailable"


def test_retriever_runs_neural_heads_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """A backbone another step already loaded must not switch the neural heads on."""
    import apps_rg.runtime.bge_multi_head as bge_multi_head
    import apps_rg.runtime.quad_graph_retriever as quad

    class _Cache:
        record_ids = ["unit_a"]

        def ensure_loaded(self, conn: sqlite3.Connection, *, db_path: str = "", digest: str = "") -> None:
            return None

    def must_not_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("neural heads ran although use_live_bge=False")

    monkeypatch.setitem(bge_multi_head._NEURAL_BACKBONE_CACHE, "/warm/backbone", ("tokenizer", "model", "cpu"))
    monkeypatch.setattr(quad, "project_text_multi_head", must_not_run)
    monkeypatch.setattr(quad, "_resolve_runtime_qrels_config", lambda *args, **kwargs: ({"bm25": 1.0}, 60, 0.0, "static", "multi_constraint", None))
    monkeypatch.setattr(quad, "_rank_bm25_corpus", lambda conn, text, ids: [("unit_a", 1.0)])
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE graph_metadata (graph_count_summary TEXT)")
    cache = _Cache()
    result = quad.QuadGraphHybridRetriever(conn, vector_cache=cache, sparse_cache=cache, colbert_cache=cache).retrieve(
        "platform engineering", include_graph_signals=False, use_live_bge=False
    )
    assert result["dense_executed"] is False and result["bm25_executed"] is True


# --- Solver spreads competencies terms across requirements -----------------------------------


def _row(slot_id: str, bundle: str, skill: str, *, root: str, align: float, covers: dict[str, float]) -> dict[str, Any]:
    return {
        "candidate_id": f"cand:{slot_id}:{skill}",
        "section_id": "competencies",
        "claim_unit_id": slot_id,
        "competency_bundle_id": bundle,
        "skill_id": skill,
        "skill_label": skill.replace("skill_", "").replace("_", " "),
        "fact_id": f"fact_{skill}",
        "metric_outcome_id": "",
        "root_id": root,
        "authority_pass": True,
        "proof_strength_raw": 1.0,
        "target_alignment_score": align,
        "path_confidence_raw": 1.0,
        "source_independence_score": 1.0,
        "employer_lane": "unify",
        "source_family": "unify",
        "graph_path_ids": [f"root:{root}", f"skill:{skill}", f"fact:fact_{skill}"],
        "edge_ids": [f"edge:{root}:{skill}"],
        "citation_refs": [f"fact_{skill}"],
        "jd_requirement_ids": sorted(covers),
        "jd_requirement_similarities": dict(covers),
        "jd_requirement_similarity": max(covers.values(), default=0.0),
    }


# Requirement R1 has three strong matches with the highest alignment; R2..R4 one or two each. The
# surface match covers R5 with the best similarity of all but sits far below the slot's best
# alignment, so it is not competitive and R5 cannot force it in.
_POOL = [
    ("skill_orch_1", "reb_a", 9.0, {"R1": 0.64}),
    ("skill_orch_2", "reb_b", 8.8, {"R1": 0.63}),
    ("skill_orch_3", "reb_c", 8.6, {"R1": 0.625}),
    ("skill_gov_1", "reb_d", 6.0, {"R2": 0.58}),
    ("skill_gov_2", "reb_e", 5.5, {"R2": 0.575}),
    ("skill_lead_1", "reb_f", 5.2, {"R3": 0.56}),
    ("skill_prod_1", "reb_g", 5.4, {"R4": 0.57, "R3": 0.545}),
    ("skill_unrelated", "reb_h", 7.0, {}),
    ("skill_surface_match", "reb_i", 2.0, {"R5": 0.66}),
]


def _spread_case(shuffle_seed: int | None = None) -> dict[str, Any]:
    slots: list[dict[str, Any]] = []
    candidates: dict[str, list[dict[str, Any]]] = {}
    for i in range(1, 7):
        slot_id = f"competencies:skill:{i:02d}"
        bundle = "ccb_one" if i <= 3 else "ccb_two"
        slots.append({"slot_id": slot_id, "section_id": "competencies", "metric_required": False, "competency_bundle_id": bundle})
        candidates[slot_id] = [
            _row(slot_id, bundle, skill, root=root, align=align, covers=covers) for skill, root, align, covers in _POOL
        ]
    if shuffle_seed is not None:
        rng = random.Random(shuffle_seed)
        rng.shuffle(slots)
        for rows in candidates.values():
            rng.shuffle(rows)
    return allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=slots,
        graph_digest="g" * 64,
        policy_digest="p" * 64,
        max_fact_reuse=3,
        max_source_family_share=1.0,
    )


def test_each_requirement_gets_one_pick_then_the_objective_decides() -> None:
    plan = _spread_case()
    by_skill = {row["skill_id"]: row for row in plan["assignments"]}
    # Round 1 gives every line in reach one pick, the most similar covering skill first; prod_1
    # covers both R4 and R3, so R3 needs no pick of its own.
    first_round = [row for row in plan["assignments"] if row["jd_requirement_decision"]["coverage_round"] == 1]
    assert {row["skill_id"] for row in first_round} == {"skill_orch_1", "skill_gov_1", "skill_prod_1"}
    assert {req for row in first_round for req in row["jd_requirement_decision"]["covered_pending_requirement_ids"]} == {
        "R1",
        "R2",
        "R3",
        "R4",
    }
    # Once every line in reach has a pick, alignment decides: no line pulls a second pick, so the
    # second orch term and the unrelated term beat lead_1, whose line already has one. A third orch
    # term would give the "orch" theme a third Skills term (COMPETENCIES_MAX_TERMS_PER_THEME), so
    # gov_2 takes that place.
    assert set(by_skill) == {"skill_orch_1", "skill_gov_1", "skill_prod_1", "skill_orch_2", "skill_gov_2", "skill_unrelated"}
    for skill in ("skill_orch_2", "skill_gov_2", "skill_unrelated"):
        decision = by_skill[skill]["jd_requirement_decision"]
        assert decision["basis"] == "every_requirement_in_reach_has_a_pick"
        assert decision["coverage_round"] == 0 and decision["covered_pending_requirement_ids"] == []
    # The receipt still says whether each late pick covers a line.
    assert by_skill["skill_orch_2"]["jd_requirement_decision"]["covered_requirement_ids"] == ["R1"]
    assert by_skill["skill_orch_2"]["jd_requirement_decision"]["covers_requirement_line"] is True
    assert by_skill["skill_unrelated"]["jd_requirement_decision"]["covers_requirement_line"] is False
    preference = plan["solver_metadata"]["competencies_jd_requirement_preference"]
    assert preference["competitive_alignment_floor"] == COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR
    assert preference["policy"] == JD_REQUIREMENT_SOLVER_PREFERENCE


def test_a_requirement_never_forces_a_weakly_aligned_pick() -> None:
    plan = _spread_case()
    picks = {row["skill_id"] for row in plan["assignments"]}
    # The surface match has the highest similarity of any row, but only to R5, and its alignment is
    # under the slot's competitive floor: R5 is never pending and the skill is not picked.
    assert "skill_surface_match" not in picks
    assert not any("R5" in row["jd_requirement_decision"]["covered_pending_requirement_ids"] for row in plan["assignments"])


def test_a_line_many_skills_cover_does_not_absorb_the_late_picks() -> None:
    # One broad line that four mid-aligned skills cover, and three stronger terms that cover no line.
    # The stronger terms' wording shares no theme word (words under four letters name no theme).
    pool = [
        ("skill_broad_a", "reb_a", 5.3, {"G": 0.62}),
        ("skill_broad_b", "reb_b", 5.2, {"G": 0.615}),
        ("skill_broad_c", "reb_c", 5.1, {"G": 0.61}),
        ("skill_broad_d", "reb_d", 5.0, {"G": 0.605}),
        ("skill_top_x", "reb_x", 7.0, {}),
        ("skill_top_y", "reb_y", 6.8, {}),
        ("skill_top_z", "reb_z", 6.6, {}),
    ]
    slots = []
    candidates: dict[str, list[dict[str, Any]]] = {}
    for i in range(1, 5):
        slot_id = f"competencies:skill:{i:02d}"
        slots.append({"slot_id": slot_id, "section_id": "competencies", "metric_required": False, "competency_bundle_id": f"ccb_{i}"})
        candidates[slot_id] = [
            _row(slot_id, f"ccb_{i}", skill, root=root, align=align, covers=covers) for skill, root, align, covers in pool
        ]
    plan = allocate_candidate_sets(
        candidate_sets=candidates, slot_specs=slots, graph_digest="g" * 64, policy_digest="p" * 64, max_fact_reuse=3, max_source_family_share=1.0
    )
    picks = {row["skill_id"] for row in plan["assignments"]}
    # The broad line gets its single most similar skill; the rest follow alignment.
    assert picks == {"skill_broad_a", "skill_top_x", "skill_top_y", "skill_top_z"}
    assert sum(1 for row in plan["assignments"] if "G" in row["jd_requirement_ids"]) == 1


def test_requirement_spreading_is_input_order_independent() -> None:
    baseline = [(row["claim_unit_id"], row["skill_id"]) for row in _spread_case()["assignments"]]
    for seed in (1, 2, 3):
        assert [(row["claim_unit_id"], row["skill_id"]) for row in _spread_case(seed)["assignments"]] == baseline


def test_without_coverage_annotations_the_static_objective_decides() -> None:
    plan = _spread_case()
    for row in plan["assignments"]:
        assert row["jd_requirement_decision"]["basis"] in {
            "covers_pending_jd_requirement",
            "pending_requirement_rows_infeasible",
            "every_requirement_in_reach_has_a_pick",
            "no_competitive_requirement_in_reach",
        }
    stripped: dict[str, list[dict[str, Any]]] = {}
    slots = []
    for i in range(1, 4):
        slot_id = f"competencies:skill:{i:02d}"
        slots.append({"slot_id": slot_id, "section_id": "competencies", "metric_required": False, "competency_bundle_id": "ccb_one"})
        stripped[slot_id] = [
            {
                key: value
                for key, value in _row(slot_id, "ccb_one", skill, root=root, align=align, covers={}).items()
                if not key.startswith("jd_requirement")
            }
            for skill, root, align, _ in _POOL
        ]
    plain = allocate_candidate_sets(
        candidate_sets=stripped, slot_specs=slots, graph_digest="g" * 64, policy_digest="p" * 64, max_fact_reuse=3, max_source_family_share=1.0
    )
    # Alignment order, with the existing one-mechanism preference keeping a third "orch" term out.
    assert {row["skill_id"] for row in plain["assignments"]} == {"skill_orch_1", "skill_orch_2", "skill_unrelated"}
    assert all("jd_requirement_decision" not in row for row in plain["assignments"])


def test_coverage_receipt_records_lines_and_picks() -> None:
    lines = _lines("orchestration", "salary band")
    coverage = assign_requirement_coverage(
        lines, [_vec(1.0, 0.0), _vec(0.0, 1.0)], {"skill_a": _vec(1.0, 0.0)}, match_floor=0.5, coverage_margin=0.02
    )
    extraction = SimpleNamespace(mode="bulleted", lines=tuple(lines))
    receipt = requirement_coverage_receipt(
        status="active", reason="", extraction=extraction, coverage=coverage, model_manifest_tag=_TAG, pool_skill_ids=["skill_a"]
    )
    final = record_requirement_coverage_picks(
        receipt,
        [{"section_id": "competencies", "claim_unit_id": "competencies:skill:01", "skill_id": "skill_a", "jd_requirement_ids": ["jdreq:1"]}],
    )
    assert final["covered_line_count"] == 1
    assert final["unmatched_requirement_ids"] == ["jdreq:2"]
    assert final["uncovered_matchable_requirement_ids"] == []
    assert final["requirement_lines"][0]["picked_skill_ids"] == ["skill_a"]


def test_competencies_pools_are_not_trimmed_before_coverage_ranking() -> None:
    # Eight roots with five skills each: other sections keep about three skills per root.
    rows = [
        {"candidate_id": f"c{i:03d}", "skill_id": f"skill_{i:03d}", "root_id": f"reb_{i % 8}", "metric_outcome_id": "", "fact_id": f"f{i}",
         "proof_strength_raw": 1.0, "target_alignment_score": float(i)}
        for i in range(40)
    ]
    specs = [
        {"slot_id": "competencies:skill:01", "section_id": "competencies"},
        {"slot_id": "headline:skill:01", "section_id": "headline"},
    ]
    ranked = rank_candidate_pools({"competencies:skill:01": rows, "headline:skill:01": rows}, specs)
    assert len(ranked["competencies:skill:01"]) == 40
    assert len(ranked["headline:skill:01"]) < 40


# --- The executive summary's optional gap-fill claim -----------------------------------------


_GAP_SLOT = "executive_summary:claim:04"
_STATED_RESULT = "Cut the time to release a model from weeks to days across regulated teams."


def _exec_row(
    slot_id: str,
    skill: str,
    *,
    root: str,
    lane: str,
    align: float,
    covers: dict[str, float] | None = None,
    claim_text: str = "",
    fact_id: str = "",
    section_id: str = "executive_summary",
    outcome: str = _STATED_RESULT,
) -> dict[str, Any]:
    covers = dict(covers or {})
    fact = fact_id or f"fact_{skill}"
    return {
        "candidate_id": f"cand:{slot_id}:{skill}",
        "section_id": section_id,
        "claim_unit_id": slot_id,
        "skill_id": skill,
        "skill_label": skill.replace("skill_", "").replace("_", " "),
        "fact_id": fact,
        "metric_outcome_id": "",
        "root_id": root,
        "root_claim_text": claim_text,
        "root_claim_outcome": outcome,
        "authority_pass": True,
        "proof_strength_raw": 1.0,
        "target_alignment_score": align,
        "path_confidence_raw": 1.0,
        "source_independence_score": 1.0,
        "employer_lane": lane,
        "source_family": lane,
        "graph_path_ids": [f"root:{root}", f"skill:{skill}", f"fact:{fact}"],
        "edge_ids": [f"edge:{root}:{skill}"],
        "citation_refs": [fact],
        "jd_requirement_ids": sorted(covers),
        "jd_requirement_similarities": covers,
        "jd_requirement_similarity": max(covers.values(), default=0.0),
    }


# The required claims are pinned to three lanes (mean alignment 8.0, so the floor is 6.4) and cover
# lines L1 and L2. The gap-fill candidates probe each qualifying rule.
_REQUIRED_CLAIMS = [
    ("executive_summary:claim:01", "unify", "skill_u1", "reb_u1", 9.0, {"L1": 0.62}),
    ("executive_summary:claim:02", "slalom", "skill_s1", "reb_s1", 7.0, {"L2": 0.60}),
    ("executive_summary:claim:03", "ibm", "skill_i1", "reb_i1", 8.0, {}),
]
_GAP_CANDIDATES = {
    # Unused lane and root, covers uncovered L3, clears the floor.
    "skill_ey_gap": dict(root="reb_ey1", lane="ey", align=7.0, covers={"L3": 0.58}),
    # Covers an uncovered line more closely, but under the floor.
    "skill_ey_weak": dict(root="reb_ey2", lane="ey", align=5.0, covers={"L4": 0.70}),
    # Strong and covering, but from a lane the summary already uses.
    "skill_u2": dict(root="reb_u2", lane="unify", align=8.5, covers={"L5": 0.65}),
    # Strong, but it covers only a line a required claim already covers.
    "skill_ins_l1": dict(root="reb_ins", lane="insurtech", align=7.5, covers={"L1": 0.61}),
}
_FSA_TEXT = "Fellow of the Society of Actuaries (FSA) credential applied to capital modeling."


def _gap_case(
    gap_candidates: dict[str, dict[str, Any]],
    *,
    credential_ids: tuple[str, ...] = (),
    claim3_text: str = "",
    extra_slots: list[dict[str, Any]] | None = None,
    extra_candidates: dict[str, list[dict[str, Any]]] | None = None,
    max_fact_reuse: int = 3,
) -> dict[str, Any]:
    slots: list[dict[str, Any]] = []
    candidates: dict[str, list[dict[str, Any]]] = {}
    for slot_id, lane, skill, root, align, covers in _REQUIRED_CLAIMS:
        slots.append({"slot_id": slot_id, "section_id": "executive_summary", "metric_required": False, "employer_lane": lane})
        text = claim3_text if slot_id.endswith(":03") else ""
        candidates[slot_id] = [_exec_row(slot_id, skill, root=root, lane=lane, align=align, covers=covers, claim_text=text)]
    slots.append(
        {
            "slot_id": _GAP_SLOT,
            "section_id": "executive_summary",
            "metric_required": False,
            "employer_lane": "",
            "optional": True,
            "fill_rule": JD_REQUIREMENT_GAP_FILL_RULE,
            "gap_fill_credential_ids": list(credential_ids),
        }
    )
    pool = [
        _exec_row(_GAP_SLOT, skill, root=root, lane=lane, align=align, covers=covers)
        for _slot_id, lane, skill, root, align, covers in _REQUIRED_CLAIMS
    ] + [_exec_row(_GAP_SLOT, skill, **spec) for skill, spec in gap_candidates.items()]
    candidates[_GAP_SLOT] = pool
    slots.extend(extra_slots or [])
    candidates.update(extra_candidates or {})
    return allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=slots,
        graph_digest="g" * 64,
        policy_digest="p" * 64,
        max_fact_reuse=max_fact_reuse,
        max_source_family_share=1.0,
    )


def _gap_decision(plan: dict[str, Any]) -> dict[str, Any]:
    (decision,) = plan["optional_slot_decisions"]
    return decision


def test_gap_fill_takes_an_unused_lane_that_covers_an_uncovered_line() -> None:
    plan = _gap_case(_GAP_CANDIDATES)
    by_slot = {row["claim_unit_id"]: row for row in plan["assignments"]}
    assert by_slot[_GAP_SLOT]["skill_id"] == "skill_ey_gap"
    decision = _gap_decision(plan)
    assert decision["decision"] == "filled" and decision["reason"] == "covers_uncovered_jd_requirement"
    assert decision["covered_uncovered_requirement_ids"] == ["L3"]
    assert decision["reference_alignment"] == 8.0
    assert decision["alignment_floor"] == pytest.approx(EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR * 8.0)
    assert decision["alignment_floor_applied"] is True
    assert by_slot[_GAP_SLOT]["jd_requirement_decision"]["reason"] == "covers_uncovered_jd_requirement"
    assert plan["budget_receipt"]["required_assignment_count_by_section"]["executive_summary"] == 4
    assert plan["budget_receipt"]["dropped_optional_slot_ids"] == []


def test_gap_fill_is_dropped_when_no_candidate_clears_the_floor() -> None:
    candidates = {k: v for k, v in _GAP_CANDIDATES.items() if k != "skill_ey_gap"}
    plan = _gap_case(candidates)
    assert _GAP_SLOT not in {row["claim_unit_id"] for row in plan["assignments"]}
    decision = _gap_decision(plan)
    assert decision["decision"] == "dropped" and decision["reason"] == "no_candidate_clears_alignment_floor"
    assert decision["strongest_candidate_below_floor"]["skill_id"] == "skill_ey_weak"
    # The summary keeps its three required claims, and the budget owes the dropped slot nothing.
    assert sum(1 for row in plan["assignments"] if row["section_id"] == "executive_summary") == 3
    assert plan["budget_receipt"]["required_assignment_count_by_section"]["executive_summary"] == 3
    assert plan["budget_receipt"]["dropped_optional_slot_ids"] == [_GAP_SLOT]
    assert plan["budget_receipt"]["pass"] is True
    rejected = [row for row in plan["candidate_decisions"] if row["claim_unit_id"] == _GAP_SLOT]
    assert rejected and all(row["reason_codes"] == ["optional_slot_dropped", decision["reason"]] for row in rejected)


_WRITING_GUIDANCE = "Use only role_episode_bundle_id-bound graph evidence; metric_outcome_nodes are the approved metric surface."


@pytest.mark.parametrize("outcome", ["", _WRITING_GUIDANCE], ids=["no_outcome", "writing_guidance"])
def test_gap_fill_refuses_work_that_states_no_result(outcome: str) -> None:
    """The summary's writer states a result in every sentence, so resultless work leaves three claims."""
    gap = {**_GAP_CANDIDATES, "skill_ey_gap": dict(_GAP_CANDIDATES["skill_ey_gap"], outcome=outcome)}
    plan = _gap_case(gap)
    assert _GAP_SLOT not in {row["claim_unit_id"] for row in plan["assignments"]}
    decision = _gap_decision(plan)
    assert (decision["decision"], decision["reason"]) == ("dropped", "no_candidate_states_a_result")
    (refused,) = decision["refused_without_a_stated_result"]
    assert (refused["root_id"], refused["requirement_ids"]) == ("reb_ey1", ["L3"])
    assert (decision["candidate_funnel"]["clears_alignment_floor"], decision["candidate_funnel"]["states_a_result"]) == (1, 0)
    assert "L3" in decision["uncovered_requirement_ids"]
    assert sum(1 for row in plan["assignments"] if row["section_id"] == "executive_summary") == 3


def test_gap_fill_takes_the_next_work_that_states_a_result() -> None:
    gap = {
        "skill_ey_gap": dict(_GAP_CANDIDATES["skill_ey_gap"], outcome=""),
        "skill_ey_next": dict(root="reb_ey3", lane="ey", align=6.8, covers={"L3": 0.55}),
    }
    plan = _gap_case(gap)
    assert {row["claim_unit_id"]: row for row in plan["assignments"]}[_GAP_SLOT]["skill_id"] == "skill_ey_next"
    decision = _gap_decision(plan)
    assert (decision["decision"], decision["reason"]) == ("filled", "covers_uncovered_jd_requirement")
    assert [row["root_id"] for row in decision["refused_without_a_stated_result"]] == ["reb_ey1"]


def test_the_receipt_names_each_line_the_summary_leaves_unmet_and_who_covers_it() -> None:
    lines = _lines("capital models", "risk appetite", "platform")
    vectors = [_vec(1.0, 0.0, 0.0), _vec(0.0, 1.0, 0.0), _vec(0.0, 0.0, 1.0)]
    skills = {"skill_capital": vectors[0], "skill_risk": vectors[1], "skill_platform": vectors[2]}
    coverage = assign_requirement_coverage(lines, vectors, skills, match_floor=0.5, coverage_margin=0.02)
    extraction = SimpleNamespace(mode="bulleted", lines=tuple(lines))
    receipt = requirement_coverage_receipt(status="active", reason="", extraction=extraction, coverage=coverage)
    receipt["executive_summary"] = dict(receipt)
    picks = [("executive_summary", "skill_platform", ["jdreq:3"]), ("competencies", "skill_capital", ["jdreq:1"]), ("ey_bullets", "skill_capital", [])]
    final = record_requirement_coverage_picks(
        receipt,
        [{"section_id": section, "claim_unit_id": f"{section}:1", "skill_id": skill, "jd_requirement_ids": reqs} for section, skill, reqs in picks],
    )
    assert final["executive_summary"]["unmet_requirements"] == [
        {"requirement_id": "jdreq:1", "text": "capital models", "covered_by_sections": ["competencies", "ey_bullets"]},
        {"requirement_id": "jdreq:2", "text": "risk appetite", "covered_by_sections": []},
    ]


def test_an_elevated_credential_the_required_claims_leave_out_wins_without_the_floor() -> None:
    gap = dict(_GAP_CANDIDATES)
    # The credential is the claim, so it needs no stated result either.
    gap["skill_actuarial_credential"] = dict(root="reb_cred", lane="early_career", align=3.0, claim_text=_FSA_TEXT, outcome="")
    plan = _gap_case(gap, credential_ids=("cert_fsa_001",))
    by_slot = {row["claim_unit_id"]: row for row in plan["assignments"]}
    assert by_slot[_GAP_SLOT]["skill_id"] == "skill_actuarial_credential"
    decision = _gap_decision(plan)
    assert decision["reason"] == "covers_uncovered_credential"
    assert decision["covered_uncovered_credential_ids"] == ["cert_fsa_001"]
    assert decision["alignment_floor_applied"] is False
    # Without the credential on the slot, the same row is just a weak row and the line rule decides.
    plain = _gap_case(gap)
    assert {row["claim_unit_id"]: row for row in plain["assignments"]}[_GAP_SLOT]["skill_id"] == "skill_ey_gap"


def test_a_credential_a_required_claim_already_names_is_not_a_gap() -> None:
    gap = dict(_GAP_CANDIDATES)
    gap["skill_actuarial_credential"] = dict(root="reb_cred", lane="early_career", align=3.0, claim_text=_FSA_TEXT)
    plan = _gap_case(gap, credential_ids=("cert_fsa_001",), claim3_text=_FSA_TEXT)
    decision = _gap_decision(plan)
    assert decision["uncovered_credential_ids"] == []
    assert decision["reason"] == "covers_uncovered_jd_requirement"
    assert {row["claim_unit_id"]: row for row in plan["assignments"]}[_GAP_SLOT]["skill_id"] == "skill_ey_gap"


def test_gap_fill_never_takes_a_row_a_required_slot_needs() -> None:
    # A later required headline slot can only use the gap row's skill, or a row sharing its fact.
    headline = "headline:skill:01"
    headline_rows = [
        _exec_row(headline, "skill_ey_gap", root="reb_ey1", lane="ey", align=7.0, section_id="headline"),
        _exec_row(headline, "skill_ey_twin", root="reb_ey1", lane="ey", align=6.9, fact_id="fact_skill_ey_gap", section_id="headline"),
    ]
    extra_slots = [{"slot_id": headline, "section_id": "headline", "metric_required": False}]
    only_gap = {"skill_ey_gap": _GAP_CANDIDATES["skill_ey_gap"]}
    plan = _gap_case(only_gap, extra_slots=extra_slots, extra_candidates={headline: headline_rows}, max_fact_reuse=1)
    by_slot = {row["claim_unit_id"]: row for row in plan["assignments"]}
    assert by_slot[headline]["fact_id"] == "fact_skill_ey_gap"
    assert _GAP_SLOT not in by_slot
    assert _gap_decision(plan)["reason"] == "every_qualifying_candidate_blocks_a_required_slot"
    # With a second qualifying row the slot is filled from it instead of being dropped.
    second = dict(only_gap, skill_ey_gap_2=dict(root="reb_ey3", lane="ey", align=6.8, covers={"L3": 0.57}))
    plan = _gap_case(second, extra_slots=extra_slots, extra_candidates={headline: headline_rows}, max_fact_reuse=1)
    by_slot = {row["claim_unit_id"]: row for row in plan["assignments"]}
    assert by_slot[headline]["fact_id"] == "fact_skill_ey_gap"
    assert by_slot[_GAP_SLOT]["skill_id"] == "skill_ey_gap_2"


def test_gap_fill_without_coverage_or_credentials_is_dropped() -> None:
    slots = []
    candidates: dict[str, list[dict[str, Any]]] = {}
    for slot_id, lane, skill, root, align, _covers in _REQUIRED_CLAIMS:
        slots.append({"slot_id": slot_id, "section_id": "executive_summary", "metric_required": False, "employer_lane": lane})
        row = _exec_row(slot_id, skill, root=root, lane=lane, align=align)
        candidates[slot_id] = [{k: v for k, v in row.items() if not k.startswith("jd_requirement")}]
    slots.append({"slot_id": _GAP_SLOT, "section_id": "executive_summary", "optional": True, "fill_rule": JD_REQUIREMENT_GAP_FILL_RULE})
    row = _exec_row(_GAP_SLOT, "skill_ey_gap", root="reb_ey1", lane="ey", align=9.0)
    candidates[_GAP_SLOT] = [{k: v for k, v in row.items() if not k.startswith("jd_requirement")}]
    plan = allocate_candidate_sets(
        candidate_sets=candidates, slot_specs=slots, graph_digest="g" * 64, policy_digest="p" * 64, max_fact_reuse=3, max_source_family_share=1.0
    )
    assert _gap_decision(plan)["reason"] == "requirement_coverage_unavailable"
    assert len(plan["assignments"]) == 3


def test_gap_fill_pool_keeps_only_rows_its_rule_can_take() -> None:
    rows = [
        _exec_row(_GAP_SLOT, "skill_line", root="reb_a", lane="ey", align=5.0, covers={"L1": 0.6}),
        _exec_row(_GAP_SLOT, "skill_credential", root="reb_b", lane="early_career", align=2.0, claim_text=_FSA_TEXT),
        _exec_row(_GAP_SLOT, "skill_neither", root="reb_c", lane="ibm", align=9.0),
    ]
    spec = {"slot_id": _GAP_SLOT, "section_id": "executive_summary", "fill_rule": JD_REQUIREMENT_GAP_FILL_RULE}
    kept = rank_candidate_pools({_GAP_SLOT: rows}, [dict(spec, gap_fill_credential_ids=["cert_fsa_001"])])[_GAP_SLOT]
    assert [row["skill_id"] for row in kept] == ["skill_line", "skill_credential"]
    kept = rank_candidate_pools({_GAP_SLOT: rows}, [spec])[_GAP_SLOT]
    assert [row["skill_id"] for row in kept] == ["skill_line"]
