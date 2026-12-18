"""W7.1 — patch-run mode: re-dispatch only failed lanes of an existing integrated run.

Synthetic run-dir fixtures with no live provider calls. A seeded integrated run carries a real
whole-resume allocation bundle, frozen once per module by the production builder and writer, as
a real run does: a patch round re-dispatches lanes only against the allocation the source run
froze. Covers auto-selection, dependency ordering, input re-derivation, refusal paths,
latest-dir determinism, receipt schema, and --dry-run.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from apps_rg.repository_layout import resolve_repository_path
from apps_rg.runtime.internal.generated_lane_rollup import GENERATED_LANES
from apps_rg.runtime.orchestration import patch_run as pr
from apps_rg.runtime.orchestration.patch_run import (
    PATCH_RUN_RECEIPT_ARTIFACT,
    PatchRunInputError,
    build_patch_plan,
    classify_all_lane_states,
    derive_patch_targeting,
    execute_patch_run,
    latest_lane_run_dir_any,
    parse_cli_command_flags,
    select_patch_lanes,
)


def test_patch_run_input_error_has_cli_config_exit_code() -> None:
    assert pr.PatchRunInputError.exit_code == 2

_GREEN_DEFAULT = tuple(
    lane
    for lane in GENERATED_LANES
    if lane not in ("headline", "executive_summary", "ibm_bullets", "ibm_narrative")
)


@pytest.fixture(autouse=True)
def _test_harness_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RG_TEST_HARNESS", "1")


_RGE_ROOT = Path(__file__).resolve().parents[3]
_ALLOCATION_FILES = (
    "resume_graph_allocation_plan.json",
    "resume_graph_usage_ledger.json",
    "section_final_graph_evidence_contracts.json",
    "c03_section_graph_plans.json",
)
_FROZEN_ALLOCATION: dict[str, Path] = {}


@pytest.fixture(scope="module", autouse=True)
def _frozen_allocation_scratch(tmp_path_factory: pytest.TempPathFactory) -> Any:
    _FROZEN_ALLOCATION["scratch"] = tmp_path_factory.mktemp("frozen_allocation")
    yield
    _FROZEN_ALLOCATION.clear()


def _frozen_allocation_source() -> Path:
    """One real whole-resume allocation bundle for the module (production builder and writer)."""
    built = _FROZEN_ALLOCATION.get("bundle_dir")
    if built is None:
        from apps_rg.runtime.c0.resume_graph_allocation import (
            build_whole_resume_graph_allocation,
            write_whole_resume_graph_allocation_bundle,
        )

        bundle = build_whole_resume_graph_allocation(
            repo_root=_RGE_ROOT,
            target_role="VP Global Head of Agentic AI Solutions",
            jd_text="VP Global Head of Agentic AI Solutions JD body",
            briefing_text="AIG targeting brief",
        )
        refs = write_whole_resume_graph_allocation_bundle(
            bundle, output_dir=_FROZEN_ALLOCATION["scratch"] / "resume_graph_allocation"
        )
        built = Path(refs["allocation_plan"]).parent
        _FROZEN_ALLOCATION["bundle_dir"] = built
    return built


def _seed_frozen_allocation(run_dir: Path) -> Path:
    """Copy the module's real allocation bundle into the run, where Phase 1 writes it."""
    source = _frozen_allocation_source()
    allocation_dir = run_dir / "modular_r4" / "resume_graph_allocation"
    allocation_dir.mkdir(parents=True, exist_ok=True)
    for name in _ALLOCATION_FILES:
        shutil.copyfile(source / name, allocation_dir / name)
    return allocation_dir


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _seed_repo(tmp_path: Path) -> Path:
    """Minimal standalone repo with the package marker required by repository_root."""
    repo = tmp_path / "repo"
    package = repo / "src" / "apps_rg"
    (package / "resume" / "base").mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    cfg_dir = repo / "config" / "profiles" / "apps_rg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "pipeline_defaults.yaml").write_text(
        'schema_version: "1.0"\napp_id: apps_rg\nprofile_type: pipeline_defaults\n'
        "pipeline_config:\n  default_timeout_seconds: 900\n"
        "namespace_defaults:\n"
        '  artifact_namespace: "artifacts/apps_rg/runs"\n'
        '  log_namespace: "apps_rg/pipeline_logs"\n',
        encoding="utf-8",
    )
    return repo


def _seed_jd_and_brief(repo: Path) -> tuple[Path, Path]:
    jd = resolve_repository_path(repo, "apps_rg/config/targeting/aig_jd.txt")
    jd.parent.mkdir(parents=True, exist_ok=True)
    jd.write_text("VP Global Head of Agentic AI Solutions JD body", encoding="utf-8")
    brief = resolve_repository_path(repo, "apps_rg/config/targeting/aig_brief.md")
    brief.write_text("AIG targeting brief", encoding="utf-8")
    return jd, brief


def _seed_lane_run(
    repo: Path,
    run_dir: Path,
    lane: str,
    run_id: str,
    *,
    x3_code: str = "X3_ALLOW",
    product_quality: str = "PASS",
    successful_pointer: bool = True,
    command: str | None = None,
) -> Path:
    lane_root = run_dir / "modular_r4" / "sections" / lane
    rd = lane_root / "real" / run_id
    rd.mkdir(parents=True, exist_ok=True)
    _write_json(
        rd / "l2_output.json",
        {
            "section_id": lane,
            "run_id": run_id,
            "runtime_generation_status": "REAL_LLM",
            "product_quality_status": product_quality,
        },
    )
    _write_json(rd / "x3_disposition.json", {"x3_code": x3_code})
    _write_json(
        rd / "x2_gate_outputs.json",
        {"x2_passed": 1, "x2_failed": 0, "total_x2_gates": 1, "failed_gates": []},
    )
    cmd = command if command is not None else (
        "C:\\repo\\apps_rg\\__main__.py --target-company AIG "
        "--target-role VP Global Head of Agentic AI Solutions --target-level VP "
        "--jd apps_rg/config/targeting/aig_jd.txt "
        "--manual-brief apps_rg/config/targeting/aig_brief.md "
        f"--artifact-dir {run_dir}"
    )
    _write_json(
        rd / "run_manifest.json",
        {
            "run_id": run_id,
            "section_id": lane,
            "provider_requested": "external_claude",
            "provider_attempted": True,
            "runtime_generation_status": "REAL_LLM",
            "command": cmd,
        },
    )
    _write_json(
        rd / "provider_request.json",
        {"provider_requested": "external_claude", "provider_attempted": True},
    )
    frozen_digest = pr._whole_resume_graph_digest_for_run(run_dir)
    if frozen_digest:
        # A real lane binds its final claims to the run's frozen allocation (graph_claim_bindings).
        _write_json(
            rd / "graph_claim_bindings.json",
            {
                "section_id": lane,
                "active": True,
                "status": "PASS",
                "pass": True,
                "allocation_plan_digest": frozen_digest,
                "claim_count": 1,
                "bound_claim_count": 1,
            },
        )
    ptr = {
        "run_id": run_id,
        "run_dir": rd.relative_to(repo).as_posix(),
        "section_id": lane,
    }
    _write_json(lane_root / "latest_real_run.json", ptr)
    if successful_pointer:
        _write_json(lane_root / "latest_successful_real_run.json", ptr)
    return rd


def _seed_integrated_run(
    tmp_path: Path,
    *,
    green: tuple[str, ...] = _GREEN_DEFAULT,
    blocked: tuple[str, ...] = ("headline", "executive_summary", "ibm_bullets"),
    pre_run_blocked: dict[str, str] | None = None,
    with_ingress: bool = True,
    frozen_allocation: bool = True,
) -> tuple[Path, Path]:
    """Synthetic integrated run dir mirroring the attempt4 shape (7 green / 3 blocked /
    1 upstream-blocked by default), with the real allocation bundle Phase 1 froze unless
    ``frozen_allocation`` is False (a source run that stopped before freezing it)."""
    repo = _seed_repo(tmp_path)
    _seed_jd_and_brief(repo)
    run_dir = repo / "artifacts" / "apps_rg" / "e2e_aig_verify" / "attempt_fixture"
    (run_dir / "modular_r4" / "sections").mkdir(parents=True, exist_ok=True)
    if frozen_allocation:
        _seed_frozen_allocation(run_dir)
    if with_ingress:
        _write_json(
            run_dir / "ingress_raw.json",
            {
                "target_company": "AIG",
                "target_role": "VP Global Head of Agentic AI Solutions",
                "generation_mode": "strategic_tailor",
                "manual_brief": "apps_rg/config/targeting/aig_brief.md",
                "auto_research_internal": True,
                "research_via": None,
            },
        )
    for lane in green:
        _seed_lane_run(repo, run_dir, lane, f"{lane}_20260610_120000")
    for lane in blocked:
        _seed_lane_run(
            repo,
            run_dir,
            lane,
            f"{lane}_20260610_120000",
            x3_code="X3_BLOCK",
        )
    for lane, blocker in (pre_run_blocked or {"ibm_narrative": "UPSTREAM_BULLETS_NOT_FINALIZED"}).items():
        _write_json(
            run_dir / "modular_r4" / "sections" / lane / "integrated_lane_pre_run_failure.json",
            {
                "schema_version": "integrated_lane_pre_run_failure_v1",
                "lane_id": lane,
                "status": "PRE_RUN_BLOCKED",
                "blocker": blocker,
                "dispatch_result": {"fault": "upstream_not_finalized"},
            },
        )
    return repo, run_dir


# --------------------------------------------------------------- command parsing


def test_parse_cli_command_flags_multiword_values() -> None:
    cmd = (
        "C:\\x\\__main__.py --target-company AIG "
        "--target-role VP Global Head of Agentic AI Solutions --target-level VP "
        "--jd apps_rg/config/targeting/aig_jd.txt --manual-brief b.md --artifact-dir d"
    )
    flags = parse_cli_command_flags(cmd)
    assert flags["--target-company"] == "AIG"
    assert flags["--target-role"] == "VP Global Head of Agentic AI Solutions"
    assert flags["--target-level"] == "VP"
    assert flags["--jd"] == "apps_rg/config/targeting/aig_jd.txt"


# --------------------------------------------------------------- targeting derivation


def test_derive_patch_targeting_from_persisted_artifacts(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    t = derive_patch_targeting(repo, run_dir)
    assert t.target_company == "AIG"
    assert t.target_role == "VP Global Head of Agentic AI Solutions"
    assert t.target_level == "VP"
    assert t.job_description_ref.endswith("aig_jd.txt")
    assert Path(t.job_description_ref).is_file()
    assert t.manual_brief.endswith("aig_brief.md")
    assert t.generation_mode == "strategic_tailor"
    assert t.sources["target_company"] == "ingress_raw.json"
    assert "command:--jd" in t.sources["job_description_ref"]


def test_derive_patch_targeting_from_pointer_command_without_real_dirs(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    sections_root = run_dir / "modular_r4" / "sections"
    lane_rd = latest_lane_run_dir_any(sections_root, "competencies")
    assert lane_rd is not None
    command = json.loads((lane_rd / "run_manifest.json").read_text(encoding="utf-8"))["command"]

    for lane in GENERATED_LANES:
        lane_root = sections_root / lane
        for pointer_name in ("latest_successful_real_run.json", "latest_real_run.json"):
            pointer_path = lane_root / pointer_name
            if not pointer_path.is_file():
                continue
            pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
            pointer["command"] = command
            pointer["run_dir"] = f"artifacts/apps_rg/runtime_proofs/missing_{lane}"
            _write_json(pointer_path, pointer)
        real_root = lane_root / "real"
        if real_root.is_dir():
            shutil.rmtree(real_root)

    t = derive_patch_targeting(repo, run_dir)
    assert t.target_company == "AIG"
    assert t.target_role == "VP Global Head of Agentic AI Solutions"
    assert t.target_level == "VP"
    assert t.job_description_ref.endswith("aig_jd.txt")
    assert t.sources["job_description_ref"].endswith(
        "latest_successful_real_run.json:command:--jd"
    )


def test_derive_patch_targeting_preserves_existing_lane_briefing(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    sections_root = run_dir / "modular_r4" / "sections"
    existing_briefing = "Existing accepted lane briefing text"
    for lane in ("competencies", "unify_bullets"):
        lane_rd = latest_lane_run_dir_any(sections_root, lane)
        assert lane_rd is not None
        _write_json(lane_rd / "runtime_payload.json", {"briefing": existing_briefing})
        _write_json(
            lane_rd / "section_input_usage_ledger.json",
            {"input_refs": {"briefing_hash": "majority_hash"}},
        )

    t = derive_patch_targeting(repo, run_dir)
    assert t.manual_brief == existing_briefing
    assert t.sources["manual_brief"] == (
        "lane:runtime_payload.majority_briefing_hash:majority_hash"
    )


def test_derive_targeting_uses_root_u0_request_when_lane_metadata_lacks_jd(
    tmp_path: Path,
) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    sections_root = run_dir / "modular_r4" / "sections"
    for lane in GENERATED_LANES:
        lane_rd = latest_lane_run_dir_any(sections_root, lane)
        if lane_rd is None:
            continue
        manifest_path = lane_rd / "run_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["command"] = ""
        _write_json(manifest_path, manifest)

    _write_json(
        run_dir / "apps_rg_u0_validated_request.json",
        {
            "payload": {
                "app_payload": {
                    "target_company": "AIG",
                    "target_role": "VP Global Head of Agentic AI Solutions",
                    "job_description_ref": "apps_rg/config/targeting/aig_jd.txt",
                    "briefing_artifact_ref": "apps_rg/config/targeting/aig_brief.md",
                }
            }
        },
    )

    t = derive_patch_targeting(repo, run_dir)
    assert t.job_description_ref.endswith("aig_jd.txt")
    assert t.sources["job_description_ref"] == (
        "root:apps_rg_u0_validated_request.json:app_payload"
    )


def test_derive_targeting_preserves_authorized_handoff_path_over_lane_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    sections_root = run_dir / "modular_r4" / "sections"
    for lane in ("competencies", "unify_bullets"):
        lane_rd = latest_lane_run_dir_any(sections_root, lane)
        assert lane_rd is not None
        _write_json(lane_rd / "runtime_payload.json", {"briefing": "lane briefing text"})
        _write_json(
            lane_rd / "section_input_usage_ledger.json",
            {"input_refs": {"briefing_hash": "majority_hash"}},
        )

    seen: dict[str, str] = {}

    def _authorized(**kwargs: str) -> bool:
        seen.update(kwargs)
        return True

    monkeypatch.setattr(pr, "_is_authorized_handoff_reference", _authorized)
    t = derive_patch_targeting(repo, run_dir)
    assert t.manual_brief.endswith("aig_brief.md")
    assert t.sources["manual_brief"] == "ingress_raw.json"
    assert seen["brief_ref"].endswith("aig_brief.md")


def test_derive_targeting_jd_text_fallback_when_jd_file_gone(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    resolve_repository_path(repo, "apps_rg/config/targeting/aig_jd.txt").unlink()
    # Persist an app_payload JD text on one executed lane.
    lane_rd = latest_lane_run_dir_any(run_dir / "modular_r4" / "sections", "competencies")
    assert lane_rd is not None
    _write_json(
        lane_rd / "validated_request.json",
        {
            "payload": {
                "app_payload": {
                    "target_company": "AIG",
                    "target_role": "VP Global Head of Agentic AI Solutions",
                    "job_description_text": "Inline JD body from validated_request",
                    "user_constraints": {"briefing_text": "inline brief"},
                }
            }
        },
    )
    t = derive_patch_targeting(repo, run_dir)
    assert t.job_description_ref == ""
    assert t.job_description_text == "Inline JD body from validated_request"
    assert t.sources["job_description_text"] == "lane:validated_request.app_payload"


def test_derive_targeting_refuses_when_inputs_missing(tmp_path: Path) -> None:
    repo = _seed_repo(tmp_path)
    run_dir = repo / "artifacts" / "apps_rg" / "e2e_aig_verify" / "attempt_empty"
    (run_dir / "modular_r4" / "sections").mkdir(parents=True, exist_ok=True)
    with pytest.raises(PatchRunInputError) as ei:
        derive_patch_targeting(repo, run_dir)
    msg = str(ei.value)
    assert "target_company" in msg
    assert "jd" in msg


# --------------------------------------------------------------- selection + ordering


def test_auto_selection_picks_exactly_non_authorized_lanes(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    states = classify_all_lane_states(repo, run_dir)
    for lane in _GREEN_DEFAULT:
        assert states[lane]["authorized"], (lane, states[lane])
        assert states[lane]["state"] == "AUTHORIZED:X3_ALLOW"
    for lane in ("headline", "executive_summary", "ibm_bullets"):
        assert not states[lane]["authorized"]
        assert states[lane]["state"] == "EXECUTED_X3_BLOCK"
    assert not states["ibm_narrative"]["authorized"]

    targets = select_patch_lanes(states)
    assert set(targets) == {"headline", "executive_summary", "ibm_bullets", "ibm_narrative"}


def test_banked_lane_requires_binding_to_current_frozen_allocation(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path, frozen_allocation=False)
    digest = "a" * 64
    _write_json(
        run_dir
        / "modular_r4"
        / "resume_graph_allocation"
        / "resume_graph_allocation_plan.json",
        {"allocation_plan_digest": digest},
    )
    lane_dir = latest_lane_run_dir_any(
        run_dir / "modular_r4" / "sections", "competencies"
    )
    assert lane_dir is not None

    missing = pr.classify_lane_state(repo, run_dir, "competencies")
    assert missing["authorized"] is False
    assert missing["state"] == "STALE_WHOLE_RESUME_GRAPH_AUTHORITY"
    assert missing["reason"] == "frozen_graph_claim_binding_missing"

    _write_json(
        lane_dir / "graph_claim_bindings.json",
        {
            "active": True,
            "status": "PASS",
            "pass": True,
            "allocation_plan_digest": "b" * 64,
            "claim_count": 2,
            "bound_claim_count": 2,
        },
    )
    mismatched = pr.classify_lane_state(repo, run_dir, "competencies")
    assert mismatched["authorized"] is False
    assert "frozen_graph_allocation_digest_mismatch" in mismatched["reason"]

    _write_json(
        lane_dir / "graph_claim_bindings.json",
        {
            "active": True,
            "status": "PASS",
            "pass": True,
            "allocation_plan_digest": digest,
            "claim_count": 2,
            "bound_claim_count": 2,
        },
    )
    current = pr.classify_lane_state(repo, run_dir, "competencies")
    assert current["authorized"] is True
    assert current["state"] == "AUTHORIZED:X3_ALLOW"


def test_ordering_narrative_after_its_bullets_lane(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    plan = build_patch_plan(run_dir)
    targets = plan.target_lanes
    assert targets.index("ibm_bullets") < targets.index("ibm_narrative")
    # Canonical dependency order overall.
    assert targets == [lane for lane in GENERATED_LANES if lane in set(targets)]


def test_refuse_authorized_lane_without_force(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    states = classify_all_lane_states(repo, run_dir)
    with pytest.raises(PatchRunInputError) as ei:
        select_patch_lanes(states, sections_csv="competencies,headline")
    assert "competencies" in str(ei.value)
    assert "--force-lanes" in str(ei.value)

    targets = select_patch_lanes(
        states, sections_csv="competencies,headline", force_lanes_csv="competencies"
    )
    assert targets == ["competencies", "headline"]


def test_refuse_unknown_section_and_unknown_force_lane(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    states = classify_all_lane_states(repo, run_dir)
    with pytest.raises(PatchRunInputError):
        select_patch_lanes(states, sections_csv="not_a_lane")
    with pytest.raises(PatchRunInputError):
        select_patch_lanes(states, force_lanes_csv="not_a_lane")


# --------------------------------------------------------------- refusal paths


def test_build_plan_refuses_missing_run_dir(tmp_path: Path) -> None:
    with pytest.raises(PatchRunInputError) as ei:
        build_patch_plan(tmp_path / "nope")
    assert "does not exist" in str(ei.value)


def test_build_plan_refuses_non_integrated_dir(tmp_path: Path) -> None:
    d = tmp_path / "plain"
    d.mkdir()
    with pytest.raises(PatchRunInputError) as ei:
        build_patch_plan(d)
    assert "modular_r4/sections" in str(ei.value)


def test_patch_runtime_preflight_blocks_missing_signing_secret_before_dispatch(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    with pytest.raises(PatchRunInputError, match="missing APPS_RG_ROUTE_HMAC_SECRET"):
        pr._run_patch_runtime_preflight(run_dir, environ={})

    receipt = json.loads(
        (run_dir / pr.PATCH_RUN_PREFLIGHT_ARTIFACT).read_text(encoding="utf-8")
    )
    assert receipt["status"] == "BLOCKED"
    assert receipt["dispatch_eligible"] is False
    assert receipt["route_signing_secret_present"] is False
    assert receipt["secret_material_recorded"] is False


def test_patch_runtime_preflight_records_presence_without_secret_material(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    secret = "never-write-this-secret"
    receipt = pr._run_patch_runtime_preflight(
        run_dir,
        environ={
            "APPS_RG_ROUTE_HMAC_SECRET": secret,
            "APPS_RG_ROUTE_HMAC_KEY_ID": "patch-session-key",
        },
    )

    raw = (run_dir / pr.PATCH_RUN_PREFLIGHT_ARTIFACT).read_text(encoding="utf-8")
    assert receipt["status"] == "PASS"
    assert receipt["route_signing_key_id_present"] is True
    assert secret not in raw


# --------------------------------------------------------------- latest-dir determinism


def test_latest_lane_run_dir_is_lexicographic_not_mtime(tmp_path: Path) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    sections_root = run_dir / "modular_r4" / "sections"
    older = _seed_lane_run(repo, run_dir, "headline", "headline_20260609_010101", x3_code="X3_BLOCK")
    newer = latest_lane_run_dir_any(sections_root, "headline")
    assert newer is not None
    assert newer.name == "headline_20260610_120000"
    # Touch the older dir last — selection must stay deterministic (name order).
    import os

    os.utime(older, None)
    again = latest_lane_run_dir_any(sections_root, "headline")
    assert again is not None and again.name == "headline_20260610_120000"


# --------------------------------------------------------------- dry-run


def test_dry_run_prints_plan_and_exits_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    plan = build_patch_plan(run_dir)
    result = execute_patch_run(plan, dry_run=True)
    out = capsys.readouterr().out
    assert result["exit_code"] == 0
    assert "PATCH RUN PLAN" in out
    assert "DRY RUN" in out
    assert "ibm_bullets, ibm_narrative, executive_summary, headline" in out
    # Dry run executes nothing and writes no receipt.
    assert not (run_dir / PATCH_RUN_RECEIPT_ARTIFACT).is_file()


# --------------------------------------------------------------- execute (stubbed)


def _stub_dispatch_factory(repo: Path, run_dir: Path, calls: list[str]):
    def _stub(*, plan: Any, lane: str, lane_provider: str) -> dict[str, Any]:
        calls.append(lane)
        rd = _seed_lane_run(repo, run_dir, lane, f"{lane}_20260611_090000")
        return {
            "exit_status": "success",
            "x3_disposition": "X3_ALLOW",
            "artifact_dir": str(rd),
        }

    return _stub


def test_execute_patch_run_dispatch_order_receipt_and_exit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    real_find_repo_root = pr.find_repo_root
    monkeypatch.setattr(
        pr,
        "find_repo_root",
        lambda start=None: repo if start is None else real_find_repo_root(start),
    )
    # Companion upstream acceptance: stubbed run dirs do not carry full bullet
    # finalization evidence — accept once the bullets lane has been re-dispatched.
    import apps_rg.runtime.validators.companion_bullet_finalization as cbf

    monkeypatch.setattr(
        cbf,
        "companion_accepted_in_modular_sections_root",
        lambda *a, **k: True,
    )
    _patch_embedding_preflight(monkeypatch, [])

    calls: list[str] = []
    plan = build_patch_plan(run_dir)
    prior_states = {lane: plan.lane_states[lane]["state"] for lane in GENERATED_LANES}

    def _stub_aggregate(plan_arg: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "decisive_status": "PASS",
            "failure_reason": "",
            "full_success_eligibility": {"eligible": True, "reasons": []},
        }

    result = execute_patch_run(
        plan,
        dispatch_fn=_stub_dispatch_factory(repo, run_dir, calls),
        aggregate_fn=_stub_aggregate,
    )

    # Dispatch order: Wave-0 independent lanes first, then Wave-1 companion narrative.
    assert set(calls[:3]) == {"ibm_bullets", "executive_summary", "headline"}
    assert calls[3] == "ibm_narrative"
    assert calls.index("ibm_bullets") < calls.index("ibm_narrative")

    assert result["exit_code"] == 0
    assert result["all_lanes_authorized"] is True

    receipt_path = run_dir / PATCH_RUN_RECEIPT_ARTIFACT
    assert receipt_path.is_file()
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    for key in (
        "patched_lanes",
        "prior_states",
        "new_states",
        "lane_dir_chosen_per_lane",
        "decisive_status",
        "full_success_eligibility",
        "exit_code",
    ):
        assert key in receipt, key
    assert receipt["patched_lanes"] == ["ibm_bullets", "ibm_narrative", "executive_summary", "headline"]
    assert receipt["prior_states"] == prior_states
    assert receipt["prior_states"]["headline"] == "EXECUTED_X3_BLOCK"
    assert receipt["prior_state_reasons"]["headline"] == "x3_not_allow:X3_BLOCK"
    assert receipt["prior_state_reasons"]["ibm_narrative"] == "UPSTREAM_BULLETS_NOT_FINALIZED"
    assert receipt["new_states"]["headline"] == "AUTHORIZED:X3_ALLOW"
    assert receipt["new_state_reasons"]["headline"] == "ok"
    assert receipt["new_states"]["competencies"] == "AUTHORIZED:X3_ALLOW"
    assert receipt["lane_dir_chosen_per_lane"]["headline"].endswith("headline_20260611_090000")
    # Banked lane untouched: chosen dir is still the original green run dir.
    assert receipt["lane_dir_chosen_per_lane"]["competencies"].endswith(
        "competencies_20260610_120000"
    )


def test_execute_patch_run_upstream_still_blocked_narrative_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    real_find_repo_root = pr.find_repo_root
    monkeypatch.setattr(
        pr,
        "find_repo_root",
        lambda start=None: repo if start is None else real_find_repo_root(start),
    )
    import apps_rg.runtime.validators.companion_bullet_finalization as cbf

    monkeypatch.setattr(
        cbf,
        "companion_accepted_in_modular_sections_root",
        lambda *a, **k: False,
    )
    _patch_embedding_preflight(monkeypatch, [])

    calls: list[str] = []
    plan = build_patch_plan(run_dir)
    result = execute_patch_run(
        plan,
        dispatch_fn=_stub_dispatch_factory(repo, run_dir, calls),
        aggregate_fn=lambda plan_arg, **kw: {
            "decisive_status": "FAIL",
            "failure_reason": "fatal_lane_recipe_policy:ibm_narrative:UPSTREAM_BULLETS_NOT_FINALIZED",
            "full_success_eligibility": {"eligible": False, "reasons": ["x"]},
        },
    )
    # Narrative lane never dispatched — pre-run blocked again.
    assert "ibm_narrative" not in calls
    assert result["exit_code"] == 1
    receipt = json.loads((run_dir / PATCH_RUN_RECEIPT_ARTIFACT).read_text(encoding="utf-8"))
    assert receipt["lane_dispatch_results"]["ibm_narrative"]["fault"] == "upstream_not_finalized"
    pre = json.loads(
        (
            run_dir
            / "modular_r4"
            / "sections"
            / "ibm_narrative"
            / "integrated_lane_pre_run_failure.json"
        ).read_text(encoding="utf-8")
    )
    assert pre["blocker"] == "UPSTREAM_BULLETS_NOT_FINALIZED"


# --------------------------------------------------------------- targeting threading (live defect 2026-06-11)


def _patch_embedding_preflight(
    monkeypatch: pytest.MonkeyPatch, preflight_calls: list[tuple[str, Any]]
) -> None:
    """Capture the whole-run embedding env preflight instead of mutating process env."""
    import apps_rg.runtime.embedding_settings as emb

    monkeypatch.setattr(
        emb,
        "bootstrap_apps_rg_embedding_env",
        lambda repo_root=None: preflight_calls.append(("bootstrap", repo_root)) or {},
    )
    monkeypatch.setattr(
        emb,
        "apply_apps_rg_embedding_env_guards",
        lambda *a, **k: preflight_calls.append(("guards", k.get("chroma_persist_dir")))
        or object(),
    )
    monkeypatch.setattr(
        emb,
        "write_embedding_settings_receipt",
        lambda artifact_dir, settings: preflight_calls.append(("receipt", artifact_dir))
        or None,
    )


def test_patch_run_restores_persisted_whole_resume_graph_bindings(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    allocation_dir = _seed_frozen_allocation(run_dir)
    plan = json.loads((allocation_dir / "resume_graph_allocation_plan.json").read_text(encoding="utf-8"))
    bindings = pr._whole_resume_graph_env_for_patch(run_dir)

    assert Path(bindings["APPS_RG_RESUME_GRAPH_ALLOCATION_PLAN"]).name == (
        "resume_graph_allocation_plan.json"
    )
    assert Path(bindings["APPS_RG_RESUME_GRAPH_USAGE_LEDGER"]).name == (
        "resume_graph_usage_ledger.json"
    )
    assert Path(bindings["APPS_RG_SECTION_FINAL_GRAPH_EVIDENCE_CONTRACTS"]).name == (
        "section_final_graph_evidence_contracts.json"
    )
    authority = pr._whole_resume_graph_rollup_authority(
        repo=tmp_path,
        run_dir=run_dir,
    )
    assert authority["resume_graph_allocation_plan_digest"] == plan[
        "allocation_plan_digest"
    ]
    assert authority["resume_graph_allocation_refs"] == {
        "allocation_plan": (
            "run/modular_r4/resume_graph_allocation/resume_graph_allocation_plan.json"
        ),
        "usage_ledger": (
            "run/modular_r4/resume_graph_allocation/resume_graph_usage_ledger.json"
        ),
        "section_final_evidence_contracts": (
            "run/modular_r4/resume_graph_allocation/section_final_graph_evidence_contracts.json"
        ),
        "section_plans": (
            "run/modular_r4/resume_graph_allocation/c03_section_graph_plans.json"
        ),
    }
    assert "resume_graph_w6_release_evidence" not in authority
    assert Path(bindings["APPS_RG_SECTION_GRAPH_SOURCE_PLANS"]).name == (
        "c03_section_graph_plans.json"
    )


def test_patch_run_rejects_partial_whole_resume_graph_authority(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    _write_json(
        run_dir
        / "modular_r4"
        / "resume_graph_allocation"
        / "resume_graph_usage_ledger.json",
        {"allocation_plan_digest": "partial"},
    )

    with pytest.raises(PatchRunInputError, match="bundle is incomplete"):
        pr._whole_resume_graph_env_for_patch(run_dir)


def test_default_dispatch_threads_derived_jd_brief_into_canonical_primitives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live defect (attempt4 patch_run_1.log): plan derivation printed correct AIG
    targeting but the per-lane dispatch fell to DEFAULT_SSOT / REQUIRED_PROOF_ABSENT.
    The DEFAULT dispatch path (no dispatch_fn) MUST pass the derived JD ref / brief /
    level / mode into run_canonical_apps_rg_from_cli_primitives for every lane."""
    repo, run_dir = _seed_integrated_run(tmp_path)
    real_find_repo_root = pr.find_repo_root
    monkeypatch.setattr(
        pr,
        "find_repo_root",
        lambda start=None: repo if start is None else real_find_repo_root(start),
    )
    import apps_rg.runtime.validators.companion_bullet_finalization as cbf

    monkeypatch.setattr(
        cbf, "companion_accepted_in_modular_sections_root", lambda *a, **k: True
    )
    preflight_calls: list[tuple[str, Any]] = []
    _patch_embedding_preflight(monkeypatch, preflight_calls)

    captured: dict[str, dict[str, Any]] = {}

    def _capture_primitives(**kwargs: Any) -> dict[str, Any]:
        lane = str(kwargs.get("section") or "")
        captured[lane] = dict(kwargs)
        rd = _seed_lane_run(repo, run_dir, lane, f"{lane}_20260611_090000")
        return {
            "exit_status": "success",
            "x3_disposition": "X3_ALLOW",
            "artifact_dir": str(rd),
        }

    import apps_rg.runtime.orchestration.canonical_dispatch as cd

    monkeypatch.setattr(
        cd, "run_canonical_apps_rg_from_cli_primitives", _capture_primitives
    )

    plan = build_patch_plan(run_dir)
    result = execute_patch_run(
        plan,
        aggregate_fn=lambda plan_arg, **kw: {
            "decisive_status": "PASS",
            "failure_reason": "",
            "full_success_eligibility": {"eligible": True, "reasons": []},
        },
    )
    assert result["exit_code"] == 0
    assert set(captured) == {"ibm_bullets", "ibm_narrative", "executive_summary", "headline"}

    jd_abs = str(resolve_repository_path(repo, "apps_rg/config/targeting/aig_jd.txt").resolve())
    brief_abs = str(
        resolve_repository_path(repo, "apps_rg/config/targeting/aig_brief.md").resolve()
    )
    for lane, kwargs in captured.items():
        # Derived targeting — identical to the full-run CLI invocation primitives.
        assert kwargs["target_company"] == "AIG", lane
        assert kwargs["target_role"] == "VP Global Head of Agentic AI Solutions", lane
        assert kwargs["target_level"] == "VP", lane
        assert kwargs["generation_mode"] == "strategic_tailor", lane
        # --jd file path → job_description_ref primitive (jd legacy slot stays empty).
        assert kwargs["jd"] == "", lane
        assert kwargs["job_description_ref"] == jd_abs, lane
        assert kwargs["job_description_text"] == "", lane
        # --manual-brief path → briefing primitive.
        assert kwargs["manual_brief"] == brief_abs, lane
        # Each patch retry has an immutable lane-attempt root. This prevents a
        # materially larger valid evidence receipt from overwriting a prior
        # failed attempt in the flat lane directory.
        assert kwargs["section"] == lane
        attempt_dir = Path(str(kwargs["artifact_dir"]))
        assert attempt_dir.parent.name == "real"
        assert attempt_dir.parent.parent.name == lane
        assert attempt_dir.parent.parent.parent == run_dir / "modular_r4" / "sections"
        assert attempt_dir.name.startswith("p_")
        assert len(attempt_dir.name) == 8
        # The longest mandatory core-chain filename must remain below the
        # legacy Windows path limit used by this runtime boundary.
        assert len(str((attempt_dir / "integrated_runtime_entrypoint_invocation.json").relative_to(repo))) < 260
        assert kwargs["resume_path"] == ""
        assert str(kwargs["lane_provider"]).strip() != ""
        # Keyless: every lane, narratives included, defaults to the IDE (agy) profile.
        assert kwargs["lane_provider"] == "external_claude"
        assert kwargs["lane_provider_resolution_source"] == "DEV_DEFAULT_EXTERNAL_CLAUDE"
        assert kwargs["lane_mock_judges"] is False
        assert kwargs["lane_allow_non_allow_exit_zero"] is False

    # Whole-run embedding env preflight (C0 evidence-room composition prerequisite)
    # MUST run in the patch context before any lane dispatch.
    kinds = [k for k, _ in preflight_calls]
    assert kinds == ["bootstrap", "guards", "receipt"]
    assert preflight_calls[0][1] == plan.repo
    assert preflight_calls[2][1] == plan.run_dir


def test_default_dispatch_threads_inline_jd_text_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the persisted --jd file is gone, the inline job_description_text fallback
    derived from validated_request.app_payload must reach the dispatch primitives."""
    repo, run_dir = _seed_integrated_run(tmp_path)
    resolve_repository_path(repo, "apps_rg/config/targeting/aig_jd.txt").unlink()
    lane_rd = latest_lane_run_dir_any(run_dir / "modular_r4" / "sections", "competencies")
    assert lane_rd is not None
    _write_json(
        lane_rd / "validated_request.json",
        {
            "payload": {
                "app_payload": {
                    "target_company": "AIG",
                    "target_role": "VP Global Head of Agentic AI Solutions",
                    "job_description_text": "Inline JD body from validated_request",
                    "user_constraints": {"briefing_text": "inline brief"},
                }
            }
        },
    )
    real_find_repo_root = pr.find_repo_root
    monkeypatch.setattr(
        pr,
        "find_repo_root",
        lambda start=None: repo if start is None else real_find_repo_root(start),
    )
    import apps_rg.runtime.validators.companion_bullet_finalization as cbf

    monkeypatch.setattr(
        cbf, "companion_accepted_in_modular_sections_root", lambda *a, **k: True
    )
    _patch_embedding_preflight(monkeypatch, [])

    captured: dict[str, dict[str, Any]] = {}

    def _capture_primitives(**kwargs: Any) -> dict[str, Any]:
        lane = str(kwargs.get("section") or "")
        captured[lane] = dict(kwargs)
        rd = _seed_lane_run(repo, run_dir, lane, f"{lane}_20260611_090000")
        return {
            "exit_status": "success",
            "x3_disposition": "X3_ALLOW",
            "artifact_dir": str(rd),
        }

    import apps_rg.runtime.orchestration.canonical_dispatch as cd

    monkeypatch.setattr(
        cd, "run_canonical_apps_rg_from_cli_primitives", _capture_primitives
    )

    plan = build_patch_plan(run_dir)
    execute_patch_run(
        plan,
        aggregate_fn=lambda plan_arg, **kw: {
            "decisive_status": "PASS",
            "failure_reason": "",
            "full_success_eligibility": {"eligible": True, "reasons": []},
        },
    )
    assert captured, "no lanes dispatched"
    for lane, kwargs in captured.items():
        assert kwargs["job_description_ref"] == "", lane
        assert kwargs["job_description_text"] == "Inline JD body from validated_request", lane


# --------------------------------------------------------------- aggregation (partial)


def test_aggregate_refreshes_evidence_status_and_fails_on_missing_lane(
    tmp_path: Path,
) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    # No dispatch — headline/executive_summary/ibm_bullets are still X3_BLOCK and
    # ibm_narrative has no run dir; aggregation must mark FAIL and refresh evidence.
    plan = build_patch_plan(run_dir)
    agg = pr.aggregate_patched_run(
        plan,
        lane_dispatch_results={},
        lane_provider="",
        run_token="patch_test",
    )
    assert agg["decisive_status"] == "FAIL"
    assert agg["failure_reason"].startswith(
        ("phase1_incomplete_lane_artifacts", "fatal_lane_recipe_policy")
    )
    status = json.loads(
        (run_dir / "integrated_lane_evidence_status.json").read_text(encoding="utf-8")
    )
    assert status["integrated_run_id"] == run_dir.name
    missing = {row["lane_id"] for row in status["missing_lanes"]}
    assert "ibm_narrative" in missing
    calls_doc = json.loads(
        (run_dir / "modular_r4" / "section_provider_calls.json").read_text(encoding="utf-8")
    )
    assert calls_doc["patch_run"] is True
    assert calls_doc["decisive_status"] == "FAIL"
    assert calls_doc["lane_provider_global_override"] == ""
    assert calls_doc["lane_provider_by_lane"]["competencies"] == "external_claude"
    assert calls_doc["lane_provider_by_lane"]["ibm_bullets"] == "external_claude"
    assert calls_doc["lane_provider_by_lane"]["ibm_narrative"] == "external_claude"
    assert agg["lane_provider_by_lane"]["competencies"] == "external_claude"


def _seed_flat_lanes_run(tmp_path: Path, *, blocked_lane: str = "slalom_narrative") -> tuple[Path, Path, Path]:
    """An integrated full run in the flat ``lanes/<lane>`` layout (runs 53623f556818, 89fb00004417):
    the lane dir is the run dir and both pointers name it; there is no ``real/<run_id>`` tree."""
    repo = _seed_repo(tmp_path)
    run_dir = repo / "artifacts" / "apps_rg" / "runtime_proofs" / "full_resume_fixture"
    lanes = run_dir / "lanes"
    _write_json(lanes / "sections_root_manifest.json", {"sections_root": "lanes"})
    (run_dir / "modular_r4" / "sections").mkdir(parents=True, exist_ok=True)
    lane_dir = lanes / blocked_lane
    _write_json(
        lane_dir / "l2_output.json",
        {"section_id": blocked_lane, "runtime_generation_status": "REAL_LLM", "product_quality_status": "PASS"},
    )
    _write_json(
        lane_dir / "x3_disposition.json",
        {"x3_code": "X3_BLOCK", "pass": False, "decisive_reason": "X1D decisive judge failure"},
    )
    _write_json(lane_dir / "x2_gate_outputs.json", {"x2_passed": 1, "x2_failed": 0, "total_x2_gates": 1, "failed_gates": []})
    _write_json(
        lane_dir / "run_manifest.json",
        {
            "run_id": f"{blocked_lane}_c24d426f367c",
            "section_id": blocked_lane,
            "provider_requested": "external_claude",
            "provider_attempted": True,
            "runtime_generation_status": "REAL_LLM",
        },
    )
    _write_json(lane_dir / "provider_request.json", {"provider_requested": "external_claude", "provider_attempted": True})
    ptr = {"run_id": f"{blocked_lane}_c24d426f367c", "run_dir": lane_dir.relative_to(repo).as_posix()}
    _write_json(lane_dir / "latest_real_run.json", ptr)
    _write_json(lane_dir / "latest_successful_real_run.json", ptr)
    return repo, run_dir, lane_dir


def test_a_judge_blocked_lane_of_a_flat_lanes_run_is_executed_not_not_run(tmp_path: Path) -> None:
    """Runs 53623f556818 and 89fb00004417 recorded the judge-blocked Slalom lanes as NOT_RUN."""
    repo, run_dir, lane_dir = _seed_flat_lanes_run(tmp_path)
    assert pr._resolve_sections_root(run_dir) == (run_dir / "lanes").resolve()
    st = pr.classify_lane_state(repo, run_dir, "slalom_narrative")
    assert st["authorized"] is False
    assert st["state"] == "EXECUTED_X3_BLOCK"
    assert st["reason"] == "x3_not_allow:X3_BLOCK; X1D decisive judge failure"
    assert Path(st["run_dir"]) == lane_dir.resolve()
    assert st["run_id"] == "slalom_narrative_c24d426f367c"
    # Recording the real state does not change the lanes a patch round redoes.
    assert "slalom_narrative" in select_patch_lanes(classify_all_lane_states(repo, run_dir))


def test_a_flat_lane_without_pointers_and_a_later_patch_attempt_are_both_found(tmp_path: Path) -> None:
    repo, run_dir, lane_dir = _seed_flat_lanes_run(tmp_path)
    for name in ("latest_real_run.json", "latest_successful_real_run.json"):
        (lane_dir / name).unlink()
    st = pr.classify_lane_state(repo, run_dir, "slalom_narrative")
    assert (st["state"], Path(st["run_dir"])) == ("EXECUTED_X3_BLOCK", lane_dir.resolve())
    assert st["reason"] == "x3_not_authorized:X3_BLOCK; X1D decisive judge failure"
    # A patch round writes its attempt under modular_r4/sections/<lane>/real/<attempt>.
    attempt = _seed_lane_run(repo, run_dir, "slalom_narrative", "p_38c42b", x3_code="X3_BLOCK", successful_pointer=False)
    st = pr.classify_lane_state(repo, run_dir, "slalom_narrative")
    assert (st["state"], Path(st["run_dir"]).resolve(), st["run_id"]) == ("EXECUTED_X3_BLOCK", attempt.resolve(), "p_38c42b")


def test_a_flat_lane_that_never_ran_keeps_its_pre_run_blocker_or_not_run(tmp_path: Path) -> None:
    repo, run_dir, _lane_dir = _seed_flat_lanes_run(tmp_path)
    _write_json(
        run_dir / "lanes" / "ibm_narrative" / "integrated_lane_pre_run_failure.json",
        {"lane_id": "ibm_narrative", "status": "PRE_RUN_BLOCKED", "blocker": "UPSTREAM_BULLETS_NOT_FINALIZED"},
    )
    st = pr.classify_lane_state(repo, run_dir, "ibm_narrative")
    assert (st["state"], st["reason"]) == ("PRE_RUN_BLOCKED:UPSTREAM_BULLETS_NOT_FINALIZED", "UPSTREAM_BULLETS_NOT_FINALIZED")
    st = pr.classify_lane_state(repo, run_dir, "headline")
    assert (st["state"], st["reason"], st["run_dir"]) == ("NOT_RUN", "no_lane_run_dir", None)


@pytest.mark.parametrize(
    "x3_code",
    ["X3_REVIEW_JUDGE_SOFT_FAIL", "X3_REVIEW_JUDGE_PROVIDER_BLOCKED"],
)
def test_classify_lane_state_rejects_soft_fail_and_selects_for_patch(
    tmp_path: Path,
    x3_code: str,
) -> None:
    repo, run_dir = _seed_integrated_run(tmp_path)
    _seed_lane_run(
        repo,
        run_dir,
        "headline",
        f"headline_soft_fail_{x3_code}",
        x3_code=x3_code,
        successful_pointer=True,
    )
    states = classify_all_lane_states(repo, run_dir)
    st = states["headline"]
    assert st["authorized"] is False
    assert st["state"] == f"EXECUTED_{x3_code}"
    assert st["reason"] == f"x3_not_allow:{x3_code}"
    targets = select_patch_lanes(states)
    assert "headline" in targets


def test_patch_wave_dispatch_isolates_failures_to_dag_dependents(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, run_dir = _seed_integrated_run(
        tmp_path,
        green=tuple(
            l
            for l in GENERATED_LANES
            if l
            not in (
                "ibm_bullets",
                "ibm_narrative",
                "unify_bullets",
                "unify_narrative",
                "executive_summary",
                "headline",
            )
        ),
        blocked=("ibm_bullets", "unify_bullets", "executive_summary", "headline"),
        pre_run_blocked={
            "ibm_narrative": "UPSTREAM_BULLETS_NOT_FINALIZED",
            "unify_narrative": "UPSTREAM_BULLETS_NOT_FINALIZED",
        },
    )
    real_find_repo_root = pr.find_repo_root
    monkeypatch.setattr(
        pr,
        "find_repo_root",
        lambda start=None: repo if start is None else real_find_repo_root(start),
    )
    import apps_rg.runtime.validators.companion_bullet_finalization as cbf

    monkeypatch.setattr(
        cbf,
        "companion_accepted_in_modular_sections_root",
        lambda _repo, _sr, *, upstream_section_id, **kw: upstream_section_id != "ibm_bullets",
    )
    _patch_embedding_preflight(monkeypatch, [])

    dispatched: list[str] = []

    def _dispatch(*, plan: Any, lane: str, lane_provider: str) -> dict[str, Any]:
        dispatched.append(lane)
        if lane == "ibm_bullets":
            return {"exit_status": "error", "fault": "provider_timeout"}
        rd = _seed_lane_run(repo, run_dir, lane, f"{lane}_20260611_090000")
        return {"exit_status": "success", "x3_disposition": "X3_ALLOW", "artifact_dir": str(rd)}

    plan = build_patch_plan(run_dir)
    result = execute_patch_run(
        plan,
        dispatch_fn=_dispatch,
        aggregate_fn=lambda plan_arg, **kw: {
            "decisive_status": "FAIL",
            "failure_reason": "partial",
            "full_success_eligibility": {"eligible": False, "reasons": ["ibm_bullets"]},
        },
    )
    assert "ibm_bullets" in dispatched
    assert "ibm_narrative" not in dispatched
    for independent in ("unify_bullets", "unify_narrative", "executive_summary", "headline"):
        assert independent in dispatched
    pre_fail = json.loads(
        (
            run_dir
            / "modular_r4"
            / "sections"
            / "ibm_narrative"
            / "integrated_lane_pre_run_failure.json"
        ).read_text(encoding="utf-8")
    )
    assert pre_fail["blocker"] == "PHASE1_PRIOR_LANE_FAILED"
    assert "ibm_bullets" in pre_fail["dispatch_result"]["blocked_by"]
    assert result["exit_code"] == 1


def test_patch_wave_dispatch_propagates_transitive_dependency_skips(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps_rg.runtime.orchestration import patch_run_wave_dispatch as pwd
    import apps_rg.runtime.section_execution_plan as sep
    import apps_rg.runtime.validators.companion_bullet_finalization as cbf

    repo, run_dir = _seed_integrated_run(tmp_path)
    monkeypatch.setattr(
        cbf,
        "companion_accepted_in_modular_sections_root",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(
        sep,
        "execution_waves_for_lanes",
        lambda lanes: [("ibm_bullets", "headline"), ("ibm_narrative",), ("executive_summary",)],
    )
    deps_map = {
        "ibm_bullets": (),
        "headline": (),
        "ibm_narrative": ("ibm_bullets",),
        "executive_summary": ("ibm_narrative",),
    }
    monkeypatch.setattr(sep, "dependencies_for_section", lambda sid: deps_map.get(sid, ()))

    class _Plan:
        pass

    plan = _Plan()
    plan.repo = repo
    plan.run_dir = run_dir
    plan.target_lanes = ["ibm_bullets", "headline", "ibm_narrative", "executive_summary"]

    dispatched: list[str] = []

    def _dispatch(*, plan: Any, lane: str, lane_provider: str) -> dict[str, Any]:
        dispatched.append(lane)
        if lane == "ibm_bullets":
            return {"exit_status": "error", "fault": "provider_timeout"}
        return {"exit_status": "success", "x3_disposition": "X3_ALLOW"}

    results = pwd.dispatch_patch_lanes_wave_parallel(
        plan,
        lane_provider="external_claude",
        dispatch=_dispatch,
        sections_root=run_dir / "modular_r4" / "sections",
        lane_timeout=30.0,
        run_timeout=120.0,
        clock_start=0.0 if False else __import__("time").monotonic(),
    )
    assert set(dispatched) == {"ibm_bullets", "headline"}
    assert results["ibm_narrative"]["blocked_by"] == ["ibm_bullets"]
    assert results["executive_summary"]["blocked_by"] == ["ibm_narrative"]


def test_run_lane_in_context_accepts_and_enforces_cancel_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from apps_rg.runtime.orchestration.section_lane_executor import (
        LaneExecutionContext,
        run_lane_in_context,
    )
    from apps_rg.runtime.providers.wallclock_http_guard import current_cancel_event

    monkeypatch.setenv("APPS_RG_MODULAR_R4_SECTIONS_ROOT", str(tmp_path / "sections"))

    ctx = LaneExecutionContext(
        sections_root=str(tmp_path / "sections"),
        target_company="Anthropic",
        target_role="Manager",
        job_description_ref="",
        job_description_text="AI systems",
        manual_brief="",
        lane_provider="external_claude",
        lane_x1d_judges="gemini_pro",
        lane_mock_judges=True,
    )
    cancelled = threading.Event()
    cancelled.set()
    called: list[str] = []

    oc_cancelled = run_lane_in_context(
        ctx,
        "headline",
        dispatch_fn=lambda **kw: called.append("ran") or {"exit_status": "success"},
        cancel_event=cancelled,
    )
    assert called == []
    assert oc_cancelled.exec_status == "error:LANE_CANCELLED"
    assert oc_cancelled.dispatch_result["fault"] == "cancelled"

    active_ev = threading.Event()
    tls_seen: list[Any] = []
    oc_ok = run_lane_in_context(
        ctx,
        "headline",
        dispatch_fn=lambda **kw: tls_seen.append(current_cancel_event()) or {"exit_status": "success"},
        cancel_event=active_ev,
    )
    assert oc_ok.exec_status == "ok"
    assert tls_seen == [active_ev]


def test_recovery_directives_plumbing_prompt_effort_and_replay_bypass(tmp_path: Path) -> None:
    from apps_rg.runtime.providers.section_provider_call import _exact_response_reuse_requested
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import (
        build_v2_prompt_messages,
    )
    from apps_rg.runtime.sections.role_episode.lane_config import RoleEpisodeLaneConfig
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
    from apps_rg.runtime.sections.section_generation import build_section_request
    from apps_rg.runtime.sections.headline_pa import compile_headline_prompt

    # 1. Section request suppresses exact_response_reuse when force_new_seed=True and preserves effort
    _, req_payload = build_section_request(
        messages=[{"role": "user", "content": "hi"}],
        prompt_hash="abc",
        input_payload_hash="def",
        model="claude-opus-4-7",
        provider_requested="external_claude",
        idempotent_replay_safe=True,
        reasoning_effort="medium",
        force_new_seed=True,
    )
    assert req_payload["reasoning_effort"] == "medium"
    assert req_payload["force_new_seed"] is True
    assert "exact_response_reuse" not in req_payload
    assert _exact_response_reuse_requested({"exact_response_reuse": "IDEMPOTENT", "force_new_seed": True}) is False

    # 2. executive_summary_v2 injects <RECOVERY_DIAGNOSTIC_FOCUS>
    msgs = build_v2_prompt_messages(
        target_company="Truist",
        target_title="Head of FDE",
        jd_text="Lead FDE.",
        briefing_text="105 engineers.",
        allowed_fact_ids_ordered=["bul_unify_001"],
        compact_verified_facts=[{"fact_id": "bul_unify_001", "claim_text": "Built AI platform."}],
        diagnostic_focus="Ensure human executive actor in sentence 2.",
    )
    assert "<RECOVERY_DIAGNOSTIC_FOCUS>\nEnsure human executive actor in sentence 2.\n</RECOVERY_DIAGNOSTIC_FOCUS>" in msgs[1]["content"]

    # 3. role_episode prompt_compiler injects <RECOVERY_DIAGNOSTIC_FOCUS>
    cfg = RoleEpisodeLaneConfig(
        section_id="slalom_bullets",
        role_key="slalom",
        employer_label="Slalom",
        header_key="slalom_header",
        bullet_prefix="bul_slalom_",
        output_filename="slalom_bullets_output.txt",
        output_kind="bullets",
    )
    rp_text = _compiled_prompt(
        cfg,
        {
            "selected_fact_plan": {"facts": [{"fact_id": "bul_slalom_001", "claim_text": "Delivered AI platform."}]},
            "recovery_diagnostic_focus": "Strengthen business outcome.",
        },
    )
    assert "<RECOVERY_DIAGNOSTIC_FOCUS>\nStrengthen business outcome.\n</RECOVERY_DIAGNOSTIC_FOCUS>" in rp_text

    # 4. PA-compiled lane (compile_section_prompt) injects <RECOVERY_DIAGNOSTIC_FOCUS>
    from apps_rg.prompt_assembly.contracts import EvidenceSource, PromptAssemblyInput
    from apps_rg.runtime.bindings.section_prompt_adapter import compile_section_prompt

    assembly = PromptAssemblyInput(
        template_id="strategic_tailor_v1",
        request_id="hl_test_1",
        run_id="hl_test_1",
        trace_root="headline:hl_test_1",
        s0_system_preamble="NO FABRICATION — System",
        d0_fences="D0 fence",
        i0_instructions="Instructions",
        e0_examples="E0 example",
        y0_style_preferences="Y0 style",
        c0_candidate_facts=EvidenceSource(
            source_type="candidate_facts",
            content="- bul_unify_001: Built AI platform.",
            confidence=1.0,
            source_tag="candidate_facts",
        ),
        c0_jd_requirements=EvidenceSource(
            source_type="jd_requirements",
            content="Lead FDE.",
            confidence=0.0,
            source_tag="jd_requirements",
        ),
        u0_user_task="Write headline.",
        r0_response_schema="{}",
        render_context={"section_id": "headline"},
    )
    compiled_hl = compile_section_prompt(
        assembly,
        section_id="headline",
        diagnostic_focus="Keep headline <= 12 words.",
    )
    user_contents = "\n".join(m.get("content", "") for m in compiled_hl.artifact.messages)
    assert "<RECOVERY_DIAGNOSTIC_FOCUS>\nKeep headline <= 12 words.\n</RECOVERY_DIAGNOSTIC_FOCUS>" in user_contents

    # 5. call_section_model_provider attaches recovery_seed metadata when force_new_seed=True without altering HTTP body
    from apps_rg.runtime.providers.provider_contract import ProviderResult
    from apps_rg.runtime.providers.section_provider_call import call_section_model_provider

    class _FakeGateway:
        def generate(self, profile: Any, compiled: Any, **kw: Any) -> ProviderResult:
            self.last_effort = getattr(compiled, "reasoning_effort", "")
            return ProviderResult(
                provider_requested="external_claude",
                provider_attempted=True,
                provider_available=True,
                exact_provider_error=None,
                runtime_generation_status="REAL_LLM",
                model="claude-opus-4-7",
                raw_model_output="{}",
                provider_response={"ok": True},
            )

    gw = _FakeGateway()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "apps_rg.runtime.providers.section_provider_call.build_section_provider_gateway",
            lambda **kw: gw,
        )
        res = call_section_model_provider(
            "external_claude",
            {
                "messages": [{"role": "user", "content": "hello"}],
                "reasoning_effort": "medium",
                "force_new_seed": True,
                "exact_response_reuse": "IDEMPOTENT",
            },
            section_id="headline",
        )
    assert gw.last_effort == "medium"
    assert isinstance(res.provider_response.get("recovery_seed"), str)
    assert len(res.provider_response["recovery_seed"]) == 12


def test_execute_patch_run_records_round_index_and_enforces_round_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.runtime.orchestration.patch_run import PatchRunRoundBudgetExceeded

    repo, run_dir = _seed_integrated_run(tmp_path)
    real_find_repo_root = pr.find_repo_root
    monkeypatch.setattr(
        pr,
        "find_repo_root",
        lambda start=None: repo if start is None else real_find_repo_root(start),
    )
    import apps_rg.runtime.validators.companion_bullet_finalization as cbf

    monkeypatch.setattr(cbf, "companion_accepted_in_modular_sections_root", lambda *a, **k: True)
    _patch_embedding_preflight(monkeypatch, [])

    def _stub_aggregate(plan_arg: Any, **kwargs: Any) -> dict[str, Any]:
        return {"decisive_status": "FAIL", "failure_reason": "stub", "full_success_eligibility": {}}

    calls: list[str] = []
    execute_patch_run(
        build_patch_plan(run_dir),
        dispatch_fn=_stub_dispatch_factory(repo, run_dir, calls),
        aggregate_fn=_stub_aggregate,
    )
    receipt_path = run_dir / PATCH_RUN_RECEIPT_ARTIFACT
    assert json.loads(receipt_path.read_text(encoding="utf-8"))["patch_round_index"] == 1

    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["patch_round_index"] = 3
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    calls.clear()
    with pytest.raises(PatchRunRoundBudgetExceeded, match="round 4"):
        execute_patch_run(
            build_patch_plan(run_dir, force_lanes_csv="headline"),
            dispatch_fn=_stub_dispatch_factory(repo, run_dir, calls),
            aggregate_fn=_stub_aggregate,
        )
    assert calls == []  # refused before any lane dispatch
    assert PatchRunRoundBudgetExceeded.exit_code == 2


# --------------------------------------------------------------- cold start: no frozen allocation

_SOURCE_RUN_ALLOCATION_FAULT = (
    "ResumeGraphAllocationError:embeddings are required but graph sqlite not found at "
    "/checkout/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
)


def _record_source_run_l2_fault(run_dir: Path, fault: str) -> None:
    """The terminal packet the spine writes when the main pass's L2 raised (envelope + payload)."""
    _write_json(
        run_dir / "terminal_ret_packet.json",
        {
            "producer_component": "apps_rg.runtime.orchestration.app_single_action_spine",
            "artifact_hash": "sha256:fixture",
            "payload": {"run_id": "attempt_fixture", "status": "FAIL", "fault": fault},
        },
    )


def _bind_patch_repo(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    real_find_repo_root = pr.find_repo_root
    monkeypatch.setattr(
        pr,
        "find_repo_root",
        lambda start=None: repo if start is None else real_find_repo_root(start),
    )
    import apps_rg.runtime.validators.companion_bullet_finalization as cbf

    monkeypatch.setattr(cbf, "companion_accepted_in_modular_sections_root", lambda *a, **k: True)


def test_patch_round_without_frozen_allocation_stops_with_original_l2_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The main pass died before the allocation: the round refuses before writing or dispatching."""
    from apps_rg.runtime.orchestration import lane_runtime_prewarm

    repo, run_dir = _seed_integrated_run(tmp_path, frozen_allocation=False)
    _record_source_run_l2_fault(run_dir, _SOURCE_RUN_ALLOCATION_FAULT)
    _bind_patch_repo(monkeypatch, repo)
    preflight_calls: list[tuple[str, Any]] = []
    _patch_embedding_preflight(monkeypatch, preflight_calls)
    prewarm_calls: list[Any] = []
    monkeypatch.setattr(
        lane_runtime_prewarm,
        "prewarm_lane_runtime",
        lambda *a, **k: prewarm_calls.append(a) or {},
    )

    calls: list[str] = []
    with pytest.raises(pr.PatchRunAllocationUnavailableError) as excinfo:
        execute_patch_run(
            build_patch_plan(run_dir),
            dispatch_fn=_stub_dispatch_factory(repo, run_dir, calls),
            aggregate_fn=lambda plan_arg, **kw: {"decisive_status": "PASS"},
        )

    message = str(excinfo.value)
    assert f"Original L2 fault: {_SOURCE_RUN_ALLOCATION_FAULT}" in message
    assert excinfo.value.exit_code == 2
    assert calls == []
    assert prewarm_calls == []
    assert preflight_calls == []
    assert not (run_dir / pr.PATCH_RUN_PREFLIGHT_ARTIFACT).exists()
    assert not (run_dir / PATCH_RUN_RECEIPT_ARTIFACT).exists()
    assert pr.whole_resume_allocation_unavailable_reason(run_dir) == message


@pytest.mark.parametrize(
    ("harness", "shortcuts"),
    ((None, None), ("1", None), (None, "1")),
    ids=("product", "test_harness", "product_shortcuts"),
)
def test_missing_allocation_is_refused_in_every_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str | None, shortcuts: str | None
) -> None:
    """No bundle and no recorded fault: refused on the product path, in the harness and with shortcuts.

    A lane without the frozen allocation has no section-only fallback: it would ask the writer
    for one bullet per selected skill (24 InsurTech, 29 Slalom against a 2- or 4-slot pool,
    live patch runs 34 and 37).
    """
    _repo, run_dir = _seed_integrated_run(tmp_path, frozen_allocation=False)
    for name, value in (("APPS_RG_TEST_HARNESS", harness), ("APPS_RG_ALLOW_PRODUCT_SHORTCUTS", shortcuts)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    reason = pr.whole_resume_allocation_unavailable_reason(run_dir)
    assert "no allocation bundle under" in reason
    assert "start a new run" in reason
    with pytest.raises(pr.PatchRunAllocationUnavailableError):
        pr._whole_resume_graph_env_for_patch(run_dir)


def test_patch_run_binds_the_frozen_real_allocation(tmp_path: Path) -> None:
    _repo, run_dir = _seed_integrated_run(tmp_path)
    assert pr.whole_resume_allocation_unavailable_reason(run_dir) == ""
    bindings = pr._whole_resume_graph_env_for_patch(run_dir)
    allocation_dir = run_dir / "modular_r4" / "resume_graph_allocation"
    assert bindings["APPS_RG_RESUME_GRAPH_ALLOCATION_PLAN"] == str(
        allocation_dir / "resume_graph_allocation_plan.json"
    )
    assert bindings["APPS_RG_SECTION_GRAPH_SOURCE_PLANS"] == str(
        allocation_dir / "c03_section_graph_plans.json"
    )


def test_patch_round_refuses_a_frozen_plan_failing_the_pre_drafting_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A frozen plan that breaks a plan-side gate stops the round before any lane drafts on it."""
    from apps_rg.runtime.orchestration import lane_runtime_prewarm

    repo, run_dir = _seed_integrated_run(tmp_path)
    contracts_path = (
        run_dir / "modular_r4" / "resume_graph_allocation" / "section_final_graph_evidence_contracts.json"
    )
    contracts = json.loads(contracts_path.read_text(encoding="utf-8"))
    contracts["headline"]["pass"] = False
    _write_json(contracts_path, contracts)
    _bind_patch_repo(monkeypatch, repo)
    preflight_calls: list[tuple[str, Any]] = []
    _patch_embedding_preflight(monkeypatch, preflight_calls)
    prewarm_calls: list[Any] = []
    monkeypatch.setattr(
        lane_runtime_prewarm,
        "prewarm_lane_runtime",
        lambda *a, **k: prewarm_calls.append(a) or {},
    )

    calls: list[str] = []
    with pytest.raises(pr.PatchRunPreDraftingPlanCheckError) as excinfo:
        execute_patch_run(
            build_patch_plan(run_dir),
            dispatch_fn=_stub_dispatch_factory(repo, run_dir, calls),
            aggregate_fn=lambda plan_arg, **kw: {"decisive_status": "PASS"},
        )

    message = str(excinfo.value)
    assert "pre-drafting plan check" in message
    assert "section_final_evidence_contract_pass" in message
    assert excinfo.value.receipt["verdict"] == "FAIL"
    assert excinfo.value.receipt["provider_call_attempted"] is False
    assert "section_final_evidence_contract_pass" in excinfo.value.receipt["failing_gate_ids"]
    assert calls == []
    assert prewarm_calls == []
    assert preflight_calls == []
    assert not (run_dir / PATCH_RUN_RECEIPT_ARTIFACT).exists()
    assert pr.whole_resume_allocation_unavailable_reason(run_dir) == message


def test_patch_round_prewarms_lane_runtime_before_any_lane_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.runtime.orchestration import lane_runtime_prewarm

    repo, run_dir = _seed_integrated_run(tmp_path)
    _bind_patch_repo(monkeypatch, repo)
    _patch_embedding_preflight(monkeypatch, [])
    events: list[str] = []
    monkeypatch.setattr(
        lane_runtime_prewarm,
        "prewarm_lane_runtime",
        lambda repo_root=None, **_k: events.append(f"prewarm:{Path(repo_root).name}") or {},
    )
    stub = _stub_dispatch_factory(repo, run_dir, events)

    execute_patch_run(
        build_patch_plan(run_dir),
        dispatch_fn=stub,
        aggregate_fn=lambda plan_arg, **kw: {"decisive_status": "PASS", "failure_reason": ""},
    )

    assert events[0] == f"prewarm:{repo.name}"
    assert events.count(f"prewarm:{repo.name}") == 1
    assert set(events[1:]) == {"ibm_bullets", "ibm_narrative", "executive_summary", "headline"}
