---
trigger: glob
globs: "resume_graph_engine/**"
paths:
  - "resume_graph_engine/**"
---

# Resume Graph Engine (`apps_rg`) Governance

Applies to all work inside `resume_graph_engine/`.

## Core Runtime Invariants

- **Verified Candidate Fact Provenance (`INV-FACT-GRAPH-NO-AGENT-SYNTHESIS`)**: Accomplishments and figures come only from career records (`resume_graph_engine/src/apps_rg/fact_inventory/`) that cite a source document or an explicit operator confirmation; graph presence alone is never proof. The base resume supplies only fixed details: name, contact details and links, education, certifications, and each job's employer, title, dates, and location. One exception (operator ruling, 12/25/2026): the Ernst & Young / early career job is printed with the base resume's own narrative and bullets. Never flag, hold, or remove an accomplishment because the base resume lacks it or words it differently (an existing base resume bullet stays valid as a cited source, and operator holds stay in force). Never invent, extrapolate, or backfill candidate facts, metrics, or vendor names to clear a gate.
- **Zero Post-LLM Prose Mutators (`INV-NO-POST-LLM-PROSE-MUTATORS`)**: Fix prose defects upstream via verified facts, clean prompt contracts, or a bounded judge-guided rewrite loop rather than stacking post-hoc regex mutators.
- **Prompt-to-Validator Vocabulary Symmetry (`INV-PROMPT-VALIDATOR-VOCAB-SYMMETRY`)**: Prompt producers (`headline_pa.py`, `competencies_pa.py`, `ExecutiveVoiceRepairAgent.py`) and deterministic `X2` validators (`headline_x2.py`, `bullet_quality_floor_x2.py`, `narrative_quality_x2.py`) must import shared abstraction nouns, seniority prefixes, credential blocklists, and action-verb/authority lexicons from `resume_graph_engine/src/apps_rg/runtime/contracts/prompt_validator_vocab_ssot.py`, enforced by `tools/lint_prompt_validator_vocab_symmetry.py`.
- **Multi-JD Generalization (`INV-MULTI-JD-NO-WHIPLASH`)**: Never hardcode target company names, employer slot locks, or single-JD conditional branches into runtime code or global rules (`tools/lint_no_jd_overfitting.py`).
- **Acronym Clarity (`INV-RESUME-NO-UNDEFINED-ACRONYMS`)**: Specialized industry acronyms (such as `MGA`/`MGAs` for Managing General Agents) must be defined on first use in executive-facing resume outputs (`resume_graph_engine/src/apps_rg/runtime/aggregation/cross_section_x2.py`).
- **Graph Allocation & SQLite Integrity**: Preserve C0.3 unique IDs (`resume_graph_engine/src/apps_rg/runtime/c0/resume_graph_allocation.py`) and read-only SQLite skills graph projections (`resume_graph_engine/src/apps_rg/fact_inventory/skills_graph/`). Keep whole-run `R1A`/`R1B` caches separate from per-section C0 payloads.
- **Claude Drafts, the OpenAI CLI Judges (`INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING`)**: Every section, including the voice-repair drafter, is drafted by an approved Claude model (Opus 5.6 for `executive_summary` and `competencies`, Sonnet 5.6 for every other section) through the keyless headless Claude CLI (`claude_cli` transport, `infrastructure/sdks_mcps/host_cli_drafting_transport.py`). Judges, selectors, and voice auditors run only on the keyless OpenAI CLI with the per-role models and efforts of `openai_cli_judge_pairing` (Slot 1 effort by tier: enhanced for the executive summary and coherence review, standard elsewhere; Slot 2 a second, separate call; selectors and backups at low effort), never a Claude judge (`forbid_vendor_families`). Generators and judges stay on orthogonal families via `config/provider_profiles.yaml`.
- **Unbounded Root-Cause Fixes**: Trace and fix defects across all coupled producers, contracts, validators, and tests under `resume_graph_engine/` without file-count or line-count caps (`INV-REFACTOR-EXTENT-UNBOUNDED`).
