"""Tests for database, parser, ranker, and dashboard."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from ats.database import Candidate, Database, Job
from ats.parser import ResumeParseError, parse_resume, _estimate_years, _guess_name
from ats.ranker import rank_candidates, score_candidate

SAMPLE_RESUME = """Jane Doe
jane.doe@example.com | (616) 555-0142
Grand Rapids, MI

SUMMARY
HR leader with 12 years of experience in talent acquisition and employee relations.

EXPERIENCE
HR Director, Acme Foods            2018 - Present
HR Manager, Widget Corp            2012 - 2018

EDUCATION
B.S. Human Resources Management, MSU

SKILLS
Recruiting, Onboarding, HRIS, Workday, Compliance, Excel, Leadership
"""


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "test.db")


@pytest.fixture
def resume_file(tmp_path: Path) -> Path:
    p = tmp_path / "jane.txt"
    p.write_text(SAMPLE_RESUME)
    return p


# ---------------- parser ----------------

def test_parse_extracts_contact_info(resume_file):
    c = parse_resume(resume_file)
    assert c.email == "jane.doe@example.com"
    assert c.phone == "(616) 555-0142"
    assert c.name == "Jane Doe"


def test_parse_extracts_skills(resume_file):
    c = parse_resume(resume_file)
    for skill in ("recruiting", "onboarding", "hris", "workday", "compliance"):
        assert skill in c.skills


def test_parse_explicit_years_wins(resume_file):
    c = parse_resume(resume_file)
    assert c.years_exp == 12.0


def test_parse_education(resume_file):
    assert parse_resume(resume_file).education == "bachelors"


def test_parse_rejects_unsupported_extension(tmp_path):
    bad = tmp_path / "resume.exe"
    bad.write_text("malware lol")
    with pytest.raises(ResumeParseError, match="Unsupported"):
        parse_resume(bad)


def test_parse_rejects_missing_file(tmp_path):
    with pytest.raises(ResumeParseError, match="not found"):
        parse_resume(tmp_path / "ghost.txt")


def test_parse_rejects_no_email(tmp_path):
    p = tmp_path / "anon.txt"
    p.write_text("John Smith\nNo contact info here\nPython, SQL")
    with pytest.raises(ResumeParseError, match="No email"):
        parse_resume(p)


def test_parse_rejects_oversized_file(tmp_path):
    p = tmp_path / "huge.txt"
    p.write_bytes(b"x" * (11 * 1024 * 1024))
    with pytest.raises(ResumeParseError, match="exceeds"):
        parse_resume(p)


def test_date_range_merging_no_double_count():
    text = "a@b.co\n2010 - 2015\n2014 - 2018"  # overlapping → 8 yrs, not 9
    assert _estimate_years(text) == 8.0


def test_years_capped_at_50():
    assert _estimate_years("x@y.co 1970 - present") <= 50.0


def test_present_uses_current_year():
    from datetime import datetime
    expected = float(datetime.now().year - 2020)
    assert _estimate_years("x@y.co\n2020 - present") == expected


def test_guess_name_falls_back_to_email():
    assert _guess_name("jane.doe@example.com", "jane.doe@example.com") == "Jane Doe"


def test_parse_docx(tmp_path):
    """Build a minimal valid docx in-memory."""
    doc_xml = (
        '<?xml version="1.0"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Bob Jones</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>bob@example.com</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Python, SQL, 5 years of experience</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    p = tmp_path / "bob.docx"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)
    c = parse_resume(p)
    assert c.email == "bob@example.com"
    assert "python" in c.skills
    assert c.years_exp == 5.0


def test_parse_corrupt_docx(tmp_path):
    p = tmp_path / "broken.docx"
    p.write_bytes(b"this is not a zip file")
    with pytest.raises(ResumeParseError):
        parse_resume(p)


# ---------------- database ----------------

def test_add_and_get_candidate(db):
    cid = db.add_candidate(Candidate(name="A", email="a@x.co", skills=["Python", "SQL"]))
    c = db.get_candidate(cid)
    assert c.email == "a@x.co"
    assert c.skills == ["python", "sql"]  # normalized + sorted


def test_duplicate_email_upserts(db):
    id1 = db.add_candidate(Candidate(name="Old Name", email="dup@x.co"))
    id2 = db.add_candidate(Candidate(name="New Name", email="DUP@x.co", years_exp=3))
    assert id1 == id2
    c = db.get_candidate(id1)
    assert c.name == "New Name"
    assert c.years_exp == 3


def test_sql_injection_attempt_is_inert(db):
    evil = "x'); DROP TABLE candidates; --"
    cid = db.add_candidate(Candidate(name=evil, email="evil@x.co"))
    assert db.get_candidate(cid).name == evil
    assert db.list_candidates()  # table still exists


def test_invalid_status_rejected(db):
    cid = db.add_candidate(Candidate(name="A", email="s@x.co"))
    jid = db.add_job(Job(title="Role"))
    app_id = db.apply(cid, jid)
    with pytest.raises(ValueError):
        db.set_status(app_id, "ghosted")


def test_applications_join_query(db):
    jid = db.add_job(Job(title="HR Director", required_skills=["recruiting"]))
    for i in range(3):
        cid = db.add_candidate(Candidate(name=f"C{i}", email=f"c{i}@x.co"))
        db.apply(cid, jid, score=float(i * 10))
    apps = db.applications_for_job(jid)
    assert len(apps) == 3
    assert apps[0]["score"] == 20.0  # sorted desc


def test_list_candidates_limit_clamped(db):
    assert db.list_candidates(limit=99999) == []  # no crash, clamped internally


# ---------------- ranker ----------------

def _job():
    return Job(title="HR Director", required_skills=["recruiting", "compliance", "hris"],
               nice_to_have=["workday"], min_years_exp=10, education_level="bachelors")


def test_perfect_candidate_scores_100():
    c = Candidate(name="A", email="a@x.co",
                  skills=["recruiting", "compliance", "hris", "workday"],
                  years_exp=12, education="masters")
    assert score_candidate(c, _job()).score == 100.0


def test_partial_skills_partial_score():
    c = Candidate(name="B", email="b@x.co", skills=["recruiting"], years_exp=12,
                  education="bachelors")
    r = score_candidate(c, _job())
    assert r.breakdown["required_skills"] == pytest.approx(50 / 3, abs=0.01)
    assert "compliance" in r.missing_required


def test_under_experience_ramps_linearly():
    c = Candidate(name="C", email="c@x.co", skills=[], years_exp=5)
    r = score_candidate(c, _job())
    assert r.breakdown["experience"] == 12.5  # 5/10 * 25


def test_no_requirements_means_full_marks():
    c = Candidate(name="D", email="d@x.co")
    r = score_candidate(c, Job(title="Anything Goes"))
    assert r.score == 100.0


def test_ranking_order_and_tiebreak():
    job = _job()
    a = Candidate(name="Alpha", email="a@x.co", skills=["recruiting"], years_exp=10)
    b = Candidate(name="Beta", email="b@x.co",
                  skills=["recruiting", "compliance", "hris"], years_exp=10)
    same1 = Candidate(name="Zed", email="z@x.co", skills=[], years_exp=0)
    same2 = Candidate(name="Ann", email="n@x.co", skills=[], years_exp=0)
    ranked = rank_candidates([same1, a, b, same2], job)
    assert ranked[0].candidate.name == "Beta"
    assert ranked[1].candidate.name == "Alpha"
    # deterministic tiebreak by name
    assert [r.candidate.name for r in ranked[2:]] == ["Ann", "Zed"]


# ---------------- dashboard ----------------

import re as _re


def _get_csrf(client, route: str) -> str:
    html = client.get(route).data.decode()
    return _re.search(r'name="_csrf" value="([0-9a-f]+)"', html).group(1)


def test_dashboard_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("ATS_DB", str(tmp_path / "dash.db"))
    import importlib
    from ats import dashboard
    importlib.reload(dashboard)
    client = dashboard.app.test_client()

    assert client.get("/").status_code == 200
    assert client.get("/jobs").status_code == 200
    assert client.get("/jobs/999/rank").status_code == 404

    # POST without CSRF token is rejected outright
    resp = client.post("/jobs", data={"title": "No Token"})
    assert resp.status_code == 400

    # XSS attempt in job title must come back escaped
    token = _get_csrf(client, "/jobs")
    resp = client.post("/jobs", data={"_csrf": token,
                                      "title": "<script>alert(1)</script>",
                                      "required": "python"}, follow_redirects=True)
    assert b"<script>alert(1)</script>" not in resp.data
    assert b"&lt;script&gt;" in resp.data

    # Upload a resume through the endpoint
    token = _get_csrf(client, "/upload")
    resume = io.BytesIO(SAMPLE_RESUME.encode())
    resp = client.post("/upload", data={"_csrf": token, "resume": (resume, "jane.txt")},
                       content_type="multipart/form-data", follow_redirects=True)
    assert resp.status_code == 200
    assert b"jane.doe@example.com" in resp.data

    # Bad extension rejected
    token = _get_csrf(client, "/upload")
    bad = io.BytesIO(b"nope")
    resp = client.post("/upload", data={"_csrf": token, "resume": (bad, "evil.exe")},
                       content_type="multipart/form-data", follow_redirects=True)
    assert b"Unsupported type" in resp.data
