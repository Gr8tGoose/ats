"""SQLite persistence layer for the ATS.

Every query is parameterized. No string-formatted SQL, ever.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL UNIQUE,
    phone       TEXT,
    skills      TEXT NOT NULL DEFAULT '[]',   -- JSON array
    years_exp   REAL NOT NULL DEFAULT 0,
    education   TEXT,
    raw_text    TEXT,
    source_file TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT NOT NULL,
    required_skills TEXT NOT NULL DEFAULT '[]',  -- JSON array
    nice_to_have    TEXT NOT NULL DEFAULT '[]',  -- JSON array
    min_years_exp   REAL NOT NULL DEFAULT 0,
    education_level TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS applications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_id INTEGER NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    job_id       INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    status       TEXT NOT NULL DEFAULT 'applied'
                 CHECK (status IN ('applied','screening','interview','offer','hired','rejected')),
    score        REAL,
    applied_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (candidate_id, job_id)
);

CREATE INDEX IF NOT EXISTS idx_applications_job    ON applications(job_id);
CREATE INDEX IF NOT EXISTS idx_applications_cand   ON applications(candidate_id);
CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status);
"""


@dataclass
class Candidate:
    name: str
    email: str
    phone: Optional[str] = None
    skills: list[str] = field(default_factory=list)
    years_exp: float = 0.0
    education: Optional[str] = None
    raw_text: str = ""
    source_file: Optional[str] = None
    id: Optional[int] = None


@dataclass
class Job:
    title: str
    required_skills: list[str] = field(default_factory=list)
    nice_to_have: list[str] = field(default_factory=list)
    min_years_exp: float = 0.0
    education_level: Optional[str] = None
    id: Optional[int] = None


class Database:
    """Thin wrapper around sqlite3 with the ATS schema."""

    def __init__(self, path: str | Path = "ats.db") -> None:
        self.path = str(path)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------- candidates ----------

    def add_candidate(self, c: Candidate) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO candidates
                   (name, email, phone, skills, years_exp, education, raw_text, source_file)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(email) DO UPDATE SET
                     name=excluded.name, phone=excluded.phone, skills=excluded.skills,
                     years_exp=excluded.years_exp, education=excluded.education,
                     raw_text=excluded.raw_text, source_file=excluded.source_file
                """,
                (c.name, c.email.lower().strip(), c.phone,
                 json.dumps(sorted(set(s.lower() for s in c.skills))),
                 c.years_exp, c.education, c.raw_text, c.source_file),
            )
            if cur.lastrowid:
                return cur.lastrowid
            row = conn.execute(
                "SELECT id FROM candidates WHERE email = ?", (c.email.lower().strip(),)
            ).fetchone()
            return row["id"]

    def get_candidate(self, candidate_id: int) -> Optional[Candidate]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM candidates WHERE id = ?", (candidate_id,)
            ).fetchone()
        return self._row_to_candidate(row) if row else None

    def list_candidates(self, limit: int = 200, offset: int = 0) -> list[Candidate]:
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM candidates ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [self._row_to_candidate(r) for r in rows]

    @staticmethod
    def _row_to_candidate(row: sqlite3.Row) -> Candidate:
        return Candidate(
            id=row["id"], name=row["name"], email=row["email"], phone=row["phone"],
            skills=json.loads(row["skills"]), years_exp=row["years_exp"],
            education=row["education"], raw_text=row["raw_text"] or "",
            source_file=row["source_file"],
        )

    # ---------- jobs ----------

    def add_job(self, j: Job) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO jobs
                   (title, required_skills, nice_to_have, min_years_exp, education_level)
                   VALUES (?, ?, ?, ?, ?)""",
                (j.title,
                 json.dumps([s.lower() for s in j.required_skills]),
                 json.dumps([s.lower() for s in j.nice_to_have]),
                 j.min_years_exp, j.education_level),
            )
            return cur.lastrowid

    def get_job(self, job_id: int) -> Optional[Job]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def list_jobs(self) -> list[Job]:
        """Single query — every row maps to a Job in memory. No per-row lookups."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY created_at DESC").fetchall()
        return [self._row_to_job(r) for r in rows]

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> Job:
        return Job(
            id=row["id"], title=row["title"],
            required_skills=json.loads(row["required_skills"]),
            nice_to_have=json.loads(row["nice_to_have"]),
            min_years_exp=row["min_years_exp"],
            education_level=row["education_level"],
        )

    # ---------- applications ----------

    def apply(self, candidate_id: int, job_id: int, score: Optional[float] = None) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO applications (candidate_id, job_id, score)
                   VALUES (?, ?, ?)
                   ON CONFLICT(candidate_id, job_id) DO UPDATE SET score=excluded.score""",
                (candidate_id, job_id, score),
            )
            return cur.lastrowid

    def set_status(self, application_id: int, status: str) -> None:
        valid = {"applied", "screening", "interview", "offer", "hired", "rejected"}
        if status not in valid:
            raise ValueError(f"Invalid status {status!r}; must be one of {sorted(valid)}")
        with self._connect() as conn:
            conn.execute(
                "UPDATE applications SET status = ? WHERE id = ?", (status, application_id)
            )

    def applications_for_job(self, job_id: int) -> list[dict]:
        """Single JOIN query — no N+1."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT a.id AS application_id, a.status, a.score, a.applied_at,
                          c.id AS candidate_id, c.name, c.email, c.skills, c.years_exp
                   FROM applications a
                   JOIN candidates c ON c.id = a.candidate_id
                   WHERE a.job_id = ?
                   ORDER BY a.score DESC NULLS LAST""",
                (job_id,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["skills"] = json.loads(d["skills"])
            out.append(d)
        return out
