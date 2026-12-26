---
trigger: always_on
---

# Output Length & Reasoning Freedom Invariant

> Always-on rule. Applies to all agent responses, plans, and reasoning within this repository.

## Invariant Specification (`INV-OUTPUT-MAX-WORDS = 0`, `INV-OUTPUT-MAX-CHARS = 0`, `INV-WAVE-PLAN-MAX-WORDS = 0`)

- **No Length Ceiling**: Replies, plans, and analysis have no word, character, or wave ceiling and no target length. `0` means unlimited. In this repository this overrides every inherited reply or plan word cap, including the global 500-word reply cap and the 4,000-word plan base.
- **Reasoning First**: Think a problem through fully before answering. Never shorten an investigation, skip a check, drop a trade-off, or cut evidence to make a reply shorter.
- **Length Follows The Question**: A simple question gets a short answer. A hard one gets every step, number, and caveat the reader needs to check the conclusion.
- **Information Density**: Lead with the answer. Leave out preamble, pleasantries, and repetition. This is a rule about padding, never a reason to leave out substance.
- **Limits That Still Apply**: Question and option character limits (`INV-HITL-QUESTION-MAX-CHARS`, `INV-HITL-OPTION-MAX-CHARS`) stay, because the question box cuts longer text off. Resume section and outreach message lengths stay, because they define the finished document. Neither limits how much an agent or model may reason first.

## Direct Inquiry Grounding & Anti-Evasion Invariant (`INV-DIRECT-INQUIRY-GROUNDING`)

1. **Itemized Dimension Coverage**: Whenever a user prompt specifies concrete architectural components, criteria, or subsystems (e.g. nodes, assertions, confidence, evidence, lineage), the agent's visible response must address each named dimension directly.
2. **Prohibition of Generic Analogies on Technical Inquiries**: Do NOT use conversational analogies (e.g. courtroom reporters, hospital charts, library catalogs) when answering architectural comparisons, trade-off evaluations, or technical defenses. Reserve the Rule 6 four-part analogy structure strictly for questions asking "what is feature X" or "how do I use feature X".
3. **Anti-Deflection Standard**: Never deflect the entire substantive answer into an external artifact while outputting abstract process boilerplate (propose, verify, build, record) in chat. The chat response must contain the direct facts, specific architectural decisions, and empirical defense.
