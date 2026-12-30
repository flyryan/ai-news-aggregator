"""Tests for the day-of-week-aware source anomaly detector.

Why this detector exists
------------------------
arXiv silently returned zero papers on three consecutive Monday reports
(2026-06-22, 06-29, 07-06): research collected 8, 18, and 16 items against a
268-782 norm, and every one of those days published with
`collection_status.overall: "success"`. Failed runs never publish -- the
workflow reverts generated data on failure -- so committed history is
survivorship-biased and the status field is always green. Item counts are the
only real signal.

Why weekday-aware
-----------------
`agents/gatherers/research_gatherer.py:148-153` skips arXiv entirely on
Saturday/Sunday reports and runs a 3-day Sat-Mon catch-up on Mondays. Research
medians by report weekday are roughly Sat 19 / Sun 11 / Mon 374 / Tue 996. A
flat threshold treats every weekend as an outage: measured against the real
215-day history it fires 35 times, nearly all false. Keying the baseline to the
same report weekday yields 5 rows across 1,505 readings, and all 5 are real.

Stdlib-only, matching the repo's other tests:

  python3 -m unittest tests.source_anomaly_test -v
"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "web"


def _load_source_anomaly():
    """Import the module by path, bypassing the `agents` package __init__.

    `agents/__init__.py` imports llm_client, which imports httpx. This test runs
    in the dependency-light CI guard job where httpx is absent, and the detector
    itself is stdlib-only by design -- so load it directly rather than dragging
    in the whole package. Same spirit as extract_json_str_test.py, which parses
    agents/base.py with `ast` for the same reason.
    """
    spec = importlib.util.spec_from_file_location(
        "source_anomaly", REPO_ROOT / "agents" / "source_anomaly.py"
    )
    module = importlib.util.module_from_spec(spec)
    # Register before exec: @dataclass resolves field annotations through
    # sys.modules[cls.__module__], and blows up on None if the module is not
    # there yet.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_mod = _load_source_anomaly()
Anomaly = _mod.Anomaly
SourceReading = _mod.SourceReading
detect = _mod.detect
detect_for_date = _mod.detect_for_date
load_history = _mod.load_history
report_weekday = _mod.report_weekday
usual_counts = _mod.usual_counts

# Anomalies the detector MUST still find in the real committed history. This is
# a floor, not the full expected set -- see
# test_detections_outside_the_known_set_are_real_collapses.
#
# Three are the arXiv outage. The other two are one incident seen at two
# granularities: the 2026-04-10 social collapse (172 against a 593 same-weekday
# median) and the Twitter platform that caused it (165 against 580). Both are
# kept deliberately -- the category row says something is wrong, the platform
# row says which one, and suppressing the narrower signal to make the count
# prettier would throw away the more actionable half.
KNOWN_INCIDENTS = {
    ("2026-04-10", "social"),
    ("2026-04-10", "twitter"),
    ("2026-06-22", "research"),
    ("2026-06-29", "research"),
    ("2026-07-06", "research"),
}


def _steady(source, dates, count):
    return [SourceReading(d, source, count) for d in dates]


class ReportWeekdayTest(unittest.TestCase):
    def test_maps_iso_date_to_weekday_index(self):
        # 2026-07-27 is a Monday; 2026-07-25 a Saturday.
        self.assertEqual(0, report_weekday("2026-07-27"))
        self.assertEqual(5, report_weekday("2026-07-25"))

    def test_uses_the_report_date_not_the_coverage_date(self):
        # The coverage day is the day before, but the gatherer's skip/catch-up
        # logic branches on the REPORT date. Keying on coverage would shift every
        # baseline by one day and make Monday catch-ups look like Sundays.
        self.assertEqual(0, report_weekday("2026-06-22"))  # Monday report


class DetectTest(unittest.TestCase):
    def test_flags_a_collapse_against_the_same_weekday_baseline(self):
        mondays = [
            "2026-05-04", "2026-05-11", "2026-05-18", "2026-05-25",
            "2026-06-01", "2026-06-08", "2026-06-15",
        ]
        readings = _steady("research", mondays, 400)
        readings.append(SourceReading("2026-06-22", "research", 10))

        found = detect(readings)

        self.assertEqual(1, len(found), f"expected exactly one anomaly, got {found}")
        self.assertEqual("2026-06-22", found[0].date)
        self.assertEqual("research", found[0].source)
        self.assertEqual(10, found[0].count)
        self.assertAlmostEqual(400.0, found[0].baseline)

    def test_does_not_flag_a_low_but_normal_weekend(self):
        # Saturdays legitimately collect ~15 (arXiv skipped) while weekdays
        # collect ~500. A weekday-blind detector flags every Saturday.
        readings = []
        weekdays = ["2026-05-05", "2026-05-06", "2026-05-07", "2026-05-12",
                    "2026-05-13", "2026-05-14", "2026-05-19", "2026-05-20"]
        saturdays = ["2026-05-02", "2026-05-09", "2026-05-16", "2026-05-23",
                     "2026-05-30", "2026-06-06"]
        readings += _steady("research", weekdays, 500)
        readings += _steady("research", saturdays, 15)

        self.assertEqual([], detect(readings))

    def test_ignores_sources_whose_baseline_is_too_small_to_judge(self):
        # A source that normally returns 3 items dropping to 0 is noise, not signal.
        dates = ["2026-05-04", "2026-05-11", "2026-05-18", "2026-05-25",
                 "2026-06-01", "2026-06-08"]
        readings = _steady("tiny", dates, 3)
        readings.append(SourceReading("2026-06-15", "tiny", 0))

        self.assertEqual([], detect(readings))

    def test_flags_zero_from_a_small_but_alive_source(self):
        # Sunday research runs 8-20 items (all LessWrong) -- below min_baseline
        # by design, so ratio dips there are noise. But a literal ZERO from a
        # source that reliably produces something is an outage: research=0 on
        # 2026-08-09 (Sun, median 8.5) passed the old checker while the whole
        # category was dark behind a blocked Mullvad exit.
        sundays = ["2026-06-28", "2026-07-05", "2026-07-12", "2026-07-19",
                   "2026-07-26", "2026-08-02"]
        readings = _steady("research", sundays, 12)
        readings.append(SourceReading("2026-08-09", "research", 0))

        found = detect(readings)

        self.assertEqual(1, len(found), f"expected the zero to flag, got {found}")
        self.assertEqual(0, found[0].count)
        self.assertEqual("2026-08-09", found[0].date)

    def test_zero_floor_spares_the_tiniest_sources(self):
        # Bluesky's same-weekday medians sit at 6-7.5 and it zeroes ~monthly;
        # alerting on those would train the operator to ignore the detector.
        dates = ["2026-05-04", "2026-05-11", "2026-05-18", "2026-05-25",
                 "2026-06-01", "2026-06-08"]
        readings = _steady("bluesky", dates, 6)
        readings.append(SourceReading("2026-06-15", "bluesky", 0))

        self.assertEqual([], detect(readings))

    def test_needs_enough_history_before_judging(self):
        # With only two prior samples there is no trustworthy baseline yet.
        readings = [
            SourceReading("2026-06-08", "research", 400),
            SourceReading("2026-06-15", "research", 400),
            SourceReading("2026-06-22", "research", 5),
        ]
        self.assertEqual([], detect(readings))

    def test_ratio_threshold_is_a_boundary_not_a_cliff(self):
        dates = ["2026-05-04", "2026-05-11", "2026-05-18", "2026-05-25",
                 "2026-06-01", "2026-06-08"]
        # 40% of baseline survives; 30% does not.
        ok = _steady("research", dates, 100) + [SourceReading("2026-06-15", "research", 40)]
        bad = _steady("research", dates, 100) + [SourceReading("2026-06-15", "research", 30)]

        self.assertEqual([], detect(ok))
        self.assertEqual(1, len(detect(bad)))

    def test_detect_for_date_scopes_to_one_day(self):
        mondays = ["2026-05-04", "2026-05-11", "2026-05-18", "2026-05-25",
                   "2026-06-01", "2026-06-08"]
        readings = _steady("research", mondays, 400)
        readings.append(SourceReading("2026-06-15", "research", 5))
        readings.append(SourceReading("2026-06-22", "research", 5))

        found = detect_for_date(readings, "2026-06-22")

        self.assertEqual(1, len(found))
        self.assertEqual("2026-06-22", found[0].date)

    def test_anomaly_describes_itself_for_a_human(self):
        a = Anomaly(
            date="2026-06-22", source="research", count=8,
            baseline=477.0, weekday="Mon", ratio=8 / 477.0,
        )
        text = a.describe()
        self.assertIn("research", text)
        self.assertIn("8", text)
        self.assertIn("477", text)
        self.assertIn("Mon", text)


class RealHistoryRegressionTest(unittest.TestCase):
    """Pin the detector against the actual committed history.

    This is the test that matters: it asserts the signal-to-noise measured
    during design survives future tuning. Two halves — it still finds every
    known real incident, and everything it reports beyond them is a genuine
    collapse rather than a mild dip.

    It does not freeze the exact result set. History grows daily and outages
    recur, so a frozen set turns every real incident into a red build whose
    only fix is to bless the row — which is indistinguishable from deleting the
    alert. (2026-08-08 research, 3 items against a Saturday norm of 12-26, was
    the first to hit this.)
    """

    @classmethod
    def setUpClass(cls):
        cls.readings = load_history(WEB_DIR)

    def test_history_loads(self):
        self.assertGreater(
            len(self.readings), 500,
            "expected hundreds of source-readings across the published history; "
            "if this is near zero, load_history is not finding web/data/*/summary.json",
        )

    def test_finds_the_known_incidents(self):
        found = {(a.date, a.source) for a in detect(self.readings)}

        missed = KNOWN_INCIDENTS - found
        self.assertEqual(
            set(), missed,
            f"detector missed known real incidents: {sorted(missed)}. The arXiv "
            "outage ran three weeks unnoticed; a detector that cannot see it in "
            "hindsight will not catch the next one.",
        )

    def test_detections_outside_the_known_set_are_real_collapses(self):
        """New rows are expected — history grows and outages recur.

        This deliberately does NOT pin the exact set. An earlier version did, so
        every genuine new incident failed CI as a "false positive" and the only
        way to green the build was to bless the row, which is the same gesture as
        deleting the alert. Instead, hold the property that matters: anything the
        detector reports must be a real collapse against its own weekday
        baseline, not a mild dip. Noise volume is covered by
        test_alert_volume_stays_low.
        """
        extra = [a for a in detect(self.readings) if (a.date, a.source) not in KNOWN_INCIDENTS]

        for a in extra:
            with self.subTest(date=a.date, source=a.source):
                self.assertLess(
                    a.ratio, 0.5,
                    f"{a.describe()} — reported at {a.ratio:.0%} of its {a.weekday} "
                    "baseline. Anything that mild is noise, and noise trains the "
                    "operator to ignore the detector.",
                )

    def test_alert_volume_stays_low(self):
        # check_source_anomalies sends one notification for a report date,
        # including both the social and Twitter rows when Twitter goes down.
        # Keep checking each individual detection in the tests above.
        alert_dates = {a.date for a in detect(self.readings)}
        dates = {r.date for r in self.readings}
        per_month = len(alert_dates) / max(len(dates), 1) * 30
        self.assertLess(
            per_month, 2.0,
            f"{per_month:.2f} alert days/month is too noisy to act on",
        )


class UsualCountsTest(unittest.TestCase):
    """The admin panel shows this number beside each count."""

    def test_it_is_the_baseline_that_detect_measures_against(self):
        readings = load_history(WEB_DIR)
        usual, anomalies = usual_counts(readings), detect(readings)
        self.assertTrue(anomalies)
        for a in anomalies:
            self.assertEqual(a.baseline, usual[a.source, a.date], f"{a.date} {a.source}")

    def test_too_little_history_has_no_usual_count(self):
        readings = _steady("news", ["2026-05-04", "2026-05-11", "2026-05-18", "2026-05-25",
                                    "2026-06-01"], 70)
        self.assertEqual({("news", "2026-06-01"): 70.0}, usual_counts(readings))

    def test_an_expected_gap_has_a_usual_count_and_is_never_part_of_one(self):
        readings = _steady("research", ["2026-11-30", "2026-12-07", "2026-12-14", "2026-12-21"], 700)
        readings.append(SourceReading("2026-12-28", "research", 24, expected_low=True))
        readings.append(SourceReading("2027-01-04", "research", 650))
        usual = usual_counts(readings)
        self.assertEqual(700.0, usual["research", "2026-12-28"])
        self.assertEqual(700.0, usual["research", "2027-01-04"])


class ExpectedGapTests(unittest.TestCase):
    """2026-12-28: an arXiv holiday fired a "Degraded source" alert."""

    MONDAYS = ["2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]

    def _history(self, holiday_row, after=None):
        rows = {d: {"name": "research", "count": c} for d, c in zip(self.MONDAYS, (700, 700, 700, 500, 500))}
        rows["2026-12-28"] = {"name": "research", **holiday_row}
        if after is not None:
            rows["2027-01-11"] = {"name": "research", "count": after}
        with tempfile.TemporaryDirectory() as web:
            for day, row in rows.items():
                d = Path(web) / "data" / day
                d.mkdir(parents=True)
                (d / "summary.json").write_text(json.dumps({"collection_status": {"sources": [row]}}))
            return load_history(Path(web))

    def test_expected_gap_is_not_an_anomaly(self):
        readings = self._history({"count": 24, "expected_gap": "arxiv_holiday"})
        self.assertEqual([], detect_for_date(readings, "2026-12-28"))
        self.assertIn(24, [r.count for r in readings], "the day must still show in the history")

    def test_same_count_without_the_marker_still_alerts(self):
        self.assertEqual(1, len(detect_for_date(self._history({"count": 24}), "2026-12-28")))

    def test_zero_items_still_alerts_even_on_a_holiday(self):
        """arXiv explains missing papers, not a dead LessWrong and blogs too."""
        readings = self._history({"count": 0, "expected_gap": "arxiv_holiday"})
        self.assertEqual(1, len(detect_for_date(readings, "2026-12-28")))

    def test_expected_gap_stays_out_of_later_baselines(self):
        readings = self._history({"count": 24, "expected_gap": "arxiv_holiday"}, after=100)
        found = detect_for_date(readings, "2027-01-11")
        self.assertEqual([700.0], [a.baseline for a in found])


if __name__ == "__main__":
    unittest.main()
