"""Candidate ranking: transparent, explainable weighted scoring.

No black-box ML here on purpose. When a candidate asks why they scored 62,
you should be able to answer without a subpoena.

Score components (0–100 total):
  - required skills coverage   : 50 pts
  - nice-to-have coverage      : 15 pts
  - experience vs minimum      : 25 pts
  - education level            : 10 pts
"""
from __future__ import annotations

from dataclasses import dataclass

from .database import Candidate, Job

EDUCATION_RANK = {None: 0, "associates": 1, "bachelors": 2, "masters": 3, "phd": 4}

WEIGHTS = {
    "required_skills": 50.0,
    "nice_to_have": 15.0,
    "experience": 25.0,
    "education": 10.0,
}


@dataclass
class RankResult:
    candidate: Candidate
    score: float
    breakdown: dict[str, float]
    matched_required: list[str]
    missing_required: list[str]
    matched_nice: list[str]


def _skill_coverage(candidate_skills: set[str], wanted: list[str]) -> tuple[float, list[str], list[str]]:
    if not wanted:
        return 1.0, [], []
    wanted_set = [w.lower() for w in wanted]
    matched = [w for w in wanted_set if w in candidate_skills]
    missing = [w for w in wanted_set if w not in candidate_skills]
    return len(matched) / len(wanted_set), matched, missing


def _experience_score(years: float, minimum: float) -> float:
    """1.0 at or above minimum; linear ramp below; small bonus capped.

    Someone with 0 required years always scores 1.0 — no min means no filter.
    """
    if minimum <= 0:
        return 1.0
    if years >= minimum:
        return 1.0
    return max(0.0, years / minimum)


def _education_score(candidate_level: str | None, required_level: str | None) -> float:
    if required_level is None:
        return 1.0
    have = EDUCATION_RANK.get(candidate_level, 0)
    need = EDUCATION_RANK.get(required_level, 0)
    if need == 0:
        return 1.0
    return min(1.0, have / need)


def score_candidate(candidate: Candidate, job: Job) -> RankResult:
    cand_skills = set(s.lower() for s in candidate.skills)

    req_cov, req_matched, req_missing = _skill_coverage(cand_skills, job.required_skills)
    nice_cov, nice_matched, _ = _skill_coverage(cand_skills, job.nice_to_have)
    exp = _experience_score(candidate.years_exp, job.min_years_exp)
    edu = _education_score(candidate.education, job.education_level)

    breakdown = {
        "required_skills": round(req_cov * WEIGHTS["required_skills"], 2),
        "nice_to_have": round(nice_cov * WEIGHTS["nice_to_have"], 2),
        "experience": round(exp * WEIGHTS["experience"], 2),
        "education": round(edu * WEIGHTS["education"], 2),
    }
    total = round(sum(breakdown.values()), 2)

    return RankResult(
        candidate=candidate,
        score=total,
        breakdown=breakdown,
        matched_required=req_matched,
        missing_required=req_missing,
        matched_nice=nice_matched,
    )


def rank_candidates(candidates: list[Candidate], job: Job) -> list[RankResult]:
    """Score and sort all candidates for a job, best first.

    Ties broken by years of experience, then name for deterministic output.
    """
    results = [score_candidate(c, job) for c in candidates]
    results.sort(key=lambda r: (-r.score, -r.candidate.years_exp, r.candidate.name))
    return results
