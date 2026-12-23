# apps_rg - App Agent Contract

> `apps_rg` owns the resume-generation app surface. Its active contract, architecture, and runtime details live in this app package.

## Scope

`apps_rg` owns app-specific prompt assembly, runtime sections, contracts, profiles, tests, and evidence artifacts under `apps_rg/`. Root-cause bug fixes and cohesive cross-spine refactors across `apps_rg/` and its upstream/downstream contracts execute freely with zero file-count, file-size, line-count, or blast-radius caps (`INV-REFACTOR-EXTENT-UNBOUNDED`) while keeping directional inter-subsystem and storage import boundaries intact.

## Core invariants

- Accomplishments and figures come only from career records (`fact_inventory/`) that cite a source document or an explicit operator confirmation; the records are never self-certifying (`approved_by_graph_presence` without source provenance is forbidden).
- The base resume supplies only fixed details: name, contact details and links, education, certifications, and each job's employer, title, dates, and location. It is never a test of whether an accomplishment is true. The one-pass writer gets both through `runtime/candidate_record.py`.
- Agents must NEVER invent, extrapolate, or backfill candidate facts, vendor names, or metrics into `fact_inventory/*.json` to pass a coverage gate (`INV-FACT-GRAPH-NO-AGENT-SYNTHESIS`); surface source-data gaps to the operator instead.
- Runtime selection narrows verified evidence and strictly enforces per-item `section_eligibility`; it can never add evidence or bypass eligibility locks.
- Zero post-LLM regex prose mutators (`INV-NO-POST-LLM-PROSE-MUTATORS`): fix prose quality upstream via clean facts, concise prompts, or a single bounded judge-guided fresh rewrite loop.
- Whole-run caches stay separate from per-section C0 semantic payloads.
- Shared lanes such as `executive_summary`, `headline`, and `competencies` may only claim from their section-specific verified evidence plan.
- Global structural changes must generalize across the multi-JD benchmark (`INV-MULTI-JD-NO-WHIPLASH`), never overfit to one company.
- Claude drafts, the OpenAI CLI judges (`INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING`): every section draft and voice repair goes through the `claude_cli` transport (`runtime/providers/ide_cli_generation.py` -> `infrastructure/sdks_mcps/host_cli_drafting_transport.py`) with an approved Claude model (Opus 5.6 for `executive_summary` and `competencies`, Sonnet 5.6 for every other section). Judges, the bullet-pool selector, and the voice auditor run only on the keyless OpenAI CLI (`runtime/judges/x1d_ide_cli.py` -> `infrastructure/sdks_mcps/openai_cli_transport.py`) with the per-role models and efforts of `openai_cli_judge_pairing` in `config/provider_profiles.yaml`; Slot 1 and Slot 2 are two separate calls. No provider key is read and no commercial API is called (`FAIL_CLOSED_NO_COMMERCIAL_LLM`); `python -m apps_rg doctor` checks both CLIs.

## Working rules

- Build and verify section seams before broad integration.
- Keep whole-run `R1A`/`R1B` state separate from per-section payloads.
- Show exact section output, prompt/profile, provider or model status, artifact path, judge result, X2 gate result, and X3 disposition when making implementation claims.

## References

- Root [`AGENTS.md`](../../../AGENTS.md)
- [`LEAN_CORE.md`](LEAN_CORE.md): what `apps_rg` owns and what it binds to
- [`AGENTIC_SPINE.md`](AGENTIC_SPINE.md): prompt assembly slots and their authority
