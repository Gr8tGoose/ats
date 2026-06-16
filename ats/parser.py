"""Resume parser: extracts name, email, phone, skills, years of experience,
and education from .txt, .pdf, and .docx files.

Heuristic by design. A regex will never out-read a human recruiter, but it
gets you 90% of the way to a sortable pipeline.
"""
from __future__ import annotations

import re
import zipfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

from .database import Candidate

MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB cap — resumes are not feature films
ALLOWED_EXTENSIONS = {".txt", ".pdf", ".docx"}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}\.[A-Za-z]{2,24}")
PHONE_RE = re.compile(
    r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b"
)
YEARS_RE = re.compile(
    r"(\d{1,2}(?:\.\d)?)\s*\+?\s*years?(?:\s+of)?\s+(?:experience|exp\b)", re.I
)
DATE_RANGE_RE = re.compile(r"\b(19[7-9]\d|20[0-4]\d)\s*[-–—to]+\s*(19[7-9]\d|20[0-4]\d|present|current)", re.I)

DEGREE_PATTERNS = [
    (re.compile(r"\b(ph\.?d|doctorate)\b", re.I), "phd"),
    (re.compile(r"\b(mba|m\.?s\.?|m\.?a\.?|master(?:'s)?)\b", re.I), "masters"),
    (re.compile(r"\b(b\.?s\.?|b\.?a\.?|bachelor(?:'s)?)\b", re.I), "bachelors"),
    (re.compile(r"\b(associate(?:'s)?|a\.?a\.?s?\.?)\b", re.I), "associates"),
]

# Default skill vocabulary. Extend per job family — this is intentionally
# data, not code, so swapping it out doesn't require touching the parser.
DEFAULT_SKILLS = {
    "python", "sql", "javascript", "java", "c++", "react", "flask", "django",
    "aws", "azure", "docker", "kubernetes", "git", "linux", "excel",
    "machine learning", "data analysis", "project management", "leadership",
    "recruiting", "onboarding", "payroll", "hris", "workday", "adp",
    "employee relations", "compliance", "benefits", "talent acquisition",
    "performance management", "training", "communication",
}


class ResumeParseError(Exception):
    """Raised when a file cannot be read or is unsupported."""


def _read_txt(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ResumeParseError("pypdf is required for PDF parsing") from exc
    try:
        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:
        raise ResumeParseError(f"Could not read PDF {path.name}: {exc}") from exc


def _read_docx(path: Path) -> str:
    """Extract text from docx XML without python-docx."""
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml")
        root = ElementTree.fromstring(xml)
        paragraphs = []
        for para in root.iter(f"{ns}p"):
            text = "".join(node.text or "" for node in para.iter(f"{ns}t"))
            if text.strip():
                paragraphs.append(text)
        return "\n".join(paragraphs)
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise ResumeParseError(f"Could not read DOCX {path.name}: {exc}") from exc


_READERS = {".txt": _read_txt, ".pdf": _read_pdf, ".docx": _read_docx}


def extract_text(path: str | Path) -> str:
    path = Path(path)
    if not path.is_file():
        raise ResumeParseError(f"File not found: {path}")
    ext = path.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ResumeParseError(f"Unsupported file type: {ext} (allowed: {sorted(ALLOWED_EXTENSIONS)})")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ResumeParseError(f"File exceeds {MAX_FILE_BYTES // (1024*1024)} MB limit")
    return _READERS[ext](path)


def _guess_name(text: str, email: str | None) -> str:
    """First non-empty line that isn't contact info, else email local-part."""
    for line in text.splitlines()[:10]:
        line = line.strip()
        if not line or EMAIL_RE.search(line) or PHONE_RE.search(line):
            continue
        if 2 <= len(line.split()) <= 5 and len(line) <= 60 and not line.endswith(":"):
            return line.title()
    if email:
        return email.split("@")[0].replace(".", " ").replace("_", " ").title()
    return "Unknown"


def _estimate_years(text: str) -> float:
    """Prefer an explicit 'N years of experience' claim; otherwise sum
    employment date ranges (capped to avoid double-counting overlaps)."""
    explicit = YEARS_RE.search(text)
    if explicit:
        return min(float(explicit.group(1)), 50.0)

    spans = []
    current_year = datetime.now().year
    for start, end in DATE_RANGE_RE.findall(text):
        end_year = current_year if end.lower() in ("present", "current") else int(end)
        start_year = int(start)
        if end_year >= start_year:
            spans.append((start_year, end_year))
    if not spans:
        return 0.0
    # Merge overlapping spans so concurrent roles don't inflate the total.
    spans.sort()
    merged = [spans[0]]
    for s, e in spans[1:]:
        if s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return float(min(sum(e - s for s, e in merged), 50))


def _extract_skills(text: str, vocabulary: set[str]) -> list[str]:
    lowered = text.lower()
    found = []
    for skill in vocabulary:
        # Word-boundary match; escape because vocab may contain '+' (c++).
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(skill)}(?![A-Za-z0-9])", lowered):
            found.append(skill)
    return sorted(found)


def _extract_education(text: str) -> str | None:
    for pattern, label in DEGREE_PATTERNS:
        if pattern.search(text):
            return label
    return None


def parse_resume(path: str | Path, skill_vocabulary: set[str] | None = None) -> Candidate:
    """Parse a resume file into a Candidate. Raises ResumeParseError on failure."""
    text = extract_text(path)
    if not text.strip():
        raise ResumeParseError(f"No text extracted from {Path(path).name}")

    vocab = skill_vocabulary or DEFAULT_SKILLS
    email_match = EMAIL_RE.search(text)
    phone_match = PHONE_RE.search(text)
    email = email_match.group(0).lower() if email_match else None

    if not email:
        raise ResumeParseError(f"No email found in {Path(path).name}; cannot dedupe candidate")

    return Candidate(
        name=_guess_name(text, email),
        email=email,
        phone=phone_match.group(0) if phone_match else None,
        skills=_extract_skills(text, vocab),
        years_exp=_estimate_years(text),
        education=_extract_education(text),
        raw_text=text[:50_000],  # cap stored text
        source_file=Path(path).name,
    )
