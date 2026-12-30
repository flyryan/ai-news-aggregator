"""What hero drafts and re-runs have in common: folders and host jobs.

This process has no write access to the checkout and no signing key. It leaves
a request in a folder, starts a host job with the folder's name and reads the
result there. A result counts only when it carries the number of the job that
was started, so a leftover file is never taken for a new result.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from .actions import ACTIONS, ActionError, ActionRunner, ActionStatus
from .config import AdminSettings
from .store import AdminStore

__all__ = ["HostJobs", "Refused", "elapsed", "read_json", "sha256", "write", "write_json"]


class Refused(RuntimeError):
    """The request cannot be done. The message is what the operator reads."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write(path: Path, data: bytes) -> None:
    """Write a file that the host jobs' user can read through its group."""
    temporary = path.with_name(f".{path.name}")
    temporary.write_bytes(data)
    temporary.chmod(0o660)
    os.replace(temporary, path)


def write_json(path: Path, data: dict[str, Any]) -> None:
    write(path, json.dumps(data, ensure_ascii=False).encode())


def elapsed(job: dict[str, Any]) -> int:
    started = datetime.fromisoformat(job["started_at"])
    return max(0, int((datetime.now(timezone.utc) - started).total_seconds()))


class HostJobs:
    folder = ""  # below the state directory
    UNFINISHED = ("saving", "deploying", "unknown")  # states of a publishing job

    def __init__(self, settings: AdminSettings, store: AdminStore, runner: ActionRunner) -> None:
        self._settings = settings
        self._store = store
        self._runner = runner
        self._lock = threading.Lock()  # one change at a time
        self.root = settings.state_db.parent / self.folder
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o2770)

    def _day(self, date: str) -> Path:
        return self._settings.repo_dir / "web" / "data" / date

    def _git(self, *args: str) -> bytes:
        repo = str(self._settings.repo_dir)
        # The checkout belongs to another user, which git refuses by default.
        done = subprocess.run(
            ["git", "-c", f"safe.directory={repo}", "-C", repo, *args],
            capture_output=True, timeout=30, check=True,
        )
        return done.stdout

    def _unit(self, job: dict[str, Any]) -> ActionStatus:
        return self._runner.status(ACTIONS[job["action"]].unit.format(arg=job["target"]))

    def output(self, job: dict[str, Any]) -> list[str]:
        unit = ACTIONS[job["action"]].unit.format(arg=job["target"] or "")
        return self._runner.logs(unit, since=job["started_at"])

    def _ended(self, job: dict[str, Any], unit: ActionStatus) -> str:
        """Why a job that left no result ended."""
        if unit.result == "timeout":
            return "The job took too long and was stopped."
        last = next((line for line in reversed(self.output(job)) if line.strip()), "")
        reason = "" if unit.result == "success" else f" ({unit.result})"
        return f"The job ended with no result{reason}. {last}".strip()[:500]

    def _finish(self, job: dict[str, Any], state: str, reason: str = "") -> None:
        self._store.finish_job(job["id"], state, reason)

    def _publish_state(self, job: dict[str, Any]) -> tuple[str, str]:
        if job["state"] != "running":
            return {"succeeded": "live"}.get(job["state"], job["state"]), job["reason"]
        unit = self._unit(job)
        published = read_json(self.root / job["target"] / "published.json")
        if published.get("job") == job["id"]:
            if published.get("outcome") == "published":
                return self._deployed(job, published)
            reason = str(published.get("reason") or "The job gave no reason.")
        elif unit.active_state == "unknown":
            return "unknown", "The result of the publishing job could not be read."
        elif not unit.finished:
            return "saving", ""
        else:
            reason = self._ended(job, unit)
        self._finish(job, "failed", reason)
        return "failed", reason

    def _deployed(self, job: dict[str, Any], published: dict[str, Any]) -> tuple[str, str]:
        """Whether the public site itself returns what was published."""
        raise NotImplementedError

    def fetch_public(self, path: str) -> bytes:
        response = requests.get(
            self._settings.public_site_url + path, timeout=10,
            headers={"Cache-Control": "no-cache"},
        )
        response.raise_for_status()
        return response.content

    def _start(self, job_id: int, action: str, principal: str, name: str) -> None:
        try:
            self._runner.start(action, principal, arg=name)
        except ActionError as exc:
            self._store.finish_job(job_id, "failed", str(exc))
            raise Refused(502, str(exc)) from exc
