"""Which report a run was for, what it cost, and how the panel talks to GitHub.

The runs are shaped as api.github.com returns them. Nothing here uses the network.

  python3 -m unittest tests.admin_runs_test -v
"""

import hashlib
import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx

from admin_service import github as github_module
from admin_service.github import ACTIVE, GitHubClient, GitHubError
from admin_service.runs import Runs, asked_for
from admin_service.store import AdminStore

DAY = "web/data/2026-12-29"


def run(number, title="Daily Pipeline", event="workflow_dispatch", start="2026-12-30T14:00:00Z",
        end="2026-12-30T14:20:00Z", status="completed", conclusion="success"):
    return {"id": number, "status": status, "conclusion": conclusion, "event": event,
            "display_title": title, "created_at": start, "updated_at": end,
            "html_url": f"https://gh/{number}"}


class AskedForTest(unittest.TestCase):
    def test_the_date_and_who_asked(self):
        for expected, given in (
            (("2026-12-29", "panel 7"), run(1, "Daily Pipeline · 2026-12-29 · panel 7")),
            (("2026-12-30", "watchdog"), run(1, "Daily Pipeline · 2026-12-30 · watchdog")),
            (("2026-12-30", None), run(1, "Daily Pipeline · today · workflow_dispatch")),
            (("2026-12-30", "schedule"), run(1, "Daily Pipeline · today · schedule", "schedule")),
            (("2026-12-30", "schedule"), run(1, event="schedule")),  # before runs had names
            # 3 AM UTC is still the evening before in the East.
            (("2026-12-29", "schedule"), run(1, event="schedule", start="2026-12-30T03:00:00Z")),
            ((None, None), run(1)),
            ((None, None), run(1, "Daily Pipeline · 2026-99-99 · panel 7x")),
        ):
            with self.subTest(given["display_title"]):
                self.assertEqual(expected, asked_for(given))


class RunsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.store = AdminStore(self.tmp / "admin.sqlite3")
        self.addCleanup(self.store.close)
        self.github = GitHubClient("o/r", "token")
        self.runs = Runs(self.github, self.store, self.repo)

    def git(self, *args, when="2026-12-30T14:19:00Z"):
        subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], cwd=self.repo, check=True,
                       capture_output=True, env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin",
                                                 "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when})

    def published(self, cost, when="2026-12-30T14:19:00Z", body="", date="2026-12-29"):
        day = self.repo / "web/data" / date
        day.mkdir(parents=True, exist_ok=True)
        (day / "replay-index.json").write_text(json.dumps({"run": {"total_cost_usd": cost}}))
        self.git("add", "-A")
        self.git("commit", "-qm", f"data: Auto-update {date}\n\n{body}", when=when)

    def artifact(self, files, name="pipeline-diagnostics"):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            for path, content in files.items():
                archive.writestr(path, json.dumps(content))
        self.enterContext(patch.object(self.github, "artifacts", return_value=[
            {"id": 5, "name": name, "size": 1, "digest": "", "expired": False, "run_id": 1}]))
        self.enterContext(patch.object(
            self.github, "open_artifact", side_effect=lambda a: zipfile.ZipFile(data)))


class DescribeTest(RunsCase):
    def test_runs_of_one_day_keep_their_own_date_and_cost(self):
        """2026-12-30: a re-run of the 29th was listed as the 30th, with its cost."""
        self.published(1.25)
        self.published(0.9, when="2026-12-30T15:10:00Z", date="2026-12-30")
        first, second, neither = self.runs.describe([
            run(1), run(2, start="2026-12-30T15:00:00Z", end="2026-12-30T15:15:00Z"),
            run(3, start="2026-12-30T16:00:00Z", end="2026-12-30T16:30:00Z")])
        self.assertEqual(("2026-12-29", 1.25), (first["report_date"], first["cost_usd"]))
        self.assertEqual(("2026-12-30", 0.9), (second["report_date"], second["cost_usd"]))
        self.assertEqual((None, None, None),
                         (neither["report_date"], neither["cost_usd"], neither["commit"]))

    def test_what_the_panel_published_was_not_pushed_by_a_run(self):
        self.published(1.25, body="Published from the admin panel (job 1, re-run 2, run 3).")
        [described] = self.runs.describe([run(1)])
        self.assertIsNone(described["commit"])

    def test_a_panel_run_never_gets_the_commit_of_another_run(self):
        self.published(1.25)
        [described] = self.runs.describe([run(1, "Daily Pipeline · 2026-12-29 · panel 7")])
        self.assertEqual(("2026-12-29", None), (described["report_date"], described["commit"]))

    def test_the_cost_of_an_unpublished_run_is_read_once(self):
        self.artifact({
            "data/processed/cost_report_2026-12-28.json": {"cost": {"total": 1.167585}},
            "data/processed/orchestrator_result_2026-12-28.json": {
                "hero_image_usage": {"cost_usd": 0.079266, "model": "m"}}})
        self.runs.describe([run(1)])
        self.assertTrue(self.runs.learn())
        self.assertFalse(self.runs.learn())
        [described] = self.runs.describe([run(1)])
        self.assertEqual(("2026-12-28", 1.246851), (described["report_date"], described["cost_usd"]))

    def test_an_artifact_of_another_date_gives_no_cost(self):
        self.artifact({"cost_report_2026-12-28.json": {"cost": {"total": 9}}})
        self.assertEqual(("2026-12-30", None), self.runs.read_diagnostics(1, "2026-12-30"))

    def test_an_unread_artifact_leaves_the_cost_unknown(self):
        self.runs.describe([run(1)])
        with patch.object(self.github, "artifacts", side_effect=GitHubError("403")):
            self.assertTrue(self.runs.learn())
        self.assertIsNone(self.runs.describe([run(1)])[0]["cost_usd"])
        self.assertFalse(self.runs.learn(), "it is not asked for again every round")

    def test_noops_and_failures_do_not_count_as_usual(self):
        noop = run(1, end="2026-12-30T14:00:15Z")
        failed = run(2, end="2026-12-30T14:03:00Z", conclusion="failure")
        self.assertEqual(1200, Runs.typical([noop, failed, run(3)]))
        self.assertIsNone(Runs.typical([noop, failed]))


class ClientTest(unittest.TestCase):
    """GitHubClient against an httpx transport that plays both hosts."""

    def setUp(self):
        self.asked = []
        transport, real = httpx.MockTransport(self.answer), httpx.Client

        def request(method):
            def send(url, *, follow_redirects=False, timeout=None, **more):
                with real(transport=transport, follow_redirects=follow_redirects) as client:
                    return client.request(method, url, **more)
            return send

        for name, value in (
            ("get", request("GET")), ("post", request("POST")),
            ("stream", lambda method, url, timeout=None: real(transport=transport).stream(method, url)),
            ("Client", lambda timeout=None: real(transport=transport)),
        ):
            self.enterContext(patch.object(github_module.httpx, name, value))
        self.client, self.data, self.replies = GitHubClient("o/r", "secret"), b"", {}

    def answer(self, request):
        self.asked.append(request)
        if request.url.host == "files.test":
            held = request.headers.get("range")
            if held:
                first, last = map(int, held.removeprefix("bytes=").split("-"))
                return httpx.Response(206, content=self.data[first:last + 1])
            return httpx.Response(200, content=self.data)
        if request.url.path.endswith(("/zip", "/logs")):
            return httpx.Response(302, headers={"Location": "https://files.test/x?sig=1"})
        status, body = self.replies.get(request.url.path.split("/repos/o/r")[1], (404, {}))
        return httpx.Response(status, json=body)

    def test_a_dispatch_returns_the_run(self):
        path = "/actions/workflows/daily-pipeline.yml/dispatches"
        self.replies[path] = (200, {"workflow_run_id": 9, "html_url": "https://gh/9"})
        self.assertEqual({"id": 9, "html_url": "https://gh/9"},
                         self.client.dispatch("daily-pipeline.yml", {"target_date": "2026-12-29"}))
        self.assertEqual({"ref": "main", "inputs": {"target_date": "2026-12-29"},
                          "return_run_details": True}, json.loads(self.asked[0].content))

    def test_only_an_answer_that_leaves_it_open_is_uncertain(self):
        path = "/actions/workflows/daily-pipeline.yml/dispatches"
        for status, uncertain in ((422, False), (403, False), (500, True), (502, True)):
            self.replies[path] = (status, {})
            with self.subTest(status), self.assertRaises(GitHubError) as raised:
                self.client.dispatch("daily-pipeline.yml", {})
            self.assertEqual(uncertain, raised.exception.uncertain)

    def test_every_active_state_is_asked_for(self):
        self.replies["/actions/workflows/daily-pipeline.yml/runs"] = (200, {"workflow_runs": [run(1)]})
        self.assertEqual([1], [found["id"] for found in self.client.active_runs()])
        self.assertEqual(list(ACTIVE), [request.url.params["status"] for request in self.asked])

    def artifact(self, **fields):
        return {"id": 5, "size": len(self.data), "expired": False, "run_id": 1,
                "digest": f"sha256:{hashlib.sha256(self.data).hexdigest()}", **fields}

    def test_the_token_never_goes_to_the_other_host(self):
        self.data = b"zip" * 100_000
        with tempfile.TemporaryDirectory() as tmp:
            self.client.download_artifact(self.artifact(), Path(tmp) / "a.zip")
            self.assertEqual(self.data, (Path(tmp) / "a.zip").read_bytes())
        self.assertEqual("Bearer secret", self.asked[0].headers["authorization"])
        self.assertNotIn("authorization", self.asked[1].headers)

    def test_a_download_that_differs_is_refused(self):
        self.data = b"zip"
        with tempfile.TemporaryDirectory() as tmp:
            for wrong in ({"digest": "sha256:0"}, {"digest": ""}, {"size": 2}, {"size": 4}):
                with self.subTest(wrong), self.assertRaises(GitHubError):
                    self.client.download_artifact(self.artifact(**wrong), Path(tmp) / "a.zip")

    def test_a_file_inside_an_artifact_is_read_without_the_rest(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("big", bytes(3_000_000))
            archive.writestr("small", b"wanted")
        self.data = data.getvalue()
        with self.client.open_artifact(self.artifact()) as archive:
            self.assertEqual(b"wanted", archive.read("small"))
        fetched = sum(int(b) - int(a) + 1 for a, b in (
            request.headers["range"].removeprefix("bytes=").split("-") for request in self.asked[1:]))
        self.assertLess(fetched, 300_000)

    def test_a_log_comes_line_by_line_without_githubs_timestamps(self):
        self.data = b"2026-12-30T14:00:00.1234567Z first\n2026-12-30T14:00:01.1234567Z   - second\n"
        self.assertEqual(["first", "  - second"], list(self.client.log_lines(3)))


if __name__ == "__main__":
    unittest.main()
