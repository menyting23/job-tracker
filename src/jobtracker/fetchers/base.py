from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime

from bs4 import BeautifulSoup


@dataclass
class RawPosting:
    source: str
    external_id: str
    company: str
    title: str
    location: str | None = None
    url: str | None = None
    description: str | None = None
    posted_at: datetime | None = None


def html_to_text(raw: str | None) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(html.unescape(raw), "html.parser").get_text(" ")
    return re.sub(r"\s+", " ", text).strip()
