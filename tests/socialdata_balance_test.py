"""SocialData auto-tops-up at $5, so a balance under $2 means a top-up failed.

2026-12-29/30: credits hit $0 and two reports published without Twitter.
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests
import yaml

from admin_service import balances
from admin_service.store import AdminStore
from scripts import socialdata_balance_health as health
from scripts import source_egress

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/daily-pipeline.yml'


def response(status=200, body=None):
    result = requests.Response()
    result.status_code = status
    result.url = 'https://api.socialdata.tools/user/balance'
    result._content = json.dumps(body).encode()
    return result


class BalanceHealthTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'SOCIALDATA_API_KEY': 'secret-key', 'RUN_URL': 'https://example.org/run'}, clear=True))
        self.enterContext(patch.object(source_egress.time, 'sleep'))
        self.send = self.enterContext(patch.object(requests.adapters.HTTPAdapter, 'send'))
        self.alert = self.enterContext(patch.object(health, 'post_alert', return_value=True))
        self.data = self.enterContext(TemporaryDirectory())

    def check(self, *replies, date='2026-12-31'):
        self.send.side_effect = replies
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = health.main(['--date', date, '--data-dir', self.data])
        self.assertEqual(code, 0, 'a balance check must never stop the report')
        self.assertNotIn('secret-key', out.getvalue())
        return out.getvalue()

    def test_balance_below_two_dollars_alerts(self):
        self.check(response(body={'balance_usd': 1.99}))
        payload = self.alert.call_args.args[0]
        self.assertEqual((payload['status'], payload['report_date'], payload['run_url']),
                         ('degraded', '2026-12-31', 'https://example.org/run'))
        self.assertIn('$1.99', payload['reason'])
        self.assertIn('auto top-up', payload['reason'])
        request = self.send.call_args.args[0]
        self.assertEqual(request.url, 'https://api.socialdata.tools/user/balance')
        self.assertEqual(request.headers['Authorization'], 'Bearer secret-key')

    def test_exhausted_balance_alerts(self):
        self.check(response(body={'balance_usd': 0}))
        self.assertIn('$0.00', self.alert.call_args.args[0]['reason'])

    def test_two_dollars_or_more_is_quiet(self):
        for balance in (2, 4.5, 10):
            self.assertIn(f'${balance:.2f}', self.check(response(body={'balance_usd': balance})))
        self.alert.assert_not_called()

    def test_one_alert_per_report_date(self):
        self.check(response(body={'balance_usd': 1.5}))
        self.check(response(body={'balance_usd': 0.4}))
        self.assertEqual(self.alert.call_count, 1)
        self.check(response(body={'balance_usd': 0.4}), date='2027-01-01')
        self.assertEqual(self.alert.call_count, 2)

    def test_failed_delivery_is_reported_and_tried_again(self):
        self.alert.return_value = False
        self.assertIn('::error::', self.check(response(body={'balance_usd': 1})))
        self.check(response(body={'balance_usd': 1}))
        self.assertEqual(self.alert.call_count, 2)

    def test_unknown_balance_is_not_reported_as_low(self):
        for replies in ([response(500), response(500)], [response(401)], [response(body={})],
                        [response(body={'balance_usd': None})], [response(body=[])]):
            self.assertIn('::warning::', self.check(*replies))
        self.alert.assert_not_called()

    def test_missing_key_warns_without_a_request(self):
        del os.environ['SOCIALDATA_API_KEY']
        self.assertIn('::warning::', self.check())
        self.send.assert_not_called()


class WorkflowTests(unittest.TestCase):
    def test_balance_is_checked_before_and_after_collection_without_blocking(self):
        steps = yaml.safe_load(WORKFLOW.read_text())['jobs']['daily-pipeline']['steps']
        run = next(i for i, s in enumerate(steps) if s.get('name') == 'Run pipeline')
        save = next(i for i, s in enumerate(steps) if s.get('uses', '').startswith('actions/cache/save'))
        found = [i for i, s in enumerate(steps) if 'socialdata_balance_health.py' in s.get('run', '')]
        self.assertEqual(len(found), 2)
        self.assertTrue(found[0] < run < found[1] < save)
        for i in found:
            self.assertIs(steps[i]['continue-on-error'], True)
            self.assertEqual(steps[i]['env']['SOCIALDATA_API_KEY'], '${{ secrets.SOCIALDATA_API_KEY }}')
        self.assertIn('always()', steps[found[1]]['if'])


class AdminBalanceTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.store = AdminStore(Path(temp) / 'admin.sqlite3')
        self.addCleanup(self.store._conn.close)

    def row(self, balance):
        with patch.object(requests.adapters.HTTPAdapter, 'send',
                          return_value=response(body={'balance_usd': balance})):
            rows = balances.fetch_balances(self.store, socialdata_key='test')
        self.assertEqual([r['vendor'] for r in rows], ['scrapecreators', 'socialdata'])
        return rows[1]

    def test_panel_shows_dollars_and_keeps_cents_in_history(self):
        row = self.row(7.1316)
        self.assertEqual((row['balance'], row['unit'], row['urgent']), (7.13, 'USD', False))
        self.assertEqual(row['history'][-1]['balance'], 7.13)

    def test_panel_is_urgent_below_two_dollars(self):
        self.assertTrue(self.row(1.99)['urgent'])
        self.assertFalse(self.row(2)['urgent'])

    def test_panel_and_alert_use_the_same_threshold(self):
        self.assertEqual(balances.LOW_BALANCE_USD, health.LOW_BALANCE_USD)

    def test_panel_starts_with_only_the_files_the_host_installs(self):
        # The service runs from /opt/aatf-admin, which holds admin_service/ and
        # the scripts these two files copy there, not the whole checkout.
        for installer in ('deploy/setup_admin_service.sh', 'deploy/units/aatf-admin-redeploy.service'):
            with self.subTest(installer), TemporaryDirectory() as app:
                shutil.copytree(ROOT / 'admin_service', Path(app) / 'admin_service')
                for name in set(re.findall(r'scripts/\w+\.py', (ROOT / installer).read_text())):
                    (Path(app) / name).parent.mkdir(exist_ok=True)
                    shutil.copy(ROOT / name, Path(app) / name)
                result = subprocess.run([sys.executable, '-c', 'import admin_service.balances'],
                                        cwd=app, env={}, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr[-400:])

    def test_top_ups_make_a_runway_meaningless(self):
        self.store._conn.execute(
            "INSERT INTO balance_history (ts, vendor, balance) VALUES ('2026-12-01T00:00:00+00:00', 'socialdata', 9)")
        row = self.row(5)
        self.assertEqual((row['burn_per_day'], row['days_remaining']), (None, None))
        self.assertFalse(row['urgent'])


if __name__ == '__main__':
    unittest.main()
