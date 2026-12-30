"""Requests the admin service must refuse, and what the panel is told about drafts.

Every API call carries X-Requested-With, which a page on another site cannot
send without permission. Every request that changes something also carries the
admin site's own Origin. Both come on top of the Access token, never instead.

  python3 -m unittest tests.admin_api_test -v
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from admin_service.actions import ActionStatus
from admin_service.app import create_app
from admin_service.auth import Principal, TokenInvalid
from admin_service.config import AdminSettings, ConfigError

ORIGIN = "https://admin.aatf.ai"
AJAX = {"X-Requested-With": "XMLHttpRequest"}
SIGNED_IN = {"cf-access-jwt-assertion": "good"}
DATE = "2026-01-02"
ENV = {
    "ADMIN_CF_TEAM_DOMAIN": "testteam.cloudflareaccess.com",
    "ADMIN_CF_AUD": "aud",
    "ADMIN_ALLOWED_EMAILS": "operator@example.com",
}


class _Verifier:
    """Stands in for the Access check, which tests/admin_auth_test.py covers."""

    def verify(self, token):
        if token != "good":
            raise TokenInvalid("bad token")
        return Principal(email="operator@example.com", subject="1", kind="user")


class AdminApiCase(unittest.TestCase):
    env = {}

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.live = tmp / "repo" / "web" / "data" / DATE
        self.live.mkdir(parents=True)
        (self.live / "summary.json").write_text("{}")
        (self.live / "hero.webp").write_bytes(b"live hero")
        (tmp / "site").mkdir()
        (tmp / "site" / "index.html").write_text("<body >panel")
        self.app = create_app(
            AdminSettings.from_env({
                **ENV, **self.env,
                "ADMIN_STATE_DB": str(tmp / "state" / "admin.sqlite3"),
                "ADMIN_REPO_DIR": str(tmp / "repo"),
                "ADMIN_SITE_DIR": str(tmp / "site"),
            }),
            verifier=_Verifier(),
        )
        self.addCleanup(self.app.state.store.close)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8200",
                                 follow_redirects=False)
        self.start = self.enterContext(
            patch.object(self.app.state.runner, "start", return_value="some.service"))



class RequestChecksTest(AdminApiCase):
    def request(self, method, path, *header_sets):
        headers = {}
        for extra in header_sets:
            headers.update(extra)
        return self.client.request(method, path, headers=headers)

    def test_the_panel_can_read_and_act(self):
        self.assertEqual(200, self.request("GET", "/api/me", SIGNED_IN, AJAX).status_code)
        response = self.request(
            "POST", "/api/actions/git-sync", SIGNED_IN, AJAX, {"Origin": ORIGIN})
        self.assertEqual(200, response.status_code)
        self.start.assert_called_once()

    def test_api_calls_without_the_header_are_refused(self):
        for method, path in (("GET", "/api/me"), ("GET", "/api/audit"),
                             ("GET", "/api/not-a-route"), ("POST", "/api/actions/git-sync")):
            for extra in ({}, {"X-Requested-With": ""}, {"X-Requested-With": "other"}):
                with self.subTest(path=path, extra=extra):
                    response = self.request(method, path, SIGNED_IN, {"Origin": ORIGIN}, extra)
                    self.assertEqual(403, response.status_code)
        self.start.assert_not_called()

    def test_changes_from_another_origin_are_refused(self):
        changes = (("POST", "/api/actions/git-sync"), ("POST", "/api/pipeline/dispatch"),
                   ("POST", f"/api/previews?kind=hero&date={DATE}"),
                   ("POST", f"/api/previews/hero-{DATE}/promote"),
                   ("DELETE", f"/api/previews/hero-{DATE}"))
        origins = ({}, {"Origin": "null"}, {"Origin": "https://news.aatf.ai"},
                   {"Origin": "http://admin.aatf.ai"}, {"Origin": f"{ORIGIN}.example.com"})
        with patch.object(self.app.state.github, "in_flight") as in_flight:
            for method, path in changes:
                for origin in origins:
                    with self.subTest(path=path, origin=origin):
                        response = self.request(method, path, SIGNED_IN, AJAX, origin)
                        self.assertEqual(403, response.status_code)
        in_flight.assert_not_called()
        self.start.assert_not_called()

    def test_the_checks_do_not_replace_the_access_token(self):
        self.assertEqual(401, self.request("GET", "/api/me", AJAX).status_code)
        self.assertEqual(401, self.request(
            "POST", "/api/actions/git-sync", AJAX, {"Origin": ORIGIN}).status_code)
        self.assertEqual(401, self.request("GET", "/admin").status_code)

    def test_health_needs_nothing(self):
        response = self.request("GET", "/api/health")
        self.assertEqual((200, {"status": "ok"}), (response.status_code, response.json()))

    def test_the_admin_address_serves_the_panel_and_does_not_redirect(self):
        # news.aatf.ai/admin redirects here, so a redirect here could loop.
        response = self.request("GET", "/admin", SIGNED_IN)
        self.assertEqual((200, "<body >panel"), (response.status_code, response.text))


class HeroDraftTest(AdminApiCase):
    """A draft exists only when the hero unit succeeded and changed the image."""

    UNIT = f"aatf-hero-regen@{DATE}.service"
    PERMISSION_ERROR = "[Errno 13] Permission denied: 'hero.webp'"

    def setUp(self):
        super().setUp()
        self.client.headers.update({**SIGNED_IN, **AJAX, "Origin": ORIGIN})
        self.unit = self.enterContext(patch.object(self.app.state.runner, "status"))
        self.unit_is("inactive", "success", 0)
        self.logs = self.enterContext(patch.object(self.app.state.runner, "logs", return_value=[
            "2026-01-02 03:00:00,000 - INFO - Generating new hero image...",
            f"2026-01-02 03:00:51,000 - ERROR - Hero image failed: {self.PERMISSION_ERROR}",
            "2026-01-02 03:00:51,001 - ERROR - Hero image generation failed",
        ]))
        self.create()

    def create(self):
        response = self.client.post(f"/api/previews?kind=hero&date={DATE}")
        self.assertEqual(200, response.status_code)

    def unit_is(self, active, result, code, finished=True):
        self.unit.return_value = ActionStatus(self.UNIT, active, result, code, finished, "abc123")

    def write_draft(self, image=b"new hero"):
        web = self.app.state.previews.web_dir(f"hero-{DATE}")
        (web / "data" / DATE / "hero.webp").write_bytes(image)

    def draft(self):
        [draft] = self.client.get("/api/previews").json()["previews"]
        return draft

    def publish(self):
        return self.client.post(f"/api/previews/hero-{DATE}/promote")

    def assert_not_offered(self, state, reason=""):
        draft = self.draft()
        self.assertEqual(state, draft["state"])
        self.assertIn(reason, draft["reason"])
        self.assertEqual(409, self.publish().status_code)
        self.start.assert_not_called()

    def test_a_new_image_from_a_successful_run_can_be_published(self):
        self.write_draft()
        self.assertEqual(("ready", ""), (self.draft()["state"], self.draft()["reason"]))
        self.assertEqual(200, self.publish().status_code)
        self.start.assert_called_once_with("promote", "operator@example.com", arg=f"hero-{DATE}")
        self.unit.assert_called_with(self.UNIT)

    def test_a_failed_run_gives_its_reason(self):
        self.unit_is("failed", "exit-code", 1)
        self.assert_not_offered("failed", self.PERMISSION_ERROR)
        self.assertEqual("abc123", self.logs.call_args.kwargs["invocation"])

    def test_a_failed_run_is_not_a_draft_even_if_it_left_an_image(self):
        self.write_draft()
        self.unit_is("failed", "timeout", 15)
        self.assert_not_offered("failed")

    def test_a_running_job_is_not_a_draft_yet(self):
        self.write_draft()
        self.unit_is("activating", "success", 0, finished=False)
        self.assert_not_offered("making")

    def test_the_unchanged_live_hero_is_not_a_draft(self):
        self.assert_not_offered("failed", "No new image")

    def test_an_image_that_is_already_live_is_not_a_draft(self):
        self.write_draft()
        (self.live / "hero.webp").write_bytes(b"new hero")
        self.assert_not_offered("failed", "No new image")

    def test_the_seeded_image_is_not_a_draft_after_the_live_one_changes(self):
        (self.live / "hero.webp").write_bytes(b"made by a later run")
        self.assert_not_offered("failed", "No new image")

    def test_an_unreadable_result_is_not_a_success(self):
        self.write_draft()
        self.unit_is("unknown", "unknown", None, finished=False)
        self.assert_not_offered("unknown", "could not be read")

    def test_a_first_hero_can_be_published(self):
        (self.live / "hero.webp").unlink()
        self.create()
        self.assert_not_offered("failed", "No new image")
        self.write_draft()
        self.assertEqual("ready", self.draft()["state"])


class DevOriginTest(AdminApiCase):
    env = {"ADMIN_ORIGIN": "http://localhost:5173, http://127.0.0.1:8200/"}

    def test_the_configured_origins_replace_the_default(self):
        for origin, expected in (("http://localhost:5173", 200), ("http://127.0.0.1:8200", 200),
                                 (ORIGIN, 403)):
            with self.subTest(origin):
                response = self.client.post(
                    "/api/actions/git-sync", headers={**SIGNED_IN, **AJAX, "Origin": origin})
                self.assertEqual(expected, response.status_code)


class OriginSettingTest(unittest.TestCase):
    def test_default_and_empty_mean_the_admin_address(self):
        for env in ({}, {"ADMIN_ORIGIN": ""}):
            self.assertEqual({ORIGIN}, AdminSettings.from_env({**ENV, **env}).admin_origins)

    def test_anything_but_an_origin_stops_the_service(self):
        for value in ("*", "null", "admin.aatf.ai", "https://admin.aatf.ai/admin",
                      "http://admin.aatf.ai", "https://*.aatf.ai"):
            with self.subTest(value), self.assertRaises(ConfigError):
                AdminSettings.from_env({**ENV, "ADMIN_ORIGIN": value})


if __name__ == "__main__":
    unittest.main()
