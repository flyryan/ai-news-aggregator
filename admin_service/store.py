"""Durable state for the admin service.

Lives outside the git checkout on purpose. `scripts/deploy.sh` runs
`git reset --hard` and `git clean -fd` on every deploy, so anything stored
inside the working tree is deleted the next time someone pushes -- including
the audit log, which is exactly the record you want to survive an incident.

SQLite because it is stdlib, single-file, and the write volume here is a few
rows per day.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

__all__ = ["AdminStore"]

logger = logging.getLogger("admin_service.audit")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    principal   TEXT NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT,
    outcome     TEXT NOT NULL,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS audit_log_ts ON audit_log(ts DESC);

-- One row per job, written before it starts and updated with its result.
-- `inputs` is JSON: what was asked for, including typed text.
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    principal   TEXT NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT,
    inputs      TEXT NOT NULL,
    state       TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS jobs_action_target ON jobs(action, target);

CREATE TABLE IF NOT EXISTS balance_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    vendor      TEXT NOT NULL,
    balance     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS balance_vendor_ts ON balance_history(vendor, ts DESC);

-- One row per re-run that was asked for. `job` is its row in `jobs`, which ends
-- when there is a report to review or none will come. This row goes on until
-- the report is published, discarded or expired. `data` is JSON.
CREATE TABLE IF NOT EXISTS reruns (
    job         INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    date        TEXT NOT NULL,
    state       TEXT NOT NULL,
    data        TEXT NOT NULL
);

-- What was learned about a finished GitHub run. It does not change any more.
CREATE TABLE IF NOT EXISTS runs (
    run_id      INTEGER PRIMARY KEY,
    report_date TEXT,
    cost_usd    REAL
);

-- The last answer of something that may be away later. `data` is JSON.
CREATE TABLE IF NOT EXISTS last_copies (
    name        TEXT PRIMARY KEY,
    read_at     TEXT NOT NULL,
    data        TEXT NOT NULL
);

-- One row per open incident. `fingerprint` identifies the incident (not the
-- day), so a source that stays broken for three weeks alerts once rather than
-- twenty-one times.
CREATE TABLE IF NOT EXISTS alert_state (
    source      TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (source, fingerprint)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AdminStore:
    def __init__(self, db_path: Path) -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def _read(self, sql: str, values: tuple = ()) -> list[sqlite3.Row]:
        """Requests run on several threads and share one connection, which
        mixes up their statements unless each runs to its end alone."""
        with self._lock:
            return self._conn.execute(sql, values).fetchall()

    def _write(self, sql: str, values: tuple) -> sqlite3.Cursor:
        with self._lock:
            cursor = self._conn.execute(sql, values)
            self._conn.commit()
            return cursor

    # --- audit ------------------------------------------------------------

    def record_action(
        self,
        principal: str,
        action: str,
        target: str | None,
        outcome: str,
        detail: str = "",
    ) -> int:
        cursor = self._write(
            "INSERT INTO audit_log (ts, principal, action, target, outcome, detail)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (_now(), principal, action, target, outcome, detail),
        )
        return int(cursor.lastrowid)

    def recent_actions(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._read(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [dict(row) for row in rows]

    # --- jobs -------------------------------------------------------------

    def start_job(
        self, principal: str, action: str, target: str | None, inputs: dict[str, Any]
    ) -> int:
        cursor = self._write(
            "INSERT INTO jobs (started_at, principal, action, target, inputs, state)"
            " VALUES (?, ?, ?, ?, ?, 'running')",
            (_now(), principal, action, target, json.dumps(inputs)),
        )
        job_id = int(cursor.lastrowid)
        self._journal(job_id)
        return job_id

    def finish_job(self, job_id: int, state: str, reason: str = "") -> None:
        cursor = self._write(
            "UPDATE jobs SET state = ?, reason = ?, finished_at = ?"
            " WHERE id = ? AND state = 'running'",
            (state, reason, _now(), job_id),
        )
        if cursor.rowcount:  # two requests can see the same job end
            job = self._journal(job_id)
            self.record_action(job["principal"], job["action"], job["target"], state,
                               f"job {job_id}: {reason}" if reason else f"job {job_id}")

    def _journal(self, job_id: int) -> dict[str, Any]:
        """The same record in the system journal, as one line: JSON escapes
        every line break and control character that somebody typed."""
        job = self.job(job_id)
        logger.info("job %s", json.dumps(job))
        return job

    @staticmethod
    def _job(row: sqlite3.Row) -> dict[str, Any]:
        return {**dict(row), "inputs": json.loads(row["inputs"])}

    def job(self, job_id: int) -> dict[str, Any] | None:
        rows = self._read("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return self._job(rows[0]) if rows else None

    def jobs(
        self, *, running: bool = False, action: str | None = None, target: str = "",
        state: str | None = None, limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Newest first. `target` matches the start of a job's target."""
        rows = self._read(
            "SELECT * FROM jobs WHERE (? IS NULL OR state = ?) AND (? IS NULL OR action = ?)"
            " AND substr(coalesce(target, ''), 1, ?) = ? ORDER BY id DESC LIMIT ?",
            (*["running" if running else state] * 2, action, action, len(target), target, limit),
        )
        return [self._job(row) for row in rows]

    def last_job(self, action: str, target: str) -> dict[str, Any] | None:
        return next(iter(self.jobs(action=action, target=target, limit=1)), None)

    def history(self, limit: int) -> list[dict[str, Any]]:
        """Every job, newest first, and before those what is only in audit_log:
        an action that was no job yet left a line there, and no result. Its `id`
        is null. The lines that belong to a job are not repeated."""
        rows = self._read(
            "SELECT id, id AS n, started_at, finished_at, principal, action, target, inputs, state,"
            " reason FROM jobs"
            " UNION ALL SELECT NULL, id, ts, NULL, principal, action, target, '{}', outcome,"
            " CASE WHEN outcome IN ('refused', 'failed', 'error') THEN detail ELSE '' END"
            " FROM audit_log a WHERE detail NOT LIKE 'job %' AND NOT EXISTS"
            " (SELECT 1 FROM jobs WHERE jobs.action = a.action AND jobs.started_at <= a.ts)"
            " ORDER BY started_at DESC, n DESC LIMIT ?", (limit,))
        return [{k: v for k, v in self._job(row).items() if k != "n"} for row in rows]

    # --- the last copy of an answer -------------------------------------------

    def keep_copy(self, name: str, data: Any) -> str:
        now = _now()
        self._write("INSERT OR REPLACE INTO last_copies (name, read_at, data) VALUES (?, ?, ?)",
                    (name, now, json.dumps(data)))
        return now

    def last_copy(self, name: str) -> tuple[str, Any] | None:
        rows = self._read("SELECT read_at, data FROM last_copies WHERE name = ?", (name,))
        return (rows[0]["read_at"], json.loads(rows[0]["data"])) if rows else None

    # --- re-runs ------------------------------------------------------------

    def add_rerun(self, job_id: int, name: str, date: str, state: str) -> None:
        self._write("INSERT INTO reruns (job, name, date, state, data) VALUES (?, ?, ?, ?, '{}')",
                    (job_id, name, date, state))

    def reruns(self, states: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """In the order in which they were asked for."""
        rows = self._read(
            "SELECT reruns.*, jobs.principal, jobs.started_at AS asked_at"
            " FROM reruns JOIN jobs ON jobs.id = reruns.job ORDER BY job")
        wanted = None if states is None else set(states)
        return [{**json.loads(row["data"]), **{k: row[k] for k in row.keys() if k != "data"}}
                for row in rows if wanted is None or row["state"] in wanted]

    def rerun(self, job_id: int) -> dict[str, Any] | None:
        return next((entry for entry in self.reruns() if entry["job"] == job_id), None)

    def update_rerun(self, job_id: int, was: str, state: str | None = None, **data: Any) -> bool:
        """Change an entry that is still in the state `was`. False if it is not:
        somebody else was faster. A value of None is removed."""
        cursor = self._write(
            "UPDATE reruns SET state = ?, data = json_patch(data, ?) WHERE job = ? AND state = ?",
            (state or was, json.dumps(data), job_id, was))
        return bool(cursor.rowcount)

    # --- finished GitHub runs -------------------------------------------------

    def learn_run(self, run_id: int, report_date: str | None, cost_usd: float | None) -> None:
        self._write("INSERT OR REPLACE INTO runs (run_id, report_date, cost_usd) VALUES (?, ?, ?)",
                    (run_id, report_date, cost_usd))

    def known_runs(self) -> dict[int, dict[str, Any]]:
        return {row["run_id"]: dict(row) for row in self._read("SELECT * FROM runs")}

    # --- balances ---------------------------------------------------------

    def record_balance(self, vendor: str, balance: float, when: datetime | None = None) -> None:
        ts = when.astimezone(timezone.utc).isoformat(timespec="seconds") if when else _now()
        self._write(
            "INSERT INTO balance_history (ts, vendor, balance) VALUES (?, ?, ?)",
            (ts, vendor, balance),
        )

    def balance_history(self, vendor: str, limit: int = 90) -> list[dict[str, Any]]:
        rows = self._read(
            "SELECT ts, balance FROM balance_history"
            " WHERE vendor = ? ORDER BY ts DESC, id DESC LIMIT ?",
            (vendor, limit),
        )
        return [dict(row) for row in rows]

    # --- alert dedup ------------------------------------------------------

    def should_alert(self, source: str, fingerprint: str) -> bool:
        """True the first time an incident is seen; False while it persists."""
        rows = self._read(
            "SELECT 1 FROM alert_state WHERE source = ? AND fingerprint = ?",
            (source, fingerprint),
        )
        return not rows

    def mark_alerted(self, source: str, fingerprint: str) -> None:
        now = _now()
        self._write(
            "INSERT INTO alert_state (source, fingerprint, first_seen, last_seen)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(source, fingerprint) DO UPDATE SET last_seen = excluded.last_seen",
            (source, fingerprint, now, now),
        )

    def close(self) -> None:
        self._conn.close()
