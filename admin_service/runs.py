"""Which report each pipeline run was for, who asked for it and what it cost.

The day on which a run ran says little: a run on December 30 can make the
report of the 29th. In this order, the date comes from:

    1. the run's name, which daily-pipeline.yml writes since it has a run-name
    2. for a scheduled run, the Eastern date on which it began
    3. the "data: Auto-update <date>" commit that it pushed
    4. the names of the files in its diagnostics artifact

The cost comes from the report it published, or else from the cost report in
its diagnostics. Both are read once and kept. What is not known stays unknown:
a run never gets the cost of another run of the same day.
"""

from __future__ import annotations

import json
import logging
import re
import statistics
import subprocess
import threading
from collections import deque
from dataclasses import dataclass
from datetime import date as Date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .github import GitHubClient, GitHubError
from .reports import plain_failures
from .store import AdminStore

__all__ = ["PANEL_COMMIT", "Failure", "Runs", "asked_for", "did_real_work", "moment",
           "run_seconds", "why_failed"]

logger = logging.getLogger("admin_service.runs")

EASTERN = ZoneInfo("America/New_York")
WORKFLOW = "daily-pipeline.yml"
# The body of a commit that scripts/publish_rerun.sh makes. No run pushed it.
PANEL_COMMIT = "Published from the admin panel"

_NAME = re.compile(r"Daily Pipeline · (\S+) · (.+)")
_GATE = "PIPELINE COMPLETED WITH MISSING CRITICAL CONTENT"
_USAGE = re.compile(rb'(?<!\\)"hero_image_usage": (null|\{[^{}]*\})')


def moment(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def run_seconds(run: dict[str, Any]) -> int:
    started, ended = moment(run.get("created_at")), moment(run.get("updated_at"))
    return int((ended - started).total_seconds()) if started and ended else 0


def did_real_work(run: dict[str, Any]) -> bool:
    """The schedule has two entries a day, and one ends within seconds by design."""
    return run_seconds(run) >= 120


def _day(value: Any) -> str | None:
    try:
        return Date.fromisoformat(str(value)).isoformat()
    except ValueError:
        return None


def asked_for(run: dict[str, Any]) -> tuple[str | None, str | None]:
    """(report date, who asked) as far as the run itself says.

    Who: "schedule", "watchdog", "panel <job>" or None.
    """
    began = moment(run.get("created_at"))
    today = began.astimezone(EASTERN).date().isoformat() if began else None
    by = "schedule" if run.get("event") == "schedule" else None
    named = _NAME.fullmatch(str(run.get("display_title") or ""))
    if named is None:
        # The schedule only ever makes the report of its own day.
        return (today if by else None), by
    if not by and re.fullmatch(r"watchdog|panel \d+", named[2]):
        by = named[2]
    return (today if named[1] == "today" else _day(named[1])), by


@dataclass(frozen=True)
class Failure:
    reason: str
    href: str  # the step that failed, or the run
    invalid: bool = False  # there was a report, and it failed the check
    log: list[str] | None = None  # its end. None: not read
    log_error: str | None = None


def why_failed(github: GitHubClient, run: dict[str, Any], jobs: list[dict[str, Any]],
               lines: int = 0) -> Failure:
    """Say why a run failed. The pipeline ends its log with the reason."""
    job, step = next(((job, step) for job in jobs for step in job["steps"]
                      if step["conclusion"] in ("failure", "timed_out")), (None, None))
    if step is None:
        return Failure("The run failed on GitHub.", run["html_url"])
    failures: list[str] = []
    stopped, in_gate, error = None, False, None
    tail: deque[str] = deque(maxlen=lines)
    try:
        for line in github.log_lines(job["id"]):
            tail.append(line)
            if _GATE in line:
                in_gate = True
            elif in_gate and (held := re.search(r" - ERROR -   - (.+)", line)):
                failures.append(held[1])
            elif held := re.match(r"  FAIL: (.+)", line):
                failures.append(held[1])
            elif held := re.search(r" - ERROR - Pipeline failed: (.+)", line):
                stopped = held[1]
    except GitHubError as exc:
        logger.info("the log of run %s could not be read: %s", run["id"], exc)
        error = str(exc)
    href = f"{job['html_url']}#step:{step['number']}:1" if job["html_url"] else run["html_url"]
    reason = f"The run failed at “{step['name']}”."
    if failures:
        reason = " ".join(plain_failures(failures))
    elif stopped:
        reason += f" {stopped[:300]}"
    return Failure(reason, href, bool(failures), None if error else list(tail), error)


class Runs:
    def __init__(self, github: GitHubClient, store: AdminStore, repo_dir: Path) -> None:
        self._github, self._store, self._repo = github, store, Path(repo_dir)
        self._lock = threading.Lock()
        self._pushed: tuple[str, list[dict[str, Any]]] = ("", [])
        self._costs: dict[str, float | None] = {}  # commit -> cost
        self._unknown: dict[int, dict[str, Any]] = {}
        self._tried: set[int] = set()

    # --- what the checkout knows ----------------------------------------------

    def _git(self, *args: str) -> bytes:
        repo = str(self._repo)
        # The checkout belongs to another user, which git refuses by default.
        return subprocess.run(
            ["git", "-c", f"safe.directory={repo}", "-C", repo, *args],
            capture_output=True, timeout=30, check=True).stdout

    def _commits(self) -> list[dict[str, Any]]:
        """Every report that a run pushed."""
        try:
            head = self._git("rev-parse", "HEAD").decode().strip()
            if self._pushed[0] != head:
                log = self._git("log", "--grep=^data: Auto-update", "--format=%x01%H%x00%cI%x00%B")
                found = []
                for entry in log.decode("utf-8", "replace").split("\x01")[1:]:
                    commit, when, message = entry.split("\0", 2)
                    named = re.match(r"data: Auto-update.*?(\d{4}-\d{2}-\d{2})", message)
                    if named and PANEL_COMMIT not in message:
                        found.append({"commit": commit, "at": moment(when), "date": named[1]})
                self._pushed = (head, found)
        except (OSError, subprocess.SubprocessError):
            logger.warning("the history of the checkout could not be read")
            return []
        return self._pushed[1]

    def _commit_of(self, run: dict[str, Any], date: str | None) -> dict[str, Any] | None:
        began, ended = moment(run.get("created_at")), moment(run.get("updated_at"))
        if not began or not ended:
            return None
        return next((c for c in self._commits() if c["at"] and began <= c["at"] <= ended
                     and date in (None, c["date"])), None)

    def _published_cost(self, commit: dict[str, Any]) -> float | None:
        key = commit["commit"]
        if key not in self._costs:
            try:
                index = json.loads(self._git(
                    "cat-file", "blob", f"{key}:web/data/{commit['date']}/replay-index.json"))
                cost = index["run"]["total_cost_usd"]
                self._costs[key] = float(cost) if isinstance(cost, (int, float)) else None
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
                self._costs[key] = None
        return self._costs[key]

    # --- the runs ---------------------------------------------------------------

    def describe(self, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The runs with report_date, asked_by, commit, cost_usd and duration."""
        known = self._store.known_runs()
        with self._lock:
            for run in runs:
                date, by = asked_for(run)
                # The panel's own runs push nothing, whatever else was pushed meanwhile.
                panel = bool(by and by.startswith("panel "))
                commit = None if panel or run["status"] != "completed" else self._commit_of(run, date)
                learned = known.get(run["id"])
                cost = self._published_cost(commit) if commit else None
                if learned:
                    date = date or learned["report_date"]
                    cost = learned["cost_usd"] if cost is None else cost
                run.update(
                    report_date=date or (commit and commit["date"]) or None, asked_by=by,
                    commit=commit and commit["commit"], cost_usd=cost,
                    duration_seconds=run_seconds(run), did_real_work=did_real_work(run))
                if (run["status"] == "completed" and run["did_real_work"] and not learned
                        and cost is None and run["id"] not in self._tried):
                    self._unknown[run["id"]] = run
        return runs

    def newest(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.describe(self._github.list_runs(limit=limit))

    def for_date(self, date: str) -> list[dict[str, Any]]:
        """Every run that was for this report, newest first."""
        found = {run["id"]: run for run in self._github.list_runs(limit=100)}
        day = Date.fromisoformat(date)
        oldest = min((run["created_at"] for run in found.values()), default="9999")
        if oldest[:10] > date:
            # The scheduled run and what followed it on the same day.
            found.update((run["id"], run) for run in self._github.list_runs(
                limit=100, created=f"{day}..{day + timedelta(days=1)}"))
        runs = [run for run in self.describe(list(found.values()))
                if run["report_date"] == date
                and (run["did_real_work"] or run["conclusion"] != "success")]
        return sorted(runs, key=lambda run: run["created_at"], reverse=True)

    @staticmethod
    def usual(runs: list[dict[str, Any]]) -> list[int]:
        """How long each successful run took, in seconds."""
        return [run_seconds(run) for run in runs
                if run["conclusion"] == "success" and did_real_work(run)]

    @classmethod
    def typical(cls, runs: list[dict[str, Any]]) -> int | None:
        usual = cls.usual(runs)
        return int(statistics.median(usual)) if usual else None

    # --- learning from artifacts --------------------------------------------------

    def learn(self) -> bool:
        """Look into the diagnostics of one run that is not known yet."""
        with self._lock:
            if not self._unknown:
                return False
            run = self._unknown.pop(max(self._unknown))
            self._tried.add(run["id"])  # after an error, only the next start tries again
        try:
            date, cost = self.read_diagnostics(run["id"], run["report_date"])
        except GitHubError as exc:
            logger.info("the cost of run %s could not be read: %s", run["id"], exc)
            return True
        self._store.learn_run(run["id"], date, cost)
        return True

    def read_diagnostics(self, run_id: int, date: str | None) -> tuple[str | None, float | None]:
        artifact = next((a for a in self._github.artifacts(run_id)
                         if a["name"] == "pipeline-diagnostics" and not a["expired"]), None)
        if artifact is None:
            return date, None
        with self._github.open_artifact(artifact) as archive:
            reports = {}
            for name in archive.namelist():
                found = re.search(r"(?:^|/)cost_report_(\d{4}-\d{2}-\d{2})\.json$", name)
                if found and _day(found[1]):
                    reports[found[1]] = name
            if date is None and len(reports) == 1:
                [date] = reports
            if date not in reports:
                return date, None
            try:
                with archive.open(reports[date]) as file:
                    total = float(json.load(file)["cost"]["total"])
            except (ValueError, KeyError, TypeError):
                return date, None
            # The cost report has no row for the hero, which the run did pay for.
            result = reports[date].replace("cost_report_", "orchestrator_result_")
            if result in archive.namelist():
                with archive.open(result) as file:
                    total += _hero_cost(file)
        return date, round(total, 6)


def _hero_cost(file: Any) -> float:
    """From a result of several MB, without holding it whole."""
    tail = b""
    while chunk := file.read(1 << 16):
        tail += chunk
        found = _USAGE.search(tail)
        if found:
            usage = json.loads(found[1]) or {}
            return float(usage.get("cost_usd") or 0.0)
        tail = tail[-2000:]  # longer than the block itself
    return 0.0
