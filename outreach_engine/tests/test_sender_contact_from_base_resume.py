"""The sender's name and contact details come from the base resume header, not from the profile file."""

from __future__ import annotations

import json

import pytest

from apps_lic.domain.models import CandidateProfileLoader
from infrastructure.config.base_resume_contact import load_base_resume_contact
from infrastructure.config.base_resume_reader import BaseResumeError, active_base_resume_path
from infrastructure.config.career_record_reader import CareerRecordError

RECORDS = ["reb_unify_production_adoption_lifecycle"]


def test_the_default_profile_shows_the_base_resume_header() -> None:
    header = json.loads(active_base_resume_path().read_text(encoding="utf-8"))["header"]
    profile = CandidateProfileLoader.load_default()
    assert (profile.full_name, profile.phone, profile.email) == (header["name"], header["phone"], header["email"])
    assert (profile.linkedin_url, profile.github_url) == (header["linkedin"], header["github"])
    assert profile.location == header["location"]


@pytest.mark.parametrize("key", ["email", "phone", "linkedin_url", "github_url", "location"])
def test_the_profile_file_may_not_state_the_senders_contact_details(key: str) -> None:
    with pytest.raises(CareerRecordError, match=key):
        CandidateProfileLoader.load_from_dict({"career_record_ids": RECORDS, key: "other"})


def test_another_person_does_not_inherit_the_senders_contact_details() -> None:
    profile = CandidateProfileLoader.load_from_dict(
        {"full_name": "Elena Rostova", "phone": "+1-555-0199", "career_record_ids": RECORDS}
    )
    assert (profile.phone, profile.email) == ("+1-555-0199", "")


def test_a_header_with_a_missing_detail_is_refused(tmp_path, monkeypatch) -> None:
    path = tmp_path / "resume.json"
    path.write_text(json.dumps({"header": {"name": "A"}}), encoding="utf-8")
    monkeypatch.setattr("infrastructure.config.base_resume_contact.active_base_resume_path", lambda root=None: path)
    with pytest.raises(BaseResumeError, match="phone"):
        load_base_resume_contact()
