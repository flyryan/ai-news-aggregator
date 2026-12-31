"""Today, Days and Sources: what needs attention, and the API behind them.

GitHub is played by a fake and no vendor has a key, so nothing leaves the test.

  python3 -m unittest tests.admin_today_test -v
"""

import os
import shutil
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from admin_service import today
from admin_service.balances import Balances
from admin_service.github import GitHubError
from admin_service.reports import EASTERN
from tests.admin_api_test import AJAX, SIGNED_IN, AdminApiCase
from tests.admin_reports_test import FIRST, ReportsCase

MORNING = datetime(2026, 12, 30, 8, 12, tzinfo=EASTERN)
FINE = [("news", 5), ("research", 5), ("reddit", 5)]
FINE_SOCIAL = [("twitter", 5), ("bluesky", 5), ("mastodon", 5)]


def balance(vendor, state="ok", text="$7.13", **fields):
    label = {"socialdata": "SocialData", "scrapecreators": "ScrapeCreators",
             "openrouter": "OpenRouter"}[vendor]
    return {"vendor": vendor, "label": label, "state": state, "text": text, "note": "",
            "billing_url": f"https://{vendor}.example/billing", "days_text": None,
            "daily_text": None, **fields}


GOOD = [balance("socialdata"), balance("scrapecreators"), balance("openrouter")]


class AttentionTest(ReportsCase):
    def items(self, balances=GOOD, now=MORNING):
        return today.attention(self.reports, balances, now)

    def test_the_morning_of_december_30(self):
        self.publish_real_days("2026-12-28")
        self.publish_first("2026-12-29")
        self.publish_first("2026-12-30")
        items = self.items([
            balance("socialdata", "empty", "$0.00"),
            balance("scrapecreators", "low", "426 credits", days_text="2.5 days", daily_text="170 credits"),
            balance("openrouter", "not_connected", None),
        ])
        self.assertEqual([
            ("Twitter is missing from today", "Top up SocialData before you re-run."),
            ("Most of Twitter is missing from yesterday", "12 posts. Tuesdays usually bring about 706."),
            ("Reddit credits run out in about 2.5 days", "426 credits left. A day uses about 170 credits."),
        ], [(i["title"], i["text"]) for i in items])
        self.assertEqual(["bad", "bad", "warn"], [i["level"] for i in items])
        self.assertEqual([{"label": "Open billing", "href": "https://socialdata.example/billing",
                           "external": True}], items[0]["links"])
        self.assertEqual([{"label": "See what came in", "external": False,
                           "href": "/admin/sources?source=twitter&date=2026-12-29"}], items[1]["links"])

    def test_a_refilled_balance_is_said_and_an_unread_one_is_not_called_fine(self):
        self.publish_real_days("2026-12-28")
        self.publish_first("2026-12-29")
        self.publish_first("2026-12-30")
        refused = "SocialData refused all 169 Twitter accounts because its balance was empty."
        self.assertEqual(f"{refused} It is $7.13 now.", self.items()[0]["text"])
        unread = [balance("socialdata", "unknown", None), *GOOD[1:]]
        self.assertEqual(f"{refused} Its balance now is unknown.", self.items(unread)[0]["text"])

    def test_december_28_needs_nothing(self):
        self.publish_real_days("2026-12-28")
        self.assertEqual([], self.items(now=MORNING - timedelta(days=2)))

    def test_the_most_serious_comes_first(self):
        self.publish("2026-12-29", FINE, FINE_SOCIAL, executive_summary="")
        self.publish("2026-12-30", [("news", 5), ("research", 5), {
            "name": "reddit", "status": "partial", "count": 900,
            "error": "r/ChatGPT: max_pages=20 reached before coverage completed"}], [
            ("twitter", 5), {"name": "bluesky", "status": "failed", "count": 0, "error": "TimeoutError"},
            {"name": "mastodon", "status": "pending", "count": None}])
        items = self.items([balance("socialdata", "low", "$1.50"), *GOOD[1:]])
        self.assertEqual([
            "Yesterday's report failed its check", "Bluesky is missing from today",
            "The SocialData top-up did not happen", "Reddit was cut short today",
            "Mastodon could not be checked today",
        ], [i["title"] for i in items])

    def test_empty_balances(self):
        self.publish("2026-12-30", FINE, FINE_SOCIAL)
        items = self.items([balance(b["vendor"], "empty", "$0.00") for b in GOOD])
        self.assertEqual(["SocialData is empty", "Reddit credits are used up", "OpenRouter is empty"],
                         [i["title"] for i in items])
        self.assertTrue(all(i["links"][0]["label"] == "Open billing" for i in items))

    def test_a_day_without_a_report_between_two_others(self):
        self.publish("2026-12-28", FINE, FINE_SOCIAL)
        self.publish("2026-12-30", FINE, FINE_SOCIAL)
        self.assertEqual(["There is no report for yesterday"], [i["title"] for i in self.items()])

    def test_older_reports_are_named_by_their_date(self):
        self.publish("2026-12-20", FINE, [("twitter", 5), ("bluesky", 5), {
            "name": "mastodon", "status": "failed", "count": 0, "error": "TimeoutError"}])
        self.assertEqual("Mastodon is missing from December 20", self.items()[0]["title"])

    def test_what_could_not_be_checked_is_listed(self):
        self.assertEqual([], today.unchecked(GOOD))
        self.assertEqual(["the SocialData balance", "the OpenRouter balance"], today.unchecked([
            balance("socialdata", "unknown", None), GOOD[1], balance("openrouter", "not_connected", None)]))


class FakeGitHub:
    def __init__(self, *runs, steps=(), error=None):
        self.runs, self.steps, self.error, self.asked = list(runs), steps, error, []

    def list_runs(self, limit=30):
        if self.error:
            raise GitHubError(self.error)
        return self.runs

    def run_jobs(self, run_id):
        self.asked.append(run_id)
        return [{"name": "daily", "status": "x", "conclusion": None, "html_url": "https://gh/job/9",
                 "steps": [dict(zip(("number", "name", "status", "conclusion"), step))
                           for step in self.steps]}]


def run(number, status="completed", conclusion="success", start="2026-12-30T08:00:05Z",
        minutes=45, event="schedule"):
    began = datetime.fromisoformat(start.replace("Z", "+00:00"))
    return {"id": number, "status": status, "conclusion": conclusion, "event": event,
            "created_at": start, "html_url": f"https://gh/run/{number}",
            "updated_at": (began + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")}


class RunStateTest(ReportsCase):
    def state(self, github, now=MORNING):
        return today.run_state(github, self.reports, now)

    def test_a_running_run_shows_its_step_and_how_long_others_took(self):
        self.publish("2026-12-29")
        state = self.state(FakeGitHub(
            run(9, "in_progress", None), run(8, minutes=40), run(7, minutes=0), run(6, minutes=50),
            run(5, conclusion="failure", minutes=3), run(4, minutes=60),
            steps=[(1, "Set up job", "completed", "success"), (2, "Run pipeline", "in_progress", None),
                   (3, "Commit", "queued", None)]))
        self.assertEqual(("running", "Run pipeline", "2026-12-30T08:00:05Z", 50 * 60), (
            state["state"], state["step"], state["started_at"], state["typical_seconds"]))
        self.assertEqual([], state["attention"])

    def test_every_waiting_state_counts_as_active(self):
        for status in ("queued", "waiting", "pending", "requested"):
            self.assertEqual("queued", self.state(FakeGitHub(run(9, status, None)))["state"])

    def test_a_failed_run_names_the_step_and_links_to_it(self):
        self.publish("2026-12-29")
        state = self.state(FakeGitHub(run(9, conclusion="failure", minutes=12), steps=[
            (1, "Set up job", "completed", "success"), (4, "Run pipeline", "completed", "failure"),
            (5, "Commit", "completed", "skipped")]))
        self.assertEqual("failed", state["state"])
        self.assertEqual([{
            "title": "There is no report for today",
            "text": "The run that started at 3:00 AM failed at \u201cRun pipeline\u201d.",
            "level": "bad",
            "links": [{"label": "See the failed step", "href": "https://gh/job/9#step:4:1",
                       "external": True}],
            "rerun": "2026-12-30",
        }], state["attention"])

    def test_a_failed_run_after_todays_report_is_still_said(self):
        self.publish("2026-12-30")
        github = FakeGitHub(run(9, conclusion="failure", start="2026-12-29T23:30:00Z", event="workflow_dispatch"))
        self.assertEqual("The newest run failed", self.state(github)["attention"][0]["title"])
        self.assertEqual("The run that started on Dec 29 at 6:30 PM failed. GitHub does not say for "
                         "which report.", self.state(github)["attention"][0]["text"])
        github.runs[0]["display_title"] = "Daily Pipeline \u00b7 2026-12-28 \u00b7 watchdog"
        self.assertEqual("The run that started on Dec 29 at 6:30 PM failed. It was for Dec 28.",
                         self.state(github)["attention"][0]["text"])

    def test_the_panels_own_runs_are_not_the_daily_run(self):
        self.publish("2026-12-29")
        panel = "Daily Pipeline \u00b7 2026-12-28 \u00b7 panel 7"
        for own in (run(9, "in_progress", None), run(9, conclusion="failure")):
            own.update(event="workflow_dispatch", display_title=panel)
            state = self.state(FakeGitHub(own))
            self.assertEqual(("idle", "No run is working on it."),
                             (state["state"], state["attention"][0]["text"]))

    def test_a_run_for_another_date_does_not_make_todays_report(self):
        self.publish("2026-12-29")
        other = run(9, "in_progress", None, event="workflow_dispatch")
        other["display_title"] = "Daily Pipeline \u00b7 2026-12-28 \u00b7 workflow_dispatch"
        state = self.state(FakeGitHub(other))
        self.assertEqual(("running", "2026-12-28"), (state["state"], state["report_date"]))
        self.assertEqual("The run that is going on is for Dec 28.", state["attention"][0]["text"])

    def test_a_later_success_or_cancellation_ends_it(self):
        self.publish("2026-12-30")
        failed = run(8, conclusion="failure")
        for newer in (run(9), run(9, conclusion="cancelled")):
            self.assertEqual(("idle", []), (lambda s: (s["state"], s["attention"]))(
                self.state(FakeGitHub(newer, failed))))
        # The schedule's second entry ends within seconds and has done nothing.
        self.assertEqual("failed", self.state(FakeGitHub(run(9, minutes=0), failed))["state"])

    def test_no_report_and_no_run_after_three(self):
        self.publish("2026-12-29")
        state = self.state(FakeGitHub(run(8, start="2026-12-29T08:00:05Z")))
        self.assertEqual("idle", state["state"])
        self.assertEqual(("There is no report for today", "No run is working on it."),
                         (state["attention"][0]["title"], state["attention"][0]["text"]))
        early = self.state(FakeGitHub(), MORNING.replace(hour=2))
        self.assertEqual([], early["attention"], "before 3 AM nothing is missing yet")

    def test_github_out_of_reach_is_unknown(self):
        self.publish("2026-12-29")
        state = self.state(FakeGitHub(error="GitHub 502 for /actions"))
        self.assertEqual("unknown", state["state"])
        self.assertEqual("GitHub could not be read, so it is not known whether a run is working on it.",
                         state["attention"][0]["text"])
        self.publish("2026-12-30")
        self.assertEqual([], self.state(FakeGitHub(error="GitHub 502 for /actions"))["attention"])


class ApiTest(AdminApiCase):
    def setUp(self):
        super().setUp()
        clean = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        self.enterContext(patch.dict(os.environ, clean, clear=True))
        shutil.rmtree(self.live)
        for date in ("2026-12-29", "2026-12-30"):
            shutil.copytree(FIRST / date, self.live.parent / date)

    def get(self, path, *headers):
        merged = {}
        for extra in headers or (SIGNED_IN, AJAX):
            merged.update(extra)
        return self.client.get(path, headers=merged)

    def test_the_screens_need_the_access_token_and_the_header(self):
        for path in ("/api/today", "/api/run", "/api/balances", "/api/days", "/api/days/2026-12-30",
                     "/api/sources", "/api/sources/news/2026-12-30"):
            with self.subTest(path):
                self.assertEqual(401, self.get(path, AJAX).status_code)
                self.assertEqual(403, self.get(path, SIGNED_IN).status_code)

    def test_today(self):
        body = self.get("/api/today").json()
        self.assertEqual("2026-12-30", body["day"]["date"])
        self.assertEqual(["2026-12-29"], [d["date"] for d in body["recent"]])
        self.assertEqual("Twitter is missing from today" if body["today"] == "2026-12-30"
                         else "Twitter is missing from December 30", body["attention"][0]["title"])
        self.assertEqual({"not_connected"}, {b["state"] for b in body["balances"]})
        self.assertEqual(3, len(body["unchecked"]))

    def test_today_with_nothing_published(self):
        shutil.rmtree(self.live.parent)
        body = self.get("/api/today").json()
        self.assertIsNone(body["day"])
        self.assertEqual([], body["recent"])

    def test_a_balance_request_reads_the_vendors(self):
        with patch.object(Balances, "read") as read:
            self.assertEqual(3, len(self.get("/api/balances").json()["balances"]))
        read.assert_called_once()

    def test_days_and_one_day(self):
        body = self.get("/api/days?limit=1&before=2026-12-30").json()
        self.assertEqual((["2026-12-29"], False), ([d["date"] for d in body["days"]], body["more"]))
        day = self.get("/api/days/2026-12-30").json()
        self.assertEqual("bad", day["level"])
        self.assertNotIn("sources", day)
        self.assertEqual("https://news.aatf.ai/?date=2026-12-30", day["page_url"])
        self.assertEqual(404, self.get("/api/days/2026-12-01").status_code)

    def test_sources(self):
        grid = self.get("/api/sources?days=90").json()
        self.assertEqual(6, len(grid["sources"]))
        self.assertEqual("failed", self.get("/api/sources/twitter/2026-12-30").json()["status"])

    def test_nothing_but_dates_and_known_sources_reaches_a_path(self):
        for path in ("/api/days/2026-13-45", "/api/days/latest", "/api/days?before=yesterday",
                     "/api/days/%2e%2e", "/api/sources/social/2026-12-30", "/api/sources/news/20261230",
                     "/api/sources/news/2026-02-30", "/api/sources?days=31"):
            with self.subTest(path):
                self.assertIn(self.get(path).status_code, (400, 404))
        self.assertEqual(400, self.get("/api/days/2026-13-45").status_code)
        self.assertEqual(400, self.get("/api/sources?days=31").status_code)

    def test_what_the_new_screens_replace_is_gone(self):
        for path in ("health", "source-day?source=news&date=2026-12-30", "balances", "latest",
                     "cost", "runs", "runs/1/jobs", "runs/1/logs"):
            with self.subTest(path):
                self.assertEqual(404, self.get(f"/api/dashboard/{path}").status_code)


if __name__ == "__main__":
    unittest.main()
