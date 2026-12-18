"""Skill extraction from job postings and the CV.

LLM first (batched, any OpenAI-compatible endpoint), keyword taxonomy as fallback.
Each posting stores `skills` as a list of
    {"skill": canonical name, "importance": required|nice_to_have|unspecified,
     "method": llm|keyword|title}
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import UTC, datetime
from functools import lru_cache

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobtracker.config import Settings
from jobtracker.models import CVSkills, JobPosting
from jobtracker.skills_taxonomy import IMPLIES, TAXONOMY

log = logging.getLogger(__name__)

MIN_DESCRIPTION_CHARS = 200
BATCH_SIZE = 3
DESCRIPTION_CHARS = 1500
MAX_RATE_LIMIT_WAITS = 3
IMPORTANCE = {"required", "nice_to_have", "unspecified"}


# ---------------------------------------------------------------- taxonomy


@lru_cache(maxsize=1)
def _alias_index() -> dict[str, str]:
    idx: dict[str, str] = {}
    for canon, (_, aliases) in TAXONOMY.items():
        idx[canon.lower()] = canon
        for a in aliases:
            idx.setdefault(a.lower(), canon)
    return idx


@lru_cache(maxsize=1)
def _alias_patterns() -> list[tuple[re.Pattern, str]]:
    # Only explicit aliases are scanned for: canonical names like "Go", "R",
    # "Spring" or "Excel" are ordinary words in free text.
    pairs = [(a.lower(), canon) for canon, (_, aliases) in TAXONOMY.items() for a in aliases]
    pats = []
    # Longest aliases first so "apache spark" wins over "spark".
    for alias, canon in sorted(pairs, key=lambda kv: -len(kv[0])):
        pats.append((re.compile(rf"(?<![\w+#.]){re.escape(alias)}(?![\w+#])", re.I), canon))
    return pats


def canonical(name: str) -> str:
    """Map an alias or free-text skill to its canonical name (unknown -> tidied input)."""
    clean = " ".join(name.strip().strip(".,;:").split())
    hit = _alias_index().get(clean.lower())
    if hit:
        return hit
    spaced = re.sub(r"[-_‑]+", " ", clean)
    if " " not in spaced:  # CamelCase from the LLM: "IncidentResponse"
        spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", spaced)
    spaced = " ".join(spaced.split())
    hit = _alias_index().get(spaced.lower())
    if hit:
        return hit
    if spaced != clean:  # kebab-case from the LLM: "model-deployment" -> "Model deployment"
        clean = spaced[:1].upper() + spaced[1:]
    # e.g. "Python (pandas)" or "AWS/GCP": try the first token group
    for part in re.split(r"[/(),]", clean):
        hit = _alias_index().get(part.strip().lower())
        if hit and len(part.strip()) > 2:
            return hit
    return clean[:60]


def category(skill: str) -> str:
    entry = TAXONOMY.get(skill)
    return entry[0] if entry else "other"


def keyword_skills(text: str) -> list[str]:
    found: list[str] = []
    for pat, canon in _alias_patterns():
        if canon not in found and pat.search(text or ""):
            found.append(canon)
    return found


def _drop_company(skills: list[dict], company: str | None) -> list[dict]:
    """A Snowflake posting mentions 'Snowflake' everywhere; that's not a skill gap."""
    c = (company or "").strip().lower()
    if not c:
        return skills
    as_skill = (_alias_index().get(c) or "").lower()
    return [s for s in skills if s["skill"].lower() not in {c, as_skill}]


# ---------------------------------------------------------------- LLM

EXTRACT_SYSTEM = (
    "You extract skills from job postings. Return concrete technical skills, tools, "
    "frameworks, platforms and methods, plus at most 3 key non-technical requirements "
    "(e.g. stakeholder management, a spoken language). Use short canonical names "
    "(e.g. 'PyTorch', 'Kubernetes', 'SQL'). Mark each as 'required' or 'nice_to_have' "
    "based on the posting wording. At most 15 skills per job. Respond with JSON only."
)


def build_extract_prompt(postings: list[dict]) -> str:
    jobs = "\n\n".join(
        f"### id={p['id']} | {p['title']} | {p['company']}\n"
        f"{(p.get('description') or '')[:DESCRIPTION_CHARS]}"
        for p in postings
    )
    return (
        f"{jobs}\n\nReturn "
        '{"results": [{"id": <int>, "skills": [{"skill": "<name>", '
        '"importance": "required|nice_to_have"}]}]} covering every id.'
    )


def parse_extract_response(content: str, company_by_id: dict[int, str]) -> dict[int, list[dict]]:
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.M).strip()
    data = json.loads(content)
    out: dict[int, list[dict]] = {}
    for item in data.get("results", []):
        try:
            pid = int(item["id"])
        except (KeyError, TypeError, ValueError):
            continue
        skills, seen = [], set()
        for s in item.get("skills", []) or []:
            name = s.get("skill") if isinstance(s, dict) else s
            if not isinstance(name, str) or not name.strip():
                continue
            canon = canonical(name)
            if canon.lower() in seen:
                continue
            seen.add(canon.lower())
            imp = (s.get("importance") if isinstance(s, dict) else None) or "unspecified"
            imp = imp if imp in IMPORTANCE else "unspecified"
            skills.append({"skill": canon, "importance": imp, "method": "llm"})
        out[pid] = _drop_company(skills, company_by_id.get(pid))
    return out


def llm_extract(postings: list[dict], settings: Settings) -> dict[int, list[dict]]:
    from openai import OpenAI

    client = OpenAI(
        base_url=settings.llm_base_url, api_key=settings.llm_api_key, timeout=90, max_retries=0
    )
    resp = client.chat.completions.create(
        model=settings.llm_model,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": EXTRACT_SYSTEM},
            {"role": "user", "content": build_extract_prompt(postings)},
        ],
    )
    return parse_extract_response(
        resp.choices[0].message.content or "", {p["id"]: p["company"] for p in postings}
    )


def _retry_after(exc: Exception) -> float | None:
    """Seconds to wait if exc is a rate-limit error (Groq says 'try again in 18.2s')."""
    if getattr(exc, "status_code", None) != 429 and "429" not in str(exc):
        return None
    m = re.search(r"try again in ([\d.]+)\s*(ms|s)", str(exc))
    if not m:
        return 20.0
    secs = float(m.group(1)) / (1000 if m.group(2) == "ms" else 1)
    return min(secs + 1.0, 60.0)


def _with_rate_limit_retry(fn, sleep=time.sleep):
    for attempt in range(MAX_RATE_LIMIT_WAITS + 1):
        try:
            return fn()
        except Exception as exc:
            wait = _retry_after(exc)
            if wait is None or attempt == MAX_RATE_LIMIT_WAITS:
                raise
            log.info("rate limited, waiting %.1fs", wait)
            sleep(wait)


# ---------------------------------------------------------------- postings


def has_description(p: JobPosting) -> bool:
    return len(p.description or "") >= MIN_DESCRIPTION_CHARS


def keyword_posting_skills(p: JobPosting) -> list[dict]:
    if has_description(p):
        text, method, imp = f"{p.title}\n{p.description}", "keyword", "unspecified"
    else:
        text, method, imp = p.title, "title", "unspecified"
    return _drop_company(
        [{"skill": s, "importance": imp, "method": method} for s in keyword_skills(text)],
        p.company,
    )


def postings_needing_skills(session: Session, limit: int | None = None) -> list[JobPosting]:
    """Filter-passing postings without skills, or whose description arrived after extraction."""
    stmt = (
        select(JobPosting)
        .where(
            JobPosting.status != "filtered",
            JobPosting.matched_role.is_not(None),
            (JobPosting.skills_extracted_at.is_(None))
            | (
                JobPosting.description_fetched_at.is_not(None)
                & (JobPosting.description_fetched_at > JobPosting.skills_extracted_at)
            ),
        )
        .order_by(JobPosting.score.desc().nulls_last(), JobPosting.id)
    )
    if limit:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt).all())


def extract_posting_skills(
    session: Session,
    postings: list[JobPosting],
    settings: Settings,
    warnings: list[str],
    *,
    commit: bool = False,
) -> int:
    """Extract and store skills. Returns the number of postings updated.

    With commit=True, results are committed after every batch so no transaction
    (or pooled connection) is held open during slow, rate-limited LLM calls;
    Neon drops idle connections.
    """
    with_desc = [p for p in postings if has_description(p)]
    title_only = [p for p in postings if not has_description(p)]
    # Snapshot what the LLM needs; ORM objects may expire after a commit.
    payloads = [
        {"id": p.id, "title": p.title, "company": p.company, "description": p.description}
        for p in with_desc
    ]
    by_id = {p.id: p for p in postings}
    llm_ok = bool(settings.llm_api_key)

    def store(ids: list[int], results: dict[int, list[dict]]) -> None:
        now = datetime.now(UTC)
        for pid in ids:
            p = by_id[pid] if not commit else session.get(JobPosting, pid)
            p.skills = results.get(pid) or keyword_posting_skills(p)
            p.skills_extracted_at = now
        if commit:
            session.commit()
        else:
            session.flush()

    for i in range(0, len(payloads), BATCH_SIZE):
        batch = payloads[i : i + BATCH_SIZE]
        results: dict[int, list[dict]] = {}
        if llm_ok:
            try:
                results = _with_rate_limit_retry(lambda pl=batch: llm_extract(pl, settings))
            except Exception as exc:
                warnings.append(f"skills: LLM extraction failed, using keywords ({exc})")
                llm_ok = False  # don't keep hammering a failing endpoint
        store([b["id"] for b in batch], results)
    store([p.id for p in title_only], {})
    return len(with_desc) + len(title_only)


# ---------------------------------------------------------------- CV

CV_SYSTEM = (
    "List the candidate's skills from this CV: technical skills, tools, frameworks, "
    "platforms, methods, spoken languages and key professional skills, including ones "
    "clearly implied by the experience bullets. Use short human-readable names in normal "
    "case (e.g. 'PyTorch', 'Stakeholder management', 'Incident response'), not kebab-case. "
    "JSON only."
)


def cv_hash(cv_text: str) -> str:
    return hashlib.sha256(cv_text.encode()).hexdigest()


def extract_cv_skills(cv_text: str, settings: Settings, warnings: list[str]) -> list[str]:
    skills = set(keyword_skills(cv_text))
    if settings.llm_api_key:
        try:
            from openai import OpenAI

            client = OpenAI(
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key,
                timeout=90,
                max_retries=1,
            )
            resp = client.chat.completions.create(
                model=settings.llm_model,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": CV_SYSTEM},
                    {
                        "role": "user",
                        "content": f'{cv_text[:6000]}\n\nReturn {{"skills": ["..."]}}',
                    },
                ],
            )
            data = json.loads(resp.choices[0].message.content or "{}")
            skills |= {canonical(s) for s in data.get("skills", []) if isinstance(s, str)}
        except Exception as exc:
            warnings.append(f"skills: CV LLM extraction failed, using keywords ({exc})")
    return sorted(expand_implied(skills), key=str.lower)


def expand_implied(skills: set[str] | list[str]) -> set[str]:
    out = set(skills)
    for s in list(out):
        out |= set(IMPLIES.get(s, []))
    return out


def get_cv_skills(
    session: Session, cv_text: str, settings: Settings, warnings: list[str], refresh: bool = False
) -> list[str]:
    key = cv_hash(cv_text)
    row = session.get(CVSkills, key)
    if row and not refresh:
        return list(row.skills)
    skills = extract_cv_skills(cv_text, settings, warnings)
    if row:
        row.skills = skills
    else:
        session.add(CVSkills(cv_hash=key, skills=skills))
    session.flush()
    return skills


# ---------------------------------------------------------------- report orchestration

FUZZY_THRESHOLD = 0.88


def fuzzy_covered(needed: list[str], cv_skills: list[str], threshold: float = FUZZY_THRESHOLD):
    """Skills not exactly in the CV but semantically very close to a CV skill."""
    from jobtracker.matching import embed

    have = {s.lower() for s in cv_skills}
    todo = [s for s in needed if s.lower() not in have]
    if not todo or not cv_skills:
        return set()
    a = embed(todo)
    b = embed(cv_skills)
    sims = a @ b.T
    return {s for s, row in zip(todo, sims, strict=True) if float(row.max()) >= threshold}


def _recanonicalise(skills: list[dict], company: str | None) -> list[dict]:
    out, seen = [], set()
    for s in skills or []:
        name = canonical(s["skill"])
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({**s, "skill": name})
    return _drop_company(out, company)


def posting_dicts(session: Session) -> list[dict]:
    rows = session.scalars(
        select(JobPosting).where(
            JobPosting.status != "filtered",
            JobPosting.matched_role.is_not(None),
            JobPosting.skills.is_not(None),
        )
    ).all()
    return [
        {
            "id": p.id,
            "title": p.title,
            "company": p.company,
            "location": p.location,
            "source": p.source,
            "matched_role": p.matched_role,
            "score": p.score,
            "status": p.status,
            # Re-canonicalise on read so taxonomy edits apply without re-extraction.
            "skills": _recanonicalise(p.skills, p.company),
            "has_description": has_description(p),
        }
        for p in rows
    ]


# ---------------------------------------------------------------- CV structure + evidence

SKILLS_HEADING = re.compile(
    r"^\s*(technical\s+)?skills(\s*(and|&)\s*certifications)?\s*:?\s*$", re.I | re.M
)


def split_cv(cv_text: str) -> tuple[str, str | None]:
    """(experience part, skills-section part). Skills part is None if there's no heading."""
    m = SKILLS_HEADING.search(cv_text)
    if not m:
        return cv_text, None
    return cv_text[: m.start()], cv_text[m.end() :]


def listed_only_skills(cv_text: str) -> set[str]:
    """Skills named in the skills section but never shown in an experience bullet."""
    experience, skills_part = split_cv(cv_text)
    if skills_part is None:
        return set()
    shown = expand_implied(keyword_skills(experience))
    return set(keyword_skills(skills_part)) - shown


def load_evidence(session: Session) -> dict[str, dict]:
    from jobtracker.models import SkillEvidence

    out = {}
    for e in session.scalars(select(SkillEvidence)):
        out[canonical(e.skill).lower()] = {
            "id": e.id,
            "status": e.status,
            "detail": e.detail,
            "bullet": e.bullet,
        }
    return out


def build_gap_report(
    session: Session,
    settings: Settings,
    cv_text: str,
    warnings: list[str],
    *,
    role: str | None = None,
    min_score: float | None = None,
    fuzzy: bool = True,
):
    from jobtracker.analytics.skills_gap import build_report

    cv = sorted(
        expand_implied({canonical(x) for x in get_cv_skills(session, cv_text, settings, warnings)})
    )
    postings = posting_dicts(session)
    needed = sorted({s["skill"] for p in postings for s in p["skills"]})
    covered = set()
    if fuzzy:
        try:
            covered = fuzzy_covered(needed, cv)
        except Exception as exc:  # embeddings unavailable
            warnings.append(f"skills: fuzzy matching skipped ({exc})")
    listed = {s.lower() for s in listed_only_skills(cv_text)}
    proven = {s for s in [*cv, *covered] if s.lower() not in listed}
    report = build_report(
        postings,
        cv,
        covered,
        role=role,
        min_score=min_score,
        evidence=load_evidence(session),
        proven=proven,
    )
    return report, cv, covered


# ---------------------------------------------------------------- weekly questions + bullets

QUESTIONS_PER_WEEK = 2


def ensure_questions(session: Session, report, today, n: int = QUESTIONS_PER_WEEK):
    """Pick this week's skill questions: top gaps never asked, then unanswered ones
    asked over a week ago. Creates/updates skill_evidence rows ('asked')."""
    from datetime import timedelta

    from jobtracker.models import SkillEvidence

    unknown = report.unknown()
    fresh = [r for r in unknown if r.evidence is None]
    stale = [r for r in unknown if r.evidence == "asked"]
    picked = []
    for r in fresh + stale:
        if len(picked) >= n:
            break
        row = session.scalars(
            select(SkillEvidence).where(SkillEvidence.skill_key == r.skill.lower())
        ).first()
        if row is None:
            row = SkillEvidence(skill_key=r.skill.lower(), skill=r.skill, status="asked",
                                source="weekly")  # fmt: skip
            session.add(row)
        elif row.asked_on and (today - row.asked_on) < timedelta(days=7):
            continue
        row.asked_on = today
        session.flush()
        r.evidence, r.evidence_id = "asked", row.id
        picked.append(r)
    return picked


BULLET_SYSTEM = (
    "You write one resume bullet. Use ONLY facts in the candidate's note and CV. Never "
    "invent numbers, tools, employers or outcomes. Start with a strong past-tense verb, name "
    "the skill explicitly, max 30 words. If a metric would help but isn't given, end with "
    '[ADD: metric]. Return JSON {"bullet": "..."}.'
)


def suggest_bullets(session: Session, settings: Settings, cv_text: str, warnings: list[str]):
    """Write a suggested CV bullet for 'have' evidence that has details but no bullet."""
    from jobtracker.models import SkillEvidence

    todo = session.scalars(
        select(SkillEvidence).where(
            SkillEvidence.status == "have",
            SkillEvidence.bullet.is_(None),
            SkillEvidence.detail.is_not(None),
        )
    ).all()
    if not todo or not settings.llm_api_key:
        return 0
    from openai import OpenAI

    client = OpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key, timeout=60,
                    max_retries=0)  # fmt: skip
    n = 0
    for e in todo:
        try:
            resp = _with_rate_limit_retry(
                lambda e=e: client.chat.completions.create(
                    model=settings.llm_model,
                    temperature=0,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": BULLET_SYSTEM},
                        {
                            "role": "user",
                            "content": f"SKILL: {e.skill}\nNOTE: {e.detail}\n\n"
                            f"CV:\n{cv_text[:3500]}",
                        },
                    ],
                )
            )
            bullet = json.loads(resp.choices[0].message.content or "{}").get("bullet")
            if isinstance(bullet, str) and bullet.strip():
                e.bullet = bullet.strip()[:400]
                n += 1
        except Exception as exc:
            warnings.append(f"skills: bullet suggestion for {e.skill} failed ({exc})")
            break
    session.flush()
    return n


def send_weekly_report(session: Session, settings: Settings, cv_text: str, warnings: list[str]):
    from datetime import date, timedelta

    from jobtracker.analytics.skills_gap import format_weekly
    from jobtracker.models import SkillSnapshot
    from jobtracker.notify import telegram

    suggest_bullets(session, settings, cv_text, warnings)
    report, _, _ = build_gap_report(session, settings, cv_text, warnings)
    today = date.today()
    questions = ensure_questions(session, report, today)
    previous = session.scalars(
        select(SkillSnapshot)
        .where(SkillSnapshot.taken_on <= today - timedelta(days=6))
        .order_by(SkillSnapshot.taken_on.desc())
        .limit(1)
    ).first()
    text = format_weekly(report, previous.report if previous else None, questions=questions)
    text += (
        "\n\n<i>Refresh your resume: run <code>jt skills --panel-brief</code> and pass the brief "
        "to /hiring-panel.</i>"
    )
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        raise RuntimeError("Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)")
    telegram.send_message(settings.telegram_bot_token, settings.telegram_chat_id, text)
    snap = session.scalars(select(SkillSnapshot).where(SkillSnapshot.taken_on == today)).first()
    if snap:
        snap.report, snap.postings = report.snapshot(), report.postings
    else:
        session.add(
            SkillSnapshot(taken_on=today, postings=report.postings, report=report.snapshot())
        )
    session.flush()
    return text


# ---------------------------------------------------------------- hiring-panel brief


def panel_brief(session: Session, report, cv_path: str | None = None, samples: int = 3) -> str:
    """Markdown 'job posting' for /hiring-panel: what matched jobs actually ask for, plus
    the facts the candidate confirmed (so the panel can use them without inventing)."""
    from datetime import date

    def skill_line(r) -> str:
        req = f", required in {r.required}" if r.required else ""
        return f"- {r.skill}: {r.share:.0%} of postings ({r.postings}{req})"

    top = [r for r in report.rows if r.postings >= 3 and r.category != "soft"][:20]
    roles: dict[str, int] = {}
    for r in report.rows:
        for k, v in r.by_role.items():
            roles[k] = max(roles.get(k, 0), v)
    lines = [
        f"# Target job brief ({date.today():%d %b %Y})",
        "",
        f"Built by job-tracker from {report.postings} job postings that matched my profile "
        "(Singapore / Remote APAC / Bangkok; AI/ML Engineer, Data Analyst, Data Engineer, "
        "Software Engineer; early-to-mid level). Treat this as the job posting.",
        "",
        "## Skills these jobs ask for (most requested first)",
        *[skill_line(r) for r in top],
    ]
    add = report.add_to_cv() + report.listed_only()
    if add:
        lines += [
            "",
            "## Experience I have that my resume doesn't show (confirmed by me)",
            "Use these facts in the rebuilt resume. They are true; don't add more.",
        ]
        for r in add:
            fact = r.detail or "(listed in my skills section; no bullet shows it yet)"
            lines.append(f"- **{r.skill}**: {fact}")
            if r.bullet:
                lines.append(f"  - Suggested bullet: {r.bullet}")
    learn = report.to_learn()
    if learn:
        lines += ["", "## Real gaps (do NOT claim these)",
                  *[f"- {r.skill}" + (" (some experience: " + r.detail + ")"
                                      if r.evidence == "partial" and r.detail else "")
                    for r in learn]]  # fmt: skip
    unknown = report.unknown(top=8)
    if unknown:
        lines += ["", "## Not confirmed either way (ask me before using)",
                  ", ".join(r.skill for r in unknown)]  # fmt: skip
    sample = session.scalars(
        select(JobPosting)
        .where(JobPosting.status != "filtered", JobPosting.score.is_not(None),
               func.length(JobPosting.description) > 500)
        .order_by(JobPosting.score.desc())
        .limit(samples)
    ).all()  # fmt: skip
    if sample:
        lines += ["", "## Example postings (top matches)"]
        for p in sample:
            lines += ["", f"### {p.title}, {p.company} ({p.location or ''})",
                      (p.description or "")[:1500].strip()]  # fmt: skip
    if cv_path:
        lines += ["", "---", f"Run: `/hiring-panel {cv_path} <this file>`"]
    return "\n".join(lines) + "\n"
