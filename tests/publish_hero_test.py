"""Publish a hero for real, against temporary git repositories.

Each test has a bare "GitHub", a "host" checkout that serves the site, and a
throwaway signing key. scripts/publish_hero.sh and scripts/verified_sync.sh run
as they are.

  python3 -m unittest tests.publish_hero_test -v
"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATE = "2026-01-02"
DRAFT_ID = f"{DATE}-001"
DAY = f"web/data/{DATE}"
INSTRUCTION = "Remove the \"red\" circles; $(touch pwned) `id`"


def webp(name):
    return b"RIFF\x10\x00\x00\x00WEBPVP8 " + name.encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


LIVE, NEW = webp("live hero"), webp("new hero")
SUMMARY = {
    "date": DATE,
    "executive_summary": "Text with ünïcode, \"quotes\" and </b>",
    "top_topics": [{"name": "A topic", "score": 0.5}],
    "hero_image_url": f"/data/{DATE}/hero.webp?v=1",
    "hero_image_prompt": "the first prompt",
    "hero_image_usage": {"cost_usd": 0.07},
    "image_model": "m",
    "generated_at": "2026-01-02T03:14:00",
}


class PublishCase(unittest.TestCase):
    """A "GitHub", a "host" checkout and somebody else's clone ("other").

    Also used by tests/publish_rerun_test.py.
    """

    script = folder = ""  # what runs, and the setting that says where its folders are
    files = {}  # what is on main at the start

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.tmp), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"),
            "REPO_DIR": str(self.tmp / "host"), self.folder: str(self.tmp / "drafts"),
            "ALLOWED_SIGNERS": str(self.tmp / "allowed_signers"),
        }
        for name in ("trusted", "stranger"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name,
                            "-f", str(self.tmp / name)], check=True)
        (self.tmp / "allowed_signers").write_text(
            "host@example.com " + (self.tmp / "trusted.pub").read_text())
        for key, value in (("user.name", "Host"), ("user.email", "host@example.com"),
                           ("gpg.format", "ssh"), ("commit.gpgsign", "true"),
                           ("user.signingkey", str(self.tmp / "trusted.pub")),
                           ("init.defaultBranch", "main")):
            self.git(self.tmp, "config", "--global", key, value)

        self.remote, self.host = self.tmp / "remote.git", self.tmp / "host"
        self.git(self.tmp, "init", "-q", "--bare", str(self.remote))
        self.git(self.tmp, "clone", "-q", str(self.remote), "other")
        self.other = self.tmp / "other"
        shutil.copytree(ROOT / "scripts", self.other / "scripts",
                        ignore=shutil.ignore_patterns("*.py", "__pycache__"))
        self.write(self.other, {**self.files, ".gitignore": b"/logs/\n"})
        self.push_from_other("first report")
        self.git(self.tmp, "clone", "-q", str(self.remote), "host")
        self.draft = self.tmp / "drafts" / DRAFT_ID
        self.draft.mkdir(parents=True)

    @staticmethod
    def dump(data):
        return json.dumps(data, indent=2, ensure_ascii=False).encode()

    def git(self, cwd, *args, check=True):
        done = subprocess.run(["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True)
        if check and done.returncode:
            raise AssertionError(f"git {args}: {done.stderr}")
        return done.stdout.strip()

    def write(self, repo, files):
        for name, data in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def push_from_other(self, message, *options):
        self.git(self.other, "add", "-A")
        self.git(self.other, "commit", "-qm", message, *options)
        self.git(self.other, "push", "-q", "origin", "HEAD:main")

    def hook(self, repo, name, body):
        path = Path(self.git(repo, "rev-parse", "--absolute-git-dir")) / "hooks" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    def tip(self):
        return self.git(self.remote, "rev-parse", "main")

    def at(self, commit, path):
        return subprocess.run(["git", "cat-file", "blob", f"{commit}:{path}"], cwd=self.remote,
                              env=self.env, capture_output=True, check=True).stdout

    def publish(self, draft_id=DRAFT_ID):
        return subprocess.run(["bash", str(ROOT / "scripts" / self.script), draft_id],
                              env=self.env, cwd=self.tmp, capture_output=True, text=True)

    def result(self):
        return json.loads((self.draft / "published.json").read_text())

    def assert_nothing_published(self, done, reason, tip, host_at=None):
        self.assertNotEqual(0, done.returncode)
        self.assertEqual(("failed", 12), (self.result()["outcome"], self.result()["job"]))
        self.assertIn(reason, self.result()["reason"])
        self.assertEqual(tip, self.tip())
        # The site is served from this checkout: it must be exactly as before.
        self.assertEqual(host_at or tip, self.git(self.host, "rev-parse", "HEAD"))
        self.assertEqual("", self.git(self.host, "status", "--porcelain"))


class PublishHeroTest(PublishCase):
    script, folder = "publish_hero.sh", "HEROES_ROOT"
    files = {f"{DAY}/hero.webp": LIVE, f"{DAY}/news.json": b"[1]",
             f"{DAY}/summary.json": PublishCase.dump(SUMMARY), "web/data/index.json": b"{}"}

    def setUp(self):
        super().setUp()
        (self.draft / "hero.webp").write_bytes(NEW)
        (self.draft / "result.json").write_text(json.dumps({
            "job": 7, "outcome": "ready", "sha256": sha(NEW),
            "hero_image_prompt": f"Make ONLY this change: {INSTRUCTION}",
            "hero_image_usage": {"cost_usd": 0.08, "model": "m2"}}))
        self.ask()

    def ask(self, draft=NEW, live=LIVE):
        (self.draft / "publish.json").write_text(json.dumps({
            "job": 12, "draft_sha256": sha(draft), "live_sha256": live and sha(live)}))

    def assert_nothing_published(self, done, reason, tip, host_at=None):
        super().assert_nothing_published(done, reason, tip, host_at)
        self.assertTrue((self.draft / "hero.webp").exists(), "the draft is kept")

    # --- publishing -------------------------------------------------------

    def test_only_the_picture_and_the_three_hero_fields_change(self):
        before = self.tip()
        done = self.publish()
        self.assertEqual(0, done.returncode, done.stderr)
        tip = self.tip()
        self.assertEqual(before, self.git(self.remote, "rev-parse", f"{tip}^"))
        self.assertEqual({f"{DAY}/hero.webp", f"{DAY}/summary.json"}, set(
            self.git(self.remote, "diff-tree", "-r", "--name-only", before, tip).splitlines()))
        self.assertEqual(NEW, self.at(tip, f"{DAY}/hero.webp"))

        summary = json.loads(self.at(tip, f"{DAY}/summary.json"))
        url = summary["hero_image_url"]
        self.assertRegex(url, rf"^/data/{DATE}/hero\.webp\?v=\d{{10}}$")
        self.assertEqual({**SUMMARY, "hero_image_url": url,
                          "hero_image_prompt": f"Make ONLY this change: {INSTRUCTION}",
                          "hero_image_usage": {"cost_usd": 0.08, "model": "m2"}}, summary)
        self.assertEqual(self.dump(summary), self.at(tip, f"{DAY}/summary.json"),
                         "the file keeps its format, so the commit shows only the change")

        self.assertEqual({"job": 12, "outcome": "published", "reason": "", "commit": tip,
                          "hero_image_url": url, "sha256": sha(NEW)}, self.result())
        self.assertEqual(tip, self.git(self.host, "rev-parse", "HEAD"))
        self.assertEqual(NEW, (self.host / DAY / "hero.webp").read_bytes())
        self.assertEqual("", self.git(self.host, "status", "--porcelain"))

    def test_the_commit_is_signed_and_names_the_job_but_not_the_typed_text(self):
        self.publish()
        self.git(self.host, "verify-commit", self.tip())
        message = self.git(self.remote, "log", "-1", "--format=%B", "main")
        self.assertEqual(f"Publish hero for {DATE}\n\n"
                         "Published from the admin panel (job 12, draft 1).", message)
        self.assertFalse(list(self.tmp.rglob("pwned")))

    def test_work_published_in_the_meantime_is_kept(self):
        self.write(self.other, {f"{DAY}/news.json": b"[1, 2]", "web/data/index.json": b"{1}",
                                f"{DAY}/summary.json": self.dump({**SUMMARY, "date": "new text"})})
        self.push_from_other("a correction")
        self.assertEqual(0, self.publish().returncode)
        self.assertEqual(b"[1, 2]", self.at("main", f"{DAY}/news.json"))
        self.assertEqual(b"{1}", self.at("main", "web/data/index.json"))
        self.assertEqual("new text", json.loads(self.at("main", f"{DAY}/summary.json"))["date"])

    def test_a_first_hero(self):
        (self.other / DAY / "hero.webp").unlink()
        self.push_from_other("no hero")
        self.ask(live=None)
        self.assertEqual(0, self.publish().returncode)
        self.assertEqual(NEW, self.at("main", f"{DAY}/hero.webp"))

    def test_the_site_does_not_show_the_hero_before_the_push(self):
        self.hook(self.host, "pre-push", f"cp {self.host / DAY / 'hero.webp'} {self.tmp / 'seen'}")
        self.assertEqual(0, self.publish().returncode)
        self.assertEqual(LIVE, (self.tmp / "seen").read_bytes())

    # --- refusing ---------------------------------------------------------

    def test_a_rerun_in_between_is_refused(self):
        self.write(self.other, {f"{DAY}/hero.webp": webp("made by a re-run")})
        self.push_from_other("re-run")
        self.assert_nothing_published(self.publish(), "live hero changed", self.tip())

    def test_a_refused_push_leaves_everything_as_it_was(self):
        self.hook(self.remote, "pre-receive", "exit 1")
        self.assert_nothing_published(self.publish(), "push", self.tip())
        self.assertEqual(LIVE, (self.host / DAY / "hero.webp").read_bytes())
        (self.remote / "hooks" / "pre-receive").unlink()
        self.assertEqual(0, self.publish().returncode, "the same draft can be published later")

    def test_a_push_that_loses_a_race_is_refused(self):
        start = self.tip()
        self.write(self.other, {f"{DAY}/news.json": b"[9]"})
        self.git(self.other, "commit", "-qam", "someone else")
        self.hook(self.host, "pre-push",
                  f"cd {self.other} && env -u GIT_DIR git push -q origin HEAD:main")
        done = self.publish()
        self.assertNotEqual(start, self.tip())
        self.assert_nothing_published(done, "push", self.tip(), host_at=start)

    def test_a_push_that_worked_is_not_reported_as_failed(self):
        real = shutil.which("git")
        shim = self.tmp / "bin" / "git"
        shim.parent.mkdir()
        shim.write_text(f'#!/bin/bash\n"{real}" "$@" || exit\n[ "$1" != push ]\n')
        shim.chmod(0o755)
        self.env["PATH"] = f"{shim.parent}:{self.env['PATH']}"
        self.assertEqual(0, self.publish().returncode)
        self.assertEqual("published", self.result()["outcome"])

    def test_an_unsigned_tip_is_refused(self):
        start = self.git(self.host, "rev-parse", "HEAD")
        self.write(self.other, {"x": b"x"})
        self.push_from_other("unsigned", "--no-gpg-sign")
        self.assert_nothing_published(self.publish(), "signature", self.tip(), host_at=start)

    def test_a_signature_the_deploy_would_refuse_is_never_pushed(self):
        # An untrusted tip on main freezes the site at the deploy.
        for key in ("stranger.pub", "missing.pub"):
            with self.subTest(key):
                self.git(self.host, "config", "user.signingkey", str(self.tmp / key))
                self.assert_nothing_published(self.publish(), "sign", self.tip())

    def test_only_the_reviewed_picture_can_be_published(self):
        (self.draft / "hero.webp").write_bytes(webp("changed after the review"))
        self.assert_nothing_published(self.publish(), "not the one you reviewed", self.tip())

    def test_the_draft_must_be_a_real_picture_file(self):
        (self.draft / "hero.webp").write_bytes(b"#!/bin/sh")
        self.ask(draft=b"#!/bin/sh")
        self.assert_nothing_published(self.publish(), "not a WebP", self.tip())
        (self.draft / "hero.webp").unlink()
        (self.tmp / "elsewhere").write_bytes(NEW)
        (self.draft / "hero.webp").symlink_to(self.tmp / "elsewhere")
        self.ask()
        done = self.publish()
        self.assertNotEqual(0, done.returncode)
        self.assertEqual("failed", self.result()["outcome"])

    def test_the_live_hero_itself_is_not_published_again(self):
        (self.draft / "hero.webp").write_bytes(LIVE)
        self.ask(draft=LIVE)
        self.assert_nothing_published(self.publish(), "already", self.tip())

    def test_a_date_without_a_report(self):
        shutil.rmtree(self.other / DAY)
        self.push_from_other("gone")
        self.ask(live=None)
        self.assert_nothing_published(self.publish(), "no report", self.tip())

    def test_bad_draft_ids(self):
        tip = self.tip()
        for bad in ("", "../x", DATE, f"{DATE}-1", f"{DATE}-001; id", f"{DATE}-001/..",
                    f"{DATE}-001\n{DATE}-002"):
            with self.subTest(bad):
                self.assertEqual(3, self.publish(bad).returncode)
        self.assertEqual(tip, self.tip())


if __name__ == "__main__":
    unittest.main()
