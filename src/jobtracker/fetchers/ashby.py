"""Ashby public job-board API (no auth)."""

from __future__ import annotations

from datetime import datetime

import httpx

from jobtracker.fetchers.base import RawPosting

API = "https://api.ashbyhq.com/posting-api/job-board/{slug}"


def _location(job: dict) -> str | None:
    locs = [job.get("location")] + [
        s.get("location") for s in (job.get("secondaryLocations") or [])
    ]
    loc = "; ".join(x for x in locs if x) or None
    if job.get("isRemote") and "remote" not in (loc or "").lower():
        loc = f"Remote - {loc}" if loc else "Remote"
    return loc


def parse_jobs(payload: dict, company: str) -> list[RawPosting]:
    out = []
    for job in payload.get("jobs", []):
        if job.get("isListed") is False:
            continue
        published = job.get("publishedAt")
        out.append(
            RawPosting(
                source="ashby",
                external_id=str(job["id"]),
                company=company,
                title=(job.get("title") or "").strip(),
                location=_location(job),
                url=job.get("jobUrl"),
                description=(job.get("descriptionPlain") or "")[:8000],
                posted_at=datetime.fromisoformat(published) if published else None,
            )
        )
    return out


def fetch(slug: str, company: str, client: httpx.Client | None = None) -> list[RawPosting]:
    own = client is None
    client = client or httpx.Client(timeout=30)
    try:
        resp = client.get(API.format(slug=slug))
        resp.raise_for_status()
        return parse_jobs(resp.json(), company)
    finally:
        if own:
            client.close()
