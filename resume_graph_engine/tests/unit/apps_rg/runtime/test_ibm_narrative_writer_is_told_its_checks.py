"""The IBM and Unify narrative writers are told the comma cap and the required group its checks enforce.

A fresh draft left the guided group out; its repair added the group with its qualifiers, reached five
commas, and was refused by a cap no prompt had stated.
"""

from __future__ import annotations

from pathlib import Path

import apps_rg
from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as vocab
from apps_rg.runtime.contracts.writer_limits_ssot import ROLE_NARRATIVE_MAX_COMMAS, role_narrative_comma_rule

SECTIONS = Path(apps_rg.__file__).parent / "runtime" / "sections"


def test_every_ibm_and_unify_narrative_prompt_states_the_comma_cap() -> None:
    assert f"at most {ROLE_NARRATIVE_MAX_COMMAS} commas" in role_narrative_comma_rule()
    for name, uses in (("ibm_narrative_pa.py", 2), ("unify_narrative_pa.py", 2), ("role_narrative_v2/contract_emitter.py", 1), ("role_narrative_v2/blind_judge_and_loop.py", 3)):
        assert (SECTIONS / name).read_text(encoding="utf-8").count("{role_narrative_comma_rule()}") == uses, name


def test_a_guided_group_is_stated_as_required(monkeypatch) -> None:
    row = {
        "group": "12-member field team", "relation": "guides", "evidence": ["guiding a 12-member field team"],
        "guiding": ["guiding a 12-member field team"], "linked": [], "guide_verbs": ["guide"], "links": [], "qualifiers": [],
    }
    monkeypatch.setattr(vocab, "_role_scope_payload", lambda plan: ([row["group"]], False, [], []))
    monkeypatch.setattr(vocab, "role_scope_relation_rows", lambda plan: [row])
    assert "Naming that group is required" in vocab.role_scope_prompt_block({})
