"""Best-effort LinkedIn job description fetch (public guest page, no login).

LinkedIn job-alert emails contain only title/company/location. This module fetches
the description from LinkedIn's public guest job page for postings that already
passed the hard filters. It is deliberately slow and low-volume, stops on rate
limiting, and is OFF by default (`linkedin_descriptions: true` in
config/companies.yaml or LINKEDIN_DESCRIPTIONS=1 to enable).

Note: automated access to LinkedIn is against its User Agreement. No account or
login is used; use at your own discretion.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field

import httpx
from bs4 import BeautifulSoup

URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


class RateLimited(Exception):
    pass


@dataclass
class JobPage:
    description: str
    criteria: dict[str, str] = field(default_factory=dict)

    @property
    def seniority(self) -> str | None:
        return self.criteria.get("seniority level")

    @property
    def employment_type(self) -> str | None:
        return self.criteria.get("employment type")


def parse_page(html: str) -> JobPage | None:
    soup = BeautifulSoup(html, "html.parser")
    markup = soup.select_one(".show-more-less-html__markup") or soup.select_one(
        ".description__text"
    )
    if markup is None:
        return None
    for br in markup.find_all("br"):
        br.replace_with("\n")
    text = markup.get_text("\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if len(text) < 50:
        return None
    criteria = {}
    for li in soup.select(".description__job-criteria-item"):
        k = li.select_one(".description__job-criteria-subheader")
        v = li.select_one(".description__job-criteria-text")
        if k and v:
            criteria[k.get_text(strip=True).lower()] = v.get_text(strip=True)
    return JobPage(description=text[:8000], criteria=criteria)


def fetch_page(job_id: str, client: httpx.Client) -> JobPage | None:
    resp = client.get(URL.format(job_id=job_id), headers=HEADERS)
    if resp.status_code in (429, 999):
        raise RateLimited(f"HTTP {resp.status_code}")
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return parse_page(resp.text)


def polite_sleep(base: float = 4.0, jitter: float = 2.0) -> None:
    time.sleep(base + random.uniform(0, jitter))
