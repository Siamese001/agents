"""Strict-200 audit must catch near-copy passages repeated across panels (positive and negative witnesses)."""

from __future__ import annotations

from tools.audit_qrels_coverage import audit_cross_panel_repeats


def _panel(qid: str, texts: list[str], *, relaxed: float | None = None, graded: bool = False) -> dict:
    item: dict = {
        "qrel_id": qid,
        "candidates": [
            {"record_id": f"{qid}_{i}", "core_statement": t, "relevance_label": 2 if graded else None}
            for i, t in enumerate(texts)
        ],
    }
    if relaxed:
        item["cross_panel_ceiling_relaxed_to"] = relaxed
    return item


_COPY = "reusable ai ip via app overlays and generic core engines driving revenue growth"


def test_planted_near_copy_is_caught() -> None:
    q = [_panel("a", [_COPY, "alpha bravo charlie"]), _panel("b", [_COPY + " today", "delta echo foxtrot"])]
    rep = audit_cross_panel_repeats(q)
    assert rep["cross_panel_near_duplicate_pairs"] == 1


def test_distinct_passages_pass() -> None:
    q = [_panel("a", ["alpha bravo charlie delta", "echo foxtrot golf"]), _panel("b", ["hotel india juliet kilo", "lima mike november"])]
    assert audit_cross_panel_repeats(q)["cross_panel_near_duplicate_pairs"] == 0


def test_graded_vs_graded_pair_is_exempt() -> None:
    q = [_panel("a", [_COPY], graded=True), _panel("b", [_COPY + " today"], graded=True)]
    assert audit_cross_panel_repeats(q)["cross_panel_near_duplicate_pairs"] == 0


def test_recorded_relaxed_ceiling_is_honoured() -> None:
    q = [_panel("a", [_COPY]), _panel("b", [_COPY + " today"], relaxed=0.95)]
    assert audit_cross_panel_repeats(q)["cross_panel_near_duplicate_pairs"] == 0


def test_family_repeat_audit_flags_shared_outcome_family() -> None:
    from tools.audit_qrels_coverage import audit_family_repeats

    shared = "[Claim] x | [Outcomes] same outcome line here | [Evidence] same evidence"
    other = "[Claim] y | [Outcomes] other outcome line | [Evidence] other evidence"

    def panel(qid: str, text: str, graded: bool = False) -> dict:
        return {"qrel_id": qid, "candidates": [{"record_id": f"{qid}1", "core_statement": text, "relevance_label": 2 if graded else None}]}

    assert audit_family_repeats([panel("a", shared), panel("b", shared)])["families_over_cap"] == 1
    assert audit_family_repeats([panel("a", shared), panel("b", other)])["families_over_cap"] == 0
    assert audit_family_repeats([panel("a", shared, True), panel("b", shared, True)])["families_over_cap"] == 0
    assert audit_family_repeats([panel("a", shared), panel("b", shared)], max_per_family=2)["families_over_cap"] == 0
