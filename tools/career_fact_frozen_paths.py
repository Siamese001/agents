#!/usr/bin/env python3
"""The set of files that state career facts, derived from the loaders that read them.

While career facts are frozen for labeling, ``tools/career_fact_freeze.sh`` refuses any update of main whose
frozen files differ from a state the owner accepted. This module is the one place that says which files those
are. Every entry is a wildcard a fact loader uses, or the folder or file a loader's own path constant names,
and each entry carries the loader lines that prove it. Three checks keep the set honest:

* ``anchor_problems`` fails when a loader no longer holds the wildcard or path an entry was derived from.
* ``folder_sweep_problems`` fails when a tracked data file sits in a fact folder and no entry covers it.
* ``uncovered_loader_opens`` runs the real loaders in a child process and fails when one opens a tracked data
  file that no entry covers.

Patterns use shell ``case`` matching, where ``*`` also crosses ``/``. ``fnmatch.fnmatchcase`` matches the same
way, so the Python side and the sh check agree on every name. Both sides ignore case, because the macOS
checkout does: a file committed under ``Fact_Inventory/`` lands in ``fact_inventory/`` and the loaders read it.
The checkout also folds letters outside ASCII; the sh check refuses such a name in a frozen folder outright.

Three kinds of entry:

* Data: the files that state career facts.
* Code that decides which facts are read or held: the modules that carry the held bullet ids and held figures
  as constants (``HELD_LINE_MODULES``), and every loader module a data entry is anchored to
  (``LOADER_CODE_ROOTS``). Changing one of these needs the owner's ``allow``, like a fact file.
* Guards: the hook, the check, this module and the owner tool. This module is frozen so the set cannot be
  shrunk by a branch, and the owner's ``set`` reads it from the commit it accepts, never from a working file.

Label queues (``GRADED_LABEL_QUEUES``) are frozen on their questions and passages only. Saving a grade in the
labeling studio rewrites the queue file as well as the ledger: it stores ``GRADING_QUESTION_FIELDS`` on the
question and ``GRADING_CANDIDATE_FIELDS`` on the passage. Those fields are left out of the fingerprint, so
grading does not stop merges; every other byte of meaning in a queue is frozen.

What the freeze does NOT cover, stated plainly:

* Code outside the entries above. A caller that filters, rewrites or ignores what a loader returns, a prompt,
  or a test can change what is printed without touching a frozen file. The other merge gates own that.
* A new module that holds a held-line decision but is not listed in ``HELD_LINE_MODULES``.
* The feature modules in ``UNFROZEN_READERS``: each lists the career records with its own copy of the wildcard,
  but is edited too often to freeze. A branch could point one of them at other files.
* A git command that turns its hooks off. The merge precheck and the owner's status find such a main afterwards.
* The open label ledgers and the grading fields of the label queues, which grading writes.
* Files git ignores (graph databases, local build output) and anything outside the repository.
* A deletion of main, or a rename onto a main that does not exist: git does not show the hook a new commit.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
GIT_TIMEOUT_S = 30
TRACE_TIMEOUT_S = 420

_FACTS = "resume_graph_engine/src/apps_rg/fact_inventory"
_FACT_ARTIFACTS = "resume_graph_engine/artifacts/apps_rg/fact_inventory"
_FACT_CONFIG = "resume_graph_engine/src/apps_rg/config/fact_inventory"
_BASE_RESUME = "resume_graph_engine/src/apps_rg/resume/base"
_QRELS = "data/qrels"
# Defines the career record folder most readers import.
_BUNDLE_REGISTRY = "resume_graph_engine/src/apps_rg/runtime/sections/role_episode_bundle_registry.py"


@dataclass(frozen=True)
class Anchor:
    """A string a loader source file must still hold for the entry to stand."""

    source: str
    literal: str
    kind: str = "string"  # "string": a string constant holds the literal; "name": a name of that spelling is assigned


@dataclass(frozen=True)
class FrozenEntry:
    """One frozen wildcard or path, why it is frozen, and the loader lines it was derived from."""

    pattern: str
    why: str
    anchors: tuple[Anchor, ...]
    sweep_folder: str = ""


DATA_ENTRIES: tuple[FrozenEntry, ...] = (
    FrozenEntry(
        pattern=f"{_FACTS}/*_role_episode_bundles.json",
        why="Role episode bundles: the approved career records every reader finds by this wildcard.",
        anchors=(
            Anchor("infrastructure/config/career_record_reader.py", "*_role_episode_bundles.json"),
            Anchor("resume_graph_engine/src/apps_rg/runtime/candidate_record.py", "*_role_episode_bundles.json"),
            Anchor(_BUNDLE_REGISTRY, "ROLE_EPISODE_BUNDLE_DIR", "name"),
            Anchor(_BUNDLE_REGISTRY, "fact_inventory"),
            Anchor(_BUNDLE_REGISTRY, "*_role_episode_bundles.json"),
            Anchor("resume_graph_engine/src/apps_rg/runtime/sections/role_episode_metric_registry.py", "*_role_episode_bundles.json"),
            Anchor("resume_graph_engine/src/apps_rg/runtime/c0/allocator_employer_weights.py", "*_role_episode_bundles.json"),
            Anchor(f"{_FACTS}/metric_outcome_materializer.py", "*_role_episode_bundles.json"),
            Anchor("resume_graph_engine/src/apps_rg/runtime/fact_vectors_bootstrap.py", "*_role_episode_bundles.json"),
            Anchor(f"{_FACTS}/skills_graph/topology_engagements.py", "*_role_episode_bundles.json"),
        ),
    ),
    FrozenEntry(
        pattern=f"{_FACTS}/*role_episode_bundles.json",
        why="The wider bundle wildcard the graph health reader uses (no underscore before the name).",
        anchors=(Anchor(f"{_FACTS}/c03_graph_kpi_health.py", "*role_episode_bundles.json"),),
    ),
    FrozenEntry(
        pattern=f"{_FACTS}/*.json",
        why="Every JSON file in the fact folder: the skills ledger, capability and headline bundles, gap fill "
        "and graph contracts the graph build reads. The governed merge rebuilds the graph when this folder changes.",
        anchors=(
            Anchor("tools/pr_governance_core/lifecycle.py", "resume_graph_engine/src/apps_rg/fact_inventory/"),
            Anchor(f"{_FACTS}/master_skills_arsenal_ledger.py", "master_skills_arsenal_ledger.json"),
            Anchor(
                "resume_graph_engine/src/apps_rg/runtime/sections/competency_capability_registry.py",
                "competency_capability_bundles.json",
            ),
            Anchor(
                "resume_graph_engine/src/apps_rg/runtime/sections/headline_positioning_registry.py",
                "headline_positioning_bundles.json",
            ),
            Anchor(f"{_FACTS}/skills_graph/constants.py", "skill_seniority_proposals.json"),
        ),
        sweep_folder=_FACTS,
    ),
    FrozenEntry(
        pattern=f"{_FACT_ARTIFACTS}/*.json",
        why="The candidate skills fact ledger the graph build reads from the tracked artifacts folder.",
        anchors=(
            Anchor("tools/pr_governance_core/lifecycle.py", "resume_graph_engine/artifacts/apps_rg/fact_inventory/"),
            Anchor(f"{_FACTS}/candidate_fact_ledger.py", "master_candidate_skills_fact_ledger_20260518T1100Z.json"),
        ),
        sweep_folder=_FACT_ARTIFACTS,
    ),
    FrozenEntry(
        pattern=f"{_FACT_CONFIG}/*.yaml",
        why="Commercial claim eligibility: which commercial claims may print, and in which section.",
        anchors=(
            Anchor(
                f"{_FACTS}/commercial_claim_eligibility.py",
                "apps_rg/config/fact_inventory/commercial_claim_eligibility.yaml",
            ),
        ),
        sweep_folder=_FACT_CONFIG,
    ),
    FrozenEntry(
        pattern="resume_graph_engine/src/apps_rg/config/domain_contract/master_role_family_taxonomy.yaml",
        why="The role family taxonomy the graph build opens.",
        anchors=(Anchor(f"{_FACTS}/candidate_fact_ledger.py", "master_role_family_taxonomy.yaml"),),
    ),
    FrozenEntry(
        pattern=f"{_BASE_RESUME}/*.json",
        why="The base resume folder: the pointer, the resume it names and the fixed candidate details.",
        anchors=(
            Anchor("infrastructure/config/base_resume_reader.py", "active_base_resume_pointer.json"),
            Anchor("resume_graph_engine/src/apps_rg/runtime/resume_resolution.py", "candidate_static_profile"),
        ),
        sweep_folder=_BASE_RESUME,
    ),
    FrozenEntry(
        pattern="resume_graph_engine/artifacts/apps_rg/c0/fact_vectors_bootstrap_manifest.json",
        why="The fact-vector manifest: which career passages are loaded for each resume section.",
        anchors=(
            Anchor(
                "resume_graph_engine/src/apps_rg/runtime/fact_vector_readiness.py",
                "artifacts/apps_rg/c0/fact_vectors_bootstrap_manifest.json",
            ),
            Anchor(
                "resume_graph_engine/src/apps_rg/runtime/fact_vectors_bootstrap.py",
                "artifacts/apps_rg/c0/fact_vectors_bootstrap_manifest.json",
            ),
        ),
    ),
    FrozenEntry(
        pattern="outreach_engine/config/candidate_profile.json",
        why="The candidate profile: the career record ids the outreach sender may state.",
        anchors=(Anchor("outreach_engine/src/apps_lic/domain/models.py", "candidate_profile.json"),),
    ),
    FrozenEntry(
        pattern="config/governance/held_career_wording.json",
        why="The owner's record of held career wording. No production code reads it; the tests that keep held "
        "lines out of the graph do.",
        anchors=(
            Anchor(
                "resume_graph_engine/tests/unit/apps_rg/runtime/test_outcome_authority.py",
                "config/governance/held_career_wording.json",
            ),
        ),
    ),
    FrozenEntry(
        pattern=f"{_QRELS}/*.json",
        why="The label queues, question sets, partitions, calibration results and sealed holdouts people grade against.",
        anchors=(
            Anchor("ops_scripts/build_qrels_benchmark.py", "hitl_qrels_queue.v1.json"),
            Anchor("ops_scripts/build_outreach_qrels_benchmark.py", "outreach_hitl_qrels_queue.v1.json"),
            Anchor("infrastructure/candidate_evidence/qrels_runtime_loader.py", "data/qrels/calibration_bundle.v2.json"),
        ),
        sweep_folder=_QRELS,
    ),
)

# Modules that carry held-line decisions as Python constants. A branch that empties one of these restores a
# held line without touching a data file, so the module is frozen and the named constants must stay assigned.
HELD_LINE_MODULES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "infrastructure/config/base_resume_reader.py",
        ("HELD_BULLET_IDS", "HELD_FIGURES_BY_EMPLOYER"),
        "Held line code: the base resume bullet ids and figures the owner holds, and the base resume loader.",
    ),
    (
        "resume_graph_engine/src/apps_rg/runtime/contracts/metric_lexical_primitives.py",
        (
            "IBM_HELD_DOLLAR_FIGURES",
            "IBM_HELD_PERCENT_FIGURES",
            "IBM_HELD_SIGNLESS_DOLLAR_CONTEXT",
            "IBM_HELD_FIGURE_SLOT_EXEMPTIONS",
            "IBM_HELD_FIGURE_SECTIONS",
        ),
        "Held line code: the held figures the resume writer strips, and the sections it strips them from.",
    ),
)

# A loader module under one of these roots that a data entry is anchored to is frozen with the data: its path
# or wildcard constant decides which fact files are read.
LOADER_CODE_ROOTS: tuple[str, ...] = ("infrastructure/", "resume_graph_engine/src/", "outreach_engine/src/")


# The wildcards that list the career records. ``reader_problems`` fails when a module under ``LOADER_CODE_ROOTS``
# holds one and is neither frozen nor named here.
RECORD_WILDCARDS: tuple[str, ...] = ("*_role_episode_bundles.json", "*role_episode_bundles.json")
UNFROZEN_READERS: tuple[tuple[str, str], ...] = (
    ("resume_graph_engine/src/apps_rg/runtime/sections/competency_term_slots.py", "Feature code; imports the frozen folder."),
    ("resume_graph_engine/src/apps_rg/runtime/sections/executive_summary_v2/evidence_firewall.py", "Feature code with its own folder path."),
    ("resume_graph_engine/src/apps_rg/runtime/quality/rare_term_lexicon.py", "Feature code with its own folder path."),
    ("resume_graph_engine/src/apps_rg/runtime/assembly/full_resume_llm_coherence.py", "Feature code with its own folder path."),
    (f"{_FACTS}/apply_skill_section_eligibility_from_facts_20261208.py", "One-off script; no run starts it."),
)


def _held_line_entries() -> tuple[FrozenEntry, ...]:
    return tuple(
        FrozenEntry(pattern=source, why=why, anchors=tuple(Anchor(source, name, "name") for name in names))
        for source, names, why in HELD_LINE_MODULES
    )


def _loader_code_entries() -> tuple[FrozenEntry, ...]:
    held = {source for source, _names, _why in HELD_LINE_MODULES}
    by_source: dict[str, list[Anchor]] = {}
    for entry in DATA_ENTRIES:
        for anchor in entry.anchors:
            if anchor.source.endswith(".py") and anchor.source.startswith(LOADER_CODE_ROOTS) and anchor.source not in held:
                by_source.setdefault(anchor.source, []).append(anchor)
    return tuple(
        FrozenEntry(
            pattern=source,
            why="Loader code: holds the path or wildcard that decides which fact files are read.",
            anchors=tuple(dict.fromkeys(anchors)),
        )
        for source, anchors in sorted(by_source.items())
    )


GUARD_ENTRIES: tuple[FrozenEntry, ...] = (
    FrozenEntry(
        pattern=".githooks/reference-transaction",
        why="Guard: the hook every update of main runs. Frozen so a commit cannot remove the freeze call.",
        anchors=(Anchor(".githooks/reference-transaction", "fact_freeze_enforced"),),
    ),
    FrozenEntry(
        pattern="tools/career_fact_freeze.sh",
        why="Guard: the tracked source of the check. The merge precheck compares the installed copy with it.",
        anchors=(Anchor("tools/career_fact_freeze.sh", "career-fact-freeze"),),
    ),
    FrozenEntry(
        pattern="tools/career_fact_frozen_paths.py",
        why="Guard: this module, the definition of the frozen set. Frozen so a branch cannot drop an entry.",
        anchors=(Anchor("tools/career_fact_frozen_paths.py", "FROZEN_ENTRIES", "name"),),
    ),
    FrozenEntry(
        pattern="tools/career_fact_freeze_admin.py",
        why="Guard: the owner tool that writes the accepted state from the frozen set.",
        anchors=(Anchor("tools/career_fact_freeze_admin.py", "FROZEN_SET_SOURCE_REL", "name"),),
    ),
)

FROZEN_ENTRIES: tuple[FrozenEntry, ...] = (*DATA_ENTRIES, *_held_line_entries(), *_loader_code_entries(), *GUARD_ENTRIES)

# Label queues the labeling studio rewrites when a grade is saved. Exact names only. They stay frozen on their
# questions and passages; the fields below are what grading writes and are left out of the fingerprint. The sh
# check holds the same field names (tests compare the two).
GRADED_LABEL_QUEUES: tuple[tuple[str, str], ...] = (
    (f"{_QRELS}/hitl_qrels_queue.v1.json", "Label queue for the career graph; grading stores grades on it."),
    (f"{_QRELS}/resume_hitl_qrels_queue.v1.json", "Label queue for the resume; grading stores grades on it."),
    (f"{_QRELS}/outreach_hitl_qrels_queue.v1.json", "Label queue for outreach; grading stores grades on it."),
)
GRADING_QUESTION_FIELDS: tuple[str, ...] = ("status",)
GRADING_CANDIDATE_FIELDS: tuple[str, ...] = (
    "relevance_label",
    "forced_rank",
    "failure_tags",
    "canonical_failure_tags",
    "label_status",
)

# Open human label ledgers. Grading writes these, so they stay out of the fingerprint. Exact names only: a new
# file beside them is frozen like any other label file.
OPEN_LABEL_LEDGERS: tuple[tuple[str, str], ...] = (
    (f"{_QRELS}/qrels_human_label_ledger.v1.json", "Open human label ledger for the career graph queue."),
    (f"{_QRELS}/resume_qrels_human_label_ledger.v1.json", "Open human label ledger for the resume queue."),
    (f"{_QRELS}/outreach_qrels_human_label_ledger.v1.json", "Open human label ledger for the outreach queue."),
    (
        f"{_QRELS}/human_labels_on_changed_wording.v1.json",
        "Archive the queue builder appends human labels to when wording changed under them.",
    ),
)

# Files git ignores by exact name that sit in a frozen folder of the working tree. They are tolerated only while
# ignored; if one is ever committed it is frozen like its neighbours.
TOLERATED_IGNORED: tuple[tuple[str, str], ...] = (
    (f"{_QRELS}/qrels_authentic_candidate_pool.v1.json", "Local build output, ignored by name in .gitignore."),
    (f"{_QRELS}/resume_qrels_authentic_candidate_pool.v1.json", "Local build output, ignored by name in .gitignore."),
)

# Tracked files in a fact folder that state no fact a loader reads.
SWEEP_EXEMPT: tuple[tuple[str, str], ...] = (
    (f"{_FACTS}/*.py", "Loader code, not data."),
    (f"{_FACTS}/master_skills_arsenal_ledger.json.bak", "Backup copy; no loader reads it (only tests name it)."),
)

# Tracked data files the loaders open that state no career fact.
TRACE_EXEMPT: tuple[tuple[str, str], ...] = (
    ("config/governance/judge_archetypes_v3.json", "Judge setup read at import; states no career fact."),
    ("config/governance/judge_rubrics_v3.json", "Judge rubrics read at import; state no career fact."),
    ("resume_graph_engine/config/exit_eval_rubrics/*", "Exit review rubrics read at import; state no career fact."),
    ("resume_graph_engine/config/models/*", "Model registry read at import; states no career fact."),
    ("resume_graph_engine/src/apps_rg/config/provider_profiles.yaml", "Model routing; states no career fact."),
    ("config/provider_profiles.yaml", "Mirror of the model routing file; states no career fact."),
)

# The loaders the trace runs, each as one small Python snippet. ``REPO`` is the checkout root as a Path.
LOADER_ENTRYPOINTS: tuple[tuple[str, str], ...] = (
    (
        "base_resume",
        "from infrastructure.config.base_resume_reader import load_base_resume\nload_base_resume()",
    ),
    (
        "career_records",
        "from infrastructure.config.career_record_reader import load_career_records\nload_career_records()",
    ),
    (
        "candidate_record",
        "import json\n"
        "from infrastructure.config.base_resume_reader import active_base_resume_path\n"
        "from apps_rg.runtime.candidate_record import build_candidate_record\n"
        "build_candidate_record(json.loads(active_base_resume_path().read_text(encoding='utf-8')))",
    ),
    (
        "commercial_claim_eligibility",
        "from apps_rg.fact_inventory.commercial_claim_eligibility import load_claim_eligibility_registry\n"
        "load_claim_eligibility_registry()",
    ),
    (
        "fact_vector_manifest",
        "from apps_rg.runtime import fact_vector_readiness\n"
        "fact_vector_readiness._manifest_summary(repo_root=REPO / 'resume_graph_engine')",
    ),
    (
        "outreach_sender_facts",
        "from apps_lic.domain.models import CandidateProfileLoader\nCandidateProfileLoader.load_default()",
    ),
    (
        "graph_materializer",
        "import tempfile\n"
        "from pathlib import Path\n"
        "from apps_rg.fact_inventory import semantic_units\n"
        "from apps_rg.fact_inventory.skills_graph.materializer import materialize_augmented_skills_graph_sqlite\n"
        "from apps_rg.runtime import bge_multi_head\n"
        "semantic_units._resolve_live_bge_m3_packed_vectors = lambda *a, **k: (None, {})\n"
        "bge_multi_head.populate_quad_embedding_tables = lambda *a, **k: (0, 0)\n"
        "with tempfile.TemporaryDirectory(prefix='fact_freeze_trace_') as _tmp:\n"
        "    materialize_augmented_skills_graph_sqlite(db_path=Path(_tmp) / 'graph.sqlite')",
    ),
)

_TRACE_DRIVER = r"""
import json, os, sys
from pathlib import Path
REPO = Path(sys.argv[1]).resolve()
ENTRYPOINTS = json.loads(sys.argv[2])
opened = {}
current = ["startup"]
def _hook(event, args):
    if event != "open" or not args or not isinstance(args[0], (str, bytes, os.PathLike)):
        return
    mode = args[1] if len(args) > 1 else "r"
    if isinstance(mode, str) and any(flag in mode for flag in "wax+"):
        return
    opened.setdefault(os.path.realpath(os.fsdecode(args[0])), current[0])
sys.addaudithook(_hook)
errors = {}
for name, code in ENTRYPOINTS:
    current[0] = name
    try:
        exec(compile(code, "<loader:" + name + ">", "exec"), {"REPO": REPO, "__name__": "__fact_freeze_trace__"})
    except BaseException as exc:
        errors[name] = type(exc).__name__ + ": " + str(exc)[:400]
root = os.path.realpath(str(REPO)) + os.sep
inside = {path[len(root):]: who for path, who in opened.items() if path.startswith(root)}
sys.stdout.write("\nFACT_FREEZE_TRACE " + json.dumps({"opened": inside, "errors": errors}) + "\n")
"""


def include_patterns() -> tuple[str, ...]:
    """Frozen wildcards and paths, in the order they are written to the state file."""
    return tuple(entry.pattern for entry in FROZEN_ENTRIES)


def open_patterns() -> tuple[str, ...]:
    """The open human label ledgers, left out of the fingerprint so grading keeps working."""
    return tuple(path for path, _why in OPEN_LABEL_LEDGERS)


def tolerated_ignored_patterns() -> tuple[str, ...]:
    """Names tolerated in the working tree only while git ignores them."""
    return tuple(path for path, _why in TOLERATED_IGNORED)


def graded_patterns() -> tuple[str, ...]:
    """Label queues fingerprinted on their questions and passages only."""
    return tuple(path for path, _why in GRADED_LABEL_QUEUES)


def state_file_lines() -> list[str]:
    """The ``paths`` state file: one frozen pattern per line; ``!`` open ledger, ``~`` tolerated ignored, ``%`` label queue."""
    lines = list(include_patterns())
    lines += [f"!{pattern}" for pattern in open_patterns()]
    lines += [f"~{pattern}" for pattern in tolerated_ignored_patterns()]
    lines += [f"%{pattern}" for pattern in graded_patterns()]
    return lines


def loosened_lines(previous: Iterable[str], current: Iterable[str]) -> list[str]:
    """What a new ``paths`` file protects less than the previous one, as plain sentences.

    A frozen pattern that is gone, and a newly opened, tolerated or grading-only name, each loosen the freeze.
    """
    before, after = set(previous), set(current)
    marks = {"!": "newly left open for grading", "~": "newly tolerated while ignored", "%": "newly frozen on questions and passages only"}
    problems = [
        f"{line}: was frozen and is no longer in the set"
        for line in sorted(before - after)
        if line and line[0] not in "!~%#"
    ]
    problems += [f"{line[1:]}: {marks[line[0]]}" for line in sorted(after - before) if line and line[0] in marks]
    return problems


def strip_grading_fields(doc: object) -> object:
    """A label queue with the fields grading writes removed (the same rule the sh check applies)."""
    if isinstance(doc, dict):
        out = dict(doc)
        candidates = out.get("candidates")
        if isinstance(candidates, list):
            for name in GRADING_QUESTION_FIELDS:
                out.pop(name, None)
            out["candidates"] = [
                {key: value for key, value in item.items() if key not in GRADING_CANDIDATE_FIELDS} if isinstance(item, dict) else item
                for item in candidates
            ]
        return {key: strip_grading_fields(value) for key, value in out.items()}
    if isinstance(doc, list):
        return [strip_grading_fields(item) for item in doc]
    return doc


def _fold(path: str) -> str:
    """A name as the macOS checkout compares it: letter case and compatibility forms ("ſ" is "s") folded."""
    return path.lower() if path.isascii() else unicodedata.normalize("NFKD", path).casefold()


def _matches_any(path: str, patterns: Iterable[str]) -> bool:
    lowered = _fold(path)
    return any(fnmatch.fnmatchcase(lowered, pattern.lower()) for pattern in patterns)


def case_collisions(tracked: Sequence[str]) -> list[str]:
    """Folders or files in a frozen scope that the tree spells two ways (the checkout ignores case)."""
    scopes = []
    for pattern in include_patterns():
        literal = pattern
        for wildcard in "*?[":
            literal = literal.split(wildcard, 1)[0]
        scopes.append((pattern if literal == pattern else literal.rsplit("/", 1)[0]).lower())
    spelling: dict[str, str] = {}
    problems: list[str] = []
    for path in tracked:
        lowered = _fold(path)
        if not any(lowered == scope or lowered.startswith(scope + "/") for scope in scopes):
            continue
        parts = path.split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            known = spelling.setdefault(_fold(prefix), prefix)
            if known != prefix and f"{known} and {prefix}" not in problems:
                problems.append(f"{known} and {prefix}")
    return [f"{pair}: one frozen folder or file spelled two ways" for pair in problems]


def is_frozen(path: str) -> bool:
    """True when a tracked path is inside the fingerprint."""
    return _matches_any(path, include_patterns()) and not _matches_any(path, open_patterns())


def is_covered(path: str) -> bool:
    """True when the set has decided about a path: frozen, or a named open ledger."""
    return _matches_any(path, include_patterns()) or _matches_any(path, open_patterns())


def tracked_files(repo_root: Path, rev: str | None = None) -> list[str]:
    """Tracked file names of the working index, or of one commit."""
    argv = ["git", "-c", "core.quotePath=false"]
    argv += ["ls-tree", "-r", "--name-only", rev] if rev else ["ls-files"]
    proc = subprocess.run(
        argv, cwd=str(repo_root), shell=False, capture_output=True, text=True, encoding="utf-8", timeout=GIT_TIMEOUT_S
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git could not list tracked files: {proc.stderr.strip()}")
    return [line for line in proc.stdout.splitlines() if line]


def resolve(tracked: Sequence[str]) -> dict[str, list[str]]:
    """Each frozen entry mapped to the tracked files it freezes (open ledgers removed)."""
    opened = open_patterns()
    return {
        entry.pattern: [
            path for path in tracked if _matches_any(path, (entry.pattern,)) and not _matches_any(path, opened)
        ]
        for entry in FROZEN_ENTRIES
    }


def empty_entries(tracked: Sequence[str]) -> list[str]:
    """Entries that freeze no tracked file. The owner's ``set`` command refuses while any exist."""
    return [pattern for pattern, files in resolve(tracked).items() if not files]


def pattern_shape_problems() -> list[str]:
    """Patterns the sh check cannot read: line-kind markers, blanks, or no folder before the wildcard."""
    problems: list[str] = []
    for pattern in (*include_patterns(), *open_patterns(), *tolerated_ignored_patterns(), *graded_patterns()):
        if not pattern or pattern != pattern.strip() or pattern[0] in "!~%#" or "\n" in pattern or '"' in pattern:
            problems.append(f"{pattern!r}: not a usable state file line")
            continue
        literal = pattern
        for wildcard in "*?[":
            literal = literal.split(wildcard, 1)[0]
        if literal != pattern and "/" not in literal:
            problems.append(f"{pattern!r}: a wildcard entry must name a folder before the wildcard")
    for pattern in graded_patterns():
        if any(wildcard in pattern for wildcard in "*?[") or not _matches_any(pattern, include_patterns()):
            problems.append(f"{pattern!r}: a label queue must be one exact name that a frozen entry covers")
    return problems


def _source_text(repo_root: Path, rel: str, rev: str | None) -> str | None:
    """A source file's text from the working tree, or from one commit; None when it is not there."""
    if rev is None:
        path = repo_root / rel
        return path.read_text(encoding="utf-8") if path.is_file() else None
    proc = subprocess.run(
        ["git", "show", f"{rev}:{rel}"], cwd=str(repo_root), shell=False, capture_output=True, timeout=GIT_TIMEOUT_S
    )
    return proc.stdout.decode("utf-8", "replace") if proc.returncode == 0 else None


def _string_constants(rel: str, text: str) -> list[str]:
    if not rel.endswith(".py"):
        return [text]
    return [node.value for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def _assigned_names(text: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        names.update(target.id for target in targets if isinstance(target, ast.Name))
    return names


def anchor_problems(repo_root: Path, rev: str | None = None) -> list[str]:
    """Entries whose loader no longer holds the wildcard, path or constant the entry was derived from.

    Reads the working files, or the files of ``rev`` when one is given.
    """
    problems: list[str] = []
    texts: dict[str, str | None] = {}
    for entry in FROZEN_ENTRIES:
        if not entry.anchors:
            problems.append(f"{entry.pattern}: no loader is named for this entry")
        for anchor in entry.anchors:
            if anchor.source not in texts:
                texts[anchor.source] = _source_text(repo_root, anchor.source, rev)
            text = texts[anchor.source]
            if text is None:
                problems.append(f"{entry.pattern}: loader file {anchor.source} is gone")
                continue
            try:
                held = (
                    anchor.literal in _assigned_names(text)
                    if anchor.kind == "name"
                    else any(anchor.literal in constant for constant in _string_constants(anchor.source, text))
                )
            except SyntaxError:
                problems.append(f"{entry.pattern}: loader file {anchor.source} cannot be parsed")
                continue
            if not held:
                what = f"assigns {anchor.literal}" if anchor.kind == "name" else f"holds {anchor.literal!r}"
                problems.append(f"{entry.pattern}: {anchor.source} no longer {what}")
    return problems


def reader_problems(repo_root: Path, rev: str | None = None) -> list[str]:
    """Modules that list the career records by wildcard and are neither frozen nor named in ``UNFROZEN_READERS``."""
    argv = ["git", "-c", "core.quotePath=false", "grep", "-l", "-F", "role_episode_bundles.json", *([rev] if rev else []), "--", *LOADER_CODE_ROOTS]
    proc = subprocess.run(argv, cwd=str(repo_root), shell=False, capture_output=True, text=True, encoding="utf-8", timeout=GIT_TIMEOUT_S)
    if proc.returncode not in (0, 1):  # 1 is "no match"
        raise RuntimeError(f"git could not search for career record readers: {proc.stderr.strip()}")
    named = {path for path, _why in UNFROZEN_READERS}
    problems: list[str] = []
    for line in proc.stdout.splitlines():
        rel = line.removeprefix(f"{rev}:") if rev else line
        if not rel.endswith(".py") or rel in named or is_frozen(rel):
            continue
        try:
            held = any(constant in RECORD_WILDCARDS for constant in _string_constants(rel, _source_text(repo_root, rel, rev) or ""))
        except SyntaxError:
            held = True
        if held:
            problems.append(f"{rel}: lists the career records by wildcard but is neither frozen nor named in UNFROZEN_READERS")
    return problems


def folder_sweep_problems(tracked: Sequence[str]) -> list[str]:
    """Tracked files in a fact folder that no entry, open ledger or named exemption covers."""
    folders = sorted({entry.sweep_folder for entry in FROZEN_ENTRIES if entry.sweep_folder})
    exempt = tuple(pattern for pattern, _why in SWEEP_EXEMPT)
    problems: list[str] = []
    for path in tracked:
        if not any(path.lower().startswith(folder.lower() + "/") for folder in folders):
            continue
        if is_covered(path) or _matches_any(path, exempt):
            continue
        problems.append(f"{path}: sits in a fact folder but no frozen entry or named exemption covers it")
    return problems


def uncovered_opens(opened: Iterable[str], tracked: Sequence[str]) -> list[str]:
    """Tracked data files a loader opened that are neither frozen, an open ledger, nor a named exemption."""
    tracked_set = set(tracked)
    exempt = tuple(pattern for pattern, _why in TRACE_EXEMPT)
    return sorted(
        path
        for path in set(opened)
        if path in tracked_set and not path.endswith(".py") and not is_covered(path) and not _matches_any(path, exempt)
    )


def trace_loader_opens(
    repo_root: Path,
    entrypoints: Sequence[tuple[str, str]] = LOADER_ENTRYPOINTS,
    *,
    python: str | None = None,
    timeout_s: int = TRACE_TIMEOUT_S,
) -> tuple[dict[str, str], dict[str, str]]:
    """Run the fact loaders in a child process and return (files opened for reading, loader errors).

    Paths are relative to ``repo_root``. The child writes no bytecode and builds the graph in a temp folder.
    """
    root = repo_root.resolve()
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("OUTREACH_CANDIDATE_PROFILE_PATH", None)
    env["PYTHONPATH"] = os.pathsep.join(
        str(root / part) if part else str(root)
        for part in ("", "resume_graph_engine", "resume_graph_engine/src", "outreach_engine/src")
    )
    proc = subprocess.run(
        [python or sys.executable, "-B", "-c", _TRACE_DRIVER, str(root), json.dumps(list(entrypoints))],
        cwd=str(root),
        env=env,
        shell=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout_s,
    )
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("FACT_FREEZE_TRACE "):
            doc = json.loads(line[len("FACT_FREEZE_TRACE ") :])
            return dict(doc["opened"]), dict(doc["errors"])
    raise RuntimeError(f"loader trace produced no result (exit {proc.returncode}): {proc.stderr[-2000:]}")


def uncovered_loader_opens(
    repo_root: Path, entrypoints: Sequence[tuple[str, str]] = LOADER_ENTRYPOINTS
) -> tuple[list[str], dict[str, str]]:
    """(tracked data files the loaders opened outside the set, loaders that failed to run)."""
    opened, errors = trace_loader_opens(repo_root, entrypoints)
    return uncovered_opens(opened, tracked_files(repo_root)), errors


def static_problems(repo_root: Path, rev: str | None = None) -> list[str]:
    """Every problem the owner's ``set`` command refuses on: shape, zero-match, lost anchors, uncovered files."""
    tracked = tracked_files(repo_root, rev)
    problems = pattern_shape_problems()
    problems += [f"{pattern}: matches no tracked file" for pattern in empty_entries(tracked)]
    problems += [f"{pattern}: label queue is not tracked" for pattern in graded_patterns() if pattern not in tracked]
    problems += anchor_problems(repo_root, rev)
    problems += reader_problems(repo_root, rev)
    problems += folder_sweep_problems(tracked)
    problems += case_collisions(tracked)
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print the loader-derived frozen career fact set.")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--rev", default=None, help="Resolve against this commit instead of the index.")
    parser.add_argument("--state-lines", action="store_true", help="Print only the state file lines.")
    parser.add_argument("--trace", action="store_true", help="Also run the loaders and report uncovered opens.")
    args = parser.parse_args(argv)

    if args.state_lines:
        print("\n".join(state_file_lines()))
        return 0
    tracked = tracked_files(args.repo, args.rev)
    resolved = resolve(tracked)
    for entry in FROZEN_ENTRIES:
        files = resolved[entry.pattern]
        print(f"{len(files):3d}  {entry.pattern}")
        for path in files:
            print(f"       {path}")
    frozen = sorted({path for files in resolved.values() for path in files})
    print(f"{len(frozen)} frozen files; {len(OPEN_LABEL_LEDGERS)} open label ledgers left writable.")
    problems = static_problems(args.repo, args.rev)
    if args.trace:
        uncovered, errors = uncovered_loader_opens(args.repo)
        problems += [f"{path}: opened by a fact loader but not frozen or exempt" for path in uncovered]
        problems += [f"loader {name} did not run: {error}" for name, error in errors.items()]
    for problem in problems:
        print(f"PROBLEM: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
