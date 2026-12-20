"""Offline regression tests for a late run after the first RSS page rolls over."""
import asyncio
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

from agents.base import FeedSpec
from agents.gatherers import news_gatherer as news


def page(*posts):
    items = ''.join(
        f'<item><title>{title}</title><link>https://the-decoder.com/{title}/</link>'
        f'<pubDate>{timestamp} GMT</pubDate></item>'
        for title, timestamp in posts
    )
    xml = f'<rss version="2.0"><channel><title>The Decoder</title>{items}</channel></rss>'
    return Mock(content=xml.encode(), headers={'content-type': 'application/rss+xml'})


class DecoderPaginationTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.g = news.NewsGatherer(data_dir=temp, target_date='2026-12-20')
        self.g.feed_specs = [s for s in self.g.feed_specs if s.url == news.DECODER_FEED]
        self.assertEqual(len(self.g.feed_specs), 1)
        self.get = self.enterContext(patch.object(self.g.feed_session, 'get'))

    def collect(self, *pages):
        self.get.side_effect = pages
        articles = asyncio.run(self.g._collect_rss())
        self.step, = self.g.source_steps['news']
        self.assertEqual(self.step['items'], len(articles))
        return articles

    def test_newer_first_page_overlap_and_eastern_midnights(self):
        late = ('late', '20 Dec 2026 04:59:59')
        articles = self.collect(
            page(('new', '20 Dec 2026 05:00:00')),
            page(late, ('undated', ''), ('start', '19 Dec 2026 05:00:00')),
            page(late, ('old', '19 Dec 2026 04:59:59'), ('middle', '19 Dec 2026 12:00:00')),
        )
        self.assertEqual([a.title for a in articles], ['late', 'start', 'middle'])
        self.assertEqual(articles[0].published, '2026-12-19T23:59:59')
        self.assertEqual({a.metadata['feed_url'] for a in articles}, {news.DECODER_FEED})
        self.assertEqual([c.args[0] for c in self.get.call_args_list], [
            news.DECODER_FEED, news.DECODER_FEED + '?paged=2', news.DECODER_FEED + '?paged=3',
        ])
        self.assertEqual(self.step['status'], 'success')
        self.assertIsNone(self.g.get_degradation())

    def test_old_first_page_needs_no_second_request(self):
        self.assertEqual(self.collect(page(('old', '18 Dec 2026 12:00:00'))), [])
        self.get.assert_called_once()
        self.assertEqual(self.step['status'], 'success')

    def test_direct_route_and_empty_last_page(self):
        with patch.object(news, 'get_with_retry', side_effect=[
            news.read_feed(page(('post', '19 Dec 2026 12:00:00'))), news.read_feed(page()),
        ]) as direct:
            items = self.g._fetch_feed(FeedSpec(news.DECODER_FEED, use_proxy=False))
        self.assertEqual(len(items), 1)
        self.assertEqual(direct.call_count, 2)
        for call in direct.call_args_list:
            self.assertIs(call.kwargs['session'], self.g.direct_session)
        self.get.assert_not_called()
        self.assertIsNone(self.g.get_degradation())

    def test_repeated_page_marks_partial_and_keeps_articles(self):
        first = page(('post', '19 Dec 2026 12:00:00'))
        self.assertEqual(len(self.collect(first, first)), 1)
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(self.step['status'], 'partial')
        self.assertIn('no new dated links', self.g.get_degradation())

    def test_page_limit_marks_partial(self):
        with patch.object(news, 'DECODER_MAX_PAGES', 2):
            items = self.collect(page(('a', '19 Dec 2026 12:00:00')),
                                 page(('b', '19 Dec 2026 11:00:00')))
        self.assertEqual(len(items), 2)
        self.assertEqual(self.get.call_count, 2)
        self.assertIn('2-page limit', self.g.get_degradation())

    def test_html_on_next_page_keeps_first_page_and_reports_partial(self):
        html = Mock(content=b'<html>challenge</html>', headers={'content-type': 'text/html'})
        items = self.collect(page(('post', '19 Dec 2026 12:00:00')), html)
        self.assertEqual(len(items), 1)
        self.assertEqual(self.step['status'], 'partial')
        self.assertIn('page 2 failed', self.g.get_degradation())

    def test_invalid_date_on_next_page_does_not_discard_valid_posts(self):
        items = self.collect(
            page(('post', '19 Dec 2026 12:00:00')),
            page(('invalid', '0001-01-01T00:00:00Z'), ('old', '18 Dec 2026 12:00:00')),
        )
        self.assertEqual([a.title for a in items], ['post'])
        self.assertEqual(self.step['status'], 'success')

    def test_first_page_failure_still_fails_feed(self):
        self.assertEqual(self.collect(requests.Timeout()), [])
        self.assertEqual(self.step['status'], 'failed')

    def test_other_feeds_are_single_page(self):
        self.get.return_value = page(('post', '19 Dec 2026 12:00:00'))
        self.assertEqual(len(self.g._fetch_feed('https://example.org/feed/')), 1)
        self.get.assert_called_once()
