from datetime import date

from jobtracker.stages import derive_current_stage


def test_no_events_gives_none():
    assert derive_current_stage([]) is None


def test_latest_by_date_wins_even_if_logged_out_of_order():
    events = [
        ("applied", date(2026, 10, 1), 1),
        ("interview", date(2026, 10, 20), 2),
        ("recruiter_screen", date(2026, 10, 10), 3),  # logged late
    ]
    assert derive_current_stage(events) == "interview"


def test_same_day_uses_insertion_order():
    events = [("interview", date(2026, 10, 5), 1), ("rejected", date(2026, 10, 5), 2)]
    assert derive_current_stage(events) == "rejected"


def test_followup_does_not_change_stage():
    events = [("applied", date(2026, 10, 1), 1), ("followup_sent", date(2026, 10, 9), 2)]
    assert derive_current_stage(events) == "applied"
