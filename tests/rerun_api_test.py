"""Re-runs in the admin service: the queue, the review and the decision.

FakeGitHub plays GitHub and FakeHost the publishing unit. What they stand in
for has tests of its own: tests/rerun_workflow_test.py, admin_runs_test.py and
publish_rerun_test.py.

  python3 -m unittest tests.rerun_api_test -v
"""

import hashlib
import io
import json
import subprocess
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from admin_service import reruns as reruns_module
from admin_service.github import ACTIVE, GitHubError
from admin_service.reports import EASTERN
from admin_service.reruns import Reruns
from tests.hero_api_test import HeroCase

DATE, OTHER, TODAY = "2026-01-02", "2026-01-03", "2026-01-05"
NOW = datetime(2026, 1, 5, 14, 0, tzinfo=EASTERN)
REASON = "news: category_summary too short (3 < 200 chars)"


def webp(name):
    return b"RIFF\x10\x00\x00\x00WEBPVP8 " + name.encode()


def report(date, word, hero=None, twitter=30, **fields):
    counts = {"news": 3, "research": 4, "social": twitter, "reddit": 5}
    files = {f"{name}.json": {"items": [{"id": f"{word}{n}"} for n in range(count)]}
             for name, count in counts.items()}
    files["replay-index.json"] = {"t0": "2099-01-01T00:00:00Z", "run": {"total_cost_usd": 1.25}}
    files["summary.json"] = {
        "date": date, "executive_summary": f"{word} " * 200,
        "top_topics": [{"name": f"{word} topic {n}"} for n in range(3)],
        "categories": {name: {"count": count, "category_summary": f"{word} {name} " * 60}
                       for name, count in counts.items()},
        "total_items_analyzed": sum(counts.values()), "generated_at": f"{date}T0{len(word)}:00:00",
        "collection_status": {
            "sources": [{"name": name, "status": "success", "count": count, "error": None}
                        for name, count in counts.items()],
            "social_platforms": [{"name": "twitter", "status": "success", "count": twitter,
                                  "error": None}]},
        "hero_image_url": f"/data/{date}/hero.webp?v=5" if hero else None,
        "hero_image_prompt": word, "hero_image_usage": None, **fields}
    encoded = {name: json.dumps(data).encode() for name, data in files.items()}
    return {**encoded, **({"hero.webp": hero} if hero else {})}


def zipped(date, files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in files.items():
            archive.writestr(f"web/data/{date}/{name}", content)
        archive.writestr("config/model_releases.yaml", "openai: {}\n")
    return data.getvalue()


class FakeGitHub:
    """Runs with the states that GitHub gives them, in its order: newest first."""

    def __init__(self):
        self.runs, self.archives, self.steps, self.logs = [], {}, {}, []
        self.dispatched, self.down, self.dispatch_error, self.silent = [], None, None, False
        self.now = NOW

    def _check(self):
        if self.down:
            raise GitHubError(self.down)

    def add(self, date="today", by="schedule", status="in_progress", conclusion=None,
            minutes=15, began=None):
        began = began or self.now
        number = 100 + len(self.runs)
        run = {
            "id": number, "run_number": 1, "status": status, "conclusion": conclusion,
            "event": "schedule" if by == "schedule" else "workflow_dispatch",
            "display_title": f"Daily Pipeline · {date} · {by}", "actor": "x", "head_sha": "a" * 40,
            "created_at": began.astimezone(timezone.utc).isoformat(),
            "updated_at": (began + timedelta(minutes=minutes)).astimezone(timezone.utc).isoformat(),
            "run_attempt": 1, "path": ".github/workflows/daily-pipeline.yml", "head_branch": "main",
            "html_url": f"https://gh/run/{number}"}
        self.runs.insert(0, run)
        return run

    def list_runs(self, workflow="", limit=30, **where):
        self._check()
        return [dict(run) for run in self.runs][:limit]

    def active_runs(self, workflow=""):
        self._check()
        return [dict(run) for run in self.runs if run["status"] in ACTIVE]

    def run(self, run_id):
        self._check()
        for run in self.runs:
            if run["id"] == run_id:
                return dict(run)
        raise GitHubError("GitHub 404", gone=True)

    def dispatch(self, workflow, inputs, ref="main"):
        self.dispatched.append((workflow, inputs))
        if self.dispatch_error:
            raise self.dispatch_error
        run = self.add(inputs["target_date"], inputs["requested_by"], status="queued")
        return None if self.silent else {"id": run["id"], "html_url": run["html_url"]}

    def run_jobs(self, run_id):
        self._check()
        return [{"id": 1, "name": "daily", "html_url": "https://gh/job/1", "steps": [
            dict(zip(("number", "name", "status", "conclusion"), step))
            for step in self.steps.get(run_id, [])]}]

    def log_lines(self, job_id):
        yield from self.logs

    def artifacts(self, run_id):
        self._check()
        data = self.archives.get(run_id)
        return [] if data is None else [{
            "id": run_id, "name": "report-for-review", "size": len(data), "expired": False,
            "digest": f"sha256:{hashlib.sha256(data).hexdigest()}", "run_id": run_id}]

    def download_artifact(self, artifact, target):
        self._check()
        target.write_bytes(self.archives[artifact["id"]])

    def end(self, run, conclusion="success", files=None, date=DATE):
        run.update(status="completed", conclusion=conclusion)
        if files is not None:
            self.archives[run["id"]] = zipped(date, files)


class RerunCase(HeroCase):
    def setUp(self):
        self.github = FakeGitHub()
        super().setUp()
        self.reruns = self.app.state.reruns
        self.clock = NOW
        self.enterContext(patch.object(reruns_module, "_now", lambda: self.clock))
        for name, data in report(DATE, "live", webp("live"), twitter=0).items():
            (self.live / name).write_bytes(data)
        self.commit("data: Auto-update 2026-01-02 again")
        self.public = {}
        self.enterContext(patch.object(self.reruns, "fetch_public", lambda path: self.public[path]))

    def call(self, method, path, expected=200, **body):
        response = self.client.request(method, path, **({"json": body} if body else {}))
        self.assertEqual(expected, response.status_code, response.text)
        return response.json()

    def ask(self, date=DATE, expected=200):
        answer = self.call("POST", f"/api/days/{date}/rerun", expected)
        return answer["queue"][-1]["id"] if expected == 200 else answer["detail"]

    def advance(self, now=None):
        self.clock = now or self.clock
        self.reruns.advance()

    def queue(self):
        return self.call("GET", "/api/queue")["queue"]

    def states(self):
        return [(row["date"], row["state"]) for row in self.queue()]

    def review(self, job):
        return self.call("GET", f"/api/reviews/{job}")

    def finished(self, files=None, date=DATE):
        """A re-run that waits for its review."""
        job = self.ask(date)
        self.advance()
        self.github.end(self.github.runs[0], files=files or report(date, "newer", webp("new")),
                        date=date)
        self.advance()
        return job


class QueueTest(RerunCase):
    def test_a_run_that_is_asked_for_publishes_nothing_and_cancels_nothing(self):
        job = self.ask()
        self.assertEqual([(DATE, "waiting")], self.states())
        self.advance()
        self.assertEqual([("daily-pipeline.yml", {
            "target_date": DATE, "commit_outputs": "false", "supersede": "false",
            "requested_by": f"panel {job}"})], self.github.dispatched)
        [row] = self.queue()
        self.assertEqual(("running", "https://gh/run/100"), (row["state"], row["html_url"]))

    def test_two_dates_run_one_after_the_other(self):
        self.ask()
        self.ask(OTHER)
        self.advance()
        self.advance()
        self.assertEqual(1, len(self.github.dispatched))
        self.assertEqual("Waits for Jan 2.", self.queue()[1]["reason"])
        self.github.end(self.github.runs[0], files=report(DATE, "newer", webp("new")))
        self.advance()
        self.assertEqual([(DATE, "ready"), (OTHER, "running")], self.states(),
                         "a review does not hold up the queue")

    def test_an_active_run_of_any_state_is_waited_for(self):
        for status in ACTIVE:
            with self.subTest(status):
                self.github.runs.clear()
                run = self.github.add(TODAY, "somebody", status=status)
                job = self.ask()
                self.advance()
                self.assertEqual([], self.github.dispatched)
                self.assertEqual("Waits for a run of Jan 5 that was started on GitHub.",
                                 self.queue()[0]["reason"])
                self.assertEqual(status, run["status"])
                self.call("DELETE", f"/api/queue/{job}")

    def test_the_same_date_is_not_queued_twice(self):
        self.ask()
        self.assertEqual("Jan 2 is already in the queue.", self.ask(expected=409))
        self.advance()
        self.assertEqual("Jan 2 is already being re-run.", self.ask(expected=409))
        self.github.end(self.github.runs[0], files=report(DATE, "newer", webp("new")))
        self.advance()
        self.assertEqual("A re-run of Jan 2 is waiting for your review.", self.ask(expected=409))

    def test_a_date_that_has_no_news_yet_is_refused(self):
        self.ask("2026-01-06", expected=400)
        self.ask("2026-02-30", expected=400)

    def test_only_a_waiting_entry_can_be_removed(self):
        first, second = self.ask(), self.ask(OTHER)
        self.advance()
        self.assertIn("Open the run in GitHub",
                      self.call("DELETE", f"/api/queue/{first}", 409)["detail"])
        self.call("DELETE", f"/api/queue/{second}")
        self.assertEqual([(DATE, "running")], self.states())
        self.assertEqual("removed", self.app.state.store.job(second)["state"])

    def test_a_restart_keeps_the_queue_and_starts_nothing_twice(self):
        self.ask()
        self.ask(OTHER)
        self.advance()
        old = self.reruns
        self.reruns = Reruns(old._settings, old._store, old._runner, self.github, old._runs,
                             old._reports, old._balances)
        self.advance()
        self.assertEqual(1, len(self.github.dispatched))
        self.assertEqual([(DATE, "running"), (OTHER, "waiting")], self.states())

    def test_a_lost_answer_is_looked_up_and_never_asked_again(self):
        self.github.dispatch_error = GitHubError("timeout", uncertain=True)
        job = self.ask()
        self.advance()
        self.advance()
        self.assertEqual([(DATE, "starting")], self.states())
        self.assertEqual("GitHub has not confirmed the run yet.", self.queue()[0]["reason"])
        run = self.github.add(DATE, f"panel {job}", status="queued")
        self.advance()
        [row] = self.queue()
        self.assertEqual(("running", run["id"]), (row["state"], row["run_id"]))
        self.assertEqual(1, len(self.github.dispatched))

    def test_an_answer_without_a_run_number_is_looked_up_too(self):
        self.github.silent = True
        self.ask()
        self.advance()
        self.advance()
        self.assertEqual([(DATE, "running")], self.states())

    def test_a_run_that_github_never_confirms_can_be_taken_out(self):
        self.github.dispatch_error = GitHubError("timeout", uncertain=True)
        job = self.ask()
        self.advance()
        self.call("DELETE", f"/api/queue/{job}")
        self.assertEqual([], self.queue())

    def test_a_refused_dispatch_fails_and_the_next_date_still_runs(self):
        self.github.dispatch_error = GitHubError("GitHub refused (403)")
        job = self.ask()
        self.ask(OTHER)
        self.advance()
        self.github.dispatch_error = None
        self.advance()
        self.assertEqual([(DATE, "failed"), (OTHER, "running")], self.states())
        self.assertIn("GitHub refused (403)", self.queue()[0]["reason"])
        self.call("DELETE", f"/api/queue/{job}")
        self.assertEqual([(OTHER, "running")], self.states())

    def test_nothing_starts_while_github_cannot_be_read(self):
        self.github.down = "GitHub 500"
        self.ask()
        self.advance()
        self.assertEqual([], self.github.dispatched)
        self.assertIn("while GitHub cannot be read", self.queue()[0]["reason"])

    def test_github_being_away_during_a_run_is_no_failure(self):
        self.ask()
        self.advance()
        self.github.down = "GitHub 500"
        self.advance()
        [row] = self.queue()
        self.assertEqual("running", row["state"])
        self.assertIn("could not be read", row["reason"])
        self.github.down = None
        self.github.steps[100] = [(4, "Run pipeline", "in_progress", None)]
        self.github.runs[0]["status"] = "in_progress"
        self.advance()
        [row] = self.queue()
        self.assertEqual((None, "in_progress", "working"),
                         (row["reason"], row["on_github"], row["phase"]))

    def test_only_a_person_can_ask(self):
        principal = type("P", (), {"email": "bot", "subject": "b", "kind": "service"})()
        with patch.object(self.app.state.verifier, "verify", return_value=principal):
            self.ask(expected=403)
            self.call("GET", "/api/queue")


class ScheduleTest(RerunCase):
    """The 3 AM run always has the way free."""

    def usual(self, minutes):
        for n in range(3):
            self.github.add("2026-01-04", "x", "completed", "success", minutes=minutes,
                            began=NOW - timedelta(days=1, hours=n))

    def started(self, *clock):
        """What a re-run that is asked for at this time of January 5 does."""
        self.github.dispatched.clear()
        job = self.ask()
        self.advance(datetime(2026, 1, 5, *clock, tzinfo=EASTERN))
        [row] = self.queue()
        if row["state"] == "running":
            self.github.end(self.github.runs[0], "cancelled")
            self.advance()
            self.github.runs.pop(0)
        self.call("DELETE", f"/api/queue/{job}")
        return "started" if row["state"] == "running" else row["reason"]

    def test_a_run_that_would_not_end_before_three_waits(self):
        self.usual(20)
        self.assertEqual("started", self.started(2, 30))
        for clock in ((2, 40), (2, 59)):
            self.assertIn("would not end before that", self.started(*clock))

    def test_late_in_the_evening_the_next_night_counts(self):
        self.usual(300)
        self.assertIn("would not end before that", self.started(23, 0))
        self.assertEqual("started", self.started(21, 0))

    def test_without_known_runs_the_workflows_own_limit_counts(self):
        self.assertIn("would not end before that", self.started(1, 5))
        self.assertEqual("started", self.started(0, 55))

    def test_after_three_it_waits_for_the_run_and_not_for_the_noop(self):
        self.usual(20)
        three = datetime(2026, 1, 5, 3, 0, 20, tzinfo=EASTERN)
        self.assertEqual("Waits for today's 3:00 AM run.", self.started(3, 1))
        self.github.add(status="completed", conclusion="success", minutes=0.2, began=three)
        self.assertEqual("Waits for today's 3:00 AM run.", self.started(3, 5))
        self.github.add(status="completed", conclusion="failure", minutes=1, began=three)
        self.assertEqual("started", self.started(3, 10))

    def test_a_published_report_of_today_ends_the_wait(self):
        self.usual(20)
        day = self.live.parent / TODAY
        day.mkdir()
        (day / "summary.json").write_text("{}")
        self.assertEqual("started", self.started(3, 40))

    def test_the_wait_ends_when_the_watchdog_gives_up(self):
        self.usual(20)
        self.assertIn("Waits", self.started(9, 59))
        self.assertEqual("started", self.started(10, 0))


class EndOfRunTest(RerunCase):
    def ended(self, conclusion="failure", steps=(), logs=()):
        self.ask()
        self.advance()
        run = self.github.runs[0]
        self.github.steps[run["id"]], self.github.logs = list(steps), list(logs)
        self.github.end(run, conclusion)
        self.advance()
        [row] = self.queue()
        return row

    def test_a_report_that_fails_its_check_says_why(self):
        row = self.ended(steps=[(3, "Set up", "completed", "success"),
                                (9, "Run pipeline", "completed", "failure")], logs=[
            "2026-01-05 14:00:00 - __main__ - ERROR - PIPELINE COMPLETED WITH MISSING CRITICAL CONTENT",
            f"2026-01-05 14:00:00 - __main__ - ERROR -   - {REASON}"])
        self.assertEqual("invalid", row["state"])
        self.assertTrue(row["reason"])
        self.assertEqual("https://gh/job/1#step:9:1", row["html_url"])
        self.assertIsNone(self.review(row["id"])["report"])

    def test_a_run_that_failed_names_the_step_and_the_pipelines_last_word(self):
        row = self.ended(steps=[(9, "Run pipeline", "completed", "failure")], logs=[
            "2026-01-05 14:00:00 - __main__ - ERROR - Pipeline failed: batch_5: HTTPStatusError"])
        self.assertEqual("failed", row["state"])
        self.assertEqual("The run failed at “Run pipeline”. batch_5: HTTPStatusError", row["reason"])

    def test_asking_again_takes_the_failed_one_off_the_screens(self):
        self.ended("cancelled")
        self.ask(OTHER)
        self.assertEqual(2, len(self.queue()))
        self.ask()
        self.assertEqual([(OTHER, "waiting"), (DATE, "waiting")], self.states())

    def test_cancelled_on_github(self):
        self.assertEqual("The run was cancelled on GitHub.", self.ended("cancelled")["reason"])

    def test_no_report_was_uploaded(self):
        self.assertEqual("The run ended without uploading a report.", self.ended("success")["reason"])

    def test_an_uploaded_report_is_checked_again_here(self):
        job = self.finished(report(DATE, "newer", webp("new"), executive_summary="short"))
        [row] = self.queue()
        self.assertEqual(("invalid", 1.25), (row["state"], row["cost_usd"]))
        self.assertFalse((self.reruns.root / f"{DATE}-001").exists())
        self.call("POST", f"/api/reviews/{job}/publish", 409, report_id="x", live_id="x")

    def test_a_report_for_another_date_is_no_report(self):
        self.finished(report(OTHER, "newer", webp("new")))
        [row] = self.queue()
        self.assertEqual(("failed", "The uploaded report is for another date."),
                         (row["state"], row["reason"]))

    def test_a_download_that_breaks_off_is_tried_again(self):
        self.ask()
        self.advance()
        self.github.end(self.github.runs[0], files=report(DATE, "newer", webp("new")))
        with patch.object(self.github, "download_artifact", side_effect=GitHubError("broke off")):
            self.advance()
        self.assertEqual("fetching", self.queue()[0]["state"])
        self.advance()
        self.assertEqual("ready", self.queue()[0]["state"])


class ReviewTest(RerunCase):
    def test_both_reports_side_by_side(self):
        before = {path.name: path.read_bytes() for path in self.live.iterdir()}
        shown = self.review(self.finished())
        self.assertEqual(("ready", 1.25, 900), (shown["state"], shown["cost_usd"], shown["seconds"]))
        both = shown["report"]
        self.assertFalse(both["live_changed"])
        self.assertEqual(["newer topic 0", "newer topic 1", "newer topic 2"], both["new"]["stories"])
        self.assertEqual("live topic 0", both["live"]["stories"][0])
        twitter = next(row for row in both["sources"] if row["name"] == "twitter")
        self.assertEqual((0, 30), (twitter["live"]["count"], twitter["new"]["count"]))
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.live.iterdir()},
                         "a finished run changes nothing that is live")

    def test_the_new_page_shows_the_new_report_and_nothing_else_of_that_date(self):
        job = self.finished()
        base = f"/preview/rerun-{DATE}-001/data"
        shown = self.review(job)["report"]
        self.assertEqual(webp("new"), self.client.get(shown["new"]["hero_url"]).content)
        summary = self.client.get(f"{base}/{DATE}/summary.json").json()
        self.assertEqual("newer", summary["hero_image_prompt"])
        self.assertEqual(404, self.client.get(f"{base}/{DATE}/replay-stream.json.gz").status_code)
        self.assertEqual(404, self.client.get(f"{base}/%2e%2e/%2e%2e/config/x.yaml").status_code)
        dates = self.client.get(f"{base}/index.json").json()["dates"]
        self.assertIn(DATE, [entry["date"] for entry in dates])
        page = self.client.get(shown["page_url"]).text
        self.assertIn(f'data-aatf-data-base="/preview/rerun-{DATE}-001"', page)
        self.assertIn("New report for January 2, 2026, not published", page)
        self.call("DELETE", f"/api/reviews/{job}")
        self.assertEqual(404, self.client.get(f"{base}/{DATE}/summary.json").status_code)
        self.assertEqual(404, self.client.get(shown["page_url"]).status_code)

    def test_a_date_without_a_live_report(self):
        shown = self.review(self.finished(date=OTHER))
        self.assertIsNone(shown["report"]["live"])
        self.assertIsNone(shown["report"]["sources"][0]["live"])

    def test_discarding_deletes_the_new_report_only(self):
        job = self.finished()
        self.call("DELETE", f"/api/reviews/{job}")
        self.assertEqual([], self.queue())
        self.assertEqual([], list(self.reruns.root.iterdir()))
        self.assertEqual(webp("live"), (self.live / "hero.webp").read_bytes())
        self.call("DELETE", f"/api/reviews/{job}", 409)
        self.ask()  # and the date can be asked for again

    def test_an_old_report_expires_and_says_so(self):
        self.finished()
        self.assertEqual(0, self.reruns.reap(now=NOW + timedelta(days=6)))
        self.assertEqual(1, self.reruns.reap(now=NOW + timedelta(days=8)))
        [row] = self.queue()
        self.assertEqual("expired", row["state"])
        self.assertIn("Nobody reviewed it for 7 days", row["reason"])


class PublishTest(RerunCase):
    def setUp(self):
        super().setUp()
        self.job = self.finished()
        self.name = f"{DATE}-001"
        self.shown = self.review(self.job)["report"]
        self.host.heroes = self.reruns.root  # FakeHost reads and writes there now

    def publish(self, expected=200, **seen):
        body = {"report_id": self.shown["id"], "live_id": self.shown["live_id"], **seen}
        return self.call("POST", f"/api/reviews/{self.job}/publish", expected, **body)

    def result(self, outcome="published", **fields):
        asked = self.host.read(self.name, "publish.json")
        self.host.write(self.name, "published.json", {
            "job": asked["job"], "outcome": outcome, "reason": "", "commit": "c" * 40,
            "generated_at": f"{DATE}T05:00:00", "hero_image_url": f"/data/{DATE}/hero.webp?v=5",
            **fields})
        self.host.end("publish-rerun", self.name)

    def test_it_is_live_only_when_the_public_site_returns_it(self):
        self.assertEqual("saving", self.publish()["state"])
        self.assertEqual([("publish-rerun", "operator@example.com", self.name)], self.host.started)
        asked = self.host.read(self.name, "publish.json")
        self.assertEqual({
            "job": asked["job"], "rerun": self.job, "run_id": 100, "report": self.shown["id"],
            "live": self.shown["live_id"], "hero": None}, asked)
        self.result()
        path = f"/data/{DATE}/summary.json"
        self.public[path] = (self.live / "summary.json").read_bytes()
        self.assertEqual("deploying", self.review(self.job)["state"])
        self.public[path] = report(DATE, "newer", webp("new"))["summary.json"]
        self.assertEqual("live", self.review(self.job)["state"])
        self.assertEqual([], self.queue())
        self.assertFalse((self.reruns.root / self.name).exists())

    def test_a_refusal_of_the_host_brings_the_review_back(self):
        self.publish()
        self.result("refused", reason="The live report changed.")
        shown = self.review(self.job)
        self.assertEqual(("ready", "The live report changed."),
                         (shown["state"], shown["publish_error"]))
        self.publish()

    def test_a_live_report_that_changed_needs_a_choice_first(self):
        (self.live / "hero.webp").write_bytes(webp("edited since"))
        self.assertIn("live report changed", self.publish(409)["detail"])
        self.shown = self.review(self.job)["report"]
        self.assertTrue(self.shown["live_changed"])
        self.assertIn("live report changed", self.publish(409)["detail"])
        self.call("POST", f"/api/reviews/{self.job}/keep", 409, live_id="another")
        self.call("POST", f"/api/reviews/{self.job}/keep", live_id=self.shown["live_id"])
        self.assertFalse(self.review(self.job)["report"]["live_changed"])
        self.publish()

    def test_only_the_report_on_the_screen_is_published(self):
        self.publish(409, report_id="another")
        self.assertEqual([], self.host.started)

    def test_not_while_a_run_is_about_to_publish(self):
        run = self.github.add()
        self.assertIn("about to publish", self.publish(409)["detail"])
        run.update(status="completed", conclusion="success")
        self.github.down = "GitHub 500"
        self.publish(502)
        self.github.down = None
        self.github.add(OTHER, "panel 99")  # publishes nothing by itself
        self.publish()

    def test_a_unit_that_does_not_start_leaves_the_review_open(self):
        self.host.refuse = "sudo said no"
        self.publish(502)
        self.assertEqual("ready", self.review(self.job)["state"])


class ReviewHeroTest(RerunCase):
    """The hero of a new report is edited before the report is published."""

    def setUp(self):
        super().setUp()
        self.job = self.finished()
        self.name = f"{DATE}-001"

    def hero(self):
        return self.call("GET", f"/api/heroes/{DATE}?review={self.name}")

    def make(self, image=webp("edited"), **body):
        body = {"mode": "edit", "instructions": "Remove the box.", "start_from": "live",
                "review": self.name, **body}
        self.call("POST", f"/api/heroes/{DATE}/drafts", **body)
        draft = self.host.started[-1][2]
        self.host.made(draft, image)
        return draft

    def test_a_draft_starts_from_the_new_hero_and_ends_in_the_new_report(self):
        self.assertEqual(hashlib.sha256(webp("new")).hexdigest(), self.hero()["live"]["sha256"])
        draft = self.make()
        self.assertEqual(webp("new"), (self.heroes.root / draft / "start.webp").read_bytes())
        [shown] = self.hero()["drafts"]
        self.assertEqual([], self.get()["drafts"], "the live report's screen does not show it")
        drafts = f"/api/heroes/{DATE}/drafts/1"
        self.call("POST", f"{drafts}/publish", 409, draft_sha256=shown["sha256"], live_sha256="x")
        before = self.review(self.job)["report"]
        self.call("POST", f"{drafts}/use", 409, draft_sha256="another")
        self.call("POST", f"{drafts}/use", draft_sha256=shown["sha256"])
        after = self.review(self.job)["report"]
        self.assertTrue(after["new"]["hero_edited"])
        self.assertNotEqual(before["id"], after["id"])
        self.assertEqual(webp("edited"), self.client.get(after["new"]["hero_url"]).content)
        publish = f"/api/reviews/{self.job}/publish"
        self.call("POST", publish, 409, report_id=before["id"], live_id=before["live_id"])
        self.call("POST", publish, report_id=after["id"], live_id=after["live_id"])
        asked = json.loads((self.reruns.root / self.name / "publish.json").read_text())
        self.assertEqual("ONLY this: x", asked["hero"]["hero_image_prompt"])

    def test_back_to_the_hero_that_the_run_made(self):
        self.make()
        [shown] = self.hero()["drafts"]
        self.call("POST", f"/api/heroes/{DATE}/drafts/1/use", draft_sha256=shown["sha256"])
        after = self.call("DELETE", f"/api/reviews/{self.job}/hero")["report"]
        self.assertFalse(after["new"]["hero_edited"])
        self.assertEqual(webp("new"), self.client.get(after["new"]["hero_url"]).content)

    def test_a_new_image_is_drawn_from_the_new_report(self):
        draft = self.make(mode="new", instructions="")
        summary = json.loads((self.heroes.root / draft / "summary.json").read_text())
        self.assertEqual("newer", summary["hero_image_prompt"])

    def test_nothing_is_left_when_the_review_is_over(self):
        draft = self.make()
        self.call("DELETE", f"/api/reviews/{self.job}")
        self.call("GET", f"/api/heroes/{DATE}?review={self.name}", 409)
        for path in (f"/preview/hero-{draft}/data/{DATE}/summary.json",
                     f"/?preview=hero-{draft}&date={DATE}"):
            self.assertEqual(404, self.client.get(path).status_code, path)


class RunsOfADateTest(RerunCase):
    def test_every_run_belongs_to_the_date_it_was_for(self):
        self.github.add(DATE, "x", "completed", "success", began=NOW - timedelta(hours=3))
        self.github.add(OTHER, "x", "completed", "success", began=NOW - timedelta(hours=2))
        self.finished()
        answer = self.call("GET", f"/api/days/{DATE}/runs")
        self.assertEqual([("panel", "ready", 1.25), (None, "unpublished", None)],
                         [(r["by"], r["result"], r["cost_usd"]) for r in answer["runs"]])
        runs = self.call("GET", "/api/dashboard/runs")["runs"]
        self.assertEqual([DATE, OTHER, DATE], [run["report_date"] for run in runs])
        self.assertEqual([1.25, None, None], [run["cost_usd"] for run in runs])

    def test_a_published_run_says_which_sources_it_was_without(self):
        summary = json.loads(report(DATE, "live")["summary.json"])
        summary["collection_status"]["social_platforms"][0].update(status="failed", count=0)
        (self.live / "summary.json").write_text(json.dumps(summary))
        self.commit("data: Auto-update without Twitter")
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, check=True,
                              capture_output=True, text=True).stdout.strip()
        reports = self.app.state.reruns._reports
        self.assertEqual({"without": ["Twitter"], "little": []}, reports.missing_at(DATE, head))
        self.assertIsNone(reports.missing_at(DATE, "0" * 40))

    def test_what_the_dialog_says(self):
        self.finished()
        offer = self.call("GET", f"/api/days/{OTHER}/rerun")
        self.assertEqual(({"runs": 1, "newest": True, "low": 1.25, "high": 1.25}, [], False),
                         (offer["costs"], offer["ahead"], offer["live"]))
        self.ask(OTHER)
        self.assertEqual(["Jan 3"], self.call("GET", f"/api/days/{TODAY}/rerun")["ahead"])
        self.github.down = "GitHub 500"
        offer = self.call("GET", f"/api/days/{TODAY}/rerun")
        self.assertEqual((None, "GitHub 500"), (offer["costs"], offer["error"]))


if __name__ == "__main__":
    unittest.main()
