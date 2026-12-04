"""Skills-gap report: which skills do matched postings ask for that the CV lacks?

Input postings are plain dicts:
    {"id", "title", "company", "matched_role", "score", "skills": [...], "has_description"}

Weighting: postings with a full description count 1.0, title-only postings
TITLE_ONLY_WEIGHT; higher-scoring postings count slightly more
(0.5 + score/200, score defaults to 50); each posting is divided by
sqrt(postings from the same company) so one big employer doesn't dominate.
"""

from __future__ import annotations

import html
from collections import defaultdict
from dataclasses import dataclass, field

from jobtracker.skills_taxonomy import CATEGORY_LABELS, TAXONOMY

TITLE_ONLY_WEIGHT = 0.3
MIN_POSTINGS = 3


def _category(skill: str) -> str:
    entry = TAXONOMY.get(skill)
    return entry[0] if entry else "other"


def posting_weight(p: dict) -> float:
    base = 1.0 if p.get("has_description") else TITLE_ONLY_WEIGHT
    score = p.get("score")
    return base * (0.5 + (50.0 if score is None else float(score)) / 200.0)


@dataclass
class SkillRow:
    skill: str
    category: str
    have: bool
    postings: int = 0
    weight: float = 0.0
    share: float = 0.0  # weighted share of all matched postings (0-1)
    required: int = 0
    nice_to_have: int = 0
    by_role: dict[str, int] = field(default_factory=dict)
    examples: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "skill": self.skill,
            "category": self.category,
            "category_label": CATEGORY_LABELS.get(self.category, self.category),
            "have": self.have,
            "postings": self.postings,
            "share": round(self.share, 4),
            "required": self.required,
            "nice_to_have": self.nice_to_have,
            "by_role": dict(self.by_role),
            "examples": list(self.examples),
        }


@dataclass
class GapReport:
    postings: int
    postings_with_description: int
    rows: list[SkillRow]

    def missing(
        self, min_postings: int = MIN_POSTINGS, include_soft: bool = False, top: int | None = None
    ) -> list[SkillRow]:
        out = [
            r
            for r in self.rows
            if not r.have and r.postings >= min_postings and (include_soft or r.category != "soft")
        ]
        return out[:top] if top else out

    def strengths(self, min_postings: int = MIN_POSTINGS, top: int | None = None) -> list[SkillRow]:
        out = [r for r in self.rows if r.have and r.postings >= min_postings]
        return out[:top] if top else out

    def snapshot(self) -> dict:
        return {
            "postings": self.postings,
            "missing": {r.skill: round(r.share, 4) for r in self.missing(min_postings=1)},
            "strengths": {r.skill: round(r.share, 4) for r in self.strengths(min_postings=1)},
        }

    def as_records(self) -> list[dict]:
        return [r.as_dict() for r in self.rows]


def build_report(
    postings: list[dict],
    cv_skills: list[str],
    covered: set[str] | None = None,
    role: str | None = None,
    min_score: float | None = None,
) -> GapReport:
    """`covered`: extra skill names treated as present (e.g. fuzzy matches of CV skills)."""
    have = {s.lower() for s in cv_skills} | {s.lower() for s in (covered or set())}
    selected = [
        p
        for p in postings
        if p.get("skills") is not None
        and (role is None or p.get("matched_role") == role)
        and (min_score is None or (p.get("score") or 0) >= min_score)
    ]
    # One company with many postings (often sharing boilerplate) shouldn't dominate:
    # each posting counts 1/sqrt(postings from that company).
    per_company: dict[str, int] = defaultdict(int)
    for p in selected:
        per_company[(p.get("company") or "").lower()] += 1

    def weight(p: dict) -> float:
        return posting_weight(p) / per_company[(p.get("company") or "").lower()] ** 0.5

    total_weight = sum(weight(p) for p in selected) or 1.0
    rows: dict[str, SkillRow] = {}
    ranked = sorted(selected, key=lambda p: -(p.get("score") or 0))
    for p in ranked:
        w = weight(p)
        seen = set()
        for s in p.get("skills") or []:
            name = s["skill"] if isinstance(s, dict) else str(s)
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            row = rows.get(key)
            if row is None:
                row = rows[key] = SkillRow(skill=name, category=_category(name), have=key in have)
            row.postings += 1
            row.weight += w
            imp = s.get("importance") if isinstance(s, dict) else None
            if imp == "required":
                row.required += 1
            elif imp == "nice_to_have":
                row.nice_to_have += 1
            r = p.get("matched_role") or "Other"
            row.by_role[r] = row.by_role.get(r, 0) + 1
            if len(row.examples) < 3:
                row.examples.append(f"{p.get('title')} ({p.get('company')})")
    for row in rows.values():
        row.share = row.weight / total_weight
    ordered = sorted(rows.values(), key=lambda r: (-r.weight, r.skill.lower()))
    return GapReport(
        postings=len(selected),
        postings_with_description=sum(1 for p in selected if p.get("has_description")),
        rows=ordered,
    )


def role_heatmap(report: GapReport, skills: list[str]) -> dict[str, dict[str, int]]:
    """{skill: {role: postings}} for the given skills."""
    by = {r.skill: r.by_role for r in report.rows}
    return {s: dict(by.get(s, {})) for s in skills}


# ---------------------------------------------------------------- weekly message


def deltas(current: dict, previous: dict | None) -> dict[str, float | None]:
    """Percentage-point change in share of missing skills vs the previous snapshot."""
    prev = (previous or {}).get("missing", {})
    return {
        s: (None if s not in prev else round((share - prev[s]) * 100, 1))
        for s, share in current.get("missing", {}).items()
    }


def format_weekly(report: GapReport, previous: dict | None = None, top: int = 8) -> str:
    snap = report.snapshot()
    change = deltas(snap, previous)
    lines = [
        "<b>Weekly skills gap</b>",
        f"<i>Based on {report.postings} matched postings "
        f"({report.postings_with_description} with full descriptions)</i>",
        "",
        "<b>Most-requested skills missing from your CV</b>",
    ]
    missing = report.missing(top=top)
    if not missing:
        lines.append("None above the minimum sample yet.")
    for i, r in enumerate(missing, 1):
        d = change.get(r.skill)
        trend = "" if previous is None else (" (new)" if d is None else f" ({d:+.1f} pts)")
        req = f", required in {r.required}" if r.required else ""
        lines.append(
            f"{i}. {html.escape(r.skill)}: {r.share:.0%} of postings ({r.postings}{req}){trend}"
        )
    strengths = report.strengths(top=5)
    if strengths:
        lines += ["", "<b>In-demand skills you have (emphasise these)</b>"]
        lines.append(", ".join(f"{html.escape(r.skill)} ({r.share:.0%})" for r in strengths))
    return "\n".join(lines)


def group_by_category(rows: list[SkillRow]) -> dict[str, list[SkillRow]]:
    out: dict[str, list[SkillRow]] = defaultdict(list)
    for r in rows:
        out[CATEGORY_LABELS.get(r.category, r.category)].append(r)
    return dict(out)
