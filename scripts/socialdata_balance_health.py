#!/usr/bin/env python3
"""Warn when the SocialData auto top-up did not happen.

The account tops itself up at $5, so a balance below $2 means the top-up failed.
On 2026-12-29 and 12-30 the balance was $0 and Twitter was missing from both
reports. This only warns: a report without Twitter is still worth publishing.
"""
import argparse
import json
import os
from pathlib import Path
try:
    from .source_egress import TRANSIENT_STATUS, get_with_retry
    from .pipeline_alert import post_alert
except ImportError:
    from source_egress import TRANSIENT_STATUS, get_with_retry
    from pipeline_alert import post_alert

BALANCE_URL = 'https://api.socialdata.tools/user/balance'
LOW_BALANCE_USD = 2


def fetch_balance(key):
    """Free, and it keeps answering at a zero balance. Raises when unreadable."""
    response = get_with_retry(BALANCE_URL, headers={'Authorization': f'Bearer {key}', 'Accept': 'application/json'},
                              retry_status=TRANSIENT_STATUS, timeout=15, allow_redirects=False)
    return float(response.json()['balance_usd'])


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--date', required=True)
    parser.add_argument('--data-dir', default='data')
    args = parser.parse_args(argv)
    key = os.environ.get('SOCIALDATA_API_KEY', '').strip()
    if not key:
        print('::warning::SocialData balance not checked: SOCIALDATA_API_KEY is missing')
        return 0
    try:
        balance = fetch_balance(key)
    except Exception as exc:
        # Unknown is not zero.
        print(f'::warning::SocialData balance probe unavailable: {type(exc).__name__}')
        return 0
    print(f'SocialData balance: ${balance:.2f}')
    if balance >= LOW_BALANCE_USD:
        return 0
    reason = (f'SocialData balance is ${balance:.2f}, below ${LOW_BALANCE_USD}. The auto top-up at $5 did not '
              'happen; add funds at socialdata.tools before Twitter collection stops.')
    print('::warning::' + reason)
    # One alert per report date. A failed delivery leaves no receipt, so the
    # next check sends it again.
    receipt = Path(args.data_dir) / 'health' / f'socialdata-balance-alert-{args.date}.json'
    if receipt.exists():
        return 0
    if post_alert(dict(status='degraded', report_date=args.date, reason=reason,
                       run_url=os.environ.get('RUN_URL', ''))):
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps(dict(date=args.date, balance_usd=balance)))
    else:
        print('::error::SocialData balance warning could not be delivered')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
