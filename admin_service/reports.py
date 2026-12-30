"""What was published on each day, and what is wrong with it.

Everything here is read from web/data in the checkout, with no network. The
pipeline's own `status` is not enough: only runs that ended well are committed,
so it says "success" on days when a source brought next to nothing. Each source
therefore gets one of these:

    ok         read, and about as much as usual
    expected   read, and low for a known reason (an arXiv holiday)
    cut_short  read, but the pipeline says that part of it is missing
    low        far below the usual count for that weekday
    failed     the pipeline says so, or nothing came from a source that is
               normally alive
    unknown    no status or no count was published, or there is nothing to
               measure a zero against

"Usual" and "far below" are agents/source_anomaly.py, which also sends the
alerts. A report that fails scripts/validate_report.py, the watchdog's own
check, is a problem whatever its sources say.

A date without a report is never a zero.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
from collections import Counter
from datetime import date as Date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .checkout import load

__all__ = ["EASTERN", "Reports", "SOURCES", "SOURCE_NAMES", "count_text", "plain_failures", "weekday"]

logger = logging.getLogger("admin_service.reports")

EASTERN = ZoneInfo("America/New_York")

# The four columns of a report, and the sources each is made of.
CATEGORIES = {
    "news": ("News", (("news", "RSS and articles"),)),
    "research": ("Research", (("research", "arXiv and blogs"),)),
    "social": ("Social", (("twitter", "Twitter"), ("bluesky", "Bluesky"), ("mastodon", "Mastodon"))),
    "reddit": ("Reddit", (("reddit", "Subreddits"),)),
}
SOURCE_NAMES = {
    "news": "News", "research": "Research", "twitter": "Twitter",
    "bluesky": "Bluesky", "mastodon": "Mastodon", "reddit": "Reddit",
}
SOURCES = tuple(SOURCE_NAMES)
PLATFORMS = ("twitter", "bluesky", "mastodon")

# Most serious first.
_ORDER = ("failed", "low", "cut_short", "unknown", "expected", "ok")
PROBLEMS = ("failed", "low", "cut_short", "unknown")

_NO_PAPERS = "arXiv returned 0 papers"


def weekday(date: str) -> str:
    return Date.fromisoformat(date).strftime("%A")


def count_text(source: str, count: int) -> str:
    noun = "post" if source in (*PLATFORMS, "reddit") else "item"
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


# --- one day's files ------------------------------------------------------


def _json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _refused_for_credit(row: dict[str, Any]) -> int:
    """How many accounts SocialData answered with 402, Payment Required."""
    accounts = row.get("socialdata_accounts")
    if not isinstance(accounts, dict):
        return 0
    return sum("HTTP 402" in str(outcome) for outcome in accounts.values())


def _parts(row: dict[str, Any]) -> list[str]:
    """The separate problems that the pipeline joined into one error."""
    error = str(row.get("error") or "").replace("; this weekday normally has papers", "")
    return [part for part in error.split("; ") if part]


def _reasons(source: str, row: dict[str, Any]) -> list[str]:
    """The pipeline's error for one source, in plain words."""
    parts = _parts(row)
    if not parts:
        return []
    error = parts[0]
    accounts = re.match(r"(\d+)/(\d+) accounts incomplete", error)
    if accounts:
        failed, total = int(accounts[1]), int(accounts[2])
        some = f"all {total}" if failed == total else f"{failed} of {total}"
        if _refused_for_credit(row):
            return [f"SocialData refused {some} Twitter accounts because its balance was empty."]
        return [f"{some[0].upper()}{some[1:]} Twitter accounts could not be read completely."]
    searches = re.fullmatch(r"(\d+)/(\d+) API requests failed", error)
    if searches:
        return [f"{searches[1]} of {searches[2]} Twitter searches failed."]

    said = []
    for part in parts:
        subreddit = re.match(r"(r/\w+): ", part)
        if subreddit and "max_pages=" in part:
            said.append(f"{subreddit[1]} had more posts than one run reads, so its oldest posts were missed.")
        elif subreddit and "listing failed" in part:
            said.append(f"{subreddit[1]} could not be read to the end.")
        elif part.startswith(_NO_PAPERS):
            said.append("arXiv returned no papers on a day that normally has them.")
        elif part.startswith("arXiv OAI-PMH harvest incomplete"):
            said.append("arXiv's listing could not be read to the end.")
        else:
            text = part if len(part) <= 200 else f"{part[:197]}..."
            said.append(text if text.endswith((".", "!", "?")) else f"{text}.")
    if source == "reddit" and all(re.match(r"r/\w+: ", part) for part in parts):
        said.append("The other subreddits were complete.")
    return said


def plain_failures(failures: list[str]) -> list[str]:
    """What scripts/validate_report.py holds against a report, in plain words."""
    said = []
    for failure in failures:
        category = re.match(r"(\w+): category_summary", failure)
        if category:
            said.append(f"The {category[1].capitalize()} summary was not written.")
        elif failure.startswith("executive_summary"):
            said.append("The executive summary was not written.")
        elif failure.startswith("top_topics"):
            said.append("The top topics were not found.")
        elif failure.startswith("required Reddit"):
            said.append("Reddit is missing, and every report needs it.")
        else:
            said.append(f"{failure[0].upper()}{failure[1:]}.")
    return list(dict.fromkeys(said))


class Reports:
    """The published days. Files are read again only when they change."""

    def __init__(self, repo_dir: Path, site_url: str = "") -> None:
        self._repo = Path(repo_dir)
        self._site = site_url  # the public site, for links to its pages
        self._data = self._repo / "web" / "data"
        self._lock = threading.Lock()
        self._files: dict[Path, tuple[tuple[int, int], Any]] = {}
        self._judged: tuple[Any, dict[str, dict[str, Any]]] = (None, {})
        self._marks: tuple[str, dict[str, dict[str, bool]]] = ("", {})
        self._past: dict[tuple[str, str], list[str]] = {}

    def _read(self, path: Path, digest: Callable[[dict[str, Any]], Any]) -> Any:
        """What `digest` keeps of a JSON file, or None if it cannot be read."""
        try:
            stat = path.stat()
        except OSError:
            self._files.pop(path, None)
            return None
        version = (stat.st_mtime_ns, stat.st_size)
        known = self._files.get(path)
        if known is None or known[0] != version:
            try:
                kept = digest(_json(path))
            except (OSError, ValueError):
                logger.warning("%s could not be read", path)
                kept = None
            known = self._files[path] = (version, kept)
        return known[1]

    # --- judging the days ---------------------------------------------------

    def _digest(self, date: str, summary: dict[str, Any]) -> dict[str, Any]:
        """The little that is needed of a 300 KB file, so all days stay in memory."""
        detector = load(self._repo, "agents/source_anomaly.py")
        check = load(self._repo, "scripts/validate_report.py").validate(summary, date)
        block = summary.get("collection_status")
        block = block if isinstance(block, dict) else {}
        rows: dict[str, dict[str, Any]] = {}
        for key in ("sources", "social_platforms"):
            for row in block.get(key) or []:
                if not isinstance(row, dict) or not row.get("name"):
                    continue
                gone = row.get("unavailable_accounts")
                rows[str(row["name"])] = {
                    "status": row.get("status"),
                    "count": _count(row.get("count")),
                    "error": bool(row.get("error")),
                    "only_no_papers": all(part.startswith(_NO_PAPERS) for part in _parts(row)),
                    "reasons": _reasons(str(row["name"]), row),
                    "no_credit": bool(_refused_for_credit(row)),
                    "expected_gap": bool(row.get("expected_gap")),
                    "notes": [str(note) for note in row.get("notes") or []],
                    "gone": {str(k): str(v) for k, v in gone.items()} if isinstance(gone, dict) else {},
                }
        published_at = None
        try:
            # The pipeline writes Eastern time without saying so.
            moment = datetime.fromisoformat(str(summary.get("generated_at")))
            published_at = (moment if moment.tzinfo else moment.replace(tzinfo=EASTERN)).isoformat(
                timespec="seconds")
        except ValueError:
            pass
        return {
            "published_at": published_at,
            "items": _count(summary.get("total_items_analyzed")),
            "hero_url": summary.get("hero_image_url"),
            "invalid": plain_failures(check["failures"]),
            "rows": rows,
            "readings": detector.readings_of(date, summary),
        }

    def _dates(self) -> list[str]:
        try:
            names = os.listdir(self._data)
        except OSError:
            return []
        return sorted(name for name in names if re.fullmatch(r"\d{4}-\d{2}-\d{2}", name)
                      and (self._data / name / "summary.json").is_file())

    def _digests(self) -> dict[str, dict[str, Any]]:
        return {
            date: self._read(self._data / date / "summary.json",
                             lambda summary, date=date: self._digest(date, summary))
            for date in self._dates()
        }

    def judge(self, date: str, folder: Path) -> dict[str, Any]:
        """Another report for this date, by the measure of the published ones.

        `folder` holds its files. Its rows go in place of the published ones.
        """
        with self._lock:
            digest = self._read(folder / "summary.json", lambda s: self._digest(date, s))
            digests = dict(sorted({**self._digests(), date: digest}.items()))
            return self._judge(digests, only=date, folders={date: folder})[date]

    def missing_at(self, date: str, commit: str) -> dict[str, list[str]] | None:
        """Which sources brought nothing ("without") or too little ("little") to
        the report of one commit. None: unknown."""
        if (date, commit) not in self._past:
            try:
                summary = json.loads(self._git(
                    "cat-file", "blob", f"{commit}:web/data/{date}/summary.json"))
                with self._lock:
                    digests = dict(sorted(
                        {**self._digests(), date: self._digest(date, summary)}.items()))
                    day = self._judge(digests, only=date)[date]
                wrong = {name: source["count"] for name, source in day["sources"].items()
                         if source["status"] in ("failed", "low")}
                self._past[date, commit] = {
                    "without": [SOURCE_NAMES[name] for name, count in wrong.items() if not count],
                    "little": [SOURCE_NAMES[name] for name, count in wrong.items() if count]}
            except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
                return None
        return self._past[date, commit]

    def _all(self) -> dict[str, dict[str, Any]]:
        """Every published day, judged, oldest first."""
        with self._lock:
            digests = self._digests()
            version = tuple((date, id(digest)) for date, digest in digests.items())
            if self._judged[0] != version:
                self._judged = (version, self._judge(digests))
            return self._judged[1]

    def _judge(
        self, digests: dict[str, Any], only: str | None = None,
        folders: dict[str, Path] | None = None,
    ) -> dict[str, dict[str, Any]]:
        detector = load(self._repo, "agents/source_anomaly.py")
        readings = [r for digest in digests.values() if digest for r in digest["readings"]]
        usual = detector.usual_counts(readings)
        low = {(a.source, a.date) for a in detector.detect(readings)}
        return {
            date: self._day(date, digest, usual, low, (folders or {}).get(date, self._data / date))
            for date, digest in digests.items() if only in (None, date)
        }

    def _expected_gap(self, folder: Path, date: str, source: str, row: dict[str, Any]) -> bool:
        """An arXiv holiday. Reports before 2026-12-28 did not say so themselves."""
        if source != "research" or not row["count"]:
            return False  # a holiday explains missing papers, not an empty category
        if row["expected_gap"]:
            return True
        schedule = load(self._repo, "generators/arxiv_schedule.py")
        if not row["only_no_papers"] or schedule.holiday_before(date) is None:
            return False
        # The calendar says that a gap was due, not that it came.
        items = self._items(folder, "research")
        return bool(items) and not any(i.get("source_type") == "arxiv" for i in items)

    def _source(
        self, folder: Path, date: str, name: str, label: str, row: dict[str, Any] | None,
        usual: float | None, low: bool,
    ) -> dict[str, Any]:
        row = row or {"status": None, "count": None, "error": False, "reasons": [],
                      "no_credit": False, "notes": []}
        count, reasons, notes = row["count"], list(row["reasons"]), list(row["notes"])
        if row["status"] in ("failed", "skipped"):
            status = "failed"
            reasons = reasons or ["It could not be read."]
        elif count is None or row["status"] not in ("success", "partial"):
            status = "unknown"
            reasons = reasons or ["The report does not say how this source went."]
        elif self._expected_gap(folder, date, name, row):
            status, reasons = "expected", []
            notes.append("arXiv published nothing because of its holiday. This is expected.")
        elif low:
            status = "low" if count else "failed"
            reasons = [*reasons, f"{weekday(date)}s usually bring about {round(usual or 0):,}."]
        elif row["status"] == "partial" or row["error"]:
            status = "cut_short"
            reasons = reasons or ["Part of it is missing."]
        elif count == 0 and usual is None:
            status = "unknown"
            reasons = ["Nothing came in, and there is too little history to say if that is usual."]
        else:
            status = "ok"
            if name == "research" and Date.fromisoformat(date).weekday() >= 5:
                notes.append("arXiv publishes nothing at weekends. This is expected.")
        return {
            "name": name, "label": label, "count": count,
            "usual": None if usual is None else round(usual),
            "status": status, "reasons": reasons, "notes": notes, "no_credit": row["no_credit"],
        }

    def _day(
        self, date: str, digest: dict[str, Any] | None,
        usual: dict[tuple[str, str], float], low: set[tuple[str, str]], folder: Path,
    ) -> dict[str, Any]:
        known = digest or {"published_at": None, "items": None, "hero_url": None, "rows": {},
                           "invalid": ["Its summary could not be read."]}
        categories, sources = [], {}
        for category, (title, parts) in CATEGORIES.items():
            made_of = [
                self._source(folder, date, name, label, known["rows"].get(name),
                             usual.get((name, date)), (name, date) in low)
                for name, label in parts
            ]
            sources.update((part["name"], part) for part in made_of)
            baseline = usual.get((category, date))
            categories.append({
                "name": category, "label": title,
                "count": (known["rows"].get(category) or {}).get("count"),
                "usual": None if baseline is None else round(baseline),
                "status": min((part["status"] for part in made_of), key=_ORDER.index),
                "parts": made_of,
            })
        statuses = {source["status"] for source in sources.values()}
        if known["invalid"] or statuses & {"failed", "low"}:
            level = "bad"
        elif statuses & {"cut_short", "unknown"}:
            level = "warn"
        else:
            level = "good"
        return {
            "date": date, "state": "live", "level": level,
            "problems": self._problems(known["invalid"], sources),
            "invalid": known["invalid"],
            "published_at": known["published_at"], "items": known["items"],
            "hero_url": known["hero_url"] if (folder / "hero.webp").is_file() else None,
            "page_url": f"{self._site}/?date={date}",
            "categories": categories, "sources": sources,
        }

    @staticmethod
    def _problems(invalid: list[str], sources: dict[str, dict[str, Any]]) -> list[str]:
        said = ["The report failed its check"] if invalid else []
        for status in PROBLEMS:
            for source in sources.values():
                if source["status"] != status:
                    continue
                name = SOURCE_NAMES[source["name"]]
                said.append({
                    "failed": f"{name} failed" if source["count"] else f"{name} is missing",
                    "low": f"{name} was far below usual",
                    "cut_short": f"{name} was cut short",
                    "unknown": f"{name} could not be checked",
                }[status])
        return said

    # --- what the screens ask for -------------------------------------------

    def latest(self, count: int = 1) -> list[dict[str, Any]]:
        """The newest published days, newest first."""
        return list(reversed(list(self._all().values())[-count:]))

    def judged(self, date: str) -> dict[str, Any] | None:
        """One published day as `judge` returns it."""
        return self._all().get(date)

    def _cost(self, date: str) -> float | None:
        return self.cost_of(self._data / date)

    def cost_of(self, folder: Path) -> float | None:
        def cost(index: dict[str, Any]) -> float | None:
            value = (index.get("run") or {}).get("total_cost_usd")
            return float(value) if isinstance(value, (int, float)) else None

        with self._lock:
            return self._read(folder / "replay-index.json", cost)

    def day(self, date: str) -> dict[str, Any] | None:
        """One published day in full."""
        day = self._all().get(date)
        if day is None:
            return None
        replay = (self._data / date / "replay-index.json").is_file()
        return {
            **{key: value for key, value in day.items() if key != "sources"},
            "published_at": self._reviewed_at(date) or day["published_at"],
            "cost_usd": self._cost(date),
            "replay_url": f"{self._site}/replay?date={date}" if replay else None,
        }

    def _reviewed_at(self, date: str) -> str | None:
        """When a re-run went out after its review, which can be long after it was made."""
        try:
            moment, _, body = self._git(
                "log", "-1", "--format=%cI%n%b", f"--grep=^data: Auto-update {date}", "--",
                f"web/data/{date}/summary.json").partition("\n")
        except (OSError, subprocess.SubprocessError):
            return None
        return moment if body.startswith("Published from the admin panel") else None

    def days(
        self, today: str, *, before: str | None = None, limit: int = 30, problems: bool = False,
    ) -> dict[str, Any]:
        """Newest first, with a row for every date, reports or not."""
        published = self._all()
        if not published:
            return {"days": [], "more": False, "marks_read": True}
        first = Date.fromisoformat(next(iter(published)))
        at = max(Date.fromisoformat(today), Date.fromisoformat(next(reversed(published))))
        if before:
            at = min(at, Date.fromisoformat(before) - timedelta(days=1))
        marks = self._history()
        rows: list[dict[str, Any]] = []
        while at >= first and len(rows) <= limit:
            date = at.isoformat()
            at -= timedelta(days=1)
            day = published.get(date)
            if day is None:
                # Today may still be on its way, which is no problem by itself.
                state, level = ("pending", "none") if date >= today else ("none", "bad")
                row = {"date": date, "state": state, "level": level, "problems": [],
                       "items": None, "hero_url": None}
            else:
                row = {key: day[key] for key in ("date", "state", "level", "problems", "items", "hero_url")}
            if not problems or row["level"] in ("bad", "warn"):
                rows.append(row)
        more = len(rows) > limit
        rows = rows[:limit]
        for row in rows:
            mark = (marks or {}).get(row["date"], {})
            row["cost_usd"] = self._cost(row["date"]) if row["state"] == "live" else None
            row["rerun"] = mark.get("rerun", False)
            row["hero_edited"] = mark.get("hero_edited", False)
        return {"days": rows, "more": more, "marks_read": marks is not None}

    def _git(self, *args: str) -> str:
        repo = str(self._repo)
        # The checkout belongs to another user, which git refuses by default.
        done = subprocess.run(
            ["git", "-c", f"safe.directory={repo}", "-C", repo, *args],
            capture_output=True, timeout=30, check=True,
        )
        return done.stdout.decode("utf-8", "replace")

    def _history(self) -> dict[str, dict[str, bool]] | None:
        """Which days were run again, and whose hero was changed since. None if unreadable."""
        try:
            head = self._git("rev-parse", "HEAD").strip()
            with self._lock:
                if self._marks[0] == head:
                    return self._marks[1]
            log = self._git("log", "--format=%x01%s", "--name-only", "--",
                            "web/data/*/hero.webp", "web/data/*/summary.json")
        except (OSError, subprocess.SubprocessError):
            logger.warning("the history of web/data could not be read")
            return None
        runs: Counter[str] = Counter()
        edited: set[str] = set()
        by_hand: set[str] = set()  # heroes changed since the newest run that made one
        for entry in log.split("\x01")[1:]:  # newest first
            subject, _, names = entry.partition("\n")
            changed = dict.fromkeys(re.findall(r"^web/data/([\d-]{10})/", names, re.M))
            heroes = set(re.findall(r"^web/data/([\d-]{10})/hero\.webp$", names, re.M))
            for date in changed:
                if subject.startswith("data: Auto-update") and date in subject:
                    if date in by_hand and date in heroes and not runs[date]:
                        edited.add(date)
                    runs[date] += 1
                elif date in heroes and not runs[date]:
                    by_hand.add(date)
        marks = {
            date: {"rerun": count > 1, "hero_edited": date in edited} for date, count in runs.items()
        }
        with self._lock:
            self._marks = (head, marks)
        return marks

    def grid(self, days: int) -> dict[str, Any]:
        """Every source on each of the last `days` dates, oldest first."""
        published = self._all()
        if not published:
            return {"dates": [], "sources": []}
        last = Date.fromisoformat(next(reversed(published)))
        first = max(last - timedelta(days=days - 1), Date.fromisoformat(next(iter(published))))
        dates = [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]
        return {
            "dates": dates,
            "sources": [
                {
                    "name": name,
                    "label": label,
                    # None: no report that day, which is not the same as nothing collected.
                    "cells": [
                        {key: published[date]["sources"][name][key]
                         for key in ("count", "usual", "status")} if date in published else None
                        for date in dates
                    ],
                }
                for name, label in SOURCE_NAMES.items()
            ],
        }

    @staticmethod
    def _items(folder: Path, category: str) -> list[dict[str, Any]]:
        try:
            items = _json(folder / f"{category}.json").get("items")
        except (OSError, ValueError):
            return []
        return [item for item in items or [] if isinstance(item, dict)]

    def source_day(self, source: str, date: str) -> dict[str, Any]:
        """One source on one day, with the feeds that contributed.

        The count says that a source is low; the feeds say which one stopped.
        """
        day = self._all().get(date)
        name = SOURCE_NAMES[source]
        if day is None:
            return {"source": source, "label": name, "date": date, "published": False}
        items = self._items(self._data / date, "social" if source in PLATFORMS else source)
        if source in PLATFORMS:
            items = [i for i in items if str(i.get("source_type")).lower() == source]
        # Every post of a platform has the platform as its source.
        field = "author" if source in PLATFORMS else "source"
        feeds = Counter(str(item.get(field) or "Unknown") for item in items)
        with self._lock:
            known = self._files.get(self._data / date / "summary.json")
        gone = ((known[1] or {}).get("rows", {}).get(source) or {}).get("gone", {}) if known else {}
        found = day["sources"][source]
        return {
            "source": source, "label": name, "date": date, "published": True,
            **{key: found[key] for key in ("count", "usual", "status", "reasons", "notes")},
            "count_text": None if found["count"] is None else count_text(source, found["count"]),
            "feeds": [{"name": feed, "count": count} for feed, count in feeds.most_common()],
            "gone": [f"{account} ({why})" for account, why in gone.items()],
        }
