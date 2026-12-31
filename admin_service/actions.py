"""Start and observe privileged host actions.

The service holds no privilege of its own: it shells out to a single
sudo-allowlisted wrapper that starts pre-declared systemd units. Everything
here is about naming an action, watching a unit, and recording what happened.

Completion is read from systemd, never inferred from log output. A build that
was OOM-killed produces the same silence as a build that is still running, and
treating silence as success is how a broken deploy gets reported green.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .store import AdminStore

__all__ = ["ACTIONS", "ActionSpec", "ActionStatus", "ActionRunner", "ActionError", "UnitRun"]

logger = logging.getLogger("admin_service.actions")

WRAPPER = "/usr/local/sbin/aatf-admin-trigger"


class ActionError(RuntimeError):
    """An action could not be started, or was asked for with bad input."""


@dataclass(frozen=True)
class ActionSpec:
    unit: str
    needs_arg: bool = False


ACTIONS: dict[str, ActionSpec] = {
    "rebuild-web": ActionSpec("aatf-rebuild-web.service"),
    "git-sync": ActionSpec("aatf-git-sync.service"),
    "admin-redeploy": ActionSpec("aatf-admin-redeploy.service"),
    # These take the id of a draft or re-run, YYYY-MM-DD-NNN.
    "hero-regen": ActionSpec("aatf-hero-regen@{arg}.service", needs_arg=True),
    "publish-hero": ActionSpec("aatf-publish-hero@{arg}.service", needs_arg=True),
    "publish-rerun": ActionSpec("aatf-publish-rerun@{arg}.service", needs_arg=True),
}


@dataclass(frozen=True)
class ActionStatus:
    unit: str
    active_state: str      # activating | active | inactive | failed
    result: str            # success | exit-code | timeout | oom-kill | signal | ...
    exit_code: int | None
    finished: bool

    @property
    def succeeded(self) -> bool:
        return self.finished and self.result == "success" and (self.exit_code in (0, None))


# What systemd writes to the journal about a unit: systemd's sd-messages.h.
_STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
_STARTED = "39f53479d3a045ac8e11786248231fbf"  # for a oneshot unit: it ended well
_FAILED = "be02cf6855d2428ba40df7e9d022f03d"
_FAILURE_RESULT = "d9b373ed55a64feb8242e02dbe79a49c"

_JOURNAL_ENTRIES = 2000
_COLOUR = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@dataclass(frozen=True)
class UnitRun:
    """One run of a unit, as the journal recorded it.

    `outcome` is None when there is no record of an end. That is never the same
    as a success: a unit that is unloaded reads as successful in systemd even if
    it never ran.
    """

    outcome: str | None  # succeeded | failed | None
    result: str  # exit-code | timeout | oom-kill | signal | ... for a failed one
    lines: list[str]  # what it printed


def _message(entry: dict[str, Any]) -> str:
    said = entry.get("MESSAGE")
    if isinstance(said, list):  # how the journal gives text with control characters
        said = bytes(said).decode("utf-8", "replace")
    return _COLOUR.sub("", said or "").rstrip()


class ActionRunner:
    def __init__(self, store: AdminStore, *, wrapper: str = WRAPPER) -> None:
        self._store = store
        self._wrapper = wrapper

    # --- starting ---------------------------------------------------------

    def start(self, action: str, principal: str, arg: str | None = None) -> str:
        spec = ACTIONS.get(action)
        if spec is None:
            raise ActionError(f"unknown action: {action}")
        if spec.needs_arg and not arg:
            raise ActionError(f"{action} requires an argument")
        if not spec.needs_arg and arg:
            raise ActionError(f"{action} takes no argument")

        command = ["sudo", "-n", self._wrapper, action]
        if arg:
            command.append(arg)

        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, timeout=30, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self._store.record_action(principal, action, arg, "error", str(exc))
            raise ActionError(f"could not start {action}: {exc}") from exc

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()[:500]
            self._store.record_action(principal, action, arg, "refused", detail)
            raise ActionError(f"{action} refused: {detail}")

        unit = completed.stdout.strip() or spec.unit.format(arg=arg or "")
        self._store.record_action(principal, action, arg, "started", unit)
        logger.info("action %s started by %s -> %s", action, principal, unit)
        return unit

    # --- observing --------------------------------------------------------

    def status(self, unit: str) -> ActionStatus:
        """Read terminal state from systemd rather than guessing from logs."""
        try:
            completed = subprocess.run(
                [
                    "systemctl", "show", unit,
                    "--property=ActiveState",
                    "--property=Result",
                    "--property=ExecMainStatus",
                    "--property=Job",
                ],
                capture_output=True, text=True, timeout=15, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ActionStatus(unit, "unknown", "unknown", None, False)

        fields: dict[str, str] = {}
        for line in completed.stdout.splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                fields[key] = value

        active_state = fields.get("ActiveState", "unknown")
        raw_exit = fields.get("ExecMainStatus", "")
        try:
            exit_code: int | None = int(raw_exit)
        except (TypeError, ValueError):
            exit_code = None

        return ActionStatus(
            unit=unit,
            active_state=active_state,
            result=fields.get("Result", "unknown"),
            exit_code=exit_code,
            # A start that is still queued has a Job, and the unit reads as
            # inactive with the default result "success" until it begins.
            finished=active_state in ("inactive", "failed")
            and fields.get("Job", "") in ("", "0"),
        )

    def logs(self, unit: str, lines: int = 200, *, since: str = "") -> list[str]:
        """Recent journal output for a unit, or since an ISO time.

        Requires membership in systemd-journal; no sudo. Returns a single
        explanatory line rather than raising if the journal is unreadable --
        a missing log view should not break the status page.
        """
        if shutil.which("journalctl") is None:
            return ["journalctl unavailable on this host (expected in local dev)"]

        source = ["-u", unit]
        if since:
            source.append(f"--since=@{int(datetime.fromisoformat(since).timestamp())}")
        try:
            completed = subprocess.run(
                ["journalctl", *source, "-n", str(max(1, min(lines, 2000))),
                 "--no-pager", "--output=cat"],
                capture_output=True, text=True, timeout=20, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return [f"could not read journal: {type(exc).__name__}"]

        if completed.returncode != 0:
            return [f"could not read journal for {unit}: {completed.stderr.strip()[:200]}"]
        return completed.stdout.splitlines()

    def run_since(self, unit: str, since: str) -> UnitRun:
        """The first run of a unit that began at or after an ISO time."""
        nothing = UnitRun(None, "", [])
        if shutil.which("journalctl") is None:
            return nothing
        began = datetime.fromisoformat(since).timestamp()
        try:
            completed = subprocess.run(
                ["journalctl", "-u", unit, f"--since=@{int(began)}", "-n", str(_JOURNAL_ENTRIES),
                 "--no-pager", "--output=json", "--output-fields=MESSAGE,MESSAGE_ID,"
                 "INVOCATION_ID,_SYSTEMD_INVOCATION_ID,UNIT_RESULT"],
                capture_output=True, text=True, timeout=20, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return nothing
        entries = []
        for line in completed.stdout.splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            # In microseconds. --since only knows the second, in which an
            # earlier run may have begun.
            if int(entry.get("__REALTIME_TIMESTAMP") or began * 1e6) < began * 1e6:
                continue
            entries.append((entry.get("INVOCATION_ID") or entry.get("_SYSTEMD_INVOCATION_ID"), entry))

        run = next((name for name, entry in entries if entry.get("MESSAGE_ID") == _STARTING), None)
        if run is None and len(entries) >= _JOURNAL_ENTRIES:
            run = entries[-1][0]  # it printed so much that its start is no longer among them
        if run is None:
            return nothing
        outcome, result, lines = None, "", []
        for name, entry in entries:
            if name != run:
                continue
            kind = entry.get("MESSAGE_ID")
            if kind == _STARTED:
                outcome = "succeeded"
            elif kind == _FAILED:
                outcome = "failed"
            elif kind == _FAILURE_RESULT:
                outcome, result = "failed", str(entry.get("UNIT_RESULT") or "")
            elif "INVOCATION_ID" not in entry and _message(entry):
                lines.append(_message(entry))
        return UnitRun(outcome, result, lines)
