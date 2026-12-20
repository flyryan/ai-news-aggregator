"""Twitter account selection and fallback query bounds on the real account list."""
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agents.gatherers import social_gatherer as social


class TwitterHandleTests(unittest.TestCase):
    def test_invalid_handles_are_skipped_and_case_variants_are_deduplicated(self):
        with self.assertLogs(social.logger, level='WARNING') as logs:
            handles = social.twitter_handles([' @Good_one ', 'good_ONE', 'SebastianRaschka', 'bad-dash'])
        self.assertEqual(handles, ['good_one'])
        self.assertEqual(len(logs.output), 2)
        self.assertEqual(social.twitter_handles([]), [])

    def test_configured_accounts_cold_warm_and_fallback(self):
        config = Path(__file__).resolve().parents[1] / 'config'
        accounts = [l.strip() for l in (config / 'twitter_accounts.txt').read_text().splitlines()
                    if l.strip() and not l.strip().startswith('#')]
        self.assertTrue(all(re.fullmatch(r'@?[a-zA-Z0-9_]{1,15}', h) for h in accounts))
        ids = {h: str(i) for i, h in enumerate(social.twitter_handles(accounts), 1)}
        self.assertTrue(ids)

        def respond(url, **kwargs):
            r = Mock(status_code=200)
            if url.endswith('/tweets-and-replies') or url.endswith('/search'):
                r.json.return_value = {'tweets': []}
            else:
                handle = url.rsplit('/', 1)[-1]
                r.json.return_value = {'screen_name': handle, 'id_str': ids[handle]}
            return r

        with TemporaryDirectory() as temp, patch.dict(os.environ, {
                'SOCIALDATA_API_KEY': 'key', 'SOCIALDATA_MAX_CALLS': '650'}), patch(
                'agents.gatherers.socialdata.routed_get', side_effect=respond) as get:
            for warm in (False, True):
                get.reset_mock()
                g = social.SocialGatherer(config_dir=config, data_dir=temp, target_date='2026-11-15')
                g._collect_twitter()
                self.assertEqual(g.collection_status['twitter']['status'], 'success')
                urls = [call.args[0] for call in get.call_args_list]
                self.assertFalse(any(url.endswith('/search') for url in urls))
                self.assertCountEqual([url.split('/')[-2] for url in urls if url.endswith('/tweets-and-replies')],
                                      ids.values())
                self.assertEqual(len(urls), len(ids) if warm else 2 * len(ids))
            get.reset_mock()
            with patch.object(social.SocialDataClient, 'posts', side_effect=social.SocialDataError('unavailable')):
                g = social.SocialGatherer(config_dir=config, data_dir=temp, target_date='2026-11-15')
                g._collect_twitter()
            queries = [c.kwargs['params']['query'] for c in get.call_args_list]
            self.assertCountEqual([q.split()[0] for q in queries], ['from:' + h for h in ids])
            self.assertTrue(all(q.count('from:') == 1 and len(q) <= 300 for q in queries))
            self.assertEqual(g.collection_status['twitter']['status'], 'success')
