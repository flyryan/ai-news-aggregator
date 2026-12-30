"""Live vendor credit balances, and the burn-down they imply.

Both probes are free and documented as not consuming credit
(agents/gatherers/reddit_gatherer.py, scripts/socialdata_balance_health.py),
so the panel can read them on demand rather than ingesting artifacts.

A single reading cannot produce a trend, so each probe is appended to the
store. Days-to-zero appears once there are two readings far enough apart to
mean something.

SocialData tops itself up at $5, so its balance has no days-to-zero. It is
urgent below $2 instead, which means a top-up failed.

This exists because ScrapeCreators credits are finite and their exhaustion is
silent: when they run out Reddit collection stops, and the published
collection_status would still read success.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any

from requests import HTTPError

from scripts.source_egress import TRANSIENT_STATUS, get_with_retry

from .store import AdminStore

__all__ = ["fetch_balances"]

logger = logging.getLogger("admin_service.balances")

SCRAPECREATORS_URL = "https://api.scrapecreators.com/v1/account/credit-balance"
SOCIALDATA_URL = "https://api.socialdata.tools/user/balance"
# Same as scripts/socialdata_balance_health.py, which is not installed on the
# host: this service runs from its own copy with only scripts/source_egress.py.
LOW_BALANCE_USD = 2

# Below this many days of runway, the source is close enough to dying that it
# needs attention now rather than at the next review.
URGENT_DAYS = 30


def _burn_rate(history: list[dict[str, Any]]) -> tuple[float | None, float | None]:
    """Credits per day and days remaining, from the newest and oldest readings.

    Returns (None, None) rather than guessing when the data cannot support a
    forecast: one reading, too short a span, or a balance that went up (a
    top-up). A confident number built on noise is worse than no number.
    """
    if len(history) < 2:
        return None, None

    newest, oldest = history[0], history[-1]
    try:
        t_new = datetime.fromisoformat(newest["ts"])
        t_old = datetime.fromisoformat(oldest["ts"])
    except (KeyError, ValueError):
        return None, None

    elapsed_days = (t_new - t_old).total_seconds() / 86400
    if elapsed_days < 0.5:
        return None, None

    consumed = oldest["balance"] - newest["balance"]
    if consumed <= 0:
        return None, None

    per_day = consumed / elapsed_days
    if per_day <= 0:
        return None, None
    return round(per_day, 1), round(newest["balance"] / per_day, 1)


def _probe_scrapecreators(key: str) -> tuple[int | None, str]:
    if not key:
        return None, "SCRAPECREATORS_API_KEY not configured"
    try:
        response = get_with_retry(SCRAPECREATORS_URL, headers={"x-api-key": key}, timeout=15,
                                  primary_proxy=os.getenv("SCRAPECREATORS_PROXY_URL"),
                                  retry_status=TRANSIENT_STATUS, allow_redirects=False)
        if response.status_code != 200:
            return None, f"probe returned HTTP {response.status_code}"
        payload = response.json()
        value = payload.get("creditCount", payload.get("credits_remaining"))
        return (int(value), "") if value is not None else (None, "no balance in response")
    except HTTPError as exc:
        return None, f"probe returned HTTP {exc.response.status_code}"
    except Exception as exc:  # noqa: BLE001 - a probe failure must not break the page
        return None, type(exc).__name__


def _probe_socialdata(key: str) -> tuple[float | None, str]:
    if not key:
        return None, "SOCIALDATA_API_KEY not configured"
    try:
        response = get_with_retry(SOCIALDATA_URL, headers={"Authorization": f"Bearer {key}"}, timeout=15,
                                  retry_status=TRANSIENT_STATUS, allow_redirects=False)
        return round(float(response.json()["balance_usd"]), 2), ""
    except HTTPError as exc:
        return None, f"probe returned HTTP {exc.response.status_code}"
    except Exception as exc:  # noqa: BLE001
        return None, type(exc).__name__


def fetch_balances(
    store: AdminStore,
    *,
    scrapecreators_key: str = "",
    socialdata_key: str = "",
) -> list[dict[str, Any]]:
    probes = (
        ("scrapecreators", "ScrapeCreators (Reddit)", "credits",
         _probe_scrapecreators(scrapecreators_key)),
        ("socialdata", "SocialData (Twitter)", "USD",
         _probe_socialdata(socialdata_key)),
    )

    results: list[dict[str, Any]] = []
    for vendor, label, unit, (balance, error) in probes:
        if balance is not None:
            store.record_balance(vendor, balance)

        history = store.balance_history(vendor, limit=90)
        if vendor == "socialdata":
            per_day = days_left = None
            urgent = balance is not None and balance < LOW_BALANCE_USD
        else:
            per_day, days_left = _burn_rate(history)
            urgent = days_left is not None and days_left < URGENT_DAYS

        results.append({
            "vendor": vendor,
            "label": label,
            "unit": unit,
            "balance": balance,
            "error": error,
            "history": list(reversed(history)),  # oldest first, for charting
            "burn_per_day": per_day,
            "days_remaining": days_left,
            "urgent": urgent,
        })

    return results
