"""Exercise SocialData search, pagination, account recovery and billing offline."""
import json
import os
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests

from agents.cost_tracker import get_tracker
from agents.gatherers.social_gatherer import SocialGatherer


def response(status, payload=None, retry_after=None):
    resp = requests.Response()
    resp.status_code = status
    resp.url = 'https://api.socialdata.tools/twitter/search?cursor=private-marker'
    resp._content = json.dumps(payload or {'tweets': []}).encode()
    if retry_after:
        resp.headers['Retry-After'] = retry_after
    return resp


def tweet(post_id, **fields):
    return {'id_str': post_id, 'user': {'screen_name': 'Alice'}, 'full_text': post_id,
            'tweet_created_at': '2026-11-20T09:00:00Z', **fields}


def page(*posts, cursor=None):
    return response(200, {'tweets': list(posts), 'next_cursor': cursor})


def profile(name='alice', **fields):
    return response(200, {'id_str': '123', 'screen_name': name, **fields})


class TwitterRecoveryTests(unittest.TestCase):
    def pull(self, responses, accounts=('alice',), budget=650, key='test'):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'SOCIALDATA_API_KEY': key, 'SOCIALDATA_MAX_CALLS': str(budget),
                'HTTPS_PROXY': 'http://invalid.test', 'ALL_PROXY': 'http://invalid.test'}, clear=True):
            g = SocialGatherer(config_dir=tmp, data_dir=tmp, target_date='2026-11-21')
            g.twitter_users = accounts
            with patch('time.sleep') as sleep, patch.object(
                    requests.adapters.HTTPAdapter, 'send', side_effect=responses) as send:
                items = g._collect_twitter()
        self.row = g.collection_status['twitter']
        self.sent = [c.args[0] for c in send.call_args_list]
        self.assertTrue(all(not c.kwargs['proxies'] for c in send.call_args_list))
        self.assertTrue(all(c.kwargs['timeout'] == (10, 60) for c in send.call_args_list))
        self.assertTrue(all(r.url.startswith('https://api.socialdata.tools/twitter/') for r in self.sent))
        self.assertTrue(all(r.headers['Authorization'] == 'Bearer test' for r in self.sent))
        self.sleep = sleep
        self.g = g
        return items

    def test_search_uses_eastern_dates_preserves_replies_and_expands_links(self):
        items = self.pull([page(
            tweet('1', tweet_created_at='2026-11-20T04:59:59Z'),
            tweet('2', tweet_created_at='2026-11-20T05:00:00Z'),
            tweet('3', tweet_created_at='2026-11-21T04:59:59Z', in_reply_to_status_id_str='2',
                  full_text='see https://t.co/a', favorite_count=12,
                  entities={'urls': [{'url': 'https://t.co/a', 'expanded_url': 'https://example.org/story'}]}),
            tweet('4', tweet_created_at='2026-11-21T05:00:00Z'),
            tweet('5', retweeted_status={'id': 8}), tweet('6', user={'screen_name': 'Other'}),
        )])
        request = urlsplit(self.sent[0].url)
        self.assertEqual(request.path, '/twitter/search')
        self.assertEqual(parse_qs(request.query), {
            'query': ['(from:alice) since_time:1795150800 until_time:1795237200'], 'type': ['Latest']})
        self.assertEqual([i.published for i in items], ['2026-11-20T00:00:00', '2026-11-20T23:59:59'])
        self.assertEqual(items[1].url, 'https://twitter.com/Alice/status/3')
        self.assertEqual(items[1].metadata['engagement']['likes'], 12)
        self.assertEqual(items[1].content, 'see https://example.org/story')
        self.assertEqual(self.row['status'], 'success')

    def test_retry_same_cursor_counts_attempts_and_raw_items(self):
        items = self.pull([page(tweet('a'), cursor='next'), requests.ReadTimeout(),
                           response(503, retry_after='7'), page(tweet('a'), tweet('b'))])
        self.assertEqual([i.content for i in items], ['a', 'b'])
        self.assertEqual(len(self.sent), 4)
        self.assertEqual(len({r.url for r in self.sent[1:]}), 1)
        self.assertIn('cursor=next', self.sent[1].url)
        self.sleep.assert_any_call(7)
        self.assertEqual(self.row['recovered_pages'], 1)
        self.assertEqual(self.g.source_steps['social_twitter'][0]['status'], 'success')
        usage = get_tracker().external_apis['SocialData (Twitter)']
        self.assertEqual((usage['calls'], usage['items'], usage['est_cost_usd']), (4, 3, 0.0006))

    def test_search_failure_recovers_accounts_and_deduplicates(self):
        items = self.pull([page(tweet('1'), cursor='next'), *[response(500)] * 3,
                           profile(pinned_tweet_ids_str=['0']),
                           page(tweet('0', tweet_created_at='2020-01-01T00:00:00Z'), cursor='continue'),
                           page(tweet('1'), tweet('2'), cursor='older'),
                           page(tweet('9', tweet_created_at='2020-01-01T00:00:00Z'), cursor='older2'),
                           response(404), profile('private', protected=True)],
                          accounts=['alice', 'gone', 'private'])
        self.assertEqual([i.content for i in items], ['1', '2'])
        self.assertIn('/twitter/user/alice', self.sent[4].url)
        self.assertIn('/twitter/user/123/tweets-and-replies', self.sent[5].url)
        self.assertEqual(self.row['status'], 'success')
        self.assertEqual(self.row['recovered_batches'], 1)
        self.assertEqual(self.row['socialdata_accounts'], {'alice': 'recovered'})
        self.assertEqual(self.row['unavailable_accounts'], {'gone': 'not found', 'private': 'protected'})

    def test_shared_limit_preserves_posts_and_bounds_retries(self):
        items = self.pull([response(503), page(tweet('1'), cursor='more'), response(500)], budget=3)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual([i.content for i in items], ['1'])
        self.assertEqual(self.row['status'], 'partial')
        self.assertIn('request limit reached', self.row['error'])

    def test_repeated_cursor_and_mismatched_profile_leave_partial_status(self):
        items = self.pull([page(tweet('1'), cursor='same'), page(tweet('1'), cursor='same'), profile('bob')])
        self.assertEqual(len(items), 1)
        self.assertEqual(self.row['status'], 'partial')
        self.assertIn('repeated cursor', self.row['error'])
        self.assertEqual(self.row['socialdata_accounts']['alice'], 'profile identity mismatch')

    def test_timeline_cannot_loop_or_discard_search_results(self):
        items = self.pull([page(tweet('1'), cursor='more'), *[requests.ReadTimeout()] * 3,
                           profile(), *[page(tweet('2'), cursor='repeat')] * 2])
        self.assertEqual([i.content for i in items], ['1', '2'])
        self.assertEqual(self.row['status'], 'partial')

    def test_interrupted_batch_does_not_hide_other_results(self):
        def send(req, **kwargs):
            return response(400) if 'from%3Aalice' in req.url else page(tweet('ok', user={'screen_name': 'bob'}))
        with patch('agents.gatherers.social_gatherer.build_twitter_queries', return_value=['from:alice', 'from:bob']):
            items = self.pull(send)
        self.assertEqual([i.content for i in items], ['ok'])
        self.assertEqual(self.row['status'], 'partial')
        self.assertIn('1/2', self.row['error'])

    def test_terminal_errors_are_bounded_and_secret_safe(self):
        for status, delay in [(400, None), (401, None), (402, None), (403, None), (429, '3600')]:
            with self.subTest(status=status):
                self.pull([response(status, retry_after=delay)])
                self.assertEqual(len(self.sent), 1)
                self.assertEqual(self.row['status'], 'failed')
                self.assertIn(f'HTTP {status}', self.row['error'])
                self.assertNotIn('private-marker', self.row['error'])

    def test_disabled_or_missing_key_never_contacts_provider(self):
        for options in [{'key': ''}, {'budget': 0}]:
            self.pull([], **options)
            self.assertFalse(self.sent)
            self.assertEqual(self.row['status'], 'skipped')
