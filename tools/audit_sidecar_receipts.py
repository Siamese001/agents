#!/usr/bin/env python3
"""Read-only auditor for on-demand assurance run receipts under `<primary_root>/.local/sidecar_runs`.

Owns the receipt binding rules that `tools/run_sidecar.py` applies before it writes a receipt, so the writer and
the auditor cannot drift apart. A v2 receipt is bound to the commit and tree state of the checkout that was judged,
to its run id and launch mode, to a SHA-256 digest of each check's captured output, and (for `COMPLETE` and
`STAGED`) to the preflight record of the same run. A `STAGED` receipt also needs the staged manifest it was written
against, the run's provision manifest naming its branch, and a branch that still exists or a staged commit that is
merged. A `PARKED` receipt states what it was parked over (`park_basis`); one parked over a preflight that found
defects, over a preflight with no verdict, or with nothing executed is reported as a finding, never as a clean close.

Receipts written before `LEGACY_CUTOVER_UTC` carried no binding and are reported as `legacy`: neither failures nor
proof. A file without the v2 schema that was written or modified after the cutover is a finding.

Per agent the report names the newest receipt, its outcome, its commit, how many commits behind `HEAD` that commit
is, and its age in days. Age is counted from when the checks ran (the timestamp of the preflight record the receipt
is bound to), not from when the receipt was written. Fresh evidence is a receipt that closed cleanly (`COMPLETE`,
`STAGED`, or `PARKED` on a human queue) over checks judged on a clean checkout at a commit git can find. A `BLOCKED`
receipt, a bare claim, a park over unresolved defects and a run judged on uncommitted changes are not fresh.
`--max-age-days` fails when an agent has no fresh receipt newer than the limit.

Findings that need no age limit: a park that closed nothing, reported for the agent's newest receipt that reached a
verdict however many `BLOCKED` receipts follow it; a newest receipt that is `BLOCKED` with no clean close after it;
a run left open (a preflight record, no receipt) whose preflight found defects or reached no verdict after the
agent's newest clean close; a receipt stamped in the future; a receipt naming a commit git cannot find.
Exit code: `0` clean, `1` findings, `2` the receipts root does not exist (`NOT_CHECKED`; `--allow-missing-root`
audits it as empty instead).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Mapping, Sequence

sys.dont_write_bytecode = True

LEGACY_RECEIPT_SCHEMA_VERSION = "agents.sidecar_run_receipt.v1"
RECEIPT_SCHEMA_VERSION = "agents.sidecar_run_receipt.v2"
PREFLIGHT_SCHEMA_VERSION = "agents.sidecar_preflight_record.v2"
REPORT_SCHEMA_VERSION = "agents.sidecar_receipt_audit.v1"

TERMINAL_OUTCOMES = ("COMPLETE", "STAGED", "PARKED", "BLOCKED")
PREFLIGHT_OUTCOMES = ("COMPLETE", "PARKED", "BLOCKED", "NEEDS_WORKTREE")
LAUNCH_MODES = ("run_button", "pasted")
TREE_STATES = ("clean", "dirty")
# A staged fix follows a preflight that found something to fix, or one that parked on a human decision.
STAGED_PREFLIGHT_OUTCOMES = ("NEEDS_WORKTREE", "PARKED")
RECEIPT_FILENAME = "receipt.json"
PREFLIGHT_FILENAME = "preflight.json"
PROVISION_FILENAME = "manifest.json"
BINDING_FIELD = "binding_sha256"

# Receipts carried no binding before this instant (the day the v2 binding was written). A file without the v2 schema
# is `legacy` only when its own timestamp and its modification time are both earlier.
LEGACY_CUTOVER_UTC = "2026-12-26T00:00:00Z"
# Fields only the v2 writer emits: a "legacy" file that carries one is a bound receipt relabelled, not a legacy one.
V2_ONLY_FIELDS = ("judged", "preflight", "source_phase", "supersedes", "park_basis", "stage_result")
# How far ahead of the auditor's clock a receipt timestamp may be before it is called a future timestamp.
FUTURE_TOLERANCE_S = 300

# What a PARKED receipt was parked over. Only HUMAN_QUEUE is a clean close.
PARK_HUMAN_QUEUE = "HUMAN_QUEUE"
PARK_DEFECTS_UNRESOLVED = "PREFLIGHT_DEFECTS_UNRESOLVED"
PARK_NO_VERDICT = "PREFLIGHT_NO_VERDICT"
PARK_NOTHING_EXECUTED = "NOTHING_EXECUTED"
PARK_BASES = (PARK_HUMAN_QUEUE, PARK_DEFECTS_UNRESOLVED, PARK_NO_VERDICT, PARK_NOTHING_EXECUTED)
# Check statuses that are a verdict on the code that was judged (a BLOCKED row reached none).
JUDGED_CHECK_STATUSES = ("PASS", "FAIL", "PARKED")
# Receipt outcomes that can close a run cleanly (a PARKED one only on PARK_HUMAN_QUEUE).
CLEAN_CLOSE_OUTCOMES = ("COMPLETE", "STAGED", "PARKED")
# Preflight outcomes that, left without a receipt, mean the agent's latest run did not end well.
OPEN_RUN_FINDING_OUTCOMES = {
    "NEEDS_WORKTREE": "found defects and nothing was fixed, staged or parked",
    "BLOCKED": "reached no verdict",
}
EXIT_NOT_CHECKED = 2

_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_TIMEOUT_S = 30


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compute_binding_digest(payload: Mapping[str, Any]) -> str:
    """SHA-256 over the canonical JSON of `payload` without its own `binding_sha256` field."""
    body = {k: v for k, v in payload.items() if k != BINDING_FIELD}
    return sha256_text(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str))


def seal(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return `payload` with a fresh `binding_sha256`."""
    sealed = {k: v for k, v in payload.items() if k != BINDING_FIELD}
    sealed[BINDING_FIELD] = compute_binding_digest(sealed)
    return sealed


def _load_json_object(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if not isinstance(doc, dict):
        return None, "not a JSON object"
    return doc, None


def load_preflight_record(run_dir: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Load `<run_dir>/preflight.json`; `(None, reason)` when it is missing or unreadable."""
    path = run_dir / PREFLIGHT_FILENAME
    if not path.is_file():
        return None, "no preflight record on disk"
    return _load_json_object(path)


def load_provision_manifest(run_dir: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Load `<run_dir>/manifest.json`, the record `--phase provision` leaves of the branch and worktree it made."""
    path = run_dir / PROVISION_FILENAME
    if not path.is_file():
        return None, "no provision manifest on disk"
    return _load_json_object(path)


def provision_binding_findings(
    manifest: Mapping[str, Any], *, agent_id: str, run_id: str, branch: str | None, worktree: str | None = None
) -> list[str]:
    """Why a provision manifest does not bind `branch` (and `worktree`) to this agent's run (empty when it does)."""
    out: list[str] = []
    if BINDING_FIELD in manifest and manifest.get(BINDING_FIELD) != compute_binding_digest(manifest):
        out.append("provision manifest binding digest does not match its content")
    if manifest.get("agent_id") != agent_id:
        out.append(f"provision manifest agent_id {manifest.get('agent_id')!r} is not {agent_id!r}")
    if manifest.get("run_id") != run_id:
        out.append(f"provision manifest run_id {manifest.get('run_id')!r} is not {run_id!r}")
    if not branch or manifest.get("branch") != branch:
        out.append(f"provision manifest names branch {manifest.get('branch')!r}, not {branch!r}")
    if worktree is not None and str(manifest.get("worktree") or "") != str(worktree):
        out.append(f"provision manifest names worktree {manifest.get('worktree')!r}, not {str(worktree)!r}")
    return out


def derive_park_basis(preflight_outcome: Any, *, has_preflight: bool, check_count: int) -> str:
    """What a PARKED receipt was parked over, from what is on disk for its run (never from what it claims)."""
    if has_preflight and preflight_outcome == "NEEDS_WORKTREE":
        return PARK_DEFECTS_UNRESOLVED
    if has_preflight and preflight_outcome == "BLOCKED":
        return PARK_NO_VERDICT
    if not has_preflight and check_count == 0:
        return PARK_NOTHING_EXECUTED
    return PARK_HUMAN_QUEUE


def legacy_cutover() -> datetime:
    parsed = _parse_utc(LEGACY_CUTOVER_UTC)
    if parsed is None:
        raise ValueError(f"LEGACY_CUTOVER_UTC {LEGACY_CUTOVER_UTC!r} is not an ISO timestamp")
    return parsed


def _legacy_findings(receipt: Mapping[str, Any], run_dir: Path, cutover: datetime) -> list[str]:
    """Why a file without the v2 schema is not a legacy receipt (empty when it predates the binding)."""
    out: list[str] = []
    carried = [k for k in V2_ONLY_FIELDS if k in receipt]
    if carried:
        out.append(
            f"no v2 schema or binding, yet it carries fields only the v2 writer emits ({', '.join(carried)}): "
            "a bound receipt relabelled as legacy"
        )
    if (run_dir / PREFLIGHT_FILENAME).is_file():
        out.append("no v2 schema or binding, yet a preflight record (written only since the binding) sits next to it")
    stamp = cutover.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    written = _parse_utc(receipt.get("timestamp_utc"))
    if written is None:
        out.append(f"unbound receipt has no readable timestamp, so it cannot be shown to predate the cutover {stamp}")
    elif written >= cutover:
        out.append(f"unbound receipt is stamped {receipt.get('timestamp_utc')}, on or after the binding cutover {stamp}")
    try:
        modified = datetime.fromtimestamp((run_dir / RECEIPT_FILENAME).stat().st_mtime, tz=timezone.utc)
    except OSError:
        modified = None
    if modified is not None and modified >= cutover:
        out.append(
            f"unbound receipt file was written or modified at {modified.replace(microsecond=0).isoformat()}, "
            f"on or after the binding cutover {stamp}"
        )
    return out


def _check_rows_findings(checks: Any, label: str) -> list[str]:
    if not isinstance(checks, list):
        return [f"{label} is not a list"]
    out: list[str] = []
    for idx, row in enumerate(checks):
        if not isinstance(row, Mapping):
            out.append(f"{label}[{idx}] is not an object")
            continue
        name = row.get("name") or idx
        if not _SHA256_RE.fullmatch(str(row.get("output_sha256") or "")):
            out.append(f"{label}[{name}] has no SHA-256 digest of its captured output")
        if not str(row.get("status") or ""):
            out.append(f"{label}[{name}] has no status")
    return out


def validate_preflight_record(
    record: Mapping[str, Any], *, agent_id: str | None = None, run_id: str | None = None
) -> list[str]:
    """Findings for a v2 preflight record (empty list when it is internally consistent)."""
    out: list[str] = []
    if record.get("schema_version") != PREFLIGHT_SCHEMA_VERSION:
        return [f"preflight record schema is {record.get('schema_version')!r}, expected {PREFLIGHT_SCHEMA_VERSION!r}"]
    if record.get(BINDING_FIELD) != compute_binding_digest(record):
        out.append("preflight record binding digest does not match its content")
    if agent_id is not None and record.get("agent_id") != agent_id:
        out.append(f"preflight record agent_id {record.get('agent_id')!r} is not {agent_id!r}")
    if run_id is not None and record.get("run_id") != run_id:
        out.append(f"preflight record run_id {record.get('run_id')!r} is not {run_id!r}")
    outcome = record.get("outcome")
    if outcome not in PREFLIGHT_OUTCOMES:
        out.append(f"preflight record outcome {outcome!r} is not one of {PREFLIGHT_OUTCOMES}")
    checks = record.get("checks")
    out.extend(_check_rows_findings(checks, "preflight.checks"))
    if outcome == "COMPLETE":
        rows = checks if isinstance(checks, list) else []
        if not rows:
            out.append("preflight record says COMPLETE with zero executed checks")
        not_pass = [str(r.get("name")) for r in rows if isinstance(r, Mapping) and r.get("status") != "PASS"]
        if not_pass:
            out.append(f"preflight record says COMPLETE but these checks are not PASS: {', '.join(not_pass)}")
        judged = record.get("judged") if isinstance(record.get("judged"), Mapping) else {}
        if not _SHA1_RE.fullmatch(str(judged.get("head_sha") or "")):
            out.append("preflight record says COMPLETE without the commit that was judged")
    return out


def validate_receipt(
    receipt: Mapping[str, Any],
    run_dir: Path,
    *,
    repo_root: Path | None = None,
    cutover: datetime | None = None,
) -> tuple[str, list[str]]:
    """Classify one receipt as `valid`, `legacy`, or `invalid` and list what breaks the binding rules.

    `run_dir` is `<receipts_root>/<agent_id>/<run_id>`: the folder names must match the receipt, and the preflight
    record the receipt cites must be the file sitting next to it. With `repo_root`, a `STAGED` receipt is also checked
    against git (its branch exists, or its staged commit is merged). `cutover` replaces `LEGACY_CUTOVER_UTC`.
    """
    schema = receipt.get("schema_version")
    if schema != RECEIPT_SCHEMA_VERSION:
        if schema not in (None, LEGACY_RECEIPT_SCHEMA_VERSION) or BINDING_FIELD in receipt:
            return "invalid", [f"unknown receipt schema {schema!r}"]
        legacy_problems = _legacy_findings(receipt, run_dir, cutover or legacy_cutover())
        return ("invalid", legacy_problems) if legacy_problems else ("legacy", [])

    out: list[str] = []
    if receipt.get(BINDING_FIELD) != compute_binding_digest(receipt):
        out.append("binding digest does not match the receipt content (edited after it was written)")
    agent_id, run_id = run_dir.parent.name, run_dir.name
    if receipt.get("agent_id") != agent_id:
        out.append(f"agent_id {receipt.get('agent_id')!r} does not match its folder {agent_id!r}")
    if receipt.get("run_id") != run_id:
        out.append(f"run_id {receipt.get('run_id')!r} does not match its folder {run_id!r}")
    outcome = receipt.get("outcome")
    if outcome not in TERMINAL_OUTCOMES:
        out.append(f"outcome {outcome!r} is not one of {TERMINAL_OUTCOMES}")
    if receipt.get("launch") not in LAUNCH_MODES:
        out.append(f"launch {receipt.get('launch')!r} is not one of {LAUNCH_MODES}")

    judged = receipt.get("judged") if isinstance(receipt.get("judged"), Mapping) else {}
    head_ok = bool(_SHA1_RE.fullmatch(str(judged.get("head_sha") or "")))
    tree_ok = judged.get("tree_state") in TREE_STATES
    # A run blocked before any checkout could be judged (wrong directory, git unavailable) has nothing to bind to.
    if outcome != "BLOCKED" and not head_ok:
        out.append("no HEAD commit recorded for the checkout that was judged")
    if outcome != "BLOCKED" and not tree_ok:
        out.append("no clean/dirty tree state recorded for the checkout that was judged")

    out.extend(_check_rows_findings(receipt.get("checks"), "checks"))
    if outcome in ("PARKED", "BLOCKED") and not str(receipt.get("reason") or "").strip():
        out.append(f"{outcome} receipt carries no reason")
    if _parse_utc(receipt.get("timestamp_utc")) is None:
        out.append("no readable timestamp_utc")

    ref = receipt.get("preflight") if isinstance(receipt.get("preflight"), Mapping) else None
    preflight_path = run_dir / PREFLIGHT_FILENAME
    record: dict[str, Any] | None = None
    if ref is not None or outcome in ("COMPLETE", "STAGED"):
        if ref is None:
            out.append(f"{outcome} receipt cites no preflight record")
        if not preflight_path.is_file():
            out.append(f"no preflight record on disk for run {run_id}")
        else:
            record, err = _load_json_object(preflight_path)
            if record is None:
                out.append(f"preflight record is unreadable: {err}")
            else:
                if ref is not None and ref.get("sha256") != sha256_file(preflight_path):
                    out.append("preflight record on disk is not the one this receipt was written against")
                out.extend(validate_preflight_record(record, agent_id=agent_id, run_id=run_id))

    if record is not None and receipt.get("launch") != record.get("launch"):
        out.append(
            f"launch {receipt.get('launch')!r} differs from the launch mode the preflight record "
            f"reported ({record.get('launch')!r})"
        )
    if record is not None and outcome in ("COMPLETE", "STAGED"):
        pre_outcome = record.get("outcome")
        pre_judged = record.get("judged") if isinstance(record.get("judged"), Mapping) else {}
        if outcome == "COMPLETE":
            if pre_outcome != "COMPLETE":
                out.append(f"COMPLETE receipt but the preflight record outcome is {pre_outcome!r}")
            if pre_judged.get("head_sha") != judged.get("head_sha"):
                out.append("COMPLETE receipt names a different commit than the preflight record judged")
            rows = receipt.get("checks") if isinstance(receipt.get("checks"), list) else []
            if not rows:
                out.append("COMPLETE receipt with zero executed checks")
            if any(isinstance(r, Mapping) and r.get("status") != "PASS" for r in rows):
                out.append("COMPLETE receipt with a check that is not PASS")
            pre_digests = sorted(
                str(r.get("output_sha256")) for r in (record.get("checks") or []) if isinstance(r, Mapping)
            )
            if pre_digests != sorted(str(r.get("output_sha256")) for r in rows if isinstance(r, Mapping)):
                out.append("COMPLETE receipt checks are not the checks the preflight record captured")
        else:
            if pre_outcome not in STAGED_PREFLIGHT_OUTCOMES:
                out.append(
                    f"STAGED receipt but the preflight record outcome is {pre_outcome!r} "
                    f"(expected one of {STAGED_PREFLIGHT_OUTCOMES})"
                )
            if not str(receipt.get("branch") or "").strip():
                out.append("STAGED receipt names no branch")

    if outcome == "PARKED":
        rows = receipt.get("checks") if isinstance(receipt.get("checks"), list) else []
        has_preflight = preflight_path.is_file()
        if record is None and has_preflight:
            record, _err = _load_json_object(preflight_path)
        expected = derive_park_basis(
            (record or {}).get("outcome"), has_preflight=has_preflight, check_count=len(rows)
        )
        if receipt.get("park_basis") != expected:
            out.append(
                f"PARKED receipt states park_basis {receipt.get('park_basis')!r}, but what is on disk for the run "
                f"makes it {expected!r}"
            )
        if has_preflight and ref is None:
            out.append("PARKED receipt does not cite the preflight record that sits next to it")
    if outcome == "STAGED":
        out.extend(_staged_findings(receipt, run_dir, judged, repo_root=repo_root))
    return ("invalid" if out else "valid"), out


def _staged_findings(
    receipt: Mapping[str, Any], run_dir: Path, judged: Mapping[str, Any], *, repo_root: Path | None
) -> list[str]:
    """What a STAGED receipt lacks: the staged manifest it names, the run's provision manifest, a live branch."""
    out: list[str] = []
    branch = str(receipt.get("branch") or "").strip()
    if receipt.get("stage_result") != "STAGED":
        out.append(f"STAGED receipt with stage_result {receipt.get('stage_result')!r}")
    evidence = receipt.get("staged_manifest_evidence")
    staged_sha = str(evidence.get("head_sha") or "") if isinstance(evidence, Mapping) else ""
    if (
        not isinstance(evidence, Mapping)
        or not str(evidence.get("path") or "").strip()
        or not _SHA256_RE.fullmatch(str(evidence.get("sha256") or ""))
        or not _SHA1_RE.fullmatch(staged_sha)
    ):
        out.append("STAGED receipt carries no staged manifest evidence (path, sha256, head_sha)")
        staged_sha = ""
    elif staged_sha != judged.get("head_sha"):
        out.append(
            f"STAGED receipt judged commit {judged.get('head_sha')} but its staged manifest names {staged_sha}"
        )
    manifest, err = load_provision_manifest(run_dir)
    if manifest is None:
        out.append(f"STAGED receipt but the run has no usable provision manifest binding its branch ({err})")
    else:
        out.extend(
            "STAGED receipt: " + problem
            for problem in provision_binding_findings(
                manifest,
                agent_id=run_dir.parent.name,
                run_id=run_dir.name,
                branch=branch or None,
                worktree=receipt.get("worktree") if isinstance(receipt.get("worktree"), str) else None,
            )
        )
    if repo_root is not None and branch:
        exists = _git(repo_root, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"]) is not None
        merged = bool(staged_sha) and any(
            _git(repo_root, ["merge-base", "--is-ancestor", staged_sha, ref]) is not None
            for ref in ("refs/heads/main", "HEAD")
        )
        if not exists and not merged:
            out.append(f"STAGED receipt names branch '{branch}', which does not exist, and its staged commit is not merged")
    return out


def _parse_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _git(repo_root: Path, args: Sequence[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            shell=False,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def expected_agent_ids() -> tuple[str, ...]:
    """The assurance agent ids, read from the launcher's own table (single source of truth)."""
    repo_hint = Path(__file__).resolve().parents[1]
    if str(repo_hint) not in sys.path:
        sys.path.insert(0, str(repo_hint))
    from tools.run_sidecar import AGENT_SPECS

    return tuple(sorted(AGENT_SPECS))


class _CommitResolver:
    """Answers "can git find this commit" for one checkout, asking git once per commit."""

    def __init__(self, repo_root: Path | None) -> None:
        self.repo_root = repo_root
        self.head = _git(repo_root, ["rev-parse", "HEAD"]) if repo_root is not None else None
        self._known: dict[str, bool] = {}

    @property
    def usable(self) -> bool:
        return self.repo_root is not None and self.head is not None

    def resolves(self, sha: str | None) -> bool | None:
        """`True`/`False` when git answered, `None` when there is no checkout to ask."""
        if not self.usable or self.repo_root is None:
            return None
        if not sha or not _SHA1_RE.fullmatch(sha):
            return False
        if sha not in self._known:
            self._known[sha] = _git(self.repo_root, ["cat-file", "-e", f"{sha}^{{commit}}"]) is not None
        return self._known[sha]

    def on_main_line(self, sha: str) -> bool:
        """True when the commit is part of this checkout's HEAD or of main, so it says something about that code."""
        if self.repo_root is None:
            return False
        return any(_git(self.repo_root, ["merge-base", "--is-ancestor", sha, ref]) is not None for ref in ("HEAD", "refs/heads/main"))


def _judged_rows(receipt: Mapping[str, Any], run_dir: Path) -> list[Mapping[str, Any]]:
    """Check rows that carry a verdict: the receipt's own, else (a STAGED receipt) the preflight record's."""
    rows = receipt.get("checks") if isinstance(receipt.get("checks"), list) else []
    if not rows and receipt.get("outcome") == "STAGED":
        record, _err = load_preflight_record(run_dir)
        rows = record.get("checks") if record is not None and isinstance(record.get("checks"), list) else []
    return [r for r in rows if isinstance(r, Mapping) and r.get("status") in JUDGED_CHECK_STATUSES]


def checks_ran_at(receipt: Mapping[str, Any], run_dir: Path) -> tuple[datetime | None, str | None, datetime | None]:
    """When the checks behind a receipt ran, the stamp that says so, and the preflight record's own time.

    A receipt is bound to the preflight record next to it, and that record is stamped when its checks finished.
    A receipt closed weeks after its preflight is as old as the preflight. With no preflight record the receipt's
    own stamp is all there is. A record without a readable stamp gives no time at all.
    """
    if (run_dir / PREFLIGHT_FILENAME).is_file():
        record, _err = load_preflight_record(run_dir)
        raw = record.get("timestamp_utc") if record is not None else None
        ran = _parse_utc(raw)
        written = _parse_utc(receipt.get("timestamp_utc"))
        if ran is None:
            return None, None, None
        # A record stamped after its own receipt cannot make the receipt younger than it says it is.
        if written is not None and written < ran:
            return written, receipt.get("timestamp_utc"), ran
        return ran, raw, ran
    return _parse_utc(receipt.get("timestamp_utc")), receipt.get("timestamp_utc"), None


def _not_a_clean_close(receipt: Mapping[str, Any]) -> str | None:
    """Why a valid receipt did not close its run cleanly (`None` when it did)."""
    outcome = receipt.get("outcome")
    if outcome == "BLOCKED":
        return "BLOCKED: the run reached no verdict"
    if outcome not in CLEAN_CLOSE_OUTCOMES:
        return f"outcome {outcome!r} closes nothing"
    if outcome == "PARKED" and receipt.get("park_basis") != PARK_HUMAN_QUEUE:
        detail = _PARK_FINDING_DETAIL.get(str(receipt.get("park_basis")), f"PARKED on {receipt.get('park_basis')!r}")
        return f"{detail}: not a clean close"
    return None


def _receipt_row(
    receipt: Mapping[str, Any],
    *,
    run_dir: Path,
    kind: str,
    problems: Sequence[str],
    resolver: _CommitResolver,
    now: datetime,
) -> dict[str, Any]:
    judged = receipt.get("judged") if isinstance(receipt.get("judged"), Mapping) else {}
    head_sha = judged.get("head_sha") if isinstance(judged.get("head_sha"), str) else None
    written = _parse_utc(receipt.get("timestamp_utc"))
    ran_at, ran_stamp, record_at = checks_ran_at(receipt, run_dir)
    resolvable = resolver.resolves(head_sha) if head_sha else None
    behind: int | None = None
    if head_sha and resolvable and resolver.repo_root is not None:
        raw = _git(resolver.repo_root, ["rev-list", "--count", f"{head_sha}..HEAD"])
        behind = int(raw) if raw is not None and raw.isdigit() else None
    age_days = round((now - ran_at).total_seconds() / 86400.0, 2) if ran_at else None
    in_future = any(t is not None and (t - now).total_seconds() > FUTURE_TOLERANCE_S for t in (written, record_at))
    judged_checks = len(_judged_rows(receipt, run_dir)) if kind == "valid" else 0
    unclean = _not_a_clean_close(receipt) if kind == "valid" else None

    # Fresh evidence is a valid receipt that closed cleanly over checks judged on a clean checkout at a commit git
    # can find.
    not_fresh: str | None = None
    if kind != "valid":
        not_fresh = f"receipt is {kind}"
    elif receipt.get("outcome") == "BLOCKED":
        not_fresh = unclean
    elif judged_checks == 0:
        not_fresh = "no check in it reached a verdict"
    elif unclean:
        not_fresh = unclean
    elif judged.get("tree_state") != "clean":
        not_fresh = (
            f"it judged a checkout whose tree state was {judged.get('tree_state')!r}: uncommitted changes are not "
            "evidence for the commit it names"
        )
    elif not head_sha:
        not_fresh = "it names no commit"
    elif resolvable is None:
        not_fresh = "there is no git checkout to resolve its commit against"
    elif not resolvable:
        not_fresh = f"git cannot find its commit {head_sha}"
    elif not resolver.on_main_line(head_sha):
        not_fresh = f"its commit {head_sha} is on a branch that is in neither HEAD nor main"
    elif in_future:
        not_fresh = f"it is stamped in the future ({receipt.get('timestamp_utc')})"
    elif age_days is None:
        not_fresh = "neither it nor its preflight record says when the checks ran"
    return {
        "run_id": run_dir.name,
        "kind": kind,
        "outcome": receipt.get("outcome"),
        "park_basis": receipt.get("park_basis"),
        "reason": receipt.get("reason"),
        "launch": receipt.get("launch"),
        "commit": head_sha,
        "commit_resolvable": resolvable,
        "tree_state": judged.get("tree_state"),
        "commits_behind_head": behind,
        "timestamp_utc": receipt.get("timestamp_utc"),
        "checks_ran_at_utc": ran_stamp,
        "timestamp_in_future": in_future,
        "age_days": age_days,
        "clean_close": kind == "valid" and unclean is None,
        "judged_checks": judged_checks,
        "counts_as_fresh": not_fresh is None,
        "not_fresh_reason": not_fresh,
        "problems": list(problems),
        "path": str(run_dir / RECEIPT_FILENAME),
    }


def _sort_key(row: Mapping[str, Any]) -> tuple[str, str]:
    return (str(row.get("timestamp_utc") or ""), str(row.get("run_id") or ""))


def _open_run(run_dir: Path) -> dict[str, Any] | None:
    """What a run folder with a preflight record and no receipt says (`None` when it holds no preflight record)."""
    if not (run_dir / PREFLIGHT_FILENAME).is_file():
        return None
    record, err = load_preflight_record(run_dir)
    if record is None:
        return {"run_id": run_dir.name, "outcome": None, "timestamp_utc": None, "problem": f"preflight record is unreadable: {err}"}
    judged = record.get("judged") if isinstance(record.get("judged"), Mapping) else {}
    return {
        "run_id": run_dir.name,
        "outcome": record.get("outcome"),
        "timestamp_utc": record.get("timestamp_utc"),
        "commit": judged.get("head_sha"),
        "reason": record.get("reason"),
        "problem": None,
    }


_PARK_FINDING_DETAIL = {
    PARK_DEFECTS_UNRESOLVED: "PARKED over a preflight that found defects: nothing was fixed or staged",
    PARK_NO_VERDICT: "PARKED over a preflight that reached no verdict (BLOCKED)",
    PARK_NOTHING_EXECUTED: "PARKED with no preflight record and no executed check: a bare claim",
}


def audit_receipts(
    receipts_root: Path,
    *,
    repo_root: Path | None = None,
    agent_ids: Sequence[str] | None = None,
    max_age_days: float | None = None,
    now: datetime | None = None,
    allow_missing_root: bool = False,
    cutover: datetime | None = None,
) -> dict[str, Any]:
    """Validate every receipt under `receipts_root` and summarize the newest one per agent. Never writes.

    A receipts root that does not exist is `NOT_CHECKED` (nothing was audited) unless `allow_missing_root` says an
    absent root means "no receipts yet".
    """
    root = Path(receipts_root)
    clock = now or datetime.now(timezone.utc)
    agents = tuple(agent_ids) if agent_ids is not None else expected_agent_ids()
    resolver = _CommitResolver(repo_root)
    root_exists = root.is_dir()

    findings: list[dict[str, Any]] = []
    per_agent: dict[str, dict[str, Any]] = {}
    totals = {"receipts": 0, "valid": 0, "legacy": 0, "invalid": 0, "open_runs": 0}
    on_disk = sorted(p.name for p in root.iterdir() if p.is_dir()) if root_exists else []
    not_checked = not root_exists and not allow_missing_root

    for agent_id in sorted(set(agents) | set(on_disk)) if not not_checked else []:
        rows: list[dict[str, Any]] = []
        open_rows: list[dict[str, Any]] = []
        agent_dir = root / agent_id
        for run_dir in sorted(p for p in agent_dir.iterdir() if p.is_dir()) if agent_dir.is_dir() else []:
            receipt_path = run_dir / RECEIPT_FILENAME
            if not receipt_path.is_file():
                opened = _open_run(run_dir)
                if opened is not None:
                    open_rows.append(opened)
                continue
            receipt, err = _load_json_object(receipt_path)
            if receipt is None:
                kind, problems, receipt = "invalid", [f"receipt is unreadable: {err}"], {}
            else:
                kind, problems = validate_receipt(receipt, run_dir, repo_root=repo_root, cutover=cutover)
            row = _receipt_row(receipt, run_dir=run_dir, kind=kind, problems=problems, resolver=resolver, now=clock)
            rows.append(row)
            for problem in problems:
                findings.append(
                    {"type": "INVALID_RECEIPT", "agent_id": agent_id, "run_id": run_dir.name, "detail": problem}
                )
            if kind == "valid" and row["timestamp_in_future"]:
                findings.append(
                    {"type": "FUTURE_TIMESTAMP", "agent_id": agent_id, "run_id": run_dir.name,
                     "detail": f"receipt is stamped {row['timestamp_utc']}, later than the audit clock"}
                )
            if kind == "valid" and row["commit"] and row["commit_resolvable"] is False:
                findings.append(
                    {"type": "UNRESOLVABLE_COMMIT", "agent_id": agent_id, "run_id": run_dir.name,
                     "detail": f"git cannot find the commit this receipt says was judged ({row['commit']})"}
                )
        rows.sort(key=_sort_key)
        open_runs = len(open_rows)
        valid_rows = [r for r in rows if r["kind"] == "valid"]
        fresh_rows = [r for r in rows if r["counts_as_fresh"]]
        counts = {k: sum(1 for r in rows if r["kind"] == k) for k in ("valid", "legacy", "invalid")}
        totals["receipts"] += len(rows)
        totals["open_runs"] += open_runs
        for k, v in counts.items():
            totals[k] += v
        newest_valid = valid_rows[-1] if valid_rows else None
        newest_judged = fresh_rows[-1] if fresh_rows else None
        per_agent[agent_id] = {
            "expected": agent_id in agents,
            "receipt_counts": counts,
            "open_runs": open_runs,
            "open_run_details": open_rows,
            "newest": rows[-1] if rows else None,
            "newest_valid": newest_valid,
            "newest_judged": newest_judged,
        }
        if agent_id not in agents and rows:
            findings.append(
                {"type": "UNKNOWN_AGENT", "agent_id": agent_id, "run_id": None,
                 "detail": "receipts exist for an id that is not an assurance agent"}
            )
        # The agent's latest verdict is a park that closed nothing: say so until a later run reaches a verdict.
        # BLOCKED receipts written after it reached none, so they do not take the finding away.
        with_verdict = [r for r in valid_rows if r["outcome"] != "BLOCKED"]
        newest_verdict = with_verdict[-1] if with_verdict else None
        if newest_verdict is not None and newest_verdict["outcome"] == "PARKED":
            park_detail = _PARK_FINDING_DETAIL.get(str(newest_verdict.get("park_basis")))
            if park_detail:
                findings.append(
                    {"type": "PARKED_NOT_A_CLEAN_CLOSE", "agent_id": agent_id, "run_id": newest_verdict["run_id"],
                     "detail": f"{park_detail} (reason given: {newest_verdict.get('reason')})"}
                )
        # What the agent did after its newest clean close: a run that reached no verdict, or one left open over
        # defects, is its latest word, and an older clean receipt does not answer it.
        clean_at = _parse_utc(newest_judged.get("timestamp_utc")) if newest_judged else None
        behind = newest_judged.get("commits_behind_head") if newest_judged else None
        since = (
            f"its newest clean close ({newest_judged['run_id']}, {behind} commit(s) behind HEAD)"
            if newest_judged else "no clean close on record"
        )
        if newest_valid is not None and newest_valid["outcome"] == "BLOCKED" and newest_valid is not newest_judged:
            blocked_at = _parse_utc(newest_valid.get("timestamp_utc"))
            if clean_at is None or blocked_at is None or blocked_at >= clean_at:
                findings.append(
                    {"type": "LATEST_RUN_NO_VERDICT", "agent_id": agent_id, "run_id": newest_valid["run_id"],
                     "detail": f"the newest receipt is BLOCKED ({newest_valid.get('reason')}); {since} does not answer it"}
                )
        for opened in open_rows:
            if opened["problem"]:
                findings.append(
                    {"type": "OPEN_RUN_UNREADABLE", "agent_id": agent_id, "run_id": opened["run_id"], "detail": opened["problem"]}
                )
                continue
            what = OPEN_RUN_FINDING_OUTCOMES.get(str(opened["outcome"]))
            opened_at = _parse_utc(opened.get("timestamp_utc"))
            # A record with no readable stamp, or one stamped in the same second as the clean close, cannot be
            # shown to predate it, so it is reported.
            if what and (clean_at is None or opened_at is None or opened_at >= clean_at):
                findings.append(
                    {"type": "OPEN_RUN_NOT_CLOSED", "agent_id": agent_id, "run_id": opened["run_id"],
                     "detail": f"a preflight ({opened['outcome']}) {what}, and the run has no receipt; {since} does not answer it"}
                )
        if max_age_days is not None and agent_id in agents:
            age = newest_judged.get("age_days") if newest_judged else None
            if age is None or age > max_age_days:
                if newest_judged is not None:
                    state = f"newest judged receipt is {age} days old"
                elif newest_valid is not None:
                    state = (
                        "has no receipt in which checks were judged at a commit git can find "
                        f"(newest valid receipt {newest_valid['run_id']}: {newest_valid['not_fresh_reason']})"
                    )
                else:
                    state = "has no valid receipt"
                findings.append(
                    {"type": "STALE_OR_MISSING_RECEIPT", "agent_id": agent_id,
                     "run_id": newest_judged.get("run_id") if newest_judged else None,
                     "detail": f"{state} (limit {max_age_days} days)"}
                )

    status = "NOT_CHECKED" if not_checked else ("FAIL" if findings else "PASS")
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "status": status,
        "is_clean": status == "PASS",
        "receipts_root": str(root),
        "receipts_root_exists": root_exists,
        "not_checked_reason": f"receipts root does not exist: {root}" if not_checked else None,
        "repo_root": str(repo_root) if repo_root is not None else None,
        "head_sha": resolver.head,
        "max_age_days": max_age_days,
        "legacy_cutover_utc": (cutover or legacy_cutover()).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "checked_at_utc": clock.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "totals": totals,
        "agents": per_agent,
        "finding_count": len(findings),
        "findings": findings,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit on-demand assurance run receipts (read-only).")
    parser.add_argument(
        "receipts_root",
        type=Path,
        help="Receipts directory to audit, normally <primary_root>/.local/sidecar_runs.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Git checkout used to resolve commits and count commits behind HEAD (default: the checkout holding this tool).",
    )
    parser.add_argument(
        "--max-age-days",
        type=float,
        default=None,
        help="Fail when any assurance agent has no receipt newer than this many days in which checks were judged.",
    )
    parser.add_argument(
        "--allow-missing-root",
        action="store_true",
        help="Audit a receipts directory that does not exist as empty instead of reporting NOT_CHECKED (exit 2).",
    )
    parser.add_argument("--json", action="store_true", help="Emit the full JSON report.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = (args.repo_root or Path(__file__).resolve().parents[1]).resolve()
    report = audit_receipts(
        args.receipts_root,
        repo_root=repo_root,
        max_age_days=args.max_age_days,
        allow_missing_root=bool(args.allow_missing_root),
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[{report['status']}] sidecar receipts: {report['totals']['valid']} valid, "
            f"{report['totals']['legacy']} legacy, {report['totals']['invalid']} invalid "
            f"under {report['receipts_root']}"
        )
        if report["status"] == "NOT_CHECKED":
            print(f"  - {report['not_checked_reason']} (pass --allow-missing-root to audit it as empty)", file=sys.stderr)
        for agent_id, row in report["agents"].items():
            newest = row["newest"]
            if newest is None:
                print(f"  {agent_id}: no receipt")
                continue
            print(
                f"  {agent_id}: {newest['outcome']} ({newest['kind']}) commit={str(newest['commit'])[:10]} "
                f"tree={newest['tree_state']} behind={newest['commits_behind_head']} age_days={newest['age_days']} "
                f"fresh={newest['counts_as_fresh']}"
            )
        for f in report["findings"]:
            print(f"  - [{f['type']}] {f['agent_id']} {f['run_id'] or ''}: {f['detail']}", file=sys.stderr)
    if report["status"] == "NOT_CHECKED":
        return EXIT_NOT_CHECKED
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
