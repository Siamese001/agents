"""apps-test-model: LAW. Two real first drafts of a job intro meet the lane's own check chain, unmocked.

On 12/23 both were refused by code checks because the checks read the list of ids an intro may cite as if it were its
evidence contract. The Unify draft was also refused for "an organization that grew from 8 to 28 people", and still is:
an exception for that wording twice let growth be given to other work or other people. The writer is told the form that
passes instead ("directed the group as it grew ...").
``tests/fixtures/apps_rg/intro_first_drafts`` holds the drafts with the saved inputs those checks read.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import decide_detail_ownership
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import ROLE_SCOPE_GATE_ID, reserved_details_prompt_block, role_scope_gates
from apps_rg.runtime.evidence.canonical_section_evidence_set import EVIDENCE_CONTRACT_FACT_IDS_KEY
from apps_rg.runtime.model_free_preflight.draft_x2_replay import replay_lane_x2
from apps_rg.runtime.model_free_preflight.transport_guard import model_free_guard
from apps_rg.runtime.quality.result_binding import narrative_work_binding_gate_row, narrative_work_binding_violations
from apps_rg.runtime.sections.section_prompt_judge_alignment import collect_section_prompt_corpus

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


GROWTH_GATE = "x2_narrative_work_bound_to_its_statement"
AS_DRAFTED = "that grew from 8 to 28 people"


def _with_growth(told: str, tmp_path: Path) -> Path:
    """The real Unify draft with its growth told another way."""

    def _retell(doc: object) -> None:
        text = json.dumps(doc)
        assert AS_DRAFTED in text
        doc.clear()  # type: ignore[attr-defined]
        doc.update(json.loads(text.replace(AS_DRAFTED, told)))  # type: ignore[attr-defined]

    return _edited("unify_narrative", tmp_path, "parsed_output.json", _retell)


def test_the_real_ibm_first_draft_passes_every_check(tmp_path: Path) -> None:
    assert _failed("ibm_narrative", DRAFTS / "ibm_narrative", tmp_path / "scratch") == set()


def test_the_real_unify_first_draft_is_refused_for_its_growth_wording_alone(tmp_path: Path) -> None:
    """A true sentence the check cannot tell from a false one ("an organization that grew managers from 8 to 28")."""
    assert _failed("unify_narrative", DRAFTS / "unify_narrative", tmp_path / "scratch") == {GROWTH_GATE}


def test_the_growth_wording_the_writer_is_told_passes_every_check(tmp_path: Path) -> None:
    lane = _with_growth("as it grew from 8 to 28 people", tmp_path)
    assert _failed("unify_narrative", lane, tmp_path / "scratch") == set()


def test_writer_and_retry_note_give_the_same_growth_advice() -> None:
    advice = "directed the group as it grew from X to Y people"
    row = narrative_work_binding_gate_row("Automated compliance reviews that grew the engineering team from 8 to 28.", [SCALED, REVIEWS])
    assert not row["pass"] and advice in row["failure_reason"]
    for section_id in ("unify_narrative", "ibm_narrative", "slalom_narrative", "insurtech_narrative"):
        assert advice in collect_section_prompt_corpus(section_id), section_id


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


# The check asks whether both sides are told somewhere in the evidence; no Unify statement tells of these, so it stays
# silent and leaves them to the grounding judges. An exception that also caught them let false head counts through.
_LEFT_TO_THE_JUDGES = pytest.mark.xfail(strict=True, reason="no statement tells of the thing counted, so the check has no second work to name")


@pytest.mark.parametrize("growth", [
    # Growth given to something else.
    "that grew regulated banking clients from 8 to 28", "that grew regulated banking deployments from 8 to 28",
    pytest.param("that grew strategic commercial accounts from 8 to 28", marks=_LEFT_TO_THE_JUDGES),
    pytest.param("that grew enterprise lines of business from 8 to 28", marks=_LEFT_TO_THE_JUDGES),
    # Growth of other people, the wrong way round, or by the wrong amount.
    "that grew managers from 8 to 28", "that grew leaders from 8 to 28", "that grew from 8 to 28 managers",
    "that grew from 28 to 8 people", "that grew by 28 people",
])
def test_the_real_draft_with_a_false_growth_is_refused(growth: str, tmp_path: Path) -> None:
    assert GROWTH_GATE in _failed("unify_narrative", _with_growth(growth, tmp_path), tmp_path / "scratch")


# --- The same lane where the summary shares the team's growth, as the live plan has it ------------
LEADERSHIP = "reb_unify_platform_commercialization_leadership"
GROUP_GREW = (
    "Productized core agentic AI platform capabilities into repeatable commercial IP and scaled the engineering "
    "organization from 8 to 28"
)
OPENING = f"Directed an engineering organization {AS_DRAFTED}"


def _ownership() -> dict[str, dict]:
    return decide_detail_ownership({"assignments": [
        {"section_id": "executive_summary", "root_id": LEADERSHIP, "root_claim_text": GROUP_GREW},
        {"section_id": "unify_bullets", "root_id": "reb_build", "root_claim_text": "Built a runtime."},
        {"section_id": "unify_narrative", "root_id": LEADERSHIP, "counts_toward_global_uniqueness": False, "root_claim_text": GROUP_GREW},
    ]})  # fmt: skip


def _failed_with_shared_size(opening: str, tmp_path: Path) -> set[str]:
    lane = tmp_path / "saved" / "unify_narrative"
    shutil.copytree(DRAFTS / "unify_narrative", lane)
    draft = (lane / "parsed_output.json").read_text(encoding="utf-8")
    assert OPENING in draft
    (lane / "parsed_output.json").write_text(draft.replace(OPENING, opening), encoding="utf-8")
    payload = json.loads((lane / "runtime_payload.json").read_text(encoding="utf-8"))
    payload["proof_pool_metadata"].setdefault("selected_graph_evidence_plan", {})["detail_ownership"] = _ownership()["unify_narrative"]
    (lane / "runtime_payload.json").write_text(json.dumps(payload), encoding="utf-8")
    return _failed("unify_narrative", lane, tmp_path / "scratch")


def _growth_examples() -> dict[str, list[str]]:
    """Every sentence a prompt or a retry note offers for the growth, by where it is printed."""
    slices = {section: {"detail_ownership": payload} for section, payload in _ownership().items()}
    refused = role_scope_gates("Set the platform roadmap.", slices["unify_narrative"])
    printed = {
        "intro prompt": reserved_details_prompt_block(slices["unify_narrative"]),
        "summary prompt": reserved_details_prompt_block(slices["executive_summary"]),
        "role-scope retry note": " ".join(str(row["failure_reason"]) for row in refused),
        "work-binding rule": str(narrative_work_binding_gate_row(
            "Automated compliance reviews that grew the engineering team from 8 to 28.", [SCALED, REVIEWS])["failure_reason"]),
    }  # fmt: skip
    return {
        where: [
            quoted.replace("the group", "the engineering organization").replace("X to Y", "8 to 28")
            for quoted in re.findall(r"[\"']([^\"']*\bgrew\b[^\"']* people)[\"']", text)
        ]
        for where, text in printed.items()
    }


def test_every_growth_example_a_prompt_or_retry_note_prints_passes_the_whole_lane(tmp_path: Path) -> None:
    examples = _growth_examples()
    assert {where: len(found) for where, found in examples.items()} == {
        "intro prompt": 2, "summary prompt": 2, "role-scope retry note": 2, "work-binding rule": 1,
    }  # fmt: skip
    for n, example in enumerate(sorted({e for found in examples.values() for e in found})):
        assert _failed_with_shared_size(example[0].upper() + example[1:], tmp_path / str(n)) == set(), example


@pytest.mark.parametrize("growth", [
    "from 28 to 8 people", "from 8 to 38 people", "by 28 people", "from 8 to 28 managers", "regulated banking clients from 8 to 28",
])
def test_a_false_version_of_the_wording_the_writer_is_told_is_refused(growth: str, tmp_path: Path) -> None:
    assert ROLE_SCOPE_GATE_ID in _failed_with_shared_size(f"Directed the engineering organization as it grew {growth}", tmp_path)


@pytest.mark.parametrize(("sentence", "statement"), [
    ("Grew platform revenue to $22 million through reusable engineering accelerators.", "Grew platform revenue to $22M through reusable engineering accelerators"),
    ("Cut claims backlog by 1000 cases through automated triage reviews.", "Cut claims backlog by 1,000 cases through automated triage reviews"),
])
def test_a_figure_spelled_another_way_is_the_same_statement(sentence: str, statement: str) -> None:
    others = [("other", "Grew platform revenue and claims backlog"), ("third", "Built reusable engineering accelerators and automated triage reviews")]
    assert not narrative_work_binding_violations(sentence, [("own", statement), *others])
