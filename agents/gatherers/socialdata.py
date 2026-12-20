"""SocialData Twitter search and account recovery share one request budget."""
import logging
import time
from datetime import datetime
from threading import Lock
from zoneinfo import ZoneInfo

import requests
from urllib3.exceptions import InvalidHeader
from urllib3.util.retry import Retry

from scripts.source_egress import TRANSIENT_STATUS, routed_get

logger = logging.getLogger(__name__)
EASTERN = ZoneInfo('America/New_York')
DEFAULT_MAX_CALLS = 650


class SocialDataError(Exception):
    """Safe for the public collection report."""


class SearchUnavailable(SocialDataError):
    """Search is incomplete but account timelines may still work."""


class UnavailableAccount(SocialDataError):
    """An author has no accessible public timeline."""


class SocialDataClient:
    def __init__(self, key, max_calls=DEFAULT_MAX_CALLS):
        self._lock = Lock()
        self.key = key
        self.max_calls = max_calls
        self.calls = self.profiles = self.tweets = self.recovered_pages = 0
        self.stop_reason = None

    def _get(self, path, params, label):
        for attempt in range(1, 4):
            with self._lock:
                if self.stop_reason:
                    raise SocialDataError(self.stop_reason)
                if self.calls >= self.max_calls:
                    raise SocialDataError("request limit reached")
                self.calls += 1
            started = time.monotonic()
            delay = 2 ** attempt
            try:
                response = routed_get(
                    f"https://api.socialdata.tools/twitter/{path}", attempt=attempt,
                    headers={'Authorization': f'Bearer {self.key}', 'Accept': 'application/json'},
                    params=params, timeout=(10, 60), allow_redirects=False,
                )
                response.raise_for_status()
                if response.status_code != 200:
                    raise SocialDataError(f"HTTP {response.status_code}")
            except requests.HTTPError as exc:
                status = exc.response.status_code
                reason = f"HTTP {status}"
                if status in (401, 402, 403):
                    self.stop_reason = reason
                if status not in TRANSIENT_STATUS:
                    raise SocialDataError(reason) from exc
                try:
                    delay = max(delay, Retry().get_retry_after(exc.response) or 0)
                except InvalidHeader:
                    pass
                if delay > 60:
                    self.stop_reason = f"{reason} (Retry-After exceeds 60s)"
                    raise SocialDataError(self.stop_reason) from exc
                if status == 429 and attempt == 3:
                    self.stop_reason = "HTTP 429 after 3 attempts"
                    raise SocialDataError(self.stop_reason) from exc
            except requests.ConnectTimeout:
                reason = 'connect timeout'
            except requests.Timeout:
                reason = 'read timeout'
            except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
                reason = 'connection error'
            except requests.RequestException as exc:
                raise SocialDataError(type(exc).__name__) from exc
            else:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise SearchUnavailable("invalid JSON") from exc
                if not isinstance(data, dict) or data.get('status') == 'error':
                    raise SearchUnavailable("invalid provider response")
                logger.info("%s completed on attempt %d in %.1fs", label, attempt, time.monotonic() - started)
                if attempt > 1:
                    with self._lock:
                        self.recovered_pages += 1
                return data
            if attempt == 3:
                raise SearchUnavailable(f"{reason} after {attempt} attempts")
            logger.warning("%s: %s; retrying in %ss", label, reason, delay)
            time.sleep(delay)

    def search(self, query, handles, start, end, batch):
        return self._pages('search', {'query': query, 'type': 'Latest'}, handles,
                           start, end, f'Twitter batch {batch}', 40)

    def posts(self, handle, start, end):
        try:
            profile = self._get(f'user/{handle}', {}, f'Twitter profile @{handle}')
        except SocialDataError as exc:
            if str(exc) == "HTTP 404":
                raise UnavailableAccount("not found") from exc
            raise
        with self._lock:
            self.profiles += 1
        user_id = str(profile.get('id_str') or profile.get('id') or '')
        if not user_id.isdecimal() or (profile.get('screen_name') or '').lower() != handle.lower():
            raise SocialDataError("profile identity mismatch")
        if profile.get('protected'):
            raise UnavailableAccount("protected")
        return self._pages(f'user/{user_id}/tweets-and-replies', {}, {handle.lower()}, start, end,
                           f'Twitter timeline @{handle}', 20, set(profile.get('pinned_tweet_ids_str') or []))

    def _pages(self, path, params, handles, start, end, label, limit, pinned=None):
        cursors = set()
        for page in range(1, limit + 1):
            data = self._get(path, params, f'{label} page {page}')
            tweets = data.get('tweets')
            if not isinstance(tweets, list):
                raise SearchUnavailable("invalid tweets response")
            with self._lock:
                self.tweets += len(tweets)
            dates = []
            for tweet in tweets:
                username = (tweet.get('user') or {}).get('screen_name')
                if not username:
                    raise SearchUnavailable("missing post author")
                if username.lower() not in handles or tweet.get('retweeted_status'):
                    continue
                tweet_id = tweet.get('id_str') or tweet.get('id')
                published = datetime.fromisoformat(tweet['tweet_created_at'].replace('Z', '+00:00'))
                if not tweet_id or published.tzinfo is None:
                    raise SearchUnavailable("missing post ID or time zone")
                timestamp = published.astimezone(EASTERN).replace(tzinfo=None)
                if pinned is not None and str(tweet_id) not in pinned and not tweet.get('is_pinned'):
                    dates.append(timestamp)
                if start <= timestamp <= end:
                    yield tweet, timestamp
            if dates and max(dates) < start:
                return
            cursor = data.get('next_cursor')
            if not cursor:
                return
            if not isinstance(cursor, str) or cursor in cursors:
                raise SearchUnavailable("invalid or repeated cursor")
            cursors.add(cursor)
            params = {**params, 'cursor': cursor}
        raise SearchUnavailable("page limit reached with a continuation")
