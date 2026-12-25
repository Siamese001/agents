"""The sender's name and contact details, read from the header of the active base resume.

The base resume is the one place these are kept, so a resume and a note show the same ones.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from infrastructure.config.base_resume_reader import BaseResumeError, active_base_resume_path


@dataclass(frozen=True)
class BaseResumeContact:
    """Name and contact details as the base resume header writes them."""

    full_name: str
    phone: str
    email: str
    linkedin_url: str
    github_url: str
    location: str


def load_base_resume_contact(repo_root: Path | None = None) -> BaseResumeContact:
    """Read the header; a missing detail raises :class:`BaseResumeError` instead of sending a note without it."""
    path = active_base_resume_path(repo_root)
    try:
        header = json.loads(path.read_text(encoding="utf-8")).get("header")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError) as exc:
        raise BaseResumeError(f"Cannot read the base resume header at {path}: {exc}") from exc
    if not isinstance(header, dict):
        raise BaseResumeError(f"The base resume at {path} has no header.")
    values = {key: str(header.get(key) or "").strip() for key in ("name", "phone", "email", "linkedin", "github", "location")}
    missing = sorted(key for key, value in values.items() if not value)
    if missing:
        raise BaseResumeError(f"The base resume header at {path} has no {', '.join(missing)}.")
    return BaseResumeContact(
        full_name=values["name"],
        phone=values["phone"],
        email=values["email"],
        linkedin_url=values["linkedin"],
        github_url=values["github"],
        location=values["location"],
    )


__all__ = ["BaseResumeContact", "load_base_resume_contact"]
