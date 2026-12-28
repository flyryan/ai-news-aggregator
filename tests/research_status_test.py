"""Research status on arXiv holidays, and research feeds that could not be reached.

2026-12-28 published "Partial collection" because arXiv had 0 papers on a Monday,
though every request succeeded and arXiv was observing its December 25 holiday.
The same week both Nature feeds returned 503 for days and nothing said so.

  python3 -m unittest tests.research_status_test -v
"""
import asyncio
import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import requests

from agents.gatherers import research_gatherer as research_mod
from agents.gatherers.research_gatherer import ResearchGatherer
from agents.orchestrator import MainOrchestrator

EMPTY_RSS = b'<?xml version="1.0"?><rss version="2.0"><channel><title>Quiet</title></channel></rss>'
FEEDS = ['https://www.lesswrong.com/feed.xml', 'https://blog-a.example/rss',
         'https://www.nature.com/subjects/machine-learning.rss', 'https://www.nature.com/natmachintell.rss']
HOLIDAY, ORDINARY_MONDAY, SUNDAY = '2026-12-28', '2026-12-21', '2026-12-27'


def _ok():
    resp = Mock()
    resp.content = EMPTY_RSS
    resp.headers = {'content-type': 'application/rss+xml'}
    resp.raise_for_status.return_value = None
    return resp


class ResearchStatusTests(unittest.TestCase):
    def _run(self, day, *, down=(), oai_complete=True, lesswrong=None):
        """Gather against fake transports; return the orchestrator's research row."""
        def get(url, **kwargs):
            if any(d in url for d in down):
                raise requests.exceptions.HTTPError('503 Server Error')
            return _ok()

        harvester = Mock(last_harvest_complete=oai_complete,
                         incomplete_archives=[] if oai_complete else ['cs'])
        harvester.harvest_date.return_value = []
        with TemporaryDirectory() as temp:
            with open(os.path.join(temp, 'research_feeds.txt'), 'w') as f:
                f.write('\n'.join(FEEDS) + '\n')
            g = ResearchGatherer(config_dir=temp, data_dir=temp, target_date=day)
            with patch.object(research_mod.requests, 'get', side_effect=get), \
                    patch.object(research_mod, 'ArxivOAIHarvester', return_value=harvester), \
                    patch.object(g, '_is_current_collection', return_value=True), \
                    patch.object(g, '_execute_lesswrong_graphql', side_effect=lesswrong,
                                 return_value={'data': {'posts': {'results': []}}}):
                items = asyncio.run(g.gather())
            return MainOrchestrator._status_for(SimpleNamespace(gatherers={'research': g}), 'research', items)

    def test_holiday_with_working_fetches_is_success(self):
        row = self._run(HOLIDAY)
        self.assertEqual((row['status'], row['error']), ('success', None))
        self.assertEqual(row['expected_gap'], 'arxiv_holiday')

    def test_holiday_does_not_excuse_an_incomplete_harvest(self):
        row = self._run(HOLIDAY, oai_complete=False)
        self.assertNotEqual(row['status'], 'success')
        self.assertIn('harvest incomplete', row['error'])
        self.assertNotIn('expected_gap', row)

    def test_zero_papers_on_an_ordinary_monday_is_still_flagged(self):
        row = self._run(ORDINARY_MONDAY)
        self.assertNotEqual(row['status'], 'success')
        self.assertIn('arXiv returned 0 papers', row['error'])

    def test_unreachable_feeds_are_listed_without_marking_research_partial(self):
        row = self._run(SUNDAY, down=['nature.com'])
        self.assertEqual((row['status'], row['error']), ('success', None))
        self.assertEqual(row['notes'], ["Couldn't reach 2 of 4 research feeds: nature.com (2 feeds)."])

    def test_lesswrong_failure_is_listed(self):
        row = self._run(SUNDAY, lesswrong=requests.exceptions.ConnectTimeout('x'))
        self.assertEqual(row['notes'], ["Couldn't reach 1 of 4 research feeds: LessWrong."])

    def test_every_feed_down_is_a_failure_and_not_also_a_note(self):
        row = self._run(SUNDAY, down=['http'], lesswrong=requests.exceptions.ConnectTimeout('x'))
        self.assertEqual(row['status'], 'failed')
        self.assertNotIn('notes', row)

    def test_all_feeds_reachable_adds_nothing(self):
        self.assertEqual(self._run(SUNDAY), {'status': 'success', 'count': 0, 'error': None})


if __name__ == '__main__':
    unittest.main()
