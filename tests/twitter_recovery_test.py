"""Exercise SocialData search, pagination, account recovery and billing offline."""
import json
import os
import unittest
from pathlib import Path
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
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.cache = Path(self.tmp) / 'health' / 'socialdata-accounts.json'

    def pull(self, responses, accounts=('alice',), budget=650, key='test'):
        tmp = self.tmp
        with patch.dict(os.environ, {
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
        items = self.pull([profile(), response(400), page(
            tweet('1', tweet_created_at='2026-11-20T04:59:59Z'),
            tweet('2', tweet_created_at='2026-11-20T05:00:00Z'),
            tweet('3', tweet_created_at='2026-11-21T04:59:59Z', in_reply_to_status_id_str='2',
                  full_text='see https://t.co/a', favorite_count=12,
                  entities={'urls': [{'url': 'https://t.co/a', 'expanded_url': 'https://example.org/story'}]}),
            tweet('4', tweet_created_at='2026-11-21T05:00:00Z'),
            tweet('5', retweeted_status={'id': 8}), tweet('6', user={'screen_name': 'Other'}),
        )])
        request = urlsplit(self.sent[2].url)
        self.assertEqual(request.path, '/twitter/search')
        self.assertEqual(parse_qs(request.query), {
            'query': ['from:alice since_time:1795150800 until_time:1795237200'], 'type': ['Latest']})
        self.assertEqual([i.published for i in items], ['2026-11-20T00:00:00', '2026-11-20T23:59:59'])
        self.assertEqual(items[1].url, 'https://twitter.com/Alice/status/3')
        self.assertEqual(items[1].metadata['engagement']['likes'], 12)
        self.assertEqual(items[1].content, 'see https://example.org/story')
        self.assertEqual(self.row['status'], 'success')

    def test_retry_same_cursor_counts_attempts_and_raw_items(self):
        items = self.pull([profile(), page(tweet('a'), cursor='next'), requests.ReadTimeout(),
                           response(503, retry_after='7'), page(tweet('a'), tweet('b'))])
        self.assertEqual([i.content for i in items], ['a', 'b'])
        self.assertEqual(len(self.sent), 5)
        self.assertEqual(len({r.url for r in self.sent[2:]}), 1)
        self.assertIn('cursor=next', self.sent[2].url)
        self.sleep.assert_any_call(7)
        self.assertEqual(self.row['recovered_pages'], 1)
        self.assertEqual(self.g.source_steps['social_twitter'][0]['status'], 'success')
        usage = get_tracker().external_apis['SocialData (Twitter)']
        self.assertEqual((usage['calls'], usage['items'], usage['est_cost_usd']), (5, 3, 0.0008))

    def test_cached_id_and_pin_survive_between_runs(self):
        self.pull([profile(pinned_tweet_ids_str=['77'], description='never cache'), page()])
        self.assertNotIn('never cache', self.cache.read_text())
        self.assertNotIn('test', self.cache.read_text())
        items = self.pull([page(tweet('77', tweet_created_at='2020-01-01T00:00:00Z'), cursor='more'),
                           page(tweet('1'), cursor='older'),
                           page(tweet('2', tweet_created_at='2026-11-19T00:00:00Z'), cursor='unused')],
                          accounts=['@ALICE', 'alice'])
        self.assertEqual([i.content for i in items], ['1'])
        self.assertEqual(len(self.sent), 3)
        self.assertTrue(all('/user/123/tweets-and-replies' in r.url for r in self.sent))
        self.assertEqual(self.row['status'], 'success')

    def test_cache_miss_on_corruption_or_expiry(self):
        self.cache.parent.mkdir()
        for value in ['broken', '[]', '{"alice":{"id":"../bad","checked":1,"pinned":[]}}',
                      '{"alice":{"id":"987","checked":1,"pinned":[]}}']:
            with self.subTest(value=value):
                self.cache.write_text(value)
                self.pull([profile(), page()])
                self.assertTrue(self.sent[0].url.endswith('/user/alice'))
                self.assertEqual(json.loads(self.cache.read_text())['alice']['id'], '123')

    def test_stale_timeline_refreshes_profile_once_and_replaces_cached_id(self):
        for stale in [response(404), response(403),
                      page(tweet('wrong', user={'screen_name': 'Renamed'})),
                      page(tweet('wrong', user={'screen_name': 'Renamed', 'id_str': '123'}))]:
            with self.subTest(stale=stale):
                self.cache.unlink(missing_ok=True)
                self.pull([profile(), page()])
                items = self.pull([stale, profile(id_str='456'), page(tweet('new'))])
                self.assertEqual([i.content for i in items], ['new'])
                self.assertEqual(len(self.sent), 3)
                self.assertIn('/user/456/tweets-and-replies', self.sent[2].url)
                self.assertEqual(json.loads(self.cache.read_text())['alice']['id'], '456')

    def test_unavailable_accounts_are_neither_cached_nor_searched(self):
        def send(req, **kwargs):
            if req.url.endswith('/user/gone'):
                return response(404)
            return profile('private', protected=True)
        self.pull(send, accounts=['gone', 'private'])
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.row['unavailable_accounts'], {'gone': 'not found', 'private': 'protected'})
        self.assertEqual(json.loads(self.cache.read_text()), {})

    def test_fallback_only_for_unfinished_timeline_and_deduplicates(self):
        def send(req, **kwargs):
            path = urlsplit(req.url).path
            if path == '/twitter/user/bob':
                return profile('bob', id_str='456')
            if path == '/twitter/user/alice':
                return profile()
            if path == '/twitter/user/456/tweets-and-replies':
                return page(tweet('bob-post', user={'screen_name': 'Bob'}))
            if path == '/twitter/user/123/tweets-and-replies':
                return response(500) if 'cursor=' in req.url else page(tweet('1'), cursor='more')
            return page(tweet('1'), tweet('2'))
        items = self.pull(send, accounts=['alice', 'bob'])
        self.assertCountEqual([i.content for i in items], ['1', '2', 'bob-post'])
        self.assertEqual(len(self.sent), 8)
        self.assertIn('/search?query=from%3Aalice', self.sent[-1].url)
        self.assertEqual(self.row['status'], 'success')
        self.assertEqual(self.row['socialdata_accounts'], {'alice': 'recovered by search'})

    def test_shared_limit_preserves_posts_and_bounds_retries(self):
        items = self.pull([profile(), page(tweet('1'), cursor='more'), response(500)], budget=3)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual([i.content for i in items], ['1'])
        self.assertEqual(self.row['status'], 'partial')
        self.assertIn('request limit reached', self.row['socialdata_accounts']['alice'])

    def test_repeated_cursor_and_incomplete_search_leave_partial_status(self):
        items = self.pull([profile(), page(tweet('1'), cursor='same'), page(tweet('1'), cursor='same'),
                           page(tweet('2'), cursor='repeat'), page(tweet('2'), cursor='repeat')])
        self.assertEqual([i.content for i in items], ['1', '2'])
        self.assertEqual(self.row['status'], 'partial')
        self.assertIn('repeated cursor', self.row['socialdata_accounts']['alice'])

    def test_timeline_page_cap_triggers_search(self):
        pages = [page(tweet('1'), cursor=str(i)) for i in range(20)]
        items = self.pull([profile(), *pages, page(tweet('2'))])
        self.assertEqual([i.content for i in items], ['1', '2'])
        self.assertIn('/search?', self.sent[-1].url)
        self.assertEqual(self.row['status'], 'success')

    def test_mismatched_profile_is_not_cached_and_search_failure_is_reported(self):
        self.pull([profile('bob'), *[requests.ReadTimeout()] * 3])
        self.assertEqual(json.loads(self.cache.read_text()), {})
        self.assertEqual(self.row['status'], 'failed')
        self.assertIn('profile identity mismatch', self.row['socialdata_accounts']['alice'])
        self.assertIn('read timeout', self.row['socialdata_accounts']['alice'])

    def test_terminal_errors_are_bounded_and_secret_safe(self):
        for status, delay in [(401, None), (402, None), (403, None), (429, '3600')]:
            with self.subTest(status=status):
                self.pull([response(status, retry_after=delay)])
                self.assertEqual(len(self.sent), 1)
                self.assertEqual(self.row['status'], 'failed')
                self.assertIn(f'HTTP {status}', self.row['socialdata_accounts']['alice'])
                self.assertNotIn('private-marker', str(self.row))

    def test_disabled_or_missing_key_never_contacts_provider(self):
        for options in [{'key': ''}, {'budget': 0}]:
            self.pull([], **options)
            self.assertFalse(self.sent)
            self.assertEqual(self.row['status'], 'skipped')
