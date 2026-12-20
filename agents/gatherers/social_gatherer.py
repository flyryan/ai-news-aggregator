"""
Social Gatherer - Collects posts from Twitter, Bluesky, and Mastodon.

Twitter uses SocialData (paid).
Bluesky and Mastodon use their free public APIs.
"""

import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta
from threading import Lock
from typing import List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

from scripts.source_egress import get_with_retry

from ..base import BaseGatherer, CollectedItem
from .socialdata import (
    DEFAULT_MAX_CALLS, EASTERN, SearchUnavailable, SocialDataClient, SocialDataError, UnavailableAccount,
)

logger = logging.getLogger(__name__)

DIRECT_MASTODON_HOSTS = {'mastodon.social', 'dair-community.social'}

# Keep batches small enough to recover individual timelines if search fails.
TWITTER_QUERY_MAX_CHARS = 300
TWITTER_TIMELINE_TIME_LIMIT = 20 * 60

# A Twitter handle is 1-15 letters, digits or underscores. Anything else can
# never match a `from:` clause, so it only spends query length.
_TWITTER_HANDLE_RE = re.compile(r'[A-Za-z0-9_]{1,15}')


def build_twitter_queries(
    usernames: List[str],
    since_time: int,
    until_time: int,
    max_chars: int = TWITTER_QUERY_MAX_CHARS,
) -> List[str]:
    """Pack `from:` clauses into as few search queries as fit under `max_chars`.

    Each query is `(from:a OR from:b ...) since_time:T until_time:T`. Invalid handles are
    dropped with a warning rather than sent, since they cannot match anything.
    """
    suffix = f" since_time:{since_time} until_time:{until_time}"
    queries: List[str] = []
    clauses: List[str] = []
    seen_handles = set()

    def render(parts: List[str]) -> str:
        return f"({' OR '.join(parts)}){suffix}"

    for raw in usernames:
        handle = raw.strip().lstrip('@')
        if not _TWITTER_HANDLE_RE.fullmatch(handle):
            logger.warning(
                "Skipping invalid Twitter handle %r in twitter_accounts.txt "
                "(handles are 1-15 letters, digits or underscores)", raw
            )
            continue
        if handle.lower() in seen_handles:
            continue
        seen_handles.add(handle.lower())
        clause = f"from:{handle}"
        if clauses and len(render(clauses + [clause])) > max_chars:
            queries.append(render(clauses))
            clauses = []
        clauses.append(clause)
    if clauses:
        queries.append(render(clauses))
    return queries


class SocialGatherer(BaseGatherer):
    """Gathers posts from Twitter, Bluesky, and Mastodon."""

    def __init__(
        self,
        config_dir: str = './config',
        data_dir: str = './data',
        lookback_hours: int = 24,
        target_date: Optional[str] = None
    ):
        super().__init__(config_dir, data_dir, lookback_hours, target_date)

        # Load configured accounts
        self.twitter_users = self.load_config_list('twitter_accounts.txt')
        self.bluesky_handles = self.load_config_list('bluesky_accounts.txt')
        self.mastodon_accounts = self.load_config_list('mastodon_accounts.txt')

        # Track collection status per platform
        self.collection_status: Dict[str, Dict[str, Any]] = {
            'twitter': {'status': 'pending', 'count': 0, 'error': None},
            'bluesky': {'status': 'pending', 'count': 0, 'error': None},
            'mastodon': {'status': 'pending', 'count': 0, 'error': None},
        }

        self._recovery_lock = Lock()
        self._timeline_deadline = None
        self._socialdata = None
        key = os.getenv('SOCIALDATA_API_KEY', '').strip()
        if key:
            try:
                max_calls = int(os.getenv('SOCIALDATA_MAX_CALLS') or DEFAULT_MAX_CALLS)
            except ValueError:
                logger.warning("Invalid SOCIALDATA_MAX_CALLS; disabling SocialData for this run")
                max_calls = 0
            if max_calls > 0:
                self._socialdata = SocialDataClient(key, max_calls)

        logger.info(f"Loaded {len(self.twitter_users)} Twitter, {len(self.bluesky_handles)} Bluesky, {len(self.mastodon_accounts)} Mastodon accounts")

    # Social status is reported per platform (`collection_status`), which already
    # knows the difference between a dead platform and a quiet one, so per-step
    # inference is not needed here.
    derive_failures_from_steps = False

    @property
    def category(self) -> str:
        return 'social'

    def _enabled_platforms(self) -> List[str]:
        return [p for p, row in self.collection_status.items() if row.get('status') != 'skipped']

    def _note_platform_failures(self) -> None:
        """Surface every failed platform as a source-level degradation.

        Before 2026-11-15 the `social` row ignored its platforms entirely: Twitter,
        Bluesky and Mastodon all failed behind a dead proxy and the source still
        published as `success, count 0`.
        """
        for platform, row in self.collection_status.items():
            if row.get('status') == 'failed':
                self.note_degradation(f"{platform} failed: {row.get('error') or 'unknown error'}")

    def degraded_status(self, item_count: int) -> str:
        """Failed only when every enabled platform failed; otherwise partial.

        One dead platform beside healthy ones (even quiet, 0-post ones) is a
        thinner report, not a missing source.
        """
        enabled = self._enabled_platforms()
        if not item_count and enabled and all(
            self.collection_status[p].get('status') == 'failed' for p in enabled
        ):
            return 'failed'
        return 'partial'

    async def gather(self) -> List[CollectedItem]:
        """Gather posts from all social platforms."""
        logger.info("Starting social media collection")

        all_items = []
        loop = asyncio.get_event_loop()

        # Mark skipped platforms
        if not self.twitter_users or not self._socialdata:
            self.collection_status['twitter']['status'] = 'skipped'
            self.collection_status['twitter']['error'] = 'SocialData disabled or missing key' if not self._socialdata else 'No accounts configured'
        if not self.bluesky_handles:
            self.collection_status['bluesky']['status'] = 'skipped'
            self.collection_status['bluesky']['error'] = 'No accounts configured'
        if not self.mastodon_accounts:
            self.collection_status['mastodon']['status'] = 'skipped'
            self.collection_status['mastodon']['error'] = 'No accounts configured'

        # Collect from all platforms in parallel
        with ThreadPoolExecutor(max_workers=6) as executor:
            tasks = []

            # Each platform times itself, so the replay can draw three real bars
            # instead of one slab: they run concurrently but finish minutes apart.
            #
            # The key MUST be the `social_`-prefixed one. The orchestrator publishes
            # these rows as `social_twitter` etc. (see `_gather_all`), and
            # `_attach_source_timing` joins timing to collection_status by exact key.
            # Timing the bare platform name instead created three orphan rows the
            # replay generator did not recognise and dropped, while the real rows got
            # no span at all and fell back to the whole gathering phase -- which is
            # why every social bar rendered identically until 2026-08-17.
            def timed(platform, fn):
                def run():
                    with self.time_source(f'social_{platform}'):
                        return fn()
                return run

            # Twitter collection
            if self.twitter_users and self._socialdata:
                tasks.append(loop.run_in_executor(executor, timed('twitter', self._collect_twitter)))

            # Bluesky collection
            if self.bluesky_handles:
                tasks.append(loop.run_in_executor(executor, timed('bluesky', self._collect_bluesky)))

            # Mastodon collection
            if self.mastodon_accounts:
                tasks.append(loop.run_in_executor(executor, timed('mastodon', self._collect_mastodon)))

            if tasks:
                results = await asyncio.gather(*tasks)
                for result in results:
                    all_items.extend(result)

        logger.info(f"Collected {len(all_items)} total social posts")

        # Log collection status summary
        self._log_collection_summary()
        self._note_platform_failures()

        # Save to file
        self.save_to_file(all_items, f'social_{self.target_date}.json')

        return all_items

    def _log_collection_summary(self):
        """Log a summary of collection status for all platforms."""
        logger.info("Social collection summary:")
        for platform, status in self.collection_status.items():
            if status['status'] == 'success':
                logger.info(f"  ✓ {platform.capitalize()}: {status['count']} posts")
            elif status['status'] == 'partial':
                logger.warning(f"  ⚠ {platform.capitalize()}: {status['count']} posts (partial - {status['error']})")
            elif status['status'] == 'failed':
                logger.error(f"  ✗ {platform.capitalize()}: FAILED - {status['error']}")
            elif status['status'] == 'skipped':
                logger.info(f"  - {platform.capitalize()}: skipped ({status['error']})")
            else:
                logger.warning(f"  ? {platform.capitalize()}: unknown status")

    def get_collection_status(self) -> Dict[str, Dict[str, Any]]:
        """Get collection status for all platforms."""
        return self.collection_status

    # ========== TWITTER COLLECTION ==========

    def _collect_twitter(self) -> List[CollectedItem]:
        """Collect authored posts and replies via SocialData."""
        client = self._socialdata
        row = self.collection_status['twitter']
        if not client:
            row.update(status='skipped', error='SocialData disabled or missing key')
            return []

        tweets_by_id = {}
        row.update(status='pending', error=None, recovered_pages=0)
        try:
            self._twitter_search(self.twitter_users, tweets_by_id)
            if row['status'] == 'pending':
                row['status'] = 'success'
        except Exception as exc:
            row.update(status='partial' if tweets_by_id else 'failed', error=type(exc).__name__)
            logger.error("Twitter collection failed: %s", type(exc).__name__)
        row.update(count=len(tweets_by_id), recovered_pages=client.recovered_pages)
        logger.info("Collected %d tweets from Twitter via SocialData (%d calls, %d raw tweets)",
                    len(tweets_by_id), client.calls, client.tweets)
        try:
            from ..cost_tracker import get_tracker
            get_tracker().record_external_api(
                "SocialData (Twitter)", calls=client.calls, items=client.tweets,
                est_cost_usd=round((client.tweets + client.profiles) * 0.0002, 4),
                note=f"{client.profiles} profiles read",
            )
        except Exception as exc:
            logger.debug("Could not record SocialData usage: %s", type(exc).__name__)
        return list(tweets_by_id.values())

    def _save_tweets(self, posts, tweets_by_id):
        for tweet, published in posts:
            item = self._parse_twitter_tweet(tweet, published)
            tweets_by_id.setdefault(item.id, item)

    def _recover_twitter_batch(self, handles, tweets_by_id):
        row = self.collection_status['twitter']
        outcomes = row.setdefault('socialdata_accounts', {})
        with self._recovery_lock:
            if self._timeline_deadline is None:
                self._timeline_deadline = time.monotonic() + TWITTER_TIMELINE_TIME_LIMIT
        unresolved = []
        for handle in handles:
            try:
                if time.monotonic() >= self._timeline_deadline:
                    raise SocialDataError('timeline recovery deadline reached')
                posts = self._socialdata.posts(handle, self.start_time, self.end_time)
                self._save_tweets(posts, tweets_by_id)
                outcomes[handle] = 'recovered'
            except UnavailableAccount as exc:
                row.setdefault('unavailable_accounts', {})[handle] = str(exc)
            except (SocialDataError, ValueError, TypeError, KeyError, AttributeError) as exc:
                reason = str(exc) if isinstance(exc, SocialDataError) else "invalid timeline data"
                outcomes[handle] = reason
                unresolved.append(handle)
                logger.warning("SocialData could not finish @%s: %s", handle, reason)
        if unresolved:
            return f"{len(unresolved)}/{len(handles)} accounts unresolved ({', '.join(unresolved)})"
        with self._recovery_lock:
            row['recovered_batches'] = row.get('recovered_batches', 0) + 1
        return None

    def _twitter_search(self, usernames, tweets_by_id):
        """Search by Eastern report window, including late-evening posts dated tomorrow in UTC."""
        since = int(self.start_time.replace(tzinfo=EASTERN).timestamp())
        until = int((self.end_time + timedelta(microseconds=1)).replace(tzinfo=EASTERN).timestamp())
        chunks = build_twitter_queries(usernames, since, until)

        def fetch_batch(batch):
            number, query = batch
            batch_items = {}
            handles = re.findall(r'from:([a-z0-9_]+)', query.lower())
            error = None
            with self.time_step('social_twitter', f'chunk {number}/{len(chunks)}') as step:
                try:
                    posts = self._socialdata.search(query, set(handles), self.start_time, self.end_time, number)
                    self._save_tweets(posts, batch_items)
                except (SearchUnavailable, ValueError, TypeError, KeyError, AttributeError) as exc:
                    reason = str(exc) if isinstance(exc, SocialDataError) else 'invalid search data'
                    logger.warning("Twitter batch %d: %s; trying account timelines", number, reason)
                    error = self._recover_twitter_batch(handles, batch_items)
                    if error:
                        error = f"{reason}: {error}"
                except SocialDataError as exc:
                    error = str(exc)
                step.items = len(batch_items)
                if error:
                    step.status = 'partial' if step.items else 'failed'
                    logger.error("Twitter batch %d incomplete: %s", number, error)
            return batch_items, error

        failures = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            for items, error in pool.map(fetch_batch, enumerate(chunks, 1)):
                tweets_by_id.update(items)
                if error:
                    failures.append(error)
        if failures:
            reasons = ', '.join(sorted(set(failures)))
            self.collection_status['twitter'].update(
                status='failed' if len(failures) == len(chunks) and not tweets_by_id else 'partial',
                error=f"{len(failures)}/{len(chunks)} search batches incomplete ({reasons})",
            )

    def _parse_twitter_tweet(self, tweet, published):
        tweet_id = str(tweet.get('id_str') or tweet['id'])
        text = tweet.get('full_text') or tweet.get('text')
        if not isinstance(text, str):
            raise SearchUnavailable("missing post text")
        for link in (tweet.get('entities') or {}).get('urls') or []:
            if link.get('url') and link.get('expanded_url'):
                text = text.replace(link['url'], link['expanded_url'])
        author = tweet['user']
        username = author['screen_name']
        return CollectedItem(
            id=self.generate_id('twitter', tweet_id),
            title=text[:100] + '...' if len(text) > 100 else text,
            content=text,
            url=f"https://twitter.com/{username}/status/{tweet_id}",
            author=f"@{username}",
            published=published.isoformat(),
            source='Twitter',
            source_type='twitter',
            tags=[],
            metadata={
                'platform_id': tweet_id,
                'author_display_name': author.get('name') or username,
                'engagement': {
                    'likes': tweet.get('favorite_count') or 0,
                    'retweets': tweet.get('retweet_count') or 0,
                    'replies': tweet.get('reply_count') or 0,
                    'quotes': tweet.get('quote_count') or 0,
                    'views': tweet.get('views_count') or 0,
                }
            },
            keywords=self.extract_keywords(text)
        )

    # ========== BLUESKY COLLECTION ==========

    def _collect_bluesky(self) -> List[CollectedItem]:
        """Collect posts from Bluesky handles."""
        all_posts = []
        failed_handles = 0

        def fetch_timed(handle: str) -> List[CollectedItem]:
            """One handle, timed as its own replay step (inside the worker)."""
            with self.time_step('social_bluesky', handle) as step:
                posts = self._fetch_bluesky_user(handle)
                step.items = len(posts)
                return posts

        with ThreadPoolExecutor(max_workers=5) as executor:
            future_to_handle = {
                executor.submit(fetch_timed, handle): handle
                for handle in self.bluesky_handles
            }

            for future in as_completed(future_to_handle):
                try:
                    posts = future.result()
                    all_posts.extend(posts)
                except Exception as e:
                    failed_handles += 1
                    logger.error(f"Bluesky collection error: {e}")

        # Track status
        if failed_handles == len(self.bluesky_handles):
            self.collection_status['bluesky']['status'] = 'failed'
            self.collection_status['bluesky']['error'] = f"All {failed_handles} handles failed"
        elif failed_handles > 0:
            self.collection_status['bluesky']['status'] = 'partial'
            self.collection_status['bluesky']['error'] = f"{failed_handles}/{len(self.bluesky_handles)} handles failed"
            self.collection_status['bluesky']['count'] = len(all_posts)
        else:
            self.collection_status['bluesky']['status'] = 'success'
            self.collection_status['bluesky']['count'] = len(all_posts)

        logger.info(f"Collected {len(all_posts)} posts from Bluesky")
        return all_posts

    def _fetch_bluesky_user(self, handle: str) -> List[CollectedItem]:
        """Fetch posts from a Bluesky user."""
        posts = []
        base_url = "https://public.api.bsky.app/xrpc"

        try:
            if not handle.endswith('.bsky.social') and '.' not in handle:
                handle = f"{handle}.bsky.social"

            logger.info(f"Fetching Bluesky posts for @{handle}")

            response = get_with_retry(
                f"{base_url}/app.bsky.feed.getAuthorFeed",
                params={'actor': handle, 'limit': 30},
                timeout=30
            )
            response.raise_for_status()
            data = response.json()

            for item in data.get('feed', []):
                try:
                    post_data = item.get('post', {})
                    record = post_data.get('record', {})
                    author = post_data.get('author', {})

                    # Parse date
                    created_at = record.get('createdAt', '')
                    try:
                        pub_date = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
                        if pub_date.tzinfo:
                            pub_date = pub_date.replace(tzinfo=None)
                    except:
                        pub_date = datetime.now()

                    if not self.is_in_date_range(pub_date):
                        continue

                    uri = post_data.get('uri', '')
                    rkey = uri.split('/')[-1] if uri else ''
                    author_handle = author.get('handle', handle)
                    web_url = f"https://bsky.app/profile/{author_handle}/post/{rkey}"
                    text = record.get('text', '')

                    post = CollectedItem(
                        id=self.generate_id('bluesky', uri),
                        title=text[:100] + '...' if len(text) > 100 else text,
                        content=text,
                        url=web_url,
                        author=f"@{author_handle}",
                        published=pub_date.isoformat(),
                        source='Bluesky',
                        source_type='bluesky',
                        tags=[],
                        metadata={
                            'platform_id': uri,
                            'author_display_name': author.get('displayName', author_handle),
                            'engagement': {
                                'likes': post_data.get('likeCount', 0),
                                'reposts': post_data.get('repostCount', 0),
                                'replies': post_data.get('replyCount', 0),
                                'quotes': post_data.get('quoteCount', 0)
                            }
                        },
                        keywords=self.extract_keywords(text)
                    )

                    posts.append(post)

                except Exception as e:
                    logger.error(f"Error processing Bluesky post: {e}")

        except Exception as e:
            # Re-raised, not swallowed. `_collect_bluesky` already counts failed
            # handles off `future.result()`, but this handler used to absorb every
            # transport error, so that counter could never fire and the platform
            # reported a clean `success` no matter how many handles were dead.
            # It also left the replay drawing a green bar over a failed unit --
            # a step marked `failed` inside a row marked `success` contradicts
            # itself on screen.
            #
            # Nothing is lost by raising: this is a single unpaginated request, so
            # `posts` is necessarily empty on this path. The inner per-post handler
            # above still swallows, because one unparseable post should not
            # discard the handle's other 29.
            logger.error(f"Error fetching Bluesky @{handle}: {e}")
            raise

        return posts

    # ========== MASTODON COLLECTION ==========

    def _collect_mastodon(self) -> List[CollectedItem]:
        """Collect posts from Mastodon accounts."""
        all_posts = []
        failed_accounts = 0

        def fetch_timed(account: str) -> List[CollectedItem]:
            """One account, timed as its own replay step (inside the worker)."""
            with self.time_step('social_mastodon', account) as step:
                posts = self._fetch_mastodon_user(account)
                step.items = len(posts)
                return posts

        with ThreadPoolExecutor(max_workers=5) as executor:
            future_to_account = {
                executor.submit(fetch_timed, account): account
                for account in self.mastodon_accounts
            }

            for future in as_completed(future_to_account):
                try:
                    posts = future.result()
                    all_posts.extend(posts)
                except Exception as e:
                    failed_accounts += 1
                    logger.error(f"Mastodon collection error: {e}")

        # Track status
        if failed_accounts == len(self.mastodon_accounts):
            self.collection_status['mastodon']['status'] = 'failed'
            self.collection_status['mastodon']['error'] = f"All {failed_accounts} accounts failed"
        elif failed_accounts > 0:
            self.collection_status['mastodon']['status'] = 'partial'
            self.collection_status['mastodon']['error'] = f"{failed_accounts}/{len(self.mastodon_accounts)} accounts failed"
            self.collection_status['mastodon']['count'] = len(all_posts)
        else:
            self.collection_status['mastodon']['status'] = 'success'
            self.collection_status['mastodon']['count'] = len(all_posts)

        logger.info(f"Collected {len(all_posts)} posts from Mastodon")
        return all_posts

    def _fetch_mastodon_user(self, account_spec: str) -> List[CollectedItem]:
        """Fetch posts from a Mastodon user."""
        posts = []

        try:
            # Parse account spec (username@instance)
            if '@' not in account_spec:
                logger.warning(f"Invalid Mastodon format: {account_spec}")
                return []

            parts = account_spec.split('@')
            if len(parts) == 2:
                username, instance = parts
            elif len(parts) == 3 and parts[0] == '':
                username, instance = parts[1], parts[2]
            else:
                logger.warning(f"Invalid Mastodon format: {account_spec}")
                return []

            logger.info(f"Fetching Mastodon posts for @{username}@{instance}")

            # Look up account ID
            lookup_url = f"https://{instance}/api/v1/accounts/lookup"
            get = get_with_retry if instance.lower() in DIRECT_MASTODON_HOSTS else requests.get
            response = get(lookup_url, params={'acct': username}, timeout=30)
            response.raise_for_status()
            account_data = response.json()
            account_id = account_data.get('id')

            if not account_id:
                return []

            # Get statuses
            statuses_url = f"https://{instance}/api/v1/accounts/{account_id}/statuses"
            response = get(
                statuses_url,
                params={'limit': 40, 'exclude_replies': False, 'exclude_reblogs': True},
                timeout=30
            )
            response.raise_for_status()
            statuses = response.json()

            for status in statuses:
                try:
                    created_at = status.get('created_at', '')
                    try:
                        pub_date = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
                        if pub_date.tzinfo:
                            pub_date = pub_date.replace(tzinfo=None)
                    except:
                        pub_date = datetime.now()

                    if not self.is_in_date_range(pub_date):
                        continue

                    # Strip HTML from content
                    content_html = status.get('content', '')
                    content_text = re.sub(r'<[^>]+>', '', content_html)
                    content_text = content_text.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&quot;', '"')

                    account = status.get('account', {})

                    post = CollectedItem(
                        id=self.generate_id('mastodon', status.get('id', '')),
                        title=content_text[:100] + '...' if len(content_text) > 100 else content_text,
                        content=content_text,
                        url=status.get('url', ''),
                        author=f"@{account.get('username', '')}@{instance}",
                        published=pub_date.isoformat(),
                        source=f"Mastodon ({instance})",
                        source_type='mastodon',
                        tags=[],
                        metadata={
                            'platform_id': status.get('id', ''),
                            'instance': instance,
                            'author_display_name': account.get('display_name', account.get('username', '')),
                            'engagement': {
                                'favourites': status.get('favourites_count', 0),
                                'reblogs': status.get('reblogs_count', 0),
                                'replies': status.get('replies_count', 0)
                            }
                        },
                        keywords=self.extract_keywords(content_text)
                    )

                    posts.append(post)

                except Exception as e:
                    logger.error(f"Error processing Mastodon status: {e}")

        except Exception as e:
            # Re-raised for the same reason as the Bluesky handler above: this
            # absorbed every transport error, so `failed_accounts` never fired and
            # a dead instance still reported `success`. Both requests here (account
            # lookup, then the timeline) precede the post loop, so `posts` is empty
            # on this path and raising discards nothing.
            logger.error(f"Error fetching Mastodon @{account_spec}: {e}")
            raise

        return posts

    def get_urls_from_posts(self) -> List[Dict[str, Any]]:
        """
        Extract URLs from collected posts for link following.

        Returns list of dicts with url, post_url, platform, author.
        """
        # This would be called after gather() to get URLs for the link follower
        # Implementation depends on when this is called in the pipeline
        pass
