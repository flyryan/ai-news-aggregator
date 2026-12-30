"""Setting a key on the host must not show it, and must not break the file.

deploy/set_admin_key.py runs here for real, on a terminal of its own, against
a temporary folder. Only systemctl is stood in for.

  python3 -m unittest tests.admin_key_test -v
"""

import os
import pty
import secrets
import select
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "set_admin_key.py"
# Made up for each run, so that the search of the process list below finds it
# only if this run leaked it.
SECRET = f"sd|{secrets.token_hex(8)}/x+y=="
ADMIN_ENV = "# Keys\nADMIN_CF_AUD=aud\nSOCIALDATA_API_KEY=\nADMIN_SITE_DIR=/site\n"


class SetKeyTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.admin, self.hero = self.dir / "admin.env", self.dir / "hero.env"
        self.admin.write_text(ADMIN_ENV)
        self.admin.chmod(0o640)
        self.hero.write_text("OTHER=1")  # no newline at the end
        self.hero.chmod(0o640)

        # Records its arguments, and what `ps` showed at that moment.
        (self.dir / "bin").mkdir()
        systemctl = self.dir / "bin" / "systemctl"
        systemctl.write_text(f'#!/bin/sh\necho "$@" >> {self.dir}/calls\n'
                             f'{shutil.which("ps")} -axww -o command >> {self.dir}/ps\n'
                             f'test ! -e {self.dir}/refuse\n')
        systemctl.chmod(0o755)

        # Stands in for the service: a file at /api/health.
        site = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (site / "api").mkdir()
        (site / "api" / "health").touch()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = subprocess.Popen(
            [sys.executable, "-m", "http.server", str(port), "-b", "127.0.0.1", "-d", str(site)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.kill)
        self.env = {
            "PATH": f"{self.dir}/bin",  # nothing else, so never a real systemctl
            "SET_ADMIN_KEY_DIR": str(self.dir),
            "SET_ADMIN_KEY_PORT": str(port),
        }

    def type_in(self, value, *args):
        """Run the script on a terminal, type the value, return (code, screen)."""
        pid, terminal = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, str(SCRIPT), *args], self.env)
        screen, sent, deadline = b"", False, time.time() + 40
        while time.time() < deadline:
            if select.select([terminal], [], [], 0.2)[0]:
                try:
                    chunk = os.read(terminal, 4096)
                except OSError:  # Linux: the other side has closed
                    break
                if not chunk:
                    break
                screen += chunk
                if not sent and b"hidden" in screen:
                    os.write(terminal, value.encode() + b"\n")
                    sent = True
        os.close(terminal)
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), screen.decode()

    def calls(self):
        path = self.dir / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def test_an_empty_key_is_filled_in_without_showing_it(self):
        before = self.admin.stat()
        code, screen = self.type_in(SECRET, "SOCIALDATA_API_KEY")
        self.assertEqual(0, code, screen)
        self.assertEqual(ADMIN_ENV.replace("SOCIALDATA_API_KEY=", f"SOCIALDATA_API_KEY={SECRET}"),
                         self.admin.read_text())
        after = self.admin.stat()
        self.assertEqual((before.st_uid, before.st_gid, stat.S_IMODE(before.st_mode)),
                         (after.st_uid, after.st_gid, stat.S_IMODE(after.st_mode)))
        self.assertNotIn(SECRET, screen)
        self.assertIn("admin service is healthy", screen)
        self.assertEqual(["restart aatf-admin.service"], self.calls())
        processes = (self.dir / "ps").read_text()
        self.assertTrue(SCRIPT.name in processes, "the process list was not read")
        self.assertFalse(SECRET in processes, "the process list shows the value")
        self.assertEqual({"admin.env", "hero.env", "bin", "calls", "ps"},
                         {p.name for p in self.dir.iterdir()}, "a copy was left behind")

    def test_an_existing_key_is_replaced_everywhere_it_is_set(self):
        self.admin.write_text("K_API_KEY=old\nA=1\nK_API_KEY=older\nXK_API_KEY=other\n")
        code, screen = self.type_in(SECRET, "K_API_KEY")
        self.assertEqual(0, code, screen)
        self.assertEqual(f"K_API_KEY={SECRET}\nA=1\nXK_API_KEY=other\n", self.admin.read_text())

    def test_one_key_goes_into_both_files(self):
        code, screen = self.type_in(SECRET, "OPENROUTER_API_KEY", "admin", "hero")
        self.assertEqual(0, code, screen)
        self.assertEqual(ADMIN_ENV + f"OPENROUTER_API_KEY={SECRET}\n", self.admin.read_text())
        self.assertEqual(f"OTHER=1\nOPENROUTER_API_KEY={SECRET}\n", self.hero.read_text())

    def test_the_hero_file_alone_needs_no_restart(self):
        code, screen = self.type_in(SECRET, "OPENROUTER_API_KEY", "hero")
        self.assertEqual(0, code, screen)
        self.assertEqual([], self.calls())
        self.assertEqual(ADMIN_ENV, self.admin.read_text())

    def test_a_value_can_be_piped_in(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "SOCIALDATA_API_KEY"], env=self.env,
                                input=SECRET + "\n", capture_output=True, text=True, timeout=40)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(f"\nSOCIALDATA_API_KEY={SECRET}\n", self.admin.read_text())
        self.assertNotIn(SECRET, result.stdout + result.stderr)

    def test_a_value_that_would_not_survive_is_refused(self):
        # Nothing, two values, or characters systemd reads as something else.
        for value in ("", "two words", "'quoted'", 'a"b', "back\\slash"):
            with self.subTest(value):
                code, screen = self.type_in(value, "SOCIALDATA_API_KEY")
                self.assertNotEqual(0, code)
                self.assertIn("Nothing was changed", screen)
                if value:
                    self.assertNotIn(value, screen)
                self.assertEqual(ADMIN_ENV, self.admin.read_text())
        self.assertEqual([], self.calls())

    def test_a_value_given_as_an_argument_is_refused_before_it_is_used(self):
        for args in (["SOCIALDATA_API_KEY=" + SECRET], ["SOCIALDATA_API_KEY", SECRET], []):
            with self.subTest(args):
                result = subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env, input="",
                                        capture_output=True, text=True, timeout=40)
                self.assertEqual(2, result.returncode)
                self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertEqual(ADMIN_ENV, self.admin.read_text())

    def test_a_missing_file_changes_nothing(self):
        self.hero.unlink()
        code, screen = self.type_in(SECRET, "OPENROUTER_API_KEY", "admin", "hero")
        self.assertNotEqual(0, code)
        self.assertIn("hero.env", screen)
        self.assertEqual(ADMIN_ENV, self.admin.read_text())

    def test_a_service_that_does_not_come_back_is_reported(self):
        self.env["SET_ADMIN_KEY_PORT"] = "1"
        self.env["SET_ADMIN_KEY_WAIT"] = "1"
        code, screen = self.type_in(SECRET, "SOCIALDATA_API_KEY")
        self.assertNotEqual(0, code)
        self.assertIn("did not come back", screen)

    def test_a_refused_restart_is_reported(self):
        # The old process may still answer, without the new key.
        (self.dir / "refuse").touch()
        code, screen = self.type_in(SECRET, "SOCIALDATA_API_KEY")
        self.assertNotEqual(0, code)
        self.assertIn("did not come back", screen)
        self.assertNotIn("Traceback", screen)


if __name__ == "__main__":
    unittest.main()
