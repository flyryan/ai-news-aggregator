"""Offline regression tests for a late run after the first RSS page rolls over."""
import asyncio
import json
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

from agents.base import FeedSpec
from agents.gatherers import news_gatherer as news, rss_pagination as rss
from agents.gatherers.research_gatherer import ResearchGatherer


def page(*posts, base='https://the-decoder.com/', source='The Decoder'):
    items = ''.join(
        f'<item><title>{title}</title><link>{base}{title}/</link>'
        f'<pubDate>{timestamp} GMT</pubDate></item>'
        for title, timestamp in posts
    )
    xml = f'<rss version="2.0"><channel><title>{source}</title>{items}</channel></rss>'
    return Mock(content=xml.encode(), headers={'content-type': 'application/rss+xml'})


class DecoderPaginationTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.g = news.NewsGatherer(data_dir=temp, target_date='2026-12-20')
        self.g.feed_specs = [s for s in self.g.feed_specs if s.url == rss.DECODER_FEED]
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
        self.assertEqual({a.metadata['feed_url'] for a in articles}, {rss.DECODER_FEED})
        self.assertEqual([c.args[0] for c in self.get.call_args_list], [
            rss.DECODER_FEED, rss.DECODER_FEED + '?paged=2', rss.DECODER_FEED + '?paged=3',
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
            items = self.g._fetch_feed(FeedSpec(rss.DECODER_FEED, use_proxy=False))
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
        with patch.object(rss, 'MAX_PAGES', 2):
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


def html(body):
    return Mock(content=body.encode(), headers={'content-type': 'text/html'})


def aws_page(*posts):
    return html(''.join(
        f'<article class="blog-post"><h2><a href="/blogs/machine-learning/{slug}/">'
        f'{slug}</a></h2><time datetime="{date}"></time><span property="author">A</span>'
        '<section property="description">Archive excerpt</section></article>'
        for slug, date in posts
    ))


def verge_page(*posts):
    nodes = [
        dict(resourceType=kind, permalink=f'https://www.theverge.com/tech/{slug}/',
             title=slug, publishedAt=date, dek={'html': 'Summary'}, authors=[{'name': 'A'}])
        for kind, slug, date in posts
    ]
    category = dict(slug='ai-artificial-intelligence', categoryLayoutPosts={'nodes': nodes})
    query = dict(operationName='CategoryLayoutQuery', data={'node': category})
    data = {'props': {'pageProps': {'hydration': {'responses': [query]}}}}
    return html(f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>')


class FeedCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.news = news.NewsGatherer(data_dir=self.temp, target_date='2026-12-20')
        self.research = ResearchGatherer(data_dir=self.temp, target_date='2026-12-20')

    def collect(self, url, *pages):
        if url == rss.CMU_FEED:
            g = self.research
            g.research_feed_specs = [s for s in g.research_feed_specs if s.url == url]
            fetch = patch('agents.gatherers.research_gatherer.requests.get')
            collect = g._collect_research_blogs
        else:
            g = self.news
            g.feed_specs = [s for s in g.feed_specs if s.url == url]
            fetch = patch.object(g.feed_session, 'get')
            collect = g._collect_rss
        with fetch as get:
            get.side_effect = pages
            items = asyncio.run(collect())
        self.urls = [c.args[0] for c in get.call_args_list]
        self.step, = next(iter(g.source_steps.values()))
        self.assertEqual(self.step['items'], len(items))
        self.assertTrue(all(i.metadata['feed_url'] == url for i in items))
        return items

    def test_techcrunch_rollover_and_late_evening_stories(self):
        items = self.collect(
            rss.TECHCRUNCH_FEED, page(('tomorrow', '20 Dec 2026 05:00:00')),
            page(('late', '20 Dec 2026 01:00:00'), ('old', '19 Dec 2026 04:59:59')),
        )
        self.assertEqual(self.urls, [rss.TECHCRUNCH_FEED, rss.TECHCRUNCH_FEED + '?paged=2'])
        self.assertEqual([i.published for i in items], ['2026-12-19T20:00:00'])
        self.assertEqual(self.step['status'], 'success')

    def test_cmu_one_post_per_page(self):
        items = self.collect(
            rss.CMU_FEED, page(('II', '19 Dec 2026 15:13:59')),
            page(('I', '19 Dec 2026 15:02:05')), page(('old', '18 Dec 2026 12:00:00')),
        )
        self.assertEqual([i.title for i in items], ['II', 'I'])
        self.assertEqual(self.urls, [rss.CMU_FEED, rss.CMU_FEED + '?paged=2', rss.CMU_FEED + '?paged=3'])
        self.assertEqual(items[0].source_type, 'research_blog')
        self.assertEqual(self.step['status'], 'success')

    def test_cmu_timeout_keeps_valid_page(self):
        items = self.collect(rss.CMU_FEED, page(('II', '19 Dec 2026 15:13:59')), requests.Timeout())
        self.assertEqual(len(items), 1)
        self.assertEqual(self.step['status'], 'partial')
        self.assertIn('CMU ML', self.research.get_degradation())

    def test_spring_forward_day_for_unpaged_news_and_research(self):
        for cls in (news.NewsGatherer, ResearchGatherer):
            with self.subTest(cls=cls):
                g = cls(data_dir=self.temp, target_date='2026-03-09')
                response = page(
                    ('before', '08 Mar 2026 04:59:59'), ('first', '08 Mar 2026 05:00:00'),
                    ('last', '09 Mar 2026 03:59:59'), ('after', '09 Mar 2026 04:00:00'),
                )
                if cls is ResearchGatherer:
                    with patch('requests.get', return_value=response):
                        items = g._fetch_research_feed('https://example.org/feed/')
                else:
                    with patch.object(g.feed_session, 'get', return_value=response):
                        items = g._fetch_feed('https://example.org/feed/')
                self.assertEqual([i.published for i in items],
                                 ['2026-03-08T00:00:00', '2026-03-08T23:59:59'])

    def test_aws_can_overlap_two_archive_pages_before_older_articles(self):
        items = self.collect(
            rss.AWS_FEED,
            page(('a', '19 Dec 2026 20:00:00'), ('b', '19 Dec 2026 19:00:00'),
                 base=rss.AWS_BLOG, source='AWS'),
            aws_page(('a', '2026-12-19T12:00:00-08:00')),
            aws_page(('b', '2026-12-19T11:00:00-08:00')),
            aws_page(('c', '2026-12-19T10:00:00-08:00'), ('old', '2026-12-18T20:59:59-08:00')),
        )
        self.assertEqual(self.urls, [rss.AWS_FEED, rss.AWS_BLOG,
                                     rss.AWS_BLOG + 'page/2/', rss.AWS_BLOG + 'page/3/'])
        self.assertEqual([i.title for i in items], ['a', 'b', 'c'])
        self.assertEqual(items[-1].published, '2026-12-19T13:00:00')
        self.assertEqual(items[-1].content, 'Archive excerpt')
        self.assertEqual(items[-1].source, 'AWS')
        self.assertEqual(self.step['status'], 'success')

    def test_verge_full_articles_only_and_no_duplicate(self):
        items = self.collect(
            rss.VERGE_FEED, page(('a', '19 Dec 2026 20:00:00'), base='https://www.theverge.com/tech/'),
            verge_page(('post', 'a', '2026-12-19T20:00:00Z'),
                       ('quickPost', 'quick', '2026-12-19T17:00:00Z')),
            verge_page(('post', 'b', '2026-12-19T15:30:00Z'),
                       ('post', 'old', '2026-12-19T04:59:59Z')),
        )
        self.assertEqual(self.urls, [rss.VERGE_FEED, rss.VERGE_AI, rss.VERGE_AI + '/archives/2'])
        self.assertEqual([i.title for i in items], ['a', 'b'])
        self.assertEqual(items[-1].content, 'Summary')
        self.assertEqual(self.step['status'], 'success')

    def test_archive_challenge_keeps_rss_results(self):
        items = self.collect(rss.VERGE_FEED, page(('a', '19 Dec 2026 20:00:00')), html('blocked'))
        self.assertEqual(len(items), 1)
        self.assertEqual(self.step['status'], 'partial')
        self.assertIn('The Verge AI', self.news.get_degradation())

    def test_repeating_archive_is_partial(self):
        repeated = aws_page(('a', '2026-12-19T15:00:00Z'))
        items = self.collect(rss.AWS_FEED, page(('b', '19 Dec 2026 20:00:00')), repeated, repeated)
        self.assertEqual(len(items), 2)
        self.assertEqual(len(self.urls), 3)
        self.assertIn('no new dated links', self.news.get_degradation())
