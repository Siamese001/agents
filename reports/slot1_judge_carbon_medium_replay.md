# Slot-1 judge replay: Carbon High vs Carbon Medium (12/14/2026)

Read-only study. No config, pin, threshold or engine code was changed. Per-call receipts (conversation ids, token
usage, structured outputs, stored artifact paths): `reports/slot1_judge_carbon_medium_replay_receipts.json`.

## Bottom line

On 14 stored slot-1 judge prompts (8 stored PASS, 6 stored FAIL, all 11 sections), `gemini-4-carbon-medium` gave the
same pass/fail verdict as `gemini-4-carbon-high` every time (14/14), in a median of 67 s against 172 s.
**Recommendation: switch slot 1 to Carbon Medium for the standard tier, after one confirming full run.** The cost is a
slightly different strictness profile on individual checks (below), not a change in which sections pass.
The confirming full run (`full_resume_94b19fbb9bb4`, last section below) passed all 11 sections and the coherence
review, with standard-tier judge calls at a median of 44.5 s. It ended BLOCKED because one Claude draft was over its
token budget, which has nothing to do with the judge.

## Method

- **Evidence source.** The two runs named in the brief (`full_resume_5ee153ece554`, `full_resume_2bcbfd92a08c` in
  `.worktrees/caio-run-main`) had been deleted by the time this study started. I used the five most recent
  Carbon High full runs in the main checkout instead: `full_resume_{9726f2147fcf, 538bee8fe25b, 1b3bcbc334c7,
  55726ca13dd1, fe5a1d7457d1}` (12/13 to 12/14).
- **Exact prompts.** Request files store only `prompt_sha256`. I rebuilt each prompt from the stored judge packet
  with the current renderer (`V3_JUDGE_SYSTEM_PROMPT` plus `render_judge_prompt_from_packet`) and replayed only
  prompts whose sha256 matched the stored request byte for byte (49 of the stored Carbon High calls qualify).
- **Same scoring.** Replies were parsed with the engine's own `_finish_judge_text_parse` (critical-check veto,
  0.80 threshold). Applied to 53 stored raws, this re-projection reproduced the stored verdicts 53/53.
- **Calls.** 16 in all, sequential, through `infrastructure/sdks_mcps/agy_cli_transport.run_agy` with the engine's
  timeouts (420 s medium, 480 s high): 14 Carbon Medium replays plus 2 Carbon High re-runs as controls.
  None was blocked or timed out.

## Latency and verdict per call

Stored = Carbon High inside a full run (request to response timestamps). Replay = Carbon Medium, sequential.

| Section | Run | Stored s | Medium s | Thinking tokens (high → med) | High verdict | Medium verdict |
|---|---|---:|---:|---|---|---|
| headline | 9726f2 | 128 | 27 | 13,014 → 1,423 | PASS 1.00 | PASS 1.00 |
| headline | 55726c | 91 | 31 | 9,463 → 2,623 | FAIL 0.80 | FAIL 0.80 |
| executive_summary | 9726f2 | 292 | 79 | 30,368 → 7,646 | PASS 1.00 | PASS 1.00 |
| competencies | 9726f2 | 256 | 76 | 27,765 → 8,212 | PASS 0.80 | PASS 1.00 |
| competencies | 538bee | 167 | 117 | 19,799 → 12,626 | FAIL 0.60 | FAIL 0.60 |
| slalom_bullets | 9726f2 | 111 | 50 | 10,865 → 4,253 | PASS 1.00 | PASS 1.00 |
| unify_bullets | 9726f2 | 178 | 118 | 18,294 → 11,973 | FAIL 0.55 | FAIL 0.55 |
| ibm_bullets | 9726f2 | 283 | 180 | 30,702 → 18,043 | FAIL 0.70 | FAIL 0.40 |
| insurtech_bullets | 9726f2 | 129 | 41 | 13,220 → 3,586 | PASS 1.00 | PASS 1.00 |
| slalom_narrative | 538bee | 222 | 91 | 25,002 → 8,636 | FAIL 0.45 | FAIL 0.45 |
| unify_narrative | 1b3bcb | 247 | 70 | 27,504 → 5,457 | FAIL 0.65 | FAIL 0.65 |
| unify_narrative | 538bee | 223 | 64 | 21,731 → 7,139 | PASS 0.80 | PASS 1.00 |
| ibm_narrative | 538bee | 146 | 49 | 15,720 → 4,380 | PASS 1.00 | PASS 1.00 |
| insurtech_narrative | 9726f2 | 161 | 31 | 16,846 → 2,578 | PASS 1.00 | PASS 1.00 |
| **Median** | | **172** | **67** | ratio 0.29 | | |

Sum over the 14 packets: 2,634 s stored vs 1,025 s medium (ratio 0.39). Slowest medium call: 180 s (timeout 420 s).

**Controls (Carbon High re-run sequentially on the same packet):** headline 128 s stored → 101 s re-run (medium 27 s);
ibm_bullets 283 s → 219 s (medium 180 s). Stored in-run times are about 1.28x a quiet sequential call, so part of the
gap above is in-run contention. Both re-runs reproduced the stored verdict, score and every check exactly.

## Verdict agreement

- **Pass/fail:** 14/14 match (8 PASS, 6 FAIL).
- **Scores:** 11/14 identical; mean absolute delta 0.05. Deltas: ibm_bullets 0.70 → 0.40, competencies 0.80 → 1.00,
  unify_narrative 0.80 → 1.00.
- **Checks:** 59 of 62 check verdicts match. High failed 12 checks, medium 11, 10 in common.
- **Critical checks:** medium reproduced all 5 critical failures High found. It added one: `episode_fact_grounding`
  (HALLUCINATED_FACT) on ibm_bullets 9726f2, a draft both judges fail anyway. High's re-run passed that check again,
  so this is a real model difference, not High's run-to-run noise.
- **Non-critical misses:** medium passed `non_redundant_category_clarity` (competencies 9726f2) and
  `natural_narrative_flow` (unify_narrative 538bee). In both cases High's score sat exactly on the 0.80 pass line,
  so the release gate outcome is unchanged here.

## Projected saving per run

Applied to the stored runs, with two ratios: 0.39 (raw replay vs stored) and 0.50 (corrected for in-run contention
using the controls). This assumes the same number of rewrites, which the 14/14 agreement supports.

| Run | Slot-1 calls | Stored slot-1 total | Judge time saved | Longest lane slot-1 chain | Wall clock saved |
|---|---:|---:|---:|---|---:|
| 9726f2147fcf | 12 | 38.8 min | 19.5 to 23.7 min | competencies, 11.7 min | 5.9 to 7.1 min |
| 538bee8fe25b | 24 | 64.6 min | 32.4 to 39.5 min | slalom_narrative, 18.0 min | 9.0 to 11.0 min |
| 1b3bcbc334c7 | 32 | 92.4 min | 46.4 to 56.5 min | unify_narrative, 18.9 min | 9.5 to 11.5 min |
| 55726ca13dd1 | 20 | 55.6 min | 27.9 to 34.0 min | competencies, 13.8 min | 6.9 to 8.4 min |
| fe5a1d7457d1 | 14 | 32.7 min | 16.4 to 19.9 min | unify_bullets, 7.2 min | 3.6 to 4.4 min |

Lanes run in parallel, so the wall-clock gain is the saving on the longest lane's judge chain: about **4 to 12
minutes per run**, which is about half of that lane's judge time. Judge time across all lanes drops by about half or
more. Slot 2 (Hydrogen Medium, median 18 to 32 s) still finishes first, so slot 1 stays the step that sets the pace.

## Recommendation: switch, with a check

**Switch** standard-tier slot 1 from `gemini-4-carbon-high` to `gemini-4-carbon-medium`.

- **For:** same pass/fail on 14/14, every critical failure High found was reproduced, about 2.6x faster per call
  (median), about 71% fewer thinking tokens, and no call came close to the timeout.
- **Against:**
  1. It flags issues differently. It was stricter once on a critical grounding check and more lenient twice on
     non-critical style checks at the pass line. A borderline draft could therefore get a different rewrite
     instruction, or pass where High would ask for one more rewrite.
  2. Small sample: 14 packets, one replay each, and no samples that pass at 0.85 to 0.95.
  3. The final coherence review was not tested. No surviving run had a replayable coherence request.
  4. The executive summary uses the enhanced tier. One sample agreed with High, but that is thin evidence.
- **Before keeping the switch:** run one full resume with slot 1 on Carbon Medium, and compare its section
  pass/fail, rewrite counts and coherence verdict with run 9726f2147fcf. Keep High for the enhanced tier until that
  run confirms.

## Confirming full run (12/14/2026)

Run `full_resume_94b19fbb9bb4` (22:18 to 22:38 UTC, 1,154.5 s) used the same JD and briefing as `9726f2147fcf`.
Standard-tier slot 1 was set to `gemini-4-carbon-medium` locally for this run only. The executive summary and the
coherence review stayed on Carbon High. The setting was reverted afterwards and never committed. An earlier attempt
(`full_resume_793d1334198f`) did no drafting: the headless Claude CLI was still signed in to an account that had
reached its weekly limit.

| | Baseline `9726f2147fcf` (High) | Confirming `94b19fbb9bb4` (Medium) |
|---|---|---|
| Sections X3_ALLOW | 6 of 11 (2 blocked, 2 not attempted) | 11 of 11 |
| Slot-1 verdicts | 1 FAIL (unify_bullets 0.55) | 10/10 PASS (competencies 0.80, slalom_bullets 0.85, rest 1.0) |
| Slot 1 and slot 2 disagree | 1 section | 0 sections |
| Standard-tier slot-1 calls | 11, median 178 s, total 2,034 s | 10, median 44.5 s, max 113 s, total 590 s |
| Rewrites (extra judge calls) | unify_bullets 1, competencies 2 | none in standard tier; executive_summary judged twice |
| Coherence review | not run | PASS (Carbon High and Hydrogen Medium) |

- **Verdicts:** no standard-tier section needed a rewrite, and slot 2 agreed with slot 1 on every section. The drafts
  differ from the baseline's, so this shows the panel working end to end, not verdict agreement on the same text.
  The replay above is the agreement evidence.
- **Time:** all 10 standard-tier sections finished by 6 min 24 s. The executive summary finished at 12 min 22 s: Opus
  drafting plus two Carbon High judge calls (283 s, 216 s). It is now the slowest part of every run, so further
  wall-clock savings depend on the enhanced tier.
- **Why the run is BLOCKED (not a judge result):** the `ibm_narrative` draft (Claude Sonnet 5.5) emitted 4,368 tokens
  against its 4,096-token L2 handoff budget. That set `token_budget_pass=false`, failed the L2 handoff and spine
  checks, and turned the run into a structural block (`X3A_DENY_REROUTE`, `product_authorized=false`). The same check
  failed in the Carbon High run `55726ca13dd1` (`unify_narrative`, 4,275 tokens). Narrative drafts in recent runs used
  2,491 to 4,368 tokens, close to the ceiling. This is a drafting budget problem, separate from the judge choice.
  Root cause, fixed afterwards on this branch: the Claude CLI counts hidden thinking inside `output_tokens` and
  reports it only as `output_tokens_details.thinking_tokens`. The receipt never named it, so the visible-output
  check counted thinking as draft text. A live re-draft of the same `ibm_narrative` prompt used 4,177 output
  tokens, of which 2,825 were thinking; the corrected check counts 1,352 visible tokens and passes.

**Result:** the run confirms the standard-tier switch. The operator approved it on 12/14/2026: standard-tier
`judge_models.standard.gemini_pro` is now `gemini-4-carbon-medium` (both `provider_profiles.yaml` copies and the
model registry). The enhanced tier stays on `gemini-4-carbon-high`.

## Unverified items

- Token-based allowance effect. The agy weekly reset happened during the study (15:51), so I could not attribute
  allowance use to these 16 calls.
- Run 6ddf0476b173 (12/13 07:06) already used Carbon Medium on slot 1 for 10 sections (median 34 s, 10/10 PASS). It
  judged different drafts, so it gives no agreement evidence.
