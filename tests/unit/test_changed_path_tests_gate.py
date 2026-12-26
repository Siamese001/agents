"""Readiness stage 15 fires a group on its own paths or a direct import only, and never runs a child unruled.

Also holds the tests for what stage 14 gained in the same change: the label-queue and exit files, the
``data/qrels/`` trigger and children that die with their whole process group at the time limit.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools import changed_path_tests_gate as gate
from tools import resume_regression_tests_gate as stage14
from tools import verify_main_readiness as readiness
from tools.change_lane_classifier import classify_paths

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY = REPO_ROOT / "config" / "governance" / "risk_lanes_policy.json"


def _write(root: Path, rel: str, body: str) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return rel


def _names(paths: list[str], root: Path = REPO_ROOT) -> list[str]:
    return [group.name for group in gate.fired_groups(paths, root)]


def _unruled(argv: list[str], *, profile: str, timeout: float, cwd: Path, env: dict[str, str] | None = None, write_root: Path | None = None) -> subprocess.CompletedProcess[str]:
    """A stand-in with the rule's interface and no rule: for tests that are not about the network."""
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, shell=False, timeout=timeout)


def _scratch_group(root: Path, *, tests: dict[str, str], auditor_body: str = "print('audit ok')\n", floor: int = 1) -> gate.Group:
    _write(root, "tools/scratch_auditor.py", auditor_body)
    for name, body in tests.items():
        _write(root, f"tests/scratch/{name}", body)
    return gate.Group(
        name="scratch",
        own_prefixes=("scratch_pkg/",),
        auditor="tools/scratch_auditor.py",
        auditor_args=("--repo-root", "{repo_root}"),
        test_dir="tests/scratch",
        min_test_files=floor,
    )


GREEN = "def test_ok():\n    assert True\n"
RED = "def test_bad():\n    assert 'planted' == 'defect'\n"


# ------------------------------------------------------------------------------------------------------------ trigger


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("agents/zz_new_module.py", ["runtime"]),
        ("infrastructure/sdks_mcps/zz_new_client.py", ["runtime"]),
        ("tests/integration/test_zz_new.py", ["runtime"]),
        ("apps_research/zz_new_module.py", ["research"]),
        ("tests/unit/apps_research/test_zz_new.py", ["research"]),
        ("automations/prompts/zz_new_prompt.md", ["runtime", "cost"]),  # both auditors walk the prompt folder
        (".agents/skills/zz_new_skill/SKILL.md", ["runtime"]),
        ("apps_model_telemetry/zz_new_module.py", ["cost"]),
        ("tools/cost_token_budget_auditor.py", ["cost"]),
        ("resume_graph_engine/src/apps_rg/config/zz_new.yaml", ["cost"]),
        ("outreach_engine/src/apps_lic/zz_new_module.py", ["outreach"]),
    ],
)
def test_a_diff_touching_only_one_groups_prefix_fires_that_group_and_no_other(path: str, expected: list[str]) -> None:
    assert _names([path]) == expected


def test_a_diff_touching_no_group_fires_none() -> None:
    unrelated = [
        "docs/guide.md",
        "resume_graph_engine/src/apps_rg/runtime/zz_new_module.py",
        "resume_graph_engine/tests/unit/apps_rg/test_zz_new.py",
        "tests/unit/test_zz_unrelated.py",
        "plans/some-plan-abc123.md",
    ]
    assert _names(unrelated) == []
    assert not gate.applies(unrelated, REPO_ROOT)
    assert _names([]) == []


def test_a_direct_import_fires_the_group_and_a_module_two_imports_away_does_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    group = _scratch_group(
        tmp_path,
        tests={"test_uses_direct.py": "from lib.direct import value\n\ndef test_ok():\n    assert value == 1\n"},
        auditor_body="import helpers.audit_lib\nprint('ok')\n",
    )
    _write(tmp_path, "lib/__init__.py", "")
    _write(tmp_path, "lib/direct.py", "from lib.far import value\n")
    _write(tmp_path, "lib/far.py", "value = 1\n")
    _write(tmp_path, "lib/unused.py", "other = 2\n")
    _write(tmp_path, "helpers/__init__.py", "")
    _write(tmp_path, "helpers/audit_lib.py", "x = 1\n")
    monkeypatch.setattr(gate, "GROUPS", (group,))

    assert _names(["lib/direct.py"], tmp_path) == ["scratch"]  # imported by a test file
    assert _names(["lib/__init__.py"], tmp_path) == ["scratch"]  # executed by that import
    assert _names(["helpers/audit_lib.py"], tmp_path) == ["scratch"]  # imported by the auditor
    assert _names(["tests/scratch/test_uses_direct.py"], tmp_path) == ["scratch"]  # the group's own file
    assert _names(["tools/scratch_auditor.py"], tmp_path) == ["scratch"]
    assert _names(["scratch_pkg/anything.py"], tmp_path) == ["scratch"]  # own prefix
    assert _names(["lib/far.py"], tmp_path) == []  # two imports away
    assert _names(["lib/unused.py"], tmp_path) == []
    assert _names(["lib/direct.md"], tmp_path) == []


def test_real_groups_fire_on_a_module_their_own_files_import_directly() -> None:
    for group in gate.GROUPS:
        trigger = gate.group_trigger_files(REPO_ROOT, group)
        if group.auditor:
            assert group.auditor in trigger
        outside = sorted(path for path in trigger if not path.startswith(group.own_prefixes) and path != group.auditor)
        assert outside, f"{group.name}: no directly imported module outside its own prefixes"
        assert group.name in _names([outside[0]])
    # The research tests import the brief writer directly; the resume engine's lane code is further out.
    assert "apps_research/__init__.py" in gate.group_trigger_files(REPO_ROOT, gate.GROUPS[1])


def test_a_change_to_the_gate_fires_every_group() -> None:
    assert _names([gate.GATE]) == ["runtime", "research", "cost", "outreach"]


# ------------------------------------------------------------------------------------------- running, fail closed


def test_green_children_pass_and_a_planted_failing_test_fails_the_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    group = _scratch_group(tmp_path, tests={"test_green.py": GREEN})
    monkeypatch.setattr(gate, "GROUPS", (group,))
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0
    assert "PASS: 2/2 checks green in group(s) scratch" in capsys.readouterr().out

    _write(tmp_path, "tests/scratch/test_red.py", RED)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    out = capsys.readouterr()
    assert "FAIL scratch: tests/scratch/test_red.py" in out.err and "planted" in out.err
    assert "FAIL: 2/3 checks green" in out.err
    assert "PASS:" not in out.out


def test_a_failing_auditor_fails_the_stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    group = _scratch_group(tmp_path, tests={"test_green.py": GREEN}, auditor_body="import sys\nprint('gap: budget exceeded')\nsys.exit(1)\n")
    monkeypatch.setattr(gate, "GROUPS", (group,))
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    err = capsys.readouterr().err
    assert "FAIL scratch: tools/scratch_auditor.py" in err and "gap: budget exceeded" in err


def test_nothing_collected_a_missing_auditor_and_deleted_tests_each_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    group = _scratch_group(tmp_path, tests={"test_green.py": GREEN, "test_empty.py": "VALUE = 1\n"}, floor=3)
    monkeypatch.setattr(gate, "GROUPS", (group,))
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    (tmp_path / "tools" / "scratch_auditor.py").unlink()

    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    err = capsys.readouterr().err
    assert "FAIL scratch: tests/scratch/test_empty.py" in err and "exit 5" in err
    assert "the auditor tools/scratch_auditor.py is missing" in err
    assert "holds 2 test file(s), fewer than the floor of 3" in err


def test_a_group_with_nothing_to_run_never_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    bare = gate.Group(name="bare", own_prefixes=("x/",), auditor="tools/gone.py", auditor_args=())
    monkeypatch.setattr(gate, "GROUPS", (bare,))
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "PASS" not in capsys.readouterr().out


def test_a_child_past_its_time_limit_fails_the_stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    group = _scratch_group(tmp_path, tests={"test_green.py": GREEN}, auditor_body="import time\ntime.sleep(60)\n")
    monkeypatch.setattr(gate, "GROUPS", (dataclasses.replace(group, file_timeout_s=2),))

    def expiring(argv: list[str], *, profile: str, timeout: float, cwd: Path, env: dict[str, str] | None = None, write_root: Path | None = None) -> subprocess.CompletedProcess[str]:
        assert timeout <= 2
        try:
            return _unruled(argv, profile=profile, timeout=timeout, cwd=cwd, env=env)
        except subprocess.TimeoutExpired:  # the real rule reports expiry as exit 124
            return subprocess.CompletedProcess(argv, gate.TIMEOUT_RC, "", "timed out")

    monkeypatch.setattr(gate, "run_ruled", expiring)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "FAIL scratch: tools/scratch_auditor.py" in capsys.readouterr().err

    monkeypatch.setattr(gate, "run_ruled", _unruled)  # a rule that raises on expiry is read the same way
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "killed after 2s" in capsys.readouterr().err


def test_no_child_starts_once_the_stage_ceiling_is_reached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    group = _scratch_group(tmp_path, tests={"test_green.py": GREEN})
    monkeypatch.setattr(gate, "run_ruled", lambda *a, **k: pytest.fail("a child started after the ceiling"))
    child = gate.Child(group.name, "tests/scratch/test_green.py", "pytest")
    result = gate.run_child(tmp_path, child, dict(os.environ), deadline=time.monotonic() - 1)
    assert not result.ok and "stage ceiling" in result.detail


def test_an_unrelated_change_runs_nothing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(gate, "changed_paths", lambda root: ["resume_graph_engine/src/apps_rg/runtime/zz.py", "docs/a.md"])
    monkeypatch.setattr(gate, "run_ruled", lambda *a, **k: pytest.fail("a child started"))
    assert gate.main(["--repo-root", str(REPO_ROOT)]) == 0
    assert "NOT_APPLICABLE" in capsys.readouterr().out


def test_only_the_fired_groups_children_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    one = _scratch_group(tmp_path, tests={"test_green.py": GREEN})
    _write(tmp_path, "tools/other_auditor.py", "print('ok')\n")
    two = gate.Group(name="other", own_prefixes=("other_pkg/",), auditor="tools/other_auditor.py", auditor_args=())
    started: list[str] = []

    def recording(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        started.append(" ".join(argv))
        return _unruled(argv, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(gate, "GROUPS", (one, two))
    monkeypatch.setattr(gate, "run_ruled", recording)
    monkeypatch.setattr(gate, "changed_paths", lambda root: ["other_pkg/x.py"])
    assert gate.main(["--repo-root", str(tmp_path)]) == 0
    assert len(started) == 1 and "tools/other_auditor.py" in started[0]


# --------------------------------------------------------------------------------------------------- the network rule


def test_every_child_starts_through_the_rule_with_the_no_network_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    group = _scratch_group(tmp_path, tests={"test_a.py": GREEN, "test_b.py": GREEN})
    seen: list[tuple[str, str]] = []

    def recording(argv: list[str], *, profile: str, timeout: float, cwd: Path, env: dict[str, str] | None = None, write_root: Path | None = None) -> subprocess.CompletedProcess[str]:
        seen.append((profile, argv[-1] if argv[1] != "-m" else argv[3]))
        assert Path(cwd) == tmp_path and env is not None and 0 < timeout <= gate.FILE_TIMEOUT_S
        assert str(tmp_path.resolve()) in env["PYTHONPATH"].split(os.pathsep)  # the reviewed checkout's sources lead
        return _unruled(argv, profile=profile, timeout=timeout, cwd=cwd, env=env)

    monkeypatch.setattr(gate, "GROUPS", (group,))
    monkeypatch.setattr(gate, "run_ruled", recording)
    monkeypatch.setattr(subprocess, "Popen", _popen_only_from(recording_ok=seen))
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0
    assert sorted(seen) == [
        ("no_network", str(tmp_path)),
        ("no_network", "tests/scratch/test_a.py"),
        ("no_network", "tests/scratch/test_b.py"),
    ]


def _popen_only_from(recording_ok: list[tuple[str, str]]):  # type: ignore[no-untyped-def]
    """A ``subprocess.Popen`` that refuses a start the rule stand-in did not announce first."""
    real = subprocess.Popen
    used: list[int] = []

    class Guarded(real):  # type: ignore[type-arg, misc, valid-type]
        def __init__(self, *args: object, **kwargs: object) -> None:
            used.append(1)
            if len(used) > len(recording_ok):
                raise AssertionError("the gate started a process without going through run_ruled")
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    return Guarded


def test_when_the_rule_is_unavailable_the_stage_is_blocked_and_nothing_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = tmp_path / "child_ran.txt"
    group = _scratch_group(
        tmp_path,
        tests={"test_green.py": GREEN},
        auditor_body=f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
    )

    def unavailable(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise gate.ChildRuleUnavailable("sandbox tool not found")

    monkeypatch.setattr(gate, "GROUPS", (group,))
    monkeypatch.setattr(gate, "run_ruled", unavailable)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("a child was started without the rule"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a child was started without the rule"))

    rc = gate.main(["--repo-root", str(tmp_path), "--all"])
    out = capsys.readouterr()
    assert rc == gate.EXIT_BLOCKED and rc != 0
    assert "BLOCKED: 2 of 2 check(s)" in out.err and "sandbox tool not found" in out.err
    assert "PASS" not in out.out and "PASS" not in out.err
    assert not marker.exists()


def _real_rule():  # type: ignore[no-untyped-def]
    """The real operating-system rule, or a skip with the reason when this machine cannot apply it."""
    from tools import bounded_child_rule as rule

    try:
        probe = rule.run_ruled([sys.executable, "-c", "print('ruled')"], profile="no_network", timeout=60, cwd=REPO_ROOT)
    except rule.ChildRuleUnavailable as exc:
        pytest.skip(reason=f"the operating-system rule cannot be applied on this machine: {exc}")
    assert probe.returncode == 0 and "ruled" in probe.stdout
    return rule


SOCKET_TEST = (
    "import socket\n\n"
    "def test_calls_out():\n"
    "    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
    "    server.bind(('127.0.0.1', 0))\n"
    "    server.listen(1)\n"
    "    client = socket.create_connection(server.getsockname(), timeout=5)\n"
    "    client.close()\n"
    "    server.close()\n"
)


@pytest.mark.timeout(170)
def test_a_child_that_opens_a_socket_is_refused_under_the_real_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rule = _real_rule()
    group = _scratch_group(tmp_path, tests={"test_green.py": GREEN, "test_socket.py": SOCKET_TEST})
    monkeypatch.setattr(gate, "GROUPS", (group,))

    # Without the rule the same file passes, so the failure below is the rule's doing and nothing else's.
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0
    capsys.readouterr()

    monkeypatch.setattr(gate, "run_ruled", rule.run_ruled)
    monkeypatch.setattr(gate, "ChildRuleUnavailable", rule.ChildRuleUnavailable)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    out = capsys.readouterr()
    assert "FAIL scratch: tests/scratch/test_socket.py" in out.err
    assert "PermissionError" in out.err or "Operation not permitted" in out.err
    assert "PASS scratch: tests/scratch/test_green.py" in out.out  # the rule refuses the socket, not the test run


def test_production_imports_the_real_rule() -> None:
    from tools import bounded_child_rule as rule

    assert gate.run_ruled is rule.run_ruled
    assert gate.ChildRuleUnavailable is rule.ChildRuleUnavailable
    assert gate.RULE_PROFILE == "no_network"


# ------------------------------------------------------------------------------------- registration, lanes and budgets


def test_the_stage_is_listed_on_every_lane_so_a_tests_only_branch_reaches_it() -> None:
    lanes = json.loads(POLICY.read_text(encoding="utf-8"))["lanes"]
    assert {lane: gate.STAGE in spec["readiness_stages"] for lane, spec in lanes.items()} == {"0": True, "1": True, "2": True}
    test_only = classify_paths(["tests/integration/test_x.py", "tests/unit/apps_research/test_y.py"], repo_root=REPO_ROOT)
    assert test_only["effective_lane"] == 0 and gate.STAGE in test_only["required_readiness_stages"]
    assert gate.STAGE in classify_paths(["agents/orchestration/engine.py"], repo_root=REPO_ROOT)["required_readiness_stages"]
    assert gate.STAGE in classify_paths(["config/governance/risk_lanes_policy.json"], repo_root=REPO_ROOT)["required_readiness_stages"]


@pytest.mark.parametrize(
    ("paths", "status"),
    [(["tests/integration/test_x.py", "docs/a.md"], "PASS"), (["agents/orchestration/zz_new.py"], "PASS")],
)
def test_the_readiness_gate_plans_the_stage_on_lane_0_and_on_lane_1(
    paths: list[str], status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tools.change_lane_classifier as classifier

    monkeypatch.setattr(classifier, "collect_git_changed_paths", lambda *a, **k: (list(paths), 10))
    branch = f"test/changed-path-lane-{status.lower()}"
    preview = REPO_ROOT / "reports" / "readiness" / f"local_main_readiness_{branch.replace('/', '_').replace('-', '_')}_dry_run_preview.json"
    try:
        assert readiness.verify_main_readiness(REPO_ROOT, branch=branch, dry_run=True) == 0
        stages = {stage["stage_name"]: stage["status"] for stage in json.loads(preview.read_text(encoding="utf-8"))["stages"]}
    finally:
        preview.unlink(missing_ok=True)
    assert stages[gate.STAGE] == status
    assert stages["14. Resume Regression Tests"] == "PASS"  # stage 14 stays on every lane


def test_the_stage_is_registered_after_stage_14_with_its_ceiling_as_budget() -> None:
    names = list(readiness.READINESS_STAGE_BUDGETS_S)
    assert names.index(gate.STAGE) == names.index("14. Resume Regression Tests") + 1
    assert names[-1] == "8. Diff-Scoped Unmocked Domain Eval Shield"  # the solo post-pytest slot is unchanged
    assert readiness.READINESS_STAGE_BUDGETS_S[gate.STAGE] == gate.STAGE_CEILING_S == 600
    assert gate.STAGE not in readiness.PARALLEL_SAFE_STAGES
    src = (REPO_ROOT / "tools" / "verify_main_readiness.py").read_text(encoding="utf-8")
    assert f'"{gate.GATE}"' in src


def test_every_child_at_its_cap_still_fits_the_stage_ceiling() -> None:
    # The all-children-at-cap bound holds for the groups that carry an auditor; the outreach folder
    # is held by the stage deadline instead (tests/unit/test_final_review_and_outreach_stage_enrolment.py).
    capped = [g for g in gate.GROUPS if g.name in gate.CAPPED_GROUPS]
    children, problems = gate.plan_children(REPO_ROOT, capped)
    assert problems == []
    waves = -(-len(children) // gate.MAX_WORKERS)
    assert waves * gate.FILE_TIMEOUT_S <= gate.STAGE_CEILING_S - gate.STAGE_MARGIN_S
    # Outreach gains test files often, so its count comes from git: the group must hold every tracked one.
    listed = subprocess.run(
        ["git", "ls-files", "outreach_engine/tests"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=30, check=True
    ).stdout.splitlines()
    tracked_outreach = [p for p in listed if Path(p).name.startswith("test_") or p.endswith("_test.py")]
    assert [(g.name, len(gate.group_test_files(REPO_ROOT, g))) for g in gate.GROUPS] == [("runtime", 7), ("research", 9), ("cost", 0), ("outreach", len(tracked_outreach))]
    outreach = next(g for g in gate.GROUPS if g.name == "outreach")
    assert len(tracked_outreach) >= outreach.min_test_files


def test_the_gate_file_is_checker_locked() -> None:
    assert classify_paths([gate.GATE], repo_root=REPO_ROOT)["checker_lock"] is True


# ---------------------------------------------------------------------------------------------- stage 14's additions


def test_stage_14_lists_the_label_queue_test_and_the_exit_tests() -> None:
    assert len(stage14.TEST_FILES) == len(set(stage14.TEST_FILES)) == 33
    assert "tests/unit/qrels/test_label_queues_match_current_career_facts.py" in stage14.TEST_FILES
    for name in ("test_cli_exit_codes.py", "test_whole_run_exit_authority.py", "test_mandatory_run_outputs.py", "runtime/exit/test_executive_summary_x3_aggregate.py"):
        assert any(path.endswith(name) for path in stage14.TEST_FILES), name
    assert [rel for rel in stage14.TEST_FILES if not (REPO_ROOT / rel).is_file()] == []


def test_stage_14_fires_on_a_label_queue_file_and_on_its_own_listed_files() -> None:
    assert stage14.applies(["data/qrels/resume_hitl_qrels_queue.v1.json"], REPO_ROOT)
    assert stage14.applies(["tests/unit/qrels/test_label_queues_match_current_career_facts.py"], REPO_ROOT)
    assert not stage14.applies(["tests/unit/qrels/test_qrels_cross_panel_audit.py"], REPO_ROOT)
    assert not stage14.applies(["data/fixtures/x.json", "docs/a.md"], REPO_ROOT)


def test_stage_14_caps_fit_its_budget_and_the_wall_clock_covers_both_stages() -> None:
    waves = -(-len(stage14.TEST_FILES) // stage14.MAX_WORKERS)
    budget = readiness.READINESS_STAGE_BUDGETS_S["14. Resume Regression Tests"]
    assert waves * stage14.FILE_TIMEOUT_S < budget == 1800
    assert readiness.READINESS_WALL_CLOCK_S >= sum(readiness.READINESS_STAGE_BUDGETS_S.values())


@pytest.mark.timeout(120)
def test_a_stage_14_file_past_its_limit_is_killed_with_every_process_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    slow = _write(
        tmp_path,
        "test_slow.py",
        "import subprocess, sys, time\n\n"
        "def test_hangs():\n"
        f"    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
        f"    open({str(pid_file)!r}, 'w', encoding='utf-8').write(str(child.pid))\n"
        "    time.sleep(300)\n",
    )
    green = _write(tmp_path, "test_green.py", GREEN)
    monkeypatch.setattr(stage14, "TEST_FILES", (green, slow))
    monkeypatch.setattr(stage14, "FILE_TIMEOUT_S", 15)

    assert stage14.main(["--repo-root", str(tmp_path), "--all"]) == 1
    out = capsys.readouterr()
    assert "FAIL test_slow.py" in out.err and "killed after" in out.err
    assert "1/2 files green" in out.out

    grandchild = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 20
    alive = True
    while alive and time.monotonic() < deadline:
        try:
            os.kill(grandchild, 0)
            time.sleep(0.2)
        except ProcessLookupError:
            alive = False
    assert not alive, "the test's own child process outlived the time limit"


def test_a_stage_14_file_is_clipped_to_the_deadline_the_caller_passed_down(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slow = _write(tmp_path, "test_slow.py", "import time\n\ndef test_hangs():\n    time.sleep(120)\n")
    monkeypatch.setenv("AG_DEADLINE_EPOCH", f"{time.time() + 6:.3f}")
    started = time.monotonic()
    result = stage14.run_file(tmp_path, slow)
    assert not result.ok and "killed after" in result.detail
    assert time.monotonic() - started < 60  # far inside the file cap


# ------------------------------------------------------------------- what an auditor reads by path, and deleted files


def test_every_file_an_auditor_names_by_path_fires_that_auditors_group() -> None:
    for group in gate.GROUPS:
        if not group.auditor:
            continue
        named = gate.auditor_read_files(REPO_ROOT, group)
        assert named, f"{group.name}: the auditor names no file by path"
        not_fired = sorted(path for path in named if group.name not in _names([path]))
        assert not_fired == [], f"{group.name}: the auditor reads these without the group firing"
    cost = gate.auditor_read_files(REPO_ROOT, next(group for group in gate.GROUPS if group.name == "cost"))
    # Loaded by file path in tools/cost_token_budget_auditor.py, never imported.
    for loaded in (
        "apps_model_telemetry/token_counter.py",
        "apps_model_telemetry/pricing.py",
        "apps_model_telemetry/token_budget_governor.py",
        "agents/observability/prompt_cache.py",
        "apps_research/integrations/provider_gateway.py",
        "resume_graph_engine/config/models/registry.yaml",
    ):
        assert loaded in cost, loaded


def test_a_change_to_cost_code_the_cost_auditor_loads_by_path_fires_the_cost_group() -> None:
    assert _names(["apps_model_telemetry/token_counter.py"]) == ["cost"]
    assert _names(["apps_model_telemetry/token_budget_governor.py"]) == ["cost"]
    assert _names(["agents/observability/prompt_cache.py"]) == ["runtime", "cost"]
    assert _names(["apps_research/integrations/provider_gateway.py"]) == ["research", "cost"]
    assert gate.applies(["apps_model_telemetry/token_counter.py", "docs/a.md", "plans/x-abc123.md"], REPO_ROOT)


@pytest.mark.timeout(170)
def test_every_module_the_cost_auditor_really_loads_by_path_fires_the_cost_group() -> None:
    """Runs the real auditor in a child with its loader wrapped, and checks each path it asked for."""
    driver = (
        "import json, sys\n"
        "import tools.cost_token_budget_probes as probes\n"
        "import tools.cost_token_budget_auditor as auditor\n"
        "asked = []\n"
        "real = probes.load_repo_module\n"
        "def recording(repo_root, rel_path):\n"
        "    asked.append(rel_path)\n"
        "    return real(repo_root, rel_path)\n"
        "probes.load_repo_module = recording\n"
        "auditor.load_repo_module = recording\n"
        "try:\n"
        "    auditor.main(['--repo-root', sys.argv[1]])\n"
        "except SystemExit:\n"
        "    pass\n"
        "print('ASKED ' + json.dumps(sorted(set(asked))))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", driver, str(REPO_ROOT)], cwd=REPO_ROOT, env=readiness.stage_env(REPO_ROOT),
        capture_output=True, text=True, shell=False, timeout=150,
    )
    line = next((row for row in proc.stdout.splitlines() if row.startswith("ASKED ")), "")
    assert line, proc.stdout[-800:] + proc.stderr[-800:]
    asked = json.loads(line[len("ASKED "):])
    assert "apps_model_telemetry/token_counter.py" in asked and len(asked) >= 4
    assert [path for path in asked if "cost" not in _names([path])] == []


def test_a_path_written_as_a_chain_or_a_string_in_the_auditor_fires_and_a_missing_one_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = _scratch_group(
        tmp_path,
        tests={"test_green.py": GREEN},
        auditor_body=(
            "from pathlib import Path\n"
            "import tools.scratch_probes\n"
            "ROOT = Path('.')\n"
            "A = ROOT / 'cost_pkg' / 'counter.py'\n"
            "B = 'cost_pkg/pricing.py'\n"
            "C = ROOT / 'cost_pkg' / 'not_there.py'\n"
            "D = 'a sentence that mentions cost_pkg/other.py in passing'\n"
        ),
    )
    _write(tmp_path, "tools/scratch_probes.py", "LOADS = 'cost_pkg/from_helper.py'\n")
    for name in ("counter", "pricing", "other", "from_helper", "unnamed"):
        _write(tmp_path, f"cost_pkg/{name}.py", "x = 1\n")
    monkeypatch.setattr(gate, "GROUPS", (group,))

    assert gate.auditor_read_files(tmp_path, group) == {"cost_pkg/counter.py", "cost_pkg/pricing.py", "cost_pkg/from_helper.py"}
    for fired in ("cost_pkg/counter.py", "cost_pkg/pricing.py", "cost_pkg/from_helper.py"):
        assert _names([fired], tmp_path) == ["scratch"], fired
    for quiet in ("cost_pkg/not_there.py", "cost_pkg/other.py", "cost_pkg/unnamed.py"):
        assert _names([quiet], tmp_path) == [], quiet


def test_a_deleted_module_a_group_file_imports_directly_still_fires_the_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The real case: a module tests/integration imports directly.
    assert "runtime" in _names(["apps_eval/contracts/schemas.py"])
    assert "apps_eval/contracts/schemas.py" in gate.direct_import_paths(REPO_ROOT, [REPO_ROOT / "tests/integration/test_worktree_governed_flywheel_commit.py"])
    group = _scratch_group(
        tmp_path,
        tests={"test_uses_gone.py": "from lib.gone import value\nimport lib.pkg_gone\n\ndef test_ok():\n    assert value\n"},
    )
    _write(tmp_path, "lib/__init__.py", "")
    monkeypatch.setattr(gate, "GROUPS", (group,))
    assert not (tmp_path / "lib" / "gone.py").exists()
    assert _names(["lib/gone.py"], tmp_path) == ["scratch"]
    assert _names(["lib/pkg_gone/__init__.py"], tmp_path) == ["scratch"]
    assert _names(["lib/never_imported.py"], tmp_path) == []


def test_a_test_file_named_with_the_test_suffix_is_collected_and_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    group = _scratch_group(tmp_path, tests={"test_green.py": GREEN, "broken_runtime_test.py": RED, "helper.py": "X = 1\n"}, floor=2)
    monkeypatch.setattr(gate, "GROUPS", (group,))
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    assert gate.group_test_files(tmp_path, group) == ["tests/scratch/broken_runtime_test.py", "tests/scratch/test_green.py"]
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "FAIL scratch: tests/scratch/broken_runtime_test.py" in capsys.readouterr().err
    ini = (REPO_ROOT / "pytest.ini").read_text(encoding="utf-8")
    assert "python_files = " + " ".join(gate.TEST_FILE_PATTERNS) in ini


def test_a_tests_only_branch_that_deletes_tests_below_the_floor_fails_the_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The branch shape the floor exists for: nothing but deletions inside a group's own test folder."""
    deleted = ["tests/integration/test_agents_cli_orchestrator_json.py", "tests/integration/test_zz_gone.py"]
    verdict = classify_paths(deleted, repo_root=REPO_ROOT)
    assert verdict["effective_lane"] == 0 and gate.STAGE in verdict["required_readiness_stages"]
    assert _names(deleted) == ["runtime"]

    group = _scratch_group(tmp_path, tests={"test_left.py": GREEN}, floor=3)
    group = gate.Group(**{**group.__dict__, "own_prefixes": ("tests/scratch/",)})
    monkeypatch.setattr(gate, "GROUPS", (group,))
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    monkeypatch.setattr(gate, "changed_paths", lambda root: ["tests/scratch/test_deleted_one.py", "tests/scratch/test_deleted_two.py"])
    assert gate.main(["--repo-root", str(tmp_path)]) == 1
    assert "tests/scratch holds 1 test file(s), fewer than the floor of 3" in capsys.readouterr().err


# -------------------------------------------------------------------------- stage 14: what its listed tests import


def test_stage_14_fires_on_a_module_one_of_its_listed_tests_imports_directly() -> None:
    assert stage14.applies(["apps_eval/qrels/qrels_rubric_contract.py"], REPO_ROOT)
    assert stage14.applies(["apps_eval/qrels/__init__.py"], REPO_ROOT)
    assert not stage14.applies(["apps_eval/qrels/zz_not_imported_by_a_listed_test.py", "docs/a.md"], REPO_ROOT)


def test_every_repository_module_a_listed_stage_14_test_imports_fires_the_stage() -> None:
    imported = stage14.listed_test_import_paths(REPO_ROOT, stage14.TEST_FILES)
    present = sorted(path for path in imported if (REPO_ROOT / path).is_file())
    assert "apps_eval/qrels/qrels_rubric_contract.py" in present and len(present) > 30
    assert [path for path in present if not stage14.applies([path], REPO_ROOT)] == []


def test_stage_14_fires_on_a_deleted_module_a_listed_test_imports(tmp_path: Path) -> None:
    _write(tmp_path, "suite/test_listed.py", "from lib.gone import value\n\ndef test_ok():\n    assert value\n")
    imported = stage14.listed_test_import_paths(tmp_path, ("suite/test_listed.py",))
    assert "lib/gone.py" in imported and "lib/__init__.py" in imported and "lib/other.py" not in imported


# ------------------------------------------------------------------------------- moves, records and shared files


def _committed_repo(root: Path, files: dict[str, str]) -> None:
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"], ["config", "core.hooksPath", "/dev/null"]):
        subprocess.run(["git", *args], cwd=root, check=True, timeout=30)
    for rel, body in files.items():
        _write(root, rel, body)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, timeout=30)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=root, check=True, timeout=30)
    subprocess.run(["git", "checkout", "-q", "-b", "feature"], cwd=root, check=True, timeout=30)


@pytest.mark.parametrize("committed", [True, False])
def test_a_moved_file_is_reported_under_both_paths_and_fires_the_folder_it_left(tmp_path: Path, committed: bool) -> None:
    from tools.change_lane_classifier import collect_git_changed_paths

    old, new = "tests/integration/test_moved.py", "docs/tést_moved.py"
    _committed_repo(tmp_path, {old: GREEN * 20, "docs/keep.md": "x\n"})
    subprocess.run(["git", "mv", old, new], cwd=tmp_path, check=True, timeout=30)
    if committed:
        subprocess.run(["git", "commit", "-q", "-m", "move"], cwd=tmp_path, check=True, timeout=30)
    paths, _ = collect_git_changed_paths(tmp_path)
    assert old in paths
    if committed:
        assert new in paths
    assert "runtime" in _names(paths)


def test_a_moved_stage_14_file_fires_stage_14(tmp_path: Path) -> None:
    from tools.change_lane_classifier import collect_git_changed_paths

    listed = stage14.TEST_FILES[0]
    _committed_repo(tmp_path, {listed: GREEN * 20})
    (tmp_path / "docs").mkdir()
    subprocess.run(["git", "mv", listed, "docs/gone.py"], cwd=tmp_path, check=True, timeout=30)
    subprocess.run(["git", "commit", "-q", "-m", "move"], cwd=tmp_path, check=True, timeout=30)
    assert stage14.applies(collect_git_changed_paths(tmp_path)[0], REPO_ROOT)


def test_a_change_to_the_career_records_fires_the_outreach_group() -> None:
    folder = REPO_ROOT / "resume_graph_engine/src/apps_rg/fact_inventory"
    records = sorted(path.relative_to(REPO_ROOT).as_posix() for path in folder.glob("*_role_episode_bundles.json"))
    assert records
    for rel in records:
        assert "outreach" in _names([rel]), rel


def test_the_outreach_groups_named_paths_exist() -> None:
    outreach = next(group for group in gate.GROUPS if group.name == "outreach")
    assert [rel for rel in outreach.read_prefixes if not (REPO_ROOT / rel).exists()] == []


@pytest.mark.parametrize("path", gate.SHARED_FILES)
def test_a_file_every_child_depends_on_fires_every_group_and_stage_14(path: str) -> None:
    assert (REPO_ROOT / path).is_file()
    assert _names([path]) == [group.name for group in gate.GROUPS]
    assert stage14.applies([path], REPO_ROOT)


def test_the_child_rule_and_the_bounded_runner_are_checker_locked() -> None:
    locked = json.loads(POLICY.read_text(encoding="utf-8"))["checker_locked_paths"]
    assert {path for path in gate.SHARED_FILES if path.startswith("tools/")} <= set(locked)


def test_each_child_carries_its_groups_own_time_limit() -> None:
    children, _ = gate.plan_children(REPO_ROOT, gate.GROUPS)
    limits = {group.name: group.file_timeout_s for group in gate.GROUPS}
    assert limits["outreach"] == gate.OUTREACH_FILE_TIMEOUT_S > gate.FILE_TIMEOUT_S
    assert all(child.timeout_s == limits[child.group] for child in children)
