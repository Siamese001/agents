"""apps-test-model: LAW. Two real first drafts of a job intro pass the lane's own check chain, unmocked.

On 12/23 both were refused by code checks and later scored full marks: the checks read the list of ids an intro may
cite as if it were its evidence contract, and one statement's own work and figures, told in other words, as two works.
``tests/fixtures/apps_rg/intro_first_drafts`` holds the drafts with the saved inputs those checks read.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from apps_rg.runtime.evidence.canonical_section_evidence_set import EVIDENCE_CONTRACT_FACT_IDS_KEY
from apps_rg.runtime.model_free_preflight.draft_x2_replay import replay_lane_x2
from apps_rg.runtime.model_free_preflight.transport_guard import model_free_guard
from apps_rg.runtime.quality.result_binding import narrative_work_binding_violations

DRAFTS = Path(__file__).resolve().parents[4] / "fixtures" / "apps_rg" / "intro_first_drafts"
LANES = ("unify_narrative", "ibm_narrative")


def _failed(section_id: str, lane_dir: Path, scratch: Path) -> set[str]:
    with model_free_guard():
        replay = replay_lane_x2(section_id, lane_dir, scratch)
    assert len(replay.gates) > 60 and not replay.not_replayed
    return {str(g["gate_id"]) for g in replay.gates if not g.get("pass")}


def _edited(section_id: str, tmp_path: Path, name: str, edit: object) -> Path:
    lane = tmp_path / "saved" / section_id
    shutil.copytree(DRAFTS / section_id, lane)
    doc = json.loads((lane / name).read_text(encoding="utf-8"))
    edit(doc)  # type: ignore[operator]
    (lane / name).write_text(json.dumps(doc), encoding="utf-8")
    return lane


@pytest.mark.parametrize("section_id", LANES)
def test_the_real_first_draft_passes_every_check(section_id: str, tmp_path: Path) -> None:
    assert _failed(section_id, DRAFTS / section_id, tmp_path / "scratch") == set()


@pytest.mark.parametrize("section_id", LANES)
def test_the_contract_checks_need_the_contracts_own_list(section_id: str, tmp_path: Path) -> None:
    lane = _edited(section_id, tmp_path, "runtime_payload.json", lambda doc: doc.pop(EVIDENCE_CONTRACT_FACT_IDS_KEY))
    assert "x2_prompt_c0_ids_subset_of_fec" in _failed(section_id, lane, tmp_path / "scratch")


@pytest.mark.parametrize("section_id", LANES)
def test_an_id_only_the_contract_holds_still_may_not_be_cited(section_id: str, tmp_path: Path) -> None:
    payload = json.loads((DRAFTS / section_id / "runtime_payload.json").read_text(encoding="utf-8"))
    only_contract = sorted(set(payload[EVIDENCE_CONTRACT_FACT_IDS_KEY]) - set(payload["allowed_fact_ids"]))
    assert only_contract
    lane = _edited(section_id, tmp_path, "parsed_output.json", lambda doc: None)
    parsed = json.loads((lane / "parsed_output.json").read_text(encoding="utf-8"))
    for fact_id in only_contract:
        parsed["parsed"]["claim_ledger"][0]["source_fact_ids"] = [fact_id]
        (lane / "parsed_output.json").write_text(json.dumps(parsed), encoding="utf-8")
        failed = _failed(section_id, lane, tmp_path / f"scratch_{fact_id}")
        assert f"x2_{section_id}_active_proof_pool_source_fact_ids" in failed, fact_id


SCALED = ("team", "Grew the engineering team from 8 to 28 specialists")
REVIEWS = ("reviews", "Automated compliance reviews for banks")


@pytest.mark.parametrize(
    ("sentence", "statements"),
    [
        # The figures of one statement, tied to the work of another.
        ("Automated compliance reviews that grew the engineering team from 8 to 28.", [SCALED, REVIEWS]),
        # A third statement holds the same small number by coincidence, and one word of the work.
        (
            "Automated compliance reviews that grew the engineering team to 8.",
            [("team", "Grew the engineering team to 8 specialists"), REVIEWS, ("events", "Held 8 compliance workshops on cloud cost")],
        ),
        # "8" is no part of "28" or "8%": the statement that holds the work holds other figures.
        (
            "Automated compliance reviews that grew the engineering team to 8.",
            [("team", "Grew the engineering team to 8 specialists"), ("reviews", "Automated compliance reviews for 28 banks, 8% faster")],
        ),
        # The statement that holds the work holds only one of the sentence's two figures.
        (
            "Automated compliance reviews that grew the engineering team from 8 to 28.",
            [SCALED, ("reviews", "Automated compliance reviews for 8 banks")],
        ),
        # The statement holds the figure and the work, and its figure counts something else.
        (
            "Automated compliance reviews that grew client revenue by 40%.",
            [("reviews", "Automated compliance reviews for banks, cutting review time by 40%"), ("clients", "Grew client revenue for insurers")],
        ),
    ],
)
def test_a_figure_of_one_statement_is_never_tied_to_the_work_of_another(sentence: str, statements: list[tuple[str, str]]) -> None:
    assert narrative_work_binding_violations(sentence, statements)


@pytest.mark.parametrize("counted", [
    "regulated banking clients", "regulated banking deployments", "strategic commercial accounts", "enterprise lines of business",
])
def test_the_real_draft_with_its_growth_given_to_something_else_is_refused(counted: str, tmp_path: Path) -> None:
    def _give_growth_to(doc: object) -> None:
        text = json.dumps(doc)
        assert "grew from 8 to 28 people" in text
        doc.clear()  # type: ignore[attr-defined]
        doc.update(json.loads(text.replace("grew from 8 to 28 people", f"grew {counted} from 8 to 28")))  # type: ignore[attr-defined]

    lane = _edited("unify_narrative", tmp_path, "parsed_output.json", _give_growth_to)
    assert "x2_narrative_work_bound_to_its_statement" in _failed("unify_narrative", lane, tmp_path / "scratch")


def test_one_statements_work_and_figures_told_in_other_words_are_one_work() -> None:
    sentence = "Directed an engineering organization that grew from 8 to 28 people."
    own = ("team", "Scaled the engineering organization from 8 to 28 specialists")
    assert not narrative_work_binding_violations(sentence, [own, ("other", "Grew people programs"), ("third", "Directed an audit")])
