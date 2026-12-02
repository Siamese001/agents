#!/usr/bin/env python3
"""Agents Unified Hook & Hermetic CI Gate Runner."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import _standalone_dsse_merge_authority as dsse_gate  # noqa: E402, F401
import _standalone_egress_gate as egress_gate  # noqa: E402, F401
import _standalone_post_fork_rebinding as post_fork  # noqa: E402, F401
import _standalone_pr_queue_solver as q_solver  # noqa: E402, F401
import _standalone_pr_queue_verifier as q_verifier  # noqa: E402, F401
import _standalone_pr_worktree as pr_wt  # noqa: E402, F401
import _standalone_prompt_lease_linters as lease_linters  # noqa: E402, F401
import _standalone_qrels_taxonomy as qrels_tax  # noqa: E402, F401
import _standalone_security_purity as sec_purity  # noqa: E402
import _standalone_test_ratchet as test_ratchet  # noqa: E402, F401


def _run(cmd: Sequence[str]) -> int:
    return int(subprocess.run(list(cmd), cwd=REPO_ROOT, check=False, timeout=120).returncode)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Agents hook and CI gate runner.")
    parser.add_argument("--stage", required=True, choices=("pre-commit", "pre-merge-commit", "commit-msg", "ci"))
    parser.add_argument("--commit-msg-file", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.stage == "commit-msg":
        if not args.commit_msg_file or not args.commit_msg_file.is_file():
            return 1
        ok, msg = sec_purity.validate_commit_message(args.commit_msg_file.read_text(encoding="utf-8"))
        if not ok:
            print(f"[FAIL] {msg}")
            return 1
        return 0

    if args.stage in ("pre-commit", "pre-merge-commit"):
        wt_viols = sec_purity.lint_staged_worktrees(REPO_ROOT)
        if wt_viols:
            for v in wt_viols:
                print(f"[FAIL] {v}")
            return 1
        return _run([sys.executable, str(TOOLS_DIR / "audit_nine_layer_governance.py"), "--check"])

    if args.stage == "ci":
        rc = _run([sys.executable, str(TOOLS_DIR / "audit_nine_layer_governance.py"), "--check"])
        if rc != 0:
            return rc
        return _run([sys.executable, str(TOOLS_DIR / "_standalone_egress_gate.py"), "--repo", str(REPO_ROOT), "--worktree-head", "--json"])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
