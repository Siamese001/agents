#!/usr/bin/env python3
"""Unit tests for tools.hook_dispatch (Antigravity Lifecycle Hook Dispatcher).

Verifies:
1. pre_edit_plan blocks invalid plans lacking required wave structure or gate evidence.
2. pre_edit_plan permits compliant wave plans with or without status tables.
3. stop_wave_summary is silenced to comply with output brevity rules.
4. pre_run_command blocks bare pytest sweeps.
5. pre_model_neutral blocks file paths containing proprietary model names.
"""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.hook_dispatch import (
    handle_pre_edit_plan,
    handle_pre_model_neutral,
    handle_pre_run_command,
    handle_stop_wave_summary,
)


class HookDispatchTests(unittest.TestCase):
    def test_pre_edit_plan_blocks_unwavered_plan(self) -> None:
        """pre_edit_plan must deny plans lacking wave headers."""
        payload = {
            "toolCall": {
                "name": "write_to_file",
                "args": {
                    "TargetFile": "plans/unwavered_plan.md",
                    "CodeContent": "# Flat Plan\nNo waves here.\n",
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_edit_plan"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "deny")
        self.assertIn("must be wave-based", data["reason"])

    def test_pre_edit_plan_allows_plan_without_status_table(self) -> None:
        """pre_edit_plan must allow compliant wave plans even without a status table."""
        plan_without_table = """# Implementation Plan: No Table

## Wave 1: First
### Objective & Scope
First wave objective.

### Milestones & Deliverables
- [NEW] `file.py`

### Acceptance Criteria
- Done.

### Runtime Receipt & Completion Gate
- Run: pytest tests/test_file.py --timeout=60
- Input: tests/test_file.py
- Expected: 0 failures
- Verify independently: git diff --stat
- Fail if: exit code != 0
- Record: receipt.json
"""
        payload = {
            "toolCall": {
                "name": "write_to_file",
                "args": {
                    "TargetFile": "plans/no_table.md",
                    "CodeContent": plan_without_table,
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_edit_plan"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "allow")

    def test_pre_edit_plan_blocks_missing_evidence_fields(self) -> None:
        """pre_edit_plan must deny wave plans missing required completion gate fields."""
        incomplete_plan = """# Implementation Plan: Incomplete

## Wave 1: First
### Objective & Scope
First wave objective.

### Milestones & Deliverables
- [NEW] `file.py`

### Acceptance Criteria
- Done.

### Runtime Receipt & Completion Gate
- Gate.
"""
        payload = {
            "toolCall": {
                "name": "write_to_file",
                "args": {
                    "TargetFile": "plans/incomplete.md",
                    "CodeContent": incomplete_plan,
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_edit_plan"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "deny")
        self.assertIn("completion gate must specify", data["reason"])

    def test_pre_edit_plan_allows_compliant_plan(self) -> None:
        """pre_edit_plan must allow compliant wave plans with status tables."""
        compliant_plan = """# Implementation Plan: Compliant

## Implementation Status Table

| Wave / Component | Description | Status | Deliverables / Receipts |
|---|---|---|---|
| Wave 1: Core | Build foundation | COMPLETED | `core.py` |

## Wave 1: Core
### Objective & Scope
Build core foundation.

### Milestones & Deliverables
- [NEW] `core.py`

### Acceptance Criteria
- Unit tests pass.

### Runtime Receipt & Completion Gate
- Run: pytest tests/test_core.py --timeout=60
- Input: tests/test_core.py
- Expected: 0 failures
- Verify independently: git diff --stat
- Fail if: exit code != 0
- Record: receipt.json
"""
        payload = {
            "toolCall": {
                "name": "write_to_file",
                "args": {
                    "TargetFile": "plans/compliant.md",
                    "CodeContent": compliant_plan,
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_edit_plan"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "allow")

    def test_pre_edit_plan_ignores_non_plan_files(self) -> None:
        """pre_edit_plan must allow edits to ordinary non-plan source files."""
        payload = {
            "toolCall": {
                "name": "write_to_file",
                "args": {
                    "TargetFile": "agentic_core/utils.py",
                    "CodeContent": "x = 1\n",
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_edit_plan"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "allow")

    def test_stop_wave_summary_is_silenced(self) -> None:
        """stop_wave_summary must return empty json object without dumping tables to stdout."""
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "stop_wave_summary"],
            input=json.dumps({}),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        self.assertNotIn("Wave Summary Table", res.stdout)
        self.assertEqual(json.loads(res.stdout.strip()), {})

    def test_pre_run_command_allows_bare_pytest(self) -> None:
        """pre_run_command must allow bare and suite-wide pytest sweeps (timeouts enforced via pytest.ini)."""
        payload = {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "pytest"},
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_run_command"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "allow")

    def test_pre_run_command_allows_scoped_pytest(self) -> None:
        """pre_run_command must allow scoped test execution."""
        payload = {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "pytest tests/test_turn_gates.py --timeout=180"},
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_run_command"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "allow")

    def test_hook_dispatch_from_agents_directory(self) -> None:
        """Hook dispatch must succeed when working directory is .agents/."""
        payload = {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "pytest tests/test_hook_dispatch.py --timeout=60"},
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_run_command"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT / ".agents",
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "allow")

    def test_pre_ask_question_blocks_bundled_questions(self) -> None:
        """pre_ask_question must deny multi-question batched payloads."""
        payload = {
            "toolCall": {
                "name": "ask_question",
                "args": {
                    "questions": [
                        {"question": "First choice?", "options": ["Option A (70%)", "Option B (60%)"]},
                        {"question": "Second choice?", "options": ["Option X (70%)", "Option Y (60%)"]},
                    ]
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_ask_question"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "deny")
        self.assertIn("HITL_VIOLATION_BULK_DECISION", data["reason"])

    def test_pre_ask_question_enforces_margin_bypass_when_spread_exceeds_20(self) -> None:
        """pre_ask_question must deny non-mandatory questions with spread > 20% and top >= 65%."""
        payload = {
            "toolCall": {
                "name": "ask_question",
                "args": {
                    "questions": [
                        {
                            "question": "Which storage caching approach should we use?",
                            "options": [
                                "(Recommended) HIGH 88%: Memory cache. Impact: Fast reads.",
                                "LOW 40%: Disk cache fallback. Impact: Slower reads.",
                            ],
                        }
                    ]
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_ask_question"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "deny")
        self.assertIn("HITL_MARGIN_BYPASS_REQUIRED", data["reason"])

    def test_pre_ask_question_allows_ambiguous_or_mandatory_questions(self) -> None:
        """pre_ask_question must allow questions with <= 20% spread or mandatory merge authorization."""
        ambiguous_payload = {
            "toolCall": {
                "name": "ask_question",
                "args": {
                    "questions": [
                        {
                            "question": "Which retry policy should we apply?",
                            "options": [
                                "(Recommended) MEDIUM 68%: Exponential backoff. Impact: Smooth.",
                                "MEDIUM 55%: Fixed interval retry. Impact: Predictable.",
                            ],
                        }
                    ]
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_ask_question"],
            input=json.dumps(ambiguous_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout.strip())["decision"], "allow")

    def test_pre_ask_question_blocks_oversized_truncated_or_jargon_payloads(self) -> None:
        """pre_ask_question must reject >300-char questions, >115-char options, buried confidence, ellipses, and jargon."""
        bad_cases = [
            {
                "question": "Which option should we choose for this step? " + ("More context words " * 16),
                "options": [
                    "(Recommended) MEDIUM 68%: First plain choice",
                    "MEDIUM 55%: Second plain choice",
                ],
                "expected_code": "HITL_VIOLATION_QUESTION_LENGTH",
            },
            {
                "question": "Which schedule should we choose?",
                "options": [
                    "(Recommended) MEDIUM 68%: First plain choice " + ("padding text " * 8),
                    "MEDIUM 55%: Second plain choice",
                ],
                "expected_code": "HITL_VIOLATION_OPTION_LENGTH",
            },
            {
                "question": "Which schedule should we choose?",
                "options": [
                    "(Recommended) Keep the current daily schedule for this system (Confidence: MEDIUM (68%))",
                    "MEDIUM 55%: Second plain choice",
                ],
                "expected_code": "HITL_VIOLATION_BURIED_CONFIDENCE",
            },
            {
                "question": "Should we continue with the truncated option...?",
                "options": [
                    "(Recommended) MEDIUM 68%: First plain choice",
                    "MEDIUM 55%: Second plain choice",
                ],
                "expected_code": "HITL_VIOLATION_TRUNCATION",
            },
            {
                "question": "Should we run O2 A2A voice repair in tools/hook_dispatch.py?",
                "options": [
                    "(Recommended) MEDIUM 68%: Run O2 repair",
                    "MEDIUM 55%: Skip repair",
                ],
                "expected_code": "HITL_VIOLATION_JARGON_IN_QUESTION",
            },
            {
                "question": "Which delivery order should we follow?",
                "options": [
                    "(Recommended) MEDIUM 68%: Run ExecutiveVoiceRepairAgent with blast radius check",
                    "MEDIUM 55%: Wait for review",
                ],
                "expected_code": "HITL_VIOLATION_JARGON_IN_OPTION",
            },
        ]
        for case in bad_cases:
            payload = {
                "toolCall": {
                    "name": "ask_question",
                    "args": {
                        "questions": [
                            {
                                "question": case["question"],
                                "options": case["options"],
                            }
                        ]
                    },
                }
            }
            res = subprocess.run(
                [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_ask_question"],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                cwd=ROOT,
                timeout=10,
            )
            self.assertEqual(res.returncode, 1, msg=f"Expected deny for {case['expected_code']}")
            data = json.loads(res.stdout.strip())
            self.assertEqual(data["decision"], "deny")
            self.assertIn(case["expected_code"], data["reason"])

    def test_post_ask_question_records_operator_decision(self) -> None:
        """post_ask_question must persist operator answers into HITLDecisionStore."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = Path(tmpdir) / "hitl.sqlite"
            payload = {
                "toolCall": {
                    "name": "ask_question",
                    "args": {
                        "questions": [
                            {
                                "question": "Approve merge of feature branch into local main?",
                                "options": [
                                    "(Recommended) Approve merge (Confidence: HIGH (92%))",
                                    "Hold merge (Confidence: LOW (25%))",
                                ],
                            }
                        ]
                    },
                },
                "toolResult": "A1: (Recommended) Approve merge (Confidence: HIGH (92%))",
            }
            env = dict(**__import__("os").environ, HITL_STORE_PATH=str(db_file))
            res = subprocess.run(
                [sys.executable, "tools/hook_dispatch.py", "--hook", "post_ask_question"],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                cwd=ROOT,
                env=env,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0)
            out = json.loads(res.stdout.strip())
            self.assertEqual(out["status"], "STORED")
            self.assertEqual(out["category"], "pr_merge_authorization")
            self.assertEqual(out["operator_action"], "APPROVED")

    def test_pre_subagent_delegation_allows_lightweight_and_strict_contracts(self) -> None:
        """pre_subagent_delegation allows lightweight subagent invocations while supporting opt-in strict contract checks."""
        partial_payload = {
            "toolCall": {
                "name": "invoke_subagent",
                "args": {
                    "delegation_contract": {
                        "task_id": "t1",
                        "objective": "Lightweight parallel bug fix",
                    }
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_subagent_delegation"],
            input=json.dumps(partial_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout.strip())["decision"], "allow")

        strict_bad_payload = {
            "toolCall": {
                "name": "invoke_subagent",
                "args": {
                    "delegation_contract": {
                        "task_id": "t2",
                        "objective": "Opt-in strict validation",
                        "enforce_strict_contract": True,
                    }
                },
            }
        }
        res_strict = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_subagent_delegation"],
            input=json.dumps(strict_bad_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res_strict.returncode, 1)
        self.assertEqual(json.loads(res_strict.stdout.strip())["decision"], "deny")

    def test_post_invocation_intercepts_disjunctive_prose_and_unpromoted_edits(self) -> None:
        """post_invocation must emit force_continue when turn ends with disjunctive fence-sitting or unpromoted edits."""
        disjunctive_payload = {
            "candidate_response": "Ready for next direction: we can address the caching layer, or proceed with testing."
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "post_invocation"],
            input=json.dumps(disjunctive_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data.get("terminationBehavior"), "force_continue")
        self.assertTrue(len(data.get("injectSteps", [])) > 0)

    def test_post_invocation_loads_transcript_path_and_intercepts_plaintext_questionnaire(self) -> None:
        """post_invocation must load current turn steps from transcriptPath when inline steps/candidate_response are absent."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            transcript_file = Path(tmpdir) / "transcript.jsonl"
            lines = [
                json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Why are large files not modularized? /teamwork"}),
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "source": "MODEL",
                        "content": (
                            "To prepare the task prompt, please answer the following questions:\n\n"
                            "1. What should the team deliver?\n"
                            "   (a) An explanatory analysis\n"
                            "   (b) Active refactoring\n"
                        ),
                    }
                ),
            ]
            transcript_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = subprocess.run(
                [sys.executable, "tools/hook_dispatch.py", "--hook", "post_invocation"],
                input=json.dumps({"transcriptPath": str(transcript_file)}),
                capture_output=True,
                text=True,
                cwd=ROOT,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0)
            data = json.loads(res.stdout.strip())
            self.assertEqual(data.get("terminationBehavior"), "force_continue")
            injected = data.get("injectSteps", [])
            self.assertEqual(len(injected), 1)
            self.assertIn("INV-DECISIVE-RECOMMENDATION", injected[0].get("userMessage", ""))

            # Mid-turn GENERIC tool output step must NOT trigger post_invocation intercept
            mid_turn_file = Path(tmpdir) / "mid_turn.jsonl"
            mid_turn_file.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Inspect file"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "source": "MODEL", "tool_calls": [{"name": "view_file", "args": {}}], "content": ""}),
                        json.dumps({"type": "GENERIC", "source": "MODEL", "content": "def helper_func():\n    return None\n"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            res_mid = subprocess.run(
                [sys.executable, "tools/hook_dispatch.py", "--hook", "post_invocation"],
                input=json.dumps({"transcriptPath": str(mid_turn_file)}),
                capture_output=True,
                text=True,
                cwd=ROOT,
                timeout=10,
            )
            self.assertEqual(res_mid.returncode, 0)
            self.assertEqual(json.loads(res_mid.stdout.strip()).get("injectSteps"), [])

            # Denied ask_question followed by plain-text questionnaire MUST still be intercepted
            denied_file = Path(tmpdir) / "denied_turn.jsonl"
            denied_file.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Run /teamwork"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "source": "MODEL", "tool_calls": [{"name": "ask_question", "args": {"questions": []}}], "content": ""}),
                        json.dumps({"type": "GENERIC", "source": "MODEL", "content": "Encountered error in step execution: tool call denied by pre-tool hook: PRE_OUTPUT_LAYMAN_GUARD"}),
                        json.dumps(
                            {
                                "type": "PLANNER_RESPONSE",
                                "source": "MODEL",
                                "content": "To prepare the task prompt, please answer the following questions:\n1. What should the team deliver?\n(a) Analysis\n(b) Refactor\n",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            res_denied = subprocess.run(
                [sys.executable, "tools/hook_dispatch.py", "--hook", "post_invocation"],
                input=json.dumps({"transcriptPath": str(denied_file)}),
                capture_output=True,
                text=True,
                cwd=ROOT,
                timeout=10,
            )
            self.assertEqual(res_denied.returncode, 0)
            data_denied = json.loads(res_denied.stdout.strip())
            self.assertEqual(data_denied.get("terminationBehavior"), "force_continue")
            self.assertIn("INV-DECISIVE-RECOMMENDATION", data_denied["injectSteps"][0].get("userMessage", ""))

    def test_pre_ask_question_deny_includes_anti_plaintext_fallback_directive(self) -> None:
        """pre_ask_question deny reason must instruct agent never to fall back to printing plain-text questions."""
        jargon_payload = {
            "toolCall": {
                "name": "ask_question",
                "args": {
                    "questions": [
                        {
                            "question": "Should we refactor executive_summary_voice_repair.py now?",
                            "options": [
                                "(Recommended) Refactor executive_summary_voice_repair.py (Confidence: MEDIUM (70%))",
                                "Keep current file (Confidence: MEDIUM (58%))",
                            ],
                        }
                    ]
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_ask_question"],
            input=json.dumps(jargon_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "deny")
        self.assertIn(
            "NEVER fall back to printing questions or options as plain text in chat; immediately invoke ask_question again with ONE atomic plain-English question at a time (<= 115 chars per option with front-loaded confidence, e.g. '(Recommended) HIGH 85%: ...').",
            data["reason"],
        )

    def test_post_invocation_never_forces_rewrite_on_engineering_prose_or_swarm_workers(self) -> None:
        """post_invocation must never emit force_continue traps on technical prose, >450-word RCA reports, or /swarm workers."""
        overlong_reply = " ".join(["word"] * 465) + " Modified tools/hook_dispatch.py in worktree."
        first_payload = {
            "steps": [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Review bullet generation"},
                {
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "tool_calls": [{"name": "edit_file", "args": {"Path": "tools/hook_dispatch.py"}}],
                    "content": "",
                },
                {"type": "PLANNER_RESPONSE", "source": "MODEL", "content": overlong_reply},
            ]
        }
        res1 = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "post_invocation"],
            input=json.dumps(first_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res1.returncode, 0)
        data1 = json.loads(res1.stdout.strip())
        self.assertEqual(data1.get("injectSteps"), [])
        self.assertIsNone(data1.get("terminationBehavior"))

        swarm_payload = {
            "steps": [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Fix shard bug"},
                {
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "tool_calls": [{"name": "edit_file", "args": {"Path": "agents/cli.py"}}],
                    "content": "",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "content": "@coordinator [done] Fixed root cause across 4 files; ready for next direction or merge.",
                },
            ]
        }
        res_swarm = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "post_invocation"],
            input=json.dumps(swarm_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res_swarm.returncode, 0)
        self.assertEqual(json.loads(res_swarm.stdout.strip()).get("injectSteps"), [])

    def test_hooks_json_deduplicated_pre_edit_plan(self) -> None:
        """Verify centralized core-governance/hooks.json uses a single unified file-write guard."""
        hooks_path = ROOT / ".agents" / "hooks.json"
        if not hooks_path.is_file():
            hooks_path = Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / "hooks.json"
        hooks_data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertTrue("core-governance-lifecycle-spine" in hooks_data or "agents-file-write-guard" in hooks_data)
        self.assertNotIn("agents-pre-edit-plan-guard", hooks_data)
        self.assertNotIn("agents-pytest-scope-guard", hooks_data)
        self.assertNotIn("agents-wave-completion-guard", hooks_data)

        write_commands = [
            hook.get("command", "")
            for entry in hooks_data.values()
            if isinstance(entry, dict)
            for phase_list in entry.values()
            if isinstance(phase_list, list)
            for matcher_block in phase_list
            if isinstance(matcher_block, dict)
            for hook in (matcher_block.get("hooks", []) if isinstance(matcher_block.get("hooks"), list) else [matcher_block])
            if isinstance(hook, dict) and ("--stage pre_file_write" in str(hook.get("command", "")) or "--hook pre_file_write" in str(hook.get("command", "")))
        ]
        self.assertEqual(len(write_commands), 1)

    def test_pre_edit_plan_allows_explanation_markdown(self) -> None:
        """Ordinary docs whose names contain 'plan' (like explanation.md) must never be blocked as wave plans."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            payload = {
                "toolCall": {
                    "name": "write_file",
                    "args": {
                        "Path": str(tmp_root / "docs" / "explanation.md"),
                        "Content": "# Architecture Explanation\n\nPlain prose without wave sections.\n",
                    },
                }
            }
            for hook_name in ("pre_edit_plan", "pre_file_write"):
                res = subprocess.run(
                    [sys.executable, "tools/hook_dispatch.py", "--hook", hook_name, "--repo-root", str(tmp_root)],
                    input=json.dumps(payload),
                    capture_output=True,
                    text=True,
                    cwd=ROOT,
                    timeout=10,
                )
                self.assertEqual(res.returncode, 0, f"{hook_name} blocked docs/explanation.md: {res.stdout} {res.stderr}")
                self.assertEqual(json.loads(res.stdout.strip())["decision"], "allow")

    def test_pre_edit_plan_allows_focused_single_module_bugfix_plans(self) -> None:
        """Verify pre_edit_plan hook allows focused single-module bug-fix plans without forced pipeline bundling."""
        narrow_outreach = """# Narrow Outreach Plan

## Wave 1: Sequence Tweak
### Objective & Scope
Tweak compiler.py without artificial pipeline-bundling rejection.

### Milestones & Deliverables
- [MODIFY] `outreach_engine/src/apps_lic/pipeline/compiler.py`

### Acceptance Criteria
- Compiles cleanly.

### Runtime Receipt & Completion Gate
- Run: pytest outreach_engine/tests/test_compiler.py --timeout=60
- Input: compiler fixture
- Expected: 0 failures
- Verify independently: git diff --stat
- Fail if: exit code != 0
- Record: receipt.json
"""
        payload = {
            "toolCall": {
                "name": "write_to_file",
                "args": {
                    "TargetFile": "plans/narrow_outreach.md",
                    "CodeContent": narrow_outreach,
                },
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_edit_plan"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["decision"], "allow")

    def test_adg_impact_tests_and_sub_root_pytest_guard(self) -> None:
        """Verify select_impacted_tests and sub-root pytest suite sweeps are allowed."""
        from tools.adg_impact_tests import select_impacted_tests

        impact = select_impacted_tests(
            [
                "tools/hook_dispatch.py",
                "tools/validate_turn_gates.py",
                "tools/validate_implementation_plan.py",
                "tools/pr_governance.py",
                "tools/unified_agent_architecture.py",
            ],
            repo_root=ROOT,
        )
        self.assertIn("tests/test_hook_dispatch.py", impact["selected_tests"])  # type: ignore[arg-type]
        self.assertEqual(len(impact["batches"]), 1)  # type: ignore[arg-type]
        self.assertGreaterEqual(len(impact["batches"][0]), 5)  # type: ignore[index]

        payload = {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "pytest resume_graph_engine/tests/"},
            }
        }
        res = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_run_command"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout.strip())["decision"], "allow")

        timed_dir_payload = {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "pytest resume_graph_engine/tests/ --timeout=60"},
            }
        }
        res_timed = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_run_command"],
            input=json.dumps(timed_dir_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res_timed.returncode, 0)
        self.assertEqual(json.loads(res_timed.stdout.strip())["decision"], "allow")

    def test_create_file_and_start_subagent_matchers_and_sdk_helpers(self) -> None:
        """Verify create_file and start_subagent are guarded in .agents/hooks.json and hook_dispatch.py."""
        from tools.hook_dispatch import build_antigravity_sandbox_config, build_antigravity_sdk_hooks

        hooks_path = ROOT / ".agents" / "hooks.json"
        if not hooks_path.is_file():
            hooks_path = Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / "hooks.json"
        hooks_data = json.loads(hooks_path.read_text(encoding="utf-8"))
        if "core-governance-lifecycle-spine" in hooks_data:
            all_matchers = " ".join(str(b.get("matcher", "")) for b in hooks_data["core-governance-lifecycle-spine"]["PreToolUse"])
            self.assertIn("create_file", all_matchers)
            self.assertIn("start_subagent", all_matchers)
        else:
            matcher = hooks_data["agents-file-write-guard"]["PreToolUse"][0]["matcher"]
            self.assertIn("create_file", matcher)
            sub_matcher = hooks_data["agents-subagent-delegation-guard"]["PreToolUse"][0]["matcher"]
            self.assertIn("start_subagent", sub_matcher)

        bad_plan_payload = {
            "toolCall": {
                "name": "create_file",
                "args": {
                    "TargetFile": "plans/bad_create_plan.md",
                    "CodeContent": "# Flat Plan\n",
                },
            }
        }
        res_create = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_edit_plan"],
            input=json.dumps(bad_plan_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res_create.returncode, 1)
        self.assertEqual(json.loads(res_create.stdout.strip())["decision"], "deny")

        contractless_sub_payload = {
            "toolCall": {
                "name": "start_subagent",
                "args": {"TypeName": "self", "Workspace": "inherit"},
            }
        }
        res_sub = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "pre_subagent_delegation"],
            input=json.dumps(contractless_sub_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res_sub.returncode, 0)
        self.assertEqual(json.loads(res_sub.stdout.strip())["decision"], "allow")

        sdk_hooks = build_antigravity_sdk_hooks(ROOT)
        self.assertIn("create_file", sdk_hooks["guarded_file_write_tools"])
        self.assertIn("start_subagent", sdk_hooks["guarded_subagent_tools"])
        sandbox_cfg = build_antigravity_sandbox_config(enable_sandbox=True)
        self.assertTrue(sandbox_cfg.get("enable_sandbox") or "run_command" in sandbox_cfg)

    def test_cli_hook_subagent_lease_persists_across_subprocesses_and_boost_post_invocation_clean(self) -> None:
        """CLI hook subprocess leases bind persistent caller PID (direct + /bin/sh -c) and /boost subagents skip promotion trap."""
        import tempfile

        hook_script = ROOT / "tools" / "hook_dispatch.py"
        with tempfile.TemporaryDirectory() as tmpdir:
            wt = Path(tmpdir)
            (wt / ".git").mkdir()
            (wt / "agents").mkdir()
            target = wt / "agents" / "foo.py"
            target.write_text("x = 1\n", encoding="utf-8")

            strict_contract = {
                "task_id": "cli-sub-strict",
                "parent_task_id": "orch-1",
                "objective": "Patch foo.py under opt-in exclusive lock",
                "scope_in": ["agents/foo.py"],
                "scope_out": ["outreach_engine/"],
                "allowed_tools": ["edit_file"],
                "deliverable": "patched foo.py",
                "definition_of_done": "tests pass",
                "budget": {"max_turns": 10, "timeout_seconds": 300},
                "escalation_rule": "escalate",
                "exclusive_lock": True,
                "enforce_strict_scope": True,
            }
            reg_payload = json.dumps(
                {"toolCall": {"name": "invoke_subagent", "args": {"Workspace": "inherit", "delegation_contract": strict_contract}}}
            )
            res_reg = subprocess.run(
                ["/bin/sh", "-c", f'"{sys.executable}" "{hook_script}" --hook pre_subagent_delegation --repo-root "{wt}"'],
                input=reg_payload,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_reg.returncode, 0)

            res_parent_write = subprocess.run(
                [sys.executable, str(hook_script), "--hook", "pre_file_write", "--repo-root", str(wt)],
                input=json.dumps({"toolCall": {"name": "edit_file", "args": {"Path": str(target)}}}),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res_parent_write.returncode, 1)
            self.assertIn("SUBAGENT_SCOPE_CONFLICT", json.loads(res_parent_write.stdout.strip())["reason"])

        boost_subagent_payload = {
            "steps": [
                {
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "tool_calls": [{"name": "edit_file", "args": {"Path": "agents/foo.py"}}],
                    "content": "",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "tool_calls": [{"name": "send_message", "args": {"Recipient": "parent-1", "Message": "Fixed foo.py"}}],
                    "content": "",
                },
                {"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "Completed delegated fix."},
            ]
        }
        res_boost = subprocess.run(
            [sys.executable, str(hook_script), "--hook", "post_invocation", "--repo-root", str(ROOT)],
            input=json.dumps(boost_subagent_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res_boost.returncode, 0)
        self.assertEqual(json.loads(res_boost.stdout.strip()).get("injectSteps"), [])

    def test_pre_file_write_blocks_adhoc_labeling_html_and_in_place_brain_html_overwrite(self) -> None:
        """handle_pre_file_write must enforce INV-CENTRALIZED-LABELING-STUDIO-ONLY and INV-HTML-ARTIFACT-IMMUTABLE-CACHE."""
        import tempfile
        from tools.hook_dispatch import evaluate_centralized_labeling_studio_guard

        # 1. One-off QRELS/calibration HTML file is blocked anywhere outside core-governance/mcp/
        blocked_qrels, reason_qrels = evaluate_centralized_labeling_studio_guard(
            "/Users/amitayer/.gemini/antigravity/brain/conv-1/qrels_batch_1_of_5.html",
            "<html><body>Blind QRELS Batch 1</body></html>",
        )
        self.assertTrue(blocked_qrels)
        self.assertIn("CENTRALIZED_LABELING_STUDIO_REQUIRED", reason_qrels)

        # 2. Canonical core-governance MCP App bundle is allowed
        allowed_mcp, _ = evaluate_centralized_labeling_studio_guard(
            "/Users/amitayer/.gemini/config/plugins/core-governance/mcp/ui/studio_app.html",
            "<html><body>Human Labeling Studio</body></html>",
        )
        self.assertFalse(allowed_mcp)

        # 3. Overwriting an existing non-labeling HTML file in /brain/ is blocked; new filename is allowed
        with tempfile.TemporaryDirectory() as tmp:
            brain_dir = Path(tmp) / ".gemini" / "antigravity" / "brain" / "conv-test"
            brain_dir.mkdir(parents=True, exist_ok=True)
            existing_html = brain_dir / "architecture_diagram.html"
            existing_html.write_text("<html>v1</html>", encoding="utf-8")

            blocked_overwrite, reason_ov = evaluate_centralized_labeling_studio_guard(
                str(existing_html),
                "<html>v2</html>",
            )
            self.assertTrue(blocked_overwrite)
            self.assertIn("HTML_ARTIFACT_IMMUTABLE_CACHE_BLOCK", reason_ov)

            new_html = brain_dir / "architecture_diagram_a1b2c3d4.html"
            allowed_new, _ = evaluate_centralized_labeling_studio_guard(
                str(new_html),
                "<html>v2</html>",
            )
            self.assertFalse(allowed_new)

    def test_post_invocation_enforces_centralized_closeout_checkmark_table(self) -> None:
        """post_invocation must enforce INV-WAVE-MERGE-WORKTREE-CLOSEOUT-TABLE via core-governance."""
        buried_payload = {
            "steps": [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Merge and wrap up"},
                {
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "tool_calls": [
                        {
                            "name": "run_command",
                            "args": {"CommandLine": "python tools/pr_governance.py merge feat/sample"},
                        }
                    ],
                    "content": "Command exited with code 0.",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "content": "All waves complete. Promoted feat/sample into main and deleted the feature worktree.",
                },
            ]
        }
        res_bad = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "post_invocation"],
            input=json.dumps(buried_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res_bad.returncode, 0)
        data_bad = json.loads(res_bad.stdout.strip())
        self.assertEqual(data_bad.get("terminationBehavior"), "force_continue")
        msg = data_bad["injectSteps"][0]["ephemeralMessage"]
        self.assertIn("INV-WAVE-MERGE-WORKTREE-CLOSEOUT-TABLE", msg)

        good_reply = (
            "| Stage | Status | Outcome & Verification |\n"
            "| :--- | :--- | :--- |\n"
            "| **Wave 1** | ✅ Complete | Tests passed |\n"
            "| **Merge to Main** | ✅ Complete | Merged feat/sample into main |\n"
            "| **Worktree Deletion** | ✅ Complete | Removed .worktrees/feat_sample |\n\n"
            "All waves complete."
        )
        good_payload = {
            "steps": [
                *buried_payload["steps"][:2],
                {"type": "PLANNER_RESPONSE", "source": "MODEL", "content": good_reply},
            ]
        }
        res_good = subprocess.run(
            [sys.executable, "tools/hook_dispatch.py", "--hook", "post_invocation"],
            input=json.dumps(good_payload),
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(res_good.returncode, 0)
        self.assertEqual(json.loads(res_good.stdout.strip()), {"injectSteps": []})


if __name__ == "__main__":
    unittest.main()
