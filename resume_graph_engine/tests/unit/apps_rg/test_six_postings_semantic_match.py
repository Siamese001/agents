"""apps-test-model: LAW. Six real postings are planned with the semantic match off and on.

The semantic match decides the summary's optional fourth claim, so this test sets it and never inherits it. The pinned
end-to-end benchmark runs the same postings in the environment it is given and may set nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.resume_graph_allocation import validate_resume_graph_allocation_plan
from tests.helpers.six_canonical_postings import RG_ROOT, SIX_CANONICAL_JDS, plan_for_posting, summary_rows


@pytest.mark.parametrize("semantic", [False, True], ids=["semantic_match_off", "semantic_match_on"])
@pytest.mark.parametrize("case", SIX_CANONICAL_JDS, ids=[c["case_id"] for c in SIX_CANONICAL_JDS])
def test_six_postings_are_planned_with_the_semantic_match_off_and_on(
    monkeypatch: pytest.MonkeyPatch, case: dict[str, Any], semantic: bool
) -> None:
    if semantic and not (RG_ROOT / "artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite").is_file():
        pytest.skip(reason="the generated skills graph the semantic match reads is not in this checkout")
    for name in ("APPS_RG_EMBEDDING_ENABLED", "EMBEDDING_ENABLED"):
        monkeypatch.setenv(name, "1" if semantic else "0")
    monkeypatch.delenv("CHROMA_PERSIST_DIR", raising=False)  # with the match off, a store path is refused
    plan = plan_for_posting(case)
    assert validate_resume_graph_allocation_plan(plan) == []
    assert plan["uniqueness_receipt"]["pass"] is True
    summary_rows(plan, case["case_id"])
    if semantic:
        coverage = plan["jd_requirement_coverage"]
        assert coverage["status"] == "active"
        # A line the summary leaves unmet is named with every section that covers it, the job intros included.
        for line in coverage["executive_summary"]["unmet_requirements"]:
            picking = {
                r["section_id"] for r in plan["assignments"] if line["requirement_id"] in (r.get("jd_requirement_ids") or ())
            }
            assert picking <= set(line["covered_by_sections"])
