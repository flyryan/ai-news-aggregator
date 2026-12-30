"""An admin service update that does not work must not replace the running one.

deploy/update_admin_service.sh runs here for real against temporary folders.
Only the host's own commands are stood in for (systemctl, systemd-run, and the
creation of a virtualenv); the service itself really starts and really answers.

  python3 -m unittest tests.admin_update_test -v
"""

import getpass
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "update_admin_service.sh"

# One file that acts as each host command, by the name it is called with.
FAKE_HOST = r'''#!@PYTHON@
import json, os, signal, subprocess, sys, time
from pathlib import Path

PYTHON, HOST = "@PYTHON@", Path("@HOST@")
APP = HOST / "app"
name, args = Path(sys.argv[0]).name, sys.argv[1:]


def note(line):
    with open(HOST / "calls.log", "a") as log:
        log.write(line + "\n")


def pid_of(unit):
    try:
        pid = json.loads((HOST / f"{unit}.json").read_text())["pid"]
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def stop(unit):
    pid = pid_of(unit)
    if pid:
        os.kill(pid, signal.SIGKILL)
        for _ in range(100):
            if not pid_of(unit):
                break
            time.sleep(0.02)
    (HOST / f"{unit}.json").unlink(missing_ok=True)


def start(unit, command, cwd):
    env = {"PATH": os.environ["PATH"]}
    for line in (HOST / "admin.env").read_text().splitlines():
        key, _, value = line.partition("=")
        env[key] = value
    log = open(HOST / f"{unit}.out", "w")
    # A grandchild, so that a finished process does not linger as a zombie.
    code = ("import json,subprocess,sys;a=json.loads(sys.argv[1]);"
            "p=subprocess.Popen(a['command'],cwd=a['cwd'],env=a['env'],stdout=2,stderr=2,"
            "stdin=subprocess.DEVNULL,start_new_session=True);print(p.pid)")
    pid = subprocess.run([PYTHON, "-c", code, json.dumps(dict(command=command, cwd=cwd, env=env))],
                         stdout=subprocess.PIPE, stderr=log, text=True, check=True).stdout
    (HOST / f"{unit}.json").write_text(json.dumps({"pid": int(pid), "cwd": os.path.realpath(cwd)}))


if name == "systemctl":
    note("systemctl " + " ".join(args))
    verb, unit = args[0], args[-1].removesuffix(".service")
    if verb == "is-active":
        sys.exit(0 if pid_of(unit) else 3)
    if verb in ("stop", "restart"):
        stop(unit)
    if verb == "restart":
        folder = APP / "current" if "/current/" in (HOST / "aatf-admin.service").read_text() else APP
        broken = HOST / "refuse-releases"  # empty: all of them, else the one it names
        if broken.exists() and folder.name == "current" and os.path.realpath(folder).endswith(broken.read_text()):
            sys.exit(0)  # systemd accepts the start; the process then dies
        start(unit, [str(folder / "venv/bin/uvicorn"), "--factory", "admin_service.app:create_app",
                     "--host", "127.0.0.1", "--port", os.environ["ADMIN_UPDATE_PORT"]], str(folder))
elif name == "systemd-run":
    split = args.index("--")
    options = dict(a[2:].split("=", 1) for a in args[:split] if a.startswith("--") and "=" in a)
    start(options["unit"].removesuffix(".service"), args[split + 1:], options["working-directory"])
elif name == "python3" and args[:2] == ["-m", "venv"]:
    note("venv " + args[2])
    bin_dir = Path(args[2]) / "bin"
    bin_dir.mkdir(parents=True)
    for tool in ("python", "uvicorn", "pip"):
        os.symlink(__file__, bin_dir / tool)
elif name in ("python3", "python"):
    os.execv(PYTHON, [PYTHON, *args])
elif name == "uvicorn":
    os.execv(PYTHON, [PYTHON, "-m", "uvicorn", *args])
elif name == "pip":
    note("pip " + sys.argv[0])
    if "# slow" in Path(args[-1]).read_text():
        time.sleep(2)
    if "no-such-package" in Path(args[-1]).read_text():
        sys.exit("ERROR: No matching distribution found for no-such-package")
elif name == "flock":
    sys.exit(1 if (HOST / "update-running").exists() else 0)
elif name == "journalctl":
    print((HOST / f"{args[1].removesuffix('.service')}.out").read_text())
'''


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.host = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app, self.repo = self.host / "app", self.host / "repo"
        self.unit = self.host / "aatf-admin.service"
        self.port = _free_port()

        for folder in ("admin_service", "scripts", "deploy"):
            (self.repo / folder).mkdir(parents=True)
        shutil.copytree(ROOT / "admin_service", self.repo / "admin_service", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("scripts/source_egress.py", "deploy/aatf-admin.service.example"):
            shutil.copy(ROOT / name, self.repo / name)

        (self.host / "admin.env").write_text(
            "ADMIN_CF_TEAM_DOMAIN=test.cloudflareaccess.com\nADMIN_CF_AUD=aud\n"
            "ADMIN_ALLOWED_EMAILS=operator@example.com\n"
            f"ADMIN_STATE_DB={self.host}/state/admin.sqlite3\nADMIN_REPO_DIR={self.repo}\n")

        self.bin = self.host / "bin"
        self.bin.mkdir()
        fake = self.host / "fake_host.py"
        fake.write_text(FAKE_HOST.replace("@PYTHON@", sys.executable).replace("@HOST@", str(self.host)))
        fake.chmod(0o755)
        for name in ("systemctl", "systemd-run", "python3", "journalctl", "flock"):
            (self.bin / name).symlink_to(fake)

        # What the host runs before its first update: code and virtualenv
        # directly in the app folder, and a unit that points there.
        shutil.copytree(self.repo / "admin_service", self.app / "admin_service")
        shutil.copytree(self.repo / "scripts", self.app / "scripts")
        self.command("python3", "-m", "venv", str(self.app / "venv"))
        self.unit.write_text("ExecStart=/opt/aatf-admin/venv/bin/uvicorn\n")
        self.addCleanup(self.stop_everything)
        self.command("systemctl", "restart", "aatf-admin.service")
        self.wait_until_healthy()
        self.before = self.snapshot()
        (self.host / "calls.log").write_text("")

    def stop_everything(self):
        for state in self.host.glob("*.json"):
            try:
                os.kill(json.loads(state.read_text())["pid"], signal.SIGKILL)
            except OSError:
                pass

    def env(self):
        return {
            "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "ADMIN_UPDATE_REPO_DIR": str(self.repo),
            "ADMIN_UPDATE_APP_DIR": str(self.app),
            "ADMIN_UPDATE_ENV_FILE": str(self.host / "admin.env"),
            "ADMIN_UPDATE_UNIT_FILE": str(self.unit),
            "ADMIN_UPDATE_USER": getpass.getuser(),
            "ADMIN_UPDATE_PORT": str(self.port),
            "ADMIN_UPDATE_CHECK_PORT": str(_free_port()),
            "ADMIN_UPDATE_WAIT": "8",
        }

    def command(self, *args):
        return subprocess.run([str(self.bin / args[0]), *args[1:]], env=self.env(), check=True)

    def update(self, *args):
        return subprocess.run(["bash", str(SCRIPT), *args], env=self.env(),
                              capture_output=True, text=True, timeout=90)

    def running(self):
        return json.loads((self.host / "aatf-admin.json").read_text())

    def health(self):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/health", timeout=2) as r:
                return r.status
        except OSError:
            return None

    def wait_until_healthy(self):
        for _ in range(100):
            if self.health() == 200:
                return
            time.sleep(0.1)
        self.fail((self.host / "aatf-admin.out").read_text())

    def snapshot(self):
        """Everything the running version is made of."""
        files = {
            str(p.relative_to(self.app)): os.readlink(p) if p.is_symlink()
            else hashlib.sha256(p.read_bytes()).hexdigest()
            for p in self.app.rglob("*")
            if (p.is_symlink() or p.is_file()) and "__pycache__" not in p.parts
            and p.name != ".update.lock"
        }
        return files, self.unit.read_text(), self.running()

    def assert_untouched(self, result, reason):
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertIn("still running", result.stderr)
        self.assertEqual(self.before, self.snapshot())
        self.assertEqual(200, self.health())
        self.assertNotIn("restart", (self.host / "calls.log").read_text())
        self.assertFalse((self.host / "aatf-admin-candidate.json").exists(), "the trial copy still runs")

    def edit(self, old, new, name="app.py"):
        path = self.repo / "admin_service" / name
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1))

    # --- updates that must not happen -------------------------------------

    def test_code_that_does_not_import(self):
        self.edit("import asyncio\n", "import asyncio\nimport not_installed_anywhere\n")
        self.assert_untouched(self.update(), "No module named 'not_installed_anywhere'")

    def test_code_that_does_not_start(self):
        self.edit("    runner = ActionRunner(store)\n", "    raise RuntimeError('cannot start')\n")
        self.assert_untouched(self.update(), 'RuntimeError: cannot start')

    def test_code_that_starts_but_is_not_healthy(self):
        self.edit('return JSONResponse({"status": "ok"})', "raise RuntimeError('unhealthy')")
        self.assert_untouched(self.update(), 'RuntimeError: unhealthy')

    def test_code_that_lets_anyone_in(self):
        self.edit("def me(principal: Principal = Depends(require_principal)) -> dict:",
                  "def me(principal: Principal = Principal('a', 'b', 'c')) -> dict:")
        self.assert_untouched(self.update(), '"GET /api/me HTTP/1.1" 200 OK')

    def test_a_dependency_that_cannot_be_installed(self):
        with (self.repo / "admin_service" / "requirements.txt").open("a") as requirements:
            requirements.write("no-such-package\n")
        self.assert_untouched(self.update(), 'No matching distribution found')

    def test_code_that_needs_a_setting_the_host_does_not_have(self):
        self.edit('cf_aud=_require(env, "ADMIN_CF_AUD")', 'cf_aud=_require(env, "ADMIN_NEW")', "config.py")
        self.assert_untouched(self.update(), 'ADMIN_NEW is required')

    def test_a_version_that_fails_only_in_place_is_taken_back(self):
        (self.host / "refuse-releases").touch()
        result = self.update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("earlier version is running again", result.stderr)
        files, unit, running = self.snapshot()
        self.assertEqual((self.before[0], self.before[1], self.before[2]["cwd"]),
                         (files, unit, running["cwd"]))
        self.assertEqual(200, self.health())

    # --- updates that must happen -----------------------------------------

    def test_a_good_update_replaces_the_running_version(self):
        result = self.update()
        self.assertEqual(0, result.returncode, result.stderr)
        release = (self.app / "current").resolve()
        self.assertEqual(str(release), self.running()["cwd"])
        self.assertEqual((ROOT / "deploy/aatf-admin.service.example").read_text(), self.unit.read_text())
        self.assertEqual(200, self.health())
        for name in ("admin_service/app.py", "scripts/source_egress.py"):
            self.assertEqual((self.repo / name).read_bytes(), (release / name).read_bytes())

        # Nothing was installed into the version that was running meanwhile.
        calls = (self.host / "calls.log").read_text()
        self.assertIn(f"pip {release}/venv/bin/pip", calls)
        self.assertNotIn(f"pip {self.app}/venv", calls)
        # The trial copy had its own state, and is gone.
        self.assertFalse((release / "check-state").exists())
        self.assertFalse((self.host / "aatf-admin-candidate.json").exists())

    def test_rollback_returns_to_the_version_before(self):
        self.assertEqual(0, self.update().returncode)
        first = self.running()["cwd"]
        self.assertEqual(0, self.update().returncode)
        second = self.running()["cwd"]
        self.assertNotEqual(first, second)

        for expected in (first, str(self.app)):
            result = self.update("--rollback")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(expected, self.running()["cwd"])
            self.assertEqual(200, self.health())
        self.assertEqual(self.before[1], self.unit.read_text())

        result = self.update("--rollback")
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(str(self.app), self.running()["cwd"])

    def test_rollback_to_a_version_that_no_longer_works_is_undone(self):
        self.assertEqual(0, self.update().returncode)
        first = self.running()["cwd"]
        self.assertEqual(0, self.update().returncode)
        second = self.running()["cwd"]
        (self.host / "refuse-releases").write_text(Path(first).name)
        result = self.update("--rollback")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Going back to the one that was running", result.stderr)
        self.assertEqual(second, self.running()["cwd"])
        self.assertEqual(200, self.health())

    def test_a_first_install_that_does_not_run_leaves_nothing_behind(self):
        self.command("systemctl", "stop", "aatf-admin.service")
        shutil.rmtree(self.app)
        self.unit.unlink()
        (self.host / "refuse-releases").touch()
        result = self.update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Nothing was installed", result.stderr)
        self.assertFalse(self.unit.exists())
        self.assertFalse((self.app / "current").is_symlink())
        self.assertEqual([], list((self.app / "releases").iterdir()))

        (self.host / "refuse-releases").unlink()
        result = self.update()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(200, self.health())

    def test_a_second_update_at_the_same_time_is_refused(self):
        (self.host / "update-running").touch()
        result = self.update()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Another update is running", result.stderr)
        self.assertEqual(self.before, self.snapshot())

    def test_an_update_stopped_while_it_builds_changes_nothing(self):
        with (self.repo / "admin_service" / "requirements.txt").open("a") as requirements:
            requirements.write("# slow\n")
        process = subprocess.Popen(["bash", str(SCRIPT)], env=self.env(), text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(200):
            if "pip " in (self.host / "calls.log").read_text():
                break
            time.sleep(0.05)
        process.terminate()
        stdout, stderr = process.communicate(timeout=30)
        self.assert_untouched(subprocess.CompletedProcess([], process.returncode, stdout, stderr), "")

    def test_only_the_running_version_and_the_one_before_are_kept(self):
        for _ in range(3):
            result = self.update()
            self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(2, len(list((self.app / "releases").iterdir())))


class DelegationTest(unittest.TestCase):
    def test_the_installed_unit_runs_what_the_link_points_to(self):
        paths = re.findall(r"/opt/aatf-admin\S*", "\n".join(
            line for line in (ROOT / "deploy/aatf-admin.service.example").read_text().splitlines()
            if not line.startswith("#")))
        self.assertEqual(["/opt/aatf-admin/current", "/opt/aatf-admin/current/venv/bin/uvicorn"], paths)

    def test_every_script_a_unit_starts_is_executable(self):
        for unit in (ROOT / "deploy" / "units").glob("*.service"):
            for name in re.findall(r"/home/ubuntu/ai-news-aggregator/((?:deploy|scripts)/\w+\.sh)",
                                   unit.read_text()):
                with self.subTest(unit=unit.name, script=name):
                    self.assertTrue(os.access(ROOT / name, os.X_OK))

    def test_both_ways_to_update_use_the_checked_one(self):
        for name in ("deploy/setup_admin_service.sh", "deploy/units/aatf-admin-redeploy.service"):
            with self.subTest(name):
                commands = "\n".join(
                    line for line in (ROOT / name).read_text().splitlines()
                    if not line.lstrip().startswith("#"))
                self.assertIn("update_admin_service.sh", commands)
                for direct in ("pip install", "rsync", "systemctl restart aatf-admin.service"):
                    self.assertNotIn(direct, commands)


if __name__ == "__main__":
    unittest.main()
