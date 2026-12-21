"""W4 — executable manifest coverage across all generated lanes."""

from __future__ import annotations

from apps_rg.runtime.internal.generated_lane_rollup import GENERATED_LANES
from apps_rg.runtime.sections.section_prompt_authority_ssot import (
    EXECUTABLE_PROMPT_SOURCES,
    ROLE_EPISODE_COMPILED_PROMPT,
    assert_all_generated_lanes_executable_corpus_non_empty,
    collect_executable_prompt_corpus,
    role_episode_writer_lanes,
)


def test_executable_prompt_sources_cover_all_generated_lanes() -> None:
    assert set(EXECUTABLE_PROMPT_SOURCES) == set(GENERATED_LANES)
    role_episode = role_episode_writer_lanes()
    assert role_episode, "no generated lane is written by the role-episode compiler"
    for lane in GENERATED_LANES:
        sources = EXECUTABLE_PROMPT_SOURCES[lane]
        assert sources, f"{lane}: missing sources"
        kinds = {s["kind"] for s in sources}
        if lane in role_episode:
            # The role-episode writer is sent its compiled prompt and nothing else (no YAML template).
            assert kinds == {ROLE_EPISODE_COMPILED_PROMPT}, lane
        else:
            assert "yaml_template" in kinds


def test_headline_executable_corpus_includes_u0_snippet() -> None:
    corpus = collect_executable_prompt_corpus("headline")
    assert "SVP Engineering" in corpus
    assert "headline_line" in corpus
    assert len(corpus.strip()) >= 200


def test_assert_all_generated_lanes_executable_corpus_non_empty() -> None:
    assert_all_generated_lanes_executable_corpus_non_empty()
