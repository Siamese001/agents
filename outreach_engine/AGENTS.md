# Workspace Execution Policy - apps_lic_v2

## Branch and worktree isolation
- Creating, switching, or inspecting a branch or worktree is a Git-only operation.
- Keep generated environments and test artifacts outside version control.

## Standalone Subsystem Architecture
- `apps_lic_v2` is an independent, self-contained subsystem with standard library and local package dependencies only.
- All domain models, prompt compilers, validators, touch sequence schedulers, and judge evaluators are locally bounded under `src/apps_lic/`.

## Drafting & Judging (`INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING`)
- Touches 1-3 and single drafts are written by an approved Claude model (`claude-sonnet-5-6` pin) through the keyless headless Claude CLI (`src/apps_lic/runtime/providers/host_cli_drafting.py` -> `infrastructure/sdks_mcps/host_cli_drafting_transport.py`, `cli_drafting` in `config/provider_profiles.yaml`). Drafts must cite only verified facts; failed validators trigger bounded redrafts.
- The template composer runs only for `--offline-smoke` (or pytest without a configured CLI) and is labelled offline, never model-drafted. Production fails closed with `DRAFTING_CLI_UNAVAILABLE` when the CLI is missing.
- Every judge (rubric panel, X1D primary/secondary, handoff) runs on the keyless OpenAI CLI (`src/apps_lic/judges/ide_cli_judge.py` -> `infrastructure/sdks_mcps/openai_cli_transport.py`) with the `openai_cli_judge_pairing` models; the two X1D slots are separate calls and no Claude model judges. Any `external_api` lane raises `CommercialLLMEgressBlocked` (`FAIL_CLOSED_NO_COMMERCIAL_LLM`); provider keys are never read.

## Candidate facts and recipients
- Facts and figures come only from the approved career records, read by `infrastructure/config/career_record_reader.py`. The base resume, read by `base_resume_reader.py`, supplies only the sender's name and contact details (`base_resume_contact.py`) and the job behind a record (employer, title, dates), never an accomplishment. `config/candidate_profile.json` holds `career_record_ids`; never put facts, titles or contact details in it. Figures the user holds never load. Graph retrieval only picks which listed record leads.
- Mission files may choose `career_record_ids`; any fact, title held or employer they state for the sender is refused. Tests that need another sender build `CandidateProfile` directly.
- `SenderClaimsValidator` fails a draft that claims the sought role or the recipient's company as the sender's job, or states a held figure in digits or words.
- `target_title` is the role being sought. Signatures, exports and drafts show only `current_role` or the job behind a fact.
- Each recipient type (`talent_partner`, `hiring_manager`, `executive_peer`, `board_member`) has its own trusted instruction block in `host_cli_drafting.py`. `run --recipient-class`, `--recipient-name` and `--recipient-title` name the reader. An unrecognised title means `hiring_manager` everywhere (`resolve_recipient_class`).
- A model-written draft gets punctuation and spacing cleanup only. A missing closing question, wrong length or false claim goes back to the writer. The writer's first text stays in `writer_first_draft.json` and `campaign_writer_first_drafts.json`, for judge calibration only.

## Validation & Root-Cause Bug Resolution
- Do not trigger implicit test sweeps on branch switch alone; during bug fixes, refactoring, `/boost`, or `/swarm`, run any impacted test slices or the full `outreach_engine/tests/` suite (`--timeout=60`) without restriction.
