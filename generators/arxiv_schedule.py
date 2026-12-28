"""arXiv's announcement calendar: which report carries which submissions.

arXiv announces at 20:00 ET, Sunday to Thursday, so a batch reaches us in the next
morning's report. Submissions close at 14:00 ET on weekdays:

    Report   Submitted (ET)
    Mon      Thu 14:00 - Fri 14:00
    Tue      Fri 14:00 - Mon 14:00   (the weekend; usually the largest)
    Wed-Fri  the 24 hours to 14:00 the day before
    Sat-Sun  nothing is announced

On a holiday arXiv holds the batch that would have closed that day, so the next
weekday's report has no papers and the one after it carries both batches. The
calendar says a gap is *expected*, not that it happened: Thanksgiving 2026 was
listed and papers arrived anyway. Callers must check what was really collected.

Source for schedule and holidays: https://info.arxiv.org/help/availability.html
Stdlib only.
"""

from datetime import date, datetime, time, timedelta
from typing import Optional, Tuple

# Add each new year when arXiv publishes it. An uncovered year is safe but noisy:
# a holiday is then reported as a partial collection, as any zero-paper day is.
ARXIV_HOLIDAYS = frozenset(date.fromisoformat(d) for d in (
    '2026-01-01', '2026-01-19', '2026-06-19', '2026-07-03', '2026-09-07',
    '2026-10-12', '2026-11-11', '2026-11-26', '2026-12-25',
    '2027-01-01', '2027-01-18', '2027-02-15', '2027-05-31', '2027-06-18',
    '2027-07-05', '2027-09-06', '2027-10-11', '2027-11-11', '2027-11-25',
    '2027-12-24', '2027-12-31',
))

# `collection_status[...]['expected_gap']` value for a confirmed holiday gap.
HOLIDAY_GAP = 'arxiv_holiday'

SUBMISSION_CUTOFF = time(14, 0)


def _step_weekday(day: date, step: int) -> date:
    day += timedelta(days=step)
    while day.weekday() >= 5:
        day += timedelta(days=step)
    return day


def previous_weekday(day: date) -> date:
    return _step_weekday(day, -1)


def next_weekday(day: date) -> date:
    return _step_weekday(day, 1)


def calendar_covers(report_date: str) -> bool:
    """Whether the holiday list includes this report's year."""
    return date.fromisoformat(report_date).year in {d.year for d in ARXIV_HOLIDAYS}


def holiday_before(report_date: str) -> Optional[date]:
    """The arXiv holiday expected to leave this weekday report without papers."""
    day = date.fromisoformat(report_date)
    if day.weekday() >= 5:
        return None
    closing_day = previous_weekday(day)
    return closing_day if closing_day in ARXIV_HOLIDAYS else None


def submission_window(report_date: str, previous_held: bool = False) -> Tuple[datetime, datetime]:
    """Start and end (Eastern, naive) of the submissions in a weekday report.

    ``previous_held``: the previous weekday's batch was held over into this one.
    """
    end = previous_weekday(date.fromisoformat(report_date))
    start = previous_weekday(end)
    if previous_held:
        start = previous_weekday(start)
    return datetime.combine(start, SUBMISSION_CUTOFF), datetime.combine(end, SUBMISSION_CUTOFF)
