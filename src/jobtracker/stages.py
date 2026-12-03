"""Pipeline stages and event types, plus current-stage derivation."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from enum import StrEnum


class EventType(StrEnum):
    saved = "saved"
    applied = "applied"
    recruiter_screen = "recruiter_screen"
    assessment = "assessment"
    interview = "interview"
    offer = "offer"
    rejected = "rejected"
    withdrawn = "withdrawn"
    ghosted = "ghosted"
    followup_sent = "followup_sent"


class Source(StrEnum):
    referral = "referral"
    linkedin = "linkedin"
    careers_page = "careers_page"
    job_board = "job_board"
    recruiter = "recruiter"
    discovered = "discovered"
    other = "other"


# Progression order for stage-changing events. followup_sent is not a stage.
STAGE_ORDER: dict[str, int] = {
    "saved": 0,
    "applied": 1,
    "recruiter_screen": 2,
    "assessment": 3,
    "interview": 4,
    "offer": 5,
}
TERMINAL = {"rejected", "withdrawn", "ghosted"}
NON_STAGE = {"followup_sent"}


def derive_current_stage(events: Iterable[tuple[str, date, int]]) -> str | None:
    """Return the current stage from (event_type, event_date, id) tuples.

    Latest stage-changing event wins (by date, then insertion id), so events
    logged out of order still produce the right stage. Follow-ups are ignored.
    """
    stage_events = [e for e in events if e[0] not in NON_STAGE]
    if not stage_events:
        return None
    latest = max(stage_events, key=lambda e: (e[1], e[2]))
    return latest[0]
