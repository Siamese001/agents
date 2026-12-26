#!/usr/bin/env python3
"""Render and verify the on-demand automation catalog from its single source of truth.

Hand-edited sources: `EXPECTED_AGENTS_SIDECARS` in `tools/validate_sidecar_separation.py` (the roster),
`AGENT_SPECS` in `tools/run_sidecar.py` (the checks each agent runs), and `PROMPT_STAGE_ALLOWED_WRITE_PATHS` in
`tools/prompt_scope_isolation.py` (each agent's write scope). This tool:

1. Regenerates the roster tables and, inside each spec, the launch line, the preflight commands, the verdict rule,
   the provisioning step, the write scope and the preflight-check list, all inside managed
   `BEGIN GENERATED` / `END GENERATED` blocks (`--write`), so they are never retyped by hand.
2. Fails closed (`--check`) when a managed block is stale or hand-edited, when the hand-written rest of a spec no
   longer matches its pinned digest or tells the agent not to run its checks, or when any
   governed document states an automation count, `k/N` ordinal, or Tier 2 stage count
   that disagrees with the source (digits or number words, any phrasing).
3. Prints the digests of the hand-written text (`--print-pins`) for a reviewer to paste into
   `SPEC_HANDWRITTEN_SHA256`; `--write` never changes a pin.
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

from tools.prompt_scope_isolation import PROMPT_STAGE_ALLOWED_WRITE_PATHS  # noqa: E402
from tools.validate_sidecar_separation import (  # noqa: E402
    EXPECTED_AGENTS_SIDECARS,
    SHARED_CONTRACT_FILE,
    SPEC_GENERATED_BLOCK_IDS,
    audit_handwritten_spec_text,
    delegated_entrypoints,
    direct_entrypoints,
    executed_pytest_targets,
    generated_block_ids_for,
    generated_block_re,
    handwritten_sha256,
    load_executed_checks,
)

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
    return direct_entrypoints(spec)


def _join_code(items: Sequence[str]) -> str:
    quoted = [f"`{item}`" for item in items]
    if len(quoted) <= 2:
        return " and ".join(quoted)
    return ", ".join(quoted[:-1]) + f", and {quoted[-1]}"


SCOPE_BLOCK_ID = "write-scope"
CHECKS_BLOCK_ID = "preflight-checks"
LAUNCH_BLOCK_ID = "launch-detect"
COMMANDS_BLOCK_ID = "preflight-commands"
VERDICT_BLOCK_ID = "preflight-verdict"
PROVISION_BLOCK_ID = "provision-step"
_TEMPLATE_HINT = "edit the template in tools/render_automation_catalog.py, then run tools/render_automation_catalog.py --write"
SPEC_BLOCK_HINTS: dict[str, str] = {
    LAUNCH_BLOCK_ID: _TEMPLATE_HINT,
    COMMANDS_BLOCK_ID: _TEMPLATE_HINT,
    VERDICT_BLOCK_ID: _TEMPLATE_HINT,
    PROVISION_BLOCK_ID: _TEMPLATE_HINT,
    SCOPE_BLOCK_ID: "edit PROMPT_STAGE_ALLOWED_WRITE_PATHS in tools/prompt_scope_isolation.py, then run tools/render_automation_catalog.py --write",
    CHECKS_BLOCK_ID: "edit AGENT_SPECS in tools/run_sidecar.py (delegated tools: EXPECTED_AGENTS_SIDECARS), then run tools/render_automation_catalog.py --write",
}


_RUNNER = ".venv/bin/python tools/run_sidecar.py --agent"


def build_spec_launch_block(workflow_id: str) -> str:
    """The first instruction of every spec: ask the runner how the session was launched."""
    return (
        f"- Run `{_RUNNER} {workflow_id} --phase detect --json` first "
        "(reads the Claude desktop host-written session record; ignores prose claims)."
    )


def build_spec_commands_block(workflow_id: str) -> str:
    """The two commands of the read-only preflight, in order."""
    return (
        "```bash\n"
        f"{_RUNNER} {workflow_id} --phase detect --json\n"
        f"{_RUNNER} {workflow_id} --phase preflight --dry-run --json\n"
        "```"
    )


def build_spec_verdict_block(workflow_id: str) -> str:
    """What the preflight outcomes mean; the same sentence in every spec."""
    _ = workflow_id
    return (
        "`preflight.json` in the run folder lists `test_coverage` and `not_run`: `COMPLETE` means the listed checks "
        "passed, not that everything this agent owns was tested. `BLOCKED` means a check produced no verdict (timeout, "
        "crash, missing input); read its `reason` and `detail`, fix the environment or rerun, and do not provision a worktree."
    )


def build_spec_provision_block(workflow_id: str) -> str:
    """Phase 0: a worktree is provisioned only after the preflight asked for one."""
    return (
        "1. **Phase 0 (`Step 0.1`)**: Only when `--phase preflight --dry-run --json` returns `NEEDS_WORKTREE`, provision "
        f'an isolated worktree via `{_RUNNER} {workflow_id} --phase provision --run-id "<run_id>" --json` '
        "per `automations/prompts/_shared_governance_contract.md`."
    )


def build_spec_scope_block(workflow_id: str, stage_paths: dict[str, tuple[str, ...]] | None = None) -> str:
    """One spec's write-scope sentence, straight from the code map (same entries, same order)."""
    mapping = stage_paths if stage_paths is not None else PROMPT_STAGE_ALLOWED_WRITE_PATHS
    return f"- **MECE Single-Writer Scope (`{workflow_id}`)**: {_join_code(mapping.get(workflow_id, ()))}."


def _check_command(check: dict[str, Any]) -> str:
    args = list(check["args"])
    shown: list[str] = []
    skip = False
    for idx, arg in enumerate(args):
        if skip:
            skip = False
            continue
        if arg == "--repo-root" and idx + 1 < len(args):
            skip = True
            continue
        shown.append(arg)
    return " ".join([check["target"], *shown])


def build_spec_checks_block(workflow_id: str, spec: dict[str, Any], checks: Sequence[dict[str, Any]]) -> str:
    """One spec's list of the checks `--phase preflight` runs, straight from `AGENT_SPECS`."""
    scripts = [_check_command(c) for c in checks if c["kind"] != "pytest"]
    parts = [
        f"Checks executed by `--phase preflight` for `{workflow_id}` (generated from `AGENT_SPECS` in "
        f"`tools/run_sidecar.py`; nothing else runs): {_join_code(scripts)}"
    ]
    tests = executed_pytest_targets(checks)
    if tests:
        parts.append(f"pytest over {_join_code(tests)}")
    text = "; ".join(parts) + "."
    for parent, evidence, children in delegated_entrypoints(spec):
        via = "its own code" if evidence == parent else f"`{evidence}`"
        text += f" Run inside `{parent}` (per {via}): {_join_code(children)}."
    return text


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


def spec_block_builders(
    catalog: dict[str, dict[str, Any]],
    executed: dict[str, list[dict[str, Any]]],
) -> list[tuple[str, str, str]]:
    """(spec path, block id, expected body) for every generated block inside the per-agent specs."""
    out: list[tuple[str, str, str]] = []
    for wid, spec in catalog.items():
        rel = f"automations/prompts/{spec['prompt_file']}"
        bodies = {
            LAUNCH_BLOCK_ID: build_spec_launch_block(wid),
            SCOPE_BLOCK_ID: build_spec_scope_block(wid),
            COMMANDS_BLOCK_ID: build_spec_commands_block(wid),
            CHECKS_BLOCK_ID: build_spec_checks_block(wid, spec, executed.get(wid, [])),
            VERDICT_BLOCK_ID: build_spec_verdict_block(wid),
            PROVISION_BLOCK_ID: build_spec_provision_block(wid),
        }
        out.extend((rel, block_id, bodies[block_id]) for block_id in SPEC_GENERATED_BLOCK_IDS)
    return out


def compute_handwritten_pins(repo_root: Path = REPO_ROOT, catalog: dict[str, dict[str, Any]] | None = None) -> dict[str, str]:
    """Digest of the hand-written text of the shared contract and of every spec, as they are on disk now."""
    cat = catalog if catalog is not None else EXPECTED_AGENTS_SIDECARS
    pins: dict[str, str] = {}
    for name in (SHARED_CONTRACT_FILE, *[str(spec["prompt_file"]) for spec in cat.values()]):
        fp = repo_root.resolve() / "automations" / "prompts" / name
        if fp.is_file():
            pins[name] = handwritten_sha256(fp.read_text(encoding="utf-8"), generated_block_ids_for(name))
    return pins


def audit_generated_blocks(
    repo_root: Path = REPO_ROOT,
    catalog: dict[str, dict[str, Any]] | None = None,
    executed: dict[str, list[dict[str, Any]]] | None = None,
) -> list[str]:
    """Findings for every managed block that is missing, stale or hand-edited (the `--check` half the validator runs)."""
    root = repo_root.resolve()
    cat = catalog if catalog is not None else EXPECTED_AGENTS_SIDECARS
    ran = executed if executed is not None else load_executed_checks(root)
    findings: list[str] = []
    expected: list[tuple[str, str, str, str]] = [
        (rel, block_id, builder(cat), GENERATOR_HINT) for rel, (block_id, builder) in MANAGED_BLOCKS.items()
    ]
    expected += [(rel, block_id, body, SPEC_BLOCK_HINTS[block_id]) for rel, block_id, body in spec_block_builders(cat, ran)]
    for rel, block_id, body, hint in expected:
        fp = root / rel
        if not fp.is_file():
            continue
        m = _block_re(block_id).search(fp.read_text(encoding="utf-8"))
        if not m:
            findings.append(f"{rel}: missing managed block '{block_id}' ({hint})")
        elif m.group(2) != body:
            findings.append(f"{rel}: managed block '{block_id}' is stale or hand-edited ({hint})")
    return findings


def _block_re(block_id: str) -> re.Pattern[str]:
    return generated_block_re(block_id)


def adopt_block(text: str, block_id: str, body: str, hint: str) -> tuple[str, bool]:
    """Wrap `body` in a new managed block when it stands unmarked, on its own lines, exactly once in `text`."""
    framed = f"\n{text}"
    needle = f"\n{body}\n"
    if framed.count(needle) != 1:
        return text, False
    wrapped = f"\n<!-- BEGIN GENERATED {block_id}: {hint} -->\n{body}\n<!-- END GENERATED {block_id} -->\n"
    return framed.replace(needle, wrapped, 1)[1:], True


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

    try:
        findings.extend(audit_generated_blocks(root, cat))
    except ValueError as exc:
        findings.append(f"generated blocks not verifiable: {exc}")
    findings.extend(audit_handwritten_spec_text(root, cat))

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
    bodies: list[tuple[str, str, str]] = [
        (rel, block_id, builder(EXPECTED_AGENTS_SIDECARS)) for rel, (block_id, builder) in MANAGED_BLOCKS.items()
    ]
    bodies += spec_block_builders(EXPECTED_AGENTS_SIDECARS, load_executed_checks(root))
    for rel, block_id, body in bodies:
        fp = root / rel
        if not fp.is_file():
            continue
        text = fp.read_text(encoding="utf-8")
        new_text, found = render_block(text, block_id, body)
        if not found and block_id in SPEC_BLOCK_HINTS:
            # First adoption of a block: the generated text already stands in the spec, unmarked.
            new_text, found = adopt_block(text, block_id, body, SPEC_BLOCK_HINTS[block_id])
        if found and new_text != text:
            fp.write_text(new_text, encoding="utf-8")
            if rel not in changed:
                changed.append(rel)
    return changed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Regenerate managed catalog blocks in place")
    mode.add_argument("--check", action="store_true", help="Fail when blocks or count claims drift (default)")
    mode.add_argument(
        "--print-pins",
        action="store_true",
        help="Print the digests of the hand-written spec text for SPEC_HANDWRITTEN_SHA256 (changes no file)",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.print_pins:
        pins = compute_handwritten_pins(args.repo_root)
        if args.json:
            print(json.dumps(pins, indent=2))
        else:
            print("SPEC_HANDWRITTEN_SHA256: dict[str, str] = {")
            for name, digest in pins.items():
                print(f'    "{name}": "{digest}",')
            print("}")
        return 0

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
