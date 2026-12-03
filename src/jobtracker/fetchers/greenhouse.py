"""Greenhouse public job-board API (no auth, ToS-friendly)."""

from __future__ import annotations

from datetime import datetime

import httpx

from jobtracker.fetchers.base import RawPosting, html_to_text

API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"


def parse_jobs(payload: dict, company: str) -> list[RawPosting]:
    out = []
    for job in payload.get("jobs", []):
        posted = job.get("first_published") or job.get("updated_at")
        out.append(
            RawPosting(
                source="greenhouse",
                external_id=str(job["id"]),
                company=company,
                title=job.get("title", "").strip(),
                location=(job.get("location") or {}).get("name"),
                url=job.get("absolute_url"),
                description=html_to_text(job.get("content"))[:8000],
                posted_at=datetime.fromisoformat(posted) if posted else None,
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
