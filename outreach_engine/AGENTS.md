# Workspace Execution Policy - apps_lic_v2

## Branch and worktree isolation
- Creating, switching, or inspecting a branch or worktree is a Git-only operation.
- Keep generated environments and test artifacts outside version control.

## Standalone Subsystem Architecture
- `apps_lic_v2` is an independent, self-contained subsystem with standard library and local package dependencies only.
- All domain models, prompt compilers, validators, touch sequence schedulers, and judge evaluators are locally bounded under `src/apps_lic/`.

## Drafting & Judging (`INV-CLAUDE-CLI-DRAFTING-AGY-JUDGING`)
- Touches 1-3 and single drafts are written by an approved Claude model (`claude-sonnet-5-5` pin) through the keyless headless Claude CLI (`src/apps_lic/runtime/providers/host_cli_drafting.py` -> `infrastructure/sdks_mcps/host_cli_drafting_transport.py`, `cli_drafting` in `config/provider_profiles.yaml`). Drafts must cite only verified facts; failed validators trigger bounded redrafts.
- The template composer runs only for `--offline-smoke` (or pytest without a configured CLI) and is labelled offline, never model-drafted. Production fails closed with `DRAFTING_CLI_UNAVAILABLE` when the CLI is missing.
- Every judge (rubric panel, X1D primary/secondary, handoff) runs on agy (`ide_cli_judging`, Gemini 4 Carbon first, Hydrogen second); no Claude or OpenAI judge. Any `external_api` lane raises `CommercialLLMEgressBlocked` (`FAIL_CLOSED_NO_COMMERCIAL_LLM`); provider keys are never read.

## Validation & Root-Cause Bug Resolution
- Do not trigger implicit test sweeps on branch switch alone; during bug fixes, refactoring, `/boost`, or `/swarm`, run any impacted test slices or the full `outreach_engine/tests/` suite (`--timeout=60`) without restriction.
