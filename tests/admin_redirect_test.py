"""news.aatf.ai/admin must lead to the panel, which lives on admin.aatf.ai.

The public bundle ships the panel's page but has no admin API behind it, so the
page can only ever report an error there.

  python3 -m unittest tests.admin_redirect_test -v
"""

import re
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / "nginx.conf"
TARGET = "https://admin.aatf.ai/admin"


def _docker_works() -> bool:
    return shutil.which("docker") is not None and subprocess.run(
        ["docker", "info"], capture_output=True
    ).returncode == 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class ConfigTest(unittest.TestCase):
    def test_admin_redirect_is_temporary(self):
        block = re.search(r"location ~ \^/admin/\?\$ \{(.*?)\}", CONF.read_text(), re.S)
        self.assertIsNotNone(block, "nginx.conf has no redirect for /admin")
        self.assertIn(f"return 302 {TARGET};", block.group(1))
        self.assertNotIn(
            "add_header", block.group(1),
            "an add_header here drops every inherited security header",
        )


@unittest.skipUnless(_docker_works(), "needs docker to run the real nginx")
class NginxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        web = tempfile.TemporaryDirectory(dir=ROOT)
        cls.addClassCleanup(web.cleanup)
        Path(web.name).chmod(0o755)
        (Path(web.name) / "index.html").write_text("site shell")
        cls.container = subprocess.run(
            ["docker", "run", "-d", "--rm", "-p", "127.0.0.1::80",
             "-v", f"{CONF}:/etc/nginx/conf.d/default.conf:ro",
             "-v", f"{web.name}:/app/web:ro",
             "nginx:alpine", "sh", "-c", "mkdir -p /app/logs && exec nginx -g 'daemon off;'"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        cls.addClassCleanup(
            subprocess.run, ["docker", "rm", "-f", cls.container], capture_output=True)
        address = subprocess.run(
            ["docker", "port", cls.container, "80"], capture_output=True, text=True, check=True
        ).stdout.split()[0]
        cls.base = f"http://{address}"
        for _ in range(50):
            try:
                urllib.request.urlopen(cls.base, timeout=2).close()
                return
            except OSError:
                time.sleep(0.2)
        raise AssertionError("nginx did not start with this nginx.conf")

    def get(self, path):
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            response = opener.open(self.base + path, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read().decode()

    def test_admin_goes_to_the_admin_address(self):
        for path in ("/admin", "/admin/"):
            with self.subTest(path):
                status, headers, _ = self.get(path)
                self.assertEqual((302, TARGET), (status, headers["Location"]))
                self.assertIn("no-cache", headers["Cache-Control"])

    def test_the_redirect_keeps_the_same_security_headers(self):
        redirect, page = self.get("/admin")[1], self.get("/")[1]
        for name in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options"):
            self.assertEqual(page[name], redirect[name])
        self.assertNotRegex(page["Content-Security-Policy"], "script-src|default-src")

    def test_other_pages_are_served_as_before(self):
        for path in ("/", "/archive", "/administration"):
            with self.subTest(path):
                status, _, body = self.get(path)
                self.assertEqual((200, "site shell"), (status, body))


if __name__ == "__main__":
    unittest.main()
