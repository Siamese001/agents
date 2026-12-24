"""Which people-leadership role episode the executive summary's leadership claim tells, and its figure.

Operator decision of 12/22/2026: the summary tells the team whose growth came with a revenue result ("grown
from 8 to 28, with $22M revenue"); the 105-person team appears only in its own role's section. It replaces the
decision on run ea8f794a4f80 ("In both. Summary keeps 'Led 105'"). The rule behind it holds for any episode: the
summary's judges ask every sentence for a result, so a leadership episode whose approved text gives a head count
and no result is never told by the summary. Its own section still tells it
(``c0_fact_anchor.select_disjoint_narrative_candidates`` leads that role's narrative with it).

The section selector and the allocator's slot specs both choose here, so they name the same episode.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SummaryLeadershipClaim:
    """``root_id`` carries the claim ("" when no episode can); ``yielded_root_ids`` stay out of the summary."""

    root_id: str
    yielded_root_ids: tuple[str, ...] = ()


def _allocation_fields(root: Mapping[str, Any]) -> dict[str, Any]:
    return {f"root_{name}": root.get(name) for name in ("bundle_theme", "claim_text", "claim_action", "claim_scope", "claim_outcome")}


def money_metric_texts(metric_texts: Sequence[str]) -> list[str]:
    """The approved metrics that state money earned: the result a leadership claim states first.

    A share such as a margin gain is a second result: other work may have no other approved figure than the
    same share, and one figure is stated once in the whole resume."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import executive_summary_measured_results

    return [text for text in metric_texts if any(result.startswith("$") for result in executive_summary_measured_results(text))]


def choose_summary_leadership_claim(
    roots: Mapping[str, tuple[Mapping[str, Any], Sequence[str]]],
) -> SummaryLeadershipClaim:
    """Choose among ``roots``: summary-eligible role episode id -> (its row or bundle, its approved metric texts)."""
    from apps_rg.runtime.c0.allocation.detail_ownership import row_role_scope
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import executive_summary_claim_result

    ranked: list[tuple[bool, float, str]] = []
    yielded: list[str] = []
    for root_id, (root, metric_texts) in roots.items():
        row = _allocation_fields(root)
        if not row_role_scope(row):
            continue
        if any(executive_summary_claim_result({**row, "metric_text": text}) for text in ("", *metric_texts)):
            ranked.append((not money_metric_texts(metric_texts), -float(root.get("ranking_score") or 0.0), root_id))
        else:
            yielded.append(root_id)
    return SummaryLeadershipClaim(min(ranked)[2] if ranked else "", tuple(sorted(yielded)))


__all__ = ["SummaryLeadershipClaim", "choose_summary_leadership_claim", "money_metric_texts"]
