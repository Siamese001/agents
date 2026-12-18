"""The Skills producer hands the writer clear, backed content under one count rule.

Pins the B1 findings: an engine-internal skill name stays out of Skills terms but keeps backing other
sections (ADV3-1); a category header names only what its own skills back (ADV3-2); one term-length and
category-count rule feeds the producer, the prompt and the checks (ADV3-3, ADV4-5); and the compiled
allocated Skills prompt restates no conflicting count, id prefix or label offer.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
from apps_rg.fact_inventory.skills_graph.graph_builder import (
    SKILLS_DISPLAY_NAME_CONFIRMED_AT_FIELD,
    SKILLS_DISPLAY_NAME_CONFIRMED_BY_FIELD,
    SKILLS_DISPLAY_NAME_FIELD,
)
from apps_rg.repository_layout import repository_root
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    COMPETENCIES_CATEGORY_COUNT_MAX,
    COMPETENCIES_CATEGORY_COUNT_MIN,
    COMPETENCIES_TERM_MAX_WORDS,
    COMPETENCIES_TERM_MIN_WORDS,
    COMPETENCIES_TERMS_PER_CATEGORY_MAX,
    COMPETENCIES_TERMS_PER_CATEGORY_MIN,
    competencies_shape_rule,
    competencies_term_word_rule,
)
from apps_rg.runtime.sections.competency_category_labels import (
    apply_backed_category_header,
    backed_category_header,
)
from apps_rg.runtime.sections.competency_skill_clarity import (
    coined_internal_name_in,
    coined_internal_names_from_rows,
    skill_name_cold_reader_clear,
    skill_row_cold_reader_clear,
    skills_excluded_for_unclear_names,
)

REPO = repository_root(Path(__file__))
GATE_MESH = "skill_runtime_gate_mesh_design"


def _graph_row(skill_id: str) -> dict[str, Any]:
    return next(r for r in load_augmented_skills_graph()["skill_rows"] if r.get("skill_id") == skill_id)


def _engine_row(**extra: Any) -> dict[str, Any]:
    row = {
        "skill_id": "skill_synthetic_mesh",
        "capability": "Runtime gate mesh design",
        "repo_evidence_files": ["apps_rg/runtime/validators/"],
        "source_concepts": ["GateMesh"],
        "source_snippets": ["Runtime GateMesh with verdict contracts."],
    }
    row.update(extra)
    return row


# --- ADV3-1: engine-internal skill names stay out of Skills terms -------------------------------


def test_the_engine_internal_skill_is_excluded_from_skills_terms_but_still_backs_bullets() -> None:
    from apps_rg.runtime.sections.competency_capability_evidence import is_held_internal_competency_skill_id
    from apps_rg.runtime.sections.competency_term_slots import competency_bundle_eligible

    assert skill_name_cold_reader_clear(GATE_MESH) is False
    assert GATE_MESH in skills_excluded_for_unclear_names()
    assert is_held_internal_competency_skill_id(GATE_MESH) is True
    assert not competency_bundle_eligible(
        "ccb_llmops_reliability", root_id="reb_slalom_agentic_client_delivery", skill_id=GATE_MESH
    )
    # Plain-named engine skills stay eligible for Skills.
    for clear in ("skill_replayable_runtime_design", "skill_graph_aware_relationship_grounding"):
        assert skill_name_cold_reader_clear(clear) is True, clear

    # The graph and ledger are untouched: the skill keeps its bullet sections, and only Skills
    # (competencies) modules read the clarity predicate.
    row = _graph_row(GATE_MESH)
    assert {"unify_bullets", "slalom_bullets"} <= set(row.get("allowed_sections") or ())
    src = REPO / "src" / "apps_rg"
    readers = {
        p.relative_to(src).as_posix()
        for p in src.rglob("*.py")
        if re.search(r"\b(is_held_internal_competency_skill_id|skill_name_cold_reader_clear)\b", p.read_text(encoding="utf-8"))
    }
    assert readers and all("competenc" in path for path in readers), readers


def test_coined_names_come_from_graph_data_not_a_list() -> None:
    engine = _engine_row()
    assert coined_internal_names_from_rows([engine]) == {"gatemesh": "GateMesh"}
    # A name the resume vocabulary writes is public, never coined.
    assert coined_internal_names_from_rows([engine], ["Designed a gate mesh for regulated releases."]) == {}
    resume_row = {"skill_id": "skill_resume", "capability": "Gate mesh operations", "repo_evidence_files": []}
    assert coined_internal_names_from_rows([engine, resume_row]) == {}
    # A skill the graph did not learn from the engine is never held by this rule.
    names = coined_internal_names_from_rows([engine])
    assert skill_row_cold_reader_clear({**engine, "repo_evidence_files": []}, names) is True
    assert skill_row_cold_reader_clear(engine, names) is False


def test_an_operator_approved_display_name_readmits_an_unclear_skill() -> None:
    engine = _engine_row()
    names = coined_internal_names_from_rows([engine])
    approved = {
        SKILLS_DISPLAY_NAME_FIELD: "Layered runtime quality gates",
        SKILLS_DISPLAY_NAME_CONFIRMED_BY_FIELD: "operator",
        SKILLS_DISPLAY_NAME_CONFIRMED_AT_FIELD: "2026-12-18T00:00:00Z",
    }
    assert skill_row_cold_reader_clear({**engine, **approved}, names) is True
    # Without operator provenance, or when the display name is itself internal, nothing changes.
    assert skill_row_cold_reader_clear({**engine, **approved, SKILLS_DISPLAY_NAME_CONFIRMED_BY_FIELD: "agent"}, names) is False
    assert skill_row_cold_reader_clear({**engine, **approved, SKILLS_DISPLAY_NAME_CONFIRMED_AT_FIELD: ""}, names) is False
    assert skill_row_cold_reader_clear({**engine, **approved, SKILLS_DISPLAY_NAME_FIELD: "GateMesh controls"}, names) is False
    # The live graph carries no display names yet: none were added on the operator's behalf.
    assert not any(str(r.get(SKILLS_DISPLAY_NAME_FIELD) or "").strip() for r in load_augmented_skills_graph()["skill_rows"])


def test_the_x2_shorthand_gate_reads_the_same_names_as_the_producer() -> None:
    from apps_rg.runtime.validators.competencies_x2 import find_opaque_internal_shorthand

    # Run 46's saved draft term.
    assert find_opaque_internal_shorthand("Runtime gate mesh design and verdict contracts") == "GateMesh"
    assert coined_internal_name_in("GateMesh verdict contracts") == "GateMesh"
    assert find_opaque_internal_shorthand("Replayable runtime design with proof bundles") is None
    # Verified proof text that writes the name makes it resume vocabulary for that check.
    assert find_opaque_internal_shorthand("Runtime gate mesh design", "built a gate mesh for releases") is None


# --- ADV3-2: headers claim only what the category's skills back ---------------------------------


def test_headers_keep_only_backed_facets_and_drop_when_nothing_is_backed() -> None:
    header = "Cloud Architecture, Streaming & DevSecOps"
    assert backed_category_header(header, "AWS cloud migration and microservices") == "Cloud Architecture"
    assert backed_category_header(header, "cloud platform with integrated code scanning") == "Cloud Architecture & DevSecOps"
    # A word that merely starts like a facet word does not back it.
    assert backed_category_header(header, "cloud reporting streamlining") == "Cloud Architecture"
    assert backed_category_header("AI Evaluation, Observability & Production Reliability", "Replayable runtime design") == ""
    assert backed_category_header("A Header The Producer Never Writes", "") == "A Header The Producer Never Writes"

    # The category's graph skills back the header, never the writer's own term wording.
    cat = {
        "competency_bundle_id": "ccb_llmops_reliability",
        "resume_display_label": "AI Evaluation, Observability & Production Reliability",
        "terms": [{"text": "Evaluation and observability for production AI", "source_skill_ids": ["skill_replayable_runtime_design"]}],
    }
    apply_backed_category_header(cat)
    assert "resume_display_label" not in cat


def test_the_writer_judge_and_section_share_one_header_decision() -> None:
    from apps_rg.runtime.judges.competencies_x1d import _sanitize_categories_for_judge_packet
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        align_competency_category_display_labels,
        allocated_competency_category_headers,
    )

    units = [
        ("competencies:skill:01", "ccb_distributed_systems_engineering", "skill_sr_cloud_data_platform_engineering", "fact_engineering_platform_005"),
        ("competencies:skill:02", "ccb_distributed_systems_engineering", "skill_ibm_automated_release_pipelines", "fact_data_analytics_003"),
        ("competencies:skill:03", "ccb_distributed_systems_engineering", "skill_sr_microservices_integration_platform", "fact_data_analytics_003"),
        ("competencies:skill:04", "ccb_llmops_reliability", "skill_replayable_runtime_design", "fact_engineering_platform_001"),
    ]
    rows = [
        {"section_id": "competencies", "claim_unit_id": u, "competency_bundle_id": b, "skill_id": s, "fact_id": f}
        for u, b, s, f in units
    ]
    profile = "svp_agentic_engineering"
    headers = allocated_competency_category_headers(rows, target_role_profile=profile)
    assert headers == {
        "ccb_distributed_systems_engineering": "Cloud Architecture & DevSecOps",
        "ccb_llmops_reliability": "",
    }

    cats = [
        {
            "competency_bundle_id": b,
            "category_label": "Data & Analytics Modernization" if b.startswith("ccb_dist") else "LLMOps & Reliability",
            "terms": [
                {"text": f"Writer phrase {u}", "allocation_claim_unit_id": u, "source_skill_ids": [s], "source_fact_id": f, "source_fact_ids": [f]}
                for u, bb, s, f in units
                if bb == b
            ],
        }
        for b in dict.fromkeys(b for _, b, _, _ in units)
    ]
    aligned = align_competency_category_display_labels({"competencies": [dict(c) for c in cats]}, target_role_profile=profile)
    by_bundle = {c["competency_bundle_id"]: c for c in aligned["competencies"]}
    for bundle_id, header in headers.items():
        assert str(by_bundle[bundle_id].get("resume_display_label") or "") == header, bundle_id
    packet = {c["competency_bundle_id"]: c for c in _sanitize_categories_for_judge_packet(cats, allowed_fact_packet=None, target_role_profile=profile)}
    assert packet["ccb_distributed_systems_engineering"]["category_label"] == "Cloud Architecture & DevSecOps"
    assert packet["ccb_llmops_reliability"]["category_label"] == "LLMOps & Reliability"


# --- ADV3-3 / ADV4-5: one count rule ----------------------------------------------------------------


def test_one_term_length_and_category_count_rule() -> None:
    from apps_rg.runtime.sections import competencies_rigor
    from apps_rg.runtime.sections.section_product_shape_ssot import _competencies_shape
    from apps_rg.runtime.validators.competencies_x2 import COMPETENCY_TERM_MAX_WORDS, _term_compact_phrase_ok

    assert (competencies_rigor.MIN_CATEGORY_COUNT, competencies_rigor.MAX_CATEGORY_COUNT) == (
        COMPETENCIES_CATEGORY_COUNT_MIN,
        COMPETENCIES_CATEGORY_COUNT_MAX,
    )
    assert (competencies_rigor.MIN_ITEMS_PER_CATEGORY, competencies_rigor.MAX_ITEMS_PER_CATEGORY) == (
        COMPETENCIES_TERMS_PER_CATEGORY_MIN,
        COMPETENCIES_TERMS_PER_CATEGORY_MAX,
    )
    assert COMPETENCY_TERM_MAX_WORDS == COMPETENCIES_TERM_MAX_WORDS
    word_rule = f"{COMPETENCIES_TERM_MIN_WORDS}-{COMPETENCIES_TERM_MAX_WORDS} words"
    assert competencies_term_word_rule() == word_rule
    assert word_rule in competencies_shape_rule() and word_rule in competencies_shape_rule({"ccb_a": 1})
    assert word_rule in _competencies_shape().shape_summary

    def ok(words: int) -> bool:
        return _term_compact_phrase_ok(" ".join(["capability"] * words), primary_fact_id="", proof_blob_lower="")[0]

    assert [ok(n) for n in range(2, COMPETENCIES_TERM_MAX_WORDS + 2)] == (
        [False] * (COMPETENCIES_TERM_MIN_WORDS - 2)
        + [True] * (COMPETENCIES_TERM_MAX_WORDS - COMPETENCIES_TERM_MIN_WORDS + 1)
        + [False]
    )


def test_the_allocated_shape_rule_follows_the_plan() -> None:
    planned = competencies_shape_rule({"ccb_a": 3, "ccb_b": 1})
    assert planned.startswith("EXACTLY these 4 terms in 2 categories")
    assert f"fewer than {COMPETENCIES_TERMS_PER_CATEGORY_MIN} rows is complete as planned" in planned
    assert "complete as planned" not in competencies_shape_rule({"ccb_a": 3, "ccb_b": 3})


@pytest.fixture()
def compiled_allocated_prompt() -> str:
    from apps_rg.runtime.product_evidence_authority import build_evidence_authority
    from apps_rg.runtime.sections.competencies_pa import compile_competencies_prompt
    from apps_rg.runtime.sections.competency_capability_evidence import attach_competency_bundles_to_proof_pool_metadata
    from apps_rg.runtime.sections.graph_role_episode_selector import build_selected_graph_evidence_plan_for_section
    from apps_rg.runtime.spine.front_contracts import activate_fixture_dev_bypass, deactivate_fixture_dev_bypass

    plan, _, _ = build_selected_graph_evidence_plan_for_section(
        repo_root=REPO,
        section_id="competencies",
        target_role="SVP Engineering",
        jd_text="agentic multi-agent GraphRAG runtime platform control plane",
        briefing_text="regulated enterprise",
    )
    units = [
        ("ccb_agentic_platforms", "skill_governed_agentic_systems_architecture", "fact_slalom_001"),
        ("ccb_agentic_platforms", "skill_sandboxed_execution_design", "fact_slalom_001"),
        ("ccb_agentic_platforms", "skill_risk_and_hitl_route_posture", "fact_slalom_010"),
        ("ccb_llmops_reliability", "skill_replayable_runtime_design", "fact_engineering_platform_001"),
        ("ccb_distributed_systems_engineering", "skill_sr_cloud_data_platform_engineering", "fact_engineering_platform_005"),
        ("ccb_distributed_systems_engineering", "skill_ibm_automated_release_pipelines", "fact_data_analytics_003"),
        ("ccb_distributed_systems_engineering", "skill_sr_microservices_integration_platform", "fact_data_analytics_003"),
    ]
    plan["allocation_assignments"] = [
        {"section_id": "competencies", "claim_unit_id": f"competencies:skill:{i:02d}", "competency_bundle_id": b, "skill_id": s, "fact_id": f}
        for i, (b, s, f) in enumerate(units, 1)
    ]
    meta: dict[str, Any] = {
        "proof_pool_type": "augmented_skills_graph",
        "graph_ref": "apps_rg/fact_inventory/master_skills_arsenal_ledger.json",
        "skills_authority_status": "PASS",
        "selected_graph_evidence_plan": plan,
    }
    meta["evidence_authority"] = build_evidence_authority(
        graph_ref=str(meta["graph_ref"]),
        ledger_ref="apps_rg/fact_inventory/candidate_fact_ledger.json",
        skills_authority_status="PASS",
    )
    meta = attach_competency_bundles_to_proof_pool_metadata(meta, section_id="competencies")
    fact_ids = sorted({f for _, _, f in units})
    os.environ.setdefault("PYTEST_CURRENT_TEST", "test_competencies_clear_backed_terms")
    activate_fixture_dev_bypass(non_product_certified=True)
    try:
        out = compile_competencies_prompt(
            {
                "product_visible": False,
                "run_id": "competencies_clear_backed_terms",
                "target_title": "SVP Engineering",
                "target_company": "Synthetic Enterprise Corp.",
                "jd_text": "enterprise AI platform",
                "briefing": "regulated enterprise",
                "selected_fact_plan": {"section_id": "competencies", "selection_method": "test", "required_fact_ids": fact_ids, "facts": []},
                "proof_pool_metadata": meta,
                "allowed_fact_ids": fact_ids,
            },
            companion_context="",
            fact_lines="\n".join(f"- {fid}: verified fact" for fid in fact_ids),
            run_id="competencies_clear_backed_terms",
        )
    finally:
        deactivate_fixture_dev_bypass()
    return "\n".join(str(m.get("content") or "") for m in out.artifact.messages)


def test_the_compiled_allocated_skills_prompt_has_no_contradictions(compiled_allocated_prompt: str) -> None:
    text = compiled_allocated_prompt
    assert "ALLOCATED_TERM_TABLE (the competencies section is EXACTLY these 7 terms in 3 categories" in text
    assert "MODE: Competencies allocated" in text
    # One term length; the X2 category band appears only in PRODUCT_SHAPE, which defers to the table.
    ranges = re.findall(r"\b(\d)\s*(?:-|–|to)\s*(\d)\b", text)
    word_range = (str(COMPETENCIES_TERM_MIN_WORDS), str(COMPETENCIES_TERM_MAX_WORDS))
    x2_band = {
        (str(COMPETENCIES_CATEGORY_COUNT_MIN), str(COMPETENCIES_CATEGORY_COUNT_MAX)),
        (str(COMPETENCIES_TERMS_PER_CATEGORY_MIN), str(COMPETENCIES_TERMS_PER_CATEGORY_MAX)),
    }
    assert set(ranges) <= {word_range} | x2_band, ranges
    for line in text.splitlines():
        if any(f"{a}-{b}" in line for a, b in x2_band):
            assert "ALLOCATED_TERM_TABLE, when present, fixes the exact shape" in line, line
    for stale in ("bul_* only", "bul_*", "display_label_candidate", "seven differentiated", "emit 6 or 7", "5-7 word", "2–5"):
        assert stale not in text, stale
    # Headers: each stated once per bundle, backed by its skills; no unbacked DevSecOps/streaming/evaluation claim.
    assert 'resume_display_label: "Cloud Architecture &amp; DevSecOps"' in text or 'resume_display_label: "Cloud Architecture & DevSecOps"' in text
    assert "Streaming" not in text and "Observability" not in text
    assert 'competency_bundle_id=ccb_llmops_reliability (category_label: "LLMOps' in text
    assert re.search(r"competency_bundle_id=ccb_llmops_reliability \([^)]*resume_display_label", text) is None
    assert GATE_MESH not in text
