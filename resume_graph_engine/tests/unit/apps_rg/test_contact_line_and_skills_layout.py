"""The page header: one contact line in a fixed order, clean addresses that open, and bold Skills headings."""

from __future__ import annotations

from xml.etree import ElementTree

import pytest

from apps_rg.runtime.assembly.full_resume_text import contact_display, contact_line
from apps_rg.runtime.final_resume_docx import ALLOWED_COMPETENCIES_HEADINGS, _document_rels_xml, _document_xml

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
CONTACT = {
    "location": "Testville, FL",
    "github": "https://github.com/person/",
    "linkedin": "https://www.linkedin.com/in/person/",
    "phone": "+1-555-010-1234",
    "email": "person@example.test",
}
HEADING = sorted(ALLOWED_COMPETENCIES_HEADINGS)[0]
LINE = "person@example.test | 555-010-1234 | linkedin.com/in/person | github.com/person"


def test_contact_line_keeps_its_order_drops_clutter_and_leaves_out_the_location() -> None:
    assert contact_line(CONTACT) == LINE


def test_hugging_face_prints_last_and_only_when_the_base_resume_holds_it() -> None:
    assert contact_line({**CONTACT, "huggingface": "https://huggingface.co/person"}) == f"{LINE} | huggingface.co/person"
    assert contact_line({**CONTACT, "huggingface": ""}) == LINE


@pytest.mark.parametrize("phone", ["+44 20 7946 0958", "+1 555 01"])
def test_only_a_full_us_number_loses_its_country_code(phone: str) -> None:
    assert contact_display("phone", phone) == phone


def _document() -> str:
    line = contact_line({**CONTACT, "huggingface": "huggingface.co/person"})
    return f"PERSON NAME\n{line}\nAI Architect | Claims Triage | Human Review\n\n{HEADING}\nCloud Data: Lakehouse | Streaming\n"


def test_every_address_on_the_contact_line_opens_and_the_phone_does_not() -> None:
    text = _document()
    rels = {r.get("Id"): r.get("Target") for r in ElementTree.fromstring(_document_rels_xml(text)) if r.get("TargetMode") == "External"}
    links = ElementTree.fromstring(_document_xml(text)).iter(f"{W}hyperlink")
    opened = {"".join(t.text or "" for t in link.iter(f"{W}t")): rels[link.get(f"{R}id")] for link in links}
    assert opened == {
        "person@example.test": "mailto:person@example.test",
        "linkedin.com/in/person": "https://linkedin.com/in/person",
        "github.com/person": "https://github.com/person",
        "huggingface.co/person": "https://huggingface.co/person",
    }


def test_skills_headings_are_bold_and_no_text_changes() -> None:
    text = _document()
    paragraphs = list(ElementTree.fromstring(_document_xml(text)).iter(f"{W}p"))
    printed = ["".join(t.text or "" for t in p.iter(f"{W}t")) for p in paragraphs]
    assert [p for p in printed if p] == [line for line in text.splitlines() if line]
    bold = ["".join(t.text or "" for t in r.iter(f"{W}t")) for p in paragraphs for r in p.iter(f"{W}r") if r.find(f"{W}rPr/{W}b") is not None]
    assert bold == ["Cloud Data:"]


def test_a_document_without_a_contact_line_gets_no_links() -> None:
    assert b"hyperlink" not in _document_rels_xml("PERSON NAME\nSummary only\n")
