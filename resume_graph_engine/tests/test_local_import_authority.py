from __future__ import annotations

from pathlib import Path

import apps_eval
import apps_research
import apps_rg
import tools

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_owned_packages_resolve_inside_this_checkout() -> None:
    """Each package loads from its one exact folder in this checkout.

    The paths are compared for equality, not for "somewhere under the repo root": worktrees sit inside the main
    checkout, so a looser check would miss one checkout importing another's code. ``tools`` must be the root
    package even though ``resume_graph_engine/tools`` is a second, real package of that name.
    """
    resolved = {
        package.__name__: Path(package.__file__).resolve().parent
        for package in (apps_eval, apps_research, apps_rg, tools)
    }
    assert resolved == {
        "apps_eval": REPO_ROOT / "apps_eval",
        "apps_research": REPO_ROOT / "apps_research",
        "apps_rg": REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg",
        "tools": REPO_ROOT / "tools",
    }


def test_retired_package_copies_do_not_return() -> None:
    """The copies of the shared packages under ``resume_graph_engine/src`` were removed; one copy of each remains."""
    source_root = REPO_ROOT / "resume_graph_engine" / "src"
    assert (source_root / "apps_rg" / "__init__.py").is_file()
    copies = [name for name in ("apps_eval", "apps_research") if (source_root / name / "__init__.py").exists()]
    assert copies == []
