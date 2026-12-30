"""The nightly sync is a timer, and it takes the place of one crontab line.

deploy/install_sync_timer.sh runs here for real, with stand-ins for crontab and
systemctl. The line it removes is the only one it may ever touch.

  python3 -m unittest tests.sync_timer_test -v
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "install_sync_timer.sh"
TIMER = "aatf-git-sync.timer"
PULL = "0 4 * * * cd /home/ubuntu/ai-news-aggregator && git pull origin main >> git-pull.log 2>&1"
OTHERS = ["# m h  dom mon dow   command", "MAILTO=\"\"", "",
          "*/5 * * * * /usr/local/bin/check %H\\n  two  spaces",
          "0 5 * * * cd /home/ubuntu/ai-news-aggregator && git pull origin main"]

CRONTAB = """#!/bin/bash
echo "crontab $*" >> "$HOST/calls"
[ "$1 $2" = "-u ubuntu" ] || exit 9
if [ "$3" = "-l" ]; then
    [ -f "$HOST/table" ] || { echo "no crontab for ubuntu" >&2; exit 1; }
    cat "$HOST/table"
elif [ "$3" = "-" ]; then
    cat > "$HOST/table.new" && mv "$HOST/table.new" "$HOST/table"
else
    exit 9
fi
"""
SYSTEMCTL = """#!/bin/bash
echo "systemctl $*" >> "$HOST/calls"
[ "$1" = "${BROKEN:-none}" ] && exit 1
exit 0
"""


class SyncTimerTest(unittest.TestCase):
    def setUp(self):
        self.host = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.host / "bin").mkdir()
        (self.host / "units").mkdir()
        for name, body in (("crontab", CRONTAB), ("systemctl", SYSTEMCTL)):
            (self.host / "bin" / name).write_text(body)
            (self.host / "bin" / name).chmod(0o755)
        self.table = self.host / "table"

    def install(self, broken="", expected=0):
        done = subprocess.run(
            ["bash", str(SCRIPT)], capture_output=True, text=True,
            env={"PATH": f"{self.host / 'bin'}:{os.environ['PATH']}", "HOST": str(self.host),
                 "BROKEN": broken, "SYNC_TIMER_UNIT_DIR": str(self.host / "units")})
        self.assertEqual(expected, done.returncode, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def calls(self):
        return (self.host / "calls").read_text().splitlines()

    def test_the_line_goes_and_every_other_line_stays_as_it_was(self):
        self.table.write_text("\n".join([*OTHERS[:3], PULL, *OTHERS[3:]]) + "\n")
        self.install()
        self.assertEqual("\n".join(OTHERS) + "\n", self.table.read_text())
        self.assertEqual((ROOT / "deploy/units" / TIMER).read_text(),
                         (self.host / "units" / TIMER).read_text())

    def test_the_timer_is_on_before_the_line_goes(self):
        self.table.write_text(PULL + "\n")
        self.install()
        calls = self.calls()
        written = calls.index("crontab -u ubuntu -")
        for needed in ("systemctl daemon-reload", f"systemctl enable --now {TIMER}",
                       f"systemctl is-enabled --quiet {TIMER}", f"systemctl is-active --quiet {TIMER}"):
            self.assertLess(calls.index(needed), written, needed)

    def test_without_a_working_timer_the_line_stays(self):
        self.table.write_text(PULL + "\n")
        for broken in ("daemon-reload", "enable", "is-enabled", "is-active"):
            with self.subTest(broken):
                self.install(broken, expected=1)
                self.assertEqual(PULL + "\n", self.table.read_text())

    def test_a_second_time_changes_nothing(self):
        self.table.write_text("\n".join([PULL, *OTHERS]) + "\n")
        self.install()
        after = self.table.read_text()
        (self.host / "calls").unlink()
        self.install()
        self.assertEqual(after, self.table.read_text())
        self.assertNotIn("crontab -u ubuntu -", self.calls())

    def test_a_host_without_a_crontab(self):
        self.install()
        self.assertFalse(self.table.exists())

    def test_a_line_that_differs_stays_and_is_named(self):
        other = PULL.replace("0 4", "0  4")
        self.table.write_text(other + "\n")
        self.assertIn(other, self.install())
        self.assertEqual(other + "\n", self.table.read_text())

    def test_the_timer_starts_the_checked_sync_when_the_pull_did(self):
        timer = (ROOT / "deploy/units" / TIMER).read_text().splitlines()
        # The host's clock is UTC, and cron went by that.
        self.assertIn("OnCalendar=*-*-* 04:00:00 UTC", timer)
        self.assertIn("Unit=aatf-git-sync.service", timer)
        self.assertIn("WantedBy=timers.target", timer)

    def test_the_setup_installs_it(self):
        self.assertIn('"$HERE/install_sync_timer.sh"',
                      (ROOT / "deploy/setup_admin_service.sh").read_text())


if __name__ == "__main__":
    unittest.main()
