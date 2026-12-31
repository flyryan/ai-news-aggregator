"""The System screen: which versions run, and the three host jobs behind it.

The site is a commit in the checkout, plus pages that were built from one. The
panel is a copy of admin_service/ (deploy/update_admin_service.sh), plus the
same pages. Each of them can be older than main without anything being broken,
so what cannot be read is None here and never "the newest".

A host job ended only if the journal has a record of it. The panel restarts
itself during an update, so the process that sees the end is often not the one
that started the job.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from .actions import ACTIONS, ActionError, ActionRunner, UnitRun
from .config import AdminSettings
from .deploy_log import read_deploys
from .github import GitHubClient, GitHubError
from .host_jobs import Refused
from .store import AdminStore

__all__ = ["System"]

logger = logging.getLogger("admin_service.system")

BUTTONS = {"rebuild": "rebuild-web", "sync": "git-sync", "update-panel": "admin-redeploy"}

# What the pages are built from. deploy/rebuild_web.sh has the same list.
PAGE_INPUTS = ("frontend", "nginx.conf", "Dockerfile.web", "docker-compose.web.yml",
               ":(exclude)frontend/tests")

# Resolved once: "current" points to the next version before this one stops.
_RUNNING = Path(__file__).resolve().parents[1]

_OUTPUT_LINES = 200
_COMMIT = re.compile(r"[0-9a-f]{40}")
_LOG_TIME = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}: ")
_UPDATE_ENDS = ("Update stopped.", "The new version failed in place", "The service did not start")
_ENDED_BY = {"timeout": "It took too long and was stopped.",
             "oom-kill": "The host ran out of memory."}


def _commit(version: str | None) -> str | None:
    """The commit in a build's version. Older builds have a time there."""
    return version if version and _COMMIT.fullmatch(version) else None


def _version(data: bytes) -> str | None:
    try:
        return str(json.loads(data)["version"])
    except (KeyError, TypeError, ValueError):
        return None


class System:
    ACTIONS = tuple(BUTTONS.values())

    def __init__(self, settings: AdminSettings, store: AdminStore, runner: ActionRunner,
                 github: GitHubClient) -> None:
        self._settings, self._store, self._runner, self._github = settings, store, runner, github
        self._repo = Path(settings.repo_dir)
        self._lock = threading.Lock()  # one start at a time
        self._unrecorded: set[int] = set()  # jobs that ended without a record, seen once

    # --- reading versions -------------------------------------------------------

    def _git(self, *args: str) -> str | None:
        try:
            # The checkout belongs to another user, which git refuses by default.
            return subprocess.run(
                ["git", "-c", f"safe.directory={self._repo}", "-C", str(self._repo), *args],
                capture_output=True, text=True, timeout=30, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None

    def _fetch(self, path: str) -> bytes | None:
        try:
            response = requests.get(self._settings.public_site_url + path, timeout=10,
                                    headers={"Cache-Control": "no-cache"})
            response.raise_for_status()
        except requests.RequestException:
            return None
        return response.content

    def _site_version(self) -> str | None:
        data = self._fetch("/_app/version.json")
        return None if data is None else _version(data)

    def _panel_pages(self) -> str | None:
        try:
            return _version((self._settings.site_dir / "_app" / "version.json").read_bytes())
        except OSError:
            return None

    def _service_files(self, root: Path, unit: str) -> dict[str, bytes]:
        names = [path.relative_to(root).as_posix() for path in (root / "admin_service").rglob("*")
                 if path.is_file() and "__pycache__" not in path.parts]
        files = {name: (root / name).read_bytes() for name in names}
        files["source_egress"] = (root / "scripts" / "source_egress.py").read_bytes()
        files["unit"] = (root / unit).read_bytes()
        return files

    def _service(self) -> dict[str, Any]:
        """Whether the running service is what an update would install now."""
        try:
            commit = _commit((_RUNNING / "commit").read_text().strip())
        except OSError:
            commit = None
        example = "deploy/aatf-admin.service.example"
        try:
            if _RUNNING == self._repo.resolve():  # started from the checkout, in development
                return {"current": True, "commit": self._git("rev-parse", "HEAD")}
            current = (self._service_files(_RUNNING, "aatf-admin.service")
                       == self._service_files(self._repo, example))
        except OSError:
            current = None
        return {"current": current, "commit": commit}

    # --- the screen ---------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        self.settle()
        commit = self._git("rev-parse", "HEAD")
        try:
            main, error = self._github.head(), None
        except GitHubError as exc:
            main, error = None, str(exc)
        version = self._site_version()
        built = _commit(version)
        waiting = built and self._git("rev-list", "--count", f"{built}..HEAD", "--", *PAGE_INPUTS)
        log = read_deploys(self._repo / "logs" / "deploy.log")
        refused = log and log["refused"]
        if refused and (refused == commit or main not in (None, refused)):
            refused = None  # a newer commit took its place
        panel = self._panel_pages()
        site = {
            "commit": commit, "main": main, "error": error, "refused": refused,
            "pages": {"built": built, "waiting": int(waiting) if waiting else None,
                      "answered": version is not None},
            "deploy": log and log["deploy"], "log_read": log is not None,
        }
        pages = {"built": _commit(panel),
                 "same": None if None in (version, panel) else version == panel}
        answer = {"site": site, "panel": {"service": self._service(), "pages": pages},
                  "jobs": {button: self._newest(action) for button, action in BUTTONS.items()}}
        return {**answer, "attention": _attention(answer), "unchecked": _unchecked(answer)}

    def _newest(self, action: str) -> dict[str, Any] | None:
        """The newest job of an action, or one that was started somewhere else."""
        job = self._store.last_job(action, "")
        if not (job and job["state"] == "running") and self._active(action):
            return _elsewhere(action)
        return job and {key: job[key] for key in (
            "id", "action", "target", "state", "reason", "started_at", "finished_at")}

    def _active(self, action: str) -> bool:
        state = self._runner.status(ACTIONS[action].unit)
        return state.active_state != "unknown" and not state.finished

    def started_elsewhere(self) -> list[dict[str, Any]]:
        """What runs now without being a job here: the nightly sync, for one."""
        ours = {job["action"] for job in self._store.jobs(running=True)}
        return [_elsewhere(action) for action in self.ACTIONS
                if action not in ours and self._active(action)]

    # --- the jobs -------------------------------------------------------------------

    def start(self, button: str, principal: str) -> dict[str, Any]:
        action = BUTTONS.get(button)
        if action is None:
            raise Refused(404, "There is no such action.")
        with self._lock:
            self.settle()
            if self._store.jobs(running=True, action=action) or self._active(action):
                raise Refused(409, "This is already running.")
            inputs = {"site_version": self._site_version()} if action == "rebuild-web" else {}
            inputs["pressed_at"] = datetime.now(timezone.utc).isoformat()
            job = self._store.start_job(principal, action, None, inputs)
            try:
                self._runner.start(action, principal)
            except ActionError as exc:
                self._store.finish_job(job, "failed", str(exc))
                raise Refused(502, str(exc)) from exc
        return self._store.job(job)

    def output(self, job: dict[str, Any]) -> list[str]:
        return self._run(job).lines[-_OUTPUT_LINES:]

    def _run(self, job: dict[str, Any]) -> UnitRun:
        """The run of a job. `started_at` has no fractions of a second, so an
        earlier run in that second would pass for this one."""
        return self._runner.run_since(ACTIONS[job["action"]].unit,
                                      job["inputs"].get("pressed_at") or job["started_at"])

    def settle(self) -> None:
        """Record the end of every job that the journal says has ended."""
        for job in self._ours():
            run = self._ended(job)
            if run and run.outcome == "succeeded":
                self._store.finish_job(job["id"], "succeeded")
            elif run and run.outcome == "failed":
                self._store.finish_job(job["id"], "failed", self._why(job, run))

    def follow(self) -> None:
        """The service's own round. Only this gives a job up: its unit ended, and
        two rounds in a row found no record of how."""
        self.settle()
        silent = {job["id"] for job in self._ours() if self._ended(job)}
        for job in silent & self._unrecorded:
            self._store.finish_job(job, "unknown", "The host kept no record of how it ended.")
        self._unrecorded = silent - self._unrecorded

    def _ours(self) -> list[dict[str, Any]]:
        return [job for job in self._store.jobs(running=True) if job["action"] in self.ACTIONS]

    def _ended(self, job: dict[str, Any]) -> UnitRun | None:
        """What the journal has about a job whose unit no longer runs. None while
        it runs, and while systemd does not answer."""
        state = self._runner.status(ACTIONS[job["action"]].unit)
        if state.active_state == "unknown" or not state.finished:
            return None
        return self._run(job)

    def _why(self, job: dict[str, Any], run: UnitRun) -> str:
        lines = [_LOG_TIME.sub("", line) for line in run.lines]
        last = lines[-1] if lines else "The host gave no reason."
        why = _ENDED_BY.get(run.result, last)
        if job["action"] == "rebuild-web":
            why = f"{why.rstrip('.')}. {self._site_now(job['inputs'].get('site_version'))}"
        elif job["action"] == "git-sync":
            if any("failed signed-commit verification" in line for line in lines):
                why = "The newest commit on main has no accepted signature, so nothing changed."
            elif any("allowed-signers file" in line for line in lines):
                why = "The list of accepted signatures could not be read, so nothing changed."
        else:
            why = next((line for line in reversed(lines) if line.startswith(_UPDATE_ENDS)), why)
        return why[:500]

    def _site_now(self, before: str | None) -> str:
        """What readers get after a rebuild that failed."""
        index = self._fetch("/data/index.json")
        try:
            answers = isinstance(json.loads(index or b""), dict)
        except ValueError:
            answers = False
        if not answers:
            return "The site does not answer."
        now = self._site_version()
        if None in (before, now):
            return "The site answers. Whether these are the earlier pages is not known."
        if before == now:
            return "The earlier site is still up."
        return "The site answers, with other pages than before."


def _elsewhere(action: str) -> dict[str, Any]:
    return {"id": None, "action": action, "target": None, "state": "running", "reason": "",
            "started_at": None, "finished_at": None}


def _attention(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """What Today shows of this screen, in the form of today.attention."""
    site, panel, found = answer["site"], answer["panel"], []

    def add(title: str, text: str, level: str) -> None:
        found.append({"title": title, "text": text, "level": level, "rerun": None, "links": [
            {"label": "Open System", "href": "/admin/system", "external": False}]})

    if site["refused"]:
        add("A new commit was refused",
            f"The signature of {site['refused'][:8]} was not accepted. The site stays on the "
            "version before it.", "bad")
    waiting = site["pages"]["waiting"]
    if waiting:
        add(f"{waiting} page change{'s wait' if waiting > 1 else ' waits'} for a rebuild",
            "Readers still get the pages from before.", "warn")
    if panel["service"]["current"] is False:
        add("A panel update is ready", "This panel is older than the version on the host.", "warn")
    return found


def _unchecked(answer: dict[str, Any]) -> list[str]:
    site, panel = answer["site"], answer["panel"]
    return [what for what, unknown in (
        ("the site's version", None in (site["commit"], site["main"])),
        ("the site's pages", site["pages"]["waiting"] is None),
        ("the panel's version", panel["service"]["current"] is None),
    ) if unknown]
