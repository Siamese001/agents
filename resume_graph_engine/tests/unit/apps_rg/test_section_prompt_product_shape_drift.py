"""Prompt/code product-shape drift guard for all generated lanes."""
# apps-test-model: APP CONTRACT

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from apps_rg.repository_layout import resolve_apps_rg_path
from apps_rg.runtime.internal.generated_lane_rollup import GENERATED_LANES
from apps_rg.runtime.sections.section_product_shape_ssot import (
    EXEC_SUMMARY_MAX_SENTENCES,
    EXEC_SUMMARY_MAX_WORDS,
    EXEC_SUMMARY_MIN_SENTENCES,
    HEADLINE_WORD_MAX,
    HEADLINE_WORD_MIN,
    section_product_shape,
)
from apps_rg.runtime.sections.section_prompt_drift_audit import (
    audit_all_generated_lanes,
    assert_zero_drift,
)
from apps_rg.runtime.validators.executive_summary_x2 import (
    EXEC_SUMMARY_MAX_SENTENCES as X2_MAX_SENT,
    EXEC_SUMMARY_MAX_WORDS as X2_MAX_WORDS,
    EXEC_SUMMARY_MIN_SENTENCES as X2_MIN_SENT,
)
from apps_rg.runtime.reasoning.employment_bullet_pool import (
    SC_PATH_COUNT_BY_LANE,
    max_sc_path_count_for_lane,
)
from tests.unit.apps_rg.section_rigor.lane_registry import spec_for_lane


def test_ssot_imports_match_x2_constants() -> None:
    assert EXEC_SUMMARY_MIN_SENTENCES == X2_MIN_SENT
    assert EXEC_SUMMARY_MAX_SENTENCES == X2_MAX_SENT
    assert EXEC_SUMMARY_MAX_WORDS == X2_MAX_WORDS


def test_all_generated_lanes_have_product_shape() -> None:
    for lane in GENERATED_LANES:
        shape = section_product_shape(lane)
        assert shape.section_id == lane


def test_zero_template_drift_all_lanes() -> None:
    assert_zero_drift()


def test_drift_audit_reports_no_violations() -> None:
    violations = audit_all_generated_lanes()
    assert violations == [], "\n".join(f"{v.section_id}:{v.kind}:{v.detail}" for v in violations)


@pytest.mark.parametrize("lane", list(GENERATED_LANES))
def test_critical_gates_cover_ssot_product_shape(lane: str) -> None:
    shape = section_product_shape(lane)
    spec = spec_for_lane(lane)
    missing = [g for g in shape.required_gate_ids if g not in spec.critical_gates]
    assert not missing, f"{lane} missing critical gates: {missing}"


def test_unify_pool_shape_ssot() -> None:
    shape = section_product_shape("unify_bullets")
    assert str(SC_PATH_COUNT_BY_LANE["unify_bullets"]) in shape.shape_summary
    assert str(max_sc_path_count_for_lane("unify_bullets")) in shape.shape_summary
    assert "adaptive" in shape.shape_summary
    assert "Claude" in shape.shape_summary
    assert "HEAVY" not in shape.shape_summary


def test_ibm_pool_shape_ssot() -> None:
    shape = section_product_shape("ibm_bullets")
    assert str(SC_PATH_COUNT_BY_LANE["ibm_bullets"]) in shape.shape_summary
    assert str(max_sc_path_count_for_lane("ibm_bullets")) in shape.shape_summary
    assert "adaptive" in shape.shape_summary
    assert "HEAVY" not in shape.shape_summary


@pytest.mark.parametrize("lane", ["unify_bullets", "ibm_bullets"])
def test_pool_compile_hints_use_self_consistency_label(lane: str) -> None:
    shape = section_product_shape(lane)
    combined = " ".join((shape.shape_summary, *shape.compile_hints))
    assert "self-consistency pool" in combined
    assert "sc_pool_paths=" in combined
    assert "sc_max_paths=" in combined
    assert "RetiredProvider pool" not in combined
    assert "retired_provider_pool_paths=" not in combined


def test_headline_word_band_ssot() -> None:
    shape = section_product_shape("headline")
    assert f"{HEADLINE_WORD_MIN}-{HEADLINE_WORD_MAX}" in shape.shape_summary


@pytest.mark.parametrize("lane,expected_count", [("slalom_bullets", 4), ("insurtech_bullets", 2)])
def test_role_episode_bullet_prompts_require_unique_source_fact_ids(lane: str, expected_count: int) -> None:
    """The unique-proof contract is the selector's (PRODUCT_SHAPE); the writer is told the bullet count.

    The lane's YAML template (``unique_source_fact_ids_required``, "one final bullet per proof fact") is
    never sent to the role-episode writer, so its words are not the writer's prompt.
    """
    from apps_rg.runtime.sections.section_prompt_authority_ssot import (
        collect_executable_prompt_corpus,
    )

    shape = section_product_shape(lane)
    block = " ".join((shape.shape_summary, *shape.compile_hints))
    corpus = collect_executable_prompt_corpus(lane)

    assert f"{expected_count} unique source_fact_ids" in block
    assert "duplicate selections are not a pass" in block
    assert f"Return JSON with exactly {expected_count} bullets" in corpus
    assert "unique_source_fact_ids_required" not in corpus


def test_product_shape_block_format() -> None:
    from apps_rg.runtime.sections.section_product_shape_ssot import format_product_shape_prompt_block

    block = format_product_shape_prompt_block("executive_summary")
    assert "PRODUCT_SHAPE" in block
    assert "Bounds gates" in block
    assert "Proof gates" in block
    assert "Style gates" in block
    assert "x2_exec_summary_sentence_band" in block
    assert "x2_exec_summary_visual_char_band" in block
    assert "x2_exec_summary_paragraph_max_words" in block
    assert "fit_to_evidence" in block
    assert f"max {EXEC_SUMMARY_MAX_WORDS} words" in block


def test_exec_summary_declarative_contract_word_cap_matches_ssot() -> None:
    path = resolve_apps_rg_path(
        Path(__file__).resolve().parents[3],
        "prompt_assembly",
        "section_contracts",
        "executive_summary_contract.yaml",
    )
    data = yaml.safe_load(path.read_text(encoding="utf-8"))

    assert data["length"]["paragraph_max_words"] == EXEC_SUMMARY_MAX_WORDS


@pytest.mark.parametrize("lane", list(GENERATED_LANES))
def test_product_shape_gate_ids_subset_of_lane_critical(lane: str) -> None:
    from apps_rg.runtime.sections.section_product_shape_ssot import product_shape_gate_ids_for_lane

    spec = spec_for_lane(lane)
    missing = product_shape_gate_ids_for_lane(lane) - spec.critical_gates
    assert not missing, f"{lane} SSOT gates not in lane_registry: {sorted(missing)}"


def test_compiled_prompt_includes_product_shape_block() -> None:
    from apps_rg.runtime.dispatch.input_authority_prompt_block import (
        augment_section_compiled_with_input_authority,
    )
    from apps_rg.prompt_assembly.contracts import CompiledPromptArtifact

    art = CompiledPromptArtifact(
        template_id="executive_summary.generate_scratch_v1",
        messages=[{"role": "user", "content": "base prompt"}],
    )
    from apps_rg.runtime.bindings.section_prompt_adapter import SectionCompiledPrompt

    compiled = SectionCompiledPrompt(
        section_id="executive_summary",
        apps_rg_prompt_template_ref="apps_rg/prompt_assembly/templates/executive_summary.generate_scratch_v1.yaml",
        artifact=art,
    )
    out = augment_section_compiled_with_input_authority(
        compiled,
        allowed_source_fact_ids=["bul_unify_001"],
        skills_authority_metadata={
            "evidence_authority": {
                "authority": "augmented_skills_graph",
                "graph_ref": "artifacts/adg/augmented_skills_graph.json",
                "ledger_ref": "artifacts/adg/candidate_fact_ledger.json",
                "skills_authority_status": "PASS",
            },
            "augmented_skills_graph_present": True,
            "graph_ref": "artifacts/adg/augmented_skills_graph.json",
            "graph_version": "test",
        },
    )
    content = str(out.artifact.messages[-1]["content"])
    assert "PRODUCT_SHAPE" in content
    assert "INPUT_AUTHORITY" in content
    # The block states today's bands (sentence and character), read from the shape SSOT; it matched the
    # retired 420 only through the stale gate id x2_v2_visual_char_band_420_to_680 (contracts/x2_gate_ids.py).
    from apps_rg.runtime.sections.section_product_shape_ssot import (
        EXEC_SUMMARY_MAX_CHARS,
        EXEC_SUMMARY_MAX_SENTENCES,
        EXEC_SUMMARY_MIN_CHARS,
        EXEC_SUMMARY_MIN_SENTENCES,
    )

    assert f"sentence_band={EXEC_SUMMARY_MIN_SENTENCES}-{EXEC_SUMMARY_MAX_SENTENCES}" in content
    assert f"char_band={EXEC_SUMMARY_MIN_CHARS}-{EXEC_SUMMARY_MAX_CHARS}" in content
    assert not re.search(r"\b420\b|3\s+to\s+4\s+sentences", content, re.IGNORECASE)
    assert not re.search(r"2\s*[-–]\s*3\s+dense\s+sentences\s+by\s+default", content, re.IGNORECASE)
