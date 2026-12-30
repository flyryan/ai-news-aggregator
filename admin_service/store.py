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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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
    balance     INTEGER NOT NULL,
    balance_usd REAL
);
CREATE INDEX IF NOT EXISTS balance_vendor_ts ON balance_history(vendor, ts DESC);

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
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # --- audit ------------------------------------------------------------

    def record_action(
        self,
        principal: str,
        action: str,
        target: str | None,
        outcome: str,
        detail: str = "",
    ) -> int:
        cursor = self._conn.execute(
            "INSERT INTO audit_log (ts, principal, action, target, outcome, detail)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (_now(), principal, action, target, outcome, detail),
        )
        self._conn.commit()
        return int(cursor.lastrowid)

    def recent_actions(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    # --- jobs -------------------------------------------------------------

    def start_job(
        self, principal: str, action: str, target: str | None, inputs: dict[str, Any]
    ) -> int:
        cursor = self._conn.execute(
            "INSERT INTO jobs (started_at, principal, action, target, inputs, state)"
            " VALUES (?, ?, ?, ?, ?, 'running')",
            (_now(), principal, action, target, json.dumps(inputs)),
        )
        self._conn.commit()
        job_id = int(cursor.lastrowid)
        self._journal(job_id)
        return job_id

    def finish_job(self, job_id: int, state: str, reason: str = "") -> None:
        cursor = self._conn.execute(
            "UPDATE jobs SET state = ?, reason = ?, finished_at = ?"
            " WHERE id = ? AND state = 'running'",
            (state, reason, _now(), job_id),
        )
        self._conn.commit()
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
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job(row) if row else None

    def jobs(
        self, *, running: bool = False, action: str | None = None, target: str = "",
        state: str | None = None, limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Newest first. `target` matches the start of a job's target."""
        rows = self._conn.execute(
            "SELECT * FROM jobs WHERE (? IS NULL OR state = ?) AND (? IS NULL OR action = ?)"
            " AND substr(coalesce(target, ''), 1, ?) = ? ORDER BY id DESC LIMIT ?",
            (*["running" if running else state] * 2, action, action, len(target), target, limit),
        ).fetchall()
        return [self._job(row) for row in rows]

    def last_job(self, action: str, target: str) -> dict[str, Any] | None:
        return next(iter(self.jobs(action=action, target=target, limit=1)), None)

    # --- balances ---------------------------------------------------------

    def record_balance(
        self, vendor: str, balance: float, balance_usd: float | None = None
    ) -> None:
        self._conn.execute(
            "INSERT INTO balance_history (ts, vendor, balance, balance_usd)"
            " VALUES (?, ?, ?, ?)",
            (_now(), vendor, balance, balance_usd),
        )
        self._conn.commit()

    def balance_history(self, vendor: str, limit: int = 90) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT ts, balance, balance_usd FROM balance_history"
            " WHERE vendor = ? ORDER BY ts DESC LIMIT ?",
            (vendor, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    # --- alert dedup ------------------------------------------------------

    def should_alert(self, source: str, fingerprint: str) -> bool:
        """True the first time an incident is seen; False while it persists."""
        row = self._conn.execute(
            "SELECT 1 FROM alert_state WHERE source = ? AND fingerprint = ?",
            (source, fingerprint),
        ).fetchone()
        return row is None

    def mark_alerted(self, source: str, fingerprint: str) -> None:
        now = _now()
        self._conn.execute(
            "INSERT INTO alert_state (source, fingerprint, first_seen, last_seen)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(source, fingerprint) DO UPDATE SET last_seen = excluded.last_seen",
            (source, fingerprint, now, now),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
