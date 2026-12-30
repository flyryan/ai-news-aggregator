"""Detect a source that has silently stopped producing items.

The pipeline can succeed, publish, and report `collection_status.overall:
"success"` while a source returns nothing. That is not hypothetical: arXiv
returned zero papers on three consecutive Monday reports (2026-06-22, 06-29,
07-06) and the regression ran three weeks before anyone noticed. Only
successful runs are ever committed -- the workflow reverts generated data on
failure -- so the published status field is always green and item counts are
the only honest signal.

Baselines key on the REPORT date's weekday, matching
`agents/gatherers/research_gatherer.py:148-153`: Saturday and Sunday reports
skip arXiv entirely, and Monday runs a 3-day Sat-Mon catch-up. Research volume
by report weekday runs roughly Sat 19 / Sun 11 / Mon 374 / Tue 996, so a flat
threshold reads every weekend as an outage -- measured against the real
215-day history it fires 35 times, nearly all false. Same-weekday baselines
fire 5 times, and all five are real.

Stdlib only: this runs in the dependency-light CI guard job and inside the
admin service.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date as _date
from pathlib import Path
from typing import Iterable, Sequence

__all__ = [
    "SourceReading",
    "Anomaly",
    "load_history",
    "readings_of",
    "usual_counts",
    "report_weekday",
    "detect",
    "detect_for_date",
    "DEFAULT_WINDOW",
    "DEFAULT_MIN_BASELINE",
    "DEFAULT_RATIO",
    "DEFAULT_ZERO_FLOOR",
]

# How many prior same-weekday samples form the baseline. Six is about six weeks
# of history for a given weekday -- long enough to be stable, short enough to
# follow a genuine change in volume rather than fighting it.
DEFAULT_WINDOW = 6

# Below this, a source's normal volume is too small for a ratio to mean
# anything: 3 items dropping to 0 is noise.
DEFAULT_MIN_BASELINE = 25

# Fraction of baseline below which a reading is anomalous. 0.35 was chosen
# against the real history: it catches every known incident while admitting
# no false positives.
DEFAULT_RATIO = 0.35

# A literal zero is a different signal than a ratio dip: a source that
# reliably produces SOMETHING producing NOTHING is an outage regardless of how
# small its normal volume is. Sunday research runs 8-20 items (all LessWrong),
# which the min_baseline floor above deliberately ignores -- so research=0 on
# 2026-08-09 sailed through the checker while the whole category was dark.
# Flag zero whenever the same-weekday median shows the source is alive.
#
# 8, measured against the full history: catches the 2026-08-09 collapse
# (median 8.5) and every equivalent historical research-dark day, while
# ignoring Bluesky's habit of zeroing on days whose median is 6-7.5 -- those
# recur ~monthly and would train the operator to ignore the alert. Total
# volume with this floor is 1.72 alerts/month against the 2.0 budget.
DEFAULT_ZERO_FLOOR = 8

# A new source is not judged before it has this many same-weekday samples.
_MIN_SAMPLES = 4

_WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@dataclass(frozen=True)
class SourceReading:
    """One source's item count for one published report date."""

    date: str
    source: str
    count: int
    # The publisher scheduled this gap (an arXiv holiday). Kept in the history, but
    # neither alerted on nor allowed to drag down later baselines.
    expected_low: bool = False


@dataclass(frozen=True)
class Anomaly:
    """A reading that fell far below its same-weekday baseline."""

    date: str
    source: str
    count: int
    baseline: float
    weekday: str
    ratio: float

    def describe(self) -> str:
        return (
            f"{self.source} collected {self.count} items on {self.date} ({self.weekday}), "
            f"against a same-weekday median of {self.baseline:.0f} "
            f"({self.ratio * 100:.0f}% of normal)"
        )


def report_weekday(date_str: str) -> int:
    """Weekday index of the REPORT date. 0=Monday .. 6=Sunday.

    Deliberately the report date, not the coverage date: the gatherers' skip
    and catch-up logic branches on the report date, so baselines must be
    grouped the same way or Monday catch-ups get compared against Sundays.
    """
    year, month, day = (int(part) for part in date_str.split("-"))
    return _date(year, month, day).weekday()


def load_history(web_dir: Path) -> list[SourceReading]:
    """Read every published day's per-source item counts.

    Reads `collection_status.sources` and `.social_platforms` from
    `web/data/<date>/summary.json`. Days missing the block, or unparseable, are
    skipped -- a malformed old file should not blind the detector to the rest.
    """
    readings: list[SourceReading] = []
    data_dir = Path(web_dir) / "data"
    if not data_dir.is_dir():
        return readings

    for summary_path in sorted(data_dir.glob("*/summary.json")):
        report_date = summary_path.parent.name
        try:
            payload = json.loads(summary_path.read_text())
        except (OSError, json.JSONDecodeError):
            continue

        readings.extend(readings_of(report_date, payload))

    return readings


def readings_of(report_date: str, summary: dict) -> list[SourceReading]:
    """The per-source item counts in one day's parsed summary.json."""
    readings: list[SourceReading] = []
    status = summary.get("collection_status")
    if not isinstance(status, dict):
        return readings

    # Treat top-level sources and individual social platforms alike: a
    # single dead platform (Bluesky, say) is exactly the kind of partial
    # failure the aggregate count hides.
    for key in ("sources", "social_platforms"):
        for entry in status.get(key) or []:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            count = entry.get("count")
            if not name or not isinstance(count, int):
                continue
            # arXiv's holiday explains missing papers, not a research category
            # that is empty altogether, so zero is never expected.
            expected_low = bool(entry.get("expected_gap")) and count > 0
            readings.append(SourceReading(report_date, str(name), count, expected_low))

    return readings


def _baselines(
    readings: Sequence[SourceReading],
) -> dict[tuple[str, int], list[tuple[str, int]]]:
    """Group readings by (source, report weekday), chronologically."""
    grouped: dict[tuple[str, int], list[tuple[str, int]]] = defaultdict(list)
    for reading in sorted(readings, key=lambda r: r.date):
        if reading.expected_low:
            continue
        try:
            weekday = report_weekday(reading.date)
        except (ValueError, IndexError):
            continue  # not a YYYY-MM-DD directory
        grouped[(reading.source, weekday)].append((reading.date, reading.count))
    return grouped


def _usual(earlier: Sequence[int]) -> float | None:
    """Median of the earlier same-weekday counts, or None with too few of them."""
    return statistics.median(earlier) if len(earlier) >= _MIN_SAMPLES else None


def usual_counts(
    readings: Iterable[SourceReading], *, window: int = DEFAULT_WINDOW
) -> dict[tuple[str, str], float]:
    """What each (source, date) is measured against: the baseline of `detect`.

    Expected gaps have one too, although they are never part of one. A reading
    with too little history is absent.
    """
    readings = list(readings)
    grouped = _baselines(readings)
    usual: dict[tuple[str, str], float] = {}
    for reading in readings:
        try:
            series = grouped.get((reading.source, report_weekday(reading.date)), [])
        except (ValueError, IndexError):
            continue  # not a YYYY-MM-DD directory
        baseline = _usual([count for date, count in series if date < reading.date][-window:])
        if baseline is not None:
            usual[reading.source, reading.date] = float(baseline)
    return usual


def detect(
    readings: Iterable[SourceReading],
    *,
    window: int = DEFAULT_WINDOW,
    min_baseline: int = DEFAULT_MIN_BASELINE,
    ratio_threshold: float = DEFAULT_RATIO,
    zero_floor: int = DEFAULT_ZERO_FLOOR,
) -> list[Anomaly]:
    """Find every reading that collapsed against its same-weekday baseline.

    A reading is anomalous when it has at least four prior same-weekday
    samples and either:

    * their median is at least `min_baseline` and the reading is below
      `ratio_threshold` of it (a partial collapse of a high-volume source), or
    * the reading is exactly zero and the median is at least `zero_floor`
      (total silence from a source that is normally alive -- low-volume days
      like Sunday research sit below `min_baseline` on purpose, but zero from
      them is still an outage).

    The four-sample floor keeps a new source from alarming before it has a
    history.
    """
    grouped = _baselines(list(readings))
    anomalies: list[Anomaly] = []

    for (source, weekday), series in grouped.items():
        for index, (date_str, count) in enumerate(series):
            prior = [c for _, c in series[max(0, index - window):index]]
            baseline = _usual(prior)
            if baseline is None:
                continue

            ratio_hit = baseline >= min_baseline and count < baseline * ratio_threshold
            zero_hit = count == 0 and baseline >= zero_floor
            if ratio_hit or zero_hit:
                anomalies.append(
                    Anomaly(
                        date=date_str,
                        source=source,
                        count=count,
                        baseline=float(baseline),
                        weekday=_WEEKDAY_NAMES[weekday],
                        ratio=count / baseline if baseline else 0.0,
                    )
                )

    return sorted(anomalies, key=lambda a: (a.date, a.source))


def detect_for_date(
    readings: Iterable[SourceReading],
    target_date: str,
    **kwargs,
) -> list[Anomaly]:
    """Anomalies for one report date, using all earlier readings as history."""
    material = [r for r in readings if r.date <= target_date]
    return [a for a in detect(material, **kwargs) if a.date == target_date]
