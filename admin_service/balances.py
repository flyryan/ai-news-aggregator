"""What is left at the three paid services, and whether it is enough.

Every probe is free. Each vendor is read once a day, soon after midnight
Eastern, and whenever somebody opens Today. The readings are kept, because the
daily use is learned from them.

States:

    ok             enough
    low            below the limit that the pipeline's own alerts use
    empty          nothing left
    unjudged       read, but its daily use is not known yet
    unknown        could not be read, or not since the day before yesterday
    not_connected  its key is not set on the host

SocialData tops itself up at $5, so a balance below $2 means that a top-up
failed. ScrapeCreators and OpenRouter are low below three days of typical use:
the rule of scripts/reddit_credit_health.py.
"""

from __future__ import annotations

import logging
import os
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from requests import HTTPError, RequestException

from scripts.source_egress import TRANSIENT_STATUS, get_with_retry

from .checkout import load
from .reports import EASTERN
from .store import AdminStore

__all__ = ["Balances", "LOW_BALANCE_USD"]

logger = logging.getLogger("admin_service.balances")

# Same as scripts/socialdata_balance_health.py, which tests compare it with.
LOW_BALANCE_USD = 2
# The daily run starts at 3 AM. A day first read after that is not a whole day.
RUN_HOUR = 3


@dataclass(frozen=True)
class Vendor:
    name: str
    label: str
    key_name: str
    url: str
    billing_url: str
    unit: str  # "usd" or "credits"
    headers: Callable[[str], dict[str, str]]
    balance: Callable[[dict[str, Any]], Any]


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


VENDORS = (
    Vendor("socialdata", "SocialData", "SOCIALDATA_API_KEY",
           "https://api.socialdata.tools/user/balance", "https://socialdata.tools/app/billing",
           "usd", _bearer, lambda body: float(body["balance_usd"])),
    Vendor("scrapecreators", "ScrapeCreators", "SCRAPECREATORS_API_KEY",
           "https://api.scrapecreators.com/v1/account/credit-balance",
           "https://app.scrapecreators.com/billing",
           "credits", lambda key: {"x-api-key": key},
           lambda body: int(body["creditCount"] if "creditCount" in body else body["credits_remaining"])),
    Vendor("openrouter", "OpenRouter", "OPENROUTER_API_KEY",
           "https://openrouter.ai/api/v1/credits", "https://openrouter.ai/settings/credits",
           "usd", _bearer,
           lambda body: float(body["data"]["total_credits"]) - float(body["data"]["total_usage"])),
)


def _amount(unit: str, value: float) -> str:
    if unit == "usd":
        return f"{'-' if value < 0 else ''}${abs(value):,.2f}"
    return f"{round(value):,} credits"


class Balances:
    def __init__(self, store: AdminStore, repo_dir: Path) -> None:
        self._store = store
        self._repo = Path(repo_dir)
        self._reading = threading.Lock()  # one round of requests at a time
        self._failed: dict[str, str] = {}  # vendor -> why its newest attempt failed
        self._refused: set[str] = set()  # vendors that did not accept the key then

    # --- reading ------------------------------------------------------------

    @staticmethod
    def _key(vendor: Vendor) -> str:
        return os.environ.get(vendor.key_name, "").strip()

    def _probe(self, vendor: Vendor, now: datetime) -> None:
        proxy = os.getenv("SCRAPECREATORS_PROXY_URL") if vendor.name == "scrapecreators" else None
        refused = False
        try:
            response = get_with_retry(
                vendor.url, headers=vendor.headers(self._key(vendor)), timeout=15,
                primary_proxy=proxy, retry_status=TRANSIENT_STATUS, allow_redirects=False)
            balance = round(vendor.balance(response.json()), 2)
        except HTTPError as exc:
            code = exc.response.status_code
            if code in (401, 403):
                why, refused = f"{vendor.label} refused the key (HTTP {code}).", True
            else:
                why = f"{vendor.label} answered with HTTP {code}."
        except (KeyError, TypeError, ValueError):
            # Before RequestException: requests' JSON error is both.
            why = f"{vendor.label}'s answer had no balance in it."
        except RequestException:
            why = f"{vendor.label} could not be reached."
        else:
            self._store.record_balance(vendor.name, balance, now)
            self._failed.pop(vendor.name, None)
            self._refused.discard(vendor.name)
            return
        logger.warning("%s", why)
        self._failed[vendor.name] = why
        (self._refused.add if refused else self._refused.discard)(vendor.name)

    def read(self, now: datetime | None = None) -> None:
        """Ask every vendor now."""
        with self._reading:
            for vendor in VENDORS:
                if self._key(vendor):
                    self._probe(vendor, now or datetime.now(EASTERN))

    def sample(self, now: datetime | None = None) -> None:
        """The hourly round: read what was not read today, then warn if needed."""
        now = now or datetime.now(EASTERN)
        today = now.astimezone(EASTERN).date()
        with self._reading:
            for vendor in VENDORS:
                newest = self._readings(vendor)[-1:]
                if self._key(vendor) and not (newest and newest[0][0].date() == today):
                    self._probe(vendor, now)
        self._warn(now)

    # --- judging --------------------------------------------------------------

    def _readings(self, vendor: Vendor) -> list[tuple[datetime, float]]:
        """Oldest first, in Eastern time."""
        rows = self._store.balance_history(vendor.name, limit=-1)  # all of them
        return [(datetime.fromisoformat(row["ts"]).astimezone(EASTERN), row["balance"])
                for row in reversed(rows)]

    def _reserve(self, readings: list[tuple[datetime, float]]) -> tuple[float, float] | None:
        """(three days of typical use, one day of it), or None if it is not known."""
        used: dict[Any, float] = defaultdict(float)
        broken = set()
        first_seen: dict[Any, datetime] = {}
        for when, _ in readings:
            first_seen.setdefault(when.date(), when)
        for (then, before), (when, after) in zip(readings, readings[1:]):
            day = then.date()
            too_late = datetime(day.year, day.month, day.day, RUN_HOUR, tzinfo=EASTERN) + timedelta(days=1)
            if after > before or when >= too_late:
                broken.add(day)  # it hides a top-up, or counts the next day's run too
            used[day] += before - after
        history = [
            {"date": day.isoformat(), "consumed": round(amount, 2),
             "complete": day not in broken and first_seen[day].hour < RUN_HOUR}
            for day, amount in used.items() if day < readings[-1][0].date()
        ]
        rule = load(self._repo, "scripts/reddit_credit_health.py").reserve
        reserve, daily = rule(history, fallback=0)
        return (reserve, daily) if daily else None

    def rows(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """The newest reading of each vendor. Asks nobody."""
        today = (now or datetime.now(EASTERN)).astimezone(EASTERN).date()
        return [{**row, "connection": self._connection(vendor, row)}
                for vendor in VENDORS for row in [self._row(vendor, today)]]

    def _connection(self, vendor: Vendor, row: dict[str, Any]) -> str:
        """Whether the vendor accepts the key: working, failing, not_set or unknown."""
        if not self._key(vendor):
            return "not_set"
        if vendor.name in self._refused:
            return "failing"
        return "unknown" if row["state"] == "unknown" else "working"

    def _row(self, vendor: Vendor, today: Any) -> dict[str, Any]:
        readings = self._readings(vendor)
        row: dict[str, Any] = {
            "vendor": vendor.name, "label": vendor.label, "billing_url": vendor.billing_url,
            "text": None, "read_at": None, "last": None,
            "days_text": None, "daily_text": None,
        }
        newest = None
        if readings:
            when, balance = readings[-1]
            newest = {"text": _amount(vendor.unit, balance), "read_at": when.isoformat(timespec="seconds")}
        if not self._key(vendor) and newest is None:
            return {**row, "state": "not_connected", "note": "Its key is not set on the host"}
        failed = self._failed.get(vendor.name)
        if not self._key(vendor):
            failed = "Its key is no longer set on the host."
        if failed or newest is None or today - when.date() > timedelta(days=1):
            return {**row, "state": "unknown", "note": failed or "It was not read yet.", "last": newest}

        row.update(newest)
        rule = self._reserve(readings)
        if rule:
            row["daily_text"] = _amount(vendor.unit, rule[1])
        if balance <= 0:
            return {**row, "state": "empty", "note": "Empty"}
        if vendor.name == "socialdata":
            if balance < LOW_BALANCE_USD:
                return {**row, "state": "low", "note": "The top-up did not happen"}
            return {**row, "state": "ok", "note": "Tops up automatically at $5"}
        if rule is None:
            return {**row, "state": "unjudged", "note": "Daily use is not known yet"}
        reserve, daily = rule
        left = balance / daily
        days = f"{left:.1f}".removesuffix(".0") if left < 10 else f"{left:,.0f}"
        days += " day" if days == "1" else " days"
        return {**row, "state": "low" if balance < reserve else "ok",
                "note": f"About {days} left", "days_text": days}

    # --- warning --------------------------------------------------------------

    def _warn(self, now: datetime) -> None:
        """OpenRouter through the pipeline's alert channel, once per day and state.

        The daily workflow already does this for the other two.
        """
        row = next(row for row in self.rows(now) if row["vendor"] == "openrouter")
        if row["state"] not in ("low", "empty") or not os.environ.get("PIPELINE_ALERT_TOKEN"):
            return
        date = now.astimezone(EASTERN).date().isoformat()
        fingerprint = f"{date}-{row['state']}"
        if not self._store.should_alert("openrouter-balance", fingerprint):
            return
        reason = f"OpenRouter balance is {row['text']}. {row['note']}."
        if row["state"] == "low":
            reason += f" A day uses about {row['daily_text']}."
        reason += f" Add credits at {row['billing_url']} before reports stop."
        alert = load(self._repo, "scripts/pipeline_alert.py").post_alert
        if alert({"status": "degraded", "report_date": date, "reason": reason, "run_url": ""}):
            self._store.mark_alerted("openrouter-balance", fingerprint)
        else:
            logger.error("the OpenRouter balance warning could not be delivered")
