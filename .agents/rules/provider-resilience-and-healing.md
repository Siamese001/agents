---
trigger: glob
globs: "{resume_graph_engine/src/apps_rg/runtime/providers/**,resume_graph_engine/src/apps_rg/runtime/judges/**,infrastructure/**}"
paths:
  - "{resume_graph_engine/src/apps_rg/runtime/providers/**,resume_graph_engine/src/apps_rg/runtime/judges/**,infrastructure/**}"
---

# Provider Resilience & Keyless Transport Rules (`agents` Overrides)

Inherits keyless IDE execution, bounded timeouts/concurrency, and cross-family judge orthogonality from `~/.gemini/config/plugins/core-governance/rules/provider-resilience-and-healing.md`.

## `agents` Transport & Boundary Bindings

- **Governed Transports**: Drafting runs only through the keyless headless Claude CLI (`infrastructure/sdks_mcps/host_cli_drafting_transport.py` `run_claude`, binary from `CLAUDE_CLI_BIN` then `PATH`; reached from `ide_cli_generation.py` and apps_lic `host_cli_drafting.py`) with an approved model from `drafting_model_ssot.APPROVED_CLAUDE_DRAFTING_MODELS` (Haiku 4.5, Sonnet 5.5, Opus 5.5) checked before and after each call, else `UNAPPROVED_DRAFTING_MODEL`. Judging runs only through agy (`ops_scripts/agy_cli_transport.py`, `infrastructure/sdks_mcps/agy_cli_transport.py`, `x1d_ide_cli.py`, binary from `AGY_CLI_BIN`). Claude-drafted work is judged by Gemini 4 Carbon first with an agy second judge; never a Claude or OpenAI judge (`INV-CLAUDE-CLI-DRAFTING-AGY-JUDGING`).
- **Host CLI Binaries (macOS)**: Set `AGY_CLI_BIN=/Applications/Gemini.app/Contents/Helpers/agy` (stable path) and `CLAUDE_CLI_BIN` to the desktop app's bundled, signed-in Claude Code CLI, today `~/Library/Application Support/Claude/claude-code/2.1.345/e2e7c90ab5e3/claude.app/Contents/MacOS/claude`. That bundled path changes on every desktop app update; when it is stale the resolver falls back to `PATH`, then the newest desktop bundle (`allow_desktop_bundle`). Sign the CLI in once with `<CLAUDE_CLI_BIN> auth login`; the desktop app login does not carry over (`api_error: no_credential`).
- **No Commercial LLM Egress**: Never read a provider key or call a commercial LLM API over HTTP; `external_api` lanes raise `CommercialLLMEgressBlocked` (`FAIL_CLOSED_NO_COMMERCIAL_LLM`, `drafting_model_ssot.block_commercial_llm`) and child CLI environments are passed through `strip_commercial_llm_keys`.
- **Concurrency & Effort Parity**: Align semaphore concurrency with `phase1_max_parallel` (`DEFAULT_AGY_MAX_CONCURRENCY`), persist `queue_wait_seconds`, and preserve section-level `reasoning_effort` (`low`/`medium`/`high`) across suffixed model slugs in `config/provider_profiles.yaml`.
- **Deterministic Spine Floor**: Keep C0 graph allocation, X2 invariant validation, schema checks, and X3 publication disposition 100% deterministic; never coerce failing blind judge scores upward or leak X2 pass flags into blind judge prompts.
