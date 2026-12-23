"""The shared base resume reader returns the approved jobs and bullets, and never a held figure."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from infrastructure.config import base_resume_reader as reader

REPO_ROOT = Path(__file__).resolve().parents[3]
RESUME_DIR = Path("resume_graph_engine/src/apps_rg/resume/base")


def _raw_resume() -> dict:
    return json.loads(reader.active_base_resume_path().read_text(encoding="utf-8"))


def _write_resume(root: Path, jobs: list[dict]) -> Path:
    folder = root / RESUME_DIR
    folder.mkdir(parents=True, exist_ok=True)
    pointer = {"active_base_resume": {"file_path": "apps_rg/resume/base/resume.json"}}
    (folder / "active_base_resume_pointer.json").write_text(json.dumps(pointer), encoding="utf-8")
    path = folder / "resume.json"
    path.write_text(json.dumps({"base_resume_id": "r1", "facts": {"employment": jobs}}), encoding="utf-8")
    return path


def _job(**changes: object) -> dict:
    job = {
        "fact_id": "exp_1", "employer": "Example Co", "title": "Director", "start_date": "2020-01",
        "end_date": "present", "is_current": True,
        "bullets": [{"bullet_id": "b1", "text": "Label One: Built a thing.", "has_metric": False}],
    }
    return {**job, **changes}


def test_reader_returns_every_job_and_bullet_that_is_not_held() -> None:
    resume = reader.load_base_resume()
    raw_jobs = _raw_resume()["facts"]["employment"]
    assert [(j.employer, j.title, j.start_date, j.end_date, j.is_current) for j in resume.jobs] == [
        (r["employer"], r["title"], r["start_date"], r["end_date"], r["is_current"]) for r in raw_jobs
    ]
    raw_ids = {b["bullet_id"] for r in raw_jobs for b in r["bullets"]}
    loaded = {b.bullet_id: b for j in resume.jobs for b in j.bullets}
    assert set(loaded) == raw_ids - resume.held_bullet_ids
    for row in raw_jobs:
        for bullet in row["bullets"]:
            if bullet["bullet_id"] in loaded:
                got = loaded[bullet["bullet_id"]]
                assert bullet["text"].endswith(got.statement) and got.metric == bullet.get("metric_raw")


def test_statement_drops_only_the_leading_label() -> None:
    bullet = reader.BaseResumeBullet("b", "Production Adoption: Cut time: six months to three weeks.")
    assert bullet.statement == "Cut time: six months to three weeks."
    plain = "Optimized capital reserves under Solvency II and AG43."
    assert reader.BaseResumeBullet("b", plain).statement == plain


@pytest.mark.parametrize("bullet_id", ["bul_ibm_002", "bul_ibm_005"])
def test_held_ibm_bullets_never_load(bullet_id: str) -> None:
    resume = reader.load_base_resume()
    assert bullet_id in resume.held_bullet_ids
    with pytest.raises(reader.HeldFigureError):
        resume.find_bullet(bullet_id)


def test_no_loaded_ibm_bullet_states_a_held_figure() -> None:
    ibm = next(j for j in reader.load_base_resume().jobs if j.employer == "IBM")
    assert ibm.bullets
    for bullet in ibm.bullets:
        assert not re.search(r"\$\s*15\s*(?:M|million)|\b30\s*%", f"{bullet.text} {bullet.metric}", re.IGNORECASE)


@pytest.mark.parametrize("text", ["won $15M", "won $15 million", "cut 30% of cost", "cut 30 percent of cost"])
def test_held_figure_under_a_new_bullet_id_is_still_dropped(tmp_path: Path, text: str) -> None:
    _write_resume(tmp_path, [_job(), _job(
        fact_id="exp_2", employer="IBM", is_current=False, end_date="2022-10",
        bullets=[{"bullet_id": "brand_new", "text": text}],
    )])
    resume = reader.load_base_resume(tmp_path)
    assert resume.held_bullet_ids == {"brand_new"}
    with pytest.raises(reader.HeldFigureError):
        resume.find_bullet("brand_new")


def test_held_figures_belong_to_their_employer() -> None:
    assert reader.held_figures_in("a $15M program", employer="Ernst & Young / Early Career Roles") == ()
    assert reader.held_figures_in("a $15M program") == ("$15M",)
    assert reader.held_figures_in("a $30M portfolio, 130% and 30.5%", employer="IBM") == ()


@pytest.mark.parametrize("text", [
    "$15M", "$15MM", "$15 mm", "15M", "$15.0M", "$15,000,000", "15 million in revenue", "fifteen million dollars",
    "a fifteen-million-dollar deal", "$10M\u2013$15M", "$10-15m", "USD 15m",
    "$15 to $20 million", "$15 to 20 million", "15 to 20 million dollars", "fifteen to twenty million dollars",
    "between $15 and $20 million", "between 15 and 20 million dollars", "$15 to nearly $20 million", "$15+ million",
    "$15-plus million", "a fifteen-to-twenty-million-dollar deal", "15 to 20 million in revenue",
])
def test_every_way_of_writing_held_dollars_is_found(text: str) -> None:
    assert reader.held_figures_in(f"won {text}", employer="IBM") == ("$15M",)


@pytest.mark.parametrize("text", [
    "30%", "30 percent", "thirty percent", "Thirty-percent", "30 per cent", "30-percent", "30.0%", "25\u201330%", "30\u00a0%",
    "30\u201340%", "30 to 40 percent", "30% to 40%", "thirty to forty-five percent",
    "between 30 and 40 percent", "30 or 40 percent", "thirty and forty percent", "30 to nearly 40 percent", "30+%",
    "30-plus percent", "30 - 40%", "25 to 30%",
])
def test_every_way_of_writing_a_held_percentage_is_found(text: str) -> None:
    assert reader.held_figures_in(f"cut cost by {text}", employer="IBM") == ("30%",)


@pytest.mark.parametrize("text", [
    "$115M", "$150M", "$1.15M", "$15K", "15M customers", "15 million active users", "in 15m", "fifteen people",
    "thirty-five percent", "one hundred thirty percent", "3.30%", "thirty days", "thirty million",
    "30 to 40 people", "I led a team of 30 and 40% of them were new", "from 30 days to 40 percent", "30 teams, 40%",
    "As of June 30 \u2014 12% above plan", "By September 30 - 8% lower", "We cut the backlog of 30 to 5%",
    "As of June 30 \u2014 42% above plan", "By September 30 - 42% lower", "By Sept. 30 and 40% of plan", "on 9/30 - 42% done",
    "from a team of 15 to $20 million", "a team of 15 and 20 million in savings", "15 to 20 million users",
    "$15 to $20 billion", "$15 to $20 a seat", "March 15 to 20 million",
])
def test_other_figures_are_left_alone(text: str) -> None:
    assert reader.held_figures_in(text) == ()


def test_reader_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(reader.BaseResumeError):
        reader.load_base_resume(tmp_path)
    path = _write_resume(tmp_path, [_job()])
    assert reader.load_base_resume(tmp_path).current_job.title == "Director"
    with pytest.raises(reader.BaseResumeError):
        reader.load_base_resume(tmp_path).find_bullet("missing")
    _write_resume(tmp_path, [_job(is_current=False)])
    with pytest.raises(reader.BaseResumeError, match="exactly one current job"):
        reader.load_base_resume(tmp_path)
    _write_resume(tmp_path, [_job(title="")])
    with pytest.raises(reader.BaseResumeError, match="title"):
        reader.load_base_resume(tmp_path)
    path.unlink()
    with pytest.raises(reader.BaseResumeError):
        reader.load_base_resume(tmp_path)


def test_pointer_may_not_leave_the_resume_engine(tmp_path: Path) -> None:
    _write_resume(tmp_path, [_job()])
    (tmp_path / "outside.json").write_text("{}", encoding="utf-8")
    pointer = tmp_path / RESUME_DIR / "active_base_resume_pointer.json"
    pointer.write_text(json.dumps({"active_base_resume": {"file_path": "../../outside.json"}}), encoding="utf-8")
    with pytest.raises(reader.BaseResumeError):
        reader.load_base_resume(tmp_path)
