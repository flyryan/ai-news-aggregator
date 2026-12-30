"""The vendor balances on Today: what is shown, and when it is only "unknown".

No vendor is called: every request is answered by a fake.

  python3 -m unittest tests.admin_balances_test -v
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import requests

from admin_service.balances import Balances
from admin_service.checkout import load
from admin_service.reports import EASTERN
from admin_service.store import AdminStore
from scripts import source_egress

ROOT = Path(__file__).resolve().parents[1]
KEYS = {"SOCIALDATA_API_KEY": "sd-secret", "SCRAPECREATORS_API_KEY": "sc-secret",
        "OPENROUTER_API_KEY": "or-secret"}
NOW = datetime(2026, 12, 30, 8, 12, tzinfo=EASTERN)


class BalancesCase(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = AdminStore(tmp / "admin.sqlite3")
        self.addCleanup(self.store.close)
        self.enterContext(patch.dict(os.environ, KEYS, clear=True))
        self.enterContext(patch.object(source_egress.time, "sleep"))
        self.answers = {
            "api.socialdata.tools": (200, {"balance_usd": 7.1316}),
            "api.scrapecreators.com": (200, {"creditCount": 25037}),
            "openrouter.ai": (200, {"data": {"total_credits": 100.5, "total_usage": 80.25}}),
        }
        self.sent = []

        def send(_, request, **kwargs):
            host = request.url.split("/")[2]
            self.sent.append((host, request.headers))
            answer = self.answers[host]
            if isinstance(answer, Exception):
                raise answer
            response = requests.Response()
            response.status_code, response.url = answer[0], request.url
            response._content = json.dumps(answer[1]).encode()
            return response

        self.enterContext(patch.object(requests.adapters.HTTPAdapter, "send", send))
        self.balances = Balances(self.store, ROOT)

    def rows(self, now=NOW):
        return {row["vendor"]: row for row in self.balances.rows(now)}

    def reading(self, vendor, when, balance):
        self.store.record_balance(vendor, balance, when)

    def daily(self, vendor, *balances, last=NOW):
        """One reading at 12:01 AM on each day, the last on `last`'s date."""
        for ago, balance in enumerate(reversed(balances)):
            day = (last - timedelta(days=ago)).replace(hour=0, minute=1)
            self.reading(vendor, day, balance)


class ReadingTest(BalancesCase):
    def test_the_three_balances(self):
        self.balances.read(NOW)
        rows = self.rows()
        self.assertEqual(["socialdata", "scrapecreators", "openrouter"], list(rows))
        self.assertEqual(["$7.13", "25,037 credits", "$20.25"], [r["text"] for r in rows.values()])
        self.assertEqual(("ok", "Tops up automatically at $5"),
                         (rows["socialdata"]["state"], rows["socialdata"]["note"]))

    def test_no_key_is_not_connected_and_nothing_is_sent(self):
        del os.environ["OPENROUTER_API_KEY"]
        self.balances.read(NOW)
        row = self.rows()["openrouter"]
        self.assertEqual(("not_connected", None), (row["state"], row["text"]))
        self.assertNotIn("openrouter.ai", [host for host, _ in self.sent])

    def test_an_unreadable_balance_is_unknown_and_keeps_the_last_reading_apart(self):
        self.reading("openrouter", NOW - timedelta(hours=5), 20.25)
        for answer, reason in (
            ((403, {"error": {"message": "Only management keys can perform this operation"}}),
             "OpenRouter refused the key (HTTP 403)."),
            ((401, {}), "OpenRouter refused the key (HTTP 401)."),
            ((500, {}), "OpenRouter answered with HTTP 500."),
            ((200, {"data": {}}), "OpenRouter's answer had no balance in it."),
            ((200, {"data": {"total_credits": "x", "total_usage": 1}}),
             "OpenRouter's answer had no balance in it."),
            (requests.ConnectionError("to https://x?key=or-secret"), "OpenRouter could not be reached."),
        ):
            with self.subTest(reason):
                self.answers["openrouter.ai"] = answer
                self.balances.read(NOW)
                row = self.rows()["openrouter"]
                self.assertEqual(("unknown", None, reason), (row["state"], row["text"], row["note"]))
                self.assertEqual("$20.25", row["last"]["text"])
        self.answers["openrouter.ai"] = (200, {"data": {"total_credits": 5, "total_usage": 1}})
        self.balances.read(NOW)
        self.assertEqual("$4.00", self.rows()["openrouter"]["text"])

    def test_never_read_is_unknown(self):
        for row in self.rows().values():
            self.assertEqual(("unknown", None), (row["state"], row["text"]))
            self.assertIsNone(row["last"])

    def test_a_reading_from_before_yesterday_is_unknown(self):
        self.reading("socialdata", NOW - timedelta(days=1), 7)
        self.assertEqual("ok", self.rows()["socialdata"]["state"])
        self.assertEqual("unknown", self.rows(NOW + timedelta(days=1))["socialdata"]["state"])

    def test_keys_are_sent_to_their_own_vendor_and_shown_nowhere(self):
        self.balances.read(NOW)
        sent = {host: str(headers) for host, headers in self.sent}
        for host, key in (("api.socialdata.tools", "sd-secret"),
                          ("api.scrapecreators.com", "sc-secret"), ("openrouter.ai", "or-secret")):
            self.assertIn(key, sent.pop(host))
            self.assertFalse([other for other in sent.values() if key in other])
        self.assertNotIn("secret", json.dumps(self.balances.rows(NOW)))


class LowTest(BalancesCase):
    def test_socialdata_below_two_dollars_means_that_the_top_up_failed(self):
        for balance, expected in ((2, ("ok", "Tops up automatically at $5")),
                                  (1.99, ("low", "The top-up did not happen")),
                                  (0, ("empty", "Empty"))):
            self.reading("socialdata", NOW, balance)
            row = self.rows()["socialdata"]
            self.assertEqual(expected, (row["state"], row["note"]))

    def test_below_three_days_of_typical_use_is_low(self):
        self.daily("scrapecreators", 1106, 936, 766, 596, 426)
        row = self.rows()["scrapecreators"]
        self.assertEqual(("low", "About 2.5 days left"), (row["state"], row["note"]))
        self.assertEqual("170 credits", row["daily_text"])
        self.daily("openrouter", 11, 10, 9)
        self.assertEqual(("ok", "About 9 days left"),
                         (self.rows()["openrouter"]["state"], self.rows()["openrouter"]["note"]))
        self.reading("openrouter", NOW, 2.99)
        self.assertEqual("low", self.rows()["openrouter"]["state"])
        self.reading("openrouter", NOW, -0.15)
        row = self.rows()["openrouter"]
        self.assertEqual(("empty", "-$0.15"), (row["state"], row["text"]))

    def test_without_a_known_daily_use_there_is_no_verdict(self):
        self.reading("scrapecreators", NOW, 100)
        row = self.rows()["scrapecreators"]
        self.assertEqual(("unjudged", "100 credits"), (row["state"], row["text"]))
        self.reading("scrapecreators", NOW, 0)
        self.assertEqual("empty", self.rows()["scrapecreators"]["state"])

    def test_the_daily_use_skips_days_that_were_not_seen_whole(self):
        # (days ago, hour, balance). Only five days ago was seen whole: 30.
        whole = [(5, 0, 1000), (4, 0, 970)]
        for name, others in (
            ("a top-up hides what was used", [(7, 0, 1100), (7, 9, 900), (7, 12, 1010), (6, 0, 1000)]),
            ("nobody read three days ago", [(2, 0, 700)]),
            ("three days ago was first read after its run", [(3, 9, 700), (2, 0, 699)]),
            ("today is not over", [(0, 0, 960), (0, 7, 950)]),
        ):
            with self.subTest(name):
                self.store._write("DELETE FROM balance_history", ())
                for ago, hour, balance in sorted(others + whole, key=lambda r: (-r[0], r[1])):
                    self.reading("scrapecreators", (NOW - timedelta(days=ago)).replace(hour=hour, minute=1), balance)
                self.reading("scrapecreators", NOW, 600)
                self.assertEqual("30 credits", self.rows()["scrapecreators"]["daily_text"])


class SamplingTest(BalancesCase):
    def test_each_vendor_is_read_once_a_day_and_again_after_a_failure(self):
        self.answers["openrouter.ai"] = (500, {})
        self.balances.sample(NOW)
        self.sent.clear()
        self.balances.sample(NOW + timedelta(hours=1))
        self.assertEqual({"openrouter.ai"}, {host for host, _ in self.sent})
        self.sent.clear()
        self.balances.sample(NOW + timedelta(days=1))
        self.assertEqual(3, len({host for host, _ in self.sent}))

    def test_the_day_is_the_eastern_one(self):
        self.balances.sample(datetime(2026, 12, 30, 22, 0, tzinfo=EASTERN))
        self.sent.clear()
        self.balances.sample(datetime(2026, 12, 30, 23, 0, tzinfo=EASTERN))
        self.assertEqual([], self.sent)
        self.balances.sample(datetime(2026, 12, 31, 0, 30, tzinfo=EASTERN))
        self.assertEqual(3, len(self.sent))


class AlertTest(BalancesCase):
    """OpenRouter warns through the pipeline's alert channel, as Reddit does."""

    def setUp(self):
        super().setUp()
        self.alert = self.enterContext(
            patch.object(load(ROOT, "scripts/pipeline_alert.py"), "post_alert", return_value=True))
        os.environ["PIPELINE_ALERT_TOKEN"] = "alert-secret"
        for vendor in ("socialdata", "scrapecreators"):
            self.reading(vendor, NOW, 0)  # the workflow already warns about these
        self.daily("openrouter", 11, 10, 9, 2)

    def test_low_is_sent_once_a_day_and_empty_again(self):
        self.balances.sample(NOW)  # today was read at 12:01 AM
        self.balances.sample(NOW + timedelta(hours=1))
        self.alert.assert_called_once()
        payload = self.alert.call_args.args[0]
        self.assertEqual(("degraded", "2026-12-30"), (payload["status"], payload["report_date"]))
        self.assertIn("$2.00", payload["reason"])
        self.reading("openrouter", NOW, 0)
        self.balances.sample(NOW + timedelta(hours=2))
        self.assertEqual(2, self.alert.call_count)

    def test_an_alert_that_did_not_arrive_is_sent_again(self):
        self.alert.return_value = False
        self.balances.sample(NOW)
        self.balances.sample(NOW + timedelta(hours=1))
        self.assertEqual(2, self.alert.call_count)

    def test_nothing_is_sent_without_the_channel_or_a_reason(self):
        del os.environ["PIPELINE_ALERT_TOKEN"]
        self.balances.sample(NOW)
        os.environ["PIPELINE_ALERT_TOKEN"] = "alert-secret"
        self.reading("openrouter", NOW, 50)
        self.balances.sample(NOW)
        self.alert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
