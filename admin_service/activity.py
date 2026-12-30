"""The Activity screen: the runs on GitHub, one of them in detail, and who did what.

The runs are kept after each reading, so that the last ones are still there
while GitHub is away. The history is the panel's own and never needs GitHub.
"""

from __future__ import annotations

from typing import Any

from .github import GitHubClient, GitHubError
from .reruns import Reruns
from .runs import Runs, why_failed
from .store import AdminStore

__all__ = ["Activity"]

_COPY = "runs"
_LOG_LINES = 400  # of a failed run


def _by_design(run: dict[str, Any]) -> bool:
    """The schedule has two entries a day, and the one for the other half of the
    year ends within seconds."""
    return (run["event"] == "schedule" and run["status"] == "completed"
            and run["conclusion"] == "success" and not run["did_real_work"])


class Activity:
    def __init__(self, store: AdminStore, github: GitHubClient, runs: Runs, reruns: Reruns) -> None:
        self._store, self._github, self._runs, self._reruns = store, github, runs, reruns

    def runs(self) -> dict[str, Any]:
        self._reruns.settle()
        try:
            found = self._runs.newest(50)
        except GitHubError as exc:
            read_at, copy = self._store.last_copy(_COPY) or (None, {"runs": None, "hidden": 0})
            for row in copy["runs"] or []:
                if row["result"] in ("running", "queued"):
                    row["result"] = "unknown"  # it was then
            return {**copy, "read_at": read_at, "error": str(exc)}
        shown = [run for run in found if not _by_design(run)]
        answer = {"runs": self._reruns.run_rows(shown), "hidden": len(found) - len(shown)}
        return {**answer, "read_at": self._store.keep_copy(_COPY, answer), "error": None}

    def run(self, run_id: int) -> dict[str, Any]:
        """The steps of a run. For a failed one also why, and the end of its log."""
        run = self._github.run(run_id)
        jobs = self._github.run_jobs(run_id)
        answer = {"jobs": jobs, "reason": None, "href": run["html_url"], "log": None,
                  "log_error": None}
        if run["status"] == "completed" and run["conclusion"] not in ("success", "cancelled"):
            failure = why_failed(self._github, run, jobs, _LOG_LINES)
            answer.update(reason=failure.reason, href=failure.href, log=failure.log,
                          log_error=failure.log_error)
        return answer

    def history(self, limit: int) -> dict[str, Any]:
        entries = self._store.history(limit + 1)
        return {"entries": entries[:limit], "more": len(entries) > limit}
