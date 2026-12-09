#!/usr/bin/env python3
"""Render and verify the on-demand automation catalog from its single source of truth.

The only hand-edited definition of the on-demand assurance automations is
`EXPECTED_AGENTS_SIDECARS` in `tools/validate_sidecar_separation.py`. This tool:

1. Regenerates the roster tables inside managed `BEGIN GENERATED` / `END GENERATED`
   blocks (`--write`), so the tables are never retyped by hand.
2. Fails closed (`--check`) when a managed block is stale or hand-edited, or when any
   governed document states an automation count, `k/N` ordinal, or Tier 2 stage count
   that disagrees with the source (digits or number words, any phrasing).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.validate_sidecar_separation import EXPECTED_AGENTS_SIDECARS  # noqa: E402

GENERATOR_HINT = "edit EXPECTED_AGENTS_SIDECARS in tools/validate_sidecar_separation.py, then run tools/render_automation_catalog.py --write"

_NUMBER_WORDS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_NUM = r"(\d+|" + "|".join(_NUMBER_WORDS) + r")"
_QUALIFIER = r"(?:consolidated|on-demand|disabled|manual|mece|ui|automation|assurance|judgment-heavy|`agents-\*`|scheduled|sidecar)"
_NOUN = r"(?:launchers?|workflows?|automations?|agents?|prompts?|sidecars?|specifications?|specs?)"

COUNT_CLAIM_RES: tuple[re.Pattern[str], ...] = (
    re.compile(rf"\b{_NUM}\s+(?:{_QUALIFIER}[\s,]+)+(?:[\w`*-]+\s+){{0,3}}?{_NOUN}\b", re.IGNORECASE),
    re.compile(rf"\b(?:consolidated|master|mece)\s+{_NUM}-agent\b", re.IGNORECASE),
    re.compile(rf"\b{_NUM}-agent\s+(?:on-demand|causal|mece|catalog|roster|automation)\b", re.IGNORECASE),
)
ORDINAL_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\*\*(\d+)/(\d+)\*\*"),
    re.compile(r"\(`(\d+)/(\d+)`\)"),
    re.compile(r"Order:\s*(\d+)/(\d+)"),
)
STAGE_COUNT_RE = re.compile(rf"\b{_NUM}\s+risk-tiered\s+stages\b", re.IGNORECASE)

GOVERNED_DOC_GLOBS: tuple[str, ...] = (
    "AGENTS.md",
    ".agents/rules/*.md",
    ".agents/skills/*/SKILL.md",
    "automations/prompts/*.md",
    "docs/SVP_ENGINEERING_GOVERNANCE_README.md",
    "tools/validate_sidecar_separation.py",
    "tools/render_automation_catalog.py",
)


def _to_int(token: str) -> int:
    low = token.lower()
    return _NUMBER_WORDS[low] if low in _NUMBER_WORDS else int(token)


def _auditors(spec: dict[str, Any]) -> list[str]:
    return [str(spec["deterministic_entrypoint"]), *[str(e) for e in spec.get("secondary_entrypoints") or ()]]


def build_routing_roster_table(catalog: dict[str, dict[str, Any]]) -> str:
    total = len(catalog)
    lines = [
        "| Order | UI Automation Name | Workflow ID | Consolidated Skill | Deterministic Auditor(s) | Canonical Thin Prompt | On-Demand Triggers |",
        "| :---: | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for idx, (wid, spec) in enumerate(catalog.items(), start=1):
        auditors = ", ".join(f"`{a}`" for a in _auditors(spec))
        triggers = ", ".join(f'`"{t}"`' for t in spec.get("on_demand_triggers") or ())
        lines.append(
            f"| **{idx}/{total}** | `{spec['display_name']}` | `{wid}` | `{spec['skill_label']}` | {auditors} | "
            f"`automations/prompts/{spec['prompt_file']}` | {triggers} |"
        )
    return "\n".join(lines)


def build_shared_sequence_table(catalog: dict[str, dict[str, Any]]) -> str:
    total = len(catalog)
    lines = [
        "| Order | Stage | Workflow ID | Consolidated Skill | Deterministic Auditor(s) | Canonical Thin Prompt |",
        "| :---: | :---: | :--- | :--- | :--- | :--- |",
    ]
    for idx, (wid, spec) in enumerate(catalog.items(), start=1):
        auditors = ", ".join(f"`{a}`" for a in _auditors(spec))
        lines.append(
            f"| **{idx}/{total}** | **{spec['stage_label']}** | `{wid}` | `{spec['skill_label']}` | {auditors} | "
            f"`automations/prompts/{spec['prompt_file']}` |"
        )
    return "\n".join(lines)


MANAGED_BLOCKS: dict[str, tuple[str, Callable[[dict[str, dict[str, Any]]], str]]] = {
    ".agents/rules/sidecar-automation-routing.md": ("automation-roster", build_routing_roster_table),
    "automations/prompts/_shared_governance_contract.md": ("automation-sequence", build_shared_sequence_table),
}


def _block_re(block_id: str) -> re.Pattern[str]:
    return re.compile(
        rf"(<!-- BEGIN GENERATED {re.escape(block_id)}:[^>]*-->\n)(.*?)(\n<!-- END GENERATED {re.escape(block_id)} -->)",
        re.DOTALL,
    )


def render_block(text: str, block_id: str, body: str) -> tuple[str, bool]:
    """Return (new_text, found) with the managed block body replaced."""
    pat = _block_re(block_id)
    if not pat.search(text):
        return text, False
    return pat.sub(lambda m: f"{m.group(1)}{body}{m.group(3)}", text, count=1), True


def _readiness_stage_count(repo_root: Path) -> int | None:
    pol = repo_root / "config" / "governance" / "risk_lanes_policy.json"
    if not pol.is_file():
        return None
    try:
        doc = json.loads(pol.read_text(encoding="utf-8"))
        return len((doc.get("lanes") or {}).get("2", {}).get("readiness_stages") or []) or None
    except (OSError, json.JSONDecodeError):
        return None


def _iter_governed_docs(repo_root: Path) -> list[Path]:
    seen: list[Path] = []
    for pattern in GOVERNED_DOC_GLOBS:
        for fp in sorted(repo_root.glob(pattern)):
            if fp.is_file() and fp not in seen:
                seen.append(fp)
    return seen


def audit_automation_catalog(
    repo_root: Path = REPO_ROOT,
    catalog: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify managed blocks are fresh and every governed count/ordinal claim matches the source."""
    root = repo_root.resolve()
    cat = catalog if catalog is not None else EXPECTED_AGENTS_SIDECARS
    total = len(cat)
    stage_total = _readiness_stage_count(root)
    findings: list[str] = []

    for rel, (block_id, builder) in MANAGED_BLOCKS.items():
        fp = root / rel
        if not fp.is_file():
            continue
        text = fp.read_text(encoding="utf-8")
        m = _block_re(block_id).search(text)
        if not m:
            findings.append(f"{rel}: missing managed block '{block_id}' ({GENERATOR_HINT})")
            continue
        if m.group(2) != builder(cat):
            findings.append(f"{rel}: managed block '{block_id}' is stale or hand-edited ({GENERATOR_HINT})")

    for fp in _iter_governed_docs(root):
        rel = fp.relative_to(root).as_posix()
        for lineno, line in enumerate(fp.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
            for pat in COUNT_CLAIM_RES:
                for cm in pat.finditer(line):
                    claimed = _to_int(cm.group(1))
                    if claimed != total:
                        findings.append(f"{rel}:{lineno}: claims '{cm.group(0)}' but the catalog defines {total} automations")
            for pat in ORDINAL_RES:
                for om in pat.finditer(line):
                    if int(om.group(2)) != total:
                        findings.append(f"{rel}:{lineno}: ordinal '{om.group(0)}' disagrees with catalog size {total}")
            if stage_total is not None:
                for sm in STAGE_COUNT_RE.finditer(line):
                    if _to_int(sm.group(1)) != stage_total:
                        findings.append(f"{rel}:{lineno}: claims '{sm.group(0)}' but Tier 2 defines {stage_total} stages")

    prompts_dir = root / "automations" / "prompts"
    for idx, (wid, spec) in enumerate(cat.items(), start=1):
        pfile = prompts_dir / str(spec["prompt_file"])
        if not pfile.is_file():
            continue
        head = pfile.read_text(encoding="utf-8").splitlines()[:3]
        expected = f"{idx}/{total}"
        if not any(f"(`{expected}`)" in ln or f"Order: {expected}" in ln for ln in head):
            findings.append(f"automations/prompts/{spec['prompt_file']}: header must declare position '{expected}' for {wid}")

    return {
        "status": "PASS" if not findings else "FAIL",
        "is_clean": not findings,
        "catalog_size": total,
        "readiness_stage_count": stage_total,
        "finding_count": len(findings),
        "findings": findings,
    }


def write_catalog(repo_root: Path = REPO_ROOT) -> list[str]:
    root = repo_root.resolve()
    changed: list[str] = []
    for rel, (block_id, builder) in MANAGED_BLOCKS.items():
        fp = root / rel
        if not fp.is_file():
            continue
        text = fp.read_text(encoding="utf-8")
        new_text, found = render_block(text, block_id, builder(EXPECTED_AGENTS_SIDECARS))
        if found and new_text != text:
            fp.write_text(new_text, encoding="utf-8")
            changed.append(rel)
    return changed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Regenerate managed catalog blocks in place")
    mode.add_argument("--check", action="store_true", help="Fail when blocks or count claims drift (default)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.write:
        for rel in write_catalog(args.repo_root):
            print(f"[WRITE] regenerated {rel}")
    report = audit_automation_catalog(args.repo_root)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"[{report['status']}] automation catalog ({report['catalog_size']} automations, {report['finding_count']} findings)")
        for f in report["findings"]:
            print(f"  - {f}")
    return 0 if report["is_clean"] else 1


if __name__ == "__main__":
    from tools.bounded_execution import install_stack_dump_handler  # R-TRIAGE: SIGUSR1 dumps all stacks

    install_stack_dump_handler()
    sys.exit(main())
