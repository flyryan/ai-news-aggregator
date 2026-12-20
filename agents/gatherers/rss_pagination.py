"""Read dated RSS entries, with bounded continuation for verified publishers."""
import json
import logging
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from feedparser import FeedParserDict

from scripts.source_egress import InvalidFeed, read_feed
from ..base import step_label_for_url
from ..html_text import html_to_text

logger = logging.getLogger(__name__)
EASTERN = ZoneInfo('America/New_York')
MAX_PAGES = 10  # Includes the original RSS request.

DECODER_FEED = 'https://the-decoder.com/feed/'
TECHCRUNCH_FEED = 'https://techcrunch.com/category/artificial-intelligence/feed/'
CMU_FEED = 'https://blog.ml.cmu.edu/feed/'
AWS_BLOG = 'https://aws.amazon.com/blogs/machine-learning/'
AWS_FEED = AWS_BLOG + 'feed/'
VERGE_AI = 'https://www.theverge.com/ai-artificial-intelligence'
VERGE_FEED = 'https://www.theverge.com/rss/ai-artificial-intelligence/index.xml'
VENTUREBEAT_FEED = 'https://feeds.feedburner.com/venturebeat/SZYF'
TREND_FEED = 'https://feeds.feedburner.com/TrendMicroSimplySecurity'
AI_NEWS_SITE = 'https://www.artificialintelligence-news.com/'
AI_NEWS_FEED = AI_NEWS_SITE + 'wp-json/wp/v2/posts?per_page=20&_fields=link,title,excerpt,date_gmt'
PUBLISHERS = {
    DECODER_FEED: 'The Decoder',
    TECHCRUNCH_FEED: 'TechCrunch AI',
    CMU_FEED: 'CMU ML',
    AWS_FEED: 'AWS Machine Learning',
    VERGE_FEED: 'The Verge AI',
    AI_NEWS_FEED: 'AI News',
    VENTUREBEAT_FEED: 'VentureBeat',
}


def feed_label(url):
    """Keep historical host labels distinct when both feeds use FeedBurner."""
    if url == VENTUREBEAT_FEED:
        return 'venturebeat.com'
    if url == TREND_FEED:
        return 'feeds.trendmicro.com'
    return step_label_for_url(url)


def read_ai_news(response):
    """Adapt the publisher's WordPress posts to the shared feed interface."""
    try:
        posts = response.json()
        if not isinstance(posts, list):
            raise InvalidFeed('Expected an AI News post list')
        entries = []
        for post in posts:
            link = post['link']
            title = unescape(post['title']['rendered']).strip()
            if not link.startswith(AI_NEWS_SITE) or not title:
                raise InvalidFeed('Invalid AI News article')
            # WordPress date_gmt is UTC even when the ISO string has no offset.
            date = datetime.fromisoformat(post['date_gmt'].replace('Z', '+00:00'))
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            entries.append(FeedParserDict(
                link=link, title=title, published_parsed=date.utctimetuple(),
                summary=html_to_text(post['excerpt']['rendered']),
            ))
        pages = int(response.headers.get('X-WP-TotalPages', 0))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise InvalidFeed('Invalid AI News posts response') from exc
    return FeedParserDict(bozo=False, feed={'title': 'AI News'}, entries=entries, total_pages=pages)


def eastern_date(stamp):
    """Convert feedparser's UTC struct_time to the report's naive Eastern clock."""
    if stamp:
        try:
            utc = datetime(*stamp[:6], tzinfo=timezone.utc)
            return utc.astimezone(EASTERN).replace(tzinfo=None)
        except (OverflowError, TypeError, ValueError):
            pass
    return None


def _archive_entry(url, title, timestamp, summary, authors, *, prefix):
    date = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    if not date.tzinfo or not title.strip() or not url.startswith(prefix):
        raise InvalidFeed('Invalid archive post')
    return FeedParserDict(
        link=url, title=title.strip(), published_parsed=date.utctimetuple(),
        summary=summary, author=', '.join(authors) or 'Unknown',
    )


def _aws_archive(response):
    """AWS serves the same RSS page for every offset, but dates its blog cards."""
    soup = BeautifulSoup(response.content, 'html.parser')
    entries = []
    for card in soup.select('article.blog-post'):
        link = card.select_one('h2 a[href]')
        excerpt = card.select_one('[property="description"]')
        entries.append(_archive_entry(
            urljoin(AWS_BLOG, link['href']), link.get_text(strip=True),
            card.select_one('time[datetime]')['datetime'],
            excerpt.get_text(' ', strip=True) if excerpt else '',
            [a.get_text(strip=True) for a in card.select('[property="author"]')],
            prefix=AWS_BLOG,
        ))
    if not entries:
        raise InvalidFeed('Missing AWS blog posts')
    return FeedParserDict(entries=entries)


def _verge_archive(response):
    """Use public category data for dates, canonical links and full-post eligibility."""
    soup = BeautifulSoup(response.content, 'html.parser')
    try:
        data = json.loads(soup.select_one('script#__NEXT_DATA__').string)
        queries = data['props']['pageProps']['hydration']['responses']
        category = next(q['data']['node'] for q in queries
                        if q.get('operationName') == 'CategoryLayoutQuery')
        if category['slug'] != 'ai-artificial-intelligence':
            raise InvalidFeed('Unexpected Verge archive category')
        posts = category['categoryLayoutPosts']['nodes']
    except (AttributeError, KeyError, StopIteration, TypeError, json.JSONDecodeError) as exc:
        raise InvalidFeed('Missing Verge AI archive') from exc

    # The hero is repeated on later pages and already covered by the primary feed.
    entries = []
    for post in posts:
        if post['resourceType'] != 'post':  # Skip quick updates and packages.
            continue
        entries.append(_archive_entry(
            post['permalink'], post['title'], post['publishedAt'],
            (post.get('dek') or {}).get('html', ''),
            [a['name'] for a in post.get('authors', [])],
            prefix='https://www.theverge.com/',
        ))
    if not entries:
        raise InvalidFeed('Missing Verge AI articles')
    return FeedParserDict(entries=entries)


def _continuation(url, number, fetch):
    if url == AI_NEWS_FEED:
        return fetch(f'{url}&page={number}', read_ai_news)
    # Both HTML archives have different page sizes from RSS. Start at archive
    # page one to avoid gaps, keeping full RSS content for overlapping URLs.
    index = number - 1
    if url == AWS_FEED:
        return fetch(AWS_BLOG if index == 1 else f'{AWS_BLOG}page/{index}/', _aws_archive)
    if url == VERGE_FEED:
        return fetch(VERGE_AI if index == 1 else f'{VERGE_AI}/archives/{index}', _verge_archive)
    return fetch(f'{url}?paged={number}', read_feed)


def dated_entries(url, first_page, *, start_time, fetch, note_degradation, step):
    """Finish the boundary page, even if a newer page had zero in-window items."""
    publisher = PUBLISHERS.get(url)
    seen = set()
    rss_links = set()
    page = first_page
    for number in range(1, MAX_PAGES + 1):
        if number > 1:
            try:
                page = _continuation(url, number, fetch)
            except Exception as exc:
                reason = f'page {number} failed ({type(exc).__name__})'
                break
        if not page.entries:
            return

        # AWS can have two complete archive pages already represented in RSS.
        # Check progress within the archive independently of overlap with RSS.
        if number == 2 and url in (AWS_FEED, VERGE_FEED):
            rss_links, seen = seen, set()
        before = len(seen)
        past_start = False
        for entry in page.entries:
            date = eastern_date(entry.get('published_parsed') or entry.get('updated_parsed'))
            if date is None:
                logger.warning('Skipping entry with missing/unparseable date from %s', url)
                continue
            if publisher:
                link = entry.get('link')
                if not link:
                    continue
                if date < start_time:
                    past_start = True
                if link in seen:
                    continue
                seen.add(link)
                if link in rss_links:
                    continue
            yield entry, date

        if not publisher or past_start:
            return
        if url == AI_NEWS_FEED and page.total_pages and number >= page.total_pages:
            return
        if len(seen) == before:
            reason = f'page {number} returned no new dated links'
            break
        if url == VENTUREBEAT_FEED:
            # The syndication feed has a short rolling window and no paging.
            reason = 'available feed did not reach the start of coverage'
            break
    else:
        reason = f'reached the {MAX_PAGES}-page limit'

    message = f'{publisher} pagination incomplete: {reason}'
    logger.warning(message)
    note_degradation(message)
    if step is not None:
        step.status = 'partial'
