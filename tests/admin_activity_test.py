"""The Activity screen: every run, what one of them did, and who did what.

  python3 -m unittest tests.admin_activity_test -v
"""

import unittest
from datetime import timedelta
from unittest.mock import patch

from admin_service.github import GitHubError
from tests.rerun_api_test import DATE, NOW, TODAY, RerunCase


class ActivityCase(RerunCase):
    def activity(self):
        return self.call("GET", "/api/runs")

    def details(self, run):
        return self.call("GET", f"/api/runs/{run['id']}")

    def history(self, limit=50):
        return self.call("GET", f"/api/history?limit={limit}")


class RunsTest(ActivityCase):
    def test_each_run_has_its_own_report_and_who_asked_for_it(self):
        self.github.add(status="completed", conclusion="success", began=NOW - timedelta(hours=11))
        self.github.add(DATE, "watchdog", "completed", "failure")
        self.github.add(DATE, "panel 9")
        rows = self.activity()["runs"]
        self.assertEqual([(DATE, "panel", "running"), (DATE, "watchdog", "failed"),
                          (TODAY, "schedule", "unpublished")],
                         [(row["date"], row["by"], row["result"]) for row in rows])
        self.assertIsNone(rows[0]["seconds"])
        self.assertEqual(900, rows[1]["seconds"])

    def test_only_schedule_entries_that_ended_by_design_are_hidden_and_counted(self):
        check = {"status": "completed", "minutes": 0.2}
        self.github.add(conclusion="success", **check)
        self.github.add(conclusion="success", **check)
        self.github.add(conclusion="failure", **check)
        self.github.add(DATE, "x", conclusion="success", **check)
        self.github.add(status="in_progress", minutes=0)
        answer = self.activity()
        self.assertEqual(2, answer["hidden"])
        self.assertEqual(["running", "unpublished", "failed"], [r["result"] for r in answer["runs"]])

    def test_without_github_the_last_copy_is_shown_with_its_time(self):
        self.github.add(DATE, "watchdog", "completed", "failure")
        self.github.add(status="in_progress")
        read = self.activity()
        self.assertIsNone(read["error"])
        self.github.down = "GitHub 500"
        kept = self.activity()
        self.assertEqual(("GitHub 500", read["read_at"], read["hidden"]),
                         (kept["error"], kept["read_at"], kept["hidden"]))
        # What was going on then is not known to be going on now.
        self.assertEqual(["unknown", "failed"], [row["result"] for row in kept["runs"]])

    def test_without_github_and_without_a_copy_nothing_is_claimed(self):
        self.github.down = "GitHub 500"
        answer = self.activity()
        self.assertEqual((None, None, "GitHub 500"),
                         (answer["runs"], answer["read_at"], answer["error"]))


class DetailsTest(ActivityCase):
    STEPS = [(1, "Set up job", "completed", "success"), (4, "Run pipeline", "completed", "failure"),
             (5, "Commit", "completed", "skipped")]

    def test_a_failed_run_says_where_and_why_and_shows_the_end_of_its_log(self):
        run = self.github.add(DATE, "x", "completed", "failure")
        self.github.steps[run["id"]] = self.STEPS
        self.github.logs = [f"line {n}" for n in range(1000)] + [
            "2026-01-05 03:12:00 - ERROR - Pipeline failed: no model answered"]
        answer = self.details(run)
        self.assertEqual("The run failed at “Run pipeline”. no model answered", answer["reason"])
        self.assertEqual("https://gh/job/1#step:4:1", answer["href"])
        self.assertTrue(answer["log"][-1].endswith("no model answered"))
        self.assertLess(len(answer["log"]), 1000)
        self.assertEqual([step[1] for step in self.STEPS],
                         [step["name"] for step in answer["jobs"][0]["steps"]])

    def test_a_report_that_failed_its_check_says_so_in_plain_words(self):
        run = self.github.add(DATE, "x", "completed", "failure")
        self.github.steps[run["id"]] = self.STEPS
        self.github.logs = ["  FAIL: news: category_summary too short (3 < 200 chars)"]
        reason = self.details(run)["reason"]
        self.assertNotIn("category_summary", reason)
        self.assertNotIn("Run pipeline", reason)

    def test_an_unread_log_is_told_apart_from_an_empty_one(self):
        run = self.github.add(DATE, "x", "completed", "failure")
        self.github.steps[run["id"]] = self.STEPS
        with patch.object(self.github, "log_lines", side_effect=GitHubError("no token")):
            answer = self.details(run)
        self.assertEqual((None, "no token"), (answer["log"], answer["log_error"]))
        self.assertEqual("The run failed at “Run pipeline”.", answer["reason"])

    def test_a_run_that_did_not_fail_has_steps_and_no_log(self):
        for status, conclusion in (("completed", "success"), ("in_progress", None),
                                   ("completed", "cancelled")):
            run = self.github.add(DATE, "x", status, conclusion)
            self.github.steps[run["id"]] = [(1, "Set up job", "completed", "success")]
            answer = self.details(run)
            self.assertEqual((None, None, None),
                             (answer["reason"], answer["log"], answer["log_error"]))
            self.assertEqual(1, len(answer["jobs"][0]["steps"]))

    def test_github_being_away_is_an_error(self):
        run = self.github.add()
        self.github.down = "GitHub 500"
        self.assertEqual("GitHub 500", self.call("GET", f"/api/runs/{run['id']}", 502)["detail"])


class HistoryTest(ActivityCase):
    def test_every_job_is_listed_once_with_how_it_ended(self):
        job = self.ask()
        self.call("DELETE", f"/api/queue/{job}")
        self.assertEqual(
            [("rerun-remove", "succeeded"), ("rerun", "removed")],
            [(entry["action"], entry["state"]) for entry in self.history()["entries"]])

    def test_a_failure_keeps_its_reason(self):
        self.ask()
        self.github.dispatch_error = GitHubError("GitHub refused (422)")
        self.advance()
        [entry] = self.history()["entries"]
        self.assertEqual("failed", entry["state"])
        self.assertIn("422", entry["reason"])
        self.assertTrue(entry["finished_at"])

    def test_what_was_done_before_there_were_jobs_is_still_there(self):
        store = self.app.state.store
        store.record_action("a@example.com", "rebuild-web", None, "started", "aatf-rebuild-web.service")
        store.record_action("a@example.com", "git-sync", None, "refused", "no")
        with patch("admin_service.store._now", return_value="2099-01-01T00:00:00+00:00"):
            # Since then, one action writes a job and the lines that belong to it.
            job = store.start_job("a@example.com", "rebuild-web", None, {})
            store.record_action("a@example.com", "rebuild-web", None, "started", "x.service")
            store.finish_job(job, "failed", "why")
        self.assertEqual(
            [("rebuild-web", "failed", job, "why"), ("git-sync", "refused", None, "no"),
             ("rebuild-web", "started", None, "")],
            [(e["action"], e["state"], e["id"], e["reason"]) for e in self.history()["entries"]])

    def test_more_is_offered_only_when_there_is_more(self):
        for n in range(3):
            self.app.state.store.start_job("a", "hero-use", f"{DATE}-00{n}", {})
        self.assertEqual((2, True), (len(self.history(2)["entries"]), self.history(2)["more"]))
        self.assertEqual((3, False), (len(self.history(3)["entries"]), self.history(3)["more"]))

    def test_history_does_not_need_github(self):
        self.ask()
        self.github.down = "GitHub 500"
        self.assertEqual(1, len(self.history()["entries"]))


if __name__ == "__main__":
    unittest.main()
