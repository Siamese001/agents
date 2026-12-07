"""Unit tests for Wave 3 Round A Executive Summary pool harvester and closeout hook."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from apps_rg.runtime.orchestration.r3r4_whole_run_orchestration import (
    _emit_terminal_mandatory_closeout,
)
from tools import harvest_resume_judge_calibration_pool as hrcp


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _make_fake_carbon_runs(base_dir: Path) -> Path:
    specs = [
        (
            "nyl_v1",
            "New York Life Insurance Company",
            "VP, Head of Artificial Intelligence",
            "Governed AI leader aligning regulated insurance operations, field adoption, and actuarial model-risk controls across enterprise portfolios. ",
        ),
        (
            "nyl_v2",
            "New York Life Insurance Company",
            "VP, Head of Artificial Intelligence",
            "Enterprise ML executive delivering production platform reliability, cross-unit compliance lineage, and measurable business outcomes for insurers. ",
        ),
        (
            "nyl_v3",
            "New York Life Insurance Company",
            "VP, Head of Artificial Intelligence",
            "Technology leader driving regulated core modernization, advisor workflow enablement, and disciplined AI governance at scale. ",
        ),
        (
            "citi_v1",
            "Citigroup",
            "Head of AI Strategy - Firmwide AI",
            "Firmwide AI strategy executive uniting capital allocation, cross-franchise operating governance, and model-risk discipline across global banking. ",
        ),
        (
            "citi_v2",
            "Citigroup",
            "Head of AI Strategy - Firmwide AI",
            "Strategic AI operating-model leader aligning three-lines-of-defense risk controls, platform commercialization, and enterprise transformation. ",
        ),
        (
            "citi_v3",
            "Citigroup",
            "Head of AI Strategy - Firmwide AI",
            "Principal AI strategist guiding strategic partner selection, C-suite investment rigor, and measurable banking productivity capture. ",
        ),
    ]
    tail = (
        "Productized reusable agentic services generating $22M in IP-led revenue and expanding gross margins by 20% while scaling teams from 8 to 28 specialists. "
        "Grounded in Fellow of the Society of Actuaries (FSA) risk modeling and Basel III data lineage discipline."
    )
    for run_name, company, role, lead in specs:
        rdir = base_dir / run_name
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "resume_display_text.txt").write_text(lead + tail, encoding="utf-8")
        (rdir / "validated_request.json").write_text(
            json.dumps(
                {
                    "payload": {
                        "app_payload": {
                            "target_company": company,
                            "target_role": role,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        (rdir / "judge_packet.json").write_text(
            json.dumps(
                {
                    "allowed_fact_packet": [
                        {
                            "employer": "Unify Consulting",
                            "claim_text": "Productized reusable agentic AI platforms and governed model-risk compliance workflows generating $22M in IP-led revenue and expanding gross margins by 20% while scaling from 8 to 28 specialists.",
                            "metric_values": ["$22M IP-led revenue", "+20% gross margin"],
                        },
                        {
                            "employer": "IBM",
                            "claim_text": "Led cloud modernization and regulated banking and insurance data governance platforms with strategic cloud partnerships generating $15M incremental co-sell revenue.",
                            "metric_values": ["99.9% uptime"],
                        },
                        {
                            "employer": "Ernst & Young / Early Career Roles",
                            "claim_text": "Fellow of the Society of Actuaries (FSA) actuarial risk modeling and Basel III data lineage frameworks cutting regulatory reporting errors by 40%.",
                            "metric_values": ["40% error reduction"],
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        (rdir / "external_model_usage_ledger.jsonl").write_text(
            json.dumps(
                {
                    "stage": "L2.section_generation",
                    "model": "gemini-4-carbon-high",
                    "requested_model": "gemini-4-carbon-high",
                    "observed_model": "gemini-4-carbon-high",
                    "degraded_writer": False,
                }
            )
            + "\n",
            encoding="utf-8",
        )
    return base_dir


def test_build_and_verify_round_a_pool_and_studio_batches(tmp_path: Path) -> None:
    repo = _repo_root()
    seeds_path = repo / "evals" / "resume_exec_summary_seed_candidates_v3.json"
    carbon_dir = _make_fake_carbon_runs(tmp_path / "carbon_runs")
    pool_out = tmp_path / "resume_exec_summary_pool_v3.json"
    ledger_out = tmp_path / "ide_judge_resume_exec_summary_human_labels_v3.json"

    hrcp.write_round_a_artifacts(
        repo_root=repo,
        carbon_runs_dir=carbon_dir,
        seeds_path=seeds_path,
        pool_path=pool_out,
        ledger_path=ledger_out,
    )

    errs = hrcp.verify_pool_and_ledger(
        repo_root=repo,
        pool_path=pool_out,
        ledger_path=ledger_out,
        check_v2_baseline=False,
    )
    assert errs == [], f"Unexpected verification errors: {errs}"

    pool_data = json.loads(pool_out.read_text(encoding="utf-8"))
    assert pool_data["sample_count"] == 14
    assert pool_data["canonical_count"] == 12
    assert pool_data["repeat_anchor_count"] == 2
    assert [it["case_id"] for it in pool_data["items"]] == [
        f"es_round_a_{idx:02d}" for idx in range(1, 15)
    ]

    ledger_data = json.loads(ledger_out.read_text(encoding="utf-8"))
    assert ledger_data["record_count"] == 0
    assert ledger_data["records"] == []
    assert ledger_data["external_rubric_sha256"] == hrcp.EXTERNAL_RUBRIC_SHA256


def test_verify_detects_forbidden_leak_and_repeat_mismatch(tmp_path: Path) -> None:
    repo = _repo_root()
    seeds_path = repo / "evals" / "resume_exec_summary_seed_candidates_v3.json"
    carbon_dir = _make_fake_carbon_runs(tmp_path / "carbon_runs")
    pool_out = tmp_path / "resume_exec_summary_pool_v3.json"
    ledger_out = tmp_path / "ide_judge_resume_exec_summary_human_labels_v3.json"

    hrcp.write_round_a_artifacts(
        repo_root=repo,
        carbon_runs_dir=carbon_dir,
        seeds_path=seeds_path,
        pool_path=pool_out,
        ledger_path=ledger_out,
    )
    tampered = json.loads(pool_out.read_text(encoding="utf-8"))
    for item in tampered["items"]:
        if not item.get("is_repeat_anchor"):
            item["model_id"] = "gemini-4-carbon-high"
            break
    pool_out.write_text(json.dumps(tampered, indent=2), encoding="utf-8")

    errs = hrcp.verify_pool_and_ledger(
        repo_root=repo,
        pool_path=pool_out,
        ledger_path=ledger_out,
        check_v2_baseline=False,
    )
    assert any("model_id" in err for err in errs)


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
                    }
                ]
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
    assert saved["items"][0]["core_answer_text"] == exec_text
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
