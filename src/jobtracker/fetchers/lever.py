"""Lever public postings API (no auth)."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx

from jobtracker.fetchers.base import RawPosting

API = "https://api.lever.co/v0/postings/{slug}?mode=json"


def _location(job: dict) -> str | None:
    cats = job.get("categories") or {}
    locs = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
    loc = "; ".join(locs) or None
    if (job.get("workplaceType") or "").lower() == "remote":
        loc = f"Remote - {loc}" if loc else "Remote"
    return loc


def parse_jobs(payload: list, company: str) -> list[RawPosting]:
    out = []
    for job in payload:
        created = job.get("createdAt")
        out.append(
            RawPosting(
                source="lever",
                external_id=str(job["id"]),
                company=company,
                title=(job.get("text") or "").strip(),
                location=_location(job),
                url=job.get("hostedUrl"),
                description=(job.get("descriptionPlain") or "")[:8000],
                posted_at=datetime.fromtimestamp(created / 1000, UTC) if created else None,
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
