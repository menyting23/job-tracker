"""Scoring postings against the candidate profile.

1. Hard filters: role keywords, location, job type, seniority, remote region.
2. Embedding similarity (fastembed, local, no API key).
3. Optional LLM rerank (any OpenAI-compatible endpoint, default GitHub Models).
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from jobtracker.profile import LocationPref, Preferences, RolePref

log = logging.getLogger(__name__)
EMBED_MODEL = "BAAI/bge-small-en-v1.5"


# ---------------------------------------------------------------- filters


def _has(text: str, keyword: str) -> bool:
    kw = re.escape(keyword.lower().strip())
    return re.search(rf"(?<![a-z0-9]){kw}(?![a-z0-9])", text.lower()) is not None


def detect_job_type(title: str) -> str:
    t = title.lower()
    if _has(t, "intern") or _has(t, "internship") or _has(t, "co-op") or _has(t, "cooperative"):
        return "internship"
    if _has(t, "part-time") or _has(t, "part time"):
        return "part_time"
    if _has(t, "contract") or _has(t, "contractor") or _has(t, "temporary"):
        return "contract"
    return "full_time"


def match_role(title: str, prefs: Preferences) -> RolePref | None:
    hits = [r for r in prefs.roles if any(_has(title, k) for k in r.keywords)]
    return max(hits, key=lambda r: r.weight) if hits else None


def match_location(location: str | None, prefs: Preferences) -> LocationPref | None:
    loc = location or ""
    hits = [
        lp
        for lp in prefs.locations
        if any(_has(loc, p) for p in lp.patterns)
        and (not lp.requires or any(_has(loc, r) for r in lp.requires))
    ]
    return max(hits, key=lambda lp: lp.weight) if hits else None


@dataclass
class FilterResult:
    passed: bool
    reason: str | None = None
    role: RolePref | None = None
    location: LocationPref | None = None
    job_type: str = "full_time"


def hard_filter(title: str, location: str | None, prefs: Preferences) -> FilterResult:
    role = match_role(title, prefs)
    if role is None:
        return FilterResult(False, "role_mismatch")
    excluded = next((k for k in prefs.exclude_title_any if _has(title, k)), None)
    if excluded:
        return FilterResult(False, f"excluded_title:{excluded}", role)
    loc = match_location(location, prefs)
    # Location sometimes appears only in the title, e.g. "(Singapore Based)".
    if loc is None:
        loc = match_location(title, prefs)
    if loc is None:
        return FilterResult(False, "location_mismatch", role)
    if loc.name.lower().startswith("remote"):
        blob = f"{title} {location or ''}"
        if any(_has(blob, r) for r in prefs.remote_exclude_regions):
            return FilterResult(False, "remote_region_excluded", role, loc)
    job_type = detect_job_type(title)
    if job_type not in prefs.job_types:
        return FilterResult(False, f"job_type_{job_type}", role, loc, job_type)
    if job_type == "full_time":
        bad = next((k for k in prefs.exclude_title_keywords if _has(title, k)), None)
        if bad:
            return FilterResult(False, f"seniority:{bad}", role, loc, job_type)
    return FilterResult(True, None, role, loc, job_type)


# ---------------------------------------------------------------- embeddings


@lru_cache(maxsize=1)
def _embedder():
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=EMBED_MODEL, cache_dir=os.environ.get("FASTEMBED_CACHE_PATH"))


def embed(texts: list[str]) -> np.ndarray:
    vecs = np.array(list(_embedder().embed(texts)), dtype=np.float32)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return vecs / np.clip(norms, 1e-9, None)


def _chunks(text: str, max_chars: int = 1200) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n(?=\s*[•\-\*])", text) if p.strip()]
    out, buf = [], ""
    for p in paras:
        if len(buf) + len(p) > max_chars and buf:
            out.append(buf)
            buf = ""
        buf = f"{buf}\n{p}".strip()
    if buf:
        out.append(buf)
    return out or [text[:max_chars]]


def embed_profile(cv_text: str, prefs: Preferences) -> np.ndarray:
    """CV embedding = normalised mean of chunk embeddings + target role titles."""
    role_line = "Target roles: " + ", ".join(r.name for r in prefs.roles)
    vecs = embed([role_line, *_chunks(cv_text)])
    mean = vecs.mean(axis=0)
    return mean / np.linalg.norm(mean)


def posting_text(title: str, company: str, location: str | None, description: str | None) -> str:
    desc = (description or "")[:2000]
    return f"{title} at {company} ({location or 'n/a'}). {desc}".strip()


def embedding_score(similarity: float) -> float:
    """Map bge cosine similarity (~0.5 unrelated .. ~0.9 strong) onto 0-100."""
    return float(np.clip((similarity - 0.5) / 0.4, 0, 1) * 100)


def combine(base: float, role: RolePref, loc: LocationPref, boost: float) -> float:
    return round(min(base * role.weight * loc.weight * boost, 100.0), 1)


# ---------------------------------------------------------------- LLM rerank

RERANK_SYSTEM = (
    "You are a precise career-matching assistant. Score how well each job fits the "
    "candidate (0-100) considering skills, experience level, domain and stated target "
    "roles. Be strict: 80+ only for strong fits. Respond with JSON only."
)


def build_rerank_prompt(cv_text: str, prefs: Preferences, postings: list[dict]) -> str:
    targets = ", ".join(f"{r.name} (priority weight {r.weight})" for r in prefs.roles)
    jobs = "\n".join(
        f"- id={p['id']} | {p['title']} | {p['company']} | {p['location']} | "
        f"{(p.get('description') or '')[:600]}"
        for p in postings
    )
    level = (
        f"\n\nTARGET LEVEL: {prefs.seniority}. Score roles above this level low."
        if prefs.seniority
        else ""
    )
    return (
        f"CANDIDATE CV:\n{cv_text[:4000]}\n\nTARGET ROLES: {targets}{level}\n\nJOBS:\n{jobs}\n\n"
        'Return {"results": [{"id": <int>, "score": <0-100>, '
        '"reason": "<max 25 words: why it fits or not>"}]} covering every job id.'
    )


def llm_rerank(
    cv_text: str,
    prefs: Preferences,
    postings: list[dict],
    *,
    base_url: str,
    api_key: str,
    model: str,
) -> dict[int, tuple[float, str]]:
    """Return {posting_id: (score, reason)}. Raises on failure; caller falls back."""
    from openai import OpenAI

    client = OpenAI(base_url=base_url, api_key=api_key, timeout=60, max_retries=1)
    resp = client.chat.completions.create(
        model=model,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": RERANK_SYSTEM},
            {"role": "user", "content": build_rerank_prompt(cv_text, prefs, postings)},
        ],
    )
    return parse_rerank_response(resp.choices[0].message.content or "")


def parse_rerank_response(content: str) -> dict[int, tuple[float, str]]:
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.M).strip()
    data = json.loads(content)
    out = {}
    for item in data.get("results", []):
        try:
            score = float(np.clip(float(item["score"]), 0, 100))
            out[int(item["id"])] = (score, str(item.get("reason", ""))[:300])
        except (KeyError, TypeError, ValueError):
            continue
    return out
