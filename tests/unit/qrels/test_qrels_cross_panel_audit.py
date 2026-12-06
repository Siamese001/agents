"""Strict-200 audit must catch near-copy passages repeated across panels (positive and negative witnesses)."""

from __future__ import annotations

from tools.audit_qrels_coverage import audit_cross_panel_repeats


def _panel(
    qid: str,
    texts: list[str],
    *,
    relaxed: float | None = None,
    graded: bool = False,
    target_idx: int | None = None,
) -> dict:
    item: dict = {
        "qrel_id": qid,
        "answerable": True,
        "target_record_id": f"{qid}_{target_idx}" if target_idx is not None else None,
        "candidates": [
            {"record_id": f"{qid}_{i}", "core_statement": t, "relevance_label": 2 if graded else None}
            for i, t in enumerate(texts)
        ],
    }
    if relaxed:
        item["cross_panel_ceiling_relaxed_to"] = relaxed
    return item


_COPY = "reusable ai ip via app overlays and generic core engines driving revenue growth"


def test_planted_near_copy_respects_reuse_cap_and_exempts_targets() -> None:
    # Default max_record_reuse=3 allows up to 3 non-target panels and catches the 4th:
    q3 = [
        _panel("a", [_COPY, "alpha bravo charlie"]),
        _panel("b", [_COPY + " today", "delta echo foxtrot"]),
        _panel("c", [_COPY + " now", "golf hotel india"]),
    ]
    assert audit_cross_panel_repeats(q3)["cross_panel_near_duplicate_pairs"] == 0
    q4 = [*q3, _panel("d", [_COPY + " extra", "juliet kilo lima"])]
    assert audit_cross_panel_repeats(q4)["cross_panel_near_duplicate_pairs"] == 1

    # Strict max_record_reuse=1 catches even a 2nd non-target panel:
    assert audit_cross_panel_repeats(q3[:2], max_record_reuse=1)["cross_panel_near_duplicate_pairs"] == 1

    # Exempt targets allow right answers across >3 pages without counting toward non-target reuse:
    q_targets = [_panel(f"t{i}", [_COPY, f"unique word{i} token{i} extra{i}"], target_idx=0) for i in range(5)]
    assert audit_cross_panel_repeats(q_targets)["cross_panel_near_duplicate_pairs"] == 0


def test_distinct_passages_pass() -> None:
    q = [_panel("a", ["alpha bravo charlie delta", "echo foxtrot golf"]), _panel("b", ["hotel india juliet kilo", "lima mike november"])]
    assert audit_cross_panel_repeats(q, max_record_reuse=1)["cross_panel_near_duplicate_pairs"] == 0


def test_graded_vs_graded_pair_is_exempt() -> None:
    q = [_panel("a", [_COPY], graded=True), _panel("b", [_COPY + " today"], graded=True)]
    assert audit_cross_panel_repeats(q, max_record_reuse=1)["cross_panel_near_duplicate_pairs"] == 0


def test_recorded_relaxed_ceiling_is_honoured() -> None:
    q = [_panel("a", [_COPY]), _panel("b", [_COPY + " today"], relaxed=0.95)]
    assert audit_cross_panel_repeats(q, max_record_reuse=1)["cross_panel_near_duplicate_pairs"] == 0


def test_family_repeat_audit_flags_shared_outcome_family() -> None:
    from tools.audit_qrels_coverage import audit_family_repeats

    shared = "[Claim] x | [Outcomes] same outcome line here | [Evidence] same evidence"
    other = "[Claim] y | [Outcomes] other outcome line | [Evidence] other evidence"

    def panel(qid: str, text: str, graded: bool = False, is_target: bool = False) -> dict:
        return {
            "qrel_id": qid,
            "answerable": True,
            "target_record_id": f"{qid}1" if is_target else None,
            "candidates": [{"record_id": f"{qid}1", "core_statement": text, "relevance_label": 2 if graded else None}],
        }

    # Default max_per_family=3 allows 3 non-target panels, flags 4th, and exempts targets:
    assert audit_family_repeats([panel("a", shared), panel("b", shared), panel("c", shared)])["families_over_cap"] == 0
    assert audit_family_repeats([panel("a", shared), panel("b", shared), panel("c", shared), panel("d", shared)])["families_over_cap"] == 1
    assert audit_family_repeats([panel(f"t{i}", shared, is_target=True) for i in range(5)])["families_over_cap"] == 0
    assert audit_family_repeats([panel("a", shared), panel("b", shared)], max_per_family=1)["families_over_cap"] == 1
    assert audit_family_repeats([panel("a", shared), panel("b", other)], max_per_family=1)["families_over_cap"] == 0
    assert audit_family_repeats([panel("a", shared, True), panel("b", shared, True)], max_per_family=1)["families_over_cap"] == 0
    assert audit_family_repeats([panel("a", shared), panel("b", shared)], max_per_family=2)["families_over_cap"] == 0
