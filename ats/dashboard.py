"""Flask dashboard for the ATS.

Run with:  python -m ats.dashboard
Then open http://127.0.0.1:5000

Security notes:
  - All templates render via Jinja autoescaping (render_template_string with
    autoescape on by default in Flask) — no raw string interpolation of user data.
  - Uploads restricted by extension + size, filenames sanitized via secure_filename.
  - All DB access goes through the parameterized Database layer.
"""
from __future__ import annotations

import hmac
import os
import secrets
import tempfile
import uuid
from pathlib import Path

from flask import (Flask, abort, flash, redirect, render_template_string,
                   request, session, url_for)
from markupsafe import Markup
from werkzeug.utils import secure_filename

from .database import Database, Job
from .parser import ALLOWED_EXTENSIONS, MAX_FILE_BYTES, ResumeParseError, parse_resume
from .ranker import rank_candidates

DB_PATH = os.environ.get("ATS_DB", "ats.db")
UPLOAD_DIR = Path(os.environ.get("ATS_UPLOADS", tempfile.gettempdir())) / "ats_uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_BYTES
app.secret_key = os.environ.get("ATS_SECRET_KEY") or os.urandom(32)

db = Database(DB_PATH)


def _csrf_token() -> str:
    """Per-session CSRF token, available to templates as csrf_token()."""
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(32)
    return session["_csrf"]


app.jinja_env.globals["csrf_token"] = _csrf_token


@app.before_request
def _csrf_protect() -> None:
    if request.method == "POST":
        expected = session.get("_csrf")
        provided = request.form.get("_csrf", "")
        if not expected or not hmac.compare_digest(expected, provided):
            abort(400, description="CSRF token missing or invalid")

BASE = """
<!doctype html><html><head><meta charset="utf-8">
<title>ATS Dashboard</title>
<style>
  body{font-family:system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;color:#1f2328}
  h1{border-bottom:3px solid #c2410c;padding-bottom:.3rem}
  table{border-collapse:collapse;width:100%;margin:1rem 0}
  th,td{border:1px solid #d0d7de;padding:.5rem .7rem;text-align:left}
  th{background:#1f2328;color:#fff}
  tr:nth-child(even){background:#f6f8fa}
  .score{font-weight:700;color:#c2410c}
  .pill{background:#eee;border-radius:999px;padding:.1rem .5rem;font-size:.8rem;margin-right:.25rem;display:inline-block}
  .missing{background:#fde8e8;color:#b91c1c}
  nav a{margin-right:1rem;color:#c2410c;font-weight:600;text-decoration:none}
  .flash{background:#fff7ed;border:1px solid #c2410c;padding:.5rem .8rem;border-radius:6px;margin:.5rem 0}
  form.inline{display:inline}
  input,select,button{padding:.4rem;margin:.2rem 0}
  button{background:#c2410c;color:#fff;border:none;border-radius:6px;padding:.45rem .9rem;cursor:pointer}
</style></head><body>
<nav><a href="{{ url_for('index') }}">Candidates</a>
<a href="{{ url_for('jobs') }}">Jobs</a>
<a href="{{ url_for('upload') }}">Upload Resume</a></nav>
{% with msgs = get_flashed_messages() %}{% for m in msgs %}<div class="flash">{{ m }}</div>{% endfor %}{% endwith %}
{{ body }}
</body></html>
"""


def page(body_template: str, **ctx) -> str:
    """Render the body with autoescaping (user data gets escaped here),
    then inject the already-safe HTML into the base layout. Without Markup,
    the base template would escape the body a second time and render tags
    as visible text."""
    body = render_template_string(body_template, **ctx)
    return render_template_string(BASE, body=Markup(body), **ctx)


@app.get("/")
def index():
    candidates = db.list_candidates()
    return page("""
      <h1>Candidates ({{ candidates|length }})</h1>
      <table><tr><th>Name</th><th>Email</th><th>Years</th><th>Education</th><th>Skills</th></tr>
      {% for c in candidates %}
      <tr><td>{{ c.name }}</td><td>{{ c.email }}</td><td>{{ c.years_exp }}</td>
      <td>{{ c.education or '—' }}</td>
      <td>{% for s in c.skills %}<span class="pill">{{ s }}</span>{% endfor %}</td></tr>
      {% endfor %}</table>
    """, candidates=candidates)


@app.route("/upload", methods=["GET", "POST"])
def upload():
    if request.method == "POST":
        f = request.files.get("resume")
        if not f or not f.filename:
            flash("No file selected.")
            return redirect(url_for("upload"))
        filename = secure_filename(f.filename)
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            flash(f"Unsupported type {ext}. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}")
            return redirect(url_for("upload"))
        # UUID staging name: concurrent uploads of "resume.pdf" can't collide
        # or read/delete each other's files mid-parse.
        dest = UPLOAD_DIR / f"{uuid.uuid4().hex}{ext}"
        f.save(dest)
        try:
            candidate = parse_resume(dest)
            candidate.source_file = filename  # keep the human-readable name
            cid = db.add_candidate(candidate)
            flash(f"Parsed and saved candidate #{cid}: {candidate.name}")
        except ResumeParseError as exc:
            flash(f"Parse failed: {exc}")
        finally:
            dest.unlink(missing_ok=True)
        return redirect(url_for("index"))
    return page("""
      <h1>Upload Resume</h1>
      <form method="post" enctype="multipart/form-data">
        <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
        <input type="file" name="resume" accept=".txt,.pdf,.docx" required>
        <button type="submit">Upload &amp; Parse</button>
      </form>
    """)


@app.route("/jobs", methods=["GET", "POST"])
def jobs():
    if request.method == "POST":
        title = (request.form.get("title") or "").strip()
        if not title or len(title) > 200:
            flash("Job title is required (max 200 chars).")
            return redirect(url_for("jobs"))
        required = [s.strip() for s in (request.form.get("required") or "").split(",") if s.strip()]
        nice = [s.strip() for s in (request.form.get("nice") or "").split(",") if s.strip()]
        try:
            min_years = max(0.0, min(float(request.form.get("min_years") or 0), 50.0))
        except ValueError:
            min_years = 0.0
        edu = request.form.get("education") or None
        if edu not in (None, "", "associates", "bachelors", "masters", "phd"):
            edu = None
        job_id = db.add_job(Job(title=title, required_skills=required, nice_to_have=nice,
                                min_years_exp=min_years, education_level=edu or None))
        flash(f"Created job #{job_id}: {title}")
        return redirect(url_for("jobs"))
    return page("""
      <h1>Jobs</h1>
      <form method="post">
        <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
        <input name="title" placeholder="Title" required maxlength="200">
        <input name="required" placeholder="Required skills (comma-sep)">
        <input name="nice" placeholder="Nice-to-have (comma-sep)">
        <input name="min_years" type="number" step="0.5" min="0" max="50" placeholder="Min years">
        <select name="education"><option value="">Any education</option>
          <option>associates</option><option>bachelors</option>
          <option>masters</option><option>phd</option></select>
        <button type="submit">Create</button>
      </form>
      <table><tr><th>ID</th><th>Title</th><th>Required</th><th>Min Yrs</th><th></th></tr>
      {% for j in all_jobs %}
      <tr><td>{{ j.id }}</td><td>{{ j.title }}</td>
      <td>{% for s in j.required_skills %}<span class="pill">{{ s }}</span>{% endfor %}</td>
      <td>{{ j.min_years_exp }}</td>
      <td><a href="{{ url_for('rank', job_id=j.id) }}">Rank candidates →</a></td></tr>
      {% endfor %}</table>
    """, all_jobs=db.list_jobs())


@app.get("/jobs/<int:job_id>/rank")
def rank(job_id: int):
    job = db.get_job(job_id)
    if not job:
        abort(404)
    results = rank_candidates(db.list_candidates(limit=500), job)
    return page("""
      <h1>Ranking: {{ job.title }}</h1>
      <table><tr><th>#</th><th>Candidate</th><th>Score</th><th>Breakdown</th>
      <th>Missing required</th></tr>
      {% for r in results %}
      <tr><td>{{ loop.index }}</td>
      <td>{{ r.candidate.name }}<br><small>{{ r.candidate.email }}</small></td>
      <td class="score">{{ r.score }}</td>
      <td>{% for k, v in r.breakdown.items() %}{{ k }}: {{ v }}<br>{% endfor %}</td>
      <td>{% for s in r.missing_required %}<span class="pill missing">{{ s }}</span>{% endfor %}</td></tr>
      {% endfor %}</table>
    """, job=job, results=results)


if __name__ == "__main__":
    # Dev server only. Production deployment belongs behind gunicorn + a reverse proxy.
    app.run(host="127.0.0.1", port=5000, debug=False)
