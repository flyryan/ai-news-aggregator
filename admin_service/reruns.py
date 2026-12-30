"""Re-runs: the queue, the review of a finished one, and publishing it.

An entry goes through these states:

    waiting     its turn has not come
    starting    GitHub was asked for the run and has not named it yet
    running     the run waits or works on GitHub
    fetching    the run ended well; its report is being downloaded
    ready       the report can be reviewed
    publishing  the host job publishes it, or the site has yet to show it
    live, discarded, expired, removed
    failed      there is no report
    invalid     there is one, but it failed the check that every report needs
    replaced    another report took its place before the site showed it

One run at a time. A run started here publishes nothing: it uploads its report,
which stays in a folder below the state directory, named YYYY-MM-DD-NNN:

    report.zip      as the run uploaded it
    report/         unpacked and checked    (scripts/rerun_report.py)
    edited.webp     the new hero, if it was edited in the review
    hero.json       its prompt and cost
    publish.json    what was reviewed, written here before publishing starts
    published.json  what came out of that   (scripts/publish_rerun.sh)

Everything that has to outlast a restart is in the store. An entry is marked as
starting before GitHub is asked, so one entry never starts two runs.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import sys
import threading
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .balances import RUN_HOUR, Balances
from .checkout import find, load
from .github import GitHubClient, GitHubError
from .heroes import HERO_FIELDS
from .host_jobs import HostJobs, Refused, read_json, sha256, write, write_json
from .reports import EASTERN, SOURCE_NAMES, Reports, plain_failures
from .runs import WORKFLOW, Runs, asked_for, moment

__all__ = ["Reruns"]

logger = logging.getLogger("admin_service.reruns")

ASK, PUBLISH = "rerun", "publish-rerun"
ON_GITHUB = ("starting", "running", "fetching")  # holds up the next entry
UNFINISHED = ("waiting", *ON_GITHUB)
WITH_REPORT = ("ready", "publishing")
ENDED_BADLY = ("failed", "invalid", "expired", "replaced")
# Limits that exist elsewhere: `timeout-minutes` of the daily workflow, and the
# hour after the watchdog's last sweep (pipeline-watchdog.yml).
RUN_LIMIT = timedelta(minutes=120)
SWEEPS_END = 10
ARTIFACT = "report-for-review"
PIPELINE_STEP = "Run pipeline"
SCRIPT = "scripts/rerun_report.py"

_GATE = "PIPELINE COMPLETED WITH MISSING CRITICAL CONTENT"


def short(date: str) -> str:
    day = Date.fromisoformat(date)
    return f"{day:%b} {day.day}"


def _now() -> datetime:
    return datetime.now(EASTERN)


class Reruns(HostJobs):
    folder = "reruns"

    def __init__(self, settings, store, runner, github: GitHubClient, runs: Runs,
                 reports: Reports, balances: Balances) -> None:
        super().__init__(settings, store, runner)
        self._github, self._runs = github, runs
        self._reports, self._balances = reports, balances
        self._working = threading.Lock()  # one round of the queue at a time

    @property
    def _files(self) -> Any:
        """scripts/rerun_report.py: what a report is made of, and its fingerprint."""
        return load(self._settings.repo_dir, SCRIPT)

    def _live_id(self, date: str) -> str:
        return self._files.fingerprint_of(self._day(date))

    def _get(self, job: int, *states: str) -> dict[str, Any]:
        entry = self._store.rerun(job)
        if entry is None:
            raise Refused(404, "There is no such re-run.")
        if states and entry["state"] not in states:
            raise Refused(409, "This re-run is no longer waiting for your review.")
        return entry

    def _set(self, entry: dict[str, Any], state: str | None = None, **data: Any) -> bool:
        """Change an entry, unless it was changed elsewhere since it was read."""
        done = self._store.update_rerun(entry["job"], entry["state"], state, **data)
        if done:
            entry.update(data, state=state or entry["state"])
        return done

    def _end(self, entry: dict[str, Any], state: str, outcome: str, reason: str = "",
             **data: Any) -> bool:
        if not self._set(entry, state, reason=reason or None, **data):
            return False
        self._store.finish_job(entry["job"], outcome, reason)
        return True

    # --- asking -------------------------------------------------------------------

    def add(self, date: str, principal: str) -> None:
        if date > _now().date().isoformat():
            raise Refused(400, "That day has no news yet.")
        with self._lock:
            same = next((e for e in self._store.reruns((*UNFINISHED, *WITH_REPORT))
                         if e["date"] == date), None)
            if same:
                raise Refused(409, {
                    "waiting": f"{short(date)} is already in the queue.",
                    "ready": f"A re-run of {short(date)} is waiting for your review.",
                    "publishing": f"A re-run of {short(date)} is being published.",
                }.get(same["state"], f"{short(date)} is already being re-run."))
            taken = [int(e["name"][-3:]) for e in self._store.reruns() if e["date"] == date]
            number = max(taken, default=0) + 1
            if number > 999:
                raise Refused(409, "This date has had 999 re-runs, which is as far as the "
                                   "numbers go.")
            name = f"{date}-{number:03d}"
            job = self._store.start_job(principal, ASK, name, {"date": date})
            self._store.add_rerun(job, name, date, "waiting")

    def offer(self, date: str) -> dict[str, Any]:
        """What the dialog says before a re-run is asked for."""
        now = _now()
        ahead = [short(e["date"]) for e in self._store.reruns(UNFINISHED)]
        costs, newest, hold, error = [], False, None, None
        try:
            runs = self._runs.newest(100)
            costs = [run["cost_usd"] for run in runs if run["cost_usd"] is not None][:7]
            real = [run for run in runs if run["status"] == "completed" and run["did_real_work"]]
            newest = all(run["cost_usd"] is not None for run in real[:7])
            if not ahead:
                hold = self._hold(now, runs, [r for r in runs if r["status"] != "completed"])
        except GitHubError as exc:
            error = str(exc)
        reddit = next(r for r in self._balances.rows(now) if r["vendor"] == "scrapecreators")
        return {
            "date": date, "ahead": ahead, "hold": hold, "error": error,
            "live": (self._day(date) / "summary.json").is_file(),
            # newest: these are the last runs, with none in between whose cost is unknown
            "costs": {"runs": len(costs), "newest": newest, "low": min(costs), "high": max(costs)}
            if costs else None,
            "reddit": {"daily": reddit["daily_text"], "left": reddit["text"]},
        }

    def remove(self, job: int, principal: str) -> None:
        """Take a waiting entry out, or a failed one off the screen."""
        with self._lock:
            entry = self._get(job)
            # A report that cannot be fetched must not hold up the queue for good.
            # An entry is only taken out while no answer from GitHub is awaited.
            if entry["state"] in ("waiting", "fetching") or (
                    entry["state"] == "starting" and entry.get("reason")):
                record = self._store.start_job(
                    principal, "rerun-remove", entry["name"], {"rerun": job})
                removed = self._end(entry, "removed", "removed")
                self._store.finish_job(record, "succeeded" if removed else "failed")
                if removed:
                    return
                raise Refused(409, "It has just started.")
            if entry["state"] in ENDED_BADLY:
                self._set(entry, dismissed=True)
                return
            raise Refused(409, "It has started. Open the run in GitHub to cancel it."
                          if entry["state"] in ON_GITHUB else "Discard the new report instead.")

    # --- the queue ------------------------------------------------------------------

    def advance(self, now: datetime | None = None) -> None:
        """One round: follow the run that is going, or start the next one."""
        if not self._working.acquire(blocking=False):
            return
        try:
            now = (now or _now()).astimezone(EASTERN)
            for entry in self._store.reruns(ON_GITHUB):
                try:
                    self._follow(entry)
                except GitHubError as exc:
                    logger.info("%s: %s", entry["name"], exc)
                    if exc.gone and entry["state"] == "running":
                        self._end(entry, "failed", "failed", "The run is no longer on GitHub.")
                        continue
                    self._set(entry, reason=f"GitHub could not be read just now. {exc}")
                if entry["state"] in ON_GITHUB:
                    return
            waiting = self._store.reruns(["waiting"])
            if waiting:
                self._start_next(waiting[0], now)
        finally:
            self._working.release()

    def _hold(self, now: datetime, runs: list[dict[str, Any]],
              active: list[dict[str, Any]]) -> str | None:
        """Why no run may start now, or None. `runs` are described."""
        if active:
            date, by = asked_for(active[0])
            if by == "schedule":
                return "Waits for the daily run."
            if by == "watchdog":
                return "Waits for the run that the watchdog started."
            return f"Waits for a run{f' of {short(date)}' if date else ''} that was started on GitHub."
        three = now.replace(hour=RUN_HOUR, minute=0, second=0, microsecond=0)
        if RUN_HOUR <= now.hour < SWEEPS_END and not self._daily_run_ended(now, three, runs):
            return "Waits for today's 3:00 AM run."
        typical = self._runs.typical(runs)
        length = RUN_LIMIT if typical is None else timedelta(seconds=typical)
        if now < three <= now + length or three + timedelta(days=1) <= now + length:
            return "Waits for the 3:00 AM run, because it would not end before that."
        return None

    def _daily_run_ended(self, now: datetime, three: datetime, runs: list[dict[str, Any]]) -> bool:
        today = now.date().isoformat()
        if (self._day(today) / "summary.json").is_file():
            return True
        return any(
            run["status"] == "completed" and run["report_date"] == today
            and run["asked_by"] in ("schedule", "watchdog")
            and (moment(run["created_at"]) or three) >= three
            and (run["did_real_work"] or run["conclusion"] != "success")
            for run in runs)

    def _start_next(self, entry: dict[str, Any], now: datetime) -> None:
        try:
            hold = self._hold(now, self._runs.newest(30), self._github.active_runs())
        except GitHubError as exc:
            hold = f"Nothing is started while GitHub cannot be read. {exc}"
        if hold:
            self._set(entry, reason=hold)
            return
        # The mark comes first: after a crash or a lost answer, the run is
        # looked for by its name and never asked for again.
        if not self._set(entry, "starting", reason=None, compared_with=self._live_id(entry["date"]),
                         dispatched_at=now.isoformat(timespec="seconds")):
            return  # removed in this moment
        try:
            run = self._github.dispatch(WORKFLOW, {
                "target_date": entry["date"], "commit_outputs": "false", "supersede": "false",
                "requested_by": f"panel {entry['job']}"})
        except GitHubError as exc:
            if exc.uncertain:
                self._set(entry, reason="GitHub has not confirmed the run yet.")
            else:
                self._end(entry, "failed", "failed", f"GitHub did not start the run. {exc}")
            return
        if run:
            self._set(entry, "running", run_id=run["id"], html_url=run["html_url"])

    def _follow(self, entry: dict[str, Any]) -> None:
        if entry["state"] == "starting":
            run = next((run for run in self._github.list_runs(limit=30, event="workflow_dispatch")
                        if asked_for(run)[1] == f"panel {entry['job']}"), None)
            if run is None:
                self._set(entry, reason="GitHub has not confirmed the run yet.")
                return
            self._set(entry, "running", run_id=run["id"], html_url=run["html_url"], reason=None)
        if entry["state"] == "running":
            run = self._github.run(entry["run_id"])
            self._set(entry, began=run["created_at"], html_url=run["html_url"], reason=None)
            if run["status"] != "completed":
                self._set(entry, on_github=run["status"], phase=self._phase(run["id"]))
                return
            self._set(entry, ended=run["updated_at"], phase="finishing")
            if run["conclusion"] == "cancelled":
                self._end(entry, "failed", "cancelled", "The run was cancelled on GitHub.")
            elif run["conclusion"] != "success":
                self._run_failed(entry)
            else:
                self._set(entry, "fetching")
        if entry["state"] == "fetching":
            self._fetch(entry)

    def _phase(self, run_id: int) -> str:
        """GitHub sees the pipeline as one step, so it can tell no more than this."""
        steps = {step["name"]: step["status"] for job in self._github.run_jobs(run_id)
                 for step in job["steps"]}
        return {"in_progress": "working", "completed": "finishing"}.get(
            steps.get(PIPELINE_STEP, ""), "preparing")

    def _run_failed(self, entry: dict[str, Any]) -> None:
        """Say why. The pipeline ends its log with the reason."""
        job, step = next(((job, step) for job in self._github.run_jobs(entry["run_id"])
                          for step in job["steps"] if step["conclusion"] in ("failure", "timed_out")),
                         (None, None))
        if step is None:
            self._end(entry, "failed", "failed", "The run failed on GitHub.")
            return
        failures: list[str] = []
        stopped, in_gate = None, False
        try:
            for line in self._github.log_lines(job["id"]):
                if _GATE in line:
                    in_gate = True
                elif in_gate and (held := re.search(r" - ERROR -   - (.+)", line)):
                    failures.append(held[1])
                elif held := re.match(r"  FAIL: (.+)", line):
                    failures.append(held[1])
                elif held := re.search(r" - ERROR - Pipeline failed: (.+)", line):
                    stopped = held[1]
        except GitHubError as exc:
            logger.info("the log of run %s could not be read: %s", entry["run_id"], exc)
        link = f"{job['html_url']}#step:{step['number']}:1" if job["html_url"] else entry["html_url"]
        if failures:
            self._end(entry, "invalid", "failed", " ".join(plain_failures(failures)), html_url=link)
            return
        reason = f"The run failed at “{step['name']}”."
        if stopped:
            reason += f" {stopped[:300]}"
        self._end(entry, "failed", "failed", reason, html_url=link)

    def _fetch(self, entry: dict[str, Any]) -> None:
        artifact = next((a for a in self._github.artifacts(entry["run_id"])
                         if a["name"] == ARTIFACT and a["run_id"] == entry["run_id"]), None)
        if artifact is None or artifact["expired"]:
            self._end(entry, "failed", "failed", "GitHub no longer has the new report."
                      if artifact else "The run ended without uploading a report.")
            return
        if shutil.disk_usage(self.root).free < artifact["size"]:
            self._set(entry, reason="The host has not enough free space for the new report.")
            return
        folder = self.root / entry["name"]
        shutil.rmtree(folder, ignore_errors=True)
        (folder / "report").mkdir(parents=True)
        for made in (folder, folder / "report"):
            made.chmod(0o2770)  # the publishing job's user reads and writes here
        self._github.download_artifact(artifact, folder / "report.zip")
        (folder / "report.zip").chmod(0o660)

        # In a process of its own: the files are untrusted, and large enough that
        # this service should not keep the memory that reading them takes.
        done = subprocess.run(
            [sys.executable, "-I", str(find(self._settings.repo_dir, SCRIPT)), "open",
             str(folder / "report.zip"), entry["date"], str(folder / "report"), entry["began"]],
            capture_output=True, text=True)
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            logger.error("%s could not be opened: %s", entry["name"], done.stderr[-2000:])
            answer = {"reason": "The new report could not be opened."}
        cost = self._reports.cost_of(folder / "report")
        if cost is not None:
            self._store.learn_run(entry["run_id"], entry["date"], cost)
        if "reason" in answer:
            self._end(entry, "failed", "failed", answer["reason"], cost_usd=cost)
        elif answer["failures"]:
            self._end(entry, "invalid", "failed", " ".join(plain_failures(answer["failures"])),
                      cost_usd=cost)
        else:
            self._end(entry, "ready", "succeeded", cost_usd=cost, ready_at=_now().isoformat(
                timespec="seconds"))
            return
        shutil.rmtree(folder, ignore_errors=True)

    # --- what the screens show ----------------------------------------------------------

    def queue(self) -> list[dict[str, Any]]:
        """Everything that is not over, in the order in which it was asked for."""
        self.settle()
        shown, before = [], None
        for entry in self._store.reruns():
            state = entry["state"]
            if state not in (*UNFINISHED, *WITH_REPORT, *ENDED_BADLY) or entry.get("dismissed"):
                continue
            row = self._row(entry)
            if state == "waiting" and before:
                row["reason"] = f"Waits for {short(before)}."
            if state in UNFINISHED:
                before = entry["date"]
            shown.append(row)
        return shown

    def _row(self, entry: dict[str, Any]) -> dict[str, Any]:
        state, reason = entry["state"], entry.get("reason")
        if state == "publishing":
            state, reason = self._publishing(entry)
        began, ended = moment(entry.get("began")), moment(entry.get("ended"))
        return {
            "id": entry["job"], "name": entry["name"], "date": entry["date"], "state": state, "reason": reason or None,
            "asked_at": entry["asked_at"], "by": entry["principal"],
            "run_id": entry.get("run_id"), "html_url": entry.get("html_url"),
            "on_github": entry.get("on_github"), "phase": entry.get("phase"),
            "began": entry.get("began"), "ended": entry.get("ended"),
            "seconds": int((ended - began).total_seconds()) if began and ended else None,
            "cost_usd": entry.get("cost_usd"),
        }

    def _publishing(self, entry: dict[str, Any]) -> tuple[str, str]:
        job = self._store.last_job(PUBLISH, entry["name"])
        return self._publish_state(job) if job else ("unknown", "")

    def of_date(self, date: str) -> dict[str, Any]:
        """The runs behind one day, and its newest re-run."""
        self.settle()
        entries = {e.get("run_id"): e for e in self._store.reruns() if e["date"] == date}
        newest = next((e for e in reversed(self._store.reruns()) if e["date"] == date
                       and e["state"] != "removed" and not e.get("dismissed")), None)
        error, rows, usual = None, [], []
        try:
            usual = self._runs.usual(self._github.list_runs(limit=30))
            rows = [self._run_row(run, entries.get(run["id"])) for run in self._runs.for_date(date)]
        except GitHubError as exc:
            error = str(exc)
        return {
            "rerun": self._row(newest) if newest else None, "runs": rows, "error": error,
            "usual_seconds": [min(usual), max(usual)] if usual else None,
        }

    def _run_row(self, run: dict[str, Any], entry: dict[str, Any] | None) -> dict[str, Any]:
        missing = None
        if run["status"] != "completed":
            result = "running" if run["status"] == "in_progress" else "queued"
        elif run["conclusion"] == "cancelled":
            result = "cancelled"
        elif entry:
            result = entry["state"] if entry["state"] not in ON_GITHUB else "running"
        elif run["conclusion"] != "success":
            result = "failed"
        elif run["commit"]:
            result = "published"
            missing = self._reports.missing_at(run["report_date"], run["commit"])
        else:
            result = "unpublished"
        by = "panel" if entry or str(run["asked_by"]).startswith("panel ") else run["asked_by"]
        return {"id": run["id"], "began": run["created_at"], "by": by, "result": result,
                "missing": missing, "seconds": run["duration_seconds"]
                if run["status"] == "completed" else None,
                "cost_usd": run["cost_usd"], "html_url": run["html_url"]}

    # --- the review ------------------------------------------------------------------------

    def _hero(self, entry: dict[str, Any]) -> Path | None:
        """The new report's hero: the edited one, if there is one."""
        folder = self.root / entry["name"]
        return next((path for path in (folder / "edited.webp", folder / "report" / "hero.webp")
                     if path.is_file()), None)

    def _report_id(self, entry: dict[str, Any]) -> str:
        return self._files.fingerprint_of(self.root / entry["name"] / "report", self._hero(entry))

    def review(self, job: int) -> dict[str, Any]:
        self.settle()
        entry = self._get(job)
        answer = {**self._row(entry), "publish_error": entry.get("publish_error")}
        if entry["state"] not in WITH_REPORT:
            return {**answer, "report": None}
        date, live_id = entry["date"], self._live_id(entry["date"])
        folder, hero = self.root / entry["name"] / "report", self._hero(entry)
        new, live = self._reports.judge(date, folder), self._reports.judged(date)
        rows = []
        for name, label in SOURCE_NAMES.items():
            sides = [day and {k: day["sources"][name][k] for k in ("count", "status", "reasons")}
                     for day in (live, new)]
            rows.append({"name": name, "label": label, "live": sides[0], "new": sides[1]})
        base = f"/preview/rerun-{entry['name']}"
        image = hero and sha256(hero.read_bytes())[:12]
        return {
            **answer,
            "report": {
                "id": self._report_id(entry), "live_id": live_id,
                "live_changed": live_id != entry["compared_with"] and entry["state"] == "ready",
                "sources": rows,
                "live": live and {"published_at": live["published_at"], "hero_url": live["hero_url"],
                                  "items": live["items"], "stories": self._stories(self._day(date))},
                "new": {"items": new["items"], "problems": new["problems"],
                        "stories": self._stories(folder),
                        "hero_url": hero and f"{base}/data/{date}/hero.webp?v={image}",
                        "hero_edited": bool(hero) and hero.name == "edited.webp"},
                "page_url": f"/?preview=rerun-{entry['name']}&date={date}",
            },
        }

    @staticmethod
    def _stories(folder: Path) -> list[str]:
        return [str(topic.get("name")) for topic in read_json(folder / "summary.json").get(
            "top_topics") or [] if isinstance(topic, dict)]

    def named(self, name: str) -> dict[str, Any] | None:
        return next((e for e in self._store.reruns(WITH_REPORT) if e["name"] == name), None)

    def label(self, name: str) -> str | None:
        """What the draft banner says over the new page."""
        entry = self.named(name)
        if entry is None:
            return None
        day = Date.fromisoformat(entry["date"])
        return f"New report for {day:%B} {day.day}, {day.year}, not published"

    def summary(self, name: str) -> dict[str, Any]:
        """The new report's summary, with the edited hero in it."""
        folder = self.root / name
        summary = read_json(folder / "report" / "summary.json")
        if (folder / "edited.webp").is_file():
            image = sha256((folder / "edited.webp").read_bytes())[:12]
            made = read_json(folder / "hero.json")
            summary.update({**{key: made.get(key) for key in HERO_FIELDS},
                            "hero_image_url": f"/data/{name[:10]}/hero.webp?v={image}"})
        return summary

    def file(self, name: str, path: str) -> Path | bytes | None:
        """A file for `/preview/rerun-<name>/<path>`. Files of the re-run's own
        date never come from the live report, not even when one is missing."""
        entry = self.named(name)
        if entry is None or not path.startswith("data/"):
            return None
        day = f"data/{entry['date']}/"
        if path.startswith(day):
            wanted = path.removeprefix(day)
            if wanted not in self._files.PUBLISHABLE:
                return None
            if wanted == "summary.json":
                return json.dumps(self.summary(name), ensure_ascii=False).encode()
            found = self._hero(entry) if wanted == "hero.webp" else (
                self.root / name / "report" / wanted)
            return found if found and found.is_file() else None
        if path == "data/index.json":
            index = read_json(self._settings.repo_dir / "web" / "data" / "index.json")
            dates = index.setdefault("dates", [])
            if not any(row.get("date") == entry["date"] for row in dates):
                dates.append({"date": entry["date"], "total_items": 0, "categories": {}})
                dates.sort(key=lambda row: row["date"], reverse=True)
            return json.dumps(index).encode()
        root = (self._settings.repo_dir / "web" / "data").resolve()
        live = (root.parent / path).resolve()
        return live if live.is_relative_to(root) and live.is_file() else None

    # --- the new hero ----------------------------------------------------------------------

    def hero(self, name: str) -> bytes | None:
        entry = self.named(name)
        path = entry and self._hero(entry)
        return path.read_bytes() if path else None

    def use_hero(self, name: str, image: bytes, made: dict[str, Any]) -> None:
        """Put a draft of the Hero screen into the new report."""
        with self._lock:
            entry = self.named(name)
            if entry is None or entry["state"] != "ready":
                raise Refused(409, "This re-run is no longer waiting for your review.")
            folder = self.root / name
            write_json(folder / "hero.json", {key: made.get(key) for key in HERO_FIELDS})
            write(folder / "edited.webp", image)

    def undo_hero(self, job: int, principal: str) -> None:
        """Back to the hero that the run made."""
        with self._lock:
            entry = self._get(job, "ready")
            record = self._store.start_job(principal, "hero-undo", entry["name"], {"rerun": job})
            for name in ("edited.webp", "hero.json"):
                (self.root / entry["name"] / name).unlink(missing_ok=True)
            self._store.finish_job(record, "succeeded")

    # --- the decision -----------------------------------------------------------------------

    def _check_live(self, date: str, seen: str) -> None:
        if self._live_id(date) != seen:
            raise Refused(409, "The live report changed. Compare the new report with it first.")

    def keep(self, job: int, principal: str, live_id: str) -> None:
        """The operator has seen the new live report and still wants this one."""
        with self._lock:
            entry = self._get(job, "ready")
            self._check_live(entry["date"], live_id)
            record = self._store.start_job(principal, "rerun-keep", entry["name"],
                                           {"rerun": job, "live": live_id})
            self._set(entry, compared_with=live_id)
            self._store.finish_job(record, "succeeded")

    def discard(self, job: int, principal: str) -> None:
        with self._lock:
            entry = self._get(job, "ready")
            record = self._store.start_job(principal, "rerun-discard", entry["name"], {"rerun": job})
            self._set(entry, "discarded")
            shutil.rmtree(self.root / entry["name"], ignore_errors=True)
            self._store.finish_job(record, "succeeded")

    def publish(self, job: int, principal: str, report_id: str, live_id: str) -> None:
        """Publish the report that was on the screen in place of the live one that
        was on the screen. scripts/publish_rerun.sh checks both again."""
        with self._lock:
            entry = self._get(job, "ready")
            if self._report_id(entry) != report_id:
                raise Refused(409, "The new report changed. Look at it again first.")
            self._check_live(entry["date"], live_id)
            if entry["compared_with"] != live_id:
                raise Refused(409, "The live report changed after this run started. Compare the "
                                   "new report with it first.")
            # A run that publishes adds its commit on top of what is there, and
            # both change the date list, the feeds and the search data.
            try:
                busy = [run for run in self._github.active_runs()
                        if not str(asked_for(run)[1]).startswith("panel ")]
            except GitHubError as exc:
                raise Refused(502, "GitHub could not say whether another run is about to publish. "
                                   f"Try again. {exc}") from exc
            if busy:
                raise Refused(409, "Another run is about to publish its report. Publish this one "
                                   "when it has ended.")
            folder = self.root / entry["name"]
            (folder / "published.json").unlink(missing_ok=True)
            edited = read_json(folder / "hero.json") if (folder / "edited.webp").is_file() else None
            seen = {"rerun": job, "run_id": entry["run_id"], "report": report_id, "live": live_id}
            record = self._store.start_job(principal, PUBLISH, entry["name"],
                                           {"date": entry["date"], **seen})
            write_json(folder / "publish.json", {"job": record, "hero": edited, **seen})
            self._start(record, PUBLISH, principal, entry["name"])
            self._set(entry, "publishing", publish_error=None)

    def _deployed(self, job: dict[str, Any], published: dict[str, Any]) -> tuple[str, str]:
        """Live only when the public site itself returns the new report."""
        date, inputs = job["inputs"]["date"], job["inputs"]
        there = read_json(self._day(date) / "summary.json")
        new = {key: published.get(key) for key in ("generated_at", "hero_image_url")}
        if (any(there.get(key) != value for key, value in new.items())
                and self._live_id(date) != inputs["live"]):
            reason = "A newer report replaced it before it was seen on the site."
            self._finish(job, "replaced", reason)
            return "replaced", reason
        try:
            summary = json.loads(self.fetch_public(f"/data/{date}/summary.json"))
            if any(summary.get(key) != value for key, value in new.items()):
                return "deploying", ""
        except (OSError, ValueError, AttributeError) as exc:
            logger.info("the public site could not be checked: %r", exc)
            return "deploying", "The public site could not be read just now."
        self._finish(job, "succeeded")
        return "live", ""

    def settle(self) -> None:
        """Record the result of publishing jobs that ended."""
        for entry in self._store.reruns(["publishing"]):
            state, reason = self._publishing(entry)
            if state in ("live", "replaced"):
                self._set(entry, state, reason=reason or None)
                shutil.rmtree(self.root / entry["name"], ignore_errors=True)
            elif state == "failed":
                self._set(entry, "ready", publish_error=reason)

    # --- retention ---------------------------------------------------------------------------

    def reap(self, max_age_days: int = 7, now: datetime | None = None) -> int:
        """Delete reports that nobody decided on, as HeroDrafts.reap does with drafts."""
        self.settle()
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=max_age_days)
        removed = 0
        with self._lock:
            for entry in self._store.reruns(["ready"]):
                if datetime.fromisoformat(entry["ready_at"]) < cutoff and self._set(
                        entry, "expired", reason=f"Nobody reviewed it for {max_age_days} days, "
                                                 "so the new report was deleted."):
                    removed += 1
            kept = {e["name"] for e in self._store.reruns((*WITH_REPORT, "fetching"))}
            for folder in self.root.iterdir():
                if folder.name not in kept:
                    shutil.rmtree(folder, ignore_errors=True)
        return removed
