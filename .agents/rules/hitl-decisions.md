---
trigger: always_on
---

# HITL Decision Governance (`agents` Overrides)

Inherits atomic `ask_question` presentation, context-aware `20%` margin (`0.20`) + `65%` floor (`0.65`), and dual-tier Merkle persistence (`INV-CENTRALIZED-HITL-QUESTION-STORE`) from `~/.gemini/config/plugins/core-governance/rules/hitl-decisions.md`.

## `agents` Thresholds & Domain Gates

1. **Visibility & Zero-Jargon Caps (`INV-HITL-QUESTION-MAX-CHARS`, `INV-HITL-OPTION-MAX-CHARS`, `INV-HITL-ZERO-JARGON`)**:
   - `question` prompt text must not exceed **300 characters** (`INV-HITL-QUESTION-MAX-CHARS`).
   - Each option label must not exceed **115 characters** (`INV-HITL-OPTION-MAX-CHARS`) with front-loaded confidence in the first `45` chars (`(Recommended) HIGH 85%: ... Impact: ...`) and zero truncation ellipses (`...`).
   - Keep `question` and `options` in 100% plain English (`0` jargon violations under `INV-HITL-ZERO-JARGON`); engineering artifacts (`implementation_plan.md`, `plans/*.md`, `walkthrough.md`) retain technical precision.
2. **Calibrated Confidence & Plan-Only Firewall**:
   - Compute calibrated confidence via `tools/hitl_governance.py` (`blast_radius_layers` carries `0.0` penalty across bug fixes and refactors) backed by dual-tier persistence: the git-root ledger `artifacts/governance/hitl_decisions.sqlite` and the global `~/.gemini/config/plugins/core-governance/.local_data/global_hitl_decisions.sqlite`.
   - Honor `PLAN ONLY` / `NO IMPLEMENT` by setting `RequestFeedback: false` on `implementation_plan.md` and halting (`validate_approval_origin()`).
3. **Model Catalog Ambiguity & Relay Decomposition (`INV-HITL-RELAY-DECOMPOSITION`)**:
   - Model slugs in prompts, plans, or code must resolve against `resume_graph_engine/src/apps_rg/config/provider_profiles.yaml` (loaded by the pipeline via `apps_rg.config_root.get_provider_profiles_path()`; `config/provider_profiles.yaml` is its byte-identical mirror read by governance linters, parity-checked by `tools/ssot_sprawl_scanner.py`); unapproved tokens halt for an atomic `ask_question` resolution. Evaluate model pin changes on retry-cascade math, `reasoning_effort: low` isolation, and cross-family judge orthogonality.
   - Decompose `/teamwork` or subagent questionnaires into sequential atomic `ask_question` calls when $\Delta \le 20\%$. Enforced at runtime by the core-governance spine (`hitl_lifecycle_hook.py` pre/post `ask_question` validation and the `post_invocation` disjunctive-reply intercept) and at commit/push time by `tools/validate_turn_gates.py`. The former repo `agents-hitl-atomic-guard` hook was retired with `.agents/hooks.json` and no longer runs.
