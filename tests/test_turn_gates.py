#!/usr/bin/env python3
"""Unit tests for tools.validate_turn_gates.

Verifies mechanical pre-turn and post-turn gate enforcement:
1. Pre-turn gate evaluation across hooks, operating contract, runtime boundary, and Tier 1 tools.
2. HITL 25% ambiguity margin gating (autonomous proceed vs. atomic surfacing).
3. Operating contract memory bound (<= 200 lines).
4. Post-turn gate integration and scratchpad transparency validation.
"""
from __future__ import annotations

import unittest
from pathlib import Path

from tools.validate_turn_gates import (
    evaluate_hitl_ambiguity,
    validate_agent_operating_contract,
    validate_layman_jargon_gate,
    validate_post_turn_gate,
    validate_pre_turn_gate,
    validate_scratchpad_transparency,
)

ROOT = Path(__file__).resolve().parents[1]


class TurnGatesValidationTests(unittest.TestCase):
    def test_pre_turn_gate_passes_on_current_repository(self) -> None:
        """Verify that the repository satisfies all pre-turn gate checks."""
        result = validate_pre_turn_gate(ROOT)
        self.assertEqual(
            result["status"],
            "PASS",
            f"Pre-turn gate failed with issues: {result['issues']}",
        )
        checks = result["checks"]
        self.assertEqual(checks["hooks_configuration"]["status"], "PASS")
        self.assertEqual(checks["operating_contract"]["status"], "PASS")
        self.assertEqual(checks["runtime_boundary"]["status"], "PASS")
        self.assertEqual(checks["tier1_tools"]["status"], "PASS")
        self.assertEqual(checks["conformance_map"]["status"], "PASS")
        self.assertEqual(checks["implementation_plan"]["status"], "PASS")
        self.assertIn("wave_summary", checks["implementation_plan"])
        if checks["implementation_plan"]["active_plan"] is not None:
            self.assertGreater(checks["implementation_plan"]["wave_count"], 0)
        else:
            self.assertEqual(checks["implementation_plan"]["wave_count"], 0)

    def test_pre_turn_gate_handles_absent_plan_and_unstaged_scratch_notes(self) -> None:
        """Verify pre-turn gate passes cleanly when active_plan is None or unstaged scratch notes exist in plans/."""
        from unittest import mock

        with mock.patch("tools.validate_implementation_plan.get_active_plan_file", return_value=None):
            res_none = validate_pre_turn_gate(ROOT)
            self.assertEqual(res_none["status"], "PASS", f"Unexpected issues: {res_none['issues']}")
            self.assertEqual(res_none["checks"]["implementation_plan"]["wave_count"], 0)
            self.assertEqual(res_none["checks"]["implementation_plan"]["wave_summary"], [])

        plans_dir = ROOT / "plans"
        if plans_dir.is_dir():
            scratch = plans_dir / "zzz_unstaged_scratch_note_test.md"
            try:
                scratch.write_text("# Unstaged scratch notes\n- investigating root cause\n", encoding="utf-8")
                res_scratch = validate_pre_turn_gate(ROOT)
                self.assertEqual(res_scratch["status"], "PASS", f"Unexpected issues: {res_scratch['issues']}")
            finally:
                if scratch.exists():
                    scratch.unlink()


    def test_hitl_ambiguity_autonomous_proceed_when_delta_gt_20(self) -> None:
        """When delta > 20%, the gate must select PROCEED_AUTONOMOUSLY."""
        options = [
            {"label": "Option A (Recommended)", "confidence_score": 0.85},
            {"label": "Option B", "confidence_score": 0.55},
        ]
        # Delta = 0.85 - 0.55 = 0.30 > 0.20
        eval_result = evaluate_hitl_ambiguity(options)
        self.assertFalse(eval_result["requires_hitl"])
        self.assertEqual(eval_result["action"], "PROCEED_AUTONOMOUSLY")
        self.assertAlmostEqual(eval_result["margin"], 0.30)
        self.assertEqual(eval_result["top_option"]["label"], "Option A (Recommended)")

    def test_hitl_ambiguity_surface_atomic_when_delta_le_20(self) -> None:
        """When delta <= 20%, the gate must require SURFACE_HITL_ATOMIC."""
        options = [
            {"label": "Option A", "confidence_score": 0.70},
            {"label": "Option B", "confidence_score": 0.60},
        ]
        # Delta = 0.70 - 0.60 = 0.10 <= 0.20
        eval_result = evaluate_hitl_ambiguity(options)
        self.assertTrue(eval_result["requires_hitl"])
        self.assertEqual(eval_result["action"], "SURFACE_HITL_ATOMIC")
        self.assertAlmostEqual(eval_result["margin"], 0.10)

    def test_post_turn_gate_rejects_unnecessary_hitl_interruption(self) -> None:
        """Post-turn gate fails if a turn surfaced HITL when delta was > 20%."""
        options = [
            {"label": "Option A (Strong)", "confidence_score": 0.90},
            {"label": "Option B (Weak)", "confidence_score": 0.50},
        ]
        response_with_unnecessary_hitl = "### HITL Decision: Please choose Option A or Option B."
        result = validate_post_turn_gate(
            repo_root=ROOT,
            candidate_response=response_with_unnecessary_hitl,
            candidate_options=options,
        )
        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(any("Must proceed autonomously" in issue for issue in result["issues"]))

    def test_post_turn_gate_passes_on_compliant_autonomous_resolution(self) -> None:
        """Post-turn gate passes when delta > 20% and agent proceeded autonomously."""
        options = [
            {"label": "Option A (Strong)", "confidence_score": 0.90},
            {"label": "Option B (Weak)", "confidence_score": 0.50},
        ]
        response_autonomous = "Proceeded autonomously with Option A under audit receipt."
        result = validate_post_turn_gate(
            repo_root=ROOT,
            candidate_response=response_autonomous,
            candidate_options=options,
        )
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["issues"], [])

    def test_agent_operating_contract_concise_memory_bound(self) -> None:
        """Verify AGENTS.md adheres to concise memory guidance (<= 200 lines) and contains core invariants."""
        result = validate_agent_operating_contract(ROOT)
        self.assertEqual(result["status"], "PASS", f"Operating contract issues: {result['issues']}")
        self.assertLessEqual(result["line_count"], 200, "AGENTS.md must stay under 200 lines per memory guidance.")
        self.assertGreater(result["line_count"], 50)

    def test_scratchpad_transparency_validation_passes_on_compliant_response(self) -> None:
        """Verify that a compliant scratchpad response passes post-turn validation."""
        sample_response = """
### 🧠 Agent Reasoning Scratchpad & Execution Telemetry
- **Active Model & Provider**: gpt-5.6-luna (medium) | Claude Code Runtime | Tier: FRONTIER_HIGH_REASONING
- **Invocation Role**: Governance SSOT Integration
- **Cognitive Breakdown & Thinking**:
  - *Context & Constraints*: Enforce strict lifecycle hooks.
  - *Hypotheses & Evaluation*: Tested hook matches.
  - *Risk & Failure Modes*: Checked AGENTS.md line count boundary.
- **Reasoning Steps**:
  1. Register lifecycle hooks in .agents/hooks.json.
  2. Validate test suite execution.
- **API & Tool Invocations**:
  - Tool: `run_command` | Args: `pytest` | Status: `SUCCESS` | Outcome: `All tests passed`

Response content delivered cleanly.
"""
        eval_result = validate_scratchpad_transparency(sample_response)
        self.assertEqual(eval_result["status"], "PASS")
        self.assertTrue(eval_result["has_header"])
        self.assertTrue(eval_result["has_model_telemetry"])
        self.assertTrue(eval_result["has_cognitive_thinking"])
        self.assertTrue(eval_result["has_reasoning_steps"])
        self.assertTrue(eval_result["has_tool_invocations"])
        self.assertEqual(eval_result["issues"], [])

    def test_scratchpad_transparency_validation_fails_when_pillars_missing(self) -> None:
        """Verify that omitting required pillars fails post-turn scratchpad validation."""
        incomplete_response = """
### 🧠 Agent Reasoning Scratchpad & Execution Telemetry
- **Reasoning Steps**:
  1. Do something without thinking or model telemetry.
"""
        eval_result = validate_scratchpad_transparency(incomplete_response)
        self.assertEqual(eval_result["status"], "FAIL")
        self.assertFalse(eval_result["has_model_telemetry"])
        self.assertFalse(eval_result["has_cognitive_thinking"])
        self.assertFalse(eval_result["has_tool_invocations"])
        self.assertTrue(any("Pillar 1" in issue for issue in eval_result["issues"]))
        self.assertTrue(any("Pillar 2" in issue for issue in eval_result["issues"]))
        self.assertTrue(any("Pillar 4" in issue for issue in eval_result["issues"]))

    def test_pre_turn_gate_checks_provider_profiles_integrity(self) -> None:
        """Verify that the pre-turn gate checks canonical provider profiles integrity."""
        result = validate_pre_turn_gate(ROOT)
        self.assertIn("provider_profiles", result["checks"])
        self.assertEqual(result["checks"]["provider_profiles"]["status"], "PASS")
        self.assertGreater(result["checks"]["provider_profiles"]["approved_model_count"], 0)

    def test_post_turn_gate_flags_unapproved_model_tokens(self) -> None:
        """Verify that post-turn gate flags responses referencing unapproved model tokens without ambiguity resolution."""
        unapproved_response = "We will execute this generation using gpt-6.5-luna in production."
        result = validate_post_turn_gate(repo_root=ROOT, candidate_response=unapproved_response)
        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(any("references unapproved model token 'gpt-6.5-luna'" in err for err in result["issues"]))

    def test_post_turn_gate_verifies_wave_completion_table_when_waves_claimed(self) -> None:
        """Verify post-turn gate flags responses claiming wave completion without table."""
        claiming_without_table = "All tasks are done! Wave 1 completed successfully."
        result = validate_post_turn_gate(repo_root=ROOT, candidate_response=claiming_without_table)
        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(any("mandatory Wave Summary Table" in issue for issue in result["issues"]))

    def test_post_turn_gate_passes_when_wave_table_is_rendered(self) -> None:
        """Verify post-turn gate passes when response properly includes Wave Summary Table."""
        response_with_table = """
### Wave Summary Table: sample_plan.md

| Wave # | Description / Scope | Status | Check/Open |
| :--- | :--- | :--- | :--- |
| Wave 1 | Setup foundation | COMPLETED | [x] CHECK |

Wave 1 completed cleanly!
"""
        result = validate_post_turn_gate(repo_root=ROOT, candidate_response=response_with_table)
        self.assertEqual(result["status"], "PASS")

    def test_post_turn_gate_rejects_systems_and_architecture_jargon_in_completion_summary(self) -> None:
        """Verify that architectural/systems jargon ('substrates', 'control-plane', 'regression tests', 'codebase') fails the gate."""
        jargon_heavy_response = (
            "All five executive positioning upgrades have been executed and verified across the codebase:\n\n"
            "1. Subordinated and Rebranded Domain Workloads: Separated core platform substrates from reference workloads.\n"
            "2. Replaced Role Solicitation with an Operating Model Whitepaper around bounded iteration.\n"
            "3. Aligned All Governance and Control-Plane References so commands resolve to working validators.\n"
            "4. Added 2.88x multi-tier caching return on investment.\n"
            "5. Verified all 51 checks across the Public Positioning Regression Suite and command-surface tests."
        )
        result = validate_post_turn_gate(repo_root=ROOT, candidate_response=jargon_heavy_response)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["checks"]["layman_jargon_gate"]["status"], "FAIL")
        self.assertGreaterEqual(len(result["checks"]["layman_jargon_gate"]["violations"]), 3)

    def test_post_turn_gate_passes_plain_english_layman_completion_summary(self) -> None:
        """Verify that a genuine plain-English layman completion report passes with zero jargon violations."""
        plain_english_response = (
            "All five executive positioning updates are complete and verified:\n\n"
            "1. Reorganized the [Main Project Guide](file:///Users/amitayer/Git/agents/README.md#L1-L120) so the core AI safety platform comes first.\n"
            "2. Replaced the job title list in the [Executive Operating Guide](file:///Users/amitayer/Git/agents/docs/RECRUITER_GUIDE.md#L1-L65) with an explanation of how large teams keep costs and quality predictable.\n"
            "3. Updated every broken link and command across the leadership guides so every check runs cleanly.\n"
            "4. Added verified performance numbers showing 100% rejection of unproven claims and a 2.88x cost savings from smart answer reuse.\n"
            "5. Removed leftover planning notes and old draft folders, with all 51 automated checks passing in under 3 seconds."
        )
        jargon_eval = validate_layman_jargon_gate(plain_english_response)
        self.assertEqual(jargon_eval["status"], "PASS", f"Unexpected violations: {jargon_eval['violations']}")
        result = validate_post_turn_gate(repo_root=ROOT, candidate_response=plain_english_response)
        self.assertEqual(result["status"], "PASS")

    def test_pre_turn_gate_verifies_policy_registry_and_skills_budget(self) -> None:
        """Verify pre-turn gate checks canonical policy_registry.yaml and skills token budget."""
        result = validate_pre_turn_gate(ROOT)
        self.assertEqual(result["checks"]["policy_registry"]["status"], "PASS")
        self.assertGreaterEqual(result["checks"]["policy_registry"]["policy_count"], 10)
        self.assertEqual(result["checks"]["skills_budget"]["status"], "PASS")
        self.assertLessEqual(
            result["checks"]["skills_budget"]["tokens"],
            result["checks"]["skills_budget"]["max_tokens"],
        )

    def test_scope_containment_skill_enforces_full_ripple_without_retrieval_caps(self) -> None:
        """Verify scope-containment skill removes artificial read/search caps and mandates full-ripple inspection."""
        skill_path = ROOT / ".agents" / "skills" / "scope-containment" / "SKILL.md"
        skill_text = skill_path.read_text(encoding="utf-8")
        for forbidden_cap in ("<= 3", "<= 10", "≤3", "≤10", "Halt retrieval broadening"):
            self.assertNotIn(forbidden_cap, skill_text)
        self.assertIn("Mandatory Full-Ripple Inspection", skill_text)
        self.assertIn("Cohesive Ripple Edit Scope", skill_text)
        self.assertIn("What Scope Containment Actually Blocks", skill_text)

    def test_class_a_pytest_permits_coupled_multi_file_slice_and_turn_gates_pass(self) -> None:
        """Verify Class A pytest rules permit coupled multi-file slices while turn gates pass."""
        wave_prog_text = (ROOT / ".agents" / "rules" / "wave-progression.md").read_text(encoding="utf-8")
        testing_skill_text = (ROOT / ".agents" / "skills" / "testing-framework" / "SKILL.md").read_text(
            encoding="utf-8"
        )

        self.assertIn("coupled multi-file producer+contract+consumer test slice", wave_prog_text)
        self.assertNotIn("up to 4 directly coupled test files", wave_prog_text)
        self.assertIn("pytest tests/", wave_prog_text)
        self.assertNotIn("- Multi-file pytest during fix cycle.", wave_prog_text)

        self.assertIn("coupled multi-file producer+contract+consumer test slice", testing_skill_text)
        self.assertNotIn("up to 4 directly coupled test files", testing_skill_text)
        self.assertIn("pytest tests/", testing_skill_text)
        self.assertNotIn("Scope MUST be a single test file or single named test case:", testing_skill_text)

        pre_result = validate_pre_turn_gate(ROOT)
        self.assertEqual(pre_result["status"], "PASS", f"Pre-turn gate failed: {pre_result['issues']}")
        self.assertEqual(pre_result["checks"]["operating_contract"]["status"], "PASS")
        self.assertLessEqual(pre_result["checks"]["operating_contract"]["line_count"], 200)
        self.assertEqual(pre_result["checks"]["skills_budget"]["status"], "PASS")
        self.assertLessEqual(
            pre_result["checks"]["skills_budget"]["tokens"],
            pre_result["checks"]["skills_budget"]["max_tokens"],
        )

        post_result = validate_post_turn_gate(repo_root=ROOT)
        self.assertEqual(post_result["status"], "PASS", f"Post-turn gate failed: {post_result['issues']}")

    def test_holistic_factoring_rules_authorize_cohesive_decomposition_and_shared_contracts(self) -> None:
        """Verify root AGENTS.md and wave protocol authorize unbounded cohesive facade decomposition and shared domain contracts."""
        agents_text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        protocol_text = (ROOT / "docs" / "refactoring-wave-protocol.md").read_text(encoding="utf-8")
        for doc_text in (agents_text, protocol_text):
            self.assertNotIn("<= 600", doc_text)
            self.assertIn("facade", doc_text)
            self.assertIn("shared domain contracts", doc_text)
            self.assertIn("unrelated drift", doc_text)

    def test_post_turn_gate_rejects_disjunctive_fence_sitting_prose(self) -> None:
        """Verify post-turn gate fails when response ends with disjunctive fence-sitting prose."""
        fence_sitting = "The update is ready. Would you like me to run the full check or skip to the next item?"
        result = validate_post_turn_gate(
            repo_root=ROOT,
            candidate_response=fence_sitting,
            check_layman_jargon=False,
        )
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["checks"]["decisive_recommendation_gate"]["status"], "FAIL")

    def test_post_turn_gate_accepts_replies_of_any_length(self) -> None:
        """A long, fully reasoned reply passes: this repo has no word or character ceiling (0 = unlimited)."""
        long_reply = " ".join(["clear"] * 6000)
        result = validate_post_turn_gate(
            repo_root=ROOT,
            candidate_response=long_reply,
            check_layman_jargon=False,
        )
        self.assertEqual(result["status"], "PASS", result["issues"])
        self.assertEqual(result["checks"]["word_budget_gate"]["word_count"], 6000)

    def test_word_budget_gate_still_enforces_an_explicit_ceiling(self) -> None:
        """0 means unlimited; a caller that passes a positive ceiling still gets it enforced."""
        from tools.validate_turn_gates import validate_word_budget_gate

        text = " ".join(["clear"] * 520)
        self.assertEqual(validate_word_budget_gate(text)["status"], "PASS")
        self.assertEqual(validate_word_budget_gate(text, max_words=500)["status"], "FAIL")
        self.assertEqual(validate_word_budget_gate(text, max_chars=1000)["status"], "FAIL")

    def test_validate_policy_registry_fails_closed_on_malformed_yaml(self) -> None:
        """Verify policy registry loader fails closed rather than silently swallowing corrupt YAML."""
        import tempfile
        from tools.validate_turn_gates import validate_policy_registry

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            gov_dir = tmp_root / "config" / "governance"
            gov_dir.mkdir(parents=True)
            (gov_dir / "policy_registry.yaml").write_text("policies: [unclosed", encoding="utf-8")
            res = validate_policy_registry(tmp_root)
            self.assertEqual(res["status"], "FAIL")
            self.assertTrue(any("Failed loading policy registry" in iss for iss in res["issues"]))

    def test_word_budget_gate_excludes_lineage_footer_and_markdown_link_urls(self) -> None:
        """Verify validate_word_budget_gate excludes ### Evidence & Graph Lineage footer and file:/// link URLs."""
        from tools.validate_turn_gates import validate_word_budget_gate

        body_words = " ".join(["summary"] * 265)
        long_links = " [Audit Report](file:///Users/amitayer/Git/agents/artifacts/very/long/path/to/report.md)" * 5
        lineage_footer = (
            "\n\n### Evidence & Graph Lineage\n\n"
            "| Metric | Value |\n"
            "| :--- | :--- |\n"
            "| Canonical Graph Coverage | 100% (10/10 sections) |\n"
            "| Primary Evidence Sources | " + " ".join(["source"] * 60) + " |\n"
        )
        full_text = body_words + long_links + lineage_footer
        self.assertGreater(len(full_text.split()), 330)
        res = validate_word_budget_gate(full_text, max_words=500, max_chars=5000)
        self.assertEqual(res["status"], "PASS", f"Expected PASS when lineage footer excluded, got: {res}")
        self.assertEqual(res["word_count"], 275)

    def test_layman_jargon_gate_strips_sidecar_links_without_snake_case_false_positive(self) -> None:
        """Verify validate_layman_jargon_gate strips sidecar:// markdown link targets so swarm_board/auto_open do not trigger snake_case errors."""
        text = (
            "The audit swarm has completed its investigation across all 3 tracks.\n\n"
            "[Open the Swarm Board](sidecar://swarm/swarm_board/?auto_open=false)"
        )
        res = validate_layman_jargon_gate(text)
        self.assertEqual(res["status"], "PASS", f"Unexpected violations on sidecar:// link: {res['violations']}")
        self.assertEqual(res["violations"], [])

    def test_pre_turn_gate_enforces_zero_bugfix_and_blast_radius_constraint_floor(self) -> None:
        """Verify pre-turn gate validates INV-ZERO-BUGFIX-BLAST-RADIUS-CAP and ghost-hook elimination."""
        pre = validate_pre_turn_gate(ROOT)
        self.assertEqual(pre["status"], "PASS", f"Pre-turn issues: {pre['issues']}")
        self.assertIn("zero_bugfix_constraints", pre["checks"])
        self.assertEqual(pre["checks"]["zero_bugfix_constraints"]["status"], "PASS")


if __name__ == "__main__":
    unittest.main()

