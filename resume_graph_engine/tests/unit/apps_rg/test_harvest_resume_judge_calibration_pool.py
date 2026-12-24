"""Unit tests for the Executive Summary calibration pool: balancing, card evidence, and the closeout hook."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from apps_rg.runtime.orchestration.r3r4_whole_run_orchestration import (
    _emit_terminal_mandatory_closeout,
)
from tools import harvest_resume_judge_calibration_pool as hrcp
from tools import resume_calibration_card_evidence as evidence


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


COMPANIES = {"New York Life": 7, "Citigroup": 5, "FairSquare": 9, "SteerSuite": 40, "Brown & Brown": 1, "Anthropic": 1}
# A saved run's older wording of a real career fact, with a result the operator has since held back.
CLAIM = "Established regulated financial-services AI governance and automated compliance verification workflows"
HELD_RESULT = "Accelerated model-risk approval and audit readiness across banking and insurance enterprise AI deployments."
FACT_ID = "reb_unify_regulated_enterprise_ai_governance"
FACT = {
    "fact_id": FACT_ID,
    "role_episode_bundle_id": FACT_ID,
    "selected_metric_ids": ["metric_unify_compliance_submission_acceleration_40pct"],
    "employer": "Unify Consulting",
    "claim_text": CLAIM,
    "metric_values": ["40% faster regulatory compliance submissions via LLM document intelligence"],
    "raw_chunk": (
        f"{CLAIM}. {CLAIM} Steered enterprise AI rollout for banking clients that lowered regulatory findings by 35%. "
        f"{HELD_RESULT} "
        "Surface the slot's allocated verified graph metric_outcome_id (e.g., reference architectures sustaining 99.9% "
        "production uptime) paired with migration leadership. Use only role_episode_bundle_id-bound graph evidence; "
        "metric_outcome_nodes are the approved metric surface."
    ),
}


@lru_cache(maxsize=1)
def _career() -> evidence.CareerData:
    return evidence.CareerData(_repo_root() / hrcp.RESUME_ENGINE_REL)


def _summary(company: str, number: int) -> str:
    return (
        f"Enterprise AI executive number {number} aligning governed platforms and model-risk discipline for {company}. "
        "Established regulated AI governance and automated compliance workflows that lowered regulatory findings by 35%."
    )


def _write_sources(base: Path) -> dict[str, Path]:
    """A small tracked pool plus a queue dominated by one company, and one saved run holding the full fact."""
    pool, queue = base / "pool.json", base / "queue.json"
    for company, count in COMPANIES.items():
        for number in range(count):
            hrcp.enqueue_exec_summary_candidate_nonblocking(
                core_answer_text=_summary(company, number),
                target_company=company,
                target_role="Chief AI Officer",
                source_evidence_excerpts=[{"source": "resume_engine:Unify Consulting", "excerpt": CLAIM}],
                pool_path=pool if number < 3 and company in {"New York Life", "Citigroup"} else queue,
            )
    lane = base / "runs" / "run_1" / "lanes" / "executive_summary"
    lane.mkdir(parents=True)
    (lane / "judge_packet.json").write_text(json.dumps({"allowed_fact_packet": [FACT]}), encoding="utf-8")
    (lane / "resume_display_text.txt").write_text("An unrelated summary that used the same fact.", encoding="utf-8")
    return {"pool_path": pool, "queue_path": queue, "ledger_path": base / "ledger.json"}


def _rebalance(base: Path) -> dict[str, Path]:
    paths = _write_sources(base)
    hrcp.rebalance_pool(repo_root=_repo_root(), facts=evidence.SavedFacts([base / "runs"], _career()), **paths)
    return paths


def _verify(paths: dict[str, Path]) -> list[str]:
    return hrcp.verify_pool_and_ledger(
        repo_root=_repo_root(), pool_path=paths["pool_path"], ledger_path=paths["ledger_path"], check_v2_baseline=False
    )


def test_rebalance_caps_companies_splits_holdout_and_leaves_the_queue(tmp_path: Path) -> None:
    paths = _rebalance(tmp_path)
    assert _verify(paths) == []

    pool = json.loads(paths["pool_path"].read_text(encoding="utf-8"))
    originals = [it for it in pool["items"] if not it.get("is_repeat_anchor")]
    repeats = [it for it in pool["items"] if it.get("is_repeat_anchor")]
    counts = {c: sum(1 for it in originals if hrcp._company(it) == c) for c in COMPANIES}
    assert counts == {c: min(n, 3) for c, n in COMPANIES.items()}
    assert len(repeats) == 2 and {it["partition"] for it in repeats} == set(hrcp.PARTITIONS)

    # Whole companies are held out, in roughly even halves, and no company fills two cards in a row.
    by_part = {part: {hrcp._company(it) for it in originals if it["partition"] == part} for part in hrcp.PARTITIONS}
    assert not by_part["calibration"] & by_part["final_holdout"]
    sizes = [sum(1 for it in originals if it["partition"] == part) for part in hrcp.PARTITIONS]
    assert abs(sizes[0] - sizes[1]) <= 1
    names = [hrcp._company(it) for it in pool["items"]]
    assert all(a != b for a, b in zip(names, names[1:]))

    # The three picks span a company's history: one from each third of its 40 queued summaries.
    picked = sorted(int(it["core_answer_text"].split()[4]) for it in originals if hrcp._company(it) == "SteerSuite")
    assert picked[0] < 13 <= picked[1] < 26 <= picked[2]

    queue = json.loads(paths["queue_path"].read_text(encoding="utf-8"))
    assert len(queue["items"]) == sum(COMPANIES.values()) - 6
    ledger = json.loads(paths["ledger_path"].read_text(encoding="utf-8"))
    assert ledger["records"] == []
    assert ledger["surface_rubric_id"] == pool["surface_rubric_id"] == "resume_exec_summary_human_rubric_v3"


def test_rebalance_refuses_to_renumber_labeled_cards(tmp_path: Path) -> None:
    paths = _rebalance(tmp_path)
    ledger = json.loads(paths["ledger_path"].read_text(encoding="utf-8"))
    ledger["records"] = [{"case_id": "es_set_01"}]
    paths["ledger_path"].write_text(json.dumps(ledger), encoding="utf-8")
    before = paths["pool_path"].read_bytes()
    with pytest.raises(ValueError, match="already holds labels"):
        hrcp.rebalance_pool(repo_root=_repo_root(), facts=evidence.SavedFacts([], _career()), **paths)
    assert paths["pool_path"].read_bytes() == before


def test_rebalance_drops_cards_whose_facts_are_lost_but_not_for_their_wording(tmp_path: Path) -> None:
    paths = _write_sources(tmp_path)
    queue = json.loads(paths["queue_path"].read_text(encoding="utf-8"))
    for item in queue["items"]:
        if hrcp._company(item) == "Anthropic":
            item["source_evidence_excerpts"] = [{"source": "x", "date": "", "excerpt": "A claim no saved run or career fact holds."}]
        if hrcp._company(item) == "Brown & Brown":
            item["core_answer_text"] += " Grew revenue by 900%."
    paths["queue_path"].write_text(json.dumps(queue), encoding="utf-8")
    facts = evidence.SavedFacts([tmp_path / "runs"], _career())
    res = hrcp.rebalance_pool(repo_root=_repo_root(), facts=facts, **paths)
    pool = json.loads(paths["pool_path"].read_text(encoding="utf-8"))
    companies = {hrcp._company(it) for it in pool["items"]}
    assert res["without_full_source_facts"] == 1
    assert "Anthropic" not in companies and "Brown & Brown" in companies


def test_a_card_shows_a_saved_fact_in_todays_wording_without_what_was_held(tmp_path: Path) -> None:
    paths = _rebalance(tmp_path)
    (excerpt,) = json.loads(paths["pool_path"].read_text(encoding="utf-8"))["items"][0]["source_evidence_excerpts"]
    today = _career().fact(FACT_ID)
    assert today is not None and today["claim_text"] != CLAIM
    assert excerpt["excerpt"].startswith(today["claim_text"])
    assert "40%" in excerpt["excerpt"] and "model-risk approval" not in excerpt["excerpt"]


def test_refresh_restates_evidence_only_and_verify_asks_for_it_until_labels_exist(tmp_path: Path) -> None:
    paths = _rebalance(tmp_path)
    clean = json.loads(paths["pool_path"].read_text(encoding="utf-8"))
    stale = json.loads(json.dumps(clean))
    for item in stale["items"]:
        item["source_evidence_excerpts"][0]["excerpt"] = f"{CLAIM}. {HELD_RESULT}"
        item["evidence_context_sha256"] = hrcp._canonical_sha256(item["source_evidence_excerpts"])
    paths["pool_path"].write_text(json.dumps(stale), encoding="utf-8")
    errors = _verify(paths)
    assert len(errors) == len(stale["items"]) and all("--refresh-evidence" in err for err in errors)

    args: dict[str, Any] = {
        "repo_root": _repo_root(), "pool_path": paths["pool_path"], "ledger_path": paths["ledger_path"],
        "facts": evidence.SavedFacts([tmp_path / "runs"], _career()),
    }
    assert hrcp.refresh_pool_evidence(**args)["changed"] == len(stale["items"])
    fresh = json.loads(paths["pool_path"].read_text(encoding="utf-8"))
    evidence_keys = {"source_evidence_excerpts", "evidence_context_sha256"}
    for before, after in zip(clean["items"], fresh["items"], strict=True):
        assert {k: v for k, v in after.items() if k not in evidence_keys} == {
            k: v for k, v in before.items() if k not in evidence_keys
        }
        assert HELD_RESULT not in after["source_evidence_excerpts"][0]["excerpt"]
    assert _verify(paths) == []
    assert hrcp.refresh_pool_evidence(**args)["changed"] == 0

    # A label answers for the evidence its card showed, so that evidence is never changed or reported.
    paths["pool_path"].write_text(json.dumps(stale), encoding="utf-8")
    ledger = json.loads(paths["ledger_path"].read_text(encoding="utf-8"))
    ledger["records"] = [{"case_id": clean["items"][0]["case_id"]}]
    paths["ledger_path"].write_text(json.dumps(ledger), encoding="utf-8")
    assert not any("--refresh-evidence" in err for err in _verify(paths))
    with pytest.raises(ValueError, match="already holds labels"):
        hrcp.refresh_pool_evidence(**args)


def test_verify_detects_leaks_imbalance_and_a_split_company(tmp_path: Path) -> None:
    paths = _rebalance(tmp_path)
    clean = json.loads(paths["pool_path"].read_text(encoding="utf-8"))

    leaked = json.loads(json.dumps(clean))
    next(it for it in leaked["items"] if not it.get("is_repeat_anchor"))["model_id"] = "some-writer"
    paths["pool_path"].write_text(json.dumps(leaked), encoding="utf-8")
    assert any("model_id" in err for err in _verify(paths))

    crowded = json.loads(json.dumps(clean))
    for it in crowded["items"]:
        if hrcp._company(it) == "Anthropic":
            it["target_job_card"]["target_company"] = "SteerSuite"
            it["partition"] = "calibration" if it["partition"] == "final_holdout" else "final_holdout"
    paths["pool_path"].write_text(json.dumps(crowded), encoding="utf-8")
    errs = _verify(paths)
    assert any("SteerSuite: 4 summaries exceeds the cap of 3" in err for err in errs)

    old_questions = {**clean, "surface_rubric_id": "external_judge_rubric_v2"}
    paths["pool_path"].write_text(json.dumps(old_questions), encoding="utf-8")
    assert "Pool surface_rubric_id mismatch" in _verify(paths)


def test_label_saved_in_the_studio_keeps_the_ledger_valid_and_loads(tmp_path: Path) -> None:
    """A label the studio writes passes the pool check and scores with these questions' weights."""
    import sys

    from apps_eval.graders.judge.external_rubric_store import ExternalHumanLabelRecord
    from infrastructure.config.core_governance_paths import core_governance_mcp_dir

    if str(core_governance_mcp_dir()) not in sys.path:
        sys.path.insert(0, str(core_governance_mcp_dir()))
    import session_contract as sc

    paths = _rebalance(tmp_path)
    pool, ledger = paths["pool_path"], paths["ledger_path"]
    ui = sc.build_judge_v3_6check_ui_state(pool, ledger, project_id="agents-resume")
    answers = {c["id"]: c["id"] != "scope_constraints_covered" for c in ui["atomic_check_specs"]}
    sc.persist_judge_v3_6check_label(
        pool, ledger, session_sha256=ui["session_sha256"], case_id=ui["cases"][0]["case_id"],
        atomic_checks=answers, verdict="FAIL", project_id="agents-resume",
    )
    assert _verify(paths) == []
    (raw,) = json.loads(ledger.read_text(encoding="utf-8"))["records"]
    record = ExternalHumanLabelRecord.from_mapping(raw)
    assert record.surface_rubric_id == hrcp.SURFACE_RUBRIC_ID
    assert record.normalized_human_score() == 0.8
    with pytest.raises(ValueError, match="PASS blocked"):
        ExternalHumanLabelRecord.from_mapping({**raw, "human_verdict": "PASS"})


def test_tracked_pool_and_ledger_verify() -> None:
    assert hrcp.verify_pool_and_ledger(repo_root=_repo_root()) == []


def test_card_excerpt_shows_every_supporting_figure_and_no_internal_notes() -> None:
    (excerpt,) = evidence.excerpts_from_judge_packet({"allowed_fact_packet": [FACT, dict(FACT)]})
    text = excerpt["excerpt"]
    assert excerpt["source"] == "resume_engine:Unify Consulting"
    assert text.startswith(f"{CLAIM}.") and text.count(CLAIM) == 1
    for figure in ("35%", "40%", "99.9%"):
        assert figure in text
    assert "_id" not in text and "Surface the slot" not in text


def test_role_asks_become_a_mandate_that_fits_the_card_prompt() -> None:
    needs = [
        {"ask": "Own the AI strategy.", "answered_part": ["Own the AI strategy", "agent architecture"]},
        {"ask": "x", "answered_part": ["y" * 200, "lead the development team"]},
    ]
    mandate = evidence.role_asks_from_judge_packet({"section_role_needs": needs})
    assert mandate == "Own the AI strategy; agent architecture; lead the development team"
    assert evidence.role_asks_from_judge_packet({}) == ""


def test_human_questions_match_the_live_judge() -> None:
    """The studio asks a human exactly what the live executive summary judge is asked, check for check.

    The pass rule may differ: the operator raised the judge's (12/22/2026), while the studio reads this card
    from the shared governance plugin. Labels store each answer, so the stricter rule can be applied to them.
    """
    from apps_rg.runtime.judges.v3_section_judge import get_apps_rg_v3_profile

    profile = get_apps_rg_v3_profile("executive_summary")
    doc = json.loads((_repo_root() / hrcp.SURFACE_RUBRICS_REL).read_text(encoding="utf-8"))
    human = doc["surfaces"][hrcp.SURFACE_RUBRIC_ID]
    assert human["pass_threshold"] <= profile.pass_threshold
    assert human["cold_read_question"] == profile.cold_read_question
    judge = {c.external_check_id: (c.id, c.question, c.weight) for c in profile.checks}
    assert len(judge) == len(profile.checks), "two judge checks share one human question"
    asked = {
        c["id"]: (human["judge_check_ids"][c["id"]], c["question"], c["weight"]) for c in human["checks"]
    }
    assert asked == judge
    assert {c["id"] for c in human["checks"] if c["critical"]} <= {c.external_check_id for c in profile.checks if c.critical}


def test_enqueue_nonblocking_dedup_mutex_and_pytest_isolation(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool_v3.json"
    sample_text = (
        "Enterprise AI executive scaling governed agentic platforms across regulated banking and insurance operations. "
        "Productized reusable AI accelerators generating $22M in revenue while expanding gross margins by 20% and uniting actuarial risk rigor."
    )
    excerpts = [
        {
            "source": "resume_engine:Unify Consulting",
            "date": "",
            "excerpt": "Generated $22M in IP-led revenue and expanded gross margins by 20%.",
        }
    ]
    res1 = hrcp.enqueue_exec_summary_candidate_nonblocking(
        core_answer_text=sample_text,
        target_company="New York Life Insurance Company",
        target_role="VP, Head of Artificial Intelligence",
        source_evidence_excerpts=excerpts,
        pool_path=pool_path,
    )
    assert res1["appended"] is True
    assert res1["sample_count"] == 1
    assert pool_path.with_name(f"{pool_path.name}.mutex").exists()

    res2 = hrcp.enqueue_exec_summary_candidate_nonblocking(
        core_answer_text=sample_text,
        target_company="New York Life Insurance Company",
        target_role="VP, Head of Artificial Intelligence",
        source_evidence_excerpts=excerpts,
        pool_path=pool_path,
    )
    assert res2["status"] == "duplicate"
    assert res2["appended"] is False
    assert pool_path.with_name(f"{pool_path.name}.mutex").exists()

    skipped = hrcp.enqueue_exec_summary_candidate_nonblocking(
        core_answer_text=sample_text,
        target_company="New York Life Insurance Company",
        target_role="VP, Head of Artificial Intelligence",
    )
    assert skipped["status"] == "skipped_pytest"
    assert skipped["appended"] is False


def test_closeout_hook_enqueues_under_mutex_and_isolates_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    art = tmp_path / "run_art"
    lane_dir = art / "lanes" / "executive_summary"
    lane_dir.mkdir(parents=True, exist_ok=True)
    exec_text = (
        "Enterprise AI executive aligning governed multi-agent platforms and regulated risk rigor across financial institutions. "
        "Productized reusable AI services generating $22M in revenue and expanding gross margins by 20% while scaling teams from 8 to 28 specialists."
    )
    (lane_dir / "resume_display_text.txt").write_text(exec_text, encoding="utf-8")
    (lane_dir / "judge_packet.json").write_text(
        json.dumps(
            {
                "allowed_fact_packet": [
                    {
                        "employer": "Unify Consulting",
                        "claim_text": "Productized reusable AI services generating $22M in revenue and 20% margin expansion.",
                        "metric_values": ["engineering team scaled from 8 to 28 specialists"],
                    }
                ],
                "section_role_needs": [{"answered_part": ["Lead firmwide AI strategy"]}],
            }
        ),
        encoding="utf-8",
    )
    (art / "apps_rg_u0_validated_request.json").write_text(
        json.dumps(
            {
                "payload": {
                    "app_payload": {
                        "target_company": "Citigroup",
                        "target_role": "Head of AI Strategy - Firmwide AI",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    temp_pool = tmp_path / "hook_pool_v3.json"
    monkeypatch.setenv("APPS_RG_CALIBRATION_POOL_V3_PATH", str(temp_pool))

    payload: dict[str, Any] = {
        "run_id": "run_hook_01",
        "exit_status": "success",
        "execution_status": "completed",
        "outcome_authorized": True,
        "completion_status": "PASS",
        "fault": "",
    }
    mock_emit = {
        "json_path": art / "mandatory.json",
        "markdown_path": art / "mandatory.md",
        "bcg_markdown_path": art / "bcg.md",
        "payload": {"section_failure_forensics": {"required": False, "pass": True}},
        "mandatory_output_gate": {"required": True, "pass": True},
    }

    with patch(
        "apps_rg.runtime.mandatory_run_outputs.emit_mandatory_run_outputs",
        return_value=mock_emit,
    ):
        res = _emit_terminal_mandatory_closeout(
            artifact_dir=art,
            repo_root=_repo_root(),
            payload=dict(payload),
            final_resume_outputs_pre_emitted=False,
        )

    assert res["exit_status"] == "success"
    assert res.get("terminal_closeout_failed") is not True
    saved = json.loads(temp_pool.read_text(encoding="utf-8"))
    assert saved["sample_count"] == 1
    card = saved["items"][0]
    assert card["core_answer_text"] == exec_text
    assert "from 8 to 28 specialists" in card["source_evidence_excerpts"][0]["excerpt"]
    assert "Lead firmwide AI strategy" in card["prompt_text"]
    assert temp_pool.with_name(f"{temp_pool.name}.mutex").exists()

    with (
        patch(
            "apps_rg.runtime.mandatory_run_outputs.emit_mandatory_run_outputs",
            return_value=mock_emit,
        ),
        patch(
            "tools.harvest_resume_judge_calibration_pool.enqueue_exec_summary_candidate_nonblocking",
            side_effect=OSError("simulated pool disk failure"),
        ),
    ):
        res_err = _emit_terminal_mandatory_closeout(
            artifact_dir=art,
            repo_root=_repo_root(),
            payload=dict(payload),
            final_resume_outputs_pre_emitted=False,
        )

    assert res_err["exit_status"] == "success"
    assert res_err["completion_status"] == "PASS"
    assert res_err.get("terminal_closeout_failed") is not True


def _git(cwd: Path, *args: str) -> None:
    import os
    import subprocess

    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=30)


def test_default_live_queue_resolves_to_primary_checkout_from_linked_worktree(tmp_path: Path) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q")
    _git(primary, "commit", "-q", "--allow-empty", "-m", "init")
    linked = tmp_path / "linked"
    _git(primary, "worktree", "add", "-q", "--detach", str(linked))

    assert hrcp.default_live_queue_path(linked) == primary.resolve() / hrcp.DEFAULT_LIVE_QUEUE_REL
    assert hrcp.default_live_queue_path(primary) == primary.resolve() / hrcp.DEFAULT_LIVE_QUEUE_REL
    non_git = tmp_path / "plain"
    non_git.mkdir()
    assert hrcp.default_live_queue_path(non_git) == non_git.resolve() / hrcp.DEFAULT_LIVE_QUEUE_REL


def test_default_enqueue_targets_live_queue_not_tracked_pool(tmp_path: Path) -> None:
    pool = tmp_path / hrcp.DEFAULT_POOL_REL
    pool.parent.mkdir(parents=True)
    pool.write_text(json.dumps({"items": [], "sample_count": 0}), encoding="utf-8")
    before = pool.read_bytes()

    res = hrcp.enqueue_exec_summary_candidate_nonblocking(
        core_answer_text="Enterprise AI executive scaling governed agentic platforms across regulated lenders.",
        target_company="FairSquare",
        target_role="Chief Information & AI Officer",
        repo_root=tmp_path,
        respect_pytest_isolation=False,
    )
    assert res["appended"] is True
    assert Path(res["target_path"]) == (tmp_path / hrcp.DEFAULT_LIVE_QUEUE_REL).resolve()
    assert pool.read_bytes() == before  # tracked pool untouched


def test_promote_live_queue_moves_dedupes_renumbers_and_empties_queue(tmp_path: Path) -> None:
    pool = tmp_path / "pool.json"
    queue = tmp_path / "queue.json"
    shared = "Enterprise AI executive scaling governed agentic platforms across regulated banks."
    hrcp.enqueue_exec_summary_candidate_nonblocking(core_answer_text=shared, pool_path=pool)
    for text in (shared, "Data and AI leader modernizing lending platforms with accountable model governance."):
        hrcp.enqueue_exec_summary_candidate_nonblocking(
            core_answer_text=text, target_company="FairSquare", target_role="CIAO", pool_path=queue
        )

    res = hrcp.promote_live_queue(queue_path=queue, pool_path=pool, repo_root=tmp_path)
    assert res["promoted"] == 1 and res["duplicates"] == 1
    pool_items = json.loads(pool.read_text(encoding="utf-8"))["items"]
    assert [it["case_id"] for it in pool_items] == ["es_live_001", "es_live_002"]
    assert pool_items[1]["target_job_card"]["target_company"] == "FairSquare"
    assert json.loads(queue.read_text(encoding="utf-8"))["items"] == []
    assert hrcp.promote_live_queue(queue_path=tmp_path / "missing.json", pool_path=pool)["status"] == "empty_queue"


def test_promote_keeps_the_company_cap_and_partition(tmp_path: Path) -> None:
    paths = _rebalance(tmp_path)
    before = json.loads(paths["pool_path"].read_text(encoding="utf-8"))
    for company in ("SteerSuite", "Anthropic", "Truist"):
        hrcp.enqueue_exec_summary_candidate_nonblocking(
            core_answer_text=_summary(company, 99),
            target_company=company,
            target_role="Chief AI Officer",
            source_evidence_excerpts=[{"source": "resume_engine:Unify Consulting", "excerpt": CLAIM}],
            pool_path=tmp_path / "new_queue.json",
        )
    facts = evidence.SavedFacts([tmp_path / "runs"], _career())
    res = hrcp.promote_live_queue(
        queue_path=tmp_path / "new_queue.json", pool_path=paths["pool_path"], repo_root=_repo_root(), facts=facts
    )
    assert (res["promoted"], res["held"]) == (2, 1)
    held = json.loads((tmp_path / "new_queue.json").read_text(encoding="utf-8"))["items"]
    assert [hrcp._company(it) for it in held] == ["SteerSuite"]
    after = json.loads(paths["pool_path"].read_text(encoding="utf-8"))["items"]
    assert after[: len(before["items"])] == before["items"]
    parts = {it["partition"] for it in after if hrcp._company(it) == "Anthropic"}
    assert len(parts) == 1
    assert _verify(paths) == []
