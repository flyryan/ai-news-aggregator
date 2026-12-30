"""Publish a re-run for real, against temporary git repositories.

As tests/publish_hero_test.py, with the pipeline's own generators and a small
web server in place of api.github.com.

  python3 -m unittest tests.publish_rerun_test -v
"""

import hashlib
import http.server
import io
import json
import re
import shutil
import stat
import sys
import tempfile
import threading
import unittest
import warnings
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from generators.feed_generator import FeedGenerator
from generators.search_indexer import SearchIndexer
from scripts import rebuild_site_data as rebuild, rerun_report
from tests.publish_hero_test import PublishCase, webp

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.now(ZoneInfo("America/New_York"))
YESTERDAY, TODAY = ((NOW - timedelta(days=n)).date().isoformat() for n in (1, 0))
RERUN = f"{YESTERDAY}-001"
DAY = f"web/data/{YESTERDAY}"
RUN, JOB = 4242, 7
BEGAN = "2026-12-30T14:00:00Z"
RELEASES = """# Last verified: 2026-12-01

openai:
  # GPT-6
  GPT-6:
    ga_date: "2026-10-01"
    api_date: "2026-10-01"

google:
  Gemini 4:
    ga_date: "2026-11-01"
    api_date: "unknown"
"""
NEW_RELEASE = RELEASES.replace("google:\n", """google:
  # Gemini 5 (auto-detected 2026-12-29)
  Gemini 5:
    ga_date: "2026-12-28"
    api_date: "unknown"

""")


def report(date, word, hero=None, **fields):
    """A small valid report, as the files of its folder."""
    counts = {"news": 2, "research": 1, "social": 3, "reddit": 4}
    files = {}
    for category, count in counts.items():
        files[f"{category}.json"] = {
            "category": category, "date": date, "category_summary": f"{word} {category} " * 40,
            "category_summary_html": f"<p>{word} {category}</p>", "themes": [], "total_items": count,
            "items": [{
                "id": hashlib.sha256(f"{date}{word}{category}{n}".encode()).hexdigest()[:12],
                "title": f"{word} {category} {n}", "content": "long text " * 50,
                "url": f"https://example.com/{word}/{category}/{n}", "author": "A",
                "published": f"{date}T01:00:00", "source": "S", "source_type": category,
                "tags": [], "summary": f"Summary {word} {n}", "importance_score": 50 + n,
                "reasoning": "because", "themes": [],
            } for n in range(count)]}
    files["summary.json"] = {
        "date": date, "executive_summary": f"{word} " * 200,
        "executive_summary_html": f"<p>{word}</p>",
        "top_topics": [{"name": f"{word} topic {n}", "description": "d"} for n in range(3)],
        "total_items_collected": 12, "total_items_analyzed": 10,
        "collection_status": {"overall": "success", "sources": [
            {"name": name, "status": "success", "count": count, "error": None}
            for name, count in counts.items()]},
        "hero_image_url": f"/data/{date}/hero.webp?v=5" if hero else None,
        "hero_image_prompt": f"{word} prompt", "hero_image_usage": None,
        "generated_at": f"{date}T{len(word):02d}:00:00",
        "categories": {name: {"count": count, "category_summary": f"{word} {name} " * 40,
                              "category_summary_html": "<p>x</p>", "top_items": []}
                       for name, count in counts.items()},
        "llm_model": f"model-{word}", "llm_model_display": f"Model {word}", **fields}
    encoded = {name: PublishCase.dump(data) for name, data in files.items()}
    if hero:
        encoded["hero.webp"] = hero
    return encoded


def on_main(date, files):
    return {f"web/data/{date}/{name}": data for name, data in files.items()}


def replay(began):
    return json.dumps({"t0": began, "run": {"total_cost_usd": 1.25}}).encode()


LIVE = {**report(YESTERDAY, "live", webp("live")), "replay-index.json": replay("2026-12-29T08:00:00Z"),
        "replay-stream.json.gz": b"old stream"}
NEW = {**report(YESTERDAY, "new", webp("new")), "replay-index.json": replay("2026-12-30T14:01:00Z")}


def zipped(files, releases=NEW_RELEASE):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in on_main(YESTERDAY, files).items():
            archive.writestr(name, content)
        archive.writestr("config/model_releases.yaml", releases)
    return data.getvalue()


class PublishRerunTest(PublishCase):
    script, folder = "publish_rerun.sh", "RERUNS_ROOT"

    def setUp(self):
        index = {"version": "1.0", "dates": [
            {"date": date, "total_items": 1, "categories": {}} for date in (TODAY, YESTERDAY)],
            "current_model": {"id": "model-x", "display_name": "Model X", "since": "2026-11-01"}}
        self.files = {**on_main(TODAY, report(TODAY, "today", webp("today"))),
                      **on_main(YESTERDAY, LIVE), f"{DAY}/hero.backup.webp": b"kept",
                      "web/data/index.json": self.dump(index),
                      "config/model_releases.yaml": RELEASES.encode()}
        super().setUp()
        self.draft.rename(self.tmp / "drafts" / RERUN)
        self.draft = self.tmp / "drafts" / RERUN
        # A date list, feeds and search data as a run would have left them.
        self.env["PIPELINE_PYTHON"] = sys.executable
        self.head_sha = self.tip()

        self.github = {}
        handler = type("GitHub", (http.server.BaseHTTPRequestHandler,), {
            "do_GET": lambda h: self.answer(h), "log_message": lambda *a: None})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.env.update(GITHUB_API=f"http://127.0.0.1:{server.server_port}", GITHUB_REPO="o/r")
        self.upload(NEW)
        self.ask()

    # --- helpers ----------------------------------------------------------

    def answer(self, handler):
        body = self.github.get(handler.path.removeprefix("/repos/o/r/actions/runs/"))
        handler.send_response(200 if body is not None else 404)
        handler.end_headers()
        handler.wfile.write(json.dumps(body or {}).encode())

    def upload(self, files, archive=None, **run):
        """What the run made, and what GitHub says about it."""
        data = zipped(files) if archive is None else archive
        (self.draft / "report.zip").write_bytes(data)
        self.new = files
        self.github = {
            str(RUN): {
                "id": RUN, "path": ".github/workflows/daily-pipeline.yml", "head_branch": "main",
                "event": "workflow_dispatch", "conclusion": "success", "created_at": BEGAN,
                "display_title": f"Daily Pipeline · {YESTERDAY} · panel {JOB}",
                "head_sha": self.head_sha, **run},
            f"{RUN}/artifacts?per_page=100": {"artifacts": [{
                "name": "report-for-review",
                "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}}

    def ask(self, live=LIVE, new=None, hero=None, **fields):
        new = new or self.new
        (self.draft / "publish.json").write_text(json.dumps({
            "job": 12, "rerun": JOB, "run_id": RUN, "hero": hero,
            "report": rerun_report.fingerprint(new["summary.json"], new.get("hero.webp")),
            "live": rerun_report.fingerprint(live.get("summary.json"), live.get("hero.webp")),
            **fields}))

    def publish(self, name=RERUN):
        return super().publish(name)

    def published(self):
        before, done = self.tip(), self.publish()
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual(before, self.git(self.remote, "rev-parse", "main^"))
        self.assertEqual("", self.git(self.host, "status", "--porcelain"))
        self.assertEqual(self.tip(), self.git(self.host, "rev-parse", "HEAD"))
        return set(self.git(self.remote, "diff", "--name-only", before, "main").splitlines())

    def refused(self, reason):
        self.assert_nothing_published(self.publish(), reason, self.tip())

    def json_at(self, path, commit="main"):
        return json.loads(self.at(commit, path))

    # --- publishing -------------------------------------------------------

    def test_the_new_report_replaces_the_old_one(self):
        changed = self.published()
        for name, data in NEW.items():
            self.assertEqual(data, self.at("main", f"{DAY}/{name}"), name)
        left = self.git(self.remote, "ls-tree", "--name-only", "main", f"{DAY}/").splitlines()
        self.assertEqual({*NEW, "hero.backup.webp"}, {Path(name).name for name in left},
                         "the old stream belongs to the old run; other files stay")
        self.assertFalse([name for name in changed if TODAY in name])
        self.assertEqual({
            "job": 12, "outcome": "published", "reason": "", "commit": self.tip(),
            "generated_at": f"{YESTERDAY}T03:00:00",
            "hero_image_url": f"/data/{YESTERDAY}/hero.webp?v=5"}, self.result())
        self.git(self.host, "verify-commit", self.tip())
        self.assertEqual(f"data: Auto-update {YESTERDAY}\n\nPublished from the admin panel "
                         f"(job 12, re-run {JOB}, run {RUN}).",
                         self.git(self.remote, "log", "-1", "--format=%B", "main"))

    def test_the_date_list_feeds_and_search_keep_every_other_day(self):
        self.published()
        index = self.json_at("web/data/index.json")
        self.assertEqual([TODAY, YESTERDAY], [entry["date"] for entry in index["dates"]])
        self.assertEqual({"date": YESTERDAY, "total_items": 10, "categories": {
            name: {"count": count, "file_size": len(NEW[f"{name}.json"])}
            for name, count in (("news", 2), ("research", 1), ("social", 3), ("reddit", 4))}},
            index["dates"][1])
        self.assertEqual({"date": TODAY, "total_items": 1, "categories": {}}, index["dates"][0])
        self.assertEqual("Model X", index["current_model"]["display_name"],
                         "a report of yesterday does not say which model runs now")
        titles = {entry["title"] for entry in self.json_at("web/data/search-corpus.json")}
        self.assertEqual({"new news 0", "today news 0"}, {t for t in titles if "news 0" in t})
        feed = self.at("main", "web/data/feeds/news.xml").decode()
        self.assertIn("today news 1", feed)
        self.assertIn("new news 1", feed)
        self.assertNotIn("live news 1", feed)
        self.assertIn("powered by Model X", self.at("main", "web/data/feeds/main.xml").decode())

    def test_what_was_published_in_the_meantime_stays(self):
        self.write(self.other, {f"web/data/{TODAY}/{name}": data
                                for name, data in report(TODAY, "corrected", webp("c")).items()})
        self.push_from_other("today again")
        self.published()
        self.assertIn("corrected news 1", self.at("main", "web/data/feeds/news.xml").decode())
        corpus = self.at("main", "web/data/search-corpus.json").decode()
        self.assertIn("corrected news 1", corpus)
        self.assertNotIn("today news 1", corpus)

    def test_the_newest_report_says_which_model_runs_now(self):
        shutil.rmtree(self.other / "web/data" / TODAY)
        index = self.json_at("web/data/index.json")
        index["dates"] = index["dates"][1:]
        self.write(self.other, {"web/data/index.json": self.dump(index)})
        self.push_from_other("only yesterday")
        self.published()
        self.assertEqual({"id": "model-new", "display_name": "Model new", "since": YESTERDAY},
                         self.json_at("web/data/index.json")["current_model"])

    def test_feeds_without_a_change_are_left_alone(self):
        self.published()
        shutil.rmtree(self.draft)
        self.draft.mkdir()
        # The same report once more, with another text that no news feed shows.
        again = {**NEW, "reddit.json": NEW["reddit.json"].replace(b"new reddit 1", b"New reddit 1")}
        self.upload(again)
        self.ask(live=NEW)
        changed = self.published()
        self.assertIn("web/data/feeds/reddit-full.xml", changed)
        self.assertNotIn("web/data/feeds/news.xml", changed)

    def test_a_first_report_for_a_date(self):
        shutil.rmtree(self.other / DAY)
        self.push_from_other("gone")
        self.ask(live={})
        self.published()
        self.assertEqual(NEW["summary.json"], self.at("main", f"{DAY}/summary.json"))

    def test_releases_that_the_run_found_are_added_to_the_list_as_it_is_now(self):
        newer = RELEASES.replace("openai:\n", 'openai:\n  GPT-7:\n    ga_date: "2026-12-29"\n'
                                              '    api_date: "unknown"\n\n')
        self.write(self.other, {"config/model_releases.yaml": newer.encode()})
        self.push_from_other("GPT-7")
        self.published()
        text = self.at("main", "config/model_releases.yaml").decode()
        self.assertRegex(text, r'google:\n  # Gemini 5 .*\n  Gemini 5:\n    ga_date: "2026-12-28"')
        for name in ("GPT-6:", "GPT-7:", "Gemini 4:", "Gemini 5:"):
            self.assertEqual(1, text.count(f"\n  {name}\n"), name)

    def test_no_new_release_leaves_the_list_alone(self):
        self.upload(NEW, archive=zipped(NEW, RELEASES))
        self.assertNotIn("config/model_releases.yaml", self.published())

    def test_a_release_with_a_forged_name_is_left_out(self):
        bad = RELEASES + '\nopenai:\n  "x\\"\\nother: 1":\n    ga_date: "2026-12-28"\n'
        self.upload(NEW, archive=zipped(NEW, bad))
        self.assertNotIn("config/model_releases.yaml", self.published())

    def test_a_hero_that_was_edited_in_the_review(self):
        edited = webp("edited")
        (self.draft / "edited.webp").write_bytes(edited)
        self.ask(new={**NEW, "hero.webp": edited},
                 hero={"hero_image_prompt": "ONLY this: ü", "hero_image_usage": {"cost_usd": 0.08}})
        self.published()
        self.assertEqual(edited, self.at("main", f"{DAY}/hero.webp"))
        summary = self.json_at(f"{DAY}/summary.json")
        self.assertRegex(summary["hero_image_url"], rf"^/data/{YESTERDAY}/hero\.webp\?v=\d{{10}}$")
        self.assertEqual({**json.loads(NEW["summary.json"]),
                          "hero_image_url": summary["hero_image_url"],
                          "hero_image_prompt": "ONLY this: ü",
                          "hero_image_usage": {"cost_usd": 0.08}}, summary)
        self.assertEqual(summary["hero_image_url"], self.result()["hero_image_url"])

    def test_leftovers_of_the_earlier_report_are_not_published(self):
        """The run's checkout still has the old hero and replay where a step failed."""
        new = {**report(YESTERDAY, "new"), "hero.webp": LIVE["hero.webp"],
               "replay-index.json": LIVE["replay-index.json"],
               "replay-stream.json.gz": LIVE["replay-stream.json.gz"]}
        self.upload(new)
        self.ask(new={"summary.json": new["summary.json"]})
        self.published()
        names = self.git(self.remote, "ls-tree", "--name-only", "main", f"{DAY}/")
        self.assertNotIn("hero.webp", names)
        self.assertNotIn("replay", names)

    # --- refusing ---------------------------------------------------------

    def test_a_live_report_that_changed_is_refused(self):
        for name, data in (("summary.json", report(YESTERDAY, "other")["summary.json"]),
                           ("hero.webp", webp("edited since"))):
            with self.subTest(name):
                self.write(self.other, {f"{DAY}/{name}": data})
                self.push_from_other(f"changed {name}")
                self.refused("live report changed")

    def test_only_the_run_that_the_panel_queued_counts(self):
        self.upload(NEW)
        self.github[f"{RUN}/artifacts?per_page=100"]["artifacts"][0]["digest"] = "sha256:0"
        self.refused("not made by the run")
        for field, value in (("display_title", f"Daily Pipeline · {YESTERDAY} · panel 8"),
                             ("display_title", f"Daily Pipeline · {TODAY} · panel {JOB}"),
                             ("display_title", "Daily Pipeline"), ("event", "schedule"),
                             ("path", ".github/workflows/other.yml"), ("head_branch", "feature"),
                             ("conclusion", "failure"), ("id", 1)):
            with self.subTest(field=field, value=value):
                self.upload(NEW, **{field: value})
                self.refused("not made by the run")

    def test_github_out_of_reach_publishes_nothing(self):
        self.github = {}
        self.refused("GitHub could not confirm")

    def test_only_the_reviewed_report_is_published(self):
        self.upload({**NEW, **report(YESTERDAY, "swapped", webp("s"))})
        self.ask(new=NEW)
        self.refused("not the one you reviewed")
        self.upload(NEW)
        (self.draft / "edited.webp").write_bytes(webp("swapped"))
        self.ask(new={**NEW, "hero.webp": webp("edited")},
                 hero={"hero_image_prompt": "p", "hero_image_usage": None})
        self.refused("not the one you reviewed")

    def test_a_report_that_fails_its_check_is_refused(self):
        self.upload({**NEW, **report(YESTERDAY, "new", webp("new"), executive_summary="")})
        self.ask()
        self.refused("failed its check")

    def test_a_report_for_another_date_is_refused(self):
        self.upload({**NEW, **report(TODAY, "new", webp("new"))})
        self.ask()
        self.refused("another date")

    def test_a_file_that_cannot_be_read_is_refused(self):
        for name, data in (("news.json", b"{"), ("reddit.json", b"[]"),
                           ("social.json", b'{"items": [1]}'), ("hero.webp", b"#!/bin/sh")):
            with self.subTest(name):
                self.upload({**NEW, name: data})
                self.ask()
                self.refused("could not be read" if name.endswith("json") else "not a WebP")

    def test_a_link_in_place_of_a_file_is_refused(self):
        secret = self.tmp / "secret"
        secret.write_bytes((self.draft / "report.zip").read_bytes())
        (self.draft / "report.zip").unlink()
        (self.draft / "report.zip").symlink_to(secret)
        self.refused("incomplete")

    def test_a_refused_push_changes_nothing(self):
        self.hook(self.remote, "pre-receive", "exit 1")
        self.refused("push")
        (self.remote / "hooks" / "pre-receive").unlink()
        self.published()

    def test_bad_ids(self):
        tip = self.tip()
        for bad in ("", "../x", YESTERDAY, f"{RERUN}; id", f"{RERUN}/..", f"{RERUN}\n{RERUN}"):
            with self.subTest(bad):
                self.assertEqual(3, self.publish(bad).returncode)
        self.assertEqual(tip, self.tip())


class ExtractTest(unittest.TestCase):
    """The archive is untrusted input."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.tmp / "out"
        self.out.mkdir()

    def open(self, build):
        path = self.tmp / "a.zip"
        with zipfile.ZipFile(path, "w") as archive:
            build(archive)
        rerun_report.extract(path, YESTERDAY, self.out)
        return sorted(p.relative_to(self.tmp).as_posix() for p in self.tmp.rglob("*") if p.is_file())

    def test_only_known_names_are_unpacked(self):
        def build(archive):
            for name in (f"{DAY}/summary.json", f"{DAY}/../../../evil", "/etc/evil", "../evil",
                         f"{DAY}/hero.backup.webp", f"{DAY}/sub/news.json", f"web/data/{TODAY}/news.json",
                         "config/providers.yaml", ".github/workflows/x.yml"):
                archive.writestr(name, b"{}")
        self.assertEqual(["a.zip", "out/summary.json"], self.open(build))

    def test_links_and_folders_under_a_known_name_are_refused(self):
        for kind in (stat.S_IFLNK, stat.S_IFDIR, stat.S_IFIFO):
            def build(archive):
                entry = zipfile.ZipInfo(f"{DAY}/summary.json")
                entry.external_attr = (kind | 0o777) << 16
                archive.writestr(entry, "/etc/passwd")
            with self.subTest(kind), self.assertRaisesRegex(rerun_report.Unusable, "should not be there"):
                self.open(build)

    def test_the_same_name_twice_is_refused(self):
        def build(archive):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                archive.writestr(f"{DAY}/summary.json", b"{}")
                archive.writestr(f"{DAY}/summary.json", b"[]")
        with self.assertRaises(rerun_report.Unusable):
            self.open(build)

    def test_more_than_the_disk_holds_is_refused_before_anything_is_written(self):
        with patch.object(rerun_report.shutil, "disk_usage", return_value=Mock(free=1)), \
                self.assertRaisesRegex(rerun_report.Unusable, "free space"):
            self.open(lambda archive: archive.writestr(f"{DAY}/summary.json", b"{}" * 9))
        self.assertEqual([], list(self.out.iterdir()))

    def test_no_archive_and_no_report(self):
        with self.assertRaisesRegex(rerun_report.Unusable, "no report"):
            self.open(lambda archive: archive.writestr("x", b""))
        (self.tmp / "a.zip").write_bytes(b"PK not a zip")
        with self.assertRaisesRegex(rerun_report.Unusable, "unpacked"):
            rerun_report.extract(self.tmp / "a.zip", YESTERDAY, self.out)


class RealReportsTest(unittest.TestCase):
    """Rebuilding without a change gives what the pipeline itself published."""

    def test_the_slim_copies_lose_nothing_that_the_outputs_use(self):
        data = ROOT / "web" / "data"
        dates = sorted(p.parent.name for p in data.glob("2026-*/summary.json"))[-2:]
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        written = {}
        for slim in (False, True):
            web = tmp / str(slim)
            (web / "data").mkdir(parents=True)
            for date in dates:
                (web / "data" / date).symlink_to(data / date)
            if slim:
                rebuild._slim(web, dates)
            (web / "data" / "index.json").write_text("{}")
            feeds, search = FeedGenerator(str(web)), SearchIndexer(str(web))
            feeds._get_dates_in_window = search._get_dates_in_window = lambda: dates[::-1]
            feeds.generate_feeds()
            search.update_index()
            written[slim] = {
                p.relative_to(web): re.sub(r"\n  <updated>.*", "", p.read_text(), count=1)
                for p in (web / "data").rglob("*") if p.is_file()
                and (p.suffix == ".xml" or p.name == "search-corpus.json")}
        self.assertGreater(len(written[True]), 15)
        self.assertEqual(written[False], written[True])


if __name__ == "__main__":
    unittest.main()
