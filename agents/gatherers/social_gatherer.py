"""
Social Gatherer - Collects posts from Twitter, Bluesky, and Mastodon.

Twitter uses the selected paid data provider.
Bluesky and Mastodon use their free public APIs.
"""

import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from threading import Lock
from typing import List, Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from urllib3.exceptions import InvalidHeader
from urllib3.util.retry import Retry

from scripts.source_egress import TRANSIENT_STATUS, get_with_retry, routed_get

from ..base import BaseGatherer, CollectedItem
from .socialdata import SocialDataError, SocialDataTimelines

logger = logging.getLogger(__name__)

DIRECT_MASTODON_HOSTS = {'mastodon.social', 'dair-community.social'}

# Twitter data provider. Never reuse a key on a different host.
TWITTER_PROVIDER = os.getenv('TWITTER_PROVIDER', 'twitterapi').strip().lower()
TWITTERAPI_IO_KEY = os.getenv('TWITTERAPI_IO_KEY', '')
TWITTERAPI_IO_BASE = "https://api.twitterapi.io"
# TwitterAPI.io rejects an advanced_search query longer than this with HTTP 400
# ("query is too long (523 characters). The maximum length is 512 characters").
# Chunks used to be a fixed 25 accounts; one of them came to 523 characters and
# its 25 accounts were silently missing from every report until 2026-11-15.
TWITTER_QUERY_MAX_CHARS = 512
# Bound the extra paid work when search is unavailable across many batches.
TWITTER_TIMELINE_CALL_LIMIT = 650
TWITTER_TIMELINE_PAGE_LIMIT = 40
TWITTER_TIMELINE_TIME_LIMIT = 20 * 60

# A Twitter handle is 1-15 letters, digits or underscores. Anything else can
# never match a `from:` clause, so it only spends query length.
_TWITTER_HANDLE_RE = re.compile(r'[A-Za-z0-9_]{1,15}')


def _twitter_key() -> str:
    if TWITTER_PROVIDER == 'blipbird':
        return os.getenv('BLIPBIRD_API_KEY', '').strip()
    if TWITTER_PROVIDER == 'twitterapi':
        return TWITTERAPI_IO_KEY
    return ''


def _twitter_get(path: str, **kwargs) -> requests.Response:
    """Send one budgeted Twitter search attempt."""
    base = "https://api.blipbird.com" if TWITTER_PROVIDER == 'blipbird' else TWITTERAPI_IO_BASE
    return routed_get(f"{base}{path}", allow_redirects=False, **kwargs)


def build_twitter_queries(
    usernames: List[str],
    since_date: str,
    until_date: str,
    max_chars: int = TWITTER_QUERY_MAX_CHARS,
) -> List[str]:
    """Pack `from:` clauses into as few search queries as fit under `max_chars`.

    Each query is `(from:a OR from:b ...) since:D until:D`. Invalid handles are
    dropped with a warning rather than sent, since they cannot match anything.
    """
    suffix = f" since:{since_date} until:{until_date}"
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


class TwitterPageError(Exception):
    """A terminal page failure with a reason suitable for the public report."""


class TwitterSearchUnavailable(TwitterPageError):
    """Search exhausted its server-error retries; account timelines may still work."""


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

        # Twitter usage accounting (surfaced in the end-of-run cost summary)
        self._twitter_calls = 0          # search and timeline HTTP attempts, including retries
        self._twitter_tweets_billed = 0  # raw tweets returned (TwitterAPI.io bills per tweet)
        self._twitter_search_rows = 0
        self._twitter_lock = Lock()
        self._timeline_calls = 0
        self._twitter_profiles_read = 0
        self._timeline_deadline = None
        self._socialdata = None
        backup_key = os.getenv('SOCIALDATA_API_KEY', '').strip()
        if backup_key:
            try:
                max_calls = int(os.getenv('SOCIALDATA_MAX_CALLS') or '40')
            except ValueError:
                logger.warning("Invalid SOCIALDATA_MAX_CALLS; disabling SocialData for this run")
                max_calls = 0
            if max_calls > 0:
                self._socialdata = SocialDataTimelines(backup_key, max_calls)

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
        if not self.twitter_users or not _twitter_key():
            self.collection_status['twitter']['status'] = 'skipped'
            self.collection_status['twitter']['error'] = 'No API key' if not _twitter_key() else 'No accounts configured'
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
            if self.twitter_users and _twitter_key():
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
        """Collect tweets from the configured Twitter accounts."""
        if not _twitter_key():
            logger.warning("Twitter provider or matching key not configured - skipping Twitter")
            self.collection_status['twitter']['status'] = 'skipped'
            self.collection_status['twitter']['error'] = 'No API key'
            return []

        all_tweets = []

        try:
            # Use search endpoint for efficiency
            self.collection_status['twitter'].update(status='pending', error=None, recovered_pages=0)
            tweets = self._twitter_search(self.twitter_users)
            all_tweets.extend(tweets)

            self.collection_status['twitter']['count'] = len(all_tweets)
            # Empty results on a clean search are valid. Preserve any failure
            # recorded by pagination, including when earlier pages yielded posts.
            if self.collection_status['twitter']['status'] not in ('failed', 'partial'):
                self.collection_status['twitter']['status'] = 'success'

            logger.info(f"Collected {len(all_tweets)} tweets from Twitter")
        except Exception as e:
            self.collection_status['twitter']['status'] = 'failed'
            self.collection_status['twitter']['error'] = str(e)
            logger.error(f"Twitter collection failed: {e}")

        # Surface Twitter usage + balance in the end-of-run cost summary.
        try:
            from ..cost_tracker import get_tracker
            if self._socialdata and self._socialdata.calls:
                backup = self._socialdata
                get_tracker().record_external_api(
                    "SocialData (Twitter fallback)", calls=backup.calls, items=backup.tweets,
                    est_cost_usd=round((backup.tweets + backup.profiles) * 0.0002, 4),
                    note=f"{backup.profiles} profiles read",
                )
            balance = self._fetch_twitter_balance()
            provider = "Blipbird" if TWITTER_PROVIDER == 'blipbird' else "TwitterAPI.io"
            # Per 1,000 rows, before local filtering. Only search has a different rate.
            search_rate = 0.30 if TWITTER_PROVIDER == 'blipbird' else 0.15
            timeline_rows = self._twitter_tweets_billed - self._twitter_search_rows
            cost = (self._twitter_search_rows * search_rate + timeline_rows * 0.15
                    + self._twitter_profiles_read * 0.18) / 1000
            logger.info(
                f"{provider} usage: {self._twitter_calls} calls, "
                f"{self._twitter_tweets_billed} tweets billed; recharge_credits={balance}"
            )
            get_tracker().record_external_api(
                f"{provider} (Twitter)",
                calls=self._twitter_calls,
                items=self._twitter_tweets_billed,
                balance=balance,
                balance_usd=(balance / 100000) if balance is not None else None,
                est_cost_usd=round(cost, 4),
            )
        except Exception as e:  # never let reporting break collection
            logger.debug(f"Could not record Twitter usage: {e}")

        return all_tweets

    def _fetch_twitter_balance(self) -> Optional[int]:
        """Best-effort TwitterAPI.io recharge-credit balance (free /oapi/my/info endpoint)."""
        # The credit conversion below is specific to TwitterAPI.io.
        if TWITTER_PROVIDER != 'twitterapi' or not TWITTERAPI_IO_KEY:
            return None
        try:
            resp = get_with_retry(
                f"{TWITTERAPI_IO_BASE}/oapi/my/info", retry_status=TRANSIENT_STATUS,
                headers={"X-API-Key": TWITTERAPI_IO_KEY},
                timeout=30,
            )
            if resp.status_code == 200:
                return resp.json().get("recharge_credits")
            logger.warning(f"TwitterAPI.io balance probe returned HTTP {resp.status_code}")
        except Exception as e:
            logger.warning(f"Could not fetch TwitterAPI.io balance: {e}")
        return None

    def _twitter_page(self, params: dict, headers: dict, chunk_number: int, page_number: int,
                      *, path: str = "/twitter/tweet/advanced_search", handle: str = '') -> dict:
        """Fetch one page, reusing its endpoint and cursor for bounded retries."""
        label = f"Twitter batch {chunk_number} page {page_number}"
        if handle:
            label = f"Twitter {path.rsplit('/', 1)[-1]} @{handle} page {page_number}"
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            delay = 2 ** attempt
            error_type = TwitterPageError
            with self._twitter_lock:
                if handle:
                    if (self._timeline_calls >= TWITTER_TIMELINE_CALL_LIMIT
                            or time.monotonic() >= self._timeline_deadline):
                        raise TwitterPageError("account recovery budget exhausted")
                    self._timeline_calls += 1
                self._twitter_calls += 1
            started = time.monotonic()
            try:
                response = _twitter_get(
                    path,
                    params=params, headers=headers, timeout=(10, 60), attempt=attempt,
                )
                response.raise_for_status()
            except requests.HTTPError as exc:
                status = exc.response.status_code
                reason = f"HTTP {status}"
                if status not in TRANSIENT_STATUS:
                    raise TwitterPageError(reason) from exc
                if not handle and (status >= 500 or (status == 408 and self._socialdata)):
                    error_type = TwitterSearchUnavailable
                try:
                    retry_after = Retry().get_retry_after(exc.response)
                except InvalidHeader:
                    retry_after = None
                if retry_after and retry_after > 60:
                    raise TwitterPageError(f"{reason} (Retry-After exceeds 60s)") from exc
                delay = max(delay, retry_after or 0)
            except (requests.Timeout, requests.ConnectionError) as exc:
                if isinstance(exc, requests.ConnectTimeout):
                    reason = 'connect timeout'
                elif isinstance(exc, requests.Timeout):
                    reason = 'read timeout'
                else:
                    reason = 'connection error'
                if self._socialdata and not handle:
                    error_type = TwitterSearchUnavailable
            else:
                data = response.json()
                if not handle and data.get('status') == 'error':
                    raise TwitterPageError("search provider reported an error")
                logger.info("%s completed on attempt %d in %.1fs", label, attempt, time.monotonic() - started)
                if attempt > 1 and not handle:
                    row = self.collection_status['twitter']
                    row['recovered_pages'] = row.get('recovered_pages', 0) + 1
                return data

            if attempt == max_attempts:
                raise error_type(f"{reason} after {attempt} attempts")
            logger.warning("%s: %s; retrying in %ss", label, reason, delay)
            time.sleep(delay)

    def _twitter_account_timeline(self, handle: str, headers: dict, chunk_number: int) -> tuple[list, Optional[str]]:
        """Return in-window posts and any reason we could not cover this account."""
        items = []
        cursors = set()
        try:
            lookup = self._twitter_page({'userName': handle}, headers, chunk_number, 1,
                                        path='/twitter/user/info', handle=handle)
            profile = lookup.get('data') or {}
            reason = None
            if lookup.get('status') == 'error' and lookup.get('msg') == 'user not found':
                reason = 'not found'
            elif lookup.get('status') == 'success':
                if profile.get('protected') is True:
                    reason = 'protected'
                elif profile.get('unavailable') and profile.get('unavailableReason') == 'Suspended':
                    reason = 'suspended'
            if reason:
                logger.info("Twitter profile @%s has no public timeline (%s)", handle, reason)
                with self._twitter_lock:
                    self.collection_status['twitter'].setdefault('unavailable_accounts', {})[handle] = reason
                return items, None
            if lookup.get('status') != 'success' or not profile.get('id'):
                raise TwitterPageError("account lookup failed")
            with self._twitter_lock:
                self._twitter_profiles_read += 1
            params = {'userId': profile['id'], 'includeReplies': 'true', 'includeParentTweet': 'false'}
            pinned = set(profile.get('pinnedTweetIds') or [])
            for page in range(1, TWITTER_TIMELINE_PAGE_LIMIT + 1):
                data = self._twitter_page(params, headers, chunk_number, page,
                                          path='/twitter/user/tweet_timeline', handle=handle)
                # Both the documented top-level shape and the live nested shape occur.
                tweets = data.get('tweets', (data.get('data') or {}).get('tweets'))
                if data.get('status') != 'success' or not isinstance(tweets, list):
                    raise TwitterPageError("invalid account response")
                with self._twitter_lock:
                    self._twitter_tweets_billed += len(tweets)
                dates = []
                for tweet in tweets:
                    author = tweet.get('author') or {}
                    if str(author.get('userName', '')).lower() != handle.lower() or tweet.get('isRetweet'):
                        continue
                    if not tweet.get('id') or not tweet.get('createdAt'):
                        raise TwitterPageError("account post missing ID or timestamp")
                    published = parsedate_to_datetime(tweet['createdAt']).replace(tzinfo=None)
                    if (not tweet.get('isPinned') and tweet['id'] not in pinned
                            and tweet['id'] not in (author.get('pinnedTweetIds') or [])):
                        dates.append(published)
                    if self.is_in_date_range(published):
                        items.append(self._parse_twitter_tweet(tweet))
                # Replies may be grouped with earlier posts out of timestamp order.
                # A whole page of older unpinned posts puts the cursor past the window.
                crossed_start = dates and max(dates) < self.start_time
                if data.get('has_next_page') is False or crossed_start:
                    return items, None
                cursor = data.get('next_cursor')
                if not cursor or cursor in cursors:
                    raise TwitterPageError("missing or repeated account cursor")
                cursors.add(cursor)
                params['cursor'] = cursor
            raise TwitterPageError("account page limit reached")
        except Exception as exc:
            reason = str(exc) if isinstance(exc, TwitterPageError) else type(exc).__name__
            logger.warning("Twitter timeline @%s incomplete: %s", handle, reason)
            return items, reason

    def _recover_twitter_batch(self, query: str, headers: dict, chunk_number: int, tweets_by_id: dict[str, CollectedItem]) -> Optional[str]:
        """Recover each distinct author in the failed search, retaining earlier pages."""
        handles = list(dict.fromkeys(h.lower() for h in re.findall(r'from:([A-Za-z0-9_]+)', query)))
        if not handles:
            return 'no recoverable accounts'
        logger.warning("Recovering Twitter batch %d via %d account timelines", chunk_number, len(handles))
        if self._timeline_deadline is None:
            self._timeline_deadline = time.monotonic() + TWITTER_TIMELINE_TIME_LIMIT
        unresolved = []
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = {handle: executor.submit(self._twitter_account_timeline, handle, headers, chunk_number)
                       for handle in handles}
            for handle, future in futures.items():
                items, error = future.result()
                for item in items:
                    tweets_by_id.setdefault(item.id, item)
                if error:
                    unresolved.append(handle)
        if unresolved and self._socialdata:
            unresolved = self._recover_with_socialdata(unresolved, tweets_by_id)
        if unresolved:
            return f"{len(unresolved)}/{len(handles)} accounts unresolved ({', '.join(unresolved)})"
        row = self.collection_status['twitter']
        row['recovered_batches'] = row.get('recovered_batches', 0) + 1
        logger.info("Twitter batch %d fully recovered via account timelines", chunk_number)
        return None

    def _recover_with_socialdata(self, handles: list[str], tweets_by_id: dict) -> list[str]:
        outcomes = self.collection_status['twitter'].setdefault('socialdata_accounts', {})
        unresolved = []
        for handle in handles:
            try:
                for tweet in self._socialdata.posts(handle, self.start_time, self.end_time):
                    item = self._parse_twitter_tweet(tweet)
                    tweets_by_id.setdefault(item.id, item)
                outcomes[handle] = 'recovered'
                logger.info("SocialData recovered @%s", handle)
            except (SocialDataError, ValueError, TypeError, KeyError, AttributeError) as exc:
                reason = str(exc) if isinstance(exc, SocialDataError) else "invalid timeline data"
                outcomes[handle] = reason
                unresolved.append(handle)
                logger.warning("SocialData could not finish @%s: %s", handle, reason)
        return unresolved

    def _twitter_search(self, usernames: List[str]) -> List[CollectedItem]:
        """Use Twitter advanced search to collect from multiple users."""
        tweets_by_id: dict[str, CollectedItem] = {}
        failed_chunks = 0
        failure_reasons = set()

        if not usernames:
            return []

        # Format dates for search
        since_date = self.start_time.strftime('%Y-%m-%d')
        until_date = (self.end_time + timedelta(days=1)).strftime('%Y-%m-%d')

        # Chunks are bounded by the API's query length, not an account count.
        chunks = build_twitter_queries(usernames, since_date, until_date)

        headers = {
            "X-API-Key": _twitter_key(),
            "Content-Type": "application/json"
        }

        for chunk_idx, query in enumerate(chunks):
            logger.info(f"Twitter search query (chunk {chunk_idx + 1}/{len(chunks)})")
            chunk_error = None

            cursor = ""
            page = 0
            max_pages = 10
            before = len(tweets_by_id)

            # One replay step per chunk. Chunks are the real unit of work here --
            # the 167 configured accounts are collapsed into ~7 search queries, so
            # timing accounts individually would report spans no request ever had.
            # The inter-chunk sleep below stays outside the step: it is throttling,
            # not fetching, and folding it in would inflate every bar but the last.
            with self.time_step('social_twitter', f'chunk {chunk_idx + 1}/{len(chunks)}') as step:
                while page < max_pages:
                    try:
                        params = {"query": query, "queryType": "Latest"}
                        if cursor:
                            params["cursor"] = cursor

                        data = self._twitter_page(params, headers, chunk_idx + 1, page + 1)

                        tweets_data = data.get('tweets', [])
                        if not tweets_data:
                            tweets_data = data.get('data', {}).get('tweets', [])

                        if not tweets_data:
                            break

                        self._twitter_search_rows += len(tweets_data)
                        self._twitter_tweets_billed += len(tweets_data)

                        for tweet_data in tweets_data:
                            try:
                                item = self._parse_twitter_tweet(tweet_data)
                                if item and self.is_in_date_range(datetime.fromisoformat(item.published)):
                                    tweets_by_id.setdefault(item.id, item)
                            except Exception as e:
                                logger.error(f"Error parsing tweet: {e}")

                        # Pagination
                        if not data.get('has_next_page', False) or not data.get('next_cursor', ''):
                            break

                        cursor = data['next_cursor']
                        page += 1
                        if page == max_pages:
                            raise TwitterSearchUnavailable("search page limit reached with a continuation")
                        time.sleep(0.3)

                    except TwitterSearchUnavailable as e:
                        logger.warning("Twitter batch %d page %d stopped: %s", chunk_idx + 1, page + 1, e)
                        chunk_error = self._recover_twitter_batch(query, headers, chunk_idx + 1, tweets_by_id)
                        break
                    except Exception as e:
                        chunk_error = str(e) if isinstance(e, TwitterPageError) else type(e).__name__
                        logger.error("Twitter batch %d page %d stopped: %s",
                                     chunk_idx + 1, page + 1, chunk_error)
                        break

                step.items = len(tweets_by_id) - before
                # The chunk caught its own error and did not re-raise, so `time_step`
                # cannot infer failure from an exception -- say so explicitly.
                if chunk_error:
                    failure_reasons.add(chunk_error)
                    failed_chunks += 1
                    step.status = 'partial' if step.items else 'failed'

            if chunk_idx < len(chunks) - 1:
                time.sleep(0.5)

        # Track partial failures
        if failed_chunks:
            row = self.collection_status['twitter']
            row['status'] = 'failed' if failed_chunks == len(chunks) and not tweets_by_id else 'partial'
            reasons = ', '.join(sorted(failure_reasons))
            row['error'] = f"{failed_chunks}/{len(chunks)} search batches incomplete ({reasons})"

        return list(tweets_by_id.values())

    def _parse_twitter_tweet(self, tweet_data: Dict[str, Any]) -> Optional[CollectedItem]:
        """Parse a tweet into CollectedItem."""
        tweet_id = tweet_data.get('id', '')
        text = tweet_data.get('text', '')
        created_at = tweet_data.get('createdAt', '')
        author = tweet_data.get('author', {})
        username = author.get('userName', author.get('username', 'unknown'))

        # Parse date
        try:
            pub_date = parsedate_to_datetime(created_at)
            if pub_date.tzinfo:
                pub_date = pub_date.replace(tzinfo=None)
        except:
            try:
                pub_date = datetime.strptime(created_at, '%Y-%m-%dT%H:%M:%S.%fZ')
            except:
                pub_date = datetime.now()

        return CollectedItem(
            id=self.generate_id('twitter', tweet_id),
            title=text[:100] + '...' if len(text) > 100 else text,
            content=text,
            url=f"https://twitter.com/{username}/status/{tweet_id}",
            author=f"@{username}",
            published=pub_date.isoformat(),
            source='Twitter',
            source_type='twitter',
            tags=[],
            metadata={
                'platform_id': tweet_id,
                'author_display_name': author.get('name', username),
                'engagement': {
                    'likes': tweet_data.get('likeCount', 0),
                    'retweets': tweet_data.get('retweetCount', 0),
                    'replies': tweet_data.get('replyCount', 0),
                    'quotes': tweet_data.get('quoteCount', 0),
                    'views': tweet_data.get('viewCount', 0)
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
