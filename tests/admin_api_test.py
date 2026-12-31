"""Requests the admin service must refuse.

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

from admin_service.app import create_app
from admin_service.auth import Principal, TokenInvalid
from admin_service.config import AdminSettings, ConfigError

ORIGIN = "https://admin.aatf.ai"
AJAX = {"X-Requested-With": "XMLHttpRequest"}
SIGNED_IN = {"cf-access-jwt-assertion": "good"}
DATE = "2026-01-02"
DRAFTS = f"/api/heroes/{DATE}/drafts"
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
    github = None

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
            verifier=_Verifier(), github=self.github,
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
        body = {"mode": "new"} if path == DRAFTS else None
        return self.client.request(method, path, headers=headers, json=body)

    def test_the_panel_can_read_and_act(self):
        self.assertEqual(200, self.request("GET", "/api/me", SIGNED_IN, AJAX).status_code)
        response = self.request(
            "POST", DRAFTS, SIGNED_IN, AJAX, {"Origin": ORIGIN})
        self.assertEqual(200, response.status_code)
        self.start.assert_called_once()

    def test_api_calls_without_the_header_are_refused(self):
        for method, path in (("GET", "/api/me"), ("GET", "/api/history"),
                             ("GET", "/api/not-a-route"), ("POST", DRAFTS)):
            for extra in ({}, {"X-Requested-With": ""}, {"X-Requested-With": "other"}):
                with self.subTest(path=path, extra=extra):
                    response = self.request(method, path, SIGNED_IN, {"Origin": ORIGIN}, extra)
                    self.assertEqual(403, response.status_code)
        self.start.assert_not_called()

    def test_changes_from_another_origin_are_refused(self):
        changes = (("POST", f"/api/days/{DATE}/rerun"),
                   ("DELETE", "/api/queue/1"), ("DELETE", "/api/reviews/1"),
                   ("POST", "/api/reviews/1/publish"), ("POST", "/api/reviews/1/keep"),
                   ("DELETE", "/api/reviews/1/hero"),
                   ("POST", DRAFTS),
                   ("DELETE", f"/api/heroes/{DATE}/drafts/1"),
                   ("POST", f"/api/heroes/{DATE}/drafts/1/keep"),
                   ("POST", f"/api/heroes/{DATE}/drafts/1/use"),
                   ("POST", f"/api/heroes/{DATE}/drafts/1/publish"))
        origins = ({}, {"Origin": "null"}, {"Origin": "https://news.aatf.ai"},
                   {"Origin": "http://admin.aatf.ai"}, {"Origin": f"{ORIGIN}.example.com"})
        for method, path in changes:
            for origin in origins:
                with self.subTest(path=path, origin=origin):
                    response = self.request(method, path, SIGNED_IN, AJAX, origin)
                    self.assertEqual(403, response.status_code)
        self.assertEqual([], self.app.state.store.reruns())
        self.start.assert_not_called()

    def test_the_checks_do_not_replace_the_access_token(self):
        self.assertEqual(401, self.request("GET", "/api/me", AJAX).status_code)
        self.assertEqual(401, self.request(
            "POST", DRAFTS, AJAX, {"Origin": ORIGIN}).status_code)
        self.assertEqual(401, self.request("GET", "/admin").status_code)

    def test_health_needs_nothing(self):
        response = self.request("GET", "/api/health")
        self.assertEqual((200, {"status": "ok"}), (response.status_code, response.json()))

    def test_the_admin_address_serves_the_panel_and_does_not_redirect(self):
        # news.aatf.ai/admin redirects here, so a redirect here could loop.
        response = self.request("GET", "/admin", SIGNED_IN)
        self.assertEqual((200, "<body >panel"), (response.status_code, response.text))


class DevOriginTest(AdminApiCase):
    env = {"ADMIN_ORIGIN": "http://localhost:5173, http://127.0.0.1:8200/"}

    def test_the_configured_origins_replace_the_default(self):
        for origin, refused in (("http://localhost:5173", False), ("http://127.0.0.1:8200", False),
                                (ORIGIN, True)):
            with self.subTest(origin):
                response = self.client.post(
                    DRAFTS, json={"mode": "new"},
                    headers={**SIGNED_IN, **AJAX, "Origin": origin})
                self.assertEqual(refused, response.status_code == 403)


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
