#!/usr/bin/env python3
"""Owner commands for the career fact freeze. Run these in Terminal, not from a session.

    install         copy the check out of the repo, pin the hooks path, switch enforcement on
    set             accept the frozen files of main as the one accepted state. The list of what is frozen is
                    read from that commit's tools/career_fact_frozen_paths.py, never from a working file. If
                    the new list protects less than the one in force, nothing is accepted until you repeat the
                    command with --confirm-removed.
    allow <branch>  also accept the frozen files a branch would put on main (one-time allowance)
    lift            switch the freeze off (the state stays; ``set`` switches it back on)
    status          show what is installed and whether main matches

State lives outside every checkout, by default in ``~/.local/state/agents-fact-freeze``:
``freeze_check.sh`` (copied from main's ``tools/career_fact_freeze.sh``), ``paths``, ``accepted``,
``baseline``, ``gitconfig.inc``, the ``hooks`` folder and the optional ``lifted`` marker. The repo holds only
one marker, ``.git/fact_freeze_enforced``, whose single line is the state folder's absolute path. Without that
marker the tracked hook and the merge precheck behave as if this tool did not exist.

Why a hooks folder outside the repo: git runs hooks from the working tree, and a merge writes the merged files
to the working tree before it moves main. A branch that deletes or empties ``.githooks/reference-transaction``
would therefore switch the check off in the very merge that lands it. ``install`` points git at
``<state>/hooks`` instead. Its ``reference-transaction`` runs the installed check first and then the
checkout's own tracked hook; every other hook name is a pass-through to the checkout's own ``.githooks`` file,
so those hooks behave as they do today.

An allowance is a fingerprint of file names and contents, not a commit id, so the merge queue's rebase does not
void it. After the merge lands, run ``set`` again to return to one accepted state.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import subprocess
import sys
import types
from pathlib import Path
from typing import Sequence

STATE_ENV = "CAREER_FACT_FREEZE_STATE_DIR"
DEFAULT_STATE_DIR = Path("~/.local/state/agents-fact-freeze")
MARKER_NAME = "fact_freeze_enforced"
CHECK_NAME = "freeze_check.sh"
CHECK_SOURCE_REL = "tools/career_fact_freeze.sh"
FROZEN_SET_SOURCE_REL = "tools/career_fact_frozen_paths.py"
HOOKS_DIR_NAME = "hooks"
GIT_TIMEOUT_S = 30
CHECK_TIMEOUT_S = 90

# Hook names git looks up in core.hooksPath. Each gets a pass-through so the checkout's own hook still runs.
GIT_HOOK_NAMES: tuple[str, ...] = (
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit",
    "prepare-commit-msg", "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge",
    "pre-push", "pre-receive", "update", "proc-receive", "post-receive", "post-update", "push-to-checkout",
    "pre-auto-gc", "post-rewrite", "sendemail-validate", "post-index-change",
    "p4-changelist", "p4-prepare-changelist", "p4-post-changelist", "p4-pre-submit",
)  # fmt: skip

_PASS_THROUGH_HOOK = """#!/bin/sh
# Installed by tools/career_fact_freeze_admin.py. Runs the checkout's own tracked hook of the same name.
TOP="$(git rev-parse --show-toplevel 2>/dev/null)" || TOP=""
[ -n "$TOP" ] || TOP="$(pwd)"
HOOK="$TOP/.githooks/${0##*/}"
[ -x "$HOOK" ] || exit 0
exec "$HOOK" "$@"
"""

_REFERENCE_TRANSACTION_HOOK = """#!/bin/sh
# Installed by tools/career_fact_freeze_admin.py. The career fact freeze check runs from here, outside every
# checkout, so no commit, merge or working-tree edit can remove it. Then the checkout's own hook runs.
STATE_DIR='@STATE_DIR@'
UPDATES="$(cat)"
if [ "${1:-}" = "prepared" ]; then
    if [ ! -f "$STATE_DIR/freeze_check.sh" ]; then
        echo "[reference-transaction] FAIL CLOSED: career fact freeze is on but $STATE_DIR/freeze_check.sh is missing." >&2
        exit 2
    fi
    printf '%s\n' "$UPDATES" | /bin/sh "$STATE_DIR/freeze_check.sh" ref-update "$STATE_DIR" || exit $?
fi
TOP="$(git rev-parse --show-toplevel 2>/dev/null)" || TOP=""
[ -n "$TOP" ] || TOP="$(pwd)"
HOOK="$TOP/.githooks/reference-transaction"
[ -x "$HOOK" ] || exit 0
printf '%s\n' "$UPDATES" | "$HOOK" "$@"
"""


class FreezeAdminError(RuntimeError):
    """A command could not be carried out; the message is for the owner."""


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    proc = subprocess.run(["git", *args], cwd=str(repo), shell=False, capture_output=True, timeout=GIT_TIMEOUT_S)
    if check and proc.returncode != 0:
        raise FreezeAdminError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc


def _text(proc: subprocess.CompletedProcess[bytes]) -> str:
    return proc.stdout.decode("utf-8", "replace").strip()


def _write_atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    tmp.chmod(mode)
    os.replace(tmp, path)


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Freeze:
    """One repository plus one state folder."""

    def __init__(self, repo: Path, state_dir: Path | None) -> None:
        common = Path(_text(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))).resolve()
        if common.name != ".git":
            raise FreezeAdminError(f"{repo} is not a normal repository (shared git folder is {common}).")
        self.common_dir = common
        self.primary = common.parent
        self.marker = common / MARKER_NAME
        self.state_dir = self._resolve_state_dir(state_dir)
        self.check = self.state_dir / CHECK_NAME
        self.paths = self.state_dir / "paths"
        self.accepted = self.state_dir / "accepted"
        self.baseline = self.state_dir / "baseline"
        self.lifted = self.state_dir / "lifted"
        self.include = self.state_dir / "gitconfig.inc"
        self.hooks_dir = self.state_dir / HOOKS_DIR_NAME

    def _resolve_state_dir(self, explicit: Path | None) -> Path:
        if explicit is not None:
            chosen = explicit
        elif os.environ.get(STATE_ENV):
            chosen = Path(os.environ[STATE_ENV])
        elif self.marker_state_dir() is not None:
            chosen = self.marker_state_dir()  # type: ignore[assignment]
        else:
            chosen = DEFAULT_STATE_DIR
        resolved = Path(chosen).expanduser().resolve()
        if resolved == self.primary or self.primary in resolved.parents:
            raise FreezeAdminError(f"The state folder {resolved} is inside the repository; it must live outside it.")
        return resolved

    def marker_state_dir(self) -> Path | None:
        if not self.marker.is_file():
            return None
        lines = self.marker.read_text(encoding="utf-8").splitlines()
        return Path(lines[0]) if lines and lines[0].startswith("/") else None

    # -- the installed check ------------------------------------------------------------------------------

    def run_check(self, mode: str, target: str) -> subprocess.CompletedProcess[bytes]:
        if not self.check.is_file():
            raise FreezeAdminError(f"The check is not installed at {self.check}. Run install first.")
        return subprocess.run(
            ["/bin/sh", str(self.check), mode, str(self.state_dir), target],
            cwd=str(self.primary),
            shell=False,
            capture_output=True,
            timeout=CHECK_TIMEOUT_S,
        )

    def _checked(self, mode: str, target: str) -> str:
        proc = self.run_check(mode, target)
        if proc.returncode != 0:
            raise FreezeAdminError(proc.stderr.decode("utf-8", "replace").strip() or f"the check failed on {target}")
        return proc.stdout.decode("utf-8", "replace")

    def fingerprint(self, rev: str) -> str:
        value = self._checked("fingerprint", rev).strip()
        if not value:
            raise FreezeAdminError(f"The check returned no fingerprint for {rev}.")
        return value

    def sha(self, rev: str) -> str:
        return _text(_git(self.primary, "rev-parse", "--verify", f"{rev}^{{commit}}"))

    def source_bytes(self, rev: str) -> bytes | None:
        proc = _git(self.primary, "show", f"{rev}:{CHECK_SOURCE_REL}", check=False)
        return proc.stdout if proc.returncode == 0 else None

    def frozen_set_at(self, sha: str) -> types.ModuleType:
        """The frozen set definition as the commit ``sha`` holds it.

        A working copy of the definition is never used: an uncommitted edit, or a checkout of another branch,
        would otherwise decide what main protects.
        """
        proc = _git(self.primary, "show", f"{sha}:{FROZEN_SET_SOURCE_REL}", check=False)
        if proc.returncode != 0:
            raise FreezeAdminError(f"{sha[:12]} does not hold {FROZEN_SET_SOURCE_REL}; merge the freeze first.")
        name = f"career_fact_frozen_paths_at_{sha[:12]}"
        module = types.ModuleType(name)
        module.__file__ = str(self.primary / FROZEN_SET_SOURCE_REL)
        sys.modules[name] = module
        try:
            exec(compile(proc.stdout.decode("utf-8"), f"{sha[:12]}:{FROZEN_SET_SOURCE_REL}", "exec"), module.__dict__)  # noqa: S102
            for needed in ("static_problems", "state_file_lines", "loosened_lines", "resolve", "tracked_files", "open_patterns"):
                getattr(module, needed)
        except (SyntaxError, ImportError, AttributeError, NameError, TypeError, ValueError, UnicodeDecodeError) as exc:
            raise FreezeAdminError(f"{FROZEN_SET_SOURCE_REL} of {sha[:12]} could not be loaded: {exc}") from exc
        finally:
            sys.modules.pop(name, None)
        return module

    # -- commands -------------------------------------------------------------------------------------------

    def install(self, source_rev: str) -> int:
        source = self.source_bytes(source_rev)
        if not source:
            raise FreezeAdminError(f"{source_rev} does not hold {CHECK_SOURCE_REL}; merge the freeze check first.")
        hooks = self.primary / ".githooks"
        if not (hooks / "reference-transaction").is_file():
            raise FreezeAdminError(f"{hooks}/reference-transaction is missing in the primary checkout.")
        if "'" in str(self.state_dir) or "\n" in str(self.state_dir):
            raise FreezeAdminError(f"The state folder path {self.state_dir} holds a quote or a line break.")
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_atomic(self.check, source, 0o700)
        self.hooks_dir.mkdir(mode=0o700, exist_ok=True)
        names = sorted({*GIT_HOOK_NAMES, *(p.name for p in hooks.iterdir() if p.is_file() and not p.name.startswith("."))})
        for name in names:
            if name != "reference-transaction":
                _write_atomic(self.hooks_dir / name, _PASS_THROUGH_HOOK.encode("utf-8"), 0o700)
        wrapper = _REFERENCE_TRANSACTION_HOOK.replace("@STATE_DIR@", str(self.state_dir))
        _write_atomic(self.hooks_dir / "reference-transaction", wrapper.encode("utf-8"), 0o700)
        _write_atomic(self.include, f"[core]\n\thooksPath = {self.hooks_dir}\n".encode("utf-8"))
        shared_config = self.common_dir / "config"
        present = _git(self.primary, "config", "--file", str(shared_config), "--get-all", "include.path", check=False)
        if str(self.include) not in _text(present).splitlines():
            _git(self.primary, "config", "--file", str(shared_config), "--add", "include.path", str(self.include))
        _write_atomic(self.marker, f"{self.state_dir}\n".encode("utf-8"), 0o644)
        print(f"Installed the check from {source_rev} at {self.check}")
        print(f"Hooks path pinned to {self.hooks_dir} for every worktree without its own override.")
        print(f"Enforcement marker written: {self.marker}")
        if not self.accepted.is_file() or not self.accepted.read_text(encoding="utf-8").strip():
            print("No accepted state yet: main cannot move until you run 'set'.")
        return 0

    def set(self, rev: str, confirm_removed: bool = False) -> int:
        if not self.check.is_file():
            raise FreezeAdminError(f"The check is not installed at {self.check}. Run install first.")
        sha = self.sha(rev)
        definition = self.frozen_set_at(sha)
        problems = definition.static_problems(self.primary, sha)
        if problems:
            for problem in problems:
                print(f"PROBLEM: {problem}", file=sys.stderr)
            raise FreezeAdminError("The frozen set is not sound; nothing was accepted. Fix the entries above first.")
        new_lines = definition.state_file_lines()
        previous = self.paths.read_text(encoding="utf-8").splitlines() if self.paths.is_file() else []
        loosened = definition.loosened_lines(previous, new_lines) if previous else []
        if loosened:
            for line in loosened:
                print(f"LESS PROTECTED: {line}", file=sys.stderr)
            if not confirm_removed:
                raise FreezeAdminError(
                    f"The frozen set of {rev} protects less than the one in force ({len(loosened)} change(s) above); "
                    "nothing was accepted. If you mean it, run set again with --confirm-removed."
                )
            print(f"Confirmed by the owner: {len(loosened)} change(s) that protect less were accepted.")
        _write_atomic(self.paths, ("\n".join(new_lines) + "\n").encode("utf-8"))
        try:
            listing = self._checked("list", sha)
            fingerprint = self.fingerprint(sha)
        except FreezeAdminError:
            # Nothing was accepted, so the pattern list in force must stay the one the accepted state was made with.
            if previous:
                _write_atomic(self.paths, ("\n".join(previous) + "\n").encode("utf-8"))
            else:
                self.paths.unlink()
            raise
        _write_atomic(self.baseline, listing.encode("utf-8"))
        _write_atomic(self.accepted, f"{fingerprint} baseline {rev} {sha} {_now()}\n".encode("utf-8"))
        if self.lifted.exists():
            self.lifted.unlink()
        resolved = definition.resolve(definition.tracked_files(self.primary, sha))
        for pattern, files in resolved.items():
            print(f"{len(files):3d}  {pattern}")
            for path in files:
                print(f"       {path}")
        frozen = sorted({path for files in resolved.values() for path in files})
        print(f"Accepted {len(frozen)} frozen files of {rev} ({sha[:12]}), fingerprint {fingerprint}.")
        print("Left writable for grading: " + ", ".join(definition.open_patterns()))
        graded = getattr(definition, "graded_patterns", lambda: ())()
        if graded:
            print("Frozen on questions and passages only (grades may be saved): " + ", ".join(graded))
        return 0

    def allow(self, branch: str, onto: str) -> int:
        if not self.accepted.is_file() or not self.paths.is_file():
            raise FreezeAdminError("There is no accepted state yet. Run set first.")
        tip = self.sha(branch)
        fingerprints = {self.fingerprint(tip): f"allow {branch} tip {tip}"}
        merged = _git(self.primary, "merge-tree", "--write-tree", self.sha(onto), tip, check=False)
        merged_tree = _text(merged).splitlines()[0] if merged.returncode == 0 and _text(merged) else ""
        if merged_tree:
            fingerprints.setdefault(self.fingerprint(merged_tree), f"allow {branch} merged-into-{onto} {merged_tree}")
        else:
            print(f"Note: {branch} does not merge cleanly into {onto}; only its own frozen files were accepted.")
        known = {line.split(" ", 1)[0] for line in self.accepted.read_text(encoding="utf-8").splitlines() if line}
        added = [f"{value} {label} {_now()}" for value, label in fingerprints.items() if value not in known]
        if not added:
            print(f"The frozen files of {branch} already match an accepted state; nothing to add.")
            return 0
        body = self.accepted.read_text(encoding="utf-8")
        if body and not body.endswith("\n"):
            body += "\n"
        _write_atomic(self.accepted, (body + "\n".join(added) + "\n").encode("utf-8"))
        for line in added:
            print(f"Accepted: {line}")
        print("After the merge lands, run 'set' to return to one accepted state.")
        return 0

    def lift(self) -> int:
        if not self.state_dir.is_dir():
            raise FreezeAdminError(f"The state folder {self.state_dir} does not exist; nothing to lift.")
        _write_atomic(self.lifted, f"lifted {_now()}\n".encode("utf-8"))
        print(f"The career fact freeze is lifted ({self.lifted}). Run 'set' to switch it back on.")
        return 0

    def status(self, rev: str) -> int:
        print(f"Primary checkout : {self.primary}")
        print(f"State folder     : {self.state_dir} ({'present' if self.state_dir.is_dir() else 'missing'})")
        marker_dir = self.marker_state_dir()
        if not self.marker.is_file():
            print("Enforcement      : OFF (no marker; the hook and the merge precheck are inert)")
            return 0
        print(f"Enforcement      : ON, marker names {marker_dir}")
        healthy = marker_dir is not None and marker_dir.resolve() == self.state_dir
        if not healthy:
            print("PROBLEM: the marker names a different state folder than the one in use.")
        if not self.check.is_file():
            print("PROBLEM: the installed check is missing; every update of main is refused.")
            return 1
        if self.lifted.exists():
            print("Freeze           : LIFTED (nothing is checked)")
        source = self.source_bytes(rev)
        if source is None or source != self.check.read_bytes():
            healthy = False
            print(f"PROBLEM: the installed check differs from {rev}:{CHECK_SOURCE_REL}. Run install again.")
        accepted = [line for line in self.accepted.read_text(encoding="utf-8").splitlines() if line] if self.accepted.is_file() else []
        print(f"Accepted states  : {len(accepted)}")
        for line in accepted:
            print(f"   {line}")
        hooks = _text(_git(self.primary, "config", "--get", "core.hooksPath", check=False))
        print(f"Hooks path       : {hooks or '(unset)'}")
        if hooks != str(self.hooks_dir) or not (self.hooks_dir / "reference-transaction").is_file():
            healthy = False
            print(f"PROBLEM: the hooks path is not pinned to {self.hooks_dir}, or its hook is missing.")
        for mode, target, label in (("rev", rev, f"{rev} matches an accepted state"), ("worktree", str(self.primary), "primary working files match the last commit")):
            proc = self.run_check(mode, target)
            ok = proc.returncode == 0
            healthy = healthy and ok
            print(f"{'OK     ' if ok else 'PROBLEM'}: {label}")
            if not ok:
                print(proc.stderr.decode("utf-8", "replace").rstrip())
        return 0 if healthy else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Owner commands for the career fact freeze.")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Any checkout of the repository.")
    parser.add_argument("--state-dir", type=Path, default=None, help=f"State folder (default {DEFAULT_STATE_DIR}).")
    sub = parser.add_subparsers(dest="command", required=True)
    install = sub.add_parser("install", help="Copy the check out of the repo and switch enforcement on.")
    install.add_argument("--source-rev", default="main", help="Commit the check is copied from.")
    set_cmd = sub.add_parser("set", help="Accept the frozen files of main as the one accepted state.")
    set_cmd.add_argument("--rev", default="main")
    set_cmd.add_argument(
        "--confirm-removed",
        action="store_true",
        help="Accept a frozen set that protects less than the one in force (the changes are listed first).",
    )
    allow = sub.add_parser("allow", help="Also accept the frozen files a branch would put on main.")
    allow.add_argument("branch")
    allow.add_argument("--onto", default="main")
    sub.add_parser("lift", help="Switch the freeze off.")
    status = sub.add_parser("status", help="Show what is installed and whether main matches.")
    status.add_argument("--rev", default="main")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        freeze = Freeze(args.repo, args.state_dir)
        if args.command == "install":
            return freeze.install(args.source_rev)
        if args.command == "set":
            return freeze.set(args.rev, args.confirm_removed)
        if args.command == "allow":
            return freeze.allow(args.branch, args.onto)
        if args.command == "lift":
            return freeze.lift()
        return freeze.status(args.rev)
    except FreezeAdminError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired as exc:
        print(f"ERROR: a command did not finish in time: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
