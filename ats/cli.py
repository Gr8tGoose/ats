"""Command-line interface for bulk operations.

Usage:
    python -m ats.cli ingest ./resumes_folder
    python -m ats.cli add-job "HR Director" --required recruiting,compliance --min-years 10
    python -m ats.cli rank 1
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .database import Database, Job
from .parser import ALLOWED_EXTENSIONS, ResumeParseError, parse_resume
from .ranker import rank_candidates


def cmd_ingest(db: Database, folder: str) -> int:
    root = Path(folder)
    if not root.is_dir():
        print(f"Not a directory: {folder}", file=sys.stderr)
        return 1
    ok = failed = 0
    for path in sorted(root.iterdir()):
        if path.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        try:
            cid = db.add_candidate(parse_resume(path))
            print(f"  OK  {path.name} -> candidate #{cid}")
            ok += 1
        except ResumeParseError as exc:
            print(f"FAIL  {path.name}: {exc}", file=sys.stderr)
            failed += 1
    print(f"\nIngested {ok}, failed {failed}.")
    return 0 if failed == 0 else 2


def cmd_add_job(db: Database, args: argparse.Namespace) -> int:
    job = Job(
        title=args.title,
        required_skills=[s.strip() for s in (args.required or "").split(",") if s.strip()],
        nice_to_have=[s.strip() for s in (args.nice or "").split(",") if s.strip()],
        min_years_exp=args.min_years,
        education_level=args.education,
    )
    jid = db.add_job(job)
    print(f"Created job #{jid}: {job.title}")
    return 0


def cmd_rank(db: Database, job_id: int, top: int) -> int:
    job = db.get_job(job_id)
    if not job:
        print(f"No job with id {job_id}", file=sys.stderr)
        return 1
    results = rank_candidates(db.list_candidates(limit=500), job)[:top]
    print(f"\nTop {len(results)} for: {job.title}\n" + "-" * 60)
    for i, r in enumerate(results, 1):
        missing = f"  missing: {', '.join(r.missing_required)}" if r.missing_required else ""
        print(f"{i:>3}. {r.score:>6.2f}  {r.candidate.name} <{r.candidate.email}>{missing}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ats", description="Applicant Tracking System CLI")
    p.add_argument("--db", default="ats.db", help="SQLite database path")
    sub = p.add_subparsers(dest="command", required=True)

    ing = sub.add_parser("ingest", help="Parse all resumes in a folder")
    ing.add_argument("folder")

    aj = sub.add_parser("add-job", help="Create a job posting")
    aj.add_argument("title")
    aj.add_argument("--required", default="")
    aj.add_argument("--nice", default="")
    aj.add_argument("--min-years", type=float, default=0.0)
    aj.add_argument("--education", choices=["associates", "bachelors", "masters", "phd"])

    rk = sub.add_parser("rank", help="Rank candidates for a job")
    rk.add_argument("job_id", type=int)
    rk.add_argument("--top", type=int, default=20)

    args = p.parse_args(argv)
    db = Database(args.db)

    if args.command == "ingest":
        return cmd_ingest(db, args.folder)
    if args.command == "add-job":
        return cmd_add_job(db, args)
    if args.command == "rank":
        return cmd_rank(db, args.job_id, args.top)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
