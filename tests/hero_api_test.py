"""Hero drafts in the admin service: making, reviewing, publishing.

The host units are played by FakeHost, which writes what scripts/hero_draft.py
and scripts/publish_hero.sh write. Those have tests of their own.

  python3 -m unittest tests.hero_api_test -v
"""

import hashlib
import json
import logging
import os
import stat
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from admin_service.actions import ActionError, ActionStatus
from admin_service.auth import Principal
from tests.admin_api_test import AJAX, DATE, ORIGIN, SIGNED_IN, AdminApiCase

LIVE = b"live hero"
SUMMARY = {"date": DATE, "executive_summary": "text",
           "hero_image_url": f"/data/{DATE}/hero.webp?v=1",
           "hero_image_prompt": "old", "hero_image_usage": None}
TYPED = "Remove \"the\" box; $(id) `id`\n{\"outcome\": \"forged\"}\u2028é"
SAME = "The image service returned the same picture."


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FakeHost:
    """Starts, runs and ends the two hero units on request."""

    def __init__(self, heroes):
        self.heroes, self.started, self.states, self.refuse = heroes, [], {}, None

    def start(self, action, principal, arg=None):
        if self.refuse:
            raise ActionError(self.refuse)
        unit = f"aatf-{action}@{arg}.service"
        self.started.append((action, principal, arg))
        self.states[unit] = ("activating", "success", None, False)
        return unit

    def status(self, unit):
        return ActionStatus(unit, *self.states.get(unit, ("inactive", "success", 0, True)))

    def end(self, action, draft, result="success", code=0):
        state = "inactive" if result == "success" else "failed"
        self.states[f"aatf-{action}@{draft}.service"] = (state, result, code, True)

    def write(self, draft, name, data):
        (self.heroes / draft / name).write_bytes(
            data if isinstance(data, bytes) else json.dumps(data).encode())

    def read(self, draft, name):
        return json.loads((self.heroes / draft / name).read_text())

    def made(self, draft, image, changed=0.05):
        job = self.read(draft, "request.json")["job"]
        self.write(draft, "hero.webp", image)
        if changed is not None:
            self.write(draft, "highlight.webp", b"dimmed " + image)
        self.write(draft, "result.json", {
            "job": job, "outcome": "ready", "reason": "", "sha256": sha(image),
            "changed": changed, "hero_image_prompt": "ONLY this: x",
            "hero_image_usage": {"cost_usd": 0.08}})
        self.end("hero-regen", draft)

    def not_made(self, draft, outcome="unchanged", reason=SAME):
        job = self.read(draft, "request.json")["job"]
        self.write(draft, "result.json", {"job": job, "outcome": outcome, "reason": reason})
        self.end("hero-regen", draft, "exit-code", 1)


class HeroCase(AdminApiCase):
    env = {"ADMIN_PUBLIC_SITE_URL": "https://site.test"}

    def setUp(self):
        super().setUp()
        self.repo = self.live.parents[2]
        self.write_live(LIVE)
        (self.live / "news.json").write_text("[1]")
        self.git("init", "-q")
        self.commit("data: Auto-update 2026-01-02")
        self.client.headers.update({**SIGNED_IN, **AJAX, "Origin": ORIGIN})
        self.heroes = self.app.state.heroes
        self.host = FakeHost(self.heroes.root)
        self.start.side_effect = self.host.start
        self.enterContext(patch.object(self.app.state.runner, "status", self.host.status))
        self.logs = self.enterContext(
            patch.object(self.app.state.runner, "logs", return_value=[]))

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args],
                       cwd=self.repo, check=True, capture_output=True)

    def commit(self, subject):
        self.git("add", "-A")
        self.git("commit", "-qm", subject)

    def write_live(self, image, **fields):
        (self.live / "hero.webp").write_bytes(image)
        (self.live / "summary.json").write_text(json.dumps({**SUMMARY, **fields}))

    def get(self, path=""):
        response = self.client.get(f"/api/heroes/{DATE}{path}")
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def make(self, expected=200, date=DATE, **body):
        body = {"mode": "edit", "instructions": "Remove the box.", "start_from": "live", **body}
        response = self.client.post(f"/api/heroes/{date}/drafts", json=body)
        self.assertEqual(expected, response.status_code, response.text)
        return response.json()

    def draft(self, image=b"draft one", **body):
        """Ask for a draft and let the host make it."""
        self.make(**body)
        name = self.host.started[-1][2]
        self.host.made(name, image)
        return name

    def publish(self, number, expected=200, draft=None, live=None):
        page = self.get()
        [shown] = [d for d in page["drafts"] if d["number"] == number]
        response = self.client.post(f"/api/heroes/{DATE}/drafts/{number}/publish", json={
            "draft_sha256": draft or shown["sha256"],
            "live_sha256": live or page["live"]["sha256"]})
        self.assertEqual(expected, response.status_code, response.text)
        return response.json()


class MakingTest(HeroCase):
    def test_nothing_made_yet(self):
        page = self.get()
        self.assertTrue(page["report"])
        self.assertEqual(sha(LIVE), page["live"]["sha256"])
        self.assertEqual("pipeline", page["live"]["made_by"])
        self.assertEqual(([], [], None, None),
                         (page["drafts"], page["versions"], page["attempt"], page["publish"]))

    def test_a_date_without_a_report(self):
        response = self.client.get("/api/heroes/2020-01-01").json()
        self.assertEqual((False, None), (response["report"], response["live"]))
        self.make(404, date="2020-01-01")
        for bad in ("2026-13-01", "x", "2026-1-2"):
            self.assertEqual(400, self.client.get(f"/api/heroes/{bad}").status_code)

    def test_the_typed_text_goes_only_into_the_request_file(self):
        with self.assertLogs("admin_service", logging.INFO) as logs:
            self.make(instructions=TYPED)
        self.assertEqual([("hero-regen", "operator@example.com", f"{DATE}-001")],
                         self.host.started)
        request = self.host.read(f"{DATE}-001", "request.json")
        self.assertEqual((TYPED, "edit", DATE, 1), tuple(
            request[key] for key in ("instructions", "mode", "date", "number")))
        self.assertEqual(LIVE, (self.heroes.root / f"{DATE}-001" / "start.webp").read_bytes())
        for line in logs.output:
            self.assertTrue(line.isprintable(), line)

    def test_the_host_user_can_write_into_the_folder(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.make()
        folder = self.heroes.root / f"{DATE}-001"
        for path in (self.heroes.root, folder):
            self.assertEqual(0o2770, stat.S_IMODE(path.stat().st_mode))
        for path in folder.iterdir():
            self.assertTrue(path.stat().st_mode & stat.S_IRGRP)

    def test_making_then_a_draft(self):
        attempt = self.make()["attempt"]
        self.assertEqual(("making", 1, "Remove the box."),
                         (attempt["state"], attempt["number"], attempt["instructions"]))
        self.assertGreaterEqual(attempt["elapsed"], 0)
        self.assertEqual([], self.get()["drafts"])
        self.host.made(f"{DATE}-001", b"draft one", 0.0484)
        page = self.get()
        self.assertIsNone(page["attempt"])
        [draft] = page["drafts"]
        self.assertEqual((1, "edit", "Remove the box.", 0.0484, sha(b"draft one")), tuple(
            draft[k] for k in ("number", "mode", "instructions", "changed", "sha256")))
        self.assertEqual({"kind": "live"}, draft["start"])
        self.assertFalse(draft["live_changed"] or draft["is_live"])

    def test_one_at_a_time_per_date(self):
        self.make()
        self.make(409)
        self.assertEqual(1, len(self.host.started))

    def test_no_draft_was_made(self):
        self.make()
        self.host.not_made(f"{DATE}-001")
        page = self.get()
        self.assertEqual([], page["drafts"])
        self.assertEqual(("failed", SAME, "Remove the box."),
                         tuple(page["attempt"][k] for k in ("state", "reason", "instructions")))
        self.assertEqual(404, self.client.get(
            f"/preview/hero-{DATE}-001/data/{DATE}/hero.webp").status_code)
        # The number was never a draft, so the next try gets it and starts clean.
        self.make()
        attempt = self.get()["attempt"]
        self.assertEqual(("making", 1), (attempt["state"], attempt["number"]))

    def test_a_job_that_ended_without_a_result(self):
        for result, said in (("timeout", "too long"), ("oom-kill", "oom-kill"),
                             ("success", "no result")):
            with self.subTest(result):
                self.make()
                self.host.write(f"{DATE}-001", "hero.webp", b"half")
                self.host.end("hero-regen", f"{DATE}-001", result, 0)
                page = self.get()
                self.assertEqual(("failed", []), (page["attempt"]["state"], page["drafts"]))
                self.assertIn(said, page["attempt"]["reason"])

    def test_an_error_before_the_script_started_is_quoted(self):
        self.logs.return_value = ["Failed to load environment files: No such file"]
        self.make()
        self.host.end("hero-regen", f"{DATE}-001", "resources", 0)
        self.assertIn("environment files", self.get()["attempt"]["reason"])

    def test_a_result_of_an_earlier_job_does_not_count(self):
        self.make()
        self.host.write(f"{DATE}-001", "hero.webp", b"other")
        self.host.write(f"{DATE}-001", "result.json", {"job": 999, "outcome": "ready"})
        self.assertEqual("making", self.get()["attempt"]["state"])

    def test_an_unreadable_unit_is_unknown_and_not_done(self):
        self.make()
        unit = f"aatf-hero-regen@{DATE}-001.service"
        self.host.states[unit] = ("unknown", "unknown", None, False)
        self.assertEqual("unknown", self.get()["attempt"]["state"])

    def test_a_job_that_could_not_start(self):
        self.host.refuse = "sudo: not allowed"
        self.make(502)
        attempt = self.get()["attempt"]
        self.assertEqual("failed", attempt["state"])
        self.assertIn("not allowed", attempt["reason"])

    def test_bad_requests(self):
        for body in ({"instructions": "  \n"}, {"mode": "other"},
                     {"start_from": "draft:7"}, {"start_from": "version:" + "a" * 40},
                     {"start_from": "../../etc"}):
            with self.subTest(body):
                self.make(400, **body)
        self.make(422, instructions=5)
        self.assertEqual([], self.host.started)

    def test_a_new_image_needs_no_description(self):
        self.make(mode="new", instructions="")
        self.host.made(f"{DATE}-001", b"new image", None)
        [draft] = self.get()["drafts"]
        self.assertEqual(("new", None, None, None), tuple(
            draft[k] for k in ("mode", "changed", "highlight_url", "start")))

    def test_starting_from_a_draft_or_an_earlier_version(self):
        [old] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True,
                               capture_output=True).stdout.split()
        self.write_live(b"second hero")
        self.commit("Publish hero for 2026-01-02")
        self.write_live(b"third hero")
        self.commit("Remove white boxes from the hero")
        self.write_live(b"second hero")
        self.commit("back to the second")
        page = self.get()
        self.assertEqual("other", page["live"]["made_by"])
        self.assertEqual("back to the second", page["live"]["subject"])
        self.assertEqual(["Remove white boxes from the hero", "data: Auto-update 2026-01-02"],
                         [v["subject"] for v in page["versions"]])
        self.assertEqual(old, page["versions"][1]["commit"])
        self.assertEqual(LIVE, self.client.get(page["versions"][1]["url"]).content)

        self.draft(b"from version", start_from=f"version:{old}")
        self.assertEqual(LIVE, (self.heroes.root / f"{DATE}-001/start.webp").read_bytes())
        self.draft(b"from draft", start_from="draft:1")
        self.assertEqual(b"from version",
                         (self.heroes.root / f"{DATE}-002/start.webp").read_bytes())
        self.assertEqual([{"kind": "draft", "number": 1}, {"kind": "version", "commit": old}],
                         [d["start"] for d in self.get()["drafts"]])

    def test_a_checkout_whose_history_cannot_be_read(self):
        os.rename(self.repo / ".git", self.repo / "gone")
        page = self.get()
        self.assertIsNone(page["versions"])
        self.assertEqual(("unknown", sha(LIVE)),
                         (page["live"]["made_by"], page["live"]["sha256"]))

    def test_discarding(self):
        self.draft(b"one")
        self.draft(b"two")
        self.assertEqual(200, self.client.delete(f"/api/heroes/{DATE}/drafts/2").status_code)
        self.assertEqual([1], [d["number"] for d in self.get()["drafts"]])
        self.assertEqual(404, self.client.delete(f"/api/heroes/{DATE}/drafts/2").status_code)
        self.assertEqual(LIVE, (self.live / "hero.webp").read_bytes())
        self.make()  # number 2 was a draft once, so this one is 3
        self.assertEqual(3, self.get()["attempt"]["number"])
        self.assertEqual(404, self.client.delete(f"/api/heroes/{DATE}/drafts/3").status_code)

    def test_old_drafts_are_removed_and_running_ones_are_not(self):
        self.draft(b"one")
        self.make()
        later = datetime.now(timezone.utc) + timedelta(days=8)
        self.assertEqual(1, self.heroes.reap(now=later))
        page = self.get()
        self.assertEqual(([], 2), (page["drafts"], page["attempt"]["number"]))


class PagePreviewTest(HeroCase):
    def test_the_report_with_the_draft_in_place(self):
        self.draft(b"draft one")
        [draft] = self.get()["drafts"]
        self.assertEqual(f"/?preview=hero-{DATE}-001&date={DATE}", draft["page_url"])
        page = self.client.get(draft["page_url"])
        self.assertIn(f'data-aatf-data-base="/preview/hero-{DATE}-001"', page.text)
        self.assertIn('data-aatf-preview-label="Hero draft 1 for January 2, 2026"', page.text)
        base = f"/preview/hero-{DATE}-001/data"
        summary = self.client.get(f"{base}/{DATE}/summary.json")
        self.assertEqual("no-store", summary.headers["cache-control"])
        summary = summary.json()
        self.assertEqual({**SUMMARY, "hero_image_url": summary["hero_image_url"],
                          "hero_image_prompt": "ONLY this: x",
                          "hero_image_usage": {"cost_usd": 0.08}}, summary)
        self.assertEqual(b"draft one", self.client.get(
            f"/preview/hero-{DATE}-001{summary['hero_image_url']}").content)
        self.assertEqual([1], self.client.get(f"{base}/{DATE}/news.json").json())

    def test_the_images_of_the_screen(self):
        self.draft(b"draft one")
        page = self.get()
        [draft] = page["drafts"]
        for url, data in ((page["live"]["url"], LIVE), (draft["url"], b"draft one"),
                          (draft["highlight_url"], b"dimmed draft one")):
            response = self.client.get(url)
            self.assertEqual((data, "image/webp"),
                             (response.content, response.headers["content-type"]))

    def test_nothing_else_is_served(self):
        self.draft(b"draft one")
        for path in (f"/preview/hero-{DATE}-001/request.json",
                     f"/preview/hero-{DATE}-009/data/{DATE}/hero.webp",
                     f"/preview/hero-{DATE}-001/data/%2e%2e/%2e%2e/.git/config",
                     f"/preview/hero-versions/{DATE}/{'a' * 40}.webp",
                     f"/preview/hero-versions/{DATE}/HEAD.webp",
                     f"/?preview=hero-{DATE}-009", f"/?preview=hero-{DATE}"):
            with self.subTest(path):
                self.assertIn(self.client.get(path).status_code, (400, 404))

    def test_images_need_the_sign_in(self):
        self.draft(b"draft one")
        url = self.get()["drafts"][0]["url"]
        self.assertEqual(401, self.client.get(
            url, headers={"cf-access-jwt-assertion": "bad"}).status_code)


class PublishingTest(HeroCase):
    URL = f"/data/{DATE}/hero.webp?v=1767400000"

    def setUp(self):
        super().setUp()
        self.site = {}
        self.enterContext(patch.object(self.heroes, "fetch_public", self.fetch))

    def fetch(self, path):
        answer = self.site.get(path)
        if answer is None:
            raise OSError("no route")
        return answer

    def site_serves(self, url, image):
        self.site = {f"/data/{DATE}/summary.json": json.dumps({"hero_image_url": url}).encode(),
                     url: image}

    def pushed(self, name, image):
        job = self.host.read(name, "publish.json")["job"]
        self.host.write(name, "published.json", {
            "job": job, "outcome": "published", "reason": "", "commit": "c" * 40,
            "hero_image_url": self.URL, "sha256": sha(image)})

    def test_saving_deploying_live(self):
        name = self.draft(b"draft one")
        page = self.publish(1)
        self.assertEqual(("publish-hero", "operator@example.com", name), self.host.started[-1])
        self.assertEqual({"job": page["publish"]["job"], "draft_sha256": sha(b"draft one"),
                          "live_sha256": sha(LIVE)}, self.host.read(name, "publish.json"))
        self.assertEqual(("saving", 1), (page["publish"]["state"], page["publish"]["number"]))

        self.pushed(name, b"draft one")
        self.assertEqual("deploying", self.get()["publish"]["state"], "the site did not answer")
        self.write_live(b"draft one", hero_image_url=self.URL)
        self.host.end("publish-hero", name)
        self.site_serves(SUMMARY["hero_image_url"], LIVE)
        self.assertEqual("deploying", self.get()["publish"]["state"], "the site has the old report")
        self.site_serves(self.URL, LIVE)
        self.assertEqual("deploying", self.get()["publish"]["state"], "the site has the old image")
        self.site_serves(self.URL, b"draft one")
        page = self.get()
        self.assertEqual("live", page["publish"]["state"])
        self.assertTrue(page["drafts"][0]["is_live"])
        self.site = {}
        self.assertEqual("live", self.get()["publish"]["state"], "it is not asked again")

    def test_a_failed_publish_keeps_the_draft(self):
        name = self.draft(b"draft one")
        job = self.publish(1)["publish"]["job"]
        self.host.write(name, "published.json",
                        {"job": job, "outcome": "failed", "reason": "The push failed."})
        self.host.end("publish-hero", name, "exit-code", 6)
        page = self.get()
        self.assertEqual(("failed", "The push failed."),
                         (page["publish"]["state"], page["publish"]["reason"]))
        self.assertEqual([1], [d["number"] for d in page["drafts"]])
        self.assertEqual("saving", self.publish(1)["publish"]["state"], "it can be tried again")

    def test_a_publish_that_ended_without_a_result(self):
        name = self.draft(b"draft one")
        self.publish(1)
        self.host.end("publish-hero", name, "timeout", 15)
        self.assertEqual("failed", self.get()["publish"]["state"])

    def test_a_hero_replaced_before_it_was_seen_live(self):
        name = self.draft(b"draft one")
        self.publish(1)
        self.pushed(name, b"draft one")
        self.write_live(b"made by a re-run")
        self.assertEqual("replaced", self.get()["publish"]["state"])

    def test_what_is_published_is_what_was_on_the_screen(self):
        self.draft(b"draft one")
        self.publish(1, 409, draft=sha(b"another"))
        self.publish(1, 409, live=sha(b"another"))
        self.assertEqual(1, len(self.host.started))

    def test_after_the_live_hero_changed(self):
        name = self.draft(b"draft one")
        self.write_live(b"re-run")
        self.assertTrue(self.get()["drafts"][0]["live_changed"])
        self.publish(1, 409)
        keep = f"/api/heroes/{DATE}/drafts/1/keep"
        self.assertEqual(409, self.client.post(
            keep, json={"live_sha256": sha(LIVE)}).status_code)
        self.assertEqual(200, self.client.post(
            keep, json={"live_sha256": sha(b"re-run")}).status_code)
        self.assertFalse(self.get()["drafts"][0]["live_changed"])
        self.publish(1)
        self.assertEqual(sha(b"re-run"), self.host.read(name, "publish.json")["live_sha256"])

    def test_nothing_else_happens_to_the_date_while_it_is_saved(self):
        self.draft(b"draft one")
        self.draft(b"draft two")
        self.publish(1)
        self.publish(2, 409)
        self.assertEqual(409, self.client.delete(f"/api/heroes/{DATE}/drafts/1").status_code)
        self.assertEqual(200, self.client.delete(f"/api/heroes/{DATE}/drafts/2").status_code)

    def test_a_missing_draft(self):
        body = {"draft_sha256": "0" * 64, "live_sha256": sha(LIVE)}
        for number in ("1", "0", "1000", "x"):
            response = self.client.post(f"/api/heroes/{DATE}/drafts/{number}/publish", json=body)
            self.assertIn(response.status_code, (404, 422))


class JobsTest(HeroCase):
    def test_the_job_is_recorded_before_it_starts_and_when_it_ends(self):
        seen = []

        def start(*args, **kwargs):
            seen.extend(self.app.state.store.jobs())
            return self.host.start(*args, **kwargs)

        self.start.side_effect = start
        with self.assertLogs("admin_service", logging.INFO) as logs:
            self.make(instructions=TYPED)
            self.host.not_made(f"{DATE}-001")
            self.get()
        self.assertEqual("running", seen[0]["state"])
        job = self.client.get(f"/api/jobs/{seen[0]['id']}").json()
        self.assertEqual(("operator@example.com", "hero-regen", f"{DATE}-001", "failed"),
                         tuple(job[k] for k in ("principal", "action", "target", "state")))
        self.assertEqual(TYPED, job["inputs"]["instructions"])
        self.assertIn("same picture", job["reason"])
        self.assertIsNotNone(job["finished_at"])
        lines = [json.loads(line.split("job ", 1)[1]) for line in logs.output if ":job {" in line]
        self.assertEqual([("running", TYPED), ("failed", TYPED)],
                         [(line["state"], line["inputs"]["instructions"]) for line in lines])

    def test_running_work_for_every_screen(self):
        self.assertEqual([], self.client.get("/api/jobs?running=1").json()["jobs"])
        self.make()
        self.host.states["aatf-rebuild-web.service"] = ("activating", "success", None, False)
        jobs = self.client.get("/api/jobs?running=1").json()["jobs"]
        self.assertEqual([("hero-regen", f"{DATE}-001"), ("rebuild-web", None)],
                         [(j["action"], j["target"]) for j in jobs])
        self.host.made(f"{DATE}-001", b"draft one")
        self.host.states.clear()
        self.assertEqual([], self.client.get("/api/jobs?running=1").json()["jobs"])

    def test_the_output_of_a_job(self):
        self.make()
        self.logs.return_value = ["a line"]
        [job] = self.client.get("/api/jobs").json()["jobs"]
        self.assertEqual(["a line"], self.client.get(f"/api/jobs/{job['id']}").json()["output"])
        self.assertEqual(404, self.client.get("/api/jobs/999").status_code)

    def test_a_restart_finds_what_happened_meanwhile(self):
        self.make()
        self.host.made(f"{DATE}-001", b"draft one")
        self.heroes.settle()
        [job] = self.app.state.store.jobs()
        self.assertEqual("succeeded", job["state"])

    def test_the_hero_jobs_cannot_be_started_around_the_review(self):
        self.draft(b"draft one")
        for action in ("hero-regen", "publish-hero", "publish-rerun"):
            response = self.client.post(f"/api/actions/{action}?arg={DATE}-001")
            self.assertEqual(400, response.status_code)
        self.assertEqual(1, len(self.host.started))
        names = [a["name"] for a in self.client.get("/api/actions").json()["actions"]]
        self.assertNotIn("hero-regen", names)

    def test_a_service_token_can_read_and_not_change(self):
        self.draft(b"draft one")
        token = Principal(email="ci", subject="", kind="service_token")
        with patch.object(self.app.state.verifier, "verify", return_value=token):
            self.get()
            for method, path in (("POST", ""), ("DELETE", "/1"), ("POST", "/1/publish"),
                                 ("POST", "/1/keep")):
                response = self.client.request(
                    method, f"/api/heroes/{DATE}/drafts{path}",
                    json={"mode": "new", "instructions": "", "start_from": "live",
                          "draft_sha256": "0" * 64, "live_sha256": "0" * 64})
                self.assertEqual(403, response.status_code)
        self.assertEqual(1, len(self.host.started))


if __name__ == "__main__":
    unittest.main()
