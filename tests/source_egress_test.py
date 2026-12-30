"""Inspect the final HTTP adapter routes through the production entry points."""
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from admin_service import balances
from admin_service.store import AdminStore
from agents.gatherers import reddit_gatherer, social_gatherer, rss_pagination as rss
from agents.gatherers.arxiv_oai import ArxivOAIHarvester, OAI_BASE_URL
from agents.gatherers.news_gatherer import NewsGatherer
from agents.gatherers.research_gatherer import ResearchGatherer
from scripts import source_egress

PROXY = 'socks5h://mullvad.invalid:1080'
CONFIG = str(Path(__file__).resolve().parents[1] / 'config')
EMPTY_RSS = b'<rss version="2.0"><channel><title>Quiet</title></channel></rss>'


def response(status=200, body=None):
    result = requests.Response()
    result.status_code = status
    result.url = 'https://example.org/'
    result._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return result


class SourceEgressTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'HTTPS_PROXY': PROXY, 'ALL_PROXY': PROXY, 'PIPELINE_PROXY_URL': PROXY,
            'NO_PROXY': 'api.scrapecreators.com,api.socialdata.tools',
        }, clear=True))
        self.enterContext(patch.object(source_egress.time, 'sleep'))
        self.send = self.enterContext(patch.object(requests.adapters.HTTPAdapter, 'send'))
        temp = self.enterContext(TemporaryDirectory())
        self.args = dict(config_dir=CONFIG, data_dir=temp, target_date='2026-11-21')

    def routes(self):
        return [c.kwargs['proxies'].get('https') for c in self.send.call_args_list]

    def test_twitter_retries_same_page_then_starts_next_page_direct(self):
        client = social_gatherer.SocialDataClient('test')
        self.send.side_effect = [
            response(503), requests.ReadTimeout(), response(body={'tweets': []}), response(body={'tweets': []}),
        ]
        client._get('search', {'cursor': 'same'}, 'page 2')
        client._get('search', {'cursor': 'next'}, 'page 3')
        self.assertEqual(self.routes(), [None, PROXY, PROXY, None])
        calls = self.send.call_args_list
        self.assertEqual([c.kwargs['timeout'] for c in calls], [(10, 60)] * 4)
        self.assertEqual(len({c.args[0].url for c in calls[:3]}), 1)
        self.assertEqual(client.calls, 4)

    def test_exact_host_and_global_exclusions_keep_all_twitter_attempts_direct(self):
        client = social_gatherer.SocialDataClient("test")
        for excluded, retry in [('other.test, API.SOCIALDATA.TOOLS.', None), ('*', None),
                                ('socialdata.tools', PROXY)]:
            with self.subTest(excluded=excluded), patch.dict(os.environ, {'PIPELINE_NO_FALLBACK_HOSTS': excluded}):
                self.send.reset_mock()
                self.send.side_effect = [response(503), response(503), response(body={'tweets': []})]
                client._get('search', {}, 'page 1')
                self.assertEqual(self.routes(), [None, retry, retry])

    def test_scrapecreators_budget_and_explicit_primary(self):
        primary = 'http://vendor-proxy.invalid'
        self.enterContext(patch.object(reddit_gatherer, 'SCRAPECREATORS_PROXY_URL', primary))
        for excluded, retry in [('', PROXY), ('api.scrapecreators.com', primary), ('*', primary)]:
            with self.subTest(excluded=excluded), patch.dict(os.environ, {'PIPELINE_NO_FALLBACK_HOSTS': excluded}):
                self.send.reset_mock()
                self.send.side_effect = [response(503), response(503)]
                g = reddit_gatherer.RedditGatherer(**self.args)
                g.credit_budget = 2
                with g._make_session() as session:
                    self.assertIsNone(g._api_get(session, '/v1/reddit/subreddit', {}))
                self.assertEqual(self.routes(), [primary, retry])
                self.assertEqual(g._calls_made, 2)

    def test_direct_feeds_retry_invalid_html_then_accept_quiet_rss(self):
        news = NewsGatherer(**self.args)
        research = ResearchGatherer(**self.args)
        for specs, fetch, host in [
            (news.feed_specs, news._fetch_feed, 'feeds.feedburner.com'),
            (research.research_feed_specs, research._fetch_research_feed, 'bair.berkeley.edu'),
        ]:
            feed = next(s for s in specs if urlsplit(s.url).hostname == host)
            self.send.reset_mock()
            self.send.side_effect = [response(200, b'<html>challenge</html>'), response(200, EMPTY_RSS)]
            self.assertEqual(fetch(feed, raise_errors=True), [])
            self.assertEqual(self.routes(), [None, PROXY])
            self.send.reset_mock()
            self.send.side_effect = [response(202, b''), response(503)]
            with self.assertRaises(requests.HTTPError):
                fetch(feed, raise_errors=True)
            self.assertEqual(self.routes(), [None, PROXY])

    def test_ai_news_retries_html_then_pages_from_direct_in_eastern_time(self):
        news = NewsGatherer(**self.args)
        spec, = [s for s in news.feed_specs if s.url == rss.AI_NEWS_FEED]
        self.assertIs(spec.use_proxy, False)

        def post(slug, date):
            return {
                'link': rss.AI_NEWS_SITE + 'news/' + slug + '/',
                'date_gmt': date,
                'title': {'rendered': 'R&#038;D update'},
                'excerpt': {'rendered': '<p>A &amp; B</p>'},
            }

        late = post('late', '2026-11-21T04:59:59')
        self.send.side_effect = [
            response(200, b'<html>home page</html>'),
            response(body=[post('new', '2026-11-21T05:00:00'), late]),
            response(body=[late, post('old', '2026-11-20T04:59:59')]),
        ]
        items = news._fetch_feed(spec, raise_errors=True)
        self.assertEqual(self.routes(), [None, PROXY, None])
        self.assertEqual([c.args[0].url for c in self.send.call_args_list],
                         [spec.url, spec.url, spec.url + '&page=2'])
        article, = items
        self.assertEqual(article.url, late['link'])
        self.assertEqual(article.source, 'AI News')
        self.assertEqual(article.title, 'R&D update')
        self.assertEqual(article.content, 'A & B')
        self.assertEqual(article.published, '2026-11-20T23:59:59')
        self.assertIsNone(news.get_degradation())

    def test_ai_news_rejects_error_objects_and_stops_at_last_page(self):
        news = NewsGatherer(**self.args)
        spec, = [s for s in news.feed_specs if s.url == rss.AI_NEWS_FEED]
        self.send.return_value = response(body={'message': 'invalid request'})
        with self.assertRaises(source_egress.InvalidFeed):
            news._fetch_feed(spec, raise_errors=True)
        self.assertEqual(self.routes(), [None, PROXY])
        self.send.reset_mock()
        self.send.return_value = response(body=[{
            'link': rss.AI_NEWS_SITE + 'news/story/', 'date_gmt': '2026-11-20T12:00:00',
            'title': {'rendered': 'Story'}, 'excerpt': {'rendered': 'Text'},
        }])
        self.send.return_value.headers['X-WP-TotalPages'] = '1'
        self.assertEqual(len(news._fetch_feed(spec, raise_errors=True)), 1)
        self.assertEqual(self.routes(), [None])
        self.assertIsNone(news.get_degradation())

    def test_venturebeat_retains_articles_and_warns_on_short_window(self):
        news = NewsGatherer(**self.args)
        spec, = [s for s in news.feed_specs if s.url == rss.VENTUREBEAT_FEED]
        self.assertEqual(rss.feed_label(spec.url), 'venturebeat.com')
        self.send.return_value = response(body=b"""
            <rss version="2.0"><channel><title>VentureBeat</title>
            <item><title>Model release</title><link>https://venturebeat.com/technology/model</link>
            <pubDate>Fri, 20 Nov 2026 19:00:00 GMT</pubDate></item></channel></rss>""")
        article, = news._fetch_feed(spec, raise_errors=True)
        self.assertEqual(article.source, 'VentureBeat')
        self.assertEqual(self.routes(), [None])
        self.assertIn('VentureBeat', news.get_degradation())

    def test_trend_syndication_keeps_ai_filter_and_publisher_label(self):
        research = ResearchGatherer(**self.args)
        spec, = [s for s in research.research_feed_specs if s.url == rss.TREND_FEED]
        self.assertEqual(rss.feed_label(spec.url), 'feeds.trendmicro.com')
        self.send.return_value = response(body=b"""
            <rss version="2.0"><channel><title>Research</title>
            <item><title>Malware report</title><link>https://www.trendmicro.com/one</link>
            <pubDate>Fri, 20 Nov 2026 19:00:00 GMT</pubDate></item>
            <item><title>Prompt injection</title><link>https://www.trendmicro.com/two</link>
            <pubDate>Fri, 20 Nov 2026 20:00:00 GMT</pubDate></item></channel></rss>""")
        item, = research._fetch_research_feed(spec, raise_errors=True)
        self.assertEqual(item.title, 'Prompt injection')
        self.assertEqual(self.routes(), [None])

    def test_bluesky_and_only_tested_mastodon_instances_prefer_direct(self):
        g = social_gatherer.SocialGatherer(**self.args)
        self.send.side_effect = [response(503), response(body={'feed': []})]
        self.assertEqual(g._fetch_bluesky_user('a.bsky.social'), [])
        self.assertEqual(self.routes(), [None, PROXY])
        for host, primary in [('mastodon.social', None), ('dair-community.social', None),
                              ('new-instance.example', PROXY)]:
            self.send.reset_mock()
            self.send.side_effect = [response(body={'id': 42}), response(body=[])]
            self.assertEqual(g._fetch_mastodon_user(f'person@{host}'), [])
            self.assertEqual(self.routes(), [primary, primary])

    def test_arxiv_api_retries_switch_routes_and_rss_uses_default(self):
        g = ResearchGatherer(**self.args)
        self.send.side_effect = [response(503), response(200, EMPTY_RSS), response(200, EMPTY_RSS)]
        g._fetch_category_api('cs.AI')
        g._fetch_category_rss('cs.AI')
        self.assertEqual(self.routes(), [None, PROXY, PROXY])
        self.send.reset_mock()
        self.send.side_effect = [response(503), response(200, b'<OAI-PMH/>')]
        harvester = ArxivOAIHarvester(['cs.AI'], sleep=lambda _: None)
        harvester._request_with_retry(OAI_BASE_URL, 'cs')
        self.assertEqual(self.routes(), [None, PROXY])

    def test_admin_balances_recover_and_terminal_auth_does_one_attempt(self):
        for vendor, key in [('socialdata', 'balance_usd'), ('scrapecreators', 'creditCount')]:
            with (TemporaryDirectory() as folder,
                  patch.dict('os.environ', {f'{vendor.upper()}_API_KEY': 'test'}),
                  patch.object(balances, 'VENDORS',
                               [v for v in balances.VENDORS if v.name == vendor])):
                store = AdminStore(Path(folder) / 'admin.sqlite3')
                service = balances.Balances(store, Path(folder))
                self.send.reset_mock()
                self.send.side_effect = [response(503), response(body={key: 25}), response(401)]
                service.read()
                self.assertEqual({}, service._failed)
                service.read()
                self.assertIn('HTTP 401', service._failed[vendor])
                self.assertEqual([25], [row['balance'] for row in store.balance_history(vendor)])
            self.assertEqual(self.routes(), [None, PROXY, None])
