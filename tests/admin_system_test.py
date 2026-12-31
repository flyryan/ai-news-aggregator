"""The System screen: which versions run, the three host jobs, and the accounts.

The service, git and the log parser are the real ones. FakeHost stands in for
sudo, systemctl and journalctl, and every web request is answered here. The
words that the host's scripts write are read from those scripts, so a changed
line there fails here instead of becoming "unknown" on the screen.

  python3 -m unittest tests.admin_system_test -v
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from string import Template
from unittest.mock import patch

import httpx
import requests
from fastapi.testclient import TestClient

from admin_service import deploy_log, system
from admin_service.actions import ActionRunner
from admin_service.app import create_app
from admin_service.auth import Principal, TokenInvalid
from admin_service.config import AdminSettings
from admin_service.deploy_log import read_deploys
from scripts import source_egress

ROOT = Path(__file__).resolve().parents[1]
REAL_RUN = subprocess.run
ORIGIN = "https://admin.aatf.ai"

REBUILD, SYNC, UPDATE = ("aatf-rebuild-web.service", "aatf-git-sync.service",
                         "aatf-admin-redeploy.service")
BUTTONS = {"rebuild": ("rebuild-web", REBUILD), "sync": ("git-sync", SYNC),
           "update-panel": ("admin-redeploy", UPDATE)}
A, B, C = "a" * 40, "b" * 40, "c" * 40

# systemd's sd-messages.h
STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
STARTED = "39f53479d3a045ac8e11786248231fbf"
FAILED = "be02cf6855d2428ba40df7e9d022f03d"
FAILURE_RESULT = "d9b373ed55a64feb8242e02dbe79a49c"


def words(script, start, target=A):
    """The one line of a host script that begins like this, as it prints it."""
    text = (ROOT / script).read_text()
    found = [line for line in re.findall(r'^\s*(?:log|echo) "(.*?)"(?: >&2)?$', text, re.M)
             if line.startswith(start)]
    if len(found) != 1:
        raise AssertionError(f"{script} has {len(found)} lines that begin with {start!r}")
    return Template(found[0]).substitute(
        TARGET=target, REMOTE="origin", BRANCH="main", SERVICE="aatf-admin.service",
        ALLOWED_SIGNERS="/home/ubuntu/deploy_allowed_signers")


def deploy(target=A, verdict="Signature OK", until="=== Deploy completed", at="2026-12-30 09:52:14"):
    """What scripts/deploy.sh writes, up to and with the line `until`."""
    lines = []
    for start in ("=== Deploy started", "Fetching from origin", verdict, "Resetting to",
                  "Pull/reset completed", "Pushing to github-emu", "Push to github-emu",
                  "Resetting back", "=== Deploy completed"):
        lines.append(f"{at}: {words('scripts/deploy.sh', start, target)}")
        if start in (until, "ABORT"):
            break
    return lines


def sync(target=A, verdict="Signature OK", at="2026-12-30 23:45:01"):
    """What scripts/verified_sync.sh writes."""
    starts = ["Fetching ", verdict]
    if verdict != "ABORT: $REMOTE":
        starts += ["Resetting to", "Verified sync complete"]
    return [f"{at}: {words('scripts/verified_sync.sh', start, target)}" for start in starts]


REFUSED_SYNC = "ABORT: $REMOTE"


class DeployLogTest(unittest.TestCase):
    def setUp(self):
        self.log = Path(self.enterContext(tempfile.TemporaryDirectory())) / "deploy.log"
        self.addCleanup(time.tzset)  # after the time zone below is gone again
        self.enterContext(patch.dict(os.environ, {"TZ": "America/New_York"}))
        time.tzset()

    def read(self, *lines):
        self.log.write_text("".join(f"{line}\n" for line in lines))
        return read_deploys(self.log)

    def test_the_last_deploy_with_its_time_in_utc(self):
        self.assertEqual(
            {"refused": None, "deploy": {
                "at": "2026-12-30T14:52:14+00:00", "commit": B, "signature": "accepted",
                "mirror": "pushed", "ended": True}},
            self.read(*deploy(A, at="2026-12-29 08:00:00"), "HEAD is now at bbbbbbb", *deploy(B)))

    def test_a_refused_commit_ends_the_deploy(self):
        answer = self.read(*deploy(A), *deploy(B, "ABORT"))
        self.assertEqual(B, answer["refused"])
        self.assertEqual((B, "refused", None, False), tuple(
            answer["deploy"][key] for key in ("commit", "signature", "mirror", "ended")))

    def test_a_commit_that_is_accepted_later_is_no_longer_refused(self):
        self.assertIsNone(self.read(*deploy(B, "ABORT"), *sync(C))["refused"])

    def test_a_bypassed_check_is_not_an_accepted_signature(self):
        answer = self.read(*deploy(B, "WARNING: signature check bypassed"))
        self.assertEqual((B, "bypassed"), (answer["deploy"]["commit"], answer["deploy"]["signature"]))
        self.assertIsNone(answer["refused"])

    def test_the_mirror_is_pushed_only_when_the_log_says_so(self):
        for until, mirror in (("Resetting to", None), ("Pushing to github-emu", "started"),
                              ("Push to github-emu", "pushed")):
            with self.subTest(until):
                found = self.read(*deploy(until=until))["deploy"]
                self.assertEqual((mirror, False), (found["mirror"], found["ended"]))

    def test_the_nightly_sync_is_not_a_deploy(self):
        for name, before in (("ended", deploy(A)), ("cut short", deploy(A, until="Pushing to github-emu"))):
            with self.subTest(name):
                last = self.read(*before)["deploy"]
                self.assertEqual({"deploy": last, "refused": None}, self.read(*before, *sync(B)))
                self.assertEqual({"deploy": last, "refused": B},
                                 self.read(*before, *sync(B, REFUSED_SYNC)))
        self.assertEqual({"deploy": None, "refused": None}, self.read(*sync(A)))

    def test_the_cut_first_line_of_a_long_log_is_not_read(self):
        # The cut leaves exactly what would be the start of a deploy.
        half = deploy(until="=== Deploy started")[0] + "\n"
        rest = "\n".join(sync(A)) + "\n"
        noise = "x" * (deploy_log._TAIL - len(half) - len(rest) - 1) + "\n"
        self.log.write_text("an earlier line of git, and in it " + half + noise + rest)
        self.assertEqual({"deploy": None, "refused": None}, read_deploys(self.log))
        # The same text as a whole line is one.
        self.log.write_text(half + rest)
        self.assertIsNotNone(read_deploys(self.log)["deploy"])

    def test_a_deploy_before_the_part_that_is_read_is_not_known(self):
        noise = ["y" * 99] * (deploy_log._TAIL // 100 + 1)
        self.assertEqual({"deploy": None, "refused": B},
                         self.read(*deploy(A), *noise, *sync(B, REFUSED_SYNC)))

    def test_an_unreadable_log_is_not_an_empty_one(self):
        self.assertIsNone(read_deploys(self.log))
        self.assertIsNone(read_deploys(self.log.parent))
        self.assertEqual({"deploy": None, "refused": None}, self.read())


class FakeHost:
    """sudo, systemctl and journalctl, with units that run when a test says so.

    Like systemd it forgets a oneshot unit that ended well, which then reads
    exactly like one that never ran.
    """

    def __init__(self):
        self.journal, self.states, self.runs = {}, {}, 0
        self.refusal, self.away = None, False
        self.started, self.shown, self.read = [], [], []  # what the service asked for

    def _write(self, unit, at, **entry):
        when = time.time() if at is None else at
        self.journal.setdefault(unit, []).append((when, {"PRIORITY": "6", **entry}))

    def begin(self, unit, at=None):
        self.runs += 1
        self.states[unit] = {"ActiveState": "activating", "run": f"run{self.runs}"}
        self._write(unit, at, MESSAGE_ID=STARTING, MESSAGE="Starting...",
                    INVOCATION_ID=f"run{self.runs}")

    def say(self, unit, *lines, at=None, run=None):
        run = run or self.states[unit]["run"]
        for line in lines:
            self._write(unit, at, MESSAGE=line, _SYSTEMD_INVOCATION_ID=run)

    def end(self, unit, result="success", at=None, record=True):
        run = self.states.pop(unit)["run"]
        if result != "success":
            self.states[unit] = {"ActiveState": "failed", "Result": result, "run": run,
                                 "ExecMainStatus": "1"}
        if not record:
            return
        if result == "success":
            self._write(unit, at, MESSAGE_ID=STARTED, MESSAGE="Finished.", INVOCATION_ID=run)
        else:
            self._write(unit, at, MESSAGE_ID=FAILURE_RESULT, UNIT_RESULT=result,
                        MESSAGE=f"Failed with result '{result}'.", INVOCATION_ID=run)
            self._write(unit, at, MESSAGE_ID=FAILED, MESSAGE="Failed to start.", INVOCATION_ID=run)

    def run(self, command, **kwargs):
        """In place of subprocess.run."""
        play = {"sudo": self._sudo, "systemctl": self._systemctl,
                "journalctl": self._journalctl}.get(command[0])
        if play is None:
            return REAL_RUN(command, **kwargs)
        code, out, err = play(command[1:])
        return subprocess.CompletedProcess(command, code, out, err)

    def _sudo(self, args):
        if isinstance(self.refusal, Exception):
            raise self.refusal
        if self.refusal:
            return 1, "", self.refusal
        if args[:2] != ["-n", "/usr/local/sbin/aatf-admin-trigger"] or len(args) != 3:
            raise AssertionError(f"not a command that sudo allows: {args}")
        unit = dict(BUTTONS.values())[args[2]]
        self.started.append(unit)
        self.begin(unit)
        return 0, f"{unit}\n", ""

    def _systemctl(self, args):
        self.shown.append(args[1])
        if self.away:
            return 1, "", "Failed to connect to bus"
        state = {"ActiveState": "inactive", "Result": "success", "ExecMainStatus": "0", "Job": "",
                 **self.states.get(args[1], {})}
        asked = [arg.partition("=")[2] for arg in args if arg.startswith("--property=")]
        return 0, "".join(f"{name}={state[name]}\n" for name in asked), ""

    def _journalctl(self, args):
        unit = args[args.index("-u") + 1]
        self.read.append(unit)
        given = dict(arg.split("=", 1) for arg in args if arg.startswith("--") and "=" in arg)
        fields, since = given["--output-fields"].split(","), int(given["--since"].removeprefix("@"))
        found = [(when, entry) for when, entry in self.journal.get(unit, []) if when >= since]
        found = found[-int(args[args.index("-n") + 1]):]
        lines = [json.dumps({"__CURSOR": "x", "__REALTIME_TIMESTAMP": str(int(when * 1e6)),
                             **{k: v for k, v in entry.items() if k in fields}})
                 for when, entry in found]
        return 0, "".join(f"{line}\n" for line in ["not json", *lines]), ""


class HostCase(unittest.TestCase):
    def setUp(self):
        self.host = FakeHost()
        self.enterContext(patch.object(subprocess, "run", self.host.run))
        self.enterContext(patch.object(shutil, "which", lambda name: f"/usr/bin/{name}"))


class JournalTest(HostCase):
    """ActionRunner.run_since: how a run ended, from the journal alone."""

    PRESSED = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)

    def at(self, seconds):
        return self.PRESSED.timestamp() + seconds

    def ran(self):
        run = ActionRunner(None).run_since(SYNC, self.PRESSED.isoformat())
        return run.outcome, run.result, run.lines

    def test_a_run_that_worked(self):
        self.host.begin(SYNC, self.at(0))
        self.host.say(SYNC, "one", "", "two", at=self.at(1))
        self.assertEqual((None, "", ["one", "two"]), self.ran())
        self.host.end(SYNC, at=self.at(2))
        self.assertEqual(("succeeded", "", ["one", "two"]), self.ran())

    def test_a_run_that_failed_and_by_what(self):
        for result in ("exit-code", "timeout", "oom-kill"):
            with self.subTest(result):
                self.host.journal.clear()
                self.host.begin(SYNC, self.at(0))
                self.host.say(SYNC, "one", at=self.at(1))
                self.host.end(SYNC, result, at=self.at(2))
                self.assertEqual(("failed", result, ["one"]), self.ran())

    def test_no_record_is_never_a_success(self):
        nothing = (None, "", [])
        self.assertEqual(nothing, self.ran())
        self.host.begin(SYNC, self.at(0))
        self.host.end(SYNC, record=False)
        self.assertEqual(nothing, self.ran())
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("journalctl", 20)):
            self.assertEqual(nothing, self.ran())
        with patch.object(shutil, "which", return_value=None):
            self.assertEqual(nothing, self.ran())

    def test_only_the_first_run_since_then(self):
        self.host.begin(SYNC, self.at(-60))
        earlier = self.host.states[SYNC]["run"]
        self.host.say(SYNC, "earlier", at=self.at(-50))
        self.host.say(SYNC, "earlier, but late", at=self.at(1))
        self.host.end(SYNC, at=self.at(1))
        self.assertEqual((None, "", []), self.ran())  # it began before
        self.host.begin(SYNC, self.at(2))
        self.host.say(SYNC, "earlier, and very late", at=self.at(3), run=earlier)
        self.host.say(SYNC, "this one", at=self.at(3))
        self.host.end(SYNC, "exit-code", at=self.at(4))
        self.host.begin(SYNC, self.at(60))
        self.host.say(SYNC, "a later one", at=self.at(61))
        self.host.end(SYNC, at=self.at(62))
        self.assertEqual(("failed", "exit-code", ["this one"]), self.ran())

    def test_a_run_that_printed_more_than_is_read(self):
        self.host.begin(SYNC, self.at(0))
        self.host.say(SYNC, *(f"line {n}" for n in range(3000)), at=self.at(1))
        self.host.end(SYNC, at=self.at(2))
        outcome, _, lines = self.ran()
        self.assertEqual(("succeeded", "line 2999"), (outcome, lines[-1]))

    def test_lines_are_plain_text(self):
        self.host.begin(SYNC, self.at(0))
        self.host.say(SYNC, "\x1b[1;31mred\x1b[0m  ", list("\x1b[32m✓\x1b[39m built".encode()),
                      None, "\x1b[0m", at=self.at(1))
        self.assertEqual(["red", "✓ built"], self.ran()[2])


class _Verifier:
    """Stands in for the Access check, which tests/admin_auth_test.py covers."""

    def verify(self, token):
        kind = {"good": "user", "robot": "service_token"}.get(token)
        if kind is None:
            raise TokenInvalid("bad token")
        return Principal(email="operator@example.com", subject="1", kind=kind)


class SystemCase(HostCase):
    """A checkout, a panel that was installed from it, and a site built from it."""

    def setUp(self):
        super().setUp()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.release = self.tmp / "repo", self.tmp / "release"
        self.repo.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "PATH": os.environ["PATH"], "HOME": str(self.tmp),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
            # As on the host, where the checkout belongs to another user.
            "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1",
            "ADMIN_CF_TEAM_DOMAIN": "testteam.cloudflareaccess.com", "ADMIN_CF_AUD": "aud",
            "ADMIN_ALLOWED_EMAILS": "operator@example.com", "ADMIN_GITHUB_TOKEN": "gh-secret",
            "ADMIN_STATE_DB": str(self.tmp / "state" / "admin.sqlite3"),
            "ADMIN_REPO_DIR": str(self.repo), "ADMIN_SITE_DIR": str(self.tmp / "site"),
            "SOCIALDATA_API_KEY": "sd-secret", "SCRAPECREATORS_API_KEY": "sc-secret",
            "OPENROUTER_API_KEY": "or-secret",
        }, clear=True))
        self.git("init", "-q", "-b", "main")
        self.head = self.commit({
            "frontend/app.ts": "1", "frontend/tests/app.test.ts": "1", "nginx.conf": "1",
            "Dockerfile.web": "1", "docker-compose.web.yml": "1", "README.md": "1",
            "admin_service/app.py": "1", "admin_service/deep/part.py": "1",
            "scripts/source_egress.py": "1", "deploy/aatf-admin.service.example": "1"})
        self.install()
        self.enterContext(patch.object(system, "_RUNNING", self.release))

        self.main = self.head  # GitHub's answer: a commit, a status code or an error
        self.token = httpx.Response(200)  # its answer about the token, or an error
        self.to_github = []
        self.enterContext(patch.object(httpx, "get", self.github))
        self.web = {
            "/_app/version.json": json.dumps({"version": self.head}),
            "/data/index.json": '{"dates": []}',
            "/user/balance": '{"balance_usd": 7.13}',
            "/v1/account/credit-balance": '{"creditCount": 25037}',
            "/api/v1/credits": '{"data": {"total_credits": 100, "total_usage": 80}}',
        }
        self.asked = []
        self.enterContext(patch.object(source_egress.time, "sleep"))
        self.enterContext(patch.object(
            requests.adapters.HTTPAdapter, "send", lambda _, request, **kwargs: self.answer(request)))
        self.pages(self.head)
        self.log(*deploy(self.head))
        self.open_panel()

    # --- the edges ----------------------------------------------------------------

    def github(self, url, **kwargs):
        self.to_github.append((url, kwargs["headers"]))
        said = self.main if url.endswith("/git/ref/heads/main") else self.token
        if isinstance(said, str):
            return httpx.Response(200, json={"object": {"sha": said}})
        if isinstance(said, Exception):
            raise said
        return said

    def answer(self, request):
        """The public site and the vendors. A path without an answer is down."""
        path = "/" + request.url.split("/", 3)[3]
        self.asked.append(path)
        said = self.web.get(path, requests.ConnectionError("down"))
        said = said() if callable(said) else said
        if isinstance(said, Exception):
            raise said
        response = requests.Response()
        response.url = request.url
        response.status_code, response._content = (
            (said, b"{}") if isinstance(said, int) else (200, said.encode()))
        return response

    # --- the files ----------------------------------------------------------------

    def git(self, *args):
        return REAL_RUN(["git", "-c", f"safe.directory={self.repo}", "-C", str(self.repo), *args],
                        capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files):
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        self.git("add", "-A", "--", *files)
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def install(self):
        """What deploy/update_admin_service.sh leaves behind."""
        shutil.rmtree(self.release, ignore_errors=True)
        (self.release / "scripts").mkdir(parents=True)
        shutil.copytree(self.repo / "admin_service", self.release / "admin_service")
        shutil.copy(self.repo / "scripts/source_egress.py", self.release / "scripts")
        shutil.copy(self.repo / "deploy/aatf-admin.service.example",
                    self.release / "aatf-admin.service")
        (self.release / "commit").write_text(self.head + "\n")
        (self.release / "admin_service" / "__pycache__").mkdir()
        (self.release / "admin_service" / "__pycache__" / "app.pyc").write_text("compiled")

    def pages(self, version):
        """The panel's own copy of the pages."""
        folder = self.tmp / "site" / "_app"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "version.json").write_text(json.dumps({"version": version}))

    def log(self, *lines):
        (self.repo / "logs").mkdir(exist_ok=True)
        (self.repo / "logs" / "deploy.log").write_text("".join(f"{line}\n" for line in lines))

    # --- the panel ----------------------------------------------------------------

    def open_panel(self):
        """A new process of the service, on the same records."""
        self.app = create_app(AdminSettings.from_env(), verifier=_Verifier())
        self.addCleanup(self.app.state.store.close)
        self.client = TestClient(self.app)
        self.system = self.app.state.system

    def call(self, method, path, expected=200, who="good"):
        response = self.client.request(method, path, headers={
            "X-Requested-With": "XMLHttpRequest", "Origin": ORIGIN, "cf-access-jwt-assertion": who})
        self.assertEqual(expected, response.status_code, response.text)
        self.assertNotIn("-secret", response.text)
        return response.json()

    def state(self):
        return self.call("GET", "/api/system")

    def press(self, button, expected=200, **kwargs):
        return self.call("POST", f"/api/system/{button}", expected, **kwargs)

    def job(self, number):
        return self.call("GET", f"/api/jobs/{number}")

    def how(self, number):
        job = self.job(number)
        return job["state"], job["reason"]


class SiteTest(SystemCase):
    def attention(self):
        return [(entry["title"], entry["level"]) for entry in self.state()["attention"]]

    def test_everything_is_the_newest(self):
        answer = self.state()
        self.assertEqual(
            {"commit": self.head, "main": self.head, "error": None, "refused": None,
             "log_read": True, "pages": {"built": self.head, "waiting": 0, "answered": True}},
            {key: value for key, value in answer["site"].items() if key != "deploy"})
        self.assertEqual((self.head, "accepted"), (answer["site"]["deploy"]["commit"],
                                                   answer["site"]["deploy"]["signature"]))
        self.assertEqual(([], []), (answer["attention"], answer["unchecked"]))

    def test_the_site_can_be_behind_main(self):
        self.main = C
        site = self.state()["site"]
        self.assertEqual((self.head, C), (site["commit"], site["main"]))

    def test_only_changes_to_the_pages_wait_for_a_rebuild(self):
        self.commit({"README.md": "2", "admin_service/app.py": "2"})
        self.commit({"frontend/tests/app.test.ts": "2"})
        self.assertEqual(0, self.state()["site"]["pages"]["waiting"])
        self.commit({"frontend/app.ts": "2"})
        self.assertEqual(1, self.state()["site"]["pages"]["waiting"])
        self.assertIn(("1 page change waits for a rebuild", "warn"), self.attention())
        for name in ("nginx.conf", "Dockerfile.web", "docker-compose.web.yml"):
            self.commit({name: "2"})
        self.assertEqual(4, self.state()["site"]["pages"]["waiting"])
        self.assertIn(("4 page changes wait for a rebuild", "warn"), self.attention())

    def test_the_rebuild_and_the_screen_mean_the_same_pages(self):
        script = (ROOT / "deploy" / "rebuild_web.sh").read_text()
        [inputs] = re.findall(r"^PAGE_INPUTS=\((.*)\)$", script, re.M)
        self.assertEqual(shlex.split(inputs), list(system.PAGE_INPUTS))

    def test_pages_of_an_unknown_build_are_not_called_current(self):
        for name, version, built, answered in (
            ("a build from before", '{"version": "1798684042172"}', None, True),
            ("a commit that the checkout does not have", json.dumps({"version": B}), B, True),
            ("not a version file", "<html>", None, False),
            ("no version in it", "{}", None, False),
            ("the site is down", requests.ConnectionError("down"), None, False),
            ("the site has an error", 502, None, False),
        ):
            with self.subTest(name):
                self.web["/_app/version.json"] = version
                answer = self.state()
                self.assertEqual({"built": built, "waiting": None, "answered": answered},
                                 answer["site"]["pages"])
                self.assertEqual((["the site's pages"], []),
                                 (answer["unchecked"], answer["attention"]))

    def test_a_refused_commit_is_shown_until_another_takes_its_place(self):
        self.log(*deploy(self.head), *deploy(B, "ABORT"))
        self.main = B
        self.assertEqual(B, self.state()["site"]["refused"])
        self.assertEqual([("A new commit was refused", "bad")], self.attention())
        self.assertIn("bbbbbbbb", self.state()["attention"][0]["text"])
        self.main = httpx.ConnectError("down")  # nothing says that it was replaced
        self.assertEqual(B, self.state()["site"]["refused"])
        self.main = C
        self.assertEqual((None, []), (self.state()["site"]["refused"], self.attention()))

    def test_a_refused_commit_that_went_live_after_all_is_not_shown(self):
        self.log(*deploy(self.head, "ABORT"))
        self.assertEqual((None, []), (self.state()["site"]["refused"], self.attention()))

    def test_without_github_the_newest_commit_is_not_known(self):
        for answer in (httpx.ConnectError("down"), httpx.Response(500),
                       httpx.Response(403, text="API rate limit exceeded")):
            self.main = answer
            found = self.state()
            self.assertEqual((self.head, None), (found["site"]["commit"], found["site"]["main"]))
            self.assertTrue(found["site"]["error"])
            self.assertEqual(["the site's version"], found["unchecked"])

    def test_an_unreadable_log_or_checkout_is_said(self):
        (self.repo / "logs" / "deploy.log").unlink()
        site = self.state()["site"]
        self.assertEqual((None, None, False), (site["deploy"], site["refused"], site["log_read"]))
        shutil.rmtree(self.repo / ".git")
        answer = self.state()
        self.assertEqual((None, None),
                         (answer["site"]["commit"], answer["site"]["pages"]["waiting"]))
        self.assertEqual(["the site's version", "the site's pages"], answer["unchecked"])


class PanelTest(SystemCase):
    def service(self):
        answer = self.state()
        return (answer["panel"]["service"]["current"],
                "A panel update is ready" in [entry["title"] for entry in answer["attention"]],
                "the panel's version" in answer["unchecked"])

    def test_the_same_files_need_no_update(self):
        self.commit({"README.md": "2", "frontend/app.ts": "2"})
        self.assertEqual((True, False, False), self.service())
        self.assertEqual(self.head, self.state()["panel"]["service"]["commit"])

    def test_whatever_an_update_installs_makes_it_older(self):
        for name in ("admin_service/deep/part.py", "admin_service/new.py",
                     "scripts/source_egress.py", "deploy/aatf-admin.service.example"):
            with self.subTest(name):
                self.commit({name: f"changed for {name}"})
                self.assertEqual((False, True, False), self.service())
                self.install()
                self.assertEqual((True, False, False), self.service())
        (self.repo / "admin_service" / "new.py").unlink()
        self.assertEqual((False, True, False), self.service())

    def test_what_cannot_be_compared_is_unknown(self):
        (self.release / "aatf-admin.service").unlink()
        self.assertEqual((None, False, True), self.service())
        self.assertEqual(self.head, self.state()["panel"]["service"]["commit"])

    def test_its_commit_is_unknown_when_the_update_did_not_note_it(self):
        for text in ("", "HEAD", None):
            if text is None:
                (self.release / "commit").unlink()
            else:
                (self.release / "commit").write_text(text)
            self.assertIsNone(self.state()["panel"]["service"]["commit"])
            self.assertEqual((True, False, False), self.service())

    def test_its_pages_are_compared_with_the_site(self):
        self.assertEqual({"built": self.head, "same": True}, self.state()["panel"]["pages"])
        self.pages(B)
        self.assertEqual({"built": B, "same": False}, self.state()["panel"]["pages"])
        self.web["/_app/version.json"] = 502
        self.assertEqual({"built": B, "same": None}, self.state()["panel"]["pages"])
        (self.tmp / "site" / "_app" / "version.json").unlink()
        self.assertEqual({"built": None, "same": None}, self.state()["panel"]["pages"])


class HostJobTest(SystemCase):
    def test_each_button_starts_its_own_unit_and_reads_no_other(self):
        for button, (action, unit) in BUTTONS.items():
            with self.subTest(button):
                for _, other in BUTTONS.values():
                    if other != unit:
                        self.host.begin(other)
                        self.host.say(other, "somebody else's line")
                        self.host.end(other, "exit-code")
                self.host.started.clear()
                job = self.press(button)
                self.assertEqual((action, "running", "operator@example.com"),
                                 (job["action"], job["state"], job["principal"]))
                self.assertEqual([unit], self.host.started)
                self.host.say(unit, "its own line")
                self.host.shown.clear()
                self.host.read.clear()
                shown = self.job(job["id"])
                self.assertEqual(("running", ["its own line"]), (shown["state"], shown["output"]))
                self.host.end(unit)
                self.assertEqual("succeeded", self.job(job["id"])["state"])
                self.assertEqual(({unit}, {unit}), (set(self.host.shown), set(self.host.read)))

    def test_there_are_no_other_buttons(self):
        for button in ("rebuild-web", "hero-regen", "sync%20now", "Sync"):
            self.press(button, 404)
        self.assertEqual(([], []), (self.host.started, self.app.state.store.jobs()))

    def test_a_service_token_may_look_and_start_nothing(self):
        self.call("GET", "/api/system", who="robot")
        for button in BUTTONS:
            self.press(button, 403, who="robot")
        self.assertEqual(([], []), (self.host.started, self.app.state.store.jobs()))

    def test_a_running_job_is_not_started_again(self):
        first = self.press("sync")
        self.press("sync", 409)
        self.assertEqual("running", self.state()["jobs"]["sync"]["state"])
        self.press("rebuild")  # another one is no reason to refuse
        self.host.end(SYNC)
        self.assertGreater(self.press("sync")["id"], first["id"])
        self.assertEqual([SYNC, REBUILD, SYNC], self.host.started)

    def test_two_presses_at_the_same_moment_start_one(self):
        # Both would meet here, between the check and the start, if they could.
        both = threading.Barrier(2)

        def version():
            try:
                both.wait(0.5)
            except threading.BrokenBarrierError:
                pass
            return json.dumps({"version": self.head})

        self.web["/_app/version.json"] = version

        def press(_):
            try:
                return self.system.start("rebuild", "operator@example.com")["state"]
            except system.Refused as exc:
                return exc.status

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual({"running", 409}, set(pool.map(press, range(2))))
        self.assertEqual([REBUILD], self.host.started)

    def test_what_was_started_elsewhere_is_shown_and_not_started_again(self):
        for name, state in (("running", {"ActiveState": "activating"}),
                            ("waiting its turn", {"ActiveState": "inactive", "Job": "123"})):
            with self.subTest(name):
                self.host.states[SYNC] = {**state, "run": "nightly"}
                self.press("sync", 409)
                self.assertEqual((None, "running"), tuple(
                    self.state()["jobs"]["sync"][key] for key in ("id", "state")))
                [job] = self.call("GET", "/api/jobs?running=1")["jobs"]
                self.assertEqual((None, "git-sync"), (job["id"], job["action"]))
        self.assertEqual(([], []), (self.host.started, self.app.state.store.jobs()))
        self.host.end(SYNC)
        self.assertIsNone(self.state()["jobs"]["sync"])
        self.assertEqual([], self.call("GET", "/api/jobs?running=1")["jobs"])

    def test_a_job_of_ours_is_listed_once(self):
        job = self.press("sync")
        self.assertEqual([job["id"]], [j["id"] for j in self.call("GET", "/api/jobs?running=1")["jobs"]])

    def test_a_refusal_of_the_host_is_a_failed_job(self):
        for refusal, said in (("sudo: a password is required", "a password is required"),
                              (subprocess.TimeoutExpired("sudo", 30), "could not start")):
            with self.subTest(said):
                self.host.refusal = refusal
                self.assertIn(said, self.press("sync", 502)["detail"])
                job = self.state()["jobs"]["sync"]
                self.assertEqual("failed", job["state"])
                self.assertIn(said, job["reason"])
        self.host.refusal = None
        self.press("sync")

    def test_the_output_is_its_newest_lines(self):
        job = self.press("rebuild")["id"]
        self.host.say(REBUILD, *(f"line {n}" for n in range(500)))
        output = self.job(job)["output"]
        self.assertEqual((system._OUTPUT_LINES, "line 499"), (len(output), output[-1]))

    def test_the_end_is_recorded_once_with_its_time(self):
        job = self.press("sync")["id"]
        self.assertIsNone(self.job(job)["finished_at"])
        self.host.end(SYNC)
        for path in ("/api/system", "/api/jobs", "/api/history"):
            self.call("GET", path)
        ended = self.job(job)
        self.assertEqual(("succeeded", ""), (ended["state"], ended["reason"]))
        self.assertTrue(ended["finished_at"])
        self.assertEqual([("git-sync", "succeeded", job)], [
            (entry["action"], entry["state"], entry["id"])
            for entry in self.call("GET", "/api/history")["entries"]])

    def test_an_earlier_run_is_not_the_result_of_this_job(self):
        self.host.begin(SYNC, time.time() - 60)
        self.host.end(SYNC, at=time.time() - 50)
        job = self.press("sync")["id"]
        self.host.end(SYNC, record=False)
        self.assertEqual("running", self.job(job)["state"])

    def test_nor_is_a_run_that_began_in_the_same_second(self):
        # A sync that fails at once can be asked for again right away.
        with patch("admin_service.store._now", return_value=datetime.now(timezone.utc).isoformat(timespec="seconds")):
            first = self.press("sync")["id"]
            self.host.say(SYNC, "the first")
            self.host.end(SYNC, "exit-code")
            self.assertEqual(("failed", "the first"), self.how(first))
            second = self.press("sync")["id"]
        self.host.say(SYNC, "the second")
        self.assertEqual(["the second"], self.job(second)["output"])
        self.host.end(SYNC)
        self.assertEqual(("succeeded", ""), self.how(second))


class NoRecordTest(SystemCase):
    """A unit that ended and left nothing in the journal."""

    def setUp(self):
        super().setUp()
        self.number = self.press("sync")["id"]

    def test_only_two_rounds_without_a_record_give_a_job_up(self):
        self.system.follow()
        self.system.follow()
        self.assertEqual("running", self.how(self.number)[0])
        self.host.end(SYNC, record=False)
        for _ in range(3):  # looking at it is not a round
            self.assertEqual("running", self.how(self.number)[0])
            self.state()
        self.system.follow()
        self.assertEqual("running", self.how(self.number)[0])
        self.system.follow()
        self.assertEqual(("unknown", "The host kept no record of how it ended."),
                         self.how(self.number))

    def test_a_record_that_comes_late_counts(self):
        run = self.host.states[SYNC]["run"]
        self.host.end(SYNC, record=False)
        self.system.follow()
        self.host.states[SYNC] = {"run": run}
        self.host.end(SYNC)
        self.system.follow()
        self.assertEqual(("succeeded", ""), self.how(self.number))

    def test_the_two_rounds_follow_each_other(self):
        self.host.end(SYNC, record=False)
        self.system.follow()
        self.host.away = True
        self.system.follow()
        self.host.away = False
        self.system.follow()
        self.assertEqual("running", self.how(self.number)[0])

    def test_a_silent_systemd_ends_nothing(self):
        self.host.end(SYNC)
        self.host.away = True
        for _ in range(4):
            self.system.follow()
        self.assertEqual("running", self.how(self.number)[0])
        self.assertEqual("running", self.state()["jobs"]["sync"]["state"])
        self.host.away = False
        self.assertEqual("succeeded", self.how(self.number)[0])


class NewProcessTest(SystemCase):
    def test_an_update_is_recorded_by_the_version_that_it_started(self):
        for result, state in (("success", "succeeded"), ("exit-code", "failed")):
            with self.subTest(result):
                job = self.press("update-panel")["id"]
                self.assertEqual("running", self.how(job)[0])
                self.app.state.store.close()
                self.host.say(UPDATE, "Switching to it")
                self.open_panel()
                self.assertEqual("running", self.how(job)[0])
                self.press("update-panel", 409)
                self.host.end(UPDATE, result)
                self.system.follow()
                self.assertEqual(state, self.app.state.store.job(job)["state"])


class ReasonTest(SystemCase):
    """What the operator reads about a job that failed."""

    def failed(self, button, *lines, result="exit-code"):
        unit = BUTTONS[button][1]
        job = self.press(button)["id"]
        self.host.say(unit, *lines)
        self.host.end(unit, result)
        state, reason = self.how(job)
        self.assertEqual("failed", state)
        return reason

    def test_a_rebuild_says_what_readers_have_now(self):
        error = "#10 ERROR: exit code: 1"
        self.assertEqual(f"{error}. The earlier site is still up.",
                         self.failed("rebuild", "building", error))
        version, index = self.web["/_app/version.json"], self.web["/data/index.json"]
        for name, after, said in (
            ("other pages", {"/_app/version.json": json.dumps({"version": B})},
             "The site answers, with other pages than before."),
            ("no version", {"/_app/version.json": 502},
             "The site answers. Whether these are the earlier pages is not known."),
            ("down", {"/data/index.json": 502}, "The site does not answer."),
            ("a page in place of the data", {"/data/index.json": "<html>"}, "The site does not answer."),
            ("something else in place of the data", {"/data/index.json": "[]"}, "The site does not answer."),
        ):
            with self.subTest(name):
                self.web.update({"/_app/version.json": version, "/data/index.json": index})
                job = self.press("rebuild")["id"]
                self.web.update(after)
                self.host.say(REBUILD, error)
                self.host.end(REBUILD, "exit-code")
                self.assertEqual(("failed", f"{error}. {said}"), self.how(job))

    def test_an_unknown_site_before_is_not_called_the_earlier_one(self):
        self.web["/_app/version.json"] = 502
        self.assertIn("is not known", self.failed("rebuild", "x"))

    def test_the_host_stopping_it_counts_more_than_its_last_line(self):
        for result, said in (("timeout", "It took too long and was stopped."),
                             ("oom-kill", "The host ran out of memory.")):
            self.assertEqual(f"{said} The earlier site is still up.",
                             self.failed("rebuild", "a harmless line", result=result))
            self.assertEqual(said, self.failed("update-panel", "a harmless line", result=result))

    def test_a_sync_says_in_plain_words_why_nothing_changed(self):
        self.assertEqual("The newest commit on main has no accepted signature, so nothing changed.",
                         self.failed("sync", *sync(B, REFUSED_SYNC), "a line after it"))
        self.assertEqual(
            "The list of accepted signatures could not be read, so nothing changed.",
            self.failed("sync", "2026-12-30 23:45:01: "
                        + words("scripts/verified_sync.sh", "ABORT: allowed-signers")))
        self.assertEqual("fatal: unable to access GitHub", self.failed(
            "sync", sync()[0], "2026-12-30 23:45:02: fatal: unable to access GitHub"))

    def test_an_update_says_which_version_runs(self):
        script = "deploy/update_admin_service.sh"
        for start in ("Update stopped.", "The service did not start", "The new version failed in place.",
                      "The new version failed in place, and so did"):
            with self.subTest(start):
                said = words(script, start)
                self.assertEqual(said, self.failed(
                    "update-panel", "Building it", said, words(script, "See: journalctl -u $SERVICE")))
        self.assertEqual("Another update is running.",
                         self.failed("update-panel", "Another update is running."))

    def test_a_job_that_printed_nothing_or_very_much(self):
        self.assertEqual("The host gave no reason.", self.failed("sync"))
        self.assertEqual("x" * 500, self.failed("sync", "x" * 900))


class AccountsTest(SystemCase):
    PATHS = {"socialdata": "/user/balance", "scrapecreators": "/v1/account/credit-balance",
             "openrouter": "/api/v1/credits"}

    def connections(self):
        return {row["vendor"]: row["connection"]
                for row in self.call("GET", "/api/accounts")["balances"]}

    def gh(self):
        return self.call("GET", "/api/accounts")["github"]

    def test_the_connection_of_each_vendor(self):
        self.assertEqual(dict.fromkeys(self.PATHS, "working"), self.connections())
        for vendor, path in self.PATHS.items():
            works = self.web[path]
            for answer, expected in ((401, "failing"), (403, "failing"), (500, "unknown"),
                                     ("{}", "unknown"), (requests.ConnectionError(), "unknown"),
                                     (works, "working")):
                with self.subTest(vendor=vendor, answer=str(answer)):
                    self.web[path] = answer
                    self.assertEqual({**dict.fromkeys(self.PATHS, "working"), vendor: expected},
                                     self.connections())

    def test_a_vendor_that_is_away_after_it_refused_the_key_is_unknown(self):
        self.web["/api/v1/credits"] = 401
        self.assertEqual("failing", self.connections()["openrouter"])
        self.web["/api/v1/credits"] = 500
        self.assertEqual("unknown", self.connections()["openrouter"])

    def test_a_key_that_is_not_set_is_not_set_even_after_a_reading(self):
        self.connections()
        self.asked.clear()
        del os.environ["OPENROUTER_API_KEY"]
        self.assertEqual("not_set", self.connections()["openrouter"])
        self.assertNotIn("/api/v1/credits", self.asked)

    def test_a_token_that_works_and_what_github_says_about_its_end(self):
        for said, expires in (("2027-03-30 12:00:00 UTC", "2027-03-30T12:00:00+00:00"),
                              ("2027-03-30 12:00:00 -0500", "2027-03-30T12:00:00-05:00"),
                              ("next spring", "unreadable"), (None, "none")):
            with self.subTest(said):
                self.token = httpx.Response(200, headers={
                    "github-authentication-token-expiration": said} if said else {})
                self.assertEqual({"state": "working", "expires": expires, "reason": None}, self.gh())

    def test_a_token_that_github_refuses_and_an_answer_that_says_nothing_about_it(self):
        for answer, state, said in (
            (httpx.Response(401), "failing", "refused the token"),
            (httpx.Response(403), "failing", "does not open this repository"),
            (httpx.Response(404), "failing", "does not open this repository"),
            (httpx.Response(403, text="API rate limit exceeded"), "unknown", "rate limit"),
            (httpx.Response(429), "unknown", "rate limit"),
            (httpx.Response(502), "unknown", "HTTP 502"),
            (httpx.ConnectError("down"), "unknown", "did not answer"),
        ):
            with self.subTest(answer=repr(answer), state=state):
                self.token = answer
                found = self.gh()
                self.assertEqual((state, None), (found["state"], found["expires"]))
                self.assertIn(said, found["reason"])

    def test_the_token_goes_to_github_only_and_without_one_nothing_is_asked(self):
        self.gh()
        [(url, headers)] = self.to_github
        self.assertTrue(url.startswith("https://api.github.com/"))
        self.assertEqual("Bearer gh-secret", headers["Authorization"])
        del os.environ["ADMIN_GITHUB_TOKEN"]
        self.open_panel()
        self.to_github.clear()
        self.assertEqual({"state": "not_set", "expires": None, "reason": None}, self.gh())
        self.assertEqual([], self.to_github)

    def test_a_service_token_may_look(self):
        self.call("GET", "/api/accounts", who="robot")


if __name__ == "__main__":
    unittest.main()
