"""What the panel says about published days, replayed from real ones.

tests/fixtures/first_reports holds the reports as they were first published on
2026-12-29 and 2026-12-30, when SocialData's balance was empty. Both days were
run again later, so web/data no longer shows what happened. Only the texts and
items were cut from them.

  python3 -m unittest tests.admin_reports_test -v
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from admin_service.reports import Reports

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "web" / "data"
FIRST = ROOT / "tests" / "fixtures" / "first_reports"


class ReportsCase(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.repo / "web" / "data"
        self.data.mkdir(parents=True)
        self.reports = Reports(self.repo)

    def publish_real_days(self, until):
        for day in DATA.iterdir():
            if (day / "summary.json").is_file() and day.name <= until:
                (self.data / day.name).symlink_to(day)

    def publish_first(self, date):
        day = self.data / date
        if day.is_symlink():
            day.unlink()
        shutil.copytree(FIRST / date, day)

    def publish(self, date, sources=(), platforms=(), **fields):
        """A small valid report. Each source is (name, count) or a full row."""
        def row(entry):
            if isinstance(entry, dict):
                return entry
            return {"name": entry[0], "status": "success", "count": entry[1], "error": None}

        rows = [row(entry) for entry in sources]
        if not any(r["name"] == "reddit" for r in rows):
            rows.append(row(("reddit", 5)))  # no report is valid without it
        day = self.data / date
        day.mkdir(exist_ok=True)
        (day / "summary.json").write_text(json.dumps({
            "date": date,
            "executive_summary": "x" * 500,
            "top_topics": [{"name": "a"}, {"name": "b"}, {"name": "c"}],
            "categories": {name: {"count": 5, "category_summary": "y" * 200}
                           for name in ("news", "research", "social", "reddit")},
            "total_items_analyzed": 20,
            "generated_at": f"{date}T03:14:21.123",
            "collection_status": {"sources": rows,
                                  "social_platforms": [row(e) for e in platforms]},
            **fields,
        }))

    def sources(self, date):
        day = self.reports.day(date)
        return {part["name"]: part for category in day["categories"] for part in category["parts"]}


class RealDaysTest(ReportsCase):
    def test_the_first_december_30_report_shows_that_twitter_failed(self):
        self.publish_real_days("2026-12-28")
        self.publish_first("2026-12-29")
        self.publish_first("2026-12-30")
        day = self.reports.day("2026-12-30")

        self.assertEqual("bad", day["level"])
        self.assertEqual(["Twitter is missing"], day["problems"])
        self.assertEqual("2026-12-30T03:14:21-05:00", day["published_at"])
        self.assertEqual(1377, day["items"])
        columns = [(c["label"], c["count"], c["status"]) for c in day["categories"]]
        self.assertEqual([("News", 48, "ok"), ("Research", 599, "ok"),
                          ("Social", 4, "failed"), ("Reddit", 733, "ok")], columns)
        parts = self.sources("2026-12-30")
        self.assertEqual("failed", parts["twitter"]["status"])
        self.assertTrue(parts["twitter"]["no_credit"])
        self.assertIn("SocialData refused all 169 Twitter accounts because its balance was empty.",
                      parts["twitter"]["reasons"])
        self.assertEqual("ok", parts["bluesky"]["status"])
        # Two posts are Mastodon's usual Wednesday, so none is no outage.
        self.assertEqual((0, "ok"), (parts["mastodon"]["count"], parts["mastodon"]["status"]))

    def test_twelve_posts_on_december_29_are_far_below_usual(self):
        self.publish_real_days("2026-12-28")
        self.publish_first("2026-12-29")
        twitter = self.sources("2026-12-29")["twitter"]
        self.assertEqual((12, "low"), (twitter["count"], twitter["status"]))
        self.assertEqual([
            "SocialData refused 166 of 169 Twitter accounts because its balance was empty.",
            f"Tuesdays usually bring about {twitter['usual']:,}.",
        ], twitter["reasons"])

    def test_december_28_has_two_unreachable_feeds_an_expected_gap_and_no_failure(self):
        self.publish_real_days("2026-12-28")
        day = self.reports.day("2026-12-28")
        research = self.sources("2026-12-28")["research"]
        self.assertEqual(("good", []), (day["level"], day["problems"]))
        self.assertEqual((24, "expected", []),
                         (research["count"], research["status"], research["reasons"]))
        self.assertEqual([
            "Couldn't reach 2 of 18 research feeds: nature.com (2 feeds).",
            "arXiv published nothing because of its holiday. This is expected.",
        ], research["notes"])

    def test_holidays_before_the_pipeline_named_them_are_expected_too(self):
        self.publish_real_days("2026-12-28")
        for date in ("2026-07-06", "2026-09-08", "2026-10-13", "2026-11-12"):
            with self.subTest(date):
                research = self.sources(date)["research"]
                self.assertEqual(("expected", []), (research["status"], research["reasons"]))

    def test_a_holiday_on_which_papers_came_after_all_excuses_nothing(self):
        self.publish_real_days("2026-12-28")
        self.assertNotEqual("expected", self.sources("2026-11-27")["research"]["status"])

    def test_no_papers_without_a_holiday_is_a_problem(self):
        self.publish_real_days("2026-12-28")
        research = self.sources("2026-11-03")["research"]
        self.assertEqual("low", research["status"])
        self.assertEqual([
            "arXiv's listing could not be read to the end.",
            "arXiv returned no papers on a day that normally has them.",
        ], research["reasons"][:2])

    def test_reddit_cut_short_says_which_subreddit(self):
        self.publish_real_days("2026-12-28")
        detail = self.reports.source_day("reddit", "2026-12-19")
        self.assertEqual("cut_short", detail["status"])
        self.assertEqual("989 posts", detail["count_text"])
        self.assertEqual([
            "r/ChatGPT had more posts than one run reads, so its oldest posts were missed.",
            "The other subreddits were complete.",
        ], detail["reasons"])
        self.assertEqual({"name": "r/ChatGPT", "count": 432}, detail["feeds"][0])


class SourceStatusTest(ReportsCase):
    MONDAYS = ("2026-01-05", "2026-01-12", "2026-01-19", "2026-01-26")

    def after_four_mondays(self, entry, usual=100):
        for date in self.MONDAYS:
            self.publish(date, [("news", usual)])
        self.publish("2026-02-02", [entry])
        return self.sources("2026-02-02")["news"]

    def test_what_was_not_published_is_unknown_and_never_fine(self):
        for entry in (
            {"name": "other", "status": "success", "count": 5},
            {"name": "news", "status": "success", "count": None},
            {"name": "news", "status": "success", "count": "80"},
            {"name": "news", "status": "pending", "count": 0},
            {"name": "news", "count": 80},
        ):
            with self.subTest(entry):
                self.assertEqual("unknown", self.after_four_mondays(entry)["status"])
                self.assertEqual("warn", self.reports.day("2026-02-02")["level"])

    def test_zero_without_history_is_unknown(self):
        self.publish("2026-02-02", [("news", 0)])
        self.assertEqual("unknown", self.sources("2026-02-02")["news"]["status"])

    def test_success_with_zero_from_a_live_source_is_a_failure(self):
        news = self.after_four_mondays(("news", 0))
        self.assertEqual("failed", news["status"])
        self.assertEqual(["Mondays usually bring about 100."], news["reasons"])

    def test_a_skipped_source_did_not_come_in(self):
        news = self.after_four_mondays(
            {"name": "news", "status": "skipped", "count": 0, "error": "No accounts configured"})
        self.assertEqual(("failed", ["No accounts configured."]), (news["status"], news["reasons"]))

    def test_success_with_an_error_is_cut_short(self):
        news = self.after_four_mondays(
            {"name": "news", "status": "success", "count": 95, "error": "1/7 API requests failed"})
        self.assertEqual("cut_short", news["status"])
        self.assertEqual(["1 of 7 Twitter searches failed."], news["reasons"])

    def test_a_marked_gap_with_nothing_at_all_is_not_expected(self):
        for date in self.MONDAYS:
            self.publish(date, [("research", 700)])
        self.publish("2026-02-02", [
            {"name": "research", "status": "success", "count": 0, "expected_gap": "arxiv_holiday"}])
        self.assertEqual("failed", self.sources("2026-02-02")["research"]["status"])


class DaysTest(ReportsCase):
    def test_a_report_that_fails_its_check_is_a_problem(self):
        self.publish("2026-02-02", executive_summary="")
        day = self.reports.day("2026-02-02")
        self.assertEqual("bad", day["level"])
        self.assertEqual(["The executive summary was not written."], day["invalid"])
        self.assertEqual("The report failed its check", day["problems"][0])

    def test_an_unreadable_report_is_listed_as_a_problem(self):
        (self.data / "2026-02-02").mkdir()
        (self.data / "2026-02-02" / "summary.json").write_text("{not json")
        row = self.reports.days("2026-02-02")["days"][0]
        self.assertEqual(("live", "bad", None), (row["state"], row["level"], row["items"]))

    def test_a_date_without_a_report_is_a_row_and_today_is_pending(self):
        self.publish("2026-02-02")
        self.publish("2026-02-04")
        rows = self.reports.days("2026-02-05")["days"]
        self.assertEqual([("2026-02-05", "pending"), ("2026-02-04", "live"),
                          ("2026-02-03", "none"), ("2026-02-02", "live")],
                         [(row["date"], row["state"]) for row in rows])
        self.assertIsNone(rows[2]["items"])

    def test_the_problem_filter_looks_at_all_dates_and_pages(self):
        good = [("news", 5), ("research", 5), ("reddit", 5)]
        fine = [("twitter", 5), ("bluesky", 5), ("mastodon", 5)]
        for day in range(1, 11):
            self.publish(f"2026-02-{day:02}", good, fine)
        self.publish("2026-02-02", [])
        shutil.rmtree(self.data / "2026-02-05")
        first = self.reports.days("2026-02-10", problems=True, limit=1)
        self.assertEqual((["2026-02-05"], True), ([r["date"] for r in first["days"]], first["more"]))
        rest = self.reports.days("2026-02-10", problems=True, limit=1, before="2026-02-05")
        self.assertEqual((["2026-02-02"], False), ([r["date"] for r in rest["days"]], rest["more"]))

    def test_the_cost_is_unknown_without_a_measurement(self):
        self.publish("2026-02-02")
        self.assertIsNone(self.reports.days("2026-02-02")["days"][0]["cost_usd"])
        index = self.data / "2026-02-02" / "replay-index.json"
        index.write_text(json.dumps({"run": {"total_cost_usd": 0.85}}))
        self.assertEqual(0.85, self.reports.days("2026-02-02")["days"][0]["cost_usd"])
        index.write_text("{")
        self.assertIsNone(self.reports.days("2026-02-02")["days"][0]["cost_usd"])

    def test_a_new_version_of_a_report_is_noticed(self):
        self.publish("2026-02-02", [("news", 5)])
        self.assertEqual(5, self.sources("2026-02-02")["news"]["count"])
        self.publish("2026-02-02", [("news", 5000)])
        self.assertEqual(5000, self.sources("2026-02-02")["news"]["count"])

    def test_nothing_published_yet(self):
        self.assertEqual([], self.reports.latest())
        self.assertEqual([], self.reports.days("2026-02-02")["days"])
        self.assertEqual([], self.reports.grid(30)["dates"])
        self.assertIsNone(self.reports.day("2026-02-02"))

    def test_the_grid_keeps_a_missing_report_apart_from_zero(self):
        self.publish("2026-02-02", [("news", 0)])
        self.publish("2026-02-04", [("news", 7)])
        grid = self.reports.grid(30)
        self.assertEqual(["2026-02-02", "2026-02-03", "2026-02-04"], grid["dates"])
        news = grid["sources"][0]["cells"]
        self.assertEqual((0, None, 7), (news[0]["count"], news[1], news[2]["count"]))


class HistoryTest(ReportsCase):
    def git(self, *args):
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.org",
             "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    def commit(self, subject, date, hero=True):
        self.publish(date, generated_at=subject)
        if hero:
            (self.data / date / "hero.webp").write_text(subject)
        self.git("add", "-A")
        self.git("commit", "-m", subject)

    def marks(self):
        return {row["date"]: (row["rerun"], row["hero_edited"])
                for row in self.reports.days("2026-02-04")["days"]}

    def test_reruns_and_edited_heroes_come_from_the_history(self):
        self.git("init", "-q")
        self.commit("data: Auto-update 2026-02-01", "2026-02-01")
        self.commit("data: Auto-update 2026-02-02", "2026-02-02")
        self.commit("Edit hero for 2026-02-02", "2026-02-02")
        self.commit("data: Auto-update 2026-02-02", "2026-02-02")
        self.commit("data: Auto-update 2026-02-03", "2026-02-03")
        self.commit("Fix summary of 2026-02-03", "2026-02-03", hero=False)
        self.commit("data: Auto-update 2026-02-04", "2026-02-04")
        self.assertEqual({"2026-02-04": (False, False), "2026-02-03": (False, False),
                          "2026-02-02": (True, False), "2026-02-01": (False, False)}, self.marks())
        self.commit("Edit hero for 2026-02-04", "2026-02-04")
        self.assertEqual((False, True), self.marks()["2026-02-04"], "a new commit must be noticed")

    def test_a_reviewed_rerun_was_published_when_he_published_it(self):
        date, made = "2026-02-02", "2026-02-02T03:14:21"
        self.git("init", "-q")

        def publish(subject, body, when):
            self.publish(date, generated_at=made, note=subject + body)
            self.git("add", "-A")
            with patch.dict(os.environ, GIT_COMMITTER_DATE=when):
                self.git("commit", "-m", subject, "-m", body)
            return self.reports.day(date)["published_at"]

        run, panel = f"data: Auto-update {date}", "Published from the admin panel (job 5)."
        self.assertEqual("2026-02-02T03:14:21-05:00", publish(run, "By the pipeline.", "2026-02-02T03:16:00-05:00"))
        self.assertEqual("2026-02-02T14:52:00-05:00", publish(run, panel, "2026-02-02T14:52:00-05:00"))
        self.assertEqual("2026-02-02T14:52:00-05:00", publish(
            f"Publish hero for {date}", panel, "2026-02-02T15:30:00-05:00"))
        self.assertEqual("2026-02-02T03:14:21-05:00", publish(run, "By the pipeline.", "2026-02-02T16:00:00-05:00"))

    def test_an_unreadable_history_is_said_and_not_shown_as_no_marks(self):
        self.publish("2026-02-02")
        self.assertFalse(self.reports.days("2026-02-02")["marks_read"])


if __name__ == "__main__":
    unittest.main()
