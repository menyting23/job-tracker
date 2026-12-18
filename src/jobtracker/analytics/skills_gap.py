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
    # What you told the bot: have / partial / none / asked (None = never asked)
    evidence: str | None = None
    evidence_id: int | None = None
    detail: str | None = None
    bullet: str | None = None
    # On the CV but only in the skills list, not shown in any experience bullet
    unproven: bool = False

    @property
    def status(self) -> str:
        if self.have:
            return "listed_only" if self.unproven else "on_cv"
        if self.evidence == "have":
            return "add_to_cv"
        if self.evidence in ("partial", "none"):
            return "to_learn"
        return "unknown"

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
            "status": self.status,
            "evidence": self.evidence,
            "detail": self.detail,
            "bullet": self.bullet,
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
            if not r.have
            and r.evidence != "have"
            and r.postings >= min_postings
            and (include_soft or r.category != "soft")
        ]
        return out[:top] if top else out

    def _by_status(self, status: str, min_postings: int, top: int | None) -> list[SkillRow]:
        out = [
            r
            for r in self.rows
            if r.status == status and r.postings >= min_postings and r.category != "soft"
        ]
        return out[:top] if top else out

    def add_to_cv(self, min_postings: int = MIN_POSTINGS, top: int | None = None):
        """Experience you have (you told the bot) that your CV doesn't mention."""
        return self._by_status("add_to_cv", min_postings, top)

    def listed_only(self, min_postings: int = MIN_POSTINGS, top: int | None = None):
        """In your skills list, but no experience bullet shows it."""
        return self._by_status("listed_only", min_postings, top)

    def to_learn(self, min_postings: int = MIN_POSTINGS, top: int | None = None):
        return self._by_status("to_learn", min_postings, top)

    def unknown(self, min_postings: int = MIN_POSTINGS, top: int | None = None):
        """Gaps you haven't been asked about yet (or haven't answered)."""
        return self._by_status("unknown", min_postings, top)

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
    evidence: dict[str, dict] | None = None,
    proven: set[str] | None = None,
) -> GapReport:
    """`covered`: extra skill names treated as present (e.g. fuzzy matches of CV skills).
    `evidence`: {skill_lower: {"status", "id", "detail", "bullet"}} from skill_evidence.
    `proven`: skills shown in the CV's experience section (None = don't check)."""
    have = {s.lower() for s in cv_skills} | {s.lower() for s in (covered or set())}
    evidence = evidence or {}
    proven_l = None if proven is None else {s.lower() for s in proven}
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
                ev = evidence.get(key) or {}
                row = rows[key] = SkillRow(
                    skill=name,
                    category=_category(name),
                    have=key in have,
                    evidence=ev.get("status"),
                    evidence_id=ev.get("id"),
                    detail=ev.get("detail"),
                    bullet=ev.get("bullet"),
                    unproven=proven_l is not None and key in have and key not in proven_l,
                )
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


def _demand(r: SkillRow) -> str:
    req = f", required in {r.required}" if r.required else ""
    return f"{r.share:.0%} of postings ({r.postings}{req})"


def format_weekly(
    report: GapReport,
    previous: dict | None = None,
    top: int = 8,
    questions: list[SkillRow] | None = None,
) -> str:
    """Weekly Telegram message.

    Sections: experience to add to the CV (with suggested bullets), skills listed but
    not shown in any bullet, real gaps to learn, gaps not asked about yet, the
    question(s) of the week, and in-demand strengths.
    """
    change = deltas(report.snapshot(), previous)

    def trend(r: SkillRow) -> str:
        if previous is None:
            return ""
        d = change.get(r.skill)
        return " (new)" if d is None else f" ({d:+.1f} pts)"

    e = html.escape
    lines = [
        "<b>Weekly skills gap</b>",
        f"<i>Based on {report.postings} matched postings "
        f"({report.postings_with_description} with full descriptions)</i>",
    ]
    add = report.add_to_cv(top=5)
    if add:
        lines += ["", "<b>You have these, but your CV doesn't show them</b>"]
        for r in add:
            lines.append(f"• <b>{e(r.skill)}</b>: {_demand(r)}")
            if r.bullet:
                lines.append(f"  Suggested bullet: <i>{e(r.bullet)}</i>")
            elif r.detail:
                lines.append(f"  You said: {e(r.detail)}")
    listed = report.listed_only(top=5)
    if listed:
        lines += ["", "<b>In your skills list, but no bullet proves them</b>"]
        for r in listed:
            hint = f" Suggested: <i>{e(r.bullet)}</i>" if r.bullet else ""
            lines.append(f"• <b>{e(r.skill)}</b>: {_demand(r)}.{hint}")
    learn = report.to_learn(top=top)
    if learn:
        lines += ["", "<b>Real gaps to learn</b>"]
        for i, r in enumerate(learn, 1):
            note = " (some experience)" if r.evidence == "partial" else ""
            lines.append(f"{i}. {e(r.skill)}{note}: {_demand(r)}{trend(r)}")
    unknown = report.unknown(top=top)
    asked = {q.skill for q in (questions or [])}
    rest = [r for r in unknown if r.skill not in asked]
    if rest:
        lines += ["", "<b>Other missing skills (not asked yet)</b>"]
        lines.append(", ".join(f"{e(r.skill)} {r.share:.0%}{trend(r)}" for r in rest))
    if questions:
        lines += ["", "<b>Question of the week</b>"]
        for q in questions:
            lines.append(
                f"Have you used <b>{e(q.skill)}</b>? It's in {_demand(q)}.\n"
                f"/have_{q.evidence_id} where and what you did\n"
                f"/some_{q.evidence_id} a little: what you did\n"
                f"/nohave_{q.evidence_id}"
            )
    if not (add or listed or learn or rest or questions):
        lines += ["", "No gaps above the minimum sample yet."]
    strengths = [r for r in report.strengths(top=8) if not r.unproven][:5]
    if strengths:
        lines += ["", "<b>In-demand skills you show (emphasise these)</b>"]
        lines.append(", ".join(f"{e(r.skill)} ({r.share:.0%})" for r in strengths))
    return "\n".join(lines)


def group_by_category(rows: list[SkillRow]) -> dict[str, list[SkillRow]]:
    out: dict[str, list[SkillRow]] = defaultdict(list)
    for r in rows:
        out[CATEGORY_LABELS.get(r.category, r.category)].append(r)
    return dict(out)
