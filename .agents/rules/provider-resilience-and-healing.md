---
trigger: glob
globs: "{resume_graph_engine/src/apps_rg/runtime/providers/**,resume_graph_engine/src/apps_rg/runtime/judges/**,infrastructure/**}"
paths:
  - "{resume_graph_engine/src/apps_rg/runtime/providers/**,resume_graph_engine/src/apps_rg/runtime/judges/**,infrastructure/**}"
---

# Provider Resilience & Keyless Transport Rules (`agents` Overrides)

Inherits keyless IDE execution, bounded timeouts/concurrency, and cross-family judge orthogonality from `~/.gemini/config/plugins/core-governance/rules/provider-resilience-and-healing.md`.

## `agents` Transport & Boundary Bindings

- **Governed Transports**: Drafting runs only through the keyless headless Claude CLI (`infrastructure/sdks_mcps/host_cli_drafting_transport.py` `run_claude`, binary from `CLAUDE_CLI_BIN` then `PATH`; reached from `ide_cli_generation.py` and apps_lic `host_cli_drafting.py`) with an approved model from `drafting_model_ssot.APPROVED_CLAUDE_DRAFTING_MODELS` (Haiku 4.5, Haiku 5.5, Sonnet 5.5, Sonnet 5.6, Opus 5.5, Opus 5.6) checked before and after each call, else `UNAPPROVED_DRAFTING_MODEL`. Every judge, selector, auditor and reviewer runs only through the keyless headless OpenAI CLI (`infrastructure/sdks_mcps/openai_cli_transport.py` `run_openai_cli`; apps_rg `x1d_ide_cli.py`, apps_lic `ide_cli_judge.py`, research and eval judges) with a model on `drafting_model_ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS`, paired per role in the `openai_cli_judge_pairing` block of `config/provider_profiles.yaml` (Slot 1 and Slot 2 are two separate calls; never a Claude judge on Claude-drafted work) (`INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING`).
- **Host CLI Binaries (macOS)**: The judging CLI is the ChatGPT app's bundled `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex` (a wrapper; the transport resolves, version-checks and hashes the real executable behind it). `OPENAI_CLI_BIN` may name another absolute path; `PATH` is never searched, and a CLI older than the floor is refused. It judges only on the operator's enterprise ChatGPT sign-in (`codex login`; plan types and email domains in `openai_cli_judge_pairing.sign_in`), checked before every call: no sign-in, an API-key sign-in or any other account fails closed. Set `CLAUDE_CLI_BIN` to the desktop app's bundled, signed-in Claude Code CLI, today `~/Library/Application Support/Claude/claude-code/2.1.345/e2e7c90ab5e3/claude.app/Contents/MacOS/claude`. That bundled path changes on every desktop app update; when it is stale the resolver falls back to `PATH`, then the newest desktop bundle (`allow_desktop_bundle`). Sign the CLI in once with `<CLAUDE_CLI_BIN> auth login`; the desktop app login does not carry over (`api_error: no_credential`).
- **No Commercial LLM Egress**: Never read a provider key or call a commercial LLM API over HTTP; `external_api` lanes raise `CommercialLLMEgressBlocked` (`FAIL_CLOSED_NO_COMMERCIAL_LLM`, `drafting_model_ssot.block_commercial_llm`) and child CLI environments are passed through `strip_commercial_llm_keys`.
- **Concurrency & Effort Parity**: Align semaphore concurrency with `phase1_max_parallel` (`DEFAULT_OPENAI_CLI_MAX_CONCURRENCY`, `OPENAI_CLI_MAX_CONCURRENCY`), persist `queue_wait_seconds`, and keep reasoning effort a separate per-role setting (`openai_cli_judge_pairing`), never a model slug suffix.
- **Deterministic Spine Floor**: Keep C0 graph allocation, X2 invariant validation, schema checks, and X3 publication disposition 100% deterministic; never coerce failing blind judge scores upward or leak X2 pass flags into blind judge prompts.
