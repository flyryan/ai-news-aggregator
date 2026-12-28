#!/usr/bin/env python3
"""
JSON Generator for SPA Frontend

Generates JSON data files from OrchestratorResult for the Svelte SPA to consume.
Outputs:
  - index.json: Date manifest with all available dates
  - {date}/summary.json: Executive summary and top items per category
  - {date}/{category}.json: Full items for each category
"""

import json
import os
import re
import logging
from datetime import datetime
from typing import Dict, Any, List, Optional
from pathlib import Path

import nh3

from generators.arxiv_schedule import (
    HOLIDAY_GAP,
    holiday_before,
    next_weekday,
    previous_weekday,
    submission_window,
)

logger = logging.getLogger(__name__)

# HTML sanitization allowlist for XSS prevention
ALLOWED_TAGS = {'a', 'strong', 'em', 'p', 'ul', 'li', 'h2', 'h3', 'h4', 'br', 'code'}
ALLOWED_ATTRIBUTES = {
    'a': {'href', 'class', 'target'},  # 'rel' handled by nh3's link_rel parameter
}

# URL scheme allowlist for published item links
_SAFE_URL_SCHEMES = ("http://", "https://", "mailto:")


# Bold, but only where the delimiters look deliberate.
#
# `\*\*(.+?)\*\*` treats any two asterisk pairs on a line as bold, so a
# significance marker like "(***)" in a stats writeup renders as "(<strong>*)".
# Requiring the run to be exactly two asterisks, and the content to start and
# end with a non-asterisk non-space, leaves such markers alone.
_BOLD_RE = re.compile(r'(?<!\*)\*\*(?!\s)([^*]|[^*].*?[^*\s])\*\*(?!\*)')

# Italic. Same deliberateness rule as bold, on a single asterisk: the marker
# must hug its content, and must not be part of a longer asterisk run (which is
# either bold or a footnote/significance marker).
_ITALIC_RE = re.compile(r'(?<![\*\w])\*(?!\s)([^*\n]*[^*\s])\*(?![\*\w])')

# Inline code. Source HTML carries <code> spans that the gatherers preserve as
# backticks; without this they render as literal backticks in prose.
_CODE_RE = re.compile(r'`([^`\n]+)`')


def _apply_bold(line: str) -> str:
    return _BOLD_RE.sub(r'<strong>\1</strong>', line)


def _apply_italic(line: str) -> str:
    return _ITALIC_RE.sub(r'<em>\1</em>', line)


def _apply_code(line: str) -> str:
    return _CODE_RE.sub(r'<code>\1</code>', line)


def _safe_url(url):
    """Return url only if it uses an allowlisted scheme; else '' (blocks javascript:/data: etc.)."""
    if not url or not isinstance(url, str):
        return ""
    if url.strip().lower().startswith(_SAFE_URL_SCHEMES):
        return url.strip()
    return ""


def _long_date(day) -> str:
    return f"{day:%A}, {day:%B} {day.day}"


def get_arxiv_notice(
    report_date: str,
    arxiv_count: int,
    holiday_gap: bool = False,
    previous_held: bool = False,
) -> Optional[Dict[str, str]]:
    """
    Return the Research page banner explaining which arXiv papers this day carries.

    The schedule itself is documented in `generators/arxiv_schedule.py`.

    Args:
        report_date: Date string in YYYY-MM-DD format
        arxiv_count: arXiv papers in this report
        holiday_gap: collection confirmed that arXiv announced nothing for a holiday
        previous_held: the previous weekday's batch was held over into this one

    Returns:
        Notice dict with type, title, message or None when there is nothing to explain
    """
    try:
        day = datetime.strptime(report_date, '%Y-%m-%d').date()
    except ValueError:
        logger.warning(f"Invalid date format for arxiv notice: {report_date}")
        return None

    def notice(title: str, message: str) -> Dict[str, str]:
        return {'type': 'info', 'title': title, 'message': message}

    def holiday_name(holiday) -> str:
        return f"arXiv's {holiday:%B} {holiday.day} holiday"

    following = next_weekday(day)

    if day.weekday() >= 5:
        # `following` is Monday, which carries Thursday-Friday submissions; the
        # weekend's own are in the report after it.
        after = next_weekday(following)
        held = holiday_before(following.isoformat())
        weekend_held = holiday_before(after.isoformat())
        lead = "arXiv doesn't announce papers on Friday or Saturday nights, so weekend reports have none. "
        if held:
            return notice('Weekend Edition', lead + (
                f"The next batch is held for {holiday_name(held)} and should arrive in "
                f"{after:%A}'s report, along with papers submitted over the weekend."
            ))
        if weekend_held:
            return notice('Weekend Edition', lead + (
                f"The next batch arrives in {following:%A}'s report. Papers submitted over the weekend "
                f"should arrive in {next_weekday(after):%A}'s report because of {holiday_name(weekend_held)}."
            ))
        return notice('Weekend Edition', lead + (
            f"The next batch arrives in {following:%A}'s report, and papers submitted "
            f"over the weekend arrive in {after:%A}'s."
        ))

    if holiday_gap:
        holiday = holiday_before(report_date)
        reason = f"its {holiday:%B} {holiday.day} holiday" if holiday else 'a holiday'
        return notice('arXiv Holiday', (
            f"arXiv announced no new papers for this report because of {reason}. "
            f"The held papers should arrive in {following:%A}'s report."
        ))

    # An empty weekday that is not a holiday is a collection problem, and the
    # collection status says so. Never describe "today's papers" above none.
    if not arxiv_count:
        return None

    if previous_held:
        start, end = submission_window(report_date, previous_held=True)
        holiday = holiday_before(previous_weekday(day).isoformat())
        reason = holiday_name(holiday) if holiday else 'a holiday'
        return notice('Post-Holiday Edition', (
            f"Today's arXiv papers were submitted between {_long_date(start)} and {_long_date(end)} "
            f"at 2 PM ET. They include papers held over {reason}, so there may be more than usual."
        ))

    if day.weekday() == 0:
        held = holiday_before(following.isoformat())
        if held:
            weekend = (f"Papers submitted over the weekend should arrive in {next_weekday(following):%A}'s "
                       f"report because of {holiday_name(held)}.")
        else:
            weekend = (f"Papers submitted over the weekend arrive in {following:%A}'s report, "
                       "usually the largest of the week.")
        return notice('Monday Edition', (
            "Today's arXiv papers were submitted between Thursday and Friday at 2 PM ET. " + weekend
        ))

    if day.weekday() == 1:
        return notice('Tuesday Edition', (
            "Today's arXiv papers were submitted between Friday and Monday at 2 PM ET. "
            "That includes the whole weekend, so this is usually the largest batch of the week."
        ))

    return None


def get_news_notice(report_date: str) -> Optional[Dict[str, str]]:
    """
    Return notice for news page for dates before collection began.

    News collection started on January 6th, 2026. Earlier dates may have
    incomplete or no news data.

    Args:
        report_date: Date string in YYYY-MM-DD format

    Returns:
        Notice dict with type, title, message or None for dates after collection started
    """
    NEWS_COLLECTION_START = '2026-01-06'
    try:
        if report_date < NEWS_COLLECTION_START:
            return {
                'type': 'info',
                'title': 'Limited Coverage',
                'message': 'News collection began on January 6th, 2026. Earlier dates may have incomplete or no news data.'
            }
    except ValueError:
        logger.warning(f"Invalid date format for news notice: {report_date}")

    return None


class JSONGenerator:
    """Generates JSON data files for the SPA frontend."""

    def __init__(self, output_dir: str, llm_model: Optional[str] = None,
                 llm_model_display: Optional[str] = None,
                 image_model: Optional[str] = None,
                 image_model_display: Optional[str] = None):
        """
        Initialize JSON generator.

        Args:
            output_dir: Base output directory (typically web/)
            llm_model: Raw model id that produced this run's analysis; stamped
                into summary.json so each day self-describes its engine
            llm_model_display: Human-facing model name for the same purpose
            image_model: Raw hero-image model id (same stamping contract)
            image_model_display: Human-facing name of the image model
        """
        self.output_dir = output_dir
        self.data_dir = os.path.join(output_dir, 'data')
        self.llm_model = llm_model
        self.llm_model_display = llm_model_display
        self.image_model = image_model
        self.image_model_display = image_model_display

        os.makedirs(self.data_dir, exist_ok=True)

        logger.info(f"Initialized JSON generator with output dir: {self.data_dir}")

    def generate_from_orchestrator_result(self, result: Dict[str, Any]) -> None:
        """
        Generate all JSON files from orchestrator result.

        Args:
            result: OrchestratorResult as dictionary
        """
        date = result.get('date', '')
        if not date:
            logger.error("No date in orchestrator result")
            return

        logger.info(f"Generating JSON data for date: {date}")

        # Create date-specific directory
        date_dir = os.path.join(self.data_dir, date)
        os.makedirs(date_dir, exist_ok=True)

        # Generate files
        self._generate_summary_json(date_dir, result)
        self._generate_category_files(date_dir, result)
        self._copy_hero_image(date_dir, date)
        self._update_date_index(result)

        logger.info(f"JSON generation complete for {date}")

    def _generate_summary_json(self, date_dir: str, result: Dict[str, Any]) -> None:
        """Generate summary.json with executive summary and top items."""
        category_reports = result.get('category_reports', {})

        # Build category summaries with only top items
        categories = {}
        for category, report in category_reports.items():
            top_items = report.get('top_items', [])[:10]
            category_summary = report.get('category_summary', '')
            categories[category] = {
                'count': len(report.get('all_items', [])),
                'category_summary': category_summary,
                'category_summary_html': self._markdown_to_html(category_summary),
                'themes': report.get('themes', []),
                'top_items': self._simplify_items(top_items)
            }

        executive_summary = result.get('executive_summary', '')
        collection_status = result.get('collection_status', {})

        summary = {
            'date': result.get('date', ''),
            'coverage_date': result.get('coverage_date', ''),
            'coverage_start': result.get('coverage_start', ''),
            'coverage_end': result.get('coverage_end', ''),
            'executive_summary': executive_summary,
            'executive_summary_html': self._markdown_to_html(executive_summary),
            'top_topics': self._sanitize_top_topics(result.get('top_topics', [])),
            'total_items_collected': result.get('total_items_collected', 0),
            'total_items_analyzed': result.get('total_items_analyzed', 0),
            'collection_status': self._format_collection_status(collection_status),
            # Non-fatal failures that left this report thinner than intended
            # (lost analysis batches, unenriched summaries). Published so the
            # validator, the watchdog and the site can all see that a day was
            # degraded rather than having to infer it. Empty on a clean run.
            'degradations': [str(note) for note in (result.get('degradations') or [])],
            'hero_image_url': result.get('hero_image_url'),
            'hero_image_prompt': result.get('hero_image_prompt'),
            'hero_image_usage': result.get('hero_image_usage'),
            'generated_at': result.get('generated_at', datetime.now().isoformat()),
            'categories': categories
        }

        # Per-day model attribution. Only stamped when the caller knows the
        # engine (live pipeline runs); offline regens of old days stay clean
        # rather than claiming a model they cannot verify. Content and hero
        # image are attributed separately -- they are different models.
        if self.llm_model:
            summary['llm_model'] = self.llm_model
        if self.llm_model_display:
            summary['llm_model_display'] = self.llm_model_display
        if self.image_model:
            summary['image_model'] = self.image_model
        if self.image_model_display:
            summary['image_model_display'] = self.image_model_display

        output_path = os.path.join(date_dir, 'summary.json')
        self._write_json(output_path, summary)
        logger.info(f"Generated summary.json ({self._file_size_kb(output_path)} KB)")

    def _generate_category_files(self, date_dir: str, result: Dict[str, Any]) -> None:
        """Generate individual category JSON files."""
        category_reports = result.get('category_reports', {})
        report_date = result.get('date', '')

        for category, report in category_reports.items():
            all_items = report.get('all_items', [])
            category_summary = report.get('category_summary', '')

            category_data = {
                'category': category,
                'date': report_date,
                'category_summary': category_summary,
                'category_summary_html': self._markdown_to_html(category_summary),
                'themes': report.get('themes', []),
                'total_items': len(all_items),
                'items': self._simplify_items(all_items)
            }

            # Say which arXiv papers this day carries, and which feeds were down.
            if category == 'research':
                status = (result.get('collection_status') or {}).get('research') or {}
                notice = get_arxiv_notice(
                    report_date,
                    arxiv_count=self._arxiv_count(category_data['items']),
                    holiday_gap=status.get('expected_gap') == HOLIDAY_GAP,
                    previous_held=self._previous_batch_was_held(report_date),
                )
                if notice:
                    category_data['notice'] = notice
                if status.get('notes'):
                    category_data['source_notes'] = list(status['notes'])

            # Add notice for news category before collection started
            if category == 'news':
                notice = get_news_notice(report_date)
                if notice:
                    category_data['notice'] = notice

            output_path = os.path.join(date_dir, f'{category}.json')
            self._write_json(output_path, category_data)
            logger.info(f"Generated {category}.json ({self._file_size_kb(output_path)} KB, {len(all_items)} items)")

    @staticmethod
    def _arxiv_count(items: List[Dict[str, Any]]) -> int:
        return sum(1 for item in items if item.get('source_type') == 'arxiv')

    def _previous_batch_was_held(self, report_date: str) -> bool:
        """Whether the previous weekday's report really had no papers for a holiday.

        The calendar alone is not enough -- arXiv announced on Thanksgiving 2026 --
        so this reads what was published. Unknown counts as not held.
        """
        try:
            previous = previous_weekday(datetime.strptime(report_date, '%Y-%m-%d').date()).isoformat()
            if not holiday_before(previous):
                return False
            with open(os.path.join(self.data_dir, previous, 'research.json'), 'r', encoding='utf-8') as f:
                return self._arxiv_count(json.load(f).get('items') or []) == 0
        except (OSError, ValueError, AttributeError):
            return False

    def _copy_hero_image(self, date_dir: str, date: str) -> None:
        """Copy hero image - no-op since we now serve from single data dir."""
        pass

    def _update_date_index(self, result: Dict[str, Any]) -> None:
        """Update the master index.json with this date."""
        index_path = os.path.join(self.data_dir, 'index.json')

        # Load existing index or create new
        if os.path.exists(index_path):
            with open(index_path, 'r', encoding='utf-8') as f:
                index = json.load(f)
        else:
            index = {'version': '1.0', 'dates': []}

        date = result.get('date', '')
        category_reports = result.get('category_reports', {})

        # Build date entry
        date_entry = {
            'date': date,
            'total_items': result.get('total_items_analyzed', 0),
            'categories': {}
        }

        for category, report in category_reports.items():
            all_items = report.get('all_items', [])
            category_file = os.path.join(self.data_dir, date, f'{category}.json')
            file_size = os.path.getsize(category_file) if os.path.exists(category_file) else 0

            date_entry['categories'][category] = {
                'count': len(all_items),
                'file_size': file_size
            }

        # Update or add date entry
        existing_idx = next(
            (i for i, d in enumerate(index['dates']) if d['date'] == date),
            None
        )
        if existing_idx is not None:
            index['dates'][existing_idx] = date_entry
        else:
            index['dates'].append(date_entry)

        # Sort by date descending
        index['dates'].sort(key=lambda x: x['date'], reverse=True)
        index['latestDate'] = index['dates'][0]['date'] if index['dates'] else None
        index['generatedAt'] = datetime.now().isoformat()
        index['totalDates'] = len(index['dates'])

        # Current-model attribution for the SPA (header/footer/about/meta).
        # `since` is the report date on which the model first ran: a same-model
        # rerun keeps the original date, a switch rolls it forward. The report
        # date is used instead of wall-clock so offline regens of old days can
        # never move the switch point.
        if self.llm_model:
            existing = index.get('current_model')
            if existing and existing.get('id') == self.llm_model:
                current = dict(existing)
                if self.llm_model_display:
                    current['display_name'] = self.llm_model_display
            else:
                current = {
                    'id': self.llm_model,
                    'display_name': self.llm_model_display or self.llm_model,
                    'since': date,
                }
            index['current_model'] = current

        self._write_json(index_path, index)
        logger.info(f"Updated index.json with {len(index['dates'])} dates")

    def _simplify_items(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Simplify item structure for frontend consumption.

        Flattens the nested item structure, deduplicates by ID, and removes
        extended thinking to reduce file size.
        """
        simplified = []
        seen_ids = set()  # Track seen IDs for deduplication

        for item in items:
            # Handle both nested (item.item) and flat structures
            if 'item' in item and isinstance(item['item'], dict):
                base = item['item']
                simplified_item = {
                    'id': base.get('id', ''),
                    'title': base.get('title', ''),
                    'content': base.get('content', ''),
                    'url': _safe_url(base.get('url', '')),
                    'author': base.get('author', ''),
                    'published': base.get('published', ''),
                    'source': base.get('source', ''),
                    'source_type': base.get('source_type', ''),
                    'tags': base.get('tags', []),
                    'summary': item.get('summary', ''),
                    'importance_score': item.get('importance_score', 50),
                    'reasoning': item.get('reasoning', ''),
                    'themes': item.get('themes', []),
                    'continuation': item.get('continuation'),  # Story continuation info
                    'freshness': base.get('metadata', {}).get('freshness')
                }
            else:
                # Flat structure
                simplified_item = {
                    'id': item.get('id', ''),
                    'title': item.get('title', ''),
                    'content': item.get('content', ''),
                    'url': _safe_url(item.get('url', '')),
                    'author': item.get('author', ''),
                    'published': item.get('published', ''),
                    'source': item.get('source', ''),
                    'source_type': item.get('source_type', ''),
                    'tags': item.get('tags', []),
                    'summary': item.get('summary', item.get('llm_summary', '')),
                    'importance_score': item.get('importance_score', 50),
                    'reasoning': item.get('reasoning', ''),
                    'themes': item.get('themes', []),
                    'continuation': item.get('continuation'),  # Story continuation info
                    'freshness': item.get('metadata', {}).get('freshness') or item.get('freshness')
                }

            if not simplified_item.get('freshness'):
                simplified_item.pop('freshness', None)

            # Convert summary and content to HTML for frontend rendering
            simplified_item['summary_html'] = self._markdown_to_html(simplified_item.get('summary', ''))
            simplified_item['content_html'] = self._markdown_to_html(simplified_item.get('content', ''))

            # Skip duplicates by ID
            item_id = simplified_item.get('id', '')
            if item_id:
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)

            simplified.append(simplified_item)

        return simplified

    def _write_json(self, path: str, data: Any) -> None:
        """Write JSON to file with consistent formatting."""
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def _file_size_kb(self, path: str) -> float:
        """Get file size in KB."""
        if os.path.exists(path):
            return round(os.path.getsize(path) / 1024, 1)
        return 0.0

    def _format_collection_status(self, status: Dict[str, Any]) -> Dict[str, Any]:
        """
        Format collection status for frontend display.

        Returns structured data including:
        - overall: 'success' | 'partial' | 'failed'
        - sources: list of source statuses
        - warnings: human-readable warning messages
        """
        if not status:
            return {'overall': 'unknown', 'sources': [], 'warnings': []}

        sources = []
        warnings = []
        has_failures = False
        has_partial = False

        # Main sources (not sub-platforms)
        main_sources = ['news', 'research', 'social', 'reddit']

        for source in main_sources:
            source_status = status.get(source, {})
            status_val = source_status.get('status', 'unknown')
            count = source_status.get('count', 0)
            error = source_status.get('error')

            row = {
                'name': source,
                'display_name': source.capitalize(),
                'status': status_val,
                'count': count,
                'error': error
            }
            # Facts worth showing that do not make the day partial.
            for field in ('notes', 'expected_gap'):
                if source_status.get(field):
                    row[field] = source_status[field]
            sources.append(row)

            if status_val == 'failed':
                has_failures = True
                warnings.append(f"{source.capitalize()} collection failed: {error}")
            elif status_val == 'partial':
                has_partial = True
                warnings.append(f"{source.capitalize()} had partial collection: {error}")

        # Add social platform breakdown as sub-sources
        social_platforms = []
        for key, val in status.items():
            if key.startswith('social_'):
                platform_name = key.replace('social_', '')
                status_val = val.get('status', 'unknown')
                count = val.get('count', 0)
                error = val.get('error')

                platform = {
                    'name': platform_name,
                    'display_name': platform_name.capitalize(),
                    'status': status_val,
                    'count': count,
                    'error': error
                }
                if 'recovered_pages' in val:
                    platform['recovered_pages'] = val['recovered_pages']
                for field in ('recovered_batches', 'unavailable_accounts', 'socialdata_accounts'):
                    if field in val:
                        platform[field] = val[field]
                social_platforms.append(platform)

                if status_val == 'failed':
                    has_failures = True
                    warnings.append(f"{platform_name.capitalize()} collection failed: {error}")
                elif status_val == 'partial':
                    has_partial = True
                    warnings.append(f"{platform_name.capitalize()} had partial collection: {error}")

        # Determine overall status
        if has_failures:
            overall = 'partial' if any(s['status'] == 'success' for s in sources) else 'failed'
        elif has_partial:
            overall = 'partial'
        else:
            overall = 'success'

        return {
            'overall': overall,
            'sources': sources,
            'social_platforms': social_platforms if social_platforms else None,
            'warnings': warnings
        }

    def _sanitize_html(self, html: str) -> str:
        """
        Sanitize HTML to prevent XSS attacks.

        Uses nh3 (a Rust-based HTML sanitizer) with an allowlist approach.
        Only explicitly permitted tags and attributes are allowed.
        Blocks javascript:, data: URLs.
        """
        if not html:
            return ''

        return nh3.clean(
            html,
            tags=ALLOWED_TAGS,
            attributes=ALLOWED_ATTRIBUTES,
            link_rel="noopener noreferrer",
            url_schemes={'http', 'https', 'mailto'},
        )

    def _sanitize_top_topics(self, topics: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Sanitize the HTML field of each top topic through nh3, matching other *_html fields.

        description_html is built upstream by a bare regex (orchestrator._markdown_links_to_html)
        with no scheme check or escaping; run it through _sanitize_html so the published
        summary.json cannot carry unsanitized markup (CWE-79 defense layer).
        """
        sanitized = []
        for topic in topics:
            t = dict(topic)
            if t.get('description_html'):
                t['description_html'] = self._sanitize_html(t['description_html'])
            sanitized.append(t)
        return sanitized

    def _markdown_to_html(self, text: str) -> str:
        """
        Convert markdown formatting to HTML for summaries.

        Handles:
        - [text](url) -> <a> (internal vs external links)
        - **bold** -> <strong>
        - #### headers -> <h4>
        - - bullet lists -> <ul><li>
        - Paragraphs (double newlines)

        Output is sanitized to prevent XSS attacks.
        """
        if not text:
            return ''

        def link_replacer(match):
            link_text, url = match.groups()
            if url.startswith('/') or url.startswith('#'):
                # Internal link - no target="_blank"
                return f'<a href="{url}" class="internal-link">{link_text}</a>'
            else:
                # External link - opens in new tab
                return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{link_text}</a>'

        def convert_inline(line: str) -> str:
            # Convert links before bold so existing **markers inside link labels**
            # remain visible to the bold parser without letting unmatched markers
            # bleed into later lines.
            line = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', link_replacer, line)
            # Bold before italic: ** must be consumed before a lone * is considered.
            line = _apply_bold(line)
            line = _apply_italic(line)
            return _apply_code(line)

        text = '\n'.join(convert_inline(line) for line in text.split('\n'))

        # Convert markdown headers to HTML (h2-h4)
        text = re.sub(r'^####\s+(.+)$', r'<h4>\1</h4>', text, flags=re.MULTILINE)
        text = re.sub(r'^###\s+(.+)$', r'<h3>\1</h3>', text, flags=re.MULTILINE)
        text = re.sub(r'^##\s+(.+)$', r'<h2>\1</h2>', text, flags=re.MULTILINE)

        # Convert bullet lists to <ul><li>
        lines = text.split('\n')
        in_list = False
        result = []

        for line in lines:
            stripped = line.strip()
            if stripped.startswith('- '):
                if not in_list:
                    result.append('<ul>')
                    in_list = True
                # Handle the bullet content (may contain HTML like <strong>)
                bullet_content = stripped[2:]
                result.append(f'<li>{bullet_content}</li>')
            else:
                if in_list:
                    result.append('</ul>')
                    in_list = False
                if stripped:
                    # Check if it's already an HTML tag (like h4)
                    if stripped.startswith(('<h2>', '<h3>', '<h4>', '<ul>')):
                        result.append(stripped)
                    else:
                        result.append(f'<p>{stripped}</p>')

        # Close any open list
        if in_list:
            result.append('</ul>')

        html = '\n'.join(result)

        # Sanitize before returning to prevent XSS
        return self._sanitize_html(html)

    def get_all_dates(self) -> List[str]:
        """Get list of all dates with data (for search indexing)."""
        index_path = os.path.join(self.data_dir, 'index.json')
        if os.path.exists(index_path):
            with open(index_path, 'r', encoding='utf-8') as f:
                index = json.load(f)
                return [d['date'] for d in index.get('dates', [])]
        return []

    def get_date_data(self, date: str) -> Optional[Dict[str, Any]]:
        """Load all data for a specific date (for search indexing)."""
        date_dir = os.path.join(self.data_dir, date)
        if not os.path.exists(date_dir):
            return None

        data = {'date': date, 'categories': {}}

        for category in ['news', 'research', 'social', 'reddit']:
            category_path = os.path.join(date_dir, f'{category}.json')
            if os.path.exists(category_path):
                with open(category_path, 'r', encoding='utf-8') as f:
                    data['categories'][category] = json.load(f)

        return data


if __name__ == '__main__':
    import sys

    if len(sys.argv) < 3:
        print("Usage: python json_generator.py <result_file> <output_dir>")
        sys.exit(1)

    result_file = sys.argv[1]
    output_dir = sys.argv[2]

    logging.basicConfig(level=logging.INFO)

    with open(result_file, 'r', encoding='utf-8') as f:
        result = json.load(f)

    generator = JSONGenerator(output_dir)
    generator.generate_from_orchestrator_result(result)
