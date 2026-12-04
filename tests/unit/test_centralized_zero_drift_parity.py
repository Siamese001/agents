"""Unit tests for centralized 4-way policy parity and 5-way workspace parity integration in `agents` (Wave 3)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

from tools.audit_governance_harmonization import audit_governance_harmonization

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CORE_MCP = Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / "mcp"
if str(_CORE_MCP) not in sys.path:
    sys.path.insert(0, str(_CORE_MCP))


def test_agents_four_way_governance_harmonization_passes() -> None:
    report = audit_governance_harmonization(_REPO_ROOT)
    assert report["status"] == "PASS", report["findings"]
    assert report["critical_count"] == 0


def test_centralized_judge_receipt_tamper_fails_closed(tmp_path: Path) -> None:
    from policy_ssot_parity_engine import check_centralized_studio_and_judge_parity

    (tmp_path / "artifacts" / "eval_harness").mkdir(parents=True, exist_ok=True)
    (tmp_path / "artifacts" / "eval_harness" / "ide_judge_drift_receipt.json").write_text(
        json.dumps({"passed": True, "artifact_sha256": "f" * 64}),
        encoding="utf-8",
    )
    findings = check_centralized_studio_and_judge_parity(tmp_path)
    assert any(f["category"] == "judge_sha256_tamper" for f in findings)


def test_core_governance_bridges_preload_atomic_concurrency_in_clean_process() -> None:
    code = (
        "import apps_eval._core_governance_bridge as b; "
        "from apps_eval.graders.judge._core_governance_bridge import get_studio_session_contract; "
        "sc = get_studio_session_contract(); "
        "assert hasattr(sc, 'build_judge_v3_6check_ui_state') and b.SHIELD_SLA_SECONDS > 0"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_judge_bridge_preloads_qrels_taxonomy_registry_independently() -> None:
    code = (
        "import sys; "
        "from apps_eval.graders.judge._core_governance_bridge import get_studio_session_contract; "
        "sc = get_studio_session_contract(); "
        "assert 'qrels_taxonomy_registry' in sys.modules and hasattr(sc, 'build_judge_v3_6check_ui_state')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_eval_flywheel_bridge_loads_from_eval_flywheel_plugin_not_core_governance() -> None:
    """Verify apps_eval._core_governance_bridge resolves eval_flywheel_* from loop-eval-flywheel/mcp (or legacy eval-flywheel/mcp)."""
    code = (
        "import sys; "
        "from pathlib import Path; "
        "import apps_eval._core_governance_bridge as b; "
        "pol = b.load_universal_flywheel_policy(); "
        "assert pol.get('shield_sla_seconds') == b.SHIELD_SLA_SECONDS; "
        "mods = ['eval_flywheel_lifecycle', 'eval_flywheel_longitudinal', 'eval_flywheel_store', "
        "'eval_flywheel_harvester', 'eval_flywheel_shield_core', 'eval_flywheel_scorecard']; "
        "assert all(Path(sys.modules[m].__file__).parent.parent.name in {'loop-eval-flywheel', 'eval-flywheel'} for m in mods)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_eval_flywheel_standalone_fallback_loads_cleanly_when_forced(tmp_path: Path) -> None:
    """Verify standalone flywheel fallback modules stay <=350 LOC, share one SHA, and execute when forced."""
    sha_re = re.compile(r'CORE_GOVERNANCE_BUNDLE_SHA256\s*=\s*"([0-9a-f]{64})"')
    shas: set[str] = set()
    for name in (
        "_standalone_flywheel_core.py",
        "_standalone_flywheel_harvester.py",
        "_standalone_flywheel_scorecard.py",
        "_standalone_flywheel_shield.py",
    ):
        mod_path = _REPO_ROOT / "evals" / name
        assert mod_path.is_file(), f"Missing standalone fallback module: {mod_path}"
        text = mod_path.read_text(encoding="utf-8")
        assert len(text.splitlines()) <= 350, f"{name} exceeds 350-line budget"
        match = sha_re.search(text)
        assert match is not None, f"{name} missing 64-hex CORE_GOVERNANCE_BUNDLE_SHA256"
        shas.add(match.group(1))
    assert len(shas) == 1, f"Standalone flywheel modules declare inconsistent SHAs: {sorted(shas)}"

    code = (
        "import sys; "
        "from pathlib import Path; "
        "import apps_eval._core_governance_bridge as b; "
        "assert 'evals._standalone_flywheel_core' in sys.modules; "
        "assert 'evals._standalone_flywheel_shield' in sys.modules; "
        "assert 'eval_flywheel_lifecycle' not in sys.modules; "
        "assert b.UNIVERSAL_FLYWHEEL_POLICY['policy_id'] == 'urn:core-governance:eval-flywheel-policy:2026.2'; "
        "assert len(b.compute_finding_fingerprint('s', 'g', 'b')) == 64; "
        "assert b.core_compute_impact_score('P1', 3, '2026-12-04T00:00:00Z') > 0.0; "
        "assert b.classify_hitl_semantics('entity_resolution') == 'GROUND_TRUTH'; "
        f"sc = b.compute_native_flywheel_scorecard(Path({str(tmp_path)!r})); "
        "assert sc['status'] == 'PASS'"
    )
    env = dict(os.environ, CORE_GOVERNANCE_FORCE_STANDALONE="1")
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_eval_flywheel_standalone_bundle_matches_ssot_parity() -> None:
    """Verify evals/_standalone_flywheel_* passes eval_flywheel_parity_checks against the installed plugin SSOT."""
    code = (
        "import json, sys; "
        "from pathlib import Path; "
        "ef_mcp = next((p for p in ("
        "Path.home() / '.gemini' / 'config' / 'plugins' / 'loop-eval-flywheel' / 'mcp', "
        "Path.home() / '.gemini' / 'config' / 'plugins' / 'eval-flywheel' / 'mcp'"
        ") if p.is_dir()), None); "
        "assert ef_mcp is not None, 'Missing eval-flywheel plugin directory'; "
        "sys.path.insert(0, str(ef_mcp)); "
        "from eval_flywheel_parity_checks import audit_eval_flywheel_ssot_parity; "
        f"findings = audit_eval_flywheel_ssot_parity(Path({str(_REPO_ROOT)!r})); "
        "assert findings == [], json.dumps(findings, indent=2)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
