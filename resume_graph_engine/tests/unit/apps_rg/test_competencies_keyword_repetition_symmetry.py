"""The Skills keyword-repetition gate, the repair prompts that cite it, and the deterministic term
reducer all count the same words (INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY).

Before this contract the gate counted function words such as "with", while both repair prompts
filtered them out. Every live writer draft failed the gate on "with" alone, which forced a
whole-table rewrite whose instructions could not name the word it had to remove.
"""

from __future__ import annotations

import copy
from pathlib import Path

from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as ssot
from apps_rg.runtime.sections import competencies_lane_runtime, competencies_rigor
from apps_rg.runtime.sections.competencies_lane_runtime import reduce_competency_keyword_stuffing
from apps_rg.runtime.sections.competencies_rigor import (
    check_competencies_keyword_repetition_limit,
    competency_content_word_counts,
    competency_content_words,
    competency_overloaded_words,
)

_LANE_EXECUTION = (
    Path(competencies_rigor.__file__).resolve().parent / "competencies_lane_execution.py"
)

# A live writer draft (allocated-only mode). "with" appears in six terms; no content word appears
# more than three times, so the grid is within the limit.
_LIVE_WRITER_GRID: list[dict] = [
    {
        "category_label": "Governed Agentic AI Platform Architecture",
        "terms": [
            "Multi-agent handoffs separating proposal from execution",
            "Agentic control plane routing and enforcement",
            "Managed multi-agent workflow joins and checkpoints",
        ],
    },
    {
        "category_label": "AI Governance, Risk & Compliance",
        "terms": [
            "Continue, repair, or rollback output decisions",
            "Human override and escalation for agents",
            "Layered execution checks with structured verdicts",
        ],
    },
    {
        "category_label": "Enterprise AI, Analytics & Knowledge Systems",
        "terms": [
            "Hybrid evidence retrieval for grounded answers",
            "Graph-aware analysis of system dependency impact",
            "Context engineering with bounded evidence contracts",
        ],
    },
    {
        "category_label": "AI Evaluation, Observability & Production Reliability",
        "terms": [
            "Replayable execution runs with proof records",
            "Default-deny gates for unverified release results",
            "Independent judging with one final disposition",
        ],
    },
    {
        "category_label": "Cloud Architecture & DevSecOps",
        "terms": [
            "Cloud-native architecture and data platform engineering",
            "Automated release pipelines with code scanning",
            "DevSecOps security scanning for containerized workloads",
        ],
    },
    {
        "category_label": "Executive AI & Engineering Leadership",
        "terms": [
            "Scaling distributed engineering and data organizations",
            "Enterprise workflow adoption with built-in auditability",
            "Productizing agentic platforms for enterprise workflows",
        ],
    },
]


def _grid(*categories: list[str]) -> list[dict]:
    return [
        {"category_label": f"Category {i}", "terms": list(terms)}
        for i, terms in enumerate(categories, start=1)
    ]


def test_function_words_never_count_toward_the_limit() -> None:
    counts = competency_content_word_counts(_LIVE_WRITER_GRID)
    assert "with" not in counts
    assert check_competencies_keyword_repetition_limit(_LIVE_WRITER_GRID) == (True, None)
    assert competency_overloaded_words(_LIVE_WRITER_GRID) == []


def test_a_content_word_over_the_limit_still_fails() -> None:
    grid = _grid(
        ["Agentic workflow design", "Agentic control planes", "Agentic tool sandboxes"],
        ["Agentic evaluation harnesses", "Model risk controls", "Release governance gates"],
    )
    ok, reason = check_competencies_keyword_repetition_limit(grid)
    assert ok is False
    assert reason == f"token='agentic' repeat=4 max={ssot.COMPETENCY_MAX_CONTENT_WORD_REPEAT}"
    assert competency_overloaded_words(grid) == [("agentic", 4)]


def test_repair_hint_names_exactly_the_word_the_gate_fails_on() -> None:
    grid = _grid(
        [
            "Agent orchestration with audit trails",
            "Workflow orchestration with rollback",
            "Model orchestration with cost limits",
        ],
        [
            "Service orchestration with tracing",
            "Data orchestration with lineage",
            "Release orchestration with approvals",
        ],
    )
    ok, reason = check_competencies_keyword_repetition_limit(grid)
    assert ok is False and reason is not None and "token='orchestration'" in reason
    assert competency_overloaded_words(grid) == [("orchestration", 6)]


def test_hyphenated_terms_count_as_one_word_everywhere() -> None:
    assert competency_content_words("Multi-agent orchestration with governed tool use") == [
        "multi-agent",
        "orchestration",
        "governed",
        "tool",
    ]


def test_deterministic_reducer_leaves_function_word_repeats_alone() -> None:
    parsed = {"competencies": copy.deepcopy(_LIVE_WRITER_GRID)}
    before = copy.deepcopy(parsed["competencies"])
    reduce_competency_keyword_stuffing(parsed, allow_prose_mutation=True)
    assert parsed["competencies"] == before


def test_deterministic_reducer_stops_exactly_where_the_gate_passes() -> None:
    parsed = {
        "competencies": _grid(
            [
                "Agent orchestration for claims intake",
                "Workflow orchestration with audit trails",
                "Model orchestration across cloud regions",
                "Service orchestration with rollback controls",
            ],
            ["Model risk controls", "Release governance gates", "Evaluation harness design"],
        )
    }
    assert check_competencies_keyword_repetition_limit(parsed["competencies"])[0] is False
    reduce_competency_keyword_stuffing(parsed, allow_prose_mutation=True)
    assert check_competencies_keyword_repetition_limit(parsed["competencies"]) == (True, None)
    assert len(parsed["competencies"][0]["terms"]) == 3


def test_every_counter_reads_the_ssot_stopwords() -> None:
    assert competencies_rigor.COMPETENCY_REPETITION_STOPWORDS is ssot.COMPETENCY_REPETITION_STOPWORDS
    assert "with" in ssot.COMPETENCY_REPETITION_STOPWORDS
    assert not hasattr(competencies_lane_runtime, "_KEYWORD_STUFFING_STOPWORDS")
    source = _LANE_EXECUTION.read_text(encoding="utf-8")
    assert "competencies_x2 import _STOPWORDS" not in source
    assert source.count("competency_overloaded_words(") == 2


def test_repair_prompts_derive_category_and_unit_counts() -> None:
    source = _LANE_EXECUTION.read_text(encoding="utf-8")
    assert "8/8" not in source
    assert "ALL 8 " not in source
    assert "all 8 categories" not in source.lower()
    assert "~24 terms" not in source
