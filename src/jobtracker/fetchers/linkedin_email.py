"""LinkedIn job-alert emails via the Gmail API (read-only).

LinkedIn sends job alerts to your inbox; we parse those emails instead of
scraping LinkedIn (which violates its ToS). The plain-text part is the most
stable format; HTML parsing is a fallback.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterable

from bs4 import BeautifulSoup

from jobtracker.config import Settings, get_settings
from jobtracker.fetchers.base import RawPosting

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
TOKEN_URI = "https://oauth2.googleapis.com/token"
JOB_ID_RE = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)")
NOISE = {
    "view job",
    "apply",
    "easy apply",
    "see all jobs",
    "promoted",
    "actively recruiting",
    "be an early applicant",
    "your job alert",
    "new",
    "save",
    "view",
    "jobs similar",
}


def _canonical_url(job_id: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{job_id}/"


def _is_noise(line: str) -> bool:
    low = line.lower().strip(" :·-")
    if not low or low in NOISE:
        return True
    if low.startswith(("view job", "http", "this company is", "apply with", "unsubscribe")):
        return True
    # Social-proof lines: "17 company alumni", "1 company alum", "3,751 school alumni",
    # "2 connections", "25 applicants"
    if re.fullmatch(
        r"[\d,]+\+?\s+(company\s+|school\s+)?(alum|alumni|connections?|applicants?)\b.*", low
    ):
        return True
    if low in {"fast growing", "top applicant", "in your network", "hiring now"}:
        return True
    if re.search(r"\b(school alumni|connection works here|connections work here)\b", low):
        return True
    return False


def _split_company_location(lines: list[str]) -> tuple[str | None, str | None]:
    for line in lines:
        if " · " in line:
            company, _, location = line.partition(" · ")
            return company.strip(), location.strip()
    company = lines[0] if lines else None
    location = lines[1] if len(lines) > 1 else None
    return company, location


def _parse_block(lines: list[str]) -> tuple[str, str, str | None] | None:
    """Pick (title, company, location) from the lines preceding a job link.

    Anchors on the end of the block so headers/intro text above are ignored.
    Layouts seen: [title, "Company · Location"] or [title, company, location].
    """
    lines = [ln for ln in lines if not _is_noise(ln)]
    for i in range(len(lines) - 1, 0, -1):
        if " · " in lines[i]:
            company, _, location = lines[i].partition(" · ")
            return lines[i - 1], company.strip(), location.strip() or None
    if len(lines) >= 3:
        return lines[-3], lines[-2], lines[-1]
    if len(lines) == 2:
        return lines[0], lines[1], None
    return None


def parse_plaintext(text: str) -> list[RawPosting]:
    """Each job block ends with a 'View job: <url>' line; header lines precede it."""
    postings: dict[str, RawPosting] = {}
    block: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        m = JOB_ID_RE.search(line)
        if m:
            job_id = m.group(1)
            parsed = _parse_block(block)
            if parsed and job_id not in postings:
                title, company, location = parsed
                postings[job_id] = RawPosting(
                    source="linkedin_email",
                    external_id=job_id,
                    company=company,
                    title=title,
                    location=location,
                    url=_canonical_url(job_id),
                )
            block = []
        elif line.startswith("---"):
            block = []
        elif line:
            block.append(line)
    return list(postings.values())


def parse_html(html: str) -> list[RawPosting]:
    soup = BeautifulSoup(html, "html.parser")
    postings: dict[str, RawPosting] = {}
    for a in soup.find_all("a", href=JOB_ID_RE):
        job_id = JOB_ID_RE.search(a["href"]).group(1)
        title = a.get_text(" ", strip=True)
        if job_id in postings or not title or _is_noise(title):
            continue
        # Walk up to the job card and read the text lines after the title.
        container = a
        for _ in range(4):
            if container.parent is None:
                break
            container = container.parent
            texts = [t.strip() for t in container.stripped_strings]
            if len(texts) >= 2:
                break
        texts = [t for t in container.stripped_strings if not _is_noise(t)]
        after = texts[texts.index(title) + 1 :] if title in texts else texts[1:]
        company, location = _split_company_location(after[:3])
        if company:
            postings[job_id] = RawPosting(
                source="linkedin_email",
                external_id=job_id,
                company=company,
                title=title,
                location=location,
                url=_canonical_url(job_id),
            )
    return list(postings.values())


def parse_message(plain: str | None, html: str | None) -> list[RawPosting]:
    results = parse_plaintext(plain) if plain else []
    if not results and html:
        results = parse_html(html)
    return results


# ---------------------------------------------------------------- Gmail API


def _walk_parts(payload: dict) -> Iterable[dict]:
    yield payload
    for part in payload.get("parts", []) or []:
        yield from _walk_parts(part)


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def extract_bodies(message: dict) -> tuple[str | None, str | None]:
    plain = html = None
    for part in _walk_parts(message.get("payload", {})):
        data = (part.get("body") or {}).get("data")
        if not data:
            continue
        mime = part.get("mimeType", "")
        if mime == "text/plain" and plain is None:
            plain = _decode(data)
        elif mime == "text/html" and html is None:
            html = _decode(data)
    return plain, html


def gmail_service(settings: Settings | None = None):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    s = settings or get_settings()
    if not (s.gmail_client_id and s.gmail_client_secret and s.gmail_refresh_token):
        raise RuntimeError("Gmail not configured (GMAIL_CLIENT_ID/SECRET/REFRESH_TOKEN)")
    creds = Credentials(
        None,
        refresh_token=s.gmail_refresh_token,
        token_uri=TOKEN_URI,
        client_id=s.gmail_client_id,
        client_secret=s.gmail_client_secret,
        scopes=SCOPES,
    )
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def fetch(settings: Settings | None = None, max_messages: int = 50) -> list[RawPosting]:
    s = settings or get_settings()
    svc = gmail_service(s)
    resp = svc.users().messages().list(userId="me", q=s.gmail_query, maxResults=max_messages)
    msgs = resp.execute().get("messages", [])
    postings: dict[str, RawPosting] = {}
    for ref in msgs:
        msg = svc.users().messages().get(userId="me", id=ref["id"], format="full").execute()
        plain, html = extract_bodies(msg)
        for p in parse_message(plain, html):
            postings.setdefault(p.external_id, p)
    return list(postings.values())


def run_oauth_flow(client_id: str, client_secret: str) -> str:
    """Interactive one-time consent; returns a refresh token."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_config(
        {
            "installed": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": TOKEN_URI,
                "redirect_uris": ["http://localhost"],
            }
        },
        SCOPES,
    )
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    if not creds.refresh_token:
        raise RuntimeError("No refresh token returned; revoke app access and retry.")
    return creds.refresh_token
