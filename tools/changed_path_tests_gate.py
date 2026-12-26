#!/usr/bin/env python3
"""Tier 2 readiness stage 15: runtime, research, cost and outreach checks that no other stage names.

Four groups, each an auditor, a folder of test files, or both:

- ``runtime``: ``tools/agent_runtime_auditor.py`` and ``tests/integration``.
- ``research``: ``tools/apps_research_auditor.py`` and ``tests/unit/apps_research``.
- ``cost``: ``tools/cost_token_budget_auditor.py``.
- ``outreach``: ``outreach_engine/tests`` (no auditor). Added 12/25/2026 once the folder was green and measured.

A group fires when the branch changes

- a path under the group's own prefixes, or under a folder its auditor reads (``read_prefixes``);
- one of the group's own files (the auditor, a test file);
- a repository module one of those files imports directly, whether the branch edits it or deletes it;
- a file the auditor names by path. An auditor loads much of what it checks by file path and not by
  import (``load_repo_module("apps_model_telemetry/token_counter.py")``, ``repo_root / "config" / "x.yaml"``),
  so the paths written in the auditor, and in the ``tools/`` helper modules it imports, are read from its
  source and each one fires the group. Files the group's tests name by path fire it the same way.

Nothing further out fires it: the full import closure of every group reaches the resume engine, so it
would fire on most merges. A break two or more imports away is left to the owner-started suite run. A
change to this gate, or to a file every child depends on (``SHARED_FILES``: the child rule, the bounded
runner, the root ``conftest.py`` and ``pytest.ini``), fires every group, and so does ``--all``.

Every child (one auditor or one test file per process, ``MAX_WORKERS`` at a time) starts through
``tools.bounded_child_rule.run_ruled`` with the ``no_network`` profile, so it cannot open an outbound
connection. No child is ever started without the rule.

It fails closed. A group's missing auditor, a test folder holding fewer files than the group's floor,
a file that collects no test, a child killed by its time limit, and a child that could not start each
fail the stage. When the operating-system rule cannot be applied the stage ends BLOCKED with a
non-zero exit code and runs nothing.

The lane policy lists this stage on every lane. A Lane 0 merge (documents and tests alone) reaches it
too: a branch that only deletes or edits files in a group's test folder fires that group, and the
test-file floor then fails the stage. A branch that fires no group ends NOT_APPLICABLE at once.

The time limit kills the child's process group. A process the child started in a session of its own
(``setsid``) is outside that group and is not killed here; it stays under the network rule it was
started with (see ``tools/bounded_child_rule.py``).
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.bounded_execution import TIMEOUT_RC, remaining_budget  # noqa: E402
from tools.resume_model_free_preflight_gate import _imported_names, changed_paths  # noqa: E402
from tools.verify_main_readiness import stage_env  # noqa: E402

from tools.bounded_child_rule import ChildRuleUnavailable, run_ruled  # noqa: E402


GATE = "tools/changed_path_tests_gate.py"
STAGE = "15. Changed-Path Tests"
RULE_PROFILE = "no_network"
# What every child runs through or is configured by. A change to one can turn every result into a false pass, so it
# fires every group here and the resume stage too.
SHARED_FILES: tuple[str, ...] = (
    "tools/bounded_child_rule.py",
    "tools/bounded_execution.py",
    "tools/_standalone_bounded_execution.py",
    "conftest.py",
    "pytest.ini",
)
# Source roots a dotted import is resolved against (the same roots tools/verify_main_readiness.py puts first on PYTHONPATH).
IMPORT_ROOTS: tuple[str, ...] = ("", "resume_graph_engine/src", "outreach_engine/src")
MAX_WORKERS = 5
PER_TEST_TIMEOUT_S = 120
# One child's cap, from runs of every group under the network rule on 12/25/2026 in a pool of five:
#   1-minute load 13 to 18: slowest child 54s, whole stage 76s
#   1-minute load 23 to 25 (other test runs on the machine): slowest child 75s, whole stage 157s
# The cap is about twice the slowest child seen. The three groups that carry an auditor (``CAPPED_GROUPS``) make four
# waves of ``MAX_WORKERS``, which at the cap (560s) fit the ceiling.
# The outreach folder (39 files) was measured alone in the same pool under the same rule on 12/25/2026:
#   1-minute load 18 to 26: slowest file 89s, whole folder 178s, 39/39 green
# It joined because that is under the 300s set for it. With it a run of every group no longer fits the ceiling if
# every child runs to its cap; the ceiling still holds, because a child that would start past it is not started and
# counts as a failure.
FILE_TIMEOUT_S = 140
# The outreach folder's slowest file (test_replay_integrity_e2e.py) later took 170s alone at 1-minute load 25 to 28, so
# that group has its own cap.
OUTREACH_FILE_TIMEOUT_S = 340
# Hard ceiling for the whole stage; tools/verify_main_readiness.py budgets the same number.
STAGE_CEILING_S = 600
# Seconds kept back from the ceiling for the summary lines.
STAGE_MARGIN_S = 10
OUTPUT_TAIL_CHARS = 3000
EXIT_BLOCKED = 2
LOG_PREFIX = "[changed-path-tests]"


@dataclass(frozen=True)
class Group:
    """One set of checks and the paths that fire it."""

    name: str
    own_prefixes: tuple[str, ...]
    # Empty for a group that is a test folder alone.
    auditor: str = ""
    auditor_args: tuple[str, ...] = ()
    test_dir: str = ""
    # Fewest test files the folder may hold; a branch that deletes tests fails the stage until this list changes.
    min_test_files: int = 0
    # Folders or files the auditor or the tests read that are not the group's own (a path under one fires the group).
    read_prefixes: tuple[str, ...] = ()
    file_timeout_s: int = FILE_TIMEOUT_S


GROUPS: tuple[Group, ...] = (
    Group(
        name="runtime",
        own_prefixes=("agents/", "infrastructure/sdks_mcps/", "tests/integration/"),
        auditor="tools/agent_runtime_auditor.py",
        auditor_args=("--repo-root", "{repo_root}"),
        test_dir="tests/integration",
        min_test_files=7,
        read_prefixes=(".agents/skills/", "automations/prompts/"),
    ),
    Group(
        name="research",
        own_prefixes=("apps_research/", "tests/unit/apps_research/"),
        auditor="tools/apps_research_auditor.py",
        auditor_args=("--repo-root", "{repo_root}", "--read-only"),
        test_dir="tests/unit/apps_research",
        min_test_files=9,
    ),
    Group(
        name="cost",
        own_prefixes=("automations/", "config/governance/", "tools/cost_token", "resume_graph_engine/src/apps_rg/config/"),
        auditor="tools/cost_token_budget_auditor.py",
        auditor_args=("--repo-root", "{repo_root}"),
        read_prefixes=("apps_model_telemetry/",),
    ),
    Group(
        name="outreach",
        own_prefixes=("outreach_engine/",),
        test_dir="outreach_engine/tests",
        min_test_files=39,
        # The career records and the base resume, read through these two reader modules: outreach tests assert on them.
        read_prefixes=(
            "resume_graph_engine/src/apps_rg/fact_inventory/",
            "resume_graph_engine/src/apps_rg/config/fact_inventory/",
            "resume_graph_engine/src/apps_rg/resume/base/",
            "infrastructure/config/career_record_reader.py",
            "infrastructure/config/base_resume_reader.py",
        ),
        file_timeout_s=OUTREACH_FILE_TIMEOUT_S,
    ),
)
# The groups whose children, each at its cap, fit the stage ceiling together (see FILE_TIMEOUT_S).
CAPPED_GROUPS: tuple[str, ...] = ("runtime", "research", "cost")


@dataclass(frozen=True)
class Child:
    group: str
    rel_path: str
    kind: str  # "auditor" or "pytest"
    args: tuple[str, ...] = ()
    timeout_s: int = FILE_TIMEOUT_S


@dataclass(frozen=True)
class ChildResult:
    child: Child
    ok: bool
    seconds: float
    detail: str
    blocked: bool = False


# The file names pytest collects (``python_files`` in pytest.ini). A test named ``x_test.py`` runs here too.
TEST_FILE_PATTERNS: tuple[str, ...] = ("test_*.py", "*_test.py")
# Longest string in an auditor that is still read as a possible path.
MAX_PATH_LITERAL_CHARS = 200


def group_test_files(repo_root: Path, group: Group) -> list[str]:
    """The group's test files (every name pytest collects), repo-relative and sorted."""
    folder = repo_root / group.test_dir
    if not group.test_dir or not folder.is_dir():
        return []
    found = {path for pattern in TEST_FILE_PATTERNS for path in folder.rglob(pattern)}
    return sorted(path.relative_to(repo_root).as_posix() for path in found)


def _module_candidates(dotted: str) -> list[str]:
    """Every repo-relative file a dotted import could mean, whether or not the file exists.

    A branch that deletes an imported module changes one of these paths, and the file is then no longer there
    to be found; so the trigger set holds the names, not only the files present.
    """
    parts = [part for part in dotted.split(".") if part]
    found: list[str] = []
    for root in IMPORT_ROOTS:
        for depth in range(1, len(parts) + 1):
            stem = "/".join(([root] if root else []) + parts[:depth])
            found.extend((f"{stem}.py", f"{stem}/__init__.py"))
    return found


def direct_import_paths(repo_root: Path, files: Sequence[Path]) -> frozenset[str]:
    """Repo-relative paths the given files import directly (one step), present or not."""
    root = Path(repo_root).resolve()
    found: set[str] = set()
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        for name in _imported_names(tree, path, root):
            found.update(_module_candidates(name))
    return frozenset(found)


def _path_chain(node: ast.AST) -> str | None:
    """``x / "a" / "b.py"`` as ``a/b.py``; None when the chain holds anything but string constants on the right."""
    parts: list[str] = []
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        if not (isinstance(node.right, ast.Constant) and isinstance(node.right.value, str)):
            return None
        parts.append(node.right.value)
        node = node.left
    return "/".join(reversed(parts)) if parts else None


def paths_named_in(repo_root: Path, source: Path) -> frozenset[str]:
    """Repository files a Python source names by path: in a string constant or a ``/`` chain of them."""
    root = Path(repo_root).resolve()
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return frozenset()
    named: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            chain = _path_chain(node)
            if chain:
                named.add(chain)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            named.add(node.value)
    found: set[str] = set()
    for value in named:
        text = value.replace("\\", "/").strip("/")
        if not text or len(text) > MAX_PATH_LITERAL_CHARS or any(ch in text for ch in "\n\r\0 *") or ".." in text.split("/"):
            continue
        try:
            if (root / text).is_file():
                found.add(text)
        except OSError:
            continue
    return frozenset(found)


def auditor_read_files(repo_root: Path, group: Group) -> frozenset[str]:
    """Files the group's auditor names by path, in its own source and in the ``tools/`` modules it imports."""
    root = Path(repo_root).resolve()
    auditor = root / group.auditor
    if not group.auditor or not auditor.is_file():
        return frozenset()
    sources = {auditor}
    sources.update(root / rel for rel in direct_import_paths(root, [auditor]) if rel.startswith("tools/") and (root / rel).is_file())
    found: set[str] = set()
    for source in sorted(sources):
        found.update(paths_named_in(root, source))
    return frozenset(found)


def group_own_files(repo_root: Path, group: Group) -> list[Path]:
    """The auditor and every Python file of the group's test folder (helpers and conftest included)."""
    files = [repo_root / group.auditor] if group.auditor else []
    folder = repo_root / group.test_dir
    if group.test_dir and folder.is_dir():
        files.extend(sorted(folder.rglob("*.py")))
    return [path for path in files if path.is_file()]


def group_trigger_files(repo_root: Path, group: Group) -> frozenset[str]:
    """Repo-relative paths that fire the group by name.

    Its own files, what they import directly (one step; the names, so a deleted module still fires), and the
    files its auditor and its tests name by path.
    """
    root = Path(repo_root).resolve()
    own = group_own_files(root, group)
    found = {path.relative_to(root).as_posix() for path in own}
    found.update(direct_import_paths(root, own))
    found.update(auditor_read_files(root, group))
    for path in own:
        found.update(paths_named_in(root, path))
    return frozenset(found)


def fired_groups(paths: Sequence[str], repo_root: Path | None = None) -> list[Group]:
    """The groups the changed paths fire: a prefix, an own file, a direct import, a file the auditor reads, or this gate."""
    normalized = [str(path).replace("\\", "/") for path in paths]
    if not normalized:
        return []
    root = Path(repo_root or _REPO_ROOT).resolve()
    if any(path == GATE or path in SHARED_FILES for path in normalized):
        return list(GROUPS)
    fired: list[Group] = []
    for group in GROUPS:
        if any(path.startswith((*group.own_prefixes, *group.read_prefixes)) for path in normalized):
            fired.append(group)
            continue
        trigger = group_trigger_files(root, group)
        if any(path in trigger for path in normalized):
            fired.append(group)
    return fired


def applies(paths: Sequence[str], repo_root: Path | None = None) -> bool:
    return bool(fired_groups(paths, repo_root))


def plan_children(repo_root: Path, groups: Sequence[Group]) -> tuple[list[Child], list[str]]:
    """The children to start for the fired groups, and the reasons the plan is already a failure."""
    children: list[Child] = []
    problems: list[str] = []
    for group in groups:
        if not group.auditor:
            if not group.test_dir:
                problems.append(f"{group.name}: the group names neither an auditor nor a test folder")
        elif not (repo_root / group.auditor).is_file():
            problems.append(f"{group.name}: the auditor {group.auditor} is missing")
        else:
            args = tuple(arg.replace("{repo_root}", str(repo_root)) for arg in group.auditor_args)
            children.append(Child(group.name, group.auditor, "auditor", args, group.file_timeout_s))
        if not group.test_dir:
            continue
        tests = group_test_files(repo_root, group)
        if len(tests) < group.min_test_files:
            problems.append(
                f"{group.name}: {group.test_dir} holds {len(tests)} test file(s), fewer than the floor of {group.min_test_files}"
            )
        children.extend(Child(group.name, rel, "pytest", timeout_s=group.file_timeout_s) for rel in tests)
    return children, problems


def child_argv(child: Child) -> list[str]:
    if child.kind == "pytest":
        return [
            sys.executable, "-m", "pytest", child.rel_path, "-q", "--tb=short",
            f"--timeout={PER_TEST_TIMEOUT_S}", "-p", "no:cacheprovider",
        ]  # fmt: skip
    return [sys.executable, child.rel_path, *child.args]


def run_child(repo_root: Path, child: Child, env: dict[str, str], deadline: float) -> ChildResult:
    """Start one child under the network rule; its own exit code decides (pytest 5, nothing collected, fails too)."""
    started = time.perf_counter()
    if not (repo_root / child.rel_path).is_file():
        return ChildResult(child, False, 0.0, "the file is missing")
    limit = min(float(child.timeout_s), deadline - time.monotonic())
    if limit <= 1.0:
        return ChildResult(child, False, 0.0, f"not started: the stage ceiling of {STAGE_CEILING_S}s was reached")
    try:
        proc = run_ruled(child_argv(child), profile=RULE_PROFILE, timeout=limit, cwd=repo_root, env=dict(env))
    except ChildRuleUnavailable as exc:
        return ChildResult(child, False, 0.0, f"the network rule could not be applied, so the child was not started: {exc}", blocked=True)
    except subprocess.TimeoutExpired:
        return ChildResult(child, False, time.perf_counter() - started, f"killed after {limit:.0f}s")
    except OSError as exc:
        return ChildResult(child, False, time.perf_counter() - started, f"could not start: {exc}")
    seconds = time.perf_counter() - started
    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if proc.returncode == TIMEOUT_RC:
        return ChildResult(child, False, seconds, f"killed after {limit:.0f}s\n{output[-OUTPUT_TAIL_CHARS:]}")
    if proc.returncode != 0:
        return ChildResult(child, False, seconds, f"exit {proc.returncode}\n{output[-OUTPUT_TAIL_CHARS:]}")
    return ChildResult(child, True, seconds, ((proc.stdout or "").strip().splitlines() or [""])[-1])


def run_groups(repo_root: Path, groups: Sequence[Group]) -> int:
    started = time.perf_counter()
    budget = min(float(STAGE_CEILING_S), remaining_budget(float(STAGE_CEILING_S))) - STAGE_MARGIN_S
    deadline = time.monotonic() + budget
    children, problems = plan_children(repo_root, groups)
    env = stage_env(repo_root)
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        results = list(pool.map(lambda child: run_child(repo_root, child, env, deadline), children))
    failed = [result for result in results if not result.ok]
    blocked = [result for result in results if result.blocked]
    for result in results:
        if result.ok:
            print(f"{LOG_PREFIX} PASS {result.child.group}: {result.child.rel_path} ({result.seconds:.1f}s): {result.detail}")
    for problem in problems:
        print(f"{LOG_PREFIX} FAIL {problem}", file=sys.stderr)
    for result in failed:
        print(
            f"{LOG_PREFIX} {'BLOCKED' if result.blocked else 'FAIL'} {result.child.group}: {result.child.rel_path} "
            f"({result.seconds:.1f}s): {result.detail}",
            file=sys.stderr,
        )
    names = ", ".join(group.name for group in groups)
    elapsed = time.perf_counter() - started
    if blocked:
        print(
            f"{LOG_PREFIX} BLOCKED: {len(blocked)} of {len(results)} check(s) in group(s) {names} were not started "
            f"because the network rule is unavailable; nothing ran without it ({elapsed:.1f}s)",
            file=sys.stderr,
        )
        return EXIT_BLOCKED
    if failed or problems or not results:
        print(
            f"{LOG_PREFIX} FAIL: {len(results) - len(failed)}/{len(results)} checks green in group(s) {names}, "
            f"{len(problems)} plan problem(s), in {elapsed:.1f}s",
            file=sys.stderr,
        )
        return 1
    print(f"{LOG_PREFIX} PASS: {len(results)}/{len(results)} checks green in group(s) {names} in {elapsed:.1f}s")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--repo-root", default=".", help="checkout to test (default: current directory)")
    parser.add_argument("--all", action="store_true", help="run every group whatever the branch changes")
    parser.add_argument("--list", action="store_true", help="print which groups the branch fires and stop")
    args = parser.parse_args(list(argv) if argv is not None else None)
    repo_root = Path(args.repo_root).resolve()

    if args.all:
        groups = list(GROUPS)
    else:
        paths = changed_paths(repo_root)
        groups = fired_groups(paths, repo_root)
        if not groups:
            print(f"{LOG_PREFIX} NOT_APPLICABLE: no group fired ({len(paths)} changed path(s)); pass --all to run every group")
            return 0
    if args.list:
        print(f"{LOG_PREFIX} fired: {', '.join(group.name for group in groups)}")
        return 0
    return run_groups(repo_root, groups)


if __name__ == "__main__":
    raise SystemExit(main())
