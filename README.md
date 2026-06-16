# ATS — Applicant Tracking System

A lightweight, dependency-light applicant tracking system: SQLite storage, heuristic resume parsing (.txt / .pdf / .docx), transparent weighted candidate ranking, a Flask dashboard, and a CLI for bulk operations.

## Why this design

The ranking engine is deliberately rule-based, not ML. Every score has a four-line breakdown a recruiter (or a lawyer) can read. In hiring, explainability is not a nice-to-have — disparate-impact claims are real, and "the model said so" is not a defense. Use the scores to sort your reading order, never to auto-reject.

## Requirements

- Python 3.10+
- Flask (dashboard), pypdf (PDF parsing), pytest (tests)

```bash
pip install flask pypdf pytest
```

Everything else is stdlib. DOCX parsing uses `zipfile` + `xml.etree` directly.

## Quick start

```bash
# 1. Ingest a folder of resumes
python -m ats.cli ingest ./sample_resumes

# 2. Create a job
python -m ats.cli add-job "HR Director" \
    --required "recruiting,compliance,employee relations" \
    --nice "workday,hris" --min-years 10 --education bachelors

# 3. Rank candidates in the terminal
python -m ats.cli rank 1

# 4. Or use the web dashboard
python -m ats.dashboard   # http://127.0.0.1:5000
```

## Architecture

```
ats/
├── database.py   # SQLite layer: schema, parameterized CRUD, dataclasses
├── parser.py     # Resume text extraction + entity extraction (regex heuristics)
├── ranker.py     # Weighted scoring: skills 65 / experience 25 / education 10
├── dashboard.py  # Flask UI: candidate list, job creation, ranked views, upload
└── cli.py        # Bulk ingest, job creation, terminal ranking
tests/
└── test_ats.py   # 25 tests: parsing, dedupe, injection, XSS, scoring, routes
```

### Data model

- **candidates** — unique by email (upsert on re-ingest), skills stored as a JSON array, normalized lowercase
- **jobs** — required skills, nice-to-haves, minimum years, education floor
- **applications** — candidate × job with pipeline status (`applied → screening → interview → offer → hired/rejected`), enforced by a CHECK constraint; cascade-deletes with parents; indexed on job, candidate, and status

### Scoring (0–100)

| Component | Weight | Logic |
|---|---|---|
| Required skills | 50 | fraction of required skills present |
| Nice-to-have | 15 | fraction of nice-to-haves present |
| Experience | 25 | 1.0 at/above minimum, linear ramp below |
| Education | 10 | rank ratio vs. required level, capped at 1.0 |

Ties break on years of experience, then name, so output is deterministic.

### Parser heuristics

- **Email/phone**: regex with bounded lengths (no catastrophic backtracking)
- **Years of experience**: explicit "N years of experience" claim wins; otherwise employment date ranges are merged (overlaps collapsed so concurrent roles don't double-count) and capped at 50
- **Skills**: word-boundary match against a configurable vocabulary (`DEFAULT_SKILLS`) — pass your own set per job family
- **Files**: 10 MB cap, extension allowlist, email required (it's the dedupe key)

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `ATS_DB` | `ats.db` | SQLite database path |
| `ATS_UPLOADS` | system temp | Upload staging dir (files deleted after parse) |
| `ATS_SECRET_KEY` | random per boot | Flask session key — set it in production |

## Running tests

```bash
python -m pytest tests/ -v
```

## Known limitations

- The parser is heuristic. Unusual resume layouts (tables, columns, graphics-heavy PDFs) will degrade extraction quality. Garbage in, sorted garbage out.
- Skill matching is exact-vocabulary. "People operations" won't match "HR" without adding synonyms to the vocabulary.
- The dashboard has **no authentication**. It binds to 127.0.0.1 by design. Do not expose it to a network without adding auth (Flask-Login + HTTPS behind a reverse proxy at minimum) — it holds PII.
- SQLite is single-writer. Fine for one recruiter or a small team; move to Postgres before you scale to concurrent heavy writes.

## Compliance notes (because someone has to say it)

- Resumes are PII. Encrypt the volume the DB lives on and define a retention/deletion policy (EEOC recordkeeping is 1 year minimum for most US employers; longer for federal contractors).
- Automated ranking used in employment decisions may trigger laws like NYC Local Law 144 (bias audit requirements) and Illinois AI Video Interview Act analogs. This tool ranks for *reading order*; keep a human in every decision.
