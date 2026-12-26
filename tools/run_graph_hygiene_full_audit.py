#!/usr/bin/env python3
"""Shared read-only 8-check Graph Hygiene & Retrieval Full-Audit Runner.

Single execution engine shared by:
1. Agent Graph Hygiene Workbench UI (`app_full_audit_start` -> `--producer button`)
2. Candidate Graph & QRELS Sidecar Agent (`agents_graph_retrieval_qrels_agent.md` -> `--producer agent`)

Enforces strict producer file isolation under `.local/graph_hygiene/`:
- `button` writes `.local/graph_hygiene/full_audit/{progress,latest,hygiene_audit}.json`
- `agent` writes `.local/graph_hygiene/latest_agent_audit.json` and `.local/graph_hygiene/agent_runs/{progress,latest,<run_id>}.json`
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator, Mapping, Sequence
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) in sys.path:
    sys.path.remove(str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT))

from tools.graph_hygiene_action_contract import (  # noqa: E402
    FullAuditCheckSpec,
    FullAuditSpec,
    load_full_audit_spec,
    load_graph_hygiene_contract,
    resolve_contract_path,
)

RECEIPT_SCHEMA = "urn:agents:graph-hygiene-full-audit-receipt:1.0.0"
PRODUCER_CHOICES: tuple[str, ...] = ("button", "agent")
MAX_TAIL_LINES = 40
MAX_TAIL_CHARS = 4000

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "sk-[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "AIza[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:api[_-]?key|token|secret|password)\s*[=:]\s*['\"]?)[A-Za-z0-9/_+=\-]{16,}"), r"\1[REDACTED]"),
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _mask_secrets(text: str) -> str:
    masked = text
    for pat, repl in _SECRET_PATTERNS:
        masked = pat.sub(repl, masked)
    return masked


def _extract_tail(stdout: str, stderr: str) -> str:
    combined = "\n".join(part for part in (stderr.strip(), stdout.strip()) if part).strip()
    if not combined:
        return ""
    lines = combined.splitlines()[-MAX_TAIL_LINES:]
    joined = "\n".join(lines)
    if len(joined) > MAX_TAIL_CHARS:
        joined = joined[-MAX_TAIL_CHARS:]
    return _mask_secrets(joined)


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    # Fallback when a script emits progress lines prior to a trailing JSON document
    idx = stripped.find("{")
    while idx != -1:
        candidate = stripped[idx:]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        idx = stripped.find("{", idx + 1)
    return None


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


class LockAlreadyHeldError(RuntimeError):
    """Raised when an active runner already holds `run.lock` for the target output directory."""

    def __init__(self, holder: Mapping[str, Any]) -> None:
        self.holder = dict(holder)
        super().__init__(f"Full audit already running (pid={holder.get('pid')}, job_id={holder.get('job_id')}).")


@contextmanager
def _exclusive_lock(lock_path: Path, metadata: Mapping[str, Any]) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    acquired_fd: int | None = None
    for attempt in range(2):
        try:
            acquired_fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except FileExistsError:
            holder: dict[str, Any] = {}
            try:
                raw = json.loads(lock_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    holder = raw
            except (OSError, json.JSONDecodeError):
                holder = {}
            holder_pid = int(holder.get("pid") or 0)
            if holder_pid and _is_pid_alive(holder_pid):
                raise LockAlreadyHeldError(holder)
            if attempt == 0:
                try:
                    lock_path.unlink(missing_ok=True)
                except OSError:
                    raise LockAlreadyHeldError(holder)
            else:
                raise LockAlreadyHeldError(holder)

    if acquired_fd is None:
        raise LockAlreadyHeldError({})

    try:
        with os.fdopen(acquired_fd, "w", encoding="utf-8") as fh:
            json.dump(dict(metadata), fh, indent=2)
            fh.write("\n")
            fh.flush()
        yield
    finally:
        try:
            if lock_path.is_file():
                cur = json.loads(lock_path.read_text(encoding="utf-8"))
                if isinstance(cur, dict) and int(cur.get("pid") or 0) == os.getpid():
                    lock_path.unlink(missing_ok=True)
        except (OSError, json.JSONDecodeError):
            pass


def _resolve_git_head(repo_root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def _resolve_python_bin(repo_root: Path) -> str:
    local_venv = repo_root / ".venv" / "bin" / "python"
    if local_venv.is_file() and os.access(local_venv, os.X_OK):
        return str(local_venv)
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            common_dir = Path(proc.stdout.strip())
            if not common_dir.is_absolute():
                common_dir = (repo_root / common_dir).resolve()
            if common_dir.name == ".git":
                shared_venv = common_dir.parent / ".venv" / "bin" / "python"
                if shared_venv.is_file() and os.access(shared_venv, os.X_OK):
                    return str(shared_venv)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return sys.executable


def _resolve_graph_db_sha(repo_root: Path, contract: Mapping[str, Any]) -> str:
    g_rel = str(contract.get("graph_db_relpath") or "").strip()
    if not g_rel:
        return ""
    local_db = (repo_root / g_rel).resolve()
    if local_db.is_file():
        return _sha256_file(local_db)
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            common_dir = Path(proc.stdout.strip())
            if not common_dir.is_absolute():
                common_dir = (repo_root / common_dir).resolve()
            if common_dir.name == ".git":
                shared_db = (common_dir.parent / g_rel).resolve()
                if shared_db.is_file():
                    return _sha256_file(shared_db)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


LOCAL_STATE_DIRNAME = ".local"


def _primary_checkout_root(repo_root: Path) -> Path | None:
    """The primary checkout of the repository `repo_root` belongs to (`None` when git cannot say)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    common_dir = Path(proc.stdout.strip())
    if not common_dir.is_absolute():
        common_dir = (repo_root / common_dir).resolve()
    return common_dir.resolve().parent if common_dir.name == ".git" else None


def local_state_root(repo_root: Path) -> Path:
    """The `.local` folder the audit's working files of this checkout go to.

    `.local` is a tracked link, `../../.local`, which reaches the primary checkout's folder from
    `<primary>/.worktrees/<slug>`. From a checkout that sits at another depth (`<primary>/.claude/worktrees/<slug>`)
    the link points at nothing, and creating a folder through it fails. Then the primary checkout's `.local` is
    used, which is where the run receipts already go. A checkout that is its own primary keeps its own `.local`
    (through the link when it is one).
    """
    own = repo_root / LOCAL_STATE_DIRNAME
    if own.is_dir():
        return own
    primary = _primary_checkout_root(repo_root)
    if primary is not None and primary != repo_root.resolve():
        return primary / LOCAL_STATE_DIRNAME
    if own.is_symlink():
        return Path(os.path.realpath(own))
    return own


def resolve_producer_paths(repo_root: Path, producer: str, contract: Mapping[str, Any]) -> tuple[Path, Path]:
    """Return `(out_dir, hygiene_output_path)` strictly isolated by producer."""
    if producer not in PRODUCER_CHOICES:
        raise ValueError(f"Unsupported producer '{producer}' (expected {PRODUCER_CHOICES}).")
    state_root = local_state_root(repo_root)
    base = state_root / "graph_hygiene"
    if producer == "button":
        out_dir = base / "full_audit"
        hygiene_out = out_dir / "hygiene_audit.json"
        return out_dir, hygiene_out
    out_dir = base / "agent_runs"
    audit_rel = str(contract.get("audit_artifact_relpath") or ".local/graph_hygiene/latest_agent_audit.json").strip()
    local_prefix = LOCAL_STATE_DIRNAME + "/"
    if audit_rel.startswith(local_prefix):
        hygiene_out = (state_root / audit_rel[len(local_prefix):]).resolve()
    else:
        hygiene_out = (repo_root / audit_rel).resolve()
    return out_dir, hygiene_out


def _build_check_command(
    python_bin: str,
    repo_root: Path,
    hygiene_output: Path,
    check: FullAuditCheckSpec,
) -> list[str]:
    expanded_args = [
        arg.replace("{repo_root}", str(repo_root)).replace("{hygiene_output}", str(hygiene_output))
        for arg in check.argv
    ]
    if check.script:
        return [python_bin, str((repo_root / check.script).resolve()), *expanded_args]
    if check.module:
        return [python_bin, "-m", check.module, *expanded_args]
    raise ValueError(f"Check '{check.id}' has neither script nor module.")


QRELS_LABEL_SHORTFALL_FAILURE = "kappa_receipt_invalid:insufficient_or_mismatched_anchor_grades"
QRELS_LABELS_NEED_DEFAULT = 200
# A check that could not read a required input reports this status. It is neither a pass nor a code defect:
# the run is blocked until the input exists in this checkout.
NOT_CHECKED_STATUS = "NOT_CHECKED"
NOT_CHECKED_PREFIX = "not_checked:"
NOT_CHECKED_EXIT_CODE = 3
MISSING_INPUT_REASON = "MISSING_INPUT"
_FAILED_STATUSES = ("FAIL", "TIMEOUT", "ERROR")
# Every status a check row can carry. A row with any other status did not pass (see `_row_status`).
_KNOWN_ROW_STATUSES = frozenset({"PASS", "SKIPPED", "NEEDS_LABELS", "NOT_CHECKED", "RUNNING", "PENDING", *_FAILED_STATUSES})
# What a check's own JSON report says when it did not pass, whatever its exit code.
_REPORT_FAIL_STATUSES = frozenset({"FAIL", "FAILED", "FAILURE", "ERROR", "HARD_FAIL", "ACTION_REQUIRED", "X3_BLOCK"})


def _as_count(value: Any, default: int = 0) -> int:
    """A count from a report field, whatever was written there (`"n/a"`, `None`, `12.0`)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return int(number) if number == number and number not in (float("inf"), float("-inf")) else default


def _report_says_not_passed(parsed: Mapping[str, Any]) -> str | None:
    """What in a check's own report contradicts exit code 0 (`None` when nothing does)."""
    for key in ("is_clean", "passed", "ok", "success"):
        if parsed.get(key) is False:
            return f"{key} is false"
    for key in ("status", "overall_status", "gate_status"):
        if str(parsed.get(key) or "").strip().upper() in _REPORT_FAIL_STATUSES:
            return f"{key} is {parsed[key]}"
    return None


def _row_status(row: Mapping[str, Any]) -> str:
    """A row's status, with anything outside the known set read as a failure (never as a pass by omission)."""
    status = str(row.get("status") or "")
    return status if status in _KNOWN_ROW_STATUSES else "ERROR"


def _reported_missing_inputs(parsed: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = parsed.get("missing_inputs")
    if not isinstance(raw, list):
        return []
    return [dict(m) if isinstance(m, Mapping) else {"input": str(m)} for m in raw]


def _reports_not_checked(parsed: Mapping[str, Any]) -> bool:
    return any(parsed.get(key) == NOT_CHECKED_STATUS for key in ("status", "gate_status", "overall_status"))


def _classify_qrels_outcome(returncode: int, parsed: Mapping[str, Any] | None) -> tuple[str, dict[str, Any]]:
    """Classify the QRELS audit from its whole `failures` list, never from the kappa block alone.

    Order: real failures first (`FAIL`), then inputs that were never read (`NOT_CHECKED`), and only then the
    label shortfall. `NEEDS_LABELS` is returned only when the human-label shortfall is the sole reported
    problem and every check ran. An exit code of 0 is a `PASS` only with a report that agrees with it.
    """
    if not isinstance(parsed, Mapping):
        return "FAIL", {"reason": "unparseable_qrels_json"}

    kappa_raw = parsed.get("kappa_calibration_audit")
    kappa: Mapping[str, Any] = kappa_raw if isinstance(kappa_raw, Mapping) else {}
    gap_raw = parsed.get("label_gap")
    gap: Mapping[str, Any] = gap_raw if isinstance(gap_raw, Mapping) else {}
    labels_have = _as_count(gap.get("labels_have") or kappa.get("total_human_passage_labels"))
    labels_need = _as_count(gap.get("labels_need"), QRELS_LABELS_NEED_DEFAULT) or QRELS_LABELS_NEED_DEFAULT
    details: dict[str, Any] = {"labels_have": labels_have, "labels_need": labels_need}
    if isinstance(gap.get("agreement_warning"), Mapping):
        # Low agreement on too few anchors for a verdict is carried along, never dropped.
        details["agreement_warning"] = dict(gap["agreement_warning"])

    raw_failures = parsed.get("failures")
    missing_inputs = _reported_missing_inputs(parsed)
    if returncode == 0:
        clean = (
            not raw_failures
            and not missing_inputs
            and parsed.get("gate_status") in (None, "PASS")
            and not _reports_not_checked(parsed)
        )
        if clean:
            return "PASS", details
        if not isinstance(raw_failures, list):
            raw_failures = []

    if not isinstance(raw_failures, list):
        # Without the failures list a label shortfall cannot be shown to be the only defect.
        details["reason"] = "qrels_failures_list_missing"
        return "FAIL", details

    all_failures = [str(f) for f in raw_failures]
    not_checked = [f for f in all_failures if f.startswith(NOT_CHECKED_PREFIX)]
    failures = [f for f in all_failures if not f.startswith(NOT_CHECKED_PREFIX)]
    is_shortfall = gap.get("is_label_shortfall") is True and QRELS_LABEL_SHORTFALL_FAILURE in failures
    other_failures = [f for f in failures if not (is_shortfall and f == QRELS_LABEL_SHORTFALL_FAILURE)]
    if is_shortfall:
        details["label_gap"] = True
        details["anchors_have"] = _as_count(gap.get("anchors_have"))
        details["anchors_need"] = _as_count(gap.get("anchors_need"))
        details["studio_target"] = "open_labeling_studio"
    blocked = bool(not_checked or missing_inputs or _reports_not_checked(parsed))
    if blocked:
        details["missing_inputs"] = missing_inputs
        details["not_checked"] = not_checked

    if other_failures:
        details["failures"] = other_failures
        details["reason"] = other_failures[0]
        return "FAIL", details

    if blocked:
        # Nothing that ran found a defect, but something did not run: no pass and no parking as a label gap.
        details["reason"] = MISSING_INPUT_REASON
        return NOT_CHECKED_STATUS, details

    if is_shortfall and returncode == 1 and kappa.get("is_valid") is False and gap.get("is_only_failure") is not False:
        details["reason"] = str(kappa.get("reason") or "")
        return "NEEDS_LABELS", details

    details["failures"] = other_failures
    details["reason"] = str(kappa.get("reason") or "") or "qrels_audit_failed"
    return "FAIL", details


def _classify_check_outcome(
    check: FullAuditCheckSpec,
    *,
    returncode: int,
    stdout: str,
    stderr: str,
    timed_out: bool,
) -> tuple[str, dict[str, Any]]:
    if timed_out:
        return "TIMEOUT", {"timeout_s": check.timeout_s}

    if check.classifier == "qrels_label_gap":
        return _classify_qrels_outcome(returncode, _parse_json_object(stdout))

    parsed = _parse_json_object(stdout)
    if isinstance(parsed, dict) and _reports_not_checked(parsed):
        # The check itself says a required input was absent, whatever its exit code.
        return NOT_CHECKED_STATUS, {"reason": MISSING_INPUT_REASON, "missing_inputs": _reported_missing_inputs(parsed)}

    if returncode == 0:
        details: dict[str, Any] = {}
        if check.id == "graph_hygiene":
            if isinstance(parsed, dict):
                details["total_clusters"] = _as_count(parsed.get("total_clusters"))
                details["total_actionable_items"] = _as_count(parsed.get("total_actionable_items"))
                details["is_clean"] = bool(parsed.get("is_clean", True))
        # Exit code 0 is believed only when the check's own report agrees and something was printed at all.
        contradiction = _report_says_not_passed(parsed) if isinstance(parsed, dict) else None
        if contradiction:
            return "FAIL", {**details, "reason": "REPORT_CONTRADICTS_EXIT_CODE", "report_says": contradiction}
        if not (stdout or "").strip() and not (stderr or "").strip():
            return "FAIL", {**details, "reason": "NO_OUTPUT", "report_says": "exit code 0 with no output at all"}
        return "PASS", details

    return "FAIL", {}


def _summarize_groups(checks: Sequence[Mapping[str, Any]], *, running: bool) -> dict[str, dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for gname in ("graph_hygiene", "retrieval_qrels"):
        g_rows = [c for c in checks if c.get("group") == gname]
        statuses = [_row_status(c) for c in g_rows]
        details: dict[str, Any] = {
            "total": len(g_rows),
            "passed": sum(1 for s in statuses if s == "PASS"),
            "failed": sum(1 for s in statuses if s in _FAILED_STATUSES),
            "skipped": sum(1 for s in statuses if s == "SKIPPED"),
            "needs_labels": sum(1 for s in statuses if s == "NEEDS_LABELS"),
            "not_checked": sum(1 for s in statuses if s == NOT_CHECKED_STATUS),
        }
        missing_inputs: list[dict[str, Any]] = []
        for row in g_rows:
            row_details = row.get("details")
            if not isinstance(row_details, Mapping):
                continue
            # A failed check can also name inputs it could not read; those are listed too.
            reported = list(row_details.get("missing_inputs") or [])
            if not reported and row.get("status") == NOT_CHECKED_STATUS:
                reported = [{"input": "unspecified"}]
            for item in reported:
                missing_inputs.append({"check": row.get("id"), **(item if isinstance(item, Mapping) else {"input": str(item)})})
        if missing_inputs:
            # Listed whatever the group status turns out to be: a failure elsewhere does not hide them.
            details["missing_inputs"] = missing_inputs
        if any(s in _FAILED_STATUSES for s in statuses):
            g_status = "FAIL"
            for row in g_rows:
                row_details = row.get("details")
                if row.get("status") != "FAIL" or not isinstance(row_details, Mapping):
                    continue
                if row_details.get("failures"):
                    details["qrels_failures"] = list(row_details["failures"])
                if row_details.get("label_gap"):
                    # Reported alongside the failures, never instead of them.
                    details["label_gap"] = True
                    details["labels_have"] = row_details.get("labels_have", 0)
                    details["labels_need"] = row_details.get("labels_need", QRELS_LABELS_NEED_DEFAULT)
        elif running and any(s in ("RUNNING", "PENDING") for s in statuses):
            g_status = "RUNNING"
        elif any(s == NOT_CHECKED_STATUS for s in statuses):
            # Outranks NEEDS_LABELS: a label gap beside an unread input is not provably the only problem.
            g_status = NOT_CHECKED_STATUS
            details["reason"] = MISSING_INPUT_REASON
            for row in g_rows:
                row_details = row.get("details")
                if isinstance(row_details, Mapping) and row_details.get("label_gap"):
                    details["label_gap"] = True
                    details["labels_have"] = row_details.get("labels_have", 0)
                    details["labels_need"] = row_details.get("labels_need", QRELS_LABELS_NEED_DEFAULT)
        elif any(s == "NEEDS_LABELS" for s in statuses):
            g_status = "NEEDS_LABELS"
            for row in g_rows:
                if row.get("status") == "NEEDS_LABELS" and isinstance(row.get("details"), Mapping):
                    details["labels_have"] = row["details"].get("labels_have", 0)
                    details["labels_need"] = row["details"].get("labels_need", 200)
                    if row["details"].get("agreement_warning"):
                        details["agreement_warning"] = row["details"]["agreement_warning"]
                    break
        else:
            g_status = "PASS"
        details["status"] = g_status
        groups[gname] = details
    return groups


def _overall_status(groups: Mapping[str, Mapping[str, Any]]) -> str:
    """Fold the two group statuses: a failure outranks an unread input, which outranks a label gap."""
    g_status = str(groups["graph_hygiene"]["status"])
    r_status = str(groups["retrieval_qrels"]["status"])
    if "FAIL" in (g_status, r_status):
        return "FAIL"
    if NOT_CHECKED_STATUS in (g_status, r_status):
        return NOT_CHECKED_STATUS
    if g_status == "PASS" and r_status == "PASS":
        return "PASS"
    if g_status == "PASS" and r_status == "NEEDS_LABELS":
        return "PASS_WITH_LABEL_GAP"
    return "FAIL"


def run_full_audit(
    repo_root: Path,
    *,
    producer: str = "button",
    include_tests: bool = False,
    job_id: str | None = None,
    quiet: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Execute the governed 8-check read-only audit and persist atomic progress + final receipts."""
    root = repo_root.resolve()
    contract_path = resolve_contract_path(root)
    contract = load_graph_hygiene_contract(root)
    spec: FullAuditSpec = load_full_audit_spec(root, contract=contract, require_files_exist=True)
    out_dir, hygiene_output = resolve_producer_paths(root, producer, contract)

    ts_slug = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = job_id or f"{producer}-{ts_slug}-{uuid.uuid4().hex[:6]}"
    started_at = _utc_now_iso()
    lock_path = out_dir / "run.lock"

    lock_meta = {
        "pid": os.getpid(),
        "job_id": run_id,
        "producer": producer,
        "include_tests": bool(include_tests),
        "started_at_utc": started_at,
    }

    with _exclusive_lock(lock_path, lock_meta):
        hygiene_output.parent.mkdir(parents=True, exist_ok=True)
        python_bin = _resolve_python_bin(root)
        git_head = _resolve_git_head(root)
        db_sha = _resolve_graph_db_sha(root, contract)
        contract_sha = _sha256_file(contract_path)

        rows: list[dict[str, Any]] = [
            {
                "id": chk.id,
                "label": chk.label,
                "group": chk.group,
                "optional": chk.optional,
                "status": "SKIPPED" if (chk.optional and not include_tests) else "PENDING",
                "exit_code": None,
                "duration_s": 0.0,
                "tail": "",
                "details": {},
            }
            for chk in spec.checks
        ]

        def _snapshot(state_status: str, finished_utc: str | None = None) -> dict[str, Any]:
            running_flag = state_status == "RUNNING"
            groups = _summarize_groups(rows, running=running_flag)
            overall = "RUNNING" if running_flag else _overall_status(groups)
            missing_inputs = [m for g in groups.values() for m in g.get("missing_inputs") or []]
            return {
                "schema": RECEIPT_SCHEMA,
                "run_id": run_id,
                "job_id": run_id,
                "producer": producer,
                "status": state_status,
                "overall_status": overall,
                "include_tests": bool(include_tests),
                "started_at_utc": started_at,
                "finished_at_utc": finished_utc,
                "updated_at_utc": _utc_now_iso(),
                "pid": os.getpid(),
                "repo_root": str(root),
                "git_head": git_head,
                "db_sha256": db_sha,
                "contract_sha256": contract_sha,
                "checks": [dict(r) for r in rows],
                "groups": groups,
                "missing_inputs": missing_inputs,
            }

        _atomic_write_json(out_dir / "progress.json", _snapshot("RUNNING"))

        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        deadline = time.monotonic() + float(spec.overall_timeout_s)
        total_checks = len(spec.checks)

        for idx, chk in enumerate(spec.checks):
            if chk.optional and not include_tests:
                if not quiet:
                    sys.stderr.write(f"[full-audit {idx + 1}/{total_checks}] SKIPPED {chk.id} (optional)\n")
                    sys.stderr.flush()
                continue

            remaining_wall = deadline - time.monotonic()
            if remaining_wall <= 0:
                rows[idx].update(
                    {
                        "status": "TIMEOUT",
                        "exit_code": -1,
                        "duration_s": 0.0,
                        "tail": f"Overall full-audit timeout ({spec.overall_timeout_s}s) exceeded before check started.",
                        "details": {"overall_timeout_s": spec.overall_timeout_s},
                    }
                )
                _atomic_write_json(out_dir / "progress.json", _snapshot("RUNNING"))
                continue

            rows[idx]["status"] = "RUNNING"
            rows[idx]["started_at_utc"] = _utc_now_iso()
            _atomic_write_json(out_dir / "progress.json", _snapshot("RUNNING"))

            if not quiet:
                sys.stderr.write(f"[full-audit {idx + 1}/{total_checks}] RUNNING {chk.id}...\n")
                sys.stderr.flush()

            cmd = _build_check_command(python_bin, root, hygiene_output, chk)
            effective_timeout = max(1, min(int(chk.timeout_s), int(remaining_wall) + 1))
            t0 = time.monotonic()
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=effective_timeout,
                    env=env,
                    check=False,
                )
                elapsed = round(time.monotonic() - t0, 2)
                c_status, details = _classify_check_outcome(
                    chk,
                    returncode=proc.returncode,
                    stdout=proc.stdout or "",
                    stderr=proc.stderr or "",
                    timed_out=False,
                )
                rows[idx].update(
                    {
                        "status": c_status,
                        "exit_code": int(proc.returncode),
                        "duration_s": elapsed,
                        "tail": _extract_tail(proc.stdout or "", proc.stderr or ""),
                        "details": details,
                    }
                )
            except subprocess.TimeoutExpired as exc:
                elapsed = round(time.monotonic() - t0, 2)
                out_str = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                err_str = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
                rows[idx].update(
                    {
                        "status": "TIMEOUT",
                        "exit_code": -1,
                        "duration_s": elapsed,
                        "tail": _extract_tail(out_str, err_str) or f"Timed out after {effective_timeout}s.",
                        "details": {"timeout_s": effective_timeout},
                    }
                )
            except OSError as exc:
                elapsed = round(time.monotonic() - t0, 2)
                rows[idx].update(
                    {
                        "status": "ERROR",
                        "exit_code": -2,
                        "duration_s": elapsed,
                        "tail": _mask_secrets(str(exc)),
                        "details": {"os_error": type(exc).__name__},
                    }
                )

            if not quiet:
                sys.stderr.write(
                    f"[full-audit {idx + 1}/{total_checks}] -> {rows[idx]['status']} ({rows[idx]['duration_s']}s)\n"
                )
                sys.stderr.flush()

            _atomic_write_json(out_dir / "progress.json", _snapshot("RUNNING"))

        finished_at = _utc_now_iso()
        # Re-hash graph DB at end solely to record read-only invariance
        final_receipt = _snapshot("COMPLETE", finished_utc=finished_at)
        final_receipt["db_sha256_after"] = _resolve_graph_db_sha(root, contract)
        _atomic_write_json(out_dir / "progress.json", final_receipt)
        _atomic_write_json(out_dir / "latest.json", final_receipt)
        if producer == "agent":
            _atomic_write_json(out_dir / f"{run_id}.json", final_receipt)

    overall_final = final_receipt["overall_status"]
    if overall_final in ("PASS", "PASS_WITH_LABEL_GAP"):
        exit_code = 0
    else:
        # Blocked on a missing input exits with its own code so a caller never reads it as a code defect.
        exit_code = NOT_CHECKED_EXIT_CODE if overall_final == NOT_CHECKED_STATUS else 1
    return exit_code, final_receipt


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run shared 8-check read-only Graph Hygiene & Retrieval Full Audit.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--producer", choices=PRODUCER_CHOICES, default="button")
    parser.add_argument("--include-tests", action="store_true", help="Include optional hygiene & traversal pytest check.")
    parser.add_argument("--fail-on-label-gap", action="store_true", help="Return exit 1 when QRELS is NEEDS_LABELS.")
    parser.add_argument("--job-id", default=None, help="Optional caller-assigned job ID.")
    parser.add_argument("--quiet", action="store_true", help="Suppress stderr progress lines.")
    parser.add_argument("--json", action="store_true", help="Emit JSON receipt to stdout.")
    args = parser.parse_args(argv)

    try:
        rc, receipt = run_full_audit(
            args.repo_root,
            producer=args.producer,
            include_tests=bool(args.include_tests),
            job_id=args.job_id,
            quiet=bool(args.quiet),
        )
    except LockAlreadyHeldError as exc:
        err_payload = {
            "status": "ALREADY_RUNNING",
            "error": str(exc),
            "holder": exc.holder,
        }
        if args.json:
            print(json.dumps(err_payload, indent=2))
        else:
            sys.stderr.write(str(exc) + "\n")
        return 2

    if args.fail_on_label_gap and receipt.get("overall_status") == "PASS_WITH_LABEL_GAP":
        rc = 1

    if args.json:
        print(json.dumps(receipt, indent=2))
    else:
        print(
            f"[{receipt['overall_status']}] run_id={receipt['run_id']} producer={receipt['producer']} "
            f"graph={receipt['groups']['graph_hygiene']['status']} "
            f"retrieval_qrels={receipt['groups']['retrieval_qrels']['status']}"
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
