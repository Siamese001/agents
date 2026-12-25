#!/usr/bin/env python3
"""Tier 2 readiness stage 13: the resume model-free preflight, compared against the base code.

Applies when the branch changes ``resume_graph_engine/``, ``resume_engine/`` or any module the engine
imports (``infrastructure/``, ``apps_eval/``, ``agents/`` and the rest of its import closure), or with
``--all``. It replays every deterministic stage of a resume run (plans, allocation, narrative
derivation, lane slicing and authority projection, competencies layout, prompt compile, writer
contract, X2 on every saved draft, recorded dense values, X3 lane finalize) against saved runs with
zero model calls (``ops_scripts/resume_model_free_preflight.py``).

The verdict is differential. Saved runs were made by older code, so some rows fail on any code
(a check added after the run, a saved format the code no longer reads, a prompt that states a
limit the check does not enforce). A FAIL therefore blocks only when the branch introduced it: the
same harness replays the same runs on the base commit in a temporary detached worktree, and a FAIL
row (run, track, stage, section, gate ids) that the base also fails is reported as pre-existing,
not blocking. The base is the merge base with ``main`` when the branch has commits of its own; with
none, it is ``HEAD`` when the working tree has uncommitted changes (they are what is judged) and
``HEAD``'s first parent otherwise (judging the last commit on ``main``). Guard rows (the model
transport tripwire, the saved-run integrity stamp, the graph projection check) block whenever they
fail. The base is replayed only for runs the branch fails. Each run replays in its own process, in
parallel.

Saved runs come from ``APPS_RG_PREFLIGHT_RUN_DIRS`` (``os.pathsep``-separated) or, when unset, from
every run location of this repository (``DISCOVERY_GLOBS``: the primary checkout, the saved-run
archives, and each worktree's runtime proofs and run archive), resolved against the main checkout.
Discovery picks the newest live-authorized runs whose saved inputs are complete enough to replay
(finished, allocation bundle kept, every lane kept its X2 outputs, payload and X3 disposition), one
copy per run id, and adds the newest runs that were blocked live and kept X2-rejected drafts; those
replay drafts-only, as the corpus for verdict flips (a check that no longer rejects what it rejected
live). It logs what it picked and what it skipped, and why.

Both sides replay on a current skills graph projection: each side's projection is validated the
way a live run validates it, and a side whose ledger or materializer differs from its seeded
projection gets a deterministic rebuild in scratch (offline). If the rebuild fails, the stage fails
closed with the reason.

It fails closed: no saved run, a replay that writes no report, a replay that exits non-zero with no
FAIL row, a projection that cannot be made current, or a base that cannot be replayed all fail the
stage. It never passes on nothing.

A branch that adds an X2 check which rightly fails an older saved draft introduces a FAIL row the base
cannot have. Such a row is non-blocking only when it is acknowledged in ``ACK_LEDGER_REL`` (one entry
per run, track, stage, section and gate id, with the defect quoted from the draft) and the gate proves
three things for each of its gate ids the base does not also fail there: the id is acknowledged, the
replay names its origin "new gate since the run" (so drift on a gate the run had is never
acknowledgeable), and the base does not define it (the base replay of the same draft did not produce
it and no base engine source spells it; when either cannot be shown, the row blocks). An entry that
matches no FAIL row of a replayed run fails the stage, an invalid ledger fails the stage, and guard
rows always block. Acknowledged rows are listed on their own, never passed silently.

The opposite case is a check that refused a correct draft live and was then corrected: the same draft
passes today, which the replay reports as a verdict flip. A flip blocks unless ``CORRECTION_LEDGER_REL``
holds an entry for that exact run, section and gate. The entry quotes the draft words the old check
misread, says why the refusal was wrong and names a test proving the corrected gate still refuses a
wrong figure of the same shape. Only a ``passes_now`` flip can be accepted, and only while the quote is
verbatim in that saved draft, the replay still runs the gate there, an engine source still spells it
and the test exists and is not skipped. Every entry for a replayed run must prove all of this on every
run of the stage, or the stage fails; a flip without its own entry blocks. A gate that is no longer
run and a guard row can never be accepted.

A third case is a result the operator withdrew: an older saved draft states it, the check now refuses
the draft, and the base still approved the result and passes it. Such a row is non-blocking only when
``WITHDRAWN_LEDGER_REL`` holds an entry for that exact run, section, gate, bullet and metric and the
gate proves all of it: the row fails on that gate alone and names that bullet alone, the saved bullet
binds that metric alone and states the quote verbatim, the branch's career facts hold the metric back
with the entry's ruling word for word, and the base's career facts approved it. An entry for a replayed
run that matches no FAIL row fails the stage, an invalid ledger fails the stage, and guard rows always
block.

A fourth case is a headline limit the operator changed: a saved headline was written to the old limits,
so the checks of its length and shape now refuse it. Its rows are non-blocking only when
``CHANGED_LIMIT_LEDGER_REL`` names that run and quotes its whole headline, and the gate proves all of it:
the ledger's old and new limits are the ones the base and the branch define and at least one differs, the
saved headline keeps the old limits and breaks the new ones, and every failing gate the base passes is
both in ``HEADLINE_LIMIT_GATE_IDS`` and listed by that entry. A check of what a headline claims is not in
that set, so it always blocks. An entry whose run was replayed without such a failure fails the stage.
"""

from __future__ import annotations

import argparse
import ast
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

APPLIES_TO_PREFIXES: tuple[str, ...] = ("resume_graph_engine/", "resume_engine/")
# The engine's own sources; the gate also applies to every repo module they import (transitively).
ENGINE_SOURCE_ROOTS: tuple[str, ...] = ("resume_graph_engine/src/apps_rg", "resume_engine")
# sys.path entries the engine runs with (the repo root and the apps_rg source root).
IMPORT_ROOTS: tuple[str, ...] = ("", "resume_graph_engine/src")
RUN_DIRS_ENV = "APPS_RG_PREFLIGHT_RUN_DIRS"
DISCOVERY_GLOBS: tuple[str, ...] = (
    "resume_graph_engine/artifacts/apps_rg/runtime_proofs/full_resume_*",
    "artifacts/archives/saved_runs/**/full_resume_*",
    ".worktrees/*/resume_graph_engine/artifacts/apps_rg/runtime_proofs/full_resume_*",
    ".worktrees/*/.run_inputs/run_archive/full_resume_*",
)
REQUIRED_MARKERS: tuple[str, ...] = (
    "APPS_RG_MANDATORY_RUN_OUTPUT.json",
    "modular_r4/resume_graph_allocation/resume_graph_allocation_plan.json",
)
RUNNER = "ops_scripts/resume_model_free_preflight.py"
GATE = "tools/resume_model_free_preflight_gate.py"
# The harness is copied onto the base checkout so both sides run the same replay code and differ
# only in the pipeline code under test. The retired-gate-id alias map travels with it: the harness maps
# every saved and replayed X2 gate id through it, so a gate renamed on the branch compares as the same
# gate on both sides (the base's validators never import it).
HARNESS_PATHS: tuple[str, ...] = (
    "resume_graph_engine/src/apps_rg/runtime/model_free_preflight",
    "resume_graph_engine/src/apps_rg/runtime/contracts/x2_gate_ids.py",
    RUNNER,
)
ALWAYS_BLOCKING_TRACKS: frozenset[str] = frozenset({"guard"})
# Gitignored and read by every live run; the base checkout gets the main checkout's copy, as a governed
# worktree does (tools/pr_governance_core/worktree.py WORKTREE_RUNTIME_DATA), so both sides replay the
# same route.
GRAPH_PROJECTION_REL = "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
PROJECTION_ENV = "APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH"
BASE_REF = "main"
MAX_RUNS = 3
MAX_REJECTED_RUNS = 2
PREFLIGHT_TIMEOUT_S = 270
PROJECTION_CHECK_TIMEOUT_S = 120
PROJECTION_BUILD_TIMEOUT_S = 180
GIT_TIMEOUT_S = 60
EXIT_NO_SAVED_RUNS = 3
LOG_PREFIX = "[resume-model-free-preflight]"

FailKey = tuple[str, str, str, str, tuple[str, ...]]
Place = tuple[str, str, str, str]

# Acknowledged FAIL rows: a new X2 check that rightly fails an older saved draft (see the module docstring).
ACK_LEDGER_REL = "config/governance/resume_preflight_new_gate_acknowledgments.json"
ACK_SCHEMA = "resume_preflight_new_gate_acknowledgments.v1"
ACK_FIELDS: tuple[str, ...] = ("run_id", "track", "stage", "section", "gate_id", "defect")
# The replay's origin for a gate the saved run never ran (``model_free_preflight.runner.GATE_ORIGIN_NEW``).
NEW_GATE_ORIGIN = "new gate since the run"
# Where a base checkout's gate definitions live (the harness copied onto it is excluded).
GATE_DEFINITION_SUFFIXES: tuple[str, ...] = (".py", ".yaml", ".yml")
MIN_DEFECT_QUOTE_CHARS = 8

# Corrected checks: a gate that refused a correct saved draft live and passes it today.
CORRECTION_LEDGER_REL = "config/governance/resume_preflight_corrected_check_acknowledgments.json"
CORRECTION_SCHEMA = "resume_preflight_corrected_check_acknowledgments.v1"

# Withdrawn results: the operator took a result away from a role after a draft stated it (see the docstring).
WITHDRAWN_LEDGER_REL = "config/governance/resume_preflight_withdrawn_result_acknowledgments.json"
WITHDRAWN_SCHEMA = "resume_preflight_withdrawn_result_acknowledgments.v1"
WITHDRAWN_FIELDS: tuple[str, ...] = ("run_id", "section", "gate_id", "bullet_id", "metric_id", "draft_quote", "ruling")
WITHDRAWN_RULING_PREFIX = "The operator ruled on "
WITHDRAWN_TRACK, WITHDRAWN_STAGE = "drafts", "x2_saved_drafts"
CAREER_BUNDLE_GLOB = "resume_graph_engine/src/apps_rg/fact_inventory/*_role_episode_bundles.json"

# Changed headline limits: the operator changed the limits after a headline was drafted (see the docstring).
CHANGED_LIMIT_LEDGER_REL = "config/governance/resume_preflight_changed_headline_limit_acknowledgments.json"
CHANGED_LIMIT_SCHEMA = "resume_preflight_changed_headline_limit_acknowledgments.v1"
CHANGED_LIMIT_FIELDS: tuple[str, ...] = ("run_id", "saved_headline", "gate_ids")
CHANGED_LIMIT_SECTION = "headline"
CHANGED_LIMIT_STAGES: tuple[str, ...] = ("x2_saved_drafts", "prompt_drift")
HEADLINE_LIMIT_NAMES: tuple[str, ...] = ("HEADLINE_SEGMENT_COUNT", "HEADLINE_WORD_MIN", "HEADLINE_WORD_MAX", "HEADLINE_MAX_CHARS")
HEADLINE_LIMIT_SOURCES: tuple[str, ...] = (
    "resume_graph_engine/src/apps_rg/runtime/sections/section_product_shape_ssot.py",
    "resume_graph_engine/src/apps_rg/runtime/contracts/prompt_validator_vocab_ssot.py",
)
# The checks that read only a headline's length and shape, or count its parts. Never one of what it claims.
HEADLINE_LIMIT_GATE_IDS = frozenset(
    {
        "x2_headline_executive_length",
        "x2_headline_no_hyphenated_words",
        "x2_headline_pipe_segments",
        "x2_headline_segments_quality",
        "x2_headline_self_check_consistent",
        "x2_headline_text_claim_coverage_integrity",
        "x2_headline_word_count",
        "x2_input_usage_accounting_consistent",
    }
)
HEADLINE_LIMIT_DRIFT_PREFIXES: tuple[str, ...] = ("prompt_drift:headline_max_chars:", "prompt_drift:headline_word_band:")
CORRECTION_FIELDS: tuple[str, ...] = (
    "run_id",
    "section",
    "gate_id",
    "draft_quote",
    "why_the_refusal_was_wrong",
    "still_refuses_test",
)
# ``model_free_preflight.draft_checks``: the flip stage, and the only change an entry can cover.
FLIP_TRACK = "drafts"
FLIP_STAGE = "x2_verdict_flip"
FLIP_PASSES_NOW = "passes_now"
SAVED_DRAFT_STAGES: tuple[str, ...] = ("x2_saved_drafts", "x2_saved_draft_attempts")
DRAFT_FILE = "parsed_output.json"
# Under the engine's own tests, so removing the named test makes this stage apply.
CORRECTION_TEST_ROOT = "resume_graph_engine/tests/"
NAME_FORBIDDEN_CHARS = frozenset("*?[]{}|,:/\\ \t\n")


def changed_paths(repo_root: Path) -> list[str]:
    from tools.change_lane_classifier import collect_git_changed_paths

    paths, _ = collect_git_changed_paths(repo_root, staged=False, base_ref=BASE_REF)
    return paths


def _module_files(repo_root: Path, dotted: str) -> list[Path]:
    """The repo files importing ``dotted`` executes: the module and its packages' ``__init__`` files."""
    parts = [part for part in dotted.split(".") if part]
    found: list[Path] = []
    for root in IMPORT_ROOTS:
        base = repo_root / root if root else repo_root
        for depth in range(1, len(parts) + 1):
            stem = base.joinpath(*parts[:depth])
            for candidate in (stem.with_suffix(".py"), stem / "__init__.py"):
                if candidate.is_file():
                    found.append(candidate)
    return found


def _imported_names(tree: ast.AST, path: Path, repo_root: Path) -> Iterable[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                package = path.parent
                for _ in range(node.level - 1):
                    package = package.parent
                try:
                    rel = package.relative_to(repo_root)
                except ValueError:
                    continue
                prefix = ".".join(rel.parts)
                for root in IMPORT_ROOTS:
                    if root and prefix.startswith(root.replace("/", ".") + "."):
                        prefix = prefix[len(root.replace("/", ".")) + 1 :]
                module = ".".join(part for part in (prefix, node.module or "") if part)
            else:
                module = node.module or ""
            if not module:
                continue
            yield module
            for alias in node.names:
                yield f"{module}.{alias.name}"


@functools.lru_cache(maxsize=4)
def engine_import_closure(repo_root: Path) -> frozenset[str]:
    """Repo-relative paths of every repo module the engine imports, transitively, plus the engine itself."""
    root = Path(repo_root)
    queue = [path for rel in ENGINE_SOURCE_ROOTS for path in sorted((root / rel).rglob("*.py"))]
    queue.extend(path for path in (root / RUNNER, root / GATE) if path.is_file())
    seen: set[Path] = set()
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        for name in _imported_names(tree, path, root):
            queue.extend(target for target in _module_files(root, name) if target not in seen)
    return frozenset(path.relative_to(root).as_posix() for path in seen)


_LEDGERS = (ACK_LEDGER_REL, CORRECTION_LEDGER_REL, WITHDRAWN_LEDGER_REL, CHANGED_LIMIT_LEDGER_REL)


def applies(paths: Sequence[str], repo_root: Path | None = None) -> bool:
    """True when a changed path is engine code, a module the engine imports, or a data file beside one."""
    normalized = [str(path).replace("\\", "/") for path in paths]
    if any(path.startswith(APPLIES_TO_PREFIXES) or path in _LEDGERS for path in normalized):
        return True
    if not normalized:
        return False
    closure = engine_import_closure(Path(repo_root or _REPO_ROOT).resolve())
    package_dirs = {path.rsplit("/", 1)[0] for path in closure if "/" in path}
    return any(path in closure or (not path.endswith(".py") and path.rsplit("/", 1)[0] in package_dirs) for path in normalized)


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        shell=False,
        timeout=GIT_TIMEOUT_S,
    )


def main_checkout_root(repo_root: Path) -> Path:
    """The checkout that owns the shared git directory (a worktree's saved runs live there)."""
    proc = _git(repo_root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    common = Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None
    return common.parent if common is not None and common.name == ".git" else repo_root


def finished_run(path: Path) -> bool:
    return path.is_dir() and all((path / marker).is_file() for marker in REQUIRED_MARKERS)


def authorized_run(path: Path) -> bool:
    """True when the run's résumé was authorized live, so its saved outputs are a known-good reference."""
    try:
        output = json.loads((path / REQUIRED_MARKERS[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    summary = output.get("result_summary") if isinstance(output, dict) else None
    return isinstance(summary, dict) and summary.get("outcome_authorized") is True


def _draft_dirs(run: Path) -> list[Path]:
    """Every saved draft attempt of the run that kept its X2 outputs."""
    return [
        path.parent
        for pattern in ("lanes/*/x2_gate_outputs.json", "modular_r4/sections/*/real/*/x2_gate_outputs.json")
        for path in run.glob(pattern)
    ]


def _rejected_by_x2(draft: Path) -> bool:
    try:
        doc = json.loads((draft / "x2_gate_outputs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    gates = doc.get("gates") if isinstance(doc, dict) else None
    return any(isinstance(g, dict) and not bool(g.get("pass", g.get("passed"))) for g in gates or [])


@dataclass(frozen=True)
class RunCandidate:
    path: Path
    mtime: float
    authorized: bool
    incomplete: tuple[str, ...]
    rejected_drafts: int

    @property
    def run_id(self) -> str:
        return self.path.name

    def describe(self) -> str:
        return f"{self.run_id} ({time.strftime('%m/%d %H:%M', time.localtime(self.mtime))}, {self.path})"


def inspect_run(path: Path) -> RunCandidate:
    """A finished run's static replay health: every lane kept the inputs its replay reads."""
    lanes = [draft for draft in (path / "lanes").glob("*") if (draft / "x2_gate_outputs.json").is_file()]
    incomplete = tuple(
        sorted(
            f"{draft.name} lacks {name}"
            for draft in lanes
            for name in ("runtime_payload.json", "x3_disposition.json")
            if not (draft / name).is_file()
        )
    )
    if not lanes:
        incomplete = ("no lane kept its X2 outputs",)
    rejected = [draft for draft in _draft_dirs(path) if (draft / "runtime_payload.json").is_file() and _rejected_by_x2(draft)]
    return RunCandidate(
        path=path.resolve(),
        mtime=(path / REQUIRED_MARKERS[0]).stat().st_mtime,
        authorized=authorized_run(path),
        incomplete=incomplete,
        rejected_drafts=len(rejected),
    )


def _discovery_roots(repo_root: Path) -> list[Path]:
    return list(dict.fromkeys([main_checkout_root(repo_root), repo_root]))


def survey_runs(repo_root: Path) -> tuple[list[RunCandidate], dict[str, int]]:
    """Every finished run in every run location, one copy per run id (the healthiest, then newest)."""
    copies: dict[str, list[RunCandidate]] = {}
    skipped = {"unfinished_or_no_allocation": 0, "duplicate_copies": 0}
    seen: set[Path] = set()
    for root in _discovery_roots(repo_root):
        for pattern in DISCOVERY_GLOBS:
            for path in root.glob(pattern):
                resolved = path.resolve()
                if resolved in seen or not path.is_dir():
                    continue
                seen.add(resolved)
                if not finished_run(path):
                    skipped["unfinished_or_no_allocation"] += 1
                    continue
                copies.setdefault(path.name, []).append(inspect_run(path))
    chosen: list[RunCandidate] = []
    for candidates in copies.values():
        candidates.sort(key=lambda c: (not c.incomplete, c.mtime), reverse=True)
        chosen.append(candidates[0])
        skipped["duplicate_copies"] += len(candidates) - 1
    return chosen, skipped


def select_runs(
    candidates: Sequence[RunCandidate], *, limit: int = MAX_RUNS, rejected_limit: int = MAX_REJECTED_RUNS
) -> tuple[list[RunCandidate], list[RunCandidate], list[tuple[RunCandidate, str]]]:
    """(authorized runs to replay, blocked runs whose rejected drafts to replay, skipped with the reason)."""
    newest_first = sorted(candidates, key=lambda c: c.mtime, reverse=True)
    authorized = [c for c in newest_first if c.authorized]
    healthy = [c for c in authorized if not c.incomplete]
    picked = (healthy + [c for c in authorized if c.incomplete])[:limit]
    blocked = [c for c in newest_first if not c.authorized and c.rejected_drafts and not c.incomplete]
    drafts = blocked[:rejected_limit]
    skipped: list[tuple[RunCandidate, str]] = []
    for c in authorized:
        if c in picked:
            continue
        skipped.append((c, "incomplete saved inputs: " + "; ".join(c.incomplete[:3]) if c.incomplete else f"older than the {limit} picked"))
    for c in newest_first:
        if c.authorized or c in drafts:
            continue
        if not c.rejected_drafts:
            reason = "blocked live, kept no X2-rejected draft"
        elif c.incomplete:
            reason = "blocked live, incomplete saved inputs"
        else:
            reason = f"blocked live, older than the {rejected_limit} rejected-draft runs picked"
        skipped.append((c, reason))
    return picked, drafts, skipped


def _log_selection(
    picked: Sequence[RunCandidate],
    drafts: Sequence[RunCandidate],
    skipped: Sequence[tuple[RunCandidate, str]],
    counts: Mapping[str, int],
) -> None:
    print(f"{LOG_PREFIX} picked {len(picked)} live-authorized run(s), newest complete first:")
    for c in picked:
        print(f"{LOG_PREFIX}   {c.describe()}" + (f" [incomplete: {'; '.join(c.incomplete[:2])}]" if c.incomplete else ""))
    print(f"{LOG_PREFIX} picked {len(drafts)} run(s) blocked live for their X2-rejected drafts (drafts-only replay):")
    for c in drafts:
        print(f"{LOG_PREFIX}   {c.describe()} [{c.rejected_drafts} rejected draft(s)]")
    authorized_skips = [(c, reason) for c, reason in skipped if c.authorized]
    blocked_skips = len(skipped) - len(authorized_skips)
    print(
        f"{LOG_PREFIX} skipped {len(authorized_skips)} other live-authorized run(s), {blocked_skips} blocked run(s), "
        f"{counts.get('unfinished_or_no_allocation', 0)} unfinished run(s) or runs without an allocation bundle, "
        f"{counts.get('duplicate_copies', 0)} duplicate copies"
    )
    for c, reason in authorized_skips:
        print(f"{LOG_PREFIX}   skipped {c.describe()}: {reason}")


def discover_run_dirs(repo_root: Path, *, limit: int = MAX_RUNS) -> tuple[list[Path], str]:
    """The live-authorized runs to replay (``$APPS_RG_PREFLIGHT_RUN_DIRS`` wins)."""
    configured = [part for part in os.environ.get(RUN_DIRS_ENV, "").split(os.pathsep) if part.strip()]
    if configured:
        runs = [Path(part).expanduser() for part in configured]
        return runs, f"${RUN_DIRS_ENV}"
    candidates, counts = survey_runs(repo_root)
    picked, drafts, skipped = select_runs(candidates, limit=limit)
    _log_selection(picked, drafts, skipped, counts)
    return [c.path for c in picked], "discovery under " + ", ".join(str(root) for root in _discovery_roots(repo_root))


def discover_rejected_draft_runs(repo_root: Path, *, limit: int = MAX_REJECTED_RUNS) -> list[Path]:
    """Runs blocked live whose X2-rejected drafts are replayed drafts-only (none under the env override)."""
    if any(part.strip() for part in os.environ.get(RUN_DIRS_ENV, "").split(os.pathsep)):
        return []
    candidates, _ = survey_runs(repo_root)
    _, drafts, _ = select_runs(candidates, rejected_limit=limit)
    return [c.path for c in drafts]


def tracked_changes(repo_root: Path) -> bool:
    """True when the working tree has uncommitted changes to tracked files."""
    proc = _git(repo_root, "status", "--porcelain", "--untracked-files=no")
    return proc.returncode == 0 and bool(proc.stdout.strip())


def base_commit(repo_root: Path) -> str | None:
    """The commit the checkout is judged against.

    * commits ahead of main: their merge base with main (uncommitted changes ride along);
    * no commit ahead and uncommitted changes: HEAD, so the uncommitted changes are what is judged
      (HEAD's parent would let a working-tree revert of HEAD's own fix pass as "pre-existing");
    * no commit ahead and a clean tree (main itself): HEAD's first parent, judging the last commit.
    """
    head = _git(repo_root, "rev-parse", "HEAD").stdout.strip()
    base = _git(repo_root, "merge-base", "HEAD", BASE_REF).stdout.strip()
    if base and base != head:
        return base
    if head and tracked_changes(repo_root):
        return head
    parent = _git(repo_root, "rev-parse", "--verify", "--quiet", "HEAD^1").stdout.strip()
    return parent or None


def _replay_one(
    checkout: Path,
    run: Path,
    json_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    drafts_only: bool = False,
) -> tuple[int, dict[str, Any] | None]:
    try:
        # The scratch folder is owned here, not by the replay: a replay killed on timeout cannot delete
        # its own, and a base checkout's code may predate that cleanup.
        with tempfile.TemporaryDirectory(prefix=f"{json_path.stem}_scratch_", dir=json_path.parent) as replay_scratch:
            argv = [sys.executable, str(checkout / RUNNER), "--run-dir", str(run)]
            argv += ["--scratch-dir", replay_scratch, "--json", str(json_path)]
            if drafts_only:
                argv.append("--drafts-only")
            proc = subprocess.run(
                argv,
                cwd=checkout,
                shell=False,
                timeout=PREFLIGHT_TIMEOUT_S,
                env={**os.environ, **dict(env or {})},
            )
    except subprocess.TimeoutExpired:
        print(f"{LOG_PREFIX} replay of {run.name} in {checkout} timed out after {PREFLIGHT_TIMEOUT_S}s", file=sys.stderr)
        return 124, None
    try:
        report = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return int(proc.returncode), None
    return int(proc.returncode), report if isinstance(report, dict) else None


def run_preflight(
    checkout: Path,
    runs: Sequence[Path],
    json_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    drafts_only: frozenset[str] = frozenset(),
) -> tuple[int, dict[str, Any] | None]:
    """Replay ``runs`` with ``checkout``'s code, one process per run in parallel.

    Runs named in ``drafts_only`` replay their saved drafts only. Returns the worst exit code and the
    merged report, or None when any run wrote no report.
    """
    jobs = [(run, json_path.with_name(f"{json_path.stem}_{index}{json_path.suffix}")) for index, run in enumerate(runs)]
    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        results = list(
            pool.map(
                lambda job: _replay_one(checkout, job[0], job[1], env=env, drafts_only=job[0].name in drafts_only),
                jobs,
            )
        )
    worst = max((rc for rc, _ in results), default=0)
    if any(report is None for _, report in results):
        return worst or 1, None
    merged = {"runs": [entry for _, report in results for entry in (report or {}).get("runs") or []]}
    json_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return worst, merged


def fail_rows(report: dict[str, Any]) -> dict[FailKey, dict[str, Any]]:
    rows: dict[FailKey, dict[str, Any]] = {}
    for run in report.get("runs") or []:
        for row in run.get("rows") or []:
            if row.get("status") != "FAIL":
                continue
            key = (
                str(row.get("run_id") or run.get("run_id") or ""),
                str(row.get("track") or ""),
                str(row.get("stage") or ""),
                str(row.get("section") or ""),
                tuple(sorted(str(gate) for gate in row.get("gate_ids") or [])),
            )
            rows[key] = row
    return rows


def classify(
    branch: dict[FailKey, dict[str, Any]], base: dict[FailKey, dict[str, Any]]
) -> tuple[list[FailKey], list[FailKey], list[FailKey]]:
    """Split FAIL rows into (introduced by the branch, pre-existing on the base, fixed by the branch).

    One row can carry several gate ids (every gate the lane's replay failed). A branch row is
    pre-existing when each of its gate ids also fails on the base at the same run, track, stage and
    section, so a branch that fixes one of two co-failing gates does not turn the other into a new
    failure; a row with no gate id must match a base row exactly. A base row is fixed when some of
    its gate ids no longer fail at that place on the branch. Guard rows always block.
    """

    def _gates_at(rows: dict[FailKey, dict[str, Any]]) -> dict[tuple[str, str, str, str], set[str]]:
        at: dict[tuple[str, str, str, str], set[str]] = {}
        for key in rows:
            at.setdefault(key[:4], set()).update(key[4])
        return at

    base_at, branch_at = _gates_at(base), _gates_at(branch)

    def _covered(key: FailKey, other: dict[FailKey, dict[str, Any]], at: dict[tuple[str, str, str, str], set[str]]) -> bool:
        return key in other if not key[4] else set(key[4]) <= at.get(key[:4], set())

    introduced = sorted(key for key in branch if key[1] in ALWAYS_BLOCKING_TRACKS or not _covered(key, base, base_at))
    pre_existing = sorted(key for key in branch if key[1] not in ALWAYS_BLOCKING_TRACKS and _covered(key, base, base_at))
    fixed = sorted(key for key in base if not _covered(key, branch, branch_at))
    return introduced, pre_existing, fixed


@dataclass(frozen=True)
class Acknowledgment:
    """One acknowledged gate on one FAIL row: a new check that rightly fails an older saved draft."""

    run_id: str
    track: str
    stage: str
    section: str
    gate_id: str
    defect: str

    @property
    def place(self) -> Place:
        return (self.run_id, self.track, self.stage, self.section)

    @property
    def quote(self) -> str:
        """The draft words the defect line quotes (the first double-quoted span)."""
        parts = self.defect.split('"')
        return parts[1].strip() if len(parts) >= 3 else ""

    def describe(self) -> str:
        return f"{self.run_id} {self.track}/{self.stage} {self.section} [{self.gate_id}]"


def load_acknowledgments(repo_root: Path) -> tuple[list[Acknowledgment], list[str]]:
    """The acknowledged rows of ``ACK_LEDGER_REL`` and every reason the ledger is invalid (no file: none)."""
    path = repo_root / ACK_LEDGER_REL
    if not path.is_file():
        return [], []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"{ACK_LEDGER_REL} is not readable JSON: {exc}"]
    if not isinstance(doc, dict) or doc.get("schema") != ACK_SCHEMA or not isinstance(doc.get("acknowledgments"), list):
        return [], [f"{ACK_LEDGER_REL} must be an object with schema {ACK_SCHEMA!r} and an 'acknowledgments' list"]
    acks: list[Acknowledgment] = []
    errors: list[str] = []
    seen: set[tuple[str, ...]] = set()
    for index, entry in enumerate(doc["acknowledgments"]):
        values = {name: entry.get(name) if isinstance(entry, dict) else None for name in ACK_FIELDS}
        missing = [name for name, value in values.items() if not isinstance(value, str) or not value.strip()]
        if missing or (isinstance(entry, dict) and set(entry) - set(ACK_FIELDS)):
            extra = sorted(set(entry) - set(ACK_FIELDS)) if isinstance(entry, dict) else []
            errors.append(f"entry {index}: needs exactly {', '.join(ACK_FIELDS)} as non-empty strings (missing {missing}, extra {extra})")
            continue
        ack = Acknowledgment(**{name: str(value).strip() for name, value in values.items()})
        if ack.track in ALWAYS_BLOCKING_TRACKS:
            errors.append(f"entry {index}: {ack.describe()}: a {ack.track} row always blocks and cannot be acknowledged")
        elif len(ack.quote) < MIN_DEFECT_QUOTE_CHARS:
            errors.append(f"entry {index}: {ack.describe()}: the defect line must quote the draft's words in double quotes")
        elif (key := (*ack.place, ack.gate_id)) in seen:
            errors.append(f"entry {index}: {ack.describe()} is listed twice")
        else:
            seen.add(key)
            acks.append(ack)
    return acks, errors


def replayed_gates_at(report: Mapping[str, Any]) -> dict[Place, set[str]]:
    """Every gate id a replay produced at each place (any status), from the rows' ``replayed_gate_ids``."""
    at: dict[Place, set[str]] = {}
    for run in report.get("runs") or []:
        for row in run.get("rows") or []:
            ids = (row.get("detail") or {}).get("replayed_gate_ids") if isinstance(row.get("detail"), dict) else None
            if not isinstance(ids, list):
                continue
            place = (
                str(row.get("run_id") or run.get("run_id") or ""),
                str(row.get("track") or ""),
                str(row.get("stage") or ""),
                str(row.get("section") or ""),
            )
            at.setdefault(place, set()).update(str(gate) for gate in ids)
    return at


def base_defined_gate_ids(base_dir: Path, gate_ids: Iterable[str]) -> set[str] | None:
    """Which of ``gate_ids`` the base checkout's engine sources spell, or None when it has no engine source.

    The branch's harness copied onto the base (``HARNESS_PATHS``) is not the base's code and is skipped.
    """
    wanted = {gate for gate in gate_ids if gate}
    harness = tuple((base_dir / rel).resolve() for rel in HARNESS_PATHS)
    files = [
        path
        for root in ENGINE_SOURCE_ROOTS
        for path in (base_dir / root).rglob("*")
        if path.suffix in GATE_DEFINITION_SUFFIXES
        and path.is_file()
        and not any(path.resolve() == h or h in path.resolve().parents for h in harness)
    ]
    if not files:
        return None
    found: set[str] = set()
    for path in files:
        if not wanted - found:
            break
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        found.update(gate for gate in wanted - found if gate in text)
    return found


@dataclass(frozen=True)
class AcknowledgmentVerdict:
    acknowledged: list[tuple[FailKey, list[Acknowledgment]]]
    blocking: list[FailKey]
    refusals: dict[FailKey, list[str]]
    stale: list[Acknowledgment]
    unchecked: list[Acknowledgment]


def settle_acknowledgments(
    introduced: Sequence[FailKey],
    branch: Mapping[FailKey, Mapping[str, Any]],
    base: Mapping[FailKey, Mapping[str, Any]],
    acks: Sequence[Acknowledgment],
    *,
    replayed_runs: Iterable[str],
    base_replayed: Mapping[Place, set[str]] | None,
    base_defined: set[str] | None,
) -> AcknowledgmentVerdict:
    """Split the introduced rows into acknowledged and blocking, and find stale and unchecked entries.

    An introduced row is acknowledged when each gate id the base does not also fail at that place is
    acknowledged there, its replay origin is ``NEW_GATE_ORIGIN``, the base replay of that place
    produced no such gate, no base engine source spells it, and the entry's quote is in the row's
    reasons. Anything unproven blocks. An entry for a replayed run that matches no branch FAIL row is
    stale; an entry for a run this replay did not include is unchecked.
    """
    by_place: dict[Place, dict[str, Acknowledgment]] = {}
    for ack in acks:
        by_place.setdefault(ack.place, {})[ack.gate_id] = ack
    base_failing: dict[Place, set[str]] = {}
    for key in base:
        base_failing.setdefault(key[:4], set()).update(key[4])
    acknowledged: list[tuple[FailKey, list[Acknowledgment]]] = []
    blocking: list[FailKey] = []
    refusals: dict[FailKey, list[str]] = {}
    for key in introduced:
        row = branch[key]
        place, gates = key[:4], key[4]
        new_gates = [gate for gate in gates if gate not in base_failing.get(place, set())]
        if key[1] in ALWAYS_BLOCKING_TRACKS or not new_gates:
            blocking.append(key)
            continue
        detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
        origins = detail.get("gate_origins") if isinstance(detail.get("gate_origins"), dict) else {}
        reasons = " ".join(str(reason) for reason in row.get("reasons") or [])
        why: list[str] = []
        used: list[Acknowledgment] = []
        for gate in new_gates:
            ack = by_place.get(place, {}).get(gate)
            if ack is None:
                why.append(f"{gate} is not acknowledged")
                continue
            if origins.get(gate) != NEW_GATE_ORIGIN:
                why.append(f"{gate} has origin {origins.get(gate)!r}, not {NEW_GATE_ORIGIN!r}: only a check the saved run never had can be acknowledged")
            elif base_replayed is None or place not in base_replayed:
                why.append(f"{gate}: the base replay names no gate it ran at this place, so the base cannot be shown not to define it")
            elif gate in base_replayed[place]:
                why.append(f"{gate}: the base replay produced it here, so the base defines it")
            elif base_defined is None:
                why.append(f"{gate}: the base checkout's engine sources could not be read, so the base cannot be shown not to define it")
            elif gate in base_defined:
                why.append(f"{gate}: a base engine source spells it, so the base defines it")
            elif ack.quote not in reasons:
                why.append(f"{gate}: the acknowledged quote \"{ack.quote}\" is not in the row's failure reasons")
            else:
                used.append(ack)
        if why:
            blocking.append(key)
            if by_place.get(place):
                refusals[key] = why
        else:
            acknowledged.append((key, used))
    replayed = set(replayed_runs)
    failing_at: dict[Place, set[str]] = {}
    for key in branch:
        failing_at.setdefault(key[:4], set()).update(key[4])
    stale = [ack for ack in acks if ack.run_id in replayed and ack.gate_id not in failing_at.get(ack.place, set())]
    unchecked = [ack for ack in acks if ack.run_id not in replayed]
    return AcknowledgmentVerdict(acknowledged, blocking, refusals, stale, unchecked)


def report_ledger_problems(errors: Sequence[str], stale: Sequence[Acknowledgment], unchecked: Sequence[Acknowledgment]) -> bool:
    """Print the ledger's problems; True when any of them fails the stage."""
    for error in errors:
        print(f"{LOG_PREFIX} FAIL: invalid acknowledgment ledger: {error}", file=sys.stderr)
    if stale:
        print(f"{LOG_PREFIX} FAIL: acknowledgments that match no FAIL row on the branch (remove them) ({len(stale)}):", file=sys.stderr)
        for ack in stale:
            print(f"  {ack.describe()}", file=sys.stderr)
    if unchecked:
        print(f"{LOG_PREFIX} acknowledgments not checked: their run was not replayed ({len(unchecked)}):")
        for ack in unchecked:
            print(f"  {ack.describe()}")
    return bool(errors or stale)


@dataclass(frozen=True)
class CorrectedCheck:
    """One gate that refused a correct saved draft live and was corrected since."""

    run_id: str
    section: str
    gate_id: str
    draft_quote: str
    why_the_refusal_was_wrong: str
    still_refuses_test: str

    @property
    def key(self) -> FailKey:
        """The one FAIL row this entry can cover."""
        return (self.run_id, FLIP_TRACK, FLIP_STAGE, self.section, (f"{self.gate_id}:{FLIP_PASSES_NOW}",))

    def describe(self) -> str:
        return f"{self.run_id} {FLIP_TRACK}/{FLIP_STAGE} {self.section} [{self.gate_id}:{FLIP_PASSES_NOW}]"


def still_refuses_test_problem(repo_root: Path, reference: str) -> str:
    """Why ``path::test_name`` is not an existing, unskipped, asserting engine test ('' when it is)."""
    rel, _, name = reference.partition("::")
    if not rel.startswith(CORRECTION_TEST_ROOT) or ".." in Path(rel).parts or not name.startswith("test_") or not name.isidentifier():
        return f"still_refuses_test must be '{CORRECTION_TEST_ROOT}<file>.py::test_<name>', not {reference!r}"
    try:
        tree = ast.parse((repo_root / rel).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError) as exc:
        return f"the test file {rel} cannot be read: {exc}"
    found = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    if len(found) != 1:
        return f"{rel} defines no single test named {name}"
    module_marks = [
        node.value
        for node in tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and "pytestmark" in ast.dump(node)
    ]
    marks = " ".join(ast.dump(node) for node in [*found[0].decorator_list, *module_marks])
    if any(f"attr='{mark}'" in marks for mark in ("skip", "skipif", "xfail")):
        return f"{reference} is skipped or expected to fail, so it proves nothing"
    if not any(isinstance(node, ast.Assert) for node in ast.walk(found[0])):
        return f"{reference} asserts nothing"
    return ""


def load_corrected_checks(repo_root: Path) -> tuple[list[CorrectedCheck], list[str]]:
    """The entries of ``CORRECTION_LEDGER_REL`` and every reason the ledger is invalid (no file: none)."""
    path = repo_root / CORRECTION_LEDGER_REL
    if not path.is_file():
        return [], []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"{CORRECTION_LEDGER_REL} is not readable JSON: {exc}"]
    if not isinstance(doc, dict) or doc.get("schema") != CORRECTION_SCHEMA or not isinstance(doc.get("corrected_checks"), list):
        return [], [f"{CORRECTION_LEDGER_REL} must be an object with schema {CORRECTION_SCHEMA!r} and a 'corrected_checks' list"]
    entries: list[CorrectedCheck] = []
    errors: list[str] = []
    seen: set[FailKey] = set()
    for index, raw in enumerate(doc["corrected_checks"]):
        if (
            not isinstance(raw, dict)
            or set(raw) != set(CORRECTION_FIELDS)
            or not all(isinstance(value, str) and value.strip() for value in raw.values())
        ):
            errors.append(f"corrected check {index}: needs exactly {', '.join(CORRECTION_FIELDS)} as non-empty strings")
            continue
        entry = CorrectedCheck(**raw)
        names = (entry.run_id, entry.section, entry.gate_id)
        if any(NAME_FORBIDDEN_CHARS & set(name) or ".." in name for name in names):
            errors.append(f"corrected check {index}: run_id, section and gate_id must each be one exact name (no wildcard or list)")
        elif len(entry.draft_quote.strip()) < MIN_DEFECT_QUOTE_CHARS:
            errors.append(f"corrected check {index}: {entry.describe()}: draft_quote must quote at least {MIN_DEFECT_QUOTE_CHARS} characters")
        elif entry.key in seen:
            errors.append(f"corrected check {index}: {entry.describe()} is listed twice")
        elif problem := still_refuses_test_problem(repo_root, entry.still_refuses_test):
            errors.append(f"corrected check {index}: {entry.describe()}: {problem}")
        else:
            seen.add(entry.key)
            entries.append(entry)
    return entries, errors


def saved_draft_dir(run: Path, section: str) -> Path | None:
    """The attempt a flip row's section names, as ``SavedRun.lane_attempt_dirs`` and the runner label it."""
    lane, _, attempt = section.partition("@")
    real = run / "modular_r4" / "sections" / lane / "real"
    if attempt:
        return real / attempt if (real / attempt / "x2_gate_outputs.json").is_file() else None
    flat = run / "lanes" / lane
    if (flat / "x2_gate_outputs.json").is_file():
        return flat
    outputs = list(real.glob("*/x2_gate_outputs.json"))
    return max(outputs, key=lambda path: (path.stat().st_mtime_ns, path.parent.name)).parent if outputs else None


def draft_states(run: Path, section: str, quote: str) -> bool:
    """True when one text value of the saved parsed draft holds ``quote`` verbatim."""
    draft = saved_draft_dir(run, section)
    if draft is None:
        return False
    try:
        pending: list[Any] = [json.loads((draft / DRAFT_FILE).read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        return False
    while pending:
        value = pending.pop()
        if isinstance(value, str) and quote in value:
            return True
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return False


@dataclass(frozen=True)
class CorrectionVerdict:
    corrected: list[tuple[FailKey, CorrectedCheck]]
    blocking: list[FailKey]
    failures: list[str]
    unchecked: list[CorrectedCheck]


def settle_corrected_checks(
    blocking: Sequence[FailKey],
    branch: Mapping[FailKey, Mapping[str, Any]],
    entries: Sequence[CorrectedCheck],
    *,
    runs: Sequence[Path],
    replayed_gates: Mapping[Place, set[str]],
    defined: set[str] | None,
) -> CorrectionVerdict:
    """Take the proven corrections out of ``blocking``; an entry for a replayed run that proves less is a failure."""
    run_dirs = {run.name: run for run in runs}
    proven: dict[FailKey, CorrectedCheck] = {}
    failures: list[str] = []
    unchecked: list[CorrectedCheck] = []
    for entry in entries:
        run = run_dirs.get(entry.run_id)
        if run is None:
            unchecked.append(entry)
            continue
        ran = {
            gate for stage in SAVED_DRAFT_STAGES for gate in replayed_gates.get((entry.run_id, FLIP_TRACK, stage, entry.section), set())
        }
        why: list[str] = []
        if entry.key not in branch:
            why.append("matches no such verdict flip on the branch (remove it)")
        if entry.gate_id not in ran:
            why.append("the replay does not run this gate on this draft")
        if defined is None or entry.gate_id not in defined:
            why.append("no engine source defines this gate")
        if not draft_states(run, entry.section, entry.draft_quote):
            why.append(f'the quote "{entry.draft_quote}" is not in the saved draft')
        if why:
            failures.append(f"{entry.describe()}: {'; '.join(why)}")
        else:
            proven[entry.key] = entry
    corrected = [(key, proven[key]) for key in blocking if key in proven and key[1] not in ALWAYS_BLOCKING_TRACKS]
    accepted = {key for key, _ in corrected}
    return CorrectionVerdict(corrected, [key for key in blocking if key not in accepted], failures, unchecked)


def report_correction_problems(errors: Sequence[str], verdict: CorrectionVerdict) -> bool:
    """Print the corrected-check ledger's problems; True when any of them fails the stage."""
    for error in errors:
        print(f"{LOG_PREFIX} FAIL: invalid corrected-check ledger: {error}", file=sys.stderr)
    for failure in verdict.failures:
        print(f"{LOG_PREFIX} FAIL: corrected check not proven: {failure}", file=sys.stderr)
    for entry in verdict.unchecked:
        print(f"{LOG_PREFIX} corrected check not replayed (its run is not in this replay): {entry.describe()}")
    return bool(errors or verdict.failures)


@dataclass(frozen=True)
class WithdrawnResult:
    """One saved bullet that states a result the operator has since taken away from its role."""

    run_id: str
    section: str
    gate_id: str
    bullet_id: str
    metric_id: str
    draft_quote: str
    ruling: str

    @property
    def key(self) -> FailKey:
        return (self.run_id, WITHDRAWN_TRACK, WITHDRAWN_STAGE, self.section, (self.gate_id,))

    @property
    def refusal(self) -> str:
        """How the check names this bullet, and no other, in the row's reason."""
        return f"['{self.bullet_id}:invalid_metric_outcome_ids']"

    def describe(self) -> str:
        return f"{self.run_id} {self.section} [{self.gate_id}] {self.bullet_id}/{self.metric_id}"


def load_withdrawn_results(repo_root: Path) -> tuple[list[WithdrawnResult], list[str]]:
    """The entries of ``WITHDRAWN_LEDGER_REL`` and every reason the ledger is invalid (no file: none)."""
    path = repo_root / WITHDRAWN_LEDGER_REL
    if not path.is_file():
        return [], []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"{WITHDRAWN_LEDGER_REL} is not readable JSON: {exc}"]
    if not isinstance(doc, dict) or doc.get("schema") != WITHDRAWN_SCHEMA or not isinstance(doc.get("withdrawn_results"), list):
        return [], [f"{WITHDRAWN_LEDGER_REL} must be an object with schema {WITHDRAWN_SCHEMA!r} and a 'withdrawn_results' list"]
    entries: list[WithdrawnResult] = []
    errors: list[str] = []
    for index, raw in enumerate(doc["withdrawn_results"]):
        if (
            not isinstance(raw, dict)
            or set(raw) != set(WITHDRAWN_FIELDS)
            or not all(isinstance(value, str) and value.strip() for value in raw.values())
        ):
            errors.append(f"entry {index}: needs exactly {', '.join(WITHDRAWN_FIELDS)} as non-empty strings")
            continue
        entry = WithdrawnResult(**raw)
        names = (entry.run_id, entry.section, entry.gate_id, entry.bullet_id, entry.metric_id)
        if any(set(name) & set("*?, []") for name in names):
            errors.append(f"entry {index}: every id must be one exact name (no wildcard or list)")
        elif len(entry.draft_quote) < MIN_DEFECT_QUOTE_CHARS:
            errors.append(f"entry {index}: {entry.describe()}: draft_quote must quote at least {MIN_DEFECT_QUOTE_CHARS} characters")
        elif not entry.ruling.startswith(WITHDRAWN_RULING_PREFIX):
            errors.append(f"entry {index}: {entry.describe()}: ruling must state the operator's ruling and its date")
        elif any(entry.key == other.key for other in entries):
            errors.append(f"entry {index}: {entry.describe()}: this row is listed twice")
        else:
            entries.append(entry)
    return entries, errors


def career_metric(checkout: Path, metric_id: str) -> tuple[dict[str, Any], bool] | None:
    """The metric's career record and whether the checkout approves it, or None unless one file holds it."""
    found: list[tuple[dict[str, Any], bool]] = []
    for path in sorted(checkout.glob(CAREER_BUNDLE_GLOB)):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        node = (doc.get("metric_outcome_nodes") or {}).get(metric_id)
        if isinstance(node, dict):
            found.append((node, node.get("approved") is True and metric_id in (doc.get("approved_metric_outcome_ids") or {})))
    return found[0] if len(found) == 1 else None


def bullet_states_only(run: Path, section: str, entry: WithdrawnResult) -> bool:
    """True when the saved bullet states the quote and every metric it binds is the withdrawn one."""
    draft = saved_draft_dir(run, section)
    if draft is None:
        return False
    try:
        pending: list[Any] = [json.loads((draft / DRAFT_FILE).read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        return False
    stated = False
    bound: set[str] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if value.get("bullet_id") == entry.bullet_id:
                stated = stated or entry.draft_quote in str(value.get("bullet_text") or "")
                bound.update(str(metric) for metric in value.get("metric_outcome_ids") or [])
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return stated and bound == {entry.metric_id}


@dataclass(frozen=True)
class WithdrawnVerdict:
    accepted: list[tuple[FailKey, WithdrawnResult]]
    blocking: list[FailKey]
    refusals: dict[FailKey, list[str]]
    stale: list[WithdrawnResult]
    unchecked: list[WithdrawnResult]


def settle_withdrawn_results(
    blocking: Sequence[FailKey],
    branch: Mapping[FailKey, Mapping[str, Any]],
    entries: Sequence[WithdrawnResult],
    *,
    runs: Sequence[Path],
    repo_root: Path,
    base_approved: set[str],
) -> WithdrawnVerdict:
    """Take the rows proven to state a withdrawn result out of ``blocking``; anything unproven blocks."""
    run_dirs = {run.name: run for run in runs}
    by_key = {entry.key: entry for entry in entries}
    accepted: list[tuple[FailKey, WithdrawnResult]] = []
    still: list[FailKey] = []
    refusals: dict[FailKey, list[str]] = {}
    for key in blocking:
        entry = by_key.get(key)
        if entry is None or key[1] in ALWAYS_BLOCKING_TRACKS:
            still.append(key)
            continue
        reasons = [str(reason) for reason in branch[key].get("reasons") or []]
        run = run_dirs.get(entry.run_id)
        record = career_metric(repo_root, entry.metric_id)
        why: list[str] = []
        if len(reasons) != 1 or not reasons[0].rstrip().endswith(entry.refusal):
            why.append(f"the row does not refuse {entry.bullet_id} alone for its metric")
        if run is None or not bullet_states_only(run, entry.section, entry):
            why.append("the saved bullet does not state the quote and bind this metric alone")
        if record is None or record[1] or record[0].get("approved") is not False or record[0].get("quarantine_reason") != entry.ruling:
            why.append("the branch's career facts do not hold this metric back under that ruling")
        if entry.metric_id not in base_approved:
            why.append("the base's career facts did not approve this metric")
        if why:
            still.append(key)
            refusals[key] = why
        else:
            accepted.append((key, entry))
    failing_at: dict[Place, set[str]] = {}
    for key in branch:
        failing_at.setdefault(key[:4], set()).update(key[4])
    stale = [e for e in entries if e.run_id in run_dirs and e.gate_id not in failing_at.get(e.key[:4], set())]
    return WithdrawnVerdict(accepted, still, refusals, stale, [e for e in entries if e.run_id not in run_dirs])


def report_withdrawn_problems(errors: Sequence[str], verdict: WithdrawnVerdict) -> bool:
    """Print the withdrawn-result ledger's problems; True when any of them fails the stage."""
    for error in errors:
        print(f"{LOG_PREFIX} FAIL: invalid withdrawn-result ledger: {error}", file=sys.stderr)
    for entry in verdict.stale:
        print(f"{LOG_PREFIX} FAIL: withdrawn result matches no FAIL row on the branch (remove it): {entry.describe()}", file=sys.stderr)
    for entry in verdict.unchecked:
        print(f"{LOG_PREFIX} withdrawn result not replayed (its run is not in this replay): {entry.describe()}")
    return bool(errors or verdict.stale)


@dataclass(frozen=True)
class OldLimitHeadline:
    """One saved headline written to the limits the operator has since changed."""

    run_id: str
    saved_headline: str
    gate_ids: frozenset[str]

    def describe(self) -> str:
        return f'{self.run_id} "{self.saved_headline}"'


@dataclass(frozen=True)
class ChangedLimits:
    """The ledger: the operator's ruling, the limits on both sides of it, and the headlines it reaches."""

    ruling: str = ""
    old: Mapping[str, int] | None = None
    new: Mapping[str, int] | None = None
    headlines: tuple[OldLimitHeadline, ...] = ()


def _headline_limit_gate(gate_id: str) -> bool:
    return gate_id in HEADLINE_LIMIT_GATE_IDS or gate_id.startswith(HEADLINE_LIMIT_DRIFT_PREFIXES)


def _limits(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == set(HEADLINE_LIMIT_NAMES) and all(type(v) is int and v > 0 for v in value.values())


def load_changed_limits(repo_root: Path) -> tuple[ChangedLimits, list[str]]:
    """``CHANGED_LIMIT_LEDGER_REL`` and every reason it is invalid (no file: no headline is excepted)."""
    path = repo_root / CHANGED_LIMIT_LEDGER_REL
    if not path.is_file():
        return ChangedLimits(), []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return ChangedLimits(), [f"{CHANGED_LIMIT_LEDGER_REL} is not readable JSON: {exc}"]
    if not isinstance(doc, dict) or doc.get("schema") != CHANGED_LIMIT_SCHEMA or not isinstance(doc.get("saved_headlines"), list):
        return ChangedLimits(), [f"{CHANGED_LIMIT_LEDGER_REL} must be an object with schema {CHANGED_LIMIT_SCHEMA!r} and a 'saved_headlines' list"]
    errors: list[str] = []
    ruling, old, new = str(doc.get("ruling") or ""), doc.get("old_limits"), doc.get("new_limits")
    if not ruling.startswith(WITHDRAWN_RULING_PREFIX):
        errors.append("ruling must state the operator's ruling and its date")
    if not _limits(old) or not _limits(new) or old == new:
        errors.append(f"old_limits and new_limits must each give {', '.join(HEADLINE_LIMIT_NAMES)} and must differ")
    entries: list[OldLimitHeadline] = []
    for index, raw in enumerate(doc["saved_headlines"]):
        if not isinstance(raw, dict) or set(raw) != set(CHANGED_LIMIT_FIELDS):
            errors.append(f"headline {index}: needs exactly {', '.join(CHANGED_LIMIT_FIELDS)}")
            continue
        run_id, headline, gates = raw["run_id"], raw["saved_headline"], raw["gate_ids"]
        if not isinstance(run_id, str) or not run_id.strip() or set(run_id) & NAME_FORBIDDEN_CHARS:
            errors.append(f"headline {index}: run_id must be one exact name (no wildcard or list)")
        elif not isinstance(headline, str) or len(headline) < MIN_DEFECT_QUOTE_CHARS:
            errors.append(f"headline {index}: {run_id}: saved_headline must be the whole saved headline")
        elif not isinstance(gates, list) or not gates or not all(isinstance(g, str) and _headline_limit_gate(g) for g in gates):
            errors.append(f"headline {index}: {run_id}: gate_ids may name only checks of a headline's length and shape")
        elif any(entry.run_id == run_id for entry in entries):
            errors.append(f"headline {index}: {run_id} is listed twice")
        else:
            entries.append(OldLimitHeadline(run_id, headline, frozenset(gates)))
    return (ChangedLimits(), errors) if errors else (ChangedLimits(ruling, old, new, tuple(entries)), [])


def headline_limits(checkout: Path) -> dict[str, int] | None:
    """The headline limits a checkout defines as whole numbers, or None unless each is defined once."""
    found: dict[str, list[int]] = {name: [] for name in HEADLINE_LIMIT_NAMES}
    for rel in HEADLINE_LIMIT_SOURCES:
        try:
            tree = ast.parse((checkout / rel).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            return None
        for node in tree.body:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
            value = getattr(node, "value", None)
            for target in targets:
                if isinstance(target, ast.Name) and target.id in found and isinstance(value, ast.Constant) and type(value.value) is int:
                    found[target.id].append(value.value)
    return {name: values[0] for name, values in found.items()} if all(len(v) == 1 for v in found.values()) else None


def saved_headline(run: Path) -> str:
    """The headline line the replay checks: the lane's final one, else its parsed draft's ("" for neither)."""
    draft = saved_draft_dir(run, CHANGED_LIMIT_SECTION)
    if draft is None:
        return ""
    for name, wrapper in (("l2_output.json", None), (DRAFT_FILE, "parsed")):
        try:
            doc = json.loads((draft / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return ""
        doc = doc.get(wrapper) if wrapper and isinstance(doc, dict) else doc
        line = str(doc.get("headline_line") or "").strip() if isinstance(doc, dict) else ""
        if line:
            return line
    return ""


def keeps_limits(headline: str, limits: Mapping[str, int]) -> bool:
    words = len([word for word in headline.split() if word != "|"])
    return (
        len(headline.split(" | ")) == limits["HEADLINE_SEGMENT_COUNT"]
        and limits["HEADLINE_WORD_MIN"] <= words <= limits["HEADLINE_WORD_MAX"]
        and len(headline) <= limits["HEADLINE_MAX_CHARS"]
    )


@dataclass(frozen=True)
class ChangedLimitVerdict:
    accepted: list[tuple[FailKey, OldLimitHeadline]]
    blocking: list[FailKey]
    refusals: dict[FailKey, list[str]]
    stale: list[OldLimitHeadline]
    unchecked: list[OldLimitHeadline]


def settle_changed_limits(
    blocking: Sequence[FailKey],
    branch: Iterable[FailKey],
    base: Iterable[FailKey],
    ledger: ChangedLimits,
    *,
    runs: Sequence[Path],
    branch_limits: Mapping[str, int] | None,
    base_limits: Mapping[str, int] | None,
) -> ChangedLimitVerdict:
    """Take the rows proven to be an old headline meeting new limits out of ``blocking``; the rest block."""
    run_dirs = {run.name: run for run in runs}
    entries = {entry.run_id: entry for entry in ledger.headlines}
    base_failing: dict[Place, set[str]] = {}
    for key in base:
        base_failing.setdefault(key[:4], set()).update(key[4])
    accepted: list[tuple[FailKey, OldLimitHeadline]] = []
    still: list[FailKey] = []
    refusals: dict[FailKey, list[str]] = {}
    for key in blocking:
        entry = entries.get(key[0])
        if entry is None or key[1] != WITHDRAWN_TRACK or key[2] not in CHANGED_LIMIT_STAGES or key[3] != CHANGED_LIMIT_SECTION:
            still.append(key)
            continue
        why: list[str] = []
        new_gates = set(key[4]) - base_failing.get(key[:4], set())
        if not new_gates or new_gates - entry.gate_ids:
            why.append(f"not a listed length or shape check: {', '.join(sorted(new_gates - entry.gate_ids)) or 'no gate named'}")
        if base_limits != ledger.old or branch_limits != ledger.new:
            why.append("the base and the branch do not define the ledger's old and new headline limits")
        run = run_dirs.get(entry.run_id)
        if run is None or saved_headline(run) != entry.saved_headline:
            why.append("the saved headline is not the one quoted")
        elif not keeps_limits(entry.saved_headline, ledger.old or {}) or keeps_limits(entry.saved_headline, ledger.new or {}):
            why.append("the saved headline does not keep the old limits and break the new ones")
        if why:
            still.append(key)
            refusals[key] = why
        else:
            accepted.append((key, entry))
    failing: dict[str, set[str]] = {}
    for key in branch:
        if key[1] == WITHDRAWN_TRACK and key[2] in CHANGED_LIMIT_STAGES and key[3] == CHANGED_LIMIT_SECTION:
            failing.setdefault(key[0], set()).update(key[4])
    stale = [e for e in ledger.headlines if e.run_id in run_dirs and not e.gate_ids <= failing.get(e.run_id, set())]
    return ChangedLimitVerdict(accepted, still, refusals, stale, [e for e in ledger.headlines if e.run_id not in run_dirs])


def report_changed_limit_problems(errors: Sequence[str], verdict: ChangedLimitVerdict) -> bool:
    """Print the changed-limit ledger's problems; True when any of them fails the stage."""
    for error in errors:
        print(f"{LOG_PREFIX} FAIL: invalid changed-headline-limit ledger: {error}", file=sys.stderr)
    for entry in verdict.stale:
        print(f"{LOG_PREFIX} FAIL: old-limit headline lists a check that does not fail on the branch (remove it): {entry.describe()}", file=sys.stderr)
    for entry in verdict.unchecked:
        print(f"{LOG_PREFIX} old-limit headline not replayed (its run is not in this replay): {entry.describe()}")
    return bool(errors or verdict.stale)


def materialize_base(repo_root: Path, commit: str, dest: Path) -> bool:
    """Check ``commit`` out at ``dest`` (detached) and copy the branch's harness onto it."""
    proc = _git(repo_root, "worktree", "add", "--detach", str(dest), commit)
    if proc.returncode != 0:
        print(f"{LOG_PREFIX} could not check out the base {commit[:10]}: {proc.stderr.strip()}", file=sys.stderr)
        return False
    for rel in HARNESS_PATHS:
        src, dst = repo_root / rel, dest / rel
        if dst.is_dir():
            shutil.rmtree(dst)
        elif dst.exists():
            dst.unlink()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, dst)
    seed_graph_projection(repo_root, dest)
    return True


def seed_graph_projection(repo_root: Path, dest: Path) -> Path | None:
    """Copy the main checkout's graph projection (else the branch's) into the base checkout."""
    target = dest / GRAPH_PROJECTION_REL
    for source_root in dict.fromkeys([main_checkout_root(repo_root), repo_root]):
        source = source_root / GRAPH_PROJECTION_REL
        if source.is_file() and not source.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            return source
    print(f"{LOG_PREFIX} no graph projection to seed the base with; its replay will fail closed", file=sys.stderr)
    return None


def prepare_projection(checkout: Path, scratch: Path, label: str) -> dict[str, str] | None:
    """Environment for ``checkout``'s replays so they read a projection current for its own code.

    Returns ``{}`` when the checkout's projection passes the live validation, the projection override
    when it did not and a fresh deterministic rebuild (offline, into scratch) does, and None when no
    current projection can be had (the caller fails closed).
    """
    argv = [sys.executable, str(checkout / RUNNER), "--projection-status"]
    try:
        status = subprocess.run(
            argv, cwd=checkout, shell=False, capture_output=True, text=True, timeout=PROJECTION_CHECK_TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        print(f"{LOG_PREFIX} {label}: the projection check timed out after {PROJECTION_CHECK_TIMEOUT_S}s", file=sys.stderr)
        return None
    message = (status.stdout.strip().splitlines() or [status.stderr.strip()[-300:]])[-1]
    if status.returncode == 0:
        print(f"{LOG_PREFIX} {label}: {message}")
        return {}
    print(f"{LOG_PREFIX} {label}: {message}; rebuilding it from this side's ledger and materializer")
    target = scratch / f"{label}_projection" / "augmented_skills_graph.sqlite"
    offline = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    try:
        build = subprocess.run(
            [sys.executable, str(checkout / RUNNER), "--materialize-projection", str(target)],
            cwd=checkout,
            shell=False,
            capture_output=True,
            text=True,
            timeout=PROJECTION_BUILD_TIMEOUT_S,
            env=offline,
        )
    except subprocess.TimeoutExpired:
        print(f"{LOG_PREFIX} FAIL (fail closed): {label} projection rebuild timed out after {PROJECTION_BUILD_TIMEOUT_S}s", file=sys.stderr)
        return None
    if build.returncode != 0 or not target.is_file():
        tail = (build.stdout + build.stderr).strip()[-400:]
        print(
            f"{LOG_PREFIX} FAIL (fail closed): the {label} side's skills graph projection is not current and the "
            f"rebuild failed (exit {build.returncode}): {tail}",
            file=sys.stderr,
        )
        return None
    print(f"{LOG_PREFIX} {label}: projection rebuilt at {target}")
    return {PROJECTION_ENV: str(target)}


def remove_base(repo_root: Path, dest: Path) -> None:
    """Remove the gate's own temporary base worktree (it carries the copied harness, so it is never clean)."""
    _git(repo_root, "worktree", "remove", "--force", str(dest))
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    _git(repo_root, "worktree", "prune")


def _describe(key: FailKey, row: dict[str, Any]) -> str:
    run_id, track, stage, section, gates = key
    reasons = row.get("reasons") or []
    reason = str(reasons[0])[:160] if reasons else ""
    return f"  {run_id} {track}/{stage} {section} [{','.join(gates)}] {reason}"


def _print_rows(title: str, keys: list[FailKey], rows: dict[FailKey, dict[str, Any]], *, stream: Any) -> None:
    if keys:
        print(f"{LOG_PREFIX} {title} ({len(keys)}):", file=stream)
        for key in keys:
            print(_describe(key, rows[key]), file=stream)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-root", default=".", help="checkout to replay (default: current directory)")
    parser.add_argument("--all", action="store_true", help="run even when the branch does not change resume code")
    args = parser.parse_args(list(argv) if argv is not None else None)
    repo_root = Path(args.repo_root).resolve()

    if not args.all:
        paths = changed_paths(repo_root)
        if not applies(paths, repo_root):
            print(
                f"{LOG_PREFIX} NOT_APPLICABLE: the branch changes nothing under "
                + " or ".join(APPLIES_TO_PREFIXES)
                + f" and no module the engine imports ({len(paths)} changed path(s)); pass --all to run anyway"
            )
            return 0

    started = time.perf_counter()
    runs, source = discover_run_dirs(repo_root)
    draft_runs = [run for run in discover_rejected_draft_runs(repo_root) if run not in runs] if runs else []
    if not runs:
        print(
            f"{LOG_PREFIX} FAIL (fail closed): no finished, live-authorized saved run with an allocation bundle "
            f"was found ({source}). Set {RUN_DIRS_ENV} to one or more full_resume_<id> run directories.",
            file=sys.stderr,
        )
        return EXIT_NO_SAVED_RUNS
    print(f"{LOG_PREFIX} {len(runs)} saved run(s) from {source}, plus {len(draft_runs)} drafts-only")
    drafts_only = frozenset(run.name for run in draft_runs)
    all_runs = [*runs, *draft_runs]

    with tempfile.TemporaryDirectory(prefix="resume_preflight_gate_") as scratch_name:
        scratch = Path(scratch_name)
        branch_env = prepare_projection(repo_root, scratch, "branch")
        if branch_env is None:
            return 1
        rc, branch_report = run_preflight(repo_root, all_runs, scratch / "branch.json", env=branch_env, drafts_only=drafts_only)
        if branch_report is None:
            print(f"{LOG_PREFIX} FAIL (fail closed): the branch replay wrote no report (exit {rc})", file=sys.stderr)
            return 1
        branch_fails = fail_rows(branch_report)
        acks, ledger_errors = load_acknowledgments(repo_root)
        replayed_runs = [run.name for run in all_runs]
        corrections, correction_errors = load_corrected_checks(repo_root)
        withdrawn, withdrawn_errors = load_withdrawn_results(repo_root)
        changed, changed_errors = load_changed_limits(repo_root)

        def settle_corrections(blocking: Sequence[FailKey]) -> CorrectionVerdict:
            return settle_corrected_checks(
                blocking,
                branch_fails,
                corrections,
                runs=all_runs,
                replayed_gates=replayed_gates_at(branch_report),
                defined=base_defined_gate_ids(repo_root, {entry.gate_id for entry in corrections}) if corrections else set(),
            )

        if not branch_fails:
            if rc != 0:
                print(f"{LOG_PREFIX} FAIL (fail closed): the replay exited {rc} with no FAIL row", file=sys.stderr)
                return 1
            empty = settle_acknowledgments(
                [], {}, {}, acks, replayed_runs=replayed_runs, base_replayed=None, base_defined=None
            )
            ledger_failed = report_ledger_problems(ledger_errors, empty.stale, empty.unchecked)
            ledger_failed = report_correction_problems(correction_errors, settle_corrections([])) or ledger_failed
            none_failed = settle_withdrawn_results([], {}, withdrawn, runs=all_runs, repo_root=repo_root, base_approved=set())
            ledger_failed = report_withdrawn_problems(withdrawn_errors, none_failed) or ledger_failed
            no_old = settle_changed_limits([], [], [], changed, runs=all_runs, branch_limits=None, base_limits=None)
            if report_changed_limit_problems(changed_errors, no_old) or ledger_failed:
                return 1
            print(f"{LOG_PREFIX} PASS: no FAIL row on {len(all_runs)} run(s) ({time.perf_counter() - started:.0f}s)")
            return 0

        commit = base_commit(repo_root)
        if commit is None:
            _print_rows("FAIL rows with no base commit to compare", sorted(branch_fails), branch_fails, stream=sys.stderr)
            return 1
        failing_ids = {key[0] for key in branch_fails}
        base_runs = [run for run in all_runs if run.name in failing_ids]
        base_dir = scratch / "base"
        try:
            if not materialize_base(repo_root, commit, base_dir):
                return 1
            base_env = prepare_projection(base_dir, scratch, "base")
            if base_env is None:
                return 1
            base_rc, base_report = run_preflight(
                base_dir, base_runs, scratch / "base.json", env=base_env, drafts_only=drafts_only
            )
            base_defined = base_defined_gate_ids(base_dir, {ack.gate_id for ack in acks}) if acks else set()
            base_records = {entry.metric_id: career_metric(base_dir, entry.metric_id) for entry in withdrawn}
            base_limits = headline_limits(base_dir)
        finally:
            remove_base(repo_root, base_dir)
        if base_report is None:
            print(
                f"{LOG_PREFIX} FAIL (fail closed): the base {commit[:10]} replay wrote no report (exit {base_rc}), "
                "so the branch's FAIL rows cannot be told apart from pre-existing ones",
                file=sys.stderr,
            )
            _print_rows("FAIL rows on the branch", sorted(branch_fails), branch_fails, stream=sys.stderr)
            return 1

    base_fails = fail_rows(base_report)
    introduced, pre_existing, fixed = classify(branch_fails, base_fails)
    verdict = settle_acknowledgments(
        introduced,
        branch_fails,
        base_fails,
        acks,
        replayed_runs=replayed_runs,
        base_replayed=replayed_gates_at(base_report),
        base_defined=base_defined,
    )
    _print_rows(f"pre-existing on base {commit[:10]}, not blocking", pre_existing, branch_fails, stream=sys.stdout)
    _print_rows("fixed by this branch", fixed, base_fails, stream=sys.stdout)
    if verdict.acknowledged:
        print(
            f"{LOG_PREFIX} acknowledged, not blocking: a new check catches a saved-draft defect "
            f"({len(verdict.acknowledged)}; {ACK_LEDGER_REL}):"
        )
        for key, used in verdict.acknowledged:
            print(_describe(key, branch_fails[key]))
            for ack in used:
                print(f"      {ack.gate_id}: {ack.defect}")
    settled = settle_corrections(verdict.blocking)
    if settled.corrected:
        print(
            f"{LOG_PREFIX} corrected check, not blocking: the old check refused a correct saved draft "
            f"({len(settled.corrected)}; {CORRECTION_LEDGER_REL}):"
        )
        for key, entry in settled.corrected:
            print(_describe(key, branch_fails[key]))
            print(f'      "{entry.draft_quote}": {entry.why_the_refusal_was_wrong} (still refuses: {entry.still_refuses_test})')
    ledger_failed = report_ledger_problems(ledger_errors, verdict.stale, verdict.unchecked)
    ledger_failed = report_correction_problems(correction_errors, settled) or ledger_failed
    final = settle_withdrawn_results(
        settled.blocking,
        branch_fails,
        withdrawn,
        runs=all_runs,
        repo_root=repo_root,
        base_approved={metric for metric, record in base_records.items() if record is not None and record[1]},
    )
    if final.accepted:
        print(
            f"{LOG_PREFIX} withdrawn result, not blocking: the check rightly refuses a saved draft that states a "
            f"result the operator has since withdrawn ({len(final.accepted)}; {WITHDRAWN_LEDGER_REL}):"
        )
        for key, entry in final.accepted:
            print(_describe(key, branch_fails[key]))
            print(f'      "{entry.draft_quote}": {entry.ruling}')
    ledger_failed = report_withdrawn_problems(withdrawn_errors, final) or ledger_failed
    limits = settle_changed_limits(
        final.blocking,
        branch_fails,
        base_fails,
        changed,
        runs=all_runs,
        branch_limits=headline_limits(repo_root),
        base_limits=base_limits,
    )
    if limits.accepted:
        print(
            f"{LOG_PREFIX} changed headline limits, not blocking: a saved headline was written to the old limits "
            f"({len(limits.accepted)}; {CHANGED_LIMIT_LEDGER_REL}): {changed.ruling}"
        )
        for key, entry in limits.accepted:
            print(_describe(key, branch_fails[key]))
            print(f'      "{entry.saved_headline}"')
    ledger_failed = report_changed_limit_problems(changed_errors, limits) or ledger_failed
    if limits.blocking:
        _print_rows(
            f"FAIL: introduced by this branch (base {commit[:10]} passes them)", limits.blocking, branch_fails, stream=sys.stderr
        )
        for key in limits.blocking:
            for why in [*verdict.refusals.get(key, []), *final.refusals.get(key, []), *limits.refusals.get(key, [])]:
                print(f"{LOG_PREFIX}   not acknowledgeable: {key[0]} {key[3]}: {why}", file=sys.stderr)
        return 1
    if ledger_failed:
        return 1
    print(
        f"{LOG_PREFIX} PASS: the branch introduces no unacknowledged FAIL row against base {commit[:10]} on "
        f"{len(all_runs)} run(s) ({time.perf_counter() - started:.0f}s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
