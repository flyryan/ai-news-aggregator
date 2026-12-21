"""Offline checks for URL filtering before social link relevance calls."""
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agents.gatherers.link_follower import LinkFollower


class LinkFollowerTests(unittest.IsolatedAsyncioTestCase):
    def test_shopping_hosts_are_excluded_before_deduplication(self):
        follower = LinkFollower()
        links = [
            'https://link.amazon/offer', 'https://amzn.to/book', 'https://a.co/d/book',
            'https://amzn.eu/d/book', 'https://amzn.asia/d/book',
            'https://geni.us/book?tag=author', 'https://Go.GENI.US.:443/shop',
            'https://amazon.com/dp/123', 'https://www.amazon.co.uk/dp/123',
            'https://smile.amazon.com/book', 'https://m.amazon.in/book',
        ]
        self.assertEqual(follower.extract_urls(' '.join(links)), [])
        self.assertEqual(follower.seen_urls, set())

    def test_research_and_unrelated_hostnames_remain_eligible(self):
        links = [
            'https://aws.amazon.com/blogs/machine-learning/',
            'https://docs.aws.amazon.com/bedrock/', 'https://developer.amazon.com/blog/',
            'https://www.amazon.science/publications', 'https://www.aboutamazon.com/news/ai',
            'https://example.org/amazon.com?source=geni.us', 'https://geni.us.example.org/p',
            'https://notgeni.us/p', 'https://data.co/article',
        ]
        self.assertEqual(LinkFollower().extract_urls(' '.join(links)), links)

    async def test_shopping_links_do_not_use_slots_or_trigger_relevance_checks(self):
        follower = LinkFollower()
        follower.should_follow_link = AsyncMock(return_value=False)
        posts = [
            SimpleNamespace(content='https://link.amazon/1 https://geni.us/2 https://example.org/a'),
            SimpleNamespace(content='https://amzn.to/3 https://example.org/a?duplicate=1'),
            SimpleNamespace(content='https://www.amazon.com/dp/4 https://example.org/b'),
            SimpleNamespace(content='https://example.org/c'),
        ]
        with patch.dict(os.environ, {'LINK_FOLLOWER_MAX_URLS': '2'}), self.assertLogs(
            'agents.gatherers.link_follower', level='WARNING'
        ) as logs:
            await follower.process_social_posts(posts, datetime.min, datetime.max)

        calls = follower.should_follow_link.await_args_list
        self.assertEqual([call.args[0] for call in calls], ['https://example.org/a', 'https://example.org/b'])
        self.assertIn('cap (2) reached', logs.output[0])
