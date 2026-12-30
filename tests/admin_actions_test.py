"""Security guard: the privileged-action path must not be widenable.

Context / why this exists
-------------------------
The admin panel runs as `aatfadmin`, a user deliberately kept out of the
`docker` group -- on this host `ubuntu` is in both `sudo` and `docker`, which
is effective root, and the panel holds a GitHub token that can spend money.
The only privilege `aatfadmin` has is one sudo entry pointing at one wrapper
script.

That makes two things load-bearing:

1. The sudoers entry must name exact commands. A rule like
   `systemctl start aatf-*` lets a caller start any unit whose name they can
   arrange to exist.
2. The wrapper must validate its action against a fixed allowlist and must not
   interpolate caller input into a shell. The hero draft id (a date and a
   number) reaches a systemd instance name; `2026-01-01-001; rm -rf /` must be
   rejected by pattern, not escaped and hoped for.

Both layers were verified against real sudo on the host: the glob denies
injection, traversal, non-dates, and extra arguments before the wrapper runs.

  python3 -m unittest tests.admin_actions_test -v
"""

import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
WRAPPER = REPO_ROOT / "deploy" / "aatf-admin-trigger"
SUDOERS = REPO_ROOT / "deploy" / "aatf-admin.sudoers"
UNITS_DIR = REPO_ROOT / "deploy" / "units"

EXPECTED_ACTIONS = {"rebuild-web", "git-sync", "hero-regen", "publish-hero", "admin-redeploy",
                    "publish-rerun"}
NAMED_ACTIONS = ("hero-regen", "publish-hero", "publish-rerun")  # these take an id


def _sudoers_command_lines():
    lines = []
    for line in SUDOERS.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(stripped)
    return lines


class SudoersTest(unittest.TestCase):
    def test_sudoers_exists(self):
        self.assertTrue(SUDOERS.is_file(), "deploy/aatf-admin.sudoers must exist")

    def test_sudoers_grants_only_the_wrapper_and_readonly_status(self):
        for line in _sudoers_command_lines():
            command = line.split("NOPASSWD:", 1)[-1].strip()
            allowed = command.startswith("/usr/local/sbin/aatf-admin-trigger") or (
                command.startswith("/usr/bin/systemctl show ")
            )
            self.assertTrue(
                allowed,
                f"sudoers grants something beyond the wrapper and read-only status: "
                f"{command!r}. Every privileged path must funnel through the one "
                "validated script.",
            )

    def test_sudoers_has_no_star_wildcards(self):
        # `[0-9]` constrains; `*` does not. A star in the command turns an exact
        # allowlist into a pattern match over anything the caller can name.
        for line in _sudoers_command_lines():
            self.assertNotIn(
                "*", line,
                f"wildcard in sudoers command: {line!r}. Enumerate the permitted "
                "invocations, or constrain with character classes.",
            )

    def test_sudoers_does_not_grant_all(self):
        self.assertNotRegex(
            SUDOERS.read_text(), r"NOPASSWD:\s*ALL",
            "NOPASSWD: ALL is unrestricted root for the panel user",
        )

    def test_arguments_are_shaped_like_the_id_of_a_draft_or_rerun(self):
        for action in NAMED_ACTIONS:
            with self.subTest(action):
                [line] = [l for l in _sudoers_command_lines() if f" {action}" in l]
                self.assertTrue(
                    line.endswith(f" {action} [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"
                                  "-[0-9][0-9][0-9]"),
                    "the id must be constrained by a character-class glob so sudo "
                    "refuses injection before the wrapper runs",
                )


class WrapperTest(unittest.TestCase):
    def setUp(self):
        self.body = WRAPPER.read_text()

    def test_wrapper_is_executable_bash_with_strict_mode(self):
        self.assertTrue(self.body.startswith("#!/bin/bash"))
        self.assertIn("set -euo pipefail", self.body)

    def test_wrapper_enumerates_exactly_the_known_actions(self):
        for action in EXPECTED_ACTIONS:
            self.assertIn(action, self.body, f"wrapper does not handle {action!r}")

    def test_wrapper_syntax_is_valid(self):
        result = subprocess.run(
            ["bash", "-n", str(WRAPPER)], capture_output=True, text=True
        )
        self.assertEqual(0, result.returncode, result.stderr)

    def test_wrapper_rejects_unknown_actions_before_touching_systemctl(self):
        case_pos = self.body.find("case")
        systemctl_pos = self.body.find("systemctl")
        self.assertNotEqual(-1, case_pos, "wrapper must dispatch via case")
        self.assertLess(
            case_pos, systemctl_pos,
            "the action allowlist must be evaluated before any systemctl call",
        )

    def test_wrapper_actually_refuses_bad_input(self):
        for args, expected in (
            (["bogus"], 2),
            *(([action, bad], 3) for action in NAMED_ACTIONS for bad in (
                "", "2026-01-01", "2026-01-01-1", "2026-01-01-001; rm -rf /",
                "2026-01-01-001\n2026-01-01-002", "../../etc", "notadate")),
            (["promote", "report-2026-01-01"], 2),
        ):
            with self.subTest(args=args):
                result = subprocess.run(
                    ["bash", str(WRAPPER), *args], capture_output=True, text=True
                )
                self.assertEqual(
                    expected, result.returncode,
                    f"{args} should exit {expected}, got {result.returncode}",
                )


class UnitStatusTest(unittest.TestCase):
    """What systemd says about a unit, as the panel reports it."""

    def status(self, **properties):
        from admin_service.actions import ActionRunner

        output = "".join(f"{key}={value}\n" for key, value in properties.items())
        with patch("admin_service.actions.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, output, "")
            return ActionRunner(store=None).status("some.service")

    def test_a_queued_start_is_not_a_success(self):
        # Right after `systemctl start --no-block` a unit can still read as
        # inactive with the default result "success".
        queued = self.status(ActiveState="inactive", Result="success", ExecMainStatus=0, Job=4711)
        self.assertEqual((False, False), (queued.finished, queued.succeeded))

    def test_terminal_states(self):
        done = self.status(ActiveState="inactive", Result="success", ExecMainStatus=0, Job="")
        self.assertEqual((True, True), (done.finished, done.succeeded))
        failed = self.status(ActiveState="failed", Result="exit-code", ExecMainStatus=1, Job="")
        self.assertEqual((True, False), (failed.finished, failed.succeeded))


class UnitsTest(unittest.TestCase):
    def test_every_action_has_a_unit(self):
        names = {p.name for p in UNITS_DIR.glob("*.service")}
        expected = {
            "aatf-rebuild-web.service",
            "aatf-git-sync.service",
            "aatf-hero-regen@.service",
            "aatf-publish-hero@.service",
            "aatf-admin-redeploy.service",
            "aatf-publish-rerun@.service",
        }
        self.assertEqual(expected, names)

    def test_privileged_units_take_the_lock(self):
        # admin-redeploy is exempt: it restarts the admin service and would
        # deadlock against a lock that service is waiting on.
        for name in ("aatf-rebuild-web.service", "aatf-git-sync.service",
                     "aatf-hero-regen@.service", "aatf-publish-hero@.service",
                     "aatf-publish-rerun@.service"):
            body = (UNITS_DIR / name).read_text()
            self.assertIn(
                "flock", body,
                f"{name} must serialise via flock or two actions can race on the "
                "same checkout -- a git reset under a running build",
            )

    def test_rebuild_is_scoped_to_the_service_name(self):
        # The rebuild sequence lives in deploy/rebuild_web.sh so one flock span
        # covers build -> up -> verify. Check its non-comment lines; the
        # comments deliberately discuss `up -d --build` to explain why it is
        # not used, and matching prose would fail the test for saying the
        # right thing.
        script = REPO_ROOT / "deploy" / "rebuild_web.sh"
        exec_lines = [
            line for line in script.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        body = "\n".join(exec_lines)
        self.assertNotIn(
            "up -d --build", body,
            "unscoped `up -d --build` rebuilds every service in the project and "
            "can tear down a working container before failing to replace it",
        )
        self.assertIn(
            "build ai-news-aggregator", body,
            "the build step must name the service, or a second compose service "
            "added later gets rebuilt silently",
        )
        self.assertIn(
            "up -d ai-news-aggregator", body,
            "the swap must only happen as its own step after a successful build",
        )
        # And the unit itself must delegate to that script under the lock.
        unit_lines = [
            line for line in (UNITS_DIR / "aatf-rebuild-web.service").read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        unit_body = "\n".join(unit_lines)
        self.assertIn("rebuild_web.sh", unit_body)
        self.assertIn("flock", unit_body)

    def test_rebuild_verifies_content_before_reporting_success(self):
        body = (REPO_ROOT / "deploy" / "rebuild_web.sh").read_text()
        self.assertIn(
            "/data/index.json", body,
            "a rebuild must prove the site serves content before reporting "
            "success -- a broken image plus restart:unless-stopped loops the "
            "site down while the unit reads green",
        )

    def test_hero_units_run_the_right_script_on_the_draft_folder(self):
        for name, command in (
            ("aatf-hero-regen@.service",
             "/home/ubuntu/ai-news-aggregator/venv/bin/python3 "
             "scripts/hero_draft.py /var/lib/aatf-admin/heroes/%i"),
            ("aatf-publish-hero@.service",
             "/home/ubuntu/ai-news-aggregator/scripts/publish_hero.sh %i"),
        ):
            with self.subTest(name):
                body = (UNITS_DIR / name).read_text().replace("\\\n", " ")
                [start] = [l for l in body.splitlines() if l.startswith("ExecStart=")]
                self.assertEqual(
                    "ExecStart=/usr/bin/flock /var/lib/aatf-admin/privileged.lock " + command,
                    " ".join(start.split()))
                self.assertIn("User=ubuntu", body)
                # The panel's user reads and later deletes what these write.
                self.assertIn("UMask=0002", body)


if __name__ == "__main__":
    unittest.main()
