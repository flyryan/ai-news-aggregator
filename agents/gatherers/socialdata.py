"""SocialData Twitter timelines and search fallback share one request budget."""
from contextlib import suppress
import json
import logging
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from zoneinfo import ZoneInfo

import requests
from urllib3.exceptions import InvalidHeader
from urllib3.util.retry import Retry

from scripts.source_egress import TRANSIENT_STATUS, routed_get

logger = logging.getLogger(__name__)
EASTERN = ZoneInfo('America/New_York')
DEFAULT_MAX_CALLS = 650
PROFILE_TTL = 7 * 24 * 60 * 60
_ID = re.compile(r'[1-9][0-9]{0,19}')


def _valid_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _load_profiles(path, handles):
    """Read only recent, validated entries for handles still in the configuration."""
    try:
        entries = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("Ignoring unreadable SocialData account cache")
        return {}
    if not isinstance(entries, dict):
        return {}
    profiles = {}
    now = time.time()
    for handle in handles:
        entry = entries.get(handle)
        if not isinstance(entry, dict) or not _valid_id(entry.get('id')):
            continue
        checked = entry.get('checked')
        pinned = entry.get('pinned')
        if (isinstance(checked, int) and now - PROFILE_TTL < checked <= now
                and isinstance(pinned, list) and all(_valid_id(i) for i in pinned)):
            profiles[handle] = {'id': entry['id'], 'checked': checked, 'pinned': pinned}
    return profiles


class SocialDataError(Exception):
    """Safe for the public collection report."""


class StaleProfile(SocialDataError):
    """A timeline no longer matches its handle or account ID."""


class UnavailableAccount(SocialDataError):
    """An author has no accessible public timeline."""


class SocialDataClient:
    def __init__(self, key, max_calls=DEFAULT_MAX_CALLS):
        self._lock = Lock()
        self.key = key
        self.max_calls = max_calls
        self.calls = self.profiles = self.tweets = self.recovered_pages = 0
        self.stop_reason = None
        self._profiles = {}
        self.cache_hits = 0

    def load_profiles(self, path, handles):
        self._profiles = _load_profiles(path, handles)

    def save_profiles(self, path):
        """Persist only public account metadata after the timeline workers finish."""
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile('w', dir=path.parent, delete=False) as f:
                tmp = Path(f.name)
                json.dump(self._profiles, f, sort_keys=True)
            tmp.replace(path)
        except OSError:
            logger.warning("Could not save SocialData account cache")
            if tmp:
                with suppress(OSError):
                    tmp.unlink(missing_ok=True)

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
                if status in (403, 404) and path.endswith('/tweets-and-replies'):
                    raise StaleProfile(reason) from exc
                if status == 404 and path.startswith('user/'):
                    raise UnavailableAccount("not found") from exc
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
                    raise SocialDataError("invalid JSON") from exc
                if not isinstance(data, dict) or data.get('status') == 'error':
                    raise SocialDataError("invalid provider response")
                logger.info("%s completed on attempt %d in %.1fs", label, attempt, time.monotonic() - started)
                if attempt > 1:
                    with self._lock:
                        self.recovered_pages += 1
                return data
            if attempt == 3:
                raise SocialDataError(f"{reason} after {attempt} attempts")
            logger.warning("%s: %s; retrying in %ss", label, reason, delay)
            time.sleep(delay)

    def search(self, handle, start, end):
        since = int(start.replace(tzinfo=EASTERN).timestamp())
        until = int((end + timedelta(microseconds=1)).replace(tzinfo=EASTERN).timestamp())
        query = f"from:{handle} since_time:{since} until_time:{until}"
        return self._pages('search', {'query': query, 'type': 'Latest'}, handle,
                           start, end, f'Twitter search @{handle}', 40)

    def _resolve(self, handle):
        profile = self._get(f'user/{handle}', {}, f'Twitter profile @{handle}')
        with self._lock:
            self.profiles += 1
        user_id = str(profile.get('id_str') or profile.get('id') or '')
        if not _valid_id(user_id) or (profile.get('screen_name') or '').lower() != handle.lower():
            raise SocialDataError("profile identity mismatch")
        if profile.get('protected'):
            raise UnavailableAccount("protected")
        pinned = profile.get('pinned_tweet_ids_str') or []
        if not isinstance(pinned, list) or not all(_valid_id(i) for i in pinned):
            raise SocialDataError("invalid pinned post IDs")
        entry = {'id': user_id, 'checked': int(time.time()), 'pinned': pinned}
        with self._lock:
            self._profiles[handle] = entry
        return entry

    def posts(self, handle, start, end):
        """Use the cached ID first. Resolve a stale binding once before falling back."""
        with self._lock:
            entry = self._profiles.get(handle)
            if entry:
                self.cache_hits += 1
        cached = entry is not None
        while True:
            if entry is None:
                entry = self._resolve(handle)
            try:
                yield from self._pages(f"user/{entry['id']}/tweets-and-replies", {}, handle,
                                       start, end, f'Twitter timeline @{handle}', 20, entry)
                return
            except StaleProfile:
                with self._lock:
                    self._profiles.pop(handle, None)
                if not cached:
                    raise
                cached = False
                entry = None

    def _pages(self, path, params, handle, start, end, label, limit, profile=None):
        cursors = set()
        saw_author = False
        saw_posts = False
        for page in range(1, limit + 1):
            data = self._get(path, params, f'{label} page {page}')
            tweets = data.get('tweets')
            if not isinstance(tweets, list):
                raise SocialDataError("invalid tweets response")
            with self._lock:
                self.tweets += len(tweets)
            dates = []
            for tweet in tweets:
                saw_posts = True
                author = tweet.get('user') or {}
                username = author.get('screen_name')
                if not username:
                    raise SocialDataError("missing post author")
                matches = username.lower() == handle
                if profile:
                    author_id = str(author.get('id_str') or author.get('id') or '')
                    if author_id and (author_id == profile['id']) != matches:
                        raise StaleProfile("timeline identity mismatch")
                saw_author |= matches
                if not matches or tweet.get('retweeted_status'):
                    continue
                tweet_id = tweet.get('id_str') or tweet.get('id')
                published = datetime.fromisoformat(tweet['tweet_created_at'].replace('Z', '+00:00'))
                if not tweet_id or published.tzinfo is None:
                    raise SocialDataError("missing post ID or time zone")
                timestamp = published.astimezone(EASTERN).replace(tzinfo=None)
                if profile and str(tweet_id) not in profile['pinned'] and not tweet.get('is_pinned'):
                    dates.append(timestamp)
                if start <= timestamp <= end:
                    yield tweet, timestamp
            if dates and max(dates) < start:
                return
            cursor = data.get('next_cursor')
            if not cursor:
                if profile and saw_posts and not saw_author:
                    raise StaleProfile("no matching author on timeline")
                return
            if not isinstance(cursor, str) or cursor in cursors:
                raise SocialDataError("invalid or repeated cursor")
            cursors.add(cursor)
            params = {**params, 'cursor': cursor}
        raise SocialDataError("page limit reached with a continuation")
