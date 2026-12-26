"""Owner-started assurance run: slow machine-state checks and a full test run, with no model in the path.

Start it from Terminal, never from a chat session (the receipt records the parent processes, so a start from a
session is visible):

    .venv/bin/python tools/assurance_run.py                 # state run: secrets scan, explorer gate, graph audit
    .venv/bin/python tools/assurance_run.py --suite         # every tracked test file, in shards
    .venv/bin/python tools/assurance_run.py --suite --resume   # continue the same commit after an interruption

What it judges. Every child runs code from a pinned copy: a local clone of one commit inside the run's work folder.
The secrets scan and the test shards are commit-bound. The explorer gate and the graph audit also read live machine
state: the state run copies this machine's graph database into the pinned copy first, and the receipt names that
input with its fingerprint. The suite never reads the live database: it builds one from the pinned commit's facts.

What a child can do. Every child runs under `tools/bounded_child_rule.py`: no network, no write outside the run's
work folder, no read of the live source folders (a child that lost its path fails instead of importing live code).
If the rule cannot be applied the check is NOT_CHECKED and its child does not run. A child that fails with a
refusal in its output ends the run BLOCKED, naming the child.

Locks. The run takes its own lock under the receipts folder with zero wait. It never takes the governed merge lock
(`<git dir>/governed_merge_queue.lock`) nor the readiness lease (`heavy_gate.lock`): it only reads their holder
records, without the mutex, and stands aside. A state run refuses to start (BLOCKED) while a merge or a readiness
gate is in flight; a suite run pauses before each shard until they finish.

Ceilings. State run 1,020 s hard (preparation 60, secrets 120, explorer 60, graph audit 660). Suite 10,800 s hard:
no shard starts after it and a running shard is cut at it. A suite that did not start every shard is INCOMPLETE and
carries no completion date; `--resume` skips the shards that finished for the same commit.

Every check is reported as RUN, NOT_RUN or NOT_CHECKED. Exit code: 0 all run and passed, 1 a check failed,
2 BLOCKED, 3 NOT_CHECKED or INCOMPLETE (a suite with shards left is INCOMPLETE even when a shard that ran
failed; the failures so far are listed), 130 interrupted. Only a run in which every check ran moves the
`latest_<mode>_run.json` pointer; anything else is written as `last_attempt_<mode>_run.json`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from contextlib import closing, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.atomic_concurrency import exclusive_sentinel_lock  # noqa: E402
from tools.bounded_child_rule import ChildRuleUnavailable, denial_evidence, run_ruled_pinned  # noqa: E402
from tools.bounded_execution import DEADLINE_ENV, describe_host_load, host_load_snapshot  # noqa: E402

RECEIPT_SCHEMA = "urn:agents:assurance-run-receipt:1.0.0"
SHARD_SCHEMA = "urn:agents:assurance-run-shard:1.0.0"

STATE_RUN_CEILING_S = 1020.0
SUITE_CEILING_S = 10800.0
PREP_CAP_S = 60.0
SECRETS_CAP_S = 120.0
EXPLORER_CAP_S = 60.0
GRAPH_AUDIT_CAP_S = 660.0
GRAPH_BUILD_CAP_S = 300.0
PROBE_CAP_S = 120.0
SHARD_CAP_S = 1500.0
MIN_START_BUDGET_S = 30.0
DEFAULT_SHARD_SIZE = 25
DEFAULT_WORKERS = 2
MERGE_POLL_S = 15.0

OWN_LOCK_NAME = "assurance_run.mutex"
# Locks a governed merge takes (tools/pr_governance_core/merge_lock.py, tools/bounded_execution.HostGateLease).
# This script reads the holder records beside them and never opens the lock files themselves.
MERGE_LOCK_NAME = "governed_merge_queue.lock"
MERGE_META_NAME = "governed_merge_queue.json"
READINESS_LEASE_LOCK_NAME = "heavy_gate.lock"
READINESS_LEASE_META_NAME = "heavy_gate.json"
HOST_GATE_DIR_ENV = "AG_HOST_GATE_DIR"
AGENTS_GATE_DIR_NAME = "agents"

# The twelve source folders of a checkout; a pinned child may not read them in any live checkout.
SOURCE_FOLDERS: tuple[str, ...] = (
    "agents", "apps_eval", "apps_model_telemetry", "apps_research", "outreach_engine", "resume_engine",
    "resume_graph_engine", "infrastructure", "ops_scripts", "scripts", "tools", "tests",
)
# Same lead order as tools/verify_main_readiness.STAGE_SOURCE_ROOTS (a test holds the two equal).
STAGE_SOURCE_ROOTS: tuple[str, ...] = ("resume_graph_engine/src", "outreach_engine/src", ".")
PROBE_PACKAGES: tuple[str, ...] = ("tools", "agents", "apps_rg", "outreach_engine")
GRAPH_DB_RELPATH = "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
# Inputs of the graph audit that are git-ignored on this machine, so no pinned commit can supply them.
LIVE_UNTRACKED_INPUT_GLOBS: tuple[str, ...] = ("data/qrels/*.json",)
TEST_FILE_RE = re.compile(r"(^|/)test_[^/]*\.py$")

RAN_RUN, RAN_NOT_RUN, RAN_NOT_CHECKED = "RUN", "NOT_RUN", "NOT_CHECKED"
EXIT_CODES = {"PASS": 0, "FAIL": 1, "BLOCKED": 2, "NOT_CHECKED": 3, "INCOMPLETE": 3}


class RunBlocked(RuntimeError):
    """The run cannot start or continue for a reason outside the checks themselves."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _git(repo: Path, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, shell=False, timeout=timeout, check=False
    )


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def resolve_git_common_dir(repo_root: Path) -> Path:
    proc = _git(repo_root, "rev-parse", "--git-common-dir", timeout=30.0)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RunBlocked(f"{repo_root} is not a git checkout: {proc.stderr.strip()[:200]}")
    common = Path(proc.stdout.strip())
    return (common if common.is_absolute() else repo_root / common).resolve()


def host_gate_dir() -> Path:
    """Where this repository's readiness lease lives; computed, never created."""
    raw = os.environ.get(HOST_GATE_DIR_ENV, "").strip()
    base = Path(raw).expanduser() if raw else Path.home() / ".cache" / "antigravity" / "host_gate"
    return base / AGENTS_GATE_DIR_NAME


def merge_lock_paths(git_common_dir: Path, gate_dir: Path | None = None) -> dict[str, Path]:
    gate = host_gate_dir() if gate_dir is None else gate_dir
    return {"governed_merge_lock": git_common_dir / MERGE_LOCK_NAME, "readiness_lease_lock": gate / READINESS_LEASE_LOCK_NAME}


def merge_activity(git_common_dir: Path, gate_dir: Path | None = None) -> str | None:
    """Who is merging or running a readiness gate right now, read from the holder records only (no lock taken)."""
    meta = _read_json(git_common_dir / MERGE_META_NAME)
    if isinstance(meta, dict):
        pid = meta.get("holder_pid")
        if isinstance(pid, int) and pid != os.getpid() and _pid_alive(pid):
            return f"a governed merge of '{meta.get('branch', '?')}' is in flight (PID {pid})"
    gate = host_gate_dir() if gate_dir is None else gate_dir
    lease = _read_json(gate / READINESS_LEASE_META_NAME)
    if isinstance(lease, dict) and lease.get("state") == "held":
        pid = lease.get("pid")
        if isinstance(pid, int) and pid != os.getpid() and _pid_alive(pid):
            return f"a readiness gate '{lease.get('name', '?')}' is in flight (PID {pid} in {lease.get('cwd', '?')})"
    return None


def describe_launch() -> dict[str, Any]:
    """This process and its ancestors, so a receipt shows whether Terminal or a session started the run."""
    chain: list[dict[str, Any]] = []
    pid = os.getppid()
    for _ in range(5):
        if pid <= 1:
            break
        try:
            proc = subprocess.run(
                ["/bin/ps", "-o", "ppid=,command=", "-p", str(pid)], capture_output=True, text=True, shell=False,
                timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            break
        parts = proc.stdout.strip().split(None, 1)
        if proc.returncode != 0 or not parts or not parts[0].isdigit():
            break
        chain.append({"pid": pid, "command": (parts[1] if len(parts) > 1 else "")[:200]})
        pid = int(parts[0])
    return {
        "pid": os.getpid(), "stdin_is_terminal": bool(sys.stdin and sys.stdin.isatty()), "ancestors": chain,
        "script": str(Path(__file__).resolve()), "script_sha256": _sha256_file(Path(__file__).resolve()),
        "python": sys.executable, "model_calls_in_this_script": 0,
    }


PINNED_SITE_DIR_NAME = "pinned_site"
_SITECUSTOMIZE = '''"""Written by tools/assurance_run.py for children of a pinned copy.

The shared interpreter carries an editable-install finder and path entries that resolve this repository's packages
to the live checkout. A pinned child must never follow them: with pytest's importlib mode the finder is asked
directly, and it would answer with the live checkout. They are removed here, after the interpreter's own site
setup, so only the pinned copy's sources (first on PYTHONPATH) can supply those packages.
"""
import os
import sys

_LIVE = {live!r}
_KEEP = {keep!r}


def _is_live(entry):
    if "__editable__" in entry:
        return True
    real = os.path.realpath(entry) if entry else ""
    if any(real == k or real.startswith(k + os.sep) for k in _KEEP):
        return False
    return any(real == root or real.startswith(root + os.sep) for root in _LIVE)


sys.meta_path[:] = [f for f in sys.meta_path if "__editable__" not in str(getattr(f, "__module__", ""))]
sys.path_hooks[:] = [h for h in sys.path_hooks if "_Editable" not in str(getattr(h, "__qualname__", ""))]
sys.path[:] = [entry for entry in sys.path if not _is_live(entry)]
sys.path_importer_cache.clear()
'''


def write_pinned_site(work: Path, clone: Path, live_checkouts: Sequence[Path]) -> Path:
    """Write the `sitecustomize` a pinned child loads at start; returns its folder (inside the run's work folder)."""
    site_dir = work / PINNED_SITE_DIR_NAME
    site_dir.mkdir(parents=True, exist_ok=True)
    live = sorted({os.path.realpath(root) for root in live_checkouts})
    # The interpreter's own folder may sit inside a live checkout (`.venv`); it and the work folder stay importable.
    keep = sorted({os.path.realpath(sys.prefix), os.path.realpath(work), os.path.realpath(clone)})
    (site_dir / "sitecustomize.py").write_text(_SITECUSTOMIZE.format(live=live, keep=keep), encoding="utf-8")
    return site_dir


def pinned_env(clone: Path) -> dict[str, str]:
    """The gate's source-path environment for the pinned copy: its sources lead PYTHONPATH."""
    env = dict(os.environ)
    lead = [str((clone / rel).resolve()) for rel in STAGE_SOURCE_ROOTS if (clone / rel).is_dir()]
    site_dir = clone.parent / PINNED_SITE_DIR_NAME
    if (site_dir / "sitecustomize.py").is_file():
        lead.insert(0, str(site_dir.resolve()))
    env["PYTHONPATH"] = os.pathsep.join(lead)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for name in ("AG_HOST_GATE_LEASE_ID", "AG_HOST_GATE_HOLDER_PID"):
        env.pop(name, None)
    return env


def live_source_roots(*checkouts: Path) -> list[Path]:
    seen: list[Path] = []
    for checkout in checkouts:
        for name in SOURCE_FOLDERS:
            folder = (checkout / name).resolve()
            if folder.is_dir() and folder not in seen:
                seen.append(folder)
    return seen


def make_pinned_copy(git_common_dir: Path, commit: str, clone: Path) -> None:
    """Clone `commit` into `clone` without touching the source repository (objects are borrowed read-only)."""
    proc = subprocess.run(
        ["git", "clone", "--quiet", "--shared", "--no-checkout", str(git_common_dir), str(clone)],
        capture_output=True, text=True, shell=False, timeout=PREP_CAP_S, check=False,
    )
    if proc.returncode != 0:
        raise RunBlocked(f"pinned copy: clone failed: {proc.stderr.strip()[-300:]}")
    proc = _git(clone, "-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", commit, timeout=PREP_CAP_S)
    if proc.returncode != 0:
        raise RunBlocked(f"pinned copy: checkout of {commit} failed: {proc.stderr.strip()[-300:]}")
    head = _git(clone, "rev-parse", "HEAD", timeout=30.0).stdout.strip()
    if head != commit:
        raise RunBlocked(f"pinned copy is at {head}, not {commit}")
    # `.local` is a tracked link that points outside the checkout. Inside the pinned copy it becomes a real folder,
    # so the graph audit's own lock and receipts land in the run's work folder and nowhere else.
    local = clone / ".local"
    if local.is_symlink():
        local.unlink()
    local.mkdir(exist_ok=True)


def copy_live_graph_db(live_db: Path, clone: Path) -> dict[str, Any]:
    """Copy the live graph database into the pinned copy through a read-only connection; returns what was read."""
    if not live_db.is_file():
        return {"path": str(live_db), "present": False}
    dest = clone / GRAPH_DB_RELPATH
    dest.parent.mkdir(parents=True, exist_ok=True)
    stat = live_db.stat()
    with closing(sqlite3.connect(f"file:{live_db}?mode=ro", uri=True, timeout=15.0)) as src:
        with closing(sqlite3.connect(str(dest))) as dst:
            src.backup(dst)
    return {
        "path": str(live_db), "present": True, "bytes": stat.st_size,
        "modified_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sha256": _sha256_file(live_db), "read_as": "a copy inside the pinned copy, taken through a read-only connection",
    }


def copy_live_untracked_inputs(primary_root: Path, clone: Path) -> list[dict[str, Any]]:
    """Copy the live inputs the graph audit reads that no commit holds (git-ignored label-pool files) into the pinned
    copy. A file the pinned commit tracks is never replaced: the commit's version is the one judged."""
    copied: list[dict[str, Any]] = []
    for pattern in LIVE_UNTRACKED_INPUT_GLOBS:
        for src in sorted(primary_root.glob(pattern)):
            rel = src.relative_to(primary_root)
            dest = clone / rel
            if not src.is_file() or dest.exists():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            copied.append({"path": str(src), "sha256": _sha256_file(src), "bytes": src.stat().st_size,
                           "read_as": f"a copy at {rel} inside the pinned copy"})
    return copied


def _clip(text: str, limit: int = 1500) -> str:
    return (text or "").strip()[-limit:]


# tools/lint_secrets.py takes its scanning rules from the core-governance plugin installed on this machine unless
# this variable is "1"; then it uses the scanner the commit itself holds (tools/_standalone_security_purity.py).
SECRETS_STANDALONE_ENV = "CORE_GOVERNANCE_FORCE_STANDALONE"


def secrets_scan_env() -> dict[str, str]:
    """Extra environment of the secrets scan: the pinned commit's own scanner, never the machine's plugin copy.

    The scan is recorded as bound to the commit. With the plugin's rules the same commit would pass or fail
    with whatever that file holds on the day, and the receipt would not name it.
    """
    return {SECRETS_STANDALONE_ENV: "1"}


def run_check(
    check_id: str, argv: list[str], *, cap_s: float, deadline: float, clone: Path, work: Path,
    deny_read_roots: Sequence[Path], reads_live_state: bool, live_inputs: Sequence[str] = (),
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run one child under the rule and say what happened: RUN (with a result), NOT_RUN or NOT_CHECKED."""
    row: dict[str, Any] = {
        "id": check_id, "child": " ".join(argv[1:4]), "argv": argv, "cap_s": cap_s, "ran": RAN_NOT_RUN, "result": None,
        "reason": "", "duration_s": 0.0, "commit_bound": not reads_live_state, "reads_live_state": reads_live_state,
        "live_inputs": list(live_inputs), "rule": "no_network_no_outside_writes + live source reads denied",
    }
    remaining = deadline - time.time()
    if remaining < MIN_START_BUDGET_S:
        row["reason"] = f"hard ceiling reached before '{check_id}' could start ({max(0.0, remaining):.0f}s left)"
        return row
    started = time.monotonic()
    try:
        done = (runner or run_ruled_pinned)(
            argv, timeout=min(cap_s, remaining), cwd=clone, write_root=work, deny_read_roots=deny_read_roots,
            env={**pinned_env(clone), **(extra_env or {})},
        )
    except ChildRuleUnavailable as exc:
        row.update(ran=RAN_NOT_CHECKED, reason=f"child rule unavailable, '{check_id}' was not run: {exc}")
        return row
    row["duration_s"] = round(time.monotonic() - started, 2)
    row["ran"] = RAN_RUN
    row["exit_code"] = done.returncode
    row["stdout_tail"], row["stderr_tail"] = _clip(done.stdout), _clip(done.stderr)
    if getattr(done, "timed_out", False):
        row.update(result="TIMEOUT", reason=f"'{check_id}' was cut at its {min(cap_s, remaining):.0f}s limit")
    elif done.returncode == 0:
        row["result"] = "PASS"
    else:
        refused = denial_evidence(done)
        if refused:
            row.update(
                result="BLOCKED", denial_evidence=refused,
                reason=f"child '{check_id}' ({row['child']}) was stopped by the child rule: {refused[-1]}",
            )
        else:
            row.update(result="FAIL", reason=f"'{check_id}' exited {done.returncode}")
    return row


def overall_status(rows: Sequence[dict[str, Any]], *, blocked_reason: str = "") -> str:
    if blocked_reason or any(r.get("result") == "BLOCKED" for r in rows):
        return "BLOCKED"
    if any(r.get("ran") == RAN_RUN and r.get("result") not in ("PASS", None) for r in rows):
        return "FAIL"
    if any(r.get("ran") == RAN_NOT_CHECKED for r in rows):
        return "NOT_CHECKED"
    if any(r.get("ran") != RAN_RUN for r in rows):
        return "INCOMPLETE"
    return "PASS"


def _tally(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    return {
        "run": sum(1 for r in rows if r.get("ran") == RAN_RUN),
        "not_run": sum(1 for r in rows if r.get("ran") == RAN_NOT_RUN),
        "not_checked": sum(1 for r in rows if r.get("ran") == RAN_NOT_CHECKED),
    }


def _graph_audit_detail(row: dict[str, Any], stdout: str) -> None:
    start = stdout.find("{")
    if start < 0:
        return
    with suppress(ValueError):
        doc = json.loads(stdout[start:])
        if isinstance(doc, dict):
            row["audit_overall_status"] = doc.get("overall_status") or doc.get("status")
            row["audit_checks"] = [
                {"id": c.get("id"), "status": c.get("status"), "duration_s": c.get("duration_s")}
                for c in doc.get("checks", []) if isinstance(c, dict)
            ]


class Run:
    """Shared setup of both modes: folders, own lock, pinned copy, deadline, receipt skeleton."""

    def __init__(self, args: argparse.Namespace, *, mode: str, ceiling_s: float) -> None:
        self.args, self.mode, self.ceiling_s = args, mode, ceiling_s
        self.started_epoch = time.time()
        self.deadline = self.started_epoch + ceiling_s
        self.started_utc = _utc_now()
        self.run_id = f"{mode}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
        self.repo_root = Path(args.repo_root).resolve()
        self.git_common_dir = resolve_git_common_dir(self.repo_root)
        self.primary_root = self.git_common_dir.parent if self.git_common_dir.name == ".git" else self.repo_root
        receipts = args.receipts_dir or (self.primary_root / ".local" / "assurance_run")
        self.receipts_dir = Path(receipts).expanduser().resolve()
        self.receipts_dir.mkdir(parents=True, exist_ok=True)
        self.work = self.receipts_dir / "work" / self.run_id
        self.clone = self.work / "clone"
        proc = _git(self.repo_root, "rev-parse", "--verify", f"{args.commit}^{{commit}}", timeout=30.0)
        if proc.returncode != 0:
            raise RunBlocked(f"commit '{args.commit}' not found in {self.repo_root}")
        self.commit = proc.stdout.strip()
        self.own_lock_path = self.receipts_dir / OWN_LOCK_NAME
        self.deny_read_roots = live_source_roots(self.primary_root, self.repo_root)
        self.load_start = host_load_snapshot()
        self.gate_dir = host_gate_dir()

    def receipt(self, rows: Sequence[dict[str, Any]], *, blocked_reason: str = "", extra: dict[str, Any] | None = None) -> dict[str, Any]:
        merge_locks = merge_lock_paths(self.git_common_dir, self.gate_dir)
        status = overall_status(rows, blocked_reason=blocked_reason)
        doc: dict[str, Any] = {
            "schema": RECEIPT_SCHEMA, "mode": self.mode, "run_id": self.run_id, "status": status,
            "blocked_reason": blocked_reason, "started_at_utc": self.started_utc, "finished_at_utc": _utc_now(),
            "duration_s": round(time.time() - self.started_epoch, 1), "hard_ceiling_s": self.ceiling_s,
            "commit": {"sha": self.commit, "asked_for": self.args.commit, "repo_root": str(self.repo_root),
                       "judged_as": "a local clone of this commit inside the run's work folder"},
            "launch": describe_launch(),
            "locks": {
                "own_lock": str(self.own_lock_path),
                "merge_locks_never_taken": {k: str(v) for k, v in merge_locks.items()},
                "own_lock_is_a_merge_lock": self.own_lock_path in set(merge_locks.values()),
            },
            "host_load_start": describe_host_load(self.load_start),
            "host_load_end": describe_host_load(host_load_snapshot()),
            "tally": _tally(rows), "checks": list(rows),
        }
        doc.update(extra or {})
        return doc

    def prepare_pinned_copy(self) -> float:
        t0 = time.monotonic()
        self.work.mkdir(parents=True, exist_ok=True)
        make_pinned_copy(self.git_common_dir, self.commit, self.clone)
        write_pinned_site(self.work, self.clone, [self.primary_root, self.repo_root])
        return round(time.monotonic() - t0, 2)

    def cleanup(self) -> None:
        if not self.args.keep_work:
            shutil.rmtree(self.work, ignore_errors=True)
            with suppress(OSError):
                (self.receipts_dir / "work").rmdir()


def _blocked_rows(ids: Sequence[str], reason: str) -> list[dict[str, Any]]:
    return [{"id": cid, "ran": RAN_NOT_RUN, "result": None, "reason": reason} for cid in ids]


STATE_CHECK_IDS: tuple[str, ...] = ("secrets_scan", "explorer_gate", "graph_audit")


def run_state(run: Run) -> dict[str, Any]:
    """Default mode. Cheap checks first, so the long graph audit is the one a tight ceiling cuts."""
    busy = merge_activity(run.git_common_dir, run.gate_dir)
    if busy:
        reason = f"not started: {busy}; start again when it has finished"
        return run.receipt(_blocked_rows(STATE_CHECK_IDS, reason), blocked_reason=reason)
    py = sys.executable
    rows: list[dict[str, Any]] = []
    prep: dict[str, Any] = {"cap_s": PREP_CAP_S}
    try:
        prep["pinned_copy_s"] = run.prepare_pinned_copy()
    except (RunBlocked, OSError, subprocess.TimeoutExpired) as exc:
        reason = f"pinned copy could not be made: {exc}"
        return run.receipt(_blocked_rows(STATE_CHECK_IDS, reason), blocked_reason=reason, extra={"preparation": prep})
    common = {"deadline": run.deadline, "clone": run.clone, "work": run.work, "deny_read_roots": run.deny_read_roots}
    # Secrets first: the pinned copy holds exactly the commit's tracked files until the database copy below.
    rows.append(run_check(
        "secrets_scan", [py, str(run.clone / "tools/lint_secrets.py"), "--all", "--repo-root", str(run.clone)],
        cap_s=SECRETS_CAP_S, reads_live_state=False, extra_env=secrets_scan_env(), **common,
    ))
    t0 = time.monotonic()
    live_db = Path(run.args.graph_db) if run.args.graph_db else run.primary_root / GRAPH_DB_RELPATH
    try:
        db_input = copy_live_graph_db(live_db, run.clone)
    except (OSError, sqlite3.Error) as exc:
        db_input = {"path": str(live_db), "present": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        untracked = copy_live_untracked_inputs(run.primary_root, run.clone)
    except OSError as exc:
        untracked = [{"path": "data/qrels", "error": f"{type(exc).__name__}: {exc}"}]
    prep["graph_db_copy_s"] = round(time.monotonic() - t0, 2)
    prep["total_s"] = round(prep["pinned_copy_s"] + prep["graph_db_copy_s"], 2)
    prep["within_cap"] = prep["total_s"] <= PREP_CAP_S
    live_inputs = [f"graph database {db_input['path']} (sha256 {str(db_input.get('sha256', 'absent'))[:16]})"]
    audit_inputs = [*live_inputs, *(f"untracked file {item['path']}" for item in untracked)]
    if not db_input.get("present"):
        reason = f"the live graph database could not be read ({db_input.get('error', 'file absent')})"
        for cid in ("explorer_gate", "graph_audit"):
            rows.append({"id": cid, "ran": RAN_NOT_RUN, "result": None, "reason": reason, "reads_live_state": True,
                         "commit_bound": False, "live_inputs": live_inputs})
    else:
        rows.append(run_check(
            "explorer_gate", [py, str(run.clone / "tools/verify_graph_explorer_gate.py")], cap_s=EXPLORER_CAP_S,
            reads_live_state=True,
            live_inputs=[*live_inputs, "the core-governance explorer gate module installed on this machine"], **common,
        ))
        audit = run_check(
            "graph_audit",
            [py, str(run.clone / "tools/run_graph_hygiene_full_audit.py"), "--repo-root", str(run.clone), "--json", "--quiet"],
            cap_s=GRAPH_AUDIT_CAP_S, reads_live_state=True, live_inputs=audit_inputs, **common,
        )
        latest = _read_json(run.clone / ".local/graph_hygiene/full_audit/latest.json")
        _graph_audit_detail(audit, json.dumps(latest) if isinstance(latest, dict) else "")
        rows.append(audit)
    return run.receipt(rows, extra={
        "preparation": prep, "live_state_inputs": {"graph_database": db_input, "untracked_files": untracked}})


# ----------------------------------------------------------------------------------------------------------------
# Suite mode
# ----------------------------------------------------------------------------------------------------------------

_PROBE_CODE = r"""
import importlib, json, subprocess, sys
names = sys.argv[1].split(",")
def where():
    out = {}
    for name in names:
        try:
            mod = importlib.import_module(name)
            paths = [getattr(mod, "__file__", None) or ""] + list(getattr(mod, "__path__", []))
            out[name] = next((p for p in paths if p), "")
        except Exception as exc:  # guardian: allow-broad-except -- the probe reports any import failure as a miss
            out[name] = "ERROR " + type(exc).__name__ + ": " + str(exc)[:160]
    return out
if len(sys.argv) > 2:
    print(json.dumps(where()))
else:
    child = subprocess.run([sys.executable, "-c", "SRC = " + repr(SRC) + "\nexec(SRC)", sys.argv[1], "child"],
                           capture_output=True, text=True, shell=False, timeout=90)
    try:
        spawned = json.loads(child.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        spawned = {n: "ERROR no output: " + child.stderr[-160:] for n in names}
    live_finders = [str(getattr(f, "__module__", "")) for f in sys.meta_path if "__editable__" in str(getattr(f, "__module__", ""))]
    print(json.dumps({"direct": where(), "spawned": spawned, "live_finders": live_finders}))
"""


def import_probe(run: Run, runner: Callable[..., subprocess.CompletedProcess[str]] | None = None) -> tuple[bool, str]:
    """Do the named packages load from the pinned copy, in a ruled child and in a child that child spawns?"""
    code = "SRC = " + repr(_PROBE_CODE) + "\nexec(SRC)"
    remaining = run.deadline - time.time()
    done = (runner or run_ruled_pinned)(
        [sys.executable, "-c", code, ",".join(PROBE_PACKAGES)], timeout=min(PROBE_CAP_S, max(1.0, remaining)),
        cwd=run.clone, write_root=run.work, deny_read_roots=run.deny_read_roots, env=pinned_env(run.clone),
    )
    try:
        doc = json.loads((done.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, f"import probe gave no answer (exit {done.returncode}): {_clip(done.stderr, 300)}"
    clone_real = os.path.realpath(run.clone)
    misses = [
        f"{who}:{name} -> {path}" for who in ("direct", "spawned") for name, path in (doc.get(who) or {}).items()
        if not os.path.realpath(path).startswith(clone_real + os.sep)
    ]
    if doc.get("live_finders"):
        misses.append(f"a finder that resolves to the live checkout is still installed: {doc['live_finders']}")
    if misses or set(doc.get("direct", {})) != set(PROBE_PACKAGES) or set(doc.get("spawned", {})) != set(PROBE_PACKAGES):
        return False, "packages did not load from the pinned copy: " + "; ".join(misses or ["probe answer incomplete"])
    return True, ""


def list_test_files(clone: Path) -> list[str]:
    proc = _git(clone, "ls-files", "-z", timeout=60.0)
    if proc.returncode != 0:
        raise RunBlocked(f"could not list tracked files: {proc.stderr.strip()[:200]}")
    return sorted(p for p in proc.stdout.split("\0") if p and TEST_FILE_RE.search(p))


def make_shards(files: Sequence[str], shard_size: int) -> list[list[str]]:
    size = max(1, int(shard_size))
    return [list(files[i:i + size]) for i in range(0, len(files), size)]


def shard_path(state_dir: Path, index: int) -> Path:
    return state_dir / f"shard_{index:04d}.json"


def finished_shards(state_dir: Path, commit: str, shards: Sequence[Sequence[str]]) -> dict[int, dict[str, Any]]:
    """Shards whose child ran to an end for this commit and this exact file list; anything else runs again."""
    done: dict[int, dict[str, Any]] = {}
    for index, files in enumerate(shards, start=1):
        doc = _read_json(shard_path(state_dir, index))
        if (isinstance(doc, dict) and doc.get("commit") == commit and doc.get("ran") == RAN_RUN
                and doc.get("files") == list(files)):
            done[index] = doc
    return done


def parse_junit(path: Path) -> dict[str, Any] | None:
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - written by our own pytest child inside the work folder
    except (OSError, ET.ParseError):
        return None
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    tally = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        for key in tally:
            with suppress(ValueError):
                tally[key] += int(suite.get(key, "0") or 0)
    failed: list[str] = []
    refused = 0
    for case in root.iter("testcase"):
        bad = [child for child in case if child.tag in ("failure", "error")]
        if not bad:
            continue
        failed.append(f"{case.get('classname', '')}::{case.get('name', '')}")
        text = " ".join(f"{b.get('message', '')} {b.text or ''}" for b in bad)
        if "Operation not permitted" in text or "nodename nor servname provided" in text:
            refused += 1
    return {**tally, "failed_tests": failed[:50], "failed_tests_total": len(failed), "tests_refused_by_child_rule": refused}


def run_shard(run: Run, index: int, files: Sequence[str], state_dir: Path,
              runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
              stop: threading.Event | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "schema": SHARD_SCHEMA, "id": f"shard_{index:04d}", "index": index, "commit": run.commit, "run_id": run.run_id,
        "files": list(files), "file_count": len(files), "ran": RAN_NOT_RUN, "result": None, "reason": "",
        "duration_s": 0.0, "commit_bound": True, "reads_live_state": False,
    }
    remaining = run.deadline - time.time()
    if remaining < MIN_START_BUDGET_S:
        row["reason"] = f"hard ceiling of {run.ceiling_s:.0f}s reached; shard not started"
        return row
    try:
        ok, why = import_probe(run, runner)
        if not ok:
            row["reason"] = f"import probe: {why}"
            return row
        junit = run.work / "junit" / f"shard_{index:04d}.xml"
        junit.parent.mkdir(parents=True, exist_ok=True)
        argv = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--timeout=180",
                f"--junitxml={junit}", *files]
        started = time.monotonic()
        remaining = run.deadline - time.time()
        done = (runner or run_ruled_pinned)(
            argv, timeout=min(SHARD_CAP_S, max(1.0, remaining)), cwd=run.clone, write_root=run.work,
            deny_read_roots=run.deny_read_roots, env=pinned_env(run.clone),
        )
    except ChildRuleUnavailable as exc:
        row.update(ran=RAN_NOT_CHECKED, reason=f"child rule unavailable, shard was not run: {exc}")
        return row
    row["duration_s"] = round(time.monotonic() - started, 2)
    if stop is not None and stop.is_set():
        # The run was interrupted and this child was killed with it: no result is kept, so a resume runs it again.
        row["reason"] = "interrupted before this shard finished"
        return row
    row.update(ran=RAN_RUN, exit_code=done.returncode, finished_at_utc=_utc_now())
    tallies = parse_junit(junit)
    if tallies is not None:
        row.update(tallies)
    if getattr(done, "timed_out", False):
        row.update(result="TIMEOUT", reason="shard cut at its time limit")
    elif done.returncode == 0:
        row["result"] = "PASS"
    elif done.returncode == 5:
        row.update(result="PASS", reason="no tests collected in this shard")
    else:
        row.update(result="FAIL", reason=f"pytest exited {done.returncode}", stdout_tail=_clip(done.stdout, 3000),
                   stderr_tail=_clip(done.stderr, 800))
    _atomic_write_json(shard_path(state_dir, index), row)
    return row


def build_graph_db(run: Run, runner: Callable[..., subprocess.CompletedProcess[str]] | None = None) -> dict[str, Any]:
    """Build the graph database from the pinned commit's tracked facts, inside the pinned copy, under the rule."""
    rge = run.clone / "resume_graph_engine"
    code = (
        "from pathlib import Path; "
        "from apps_rg.fact_inventory.skills_graph.materializer import materialize_augmented_skills_graph_sqlite; "
        f"rge = Path({str(rge)!r}); "
        "res = materialize_augmented_skills_graph_sqlite(repo_root=rge, "
        "db_path=rge / 'artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite'); "
        "print('built', str(res.get('canonical_graph_digest', ''))[:16])"
    )
    return run_check(
        "graph_db_build", [sys.executable, "-c", code], cap_s=GRAPH_BUILD_CAP_S, deadline=run.deadline, clone=run.clone,
        work=run.work, deny_read_roots=run.deny_read_roots, reads_live_state=False, runner=runner,
    )


def _kill_started_children() -> None:
    """Kill the process groups of this process's direct children (each ruled child leads its own group)."""
    try:
        proc = subprocess.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True, shell=False,
                              timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return
    me = os.getpid()
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == str(me) and parts[0].isdigit():
            with suppress(OSError):
                os.killpg(int(parts[0]), signal.SIGKILL)


def run_suite(run: Run, runner: Callable[..., subprocess.CompletedProcess[str]] | None = None) -> dict[str, Any]:
    args = run.args
    state_dir = run.receipts_dir / "suite" / run.commit
    prep: dict[str, Any] = {}
    try:
        prep["pinned_copy_s"] = run.prepare_pinned_copy()
        files = list_test_files(run.clone)
    except (RunBlocked, OSError, subprocess.TimeoutExpired) as exc:
        reason = f"pinned copy could not be made: {exc}"
        return run.receipt([], blocked_reason=reason, extra={"preparation": prep})
    plan = _read_json(state_dir / "plan.json") if args.resume else None
    resumed = isinstance(plan, dict) and plan.get("commit") == run.commit and plan.get("files") == files
    if not resumed:
        # A fresh start for this commit: earlier shard results are dropped so they cannot be mistaken for this run's.
        shutil.rmtree(state_dir, ignore_errors=True)
        plan = {"commit": run.commit, "shard_size": max(1, int(args.shard_size)), "files": files,
                "created_at_utc": _utc_now()}
        _atomic_write_json(state_dir / "plan.json", plan)
    shards = make_shards(files, int(plan["shard_size"]))
    already = finished_shards(state_dir, run.commit, shards) if resumed else {}
    pending = [i for i in range(1, len(shards) + 1) if i not in already]
    if args.max_shards is not None:
        allowed = pending[: max(0, int(args.max_shards))]
    else:
        allowed = list(pending)

    prep_rows: list[dict[str, Any]] = []
    if allowed and not args.skip_graph_build:
        prep_rows.append(build_graph_db(run, runner))

    results: dict[int, dict[str, Any]] = dict(already)
    lock = threading.Lock()
    queue = list(allowed)
    stop = threading.Event()
    paused = {"seconds": 0.0}

    def worker() -> None:
        while not stop.is_set():
            with lock:
                if not queue:
                    return
                index = queue.pop(0)
            while not stop.is_set() and time.time() < run.deadline - MIN_START_BUDGET_S:
                busy = merge_activity(run.git_common_dir, run.gate_dir)
                if not busy:
                    break
                print(f"[assurance] standing aside before shard {index}: {busy}", flush=True)
                stop.wait(MERGE_POLL_S)
                with lock:
                    paused["seconds"] += MERGE_POLL_S
            if stop.is_set():
                return
            row = run_shard(run, index, shards[index - 1], state_dir, runner, stop)
            with lock:
                results[index] = row
                done_now = sum(1 for r in results.values() if r.get("ran") == RAN_RUN)
            print(f"[assurance] shard {index}/{len(shards)} {row['ran']} {row.get('result') or ''} "
                  f"{row.get('duration_s', 0)}s ({done_now}/{len(shards)} finished) {row.get('reason', '')}", flush=True)

    invocation_started = time.monotonic()
    threads = [threading.Thread(target=worker, name=f"shard-worker-{n}", daemon=True)
               for n in range(max(1, min(int(args.workers), len(queue) or 1)))]
    interrupted = False
    try:
        for thread in threads:
            thread.start()
        while any(thread.is_alive() for thread in threads):
            for thread in threads:
                thread.join(timeout=0.5)
    except KeyboardInterrupt:
        interrupted = True
        stop.set()
        _kill_started_children()
        for thread in threads:
            thread.join(timeout=20)
    invocation_s = round(time.monotonic() - invocation_started, 1)

    rows: list[dict[str, Any]] = list(prep_rows)
    for index in range(1, len(shards) + 1):
        row = results.get(index)
        if row is None or (interrupted and row.get("ran") != RAN_RUN):
            why = ("interrupted before this shard finished" if interrupted
                   else "not started in this invocation (--max-shards)" if index in pending and index not in allowed
                   else "not started")
            row = {"id": f"shard_{index:04d}", "index": index, "file_count": len(shards[index - 1]), "ran": RAN_NOT_RUN,
                   "result": None, "reason": why}
        elif index in already:
            row = {**row, "carried_from_run": row.get("run_id"), "resumed": True}
        rows.append(row)

    ran_now = [results[i] for i in allowed if results.get(i, {}).get("ran") == RAN_RUN]
    files_now = sum(int(r.get("file_count", 0)) for r in ran_now)
    shard_rows = [r for r in rows if str(r.get("id", "")).startswith("shard_")]
    left = sum(int(r.get("file_count", 0)) for r in shard_rows if r.get("ran") != RAN_RUN)
    rate: dict[str, Any] = {"files_run_this_invocation": files_now, "wall_seconds_this_invocation": invocation_s,
                            "workers": len(threads), "paused_for_merges_s": paused["seconds"]}
    if files_now and invocation_s > 0:
        per_file = invocation_s / files_now
        rate.update(wall_seconds_per_file=round(per_file, 2),
                    projected_wall_seconds_for_all_files=round(per_file * len(files)),
                    projected_wall_seconds_for_files_left=round(per_file * left),
                    basis="measured on the shards of this invocation only; a projection, not a measurement of the whole suite")
    all_ran = all(r.get("ran") == RAN_RUN for r in shard_rows)
    extra = {
        "preparation": prep, "suite": {
            "state_dir": str(state_dir), "test_files": len(files), "shards": len(shards), "shard_size": plan["shard_size"],
            "resumed": bool(resumed), "shards_carried_from_earlier_runs": sorted(already),
            "shards_started_this_invocation": allowed, "next_shard": next((r["index"] for r in shard_rows if r.get("ran") != RAN_RUN), None),
            "interrupted": interrupted, "rate": rate,
            "tests": sum(int(r.get("tests", 0) or 0) for r in shard_rows),
            "failures": sum(int(r.get("failures", 0) or 0) + int(r.get("errors", 0) or 0) for r in shard_rows),
            "tests_refused_by_child_rule": sum(int(r.get("tests_refused_by_child_rule", 0) or 0) for r in shard_rows),
        },
        # Only a run in which every shard ran carries a completion date; a truncated run cannot reset a freshness line.
        "completed_at_utc": _utc_now() if all_ran else None,
    }
    doc = run.receipt(rows, extra=extra)
    doc["suite"]["failed_so_far"] = [r["id"] for r in rows if r.get("ran") == RAN_RUN and r.get("result") != "PASS"]
    # A run that did not start every shard is INCOMPLETE whatever the shards that ran said: its failures are listed,
    # but it is never a finished verdict on the commit.
    if (interrupted or not all_ran) and doc["status"] in ("PASS", "FAIL"):
        doc["status"] = "INCOMPLETE"
    doc["interrupted"] = interrupted
    _atomic_write_json(state_dir / "receipt.json", doc)
    return doc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Owner-started assurance run (state run by default, --suite for all tests).")
    parser.add_argument("--suite", action="store_true", help="Run every tracked test file in shards instead of the state run.")
    parser.add_argument("--resume", action="store_true", help="Suite: skip shards already finished for the same commit.")
    parser.add_argument("--receipts-dir", type=Path, default=None,
                        help="Folder for receipts, the run's own lock and its work folder (default <primary>/.local/assurance_run).")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Checkout whose repository is judged.")
    parser.add_argument("--commit", default="HEAD", help="Commit to pin (default HEAD of --repo-root).")
    parser.add_argument("--graph-db", type=Path, default=None, help="State run: live graph database to read (default the primary's).")
    parser.add_argument("--shard-size", type=int, default=DEFAULT_SHARD_SIZE, help="Suite: test files per shard (fixed for a commit once planned).")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Suite: shards run at once.")
    parser.add_argument("--max-shards", type=int, default=None, help="Suite: start at most this many shards, then stop INCOMPLETE.")
    parser.add_argument("--skip-graph-build", action="store_true", help="Suite: do not build the graph database into the pinned copy.")
    parser.add_argument("--keep-work", action="store_true", help="Keep the run's work folder (pinned copy, temp files).")
    parser.add_argument("--json", action="store_true", help="Print the receipt as JSON.")
    return parser


def _print_summary(doc: dict[str, Any], receipt_path: Path) -> None:
    print(f"[assurance] {doc['mode']} run {doc['status']} in {doc['duration_s']}s (ceiling {doc['hard_ceiling_s']:.0f}s) "
          f"commit {doc['commit']['sha'][:10]}")
    if doc.get("blocked_reason"):
        print(f"[assurance] BLOCKED: {doc['blocked_reason']}")
    suite = doc["mode"] == "suite"
    for row in doc["checks"]:
        if suite and (row.get("ran") == RAN_NOT_RUN or (row.get("ran") == RAN_RUN and row.get("result") == "PASS")):
            continue
        live = " [reads live machine state]" if row.get("reads_live_state") else ""
        print(f"  - {row['id']}: {row['ran']} {row.get('result') or ''}{live} {row.get('reason', '')}".rstrip())
    tally = doc["tally"]
    if suite and tally["not_run"]:
        print(f"  - {tally['not_run']} shards not run; next shard {doc.get('suite', {}).get('next_shard')}; "
              "continue with --suite --resume")
    print(f"[assurance] run {tally['run']}, not run {tally['not_run']}, not checked {tally['not_checked']}; receipt {receipt_path}")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    mode = "suite" if args.suite else "state"
    try:
        run = Run(args, mode=mode, ceiling_s=SUITE_CEILING_S if args.suite else STATE_RUN_CEILING_S)
    except RunBlocked as exc:
        print(f"[assurance] BLOCKED: {exc}", file=sys.stderr)
        return EXIT_CODES["BLOCKED"]
    receipt_path = run.receipts_dir / ("suite_runs" if args.suite else "state_runs") / f"{run.run_id}.json"
    previous_deadline = os.environ.get(DEADLINE_ENV)
    previous_term = signal.getsignal(signal.SIGTERM) if threading.current_thread() is threading.main_thread() else None

    def _on_term(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    interrupted = False
    try:
        try:
            own_lock = exclusive_sentinel_lock(run.own_lock_path, timeout_sec=0.0, reentrant=False)
            own_lock.__enter__()
        except (BlockingIOError, TimeoutError):
            reason = f"another assurance run holds {run.own_lock_path}"
            doc = run.receipt(_blocked_rows(() if args.suite else STATE_CHECK_IDS, reason), blocked_reason=reason)
            _atomic_write_json(receipt_path, doc)
            _print_summary(doc, receipt_path)
            return EXIT_CODES["BLOCKED"]
        try:
            # We hold the only lock on this receipts folder, so any work folder left by a killed run is stale.
            for stale in (run.receipts_dir / "work").glob("*"):
                if stale != run.work and not args.keep_work:
                    shutil.rmtree(stale, ignore_errors=True)
            # Every child is clamped to this absolute deadline by run_bounded, whatever its own cap says.
            os.environ[DEADLINE_ENV] = f"{run.deadline:.3f}"
            if previous_term is not None:
                signal.signal(signal.SIGTERM, _on_term)
            try:
                doc = run_suite(run) if args.suite else run_state(run)
            except KeyboardInterrupt:
                interrupted = True
                _kill_started_children()
                reason = "interrupted before the run finished"
                doc = run.receipt(_blocked_rows(() if args.suite else STATE_CHECK_IDS, reason))
                doc["status"], doc["interrupted"] = "INCOMPLETE", True
            interrupted = interrupted or bool(doc.get("interrupted"))
            _atomic_write_json(receipt_path, doc)
            # Only a run in which every check ran may move the "latest" pointer a freshness line reads.
            every_check_ran = bool(doc["checks"]) and doc["tally"]["not_run"] == 0 and doc["tally"]["not_checked"] == 0
            pointer = f"latest_{mode}_run.json" if every_check_ran and not interrupted else f"last_attempt_{mode}_run.json"
            _atomic_write_json(run.receipts_dir / pointer, doc)
            run.cleanup()
        finally:
            own_lock.__exit__(None, None, None)
    finally:
        if previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)
        if previous_deadline is None:
            os.environ.pop(DEADLINE_ENV, None)
        else:
            os.environ[DEADLINE_ENV] = previous_deadline
    if args.json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        _print_summary(doc, receipt_path)
    if interrupted:
        return 130
    return EXIT_CODES.get(doc["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
