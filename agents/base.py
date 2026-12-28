"""
Base Classes for Multi-Agent Architecture

This module provides base classes for gatherers and analyzers that collect
and analyze AI/ML news from various sources.
"""

import os
import json
import time
import logging
import hashlib
import html
import threading
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional, Set, Tuple
import asyncio
from urllib.parse import urlparse
import re

from .llm_client import AnthropicClient, AsyncAnthropicClient, ThinkingLevel, LLMResponse
from .analysis_schema import sanitize_batch_result, sanitize_ranking_result
from .prompt_security import (
    DATA_POINTER,
    build_fenced_user_message,
    build_hardened_system,
    new_fence_nonce,
    normalize_untrusted_text,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config.prompts import PromptAccessor

logger = logging.getLogger(__name__)


def _is_replay_integrity_error(exc: BaseException) -> bool:
    """Recognise the strict replay error without importing optional shadow code.

    The shadow package is intentionally optional for the normal production
    pipeline. Checking the stable exception name also keeps this module usable
    while a bundle is being assembled in a separate process.
    """
    return exc.__class__.__name__ == "ReplayIntegrityError"


@dataclass
class FeedSpec:
    """A single configured feed plus optional per-feed routing directives.

    use_proxy:
        None  -> use the gatherer's default routing (proxied when a proxy is set)
        True  -> always route through the configured proxy
        False -> try direct first (eligible retries may use the pipeline proxy)
    """
    url: str
    use_proxy: Optional[bool] = None


class TruncatedJSONError(Exception):
    """Raised when an LLM JSON response was cut off before completion.

    Distinct from a JSON response that is well-formed but empty, or from
    a response that contains no JSON at all. Callers (notably
    ``_analyze_batch``) react to this by splitting the input batch and
    retrying, since the root cause is output-token exhaustion.
    """


class MalformedJSONError(Exception):
    """Raised when an LLM JSON response is complete but malformed.

    Large batch prompts occasionally return JSON with a local syntax error
    (for example a missing comma between objects). Map batches should recover
    by splitting into smaller batches instead of dropping every item.
    """


class AnalysisIntegrityError(RuntimeError):
    """Analysis cannot be safely attached to its collected sources."""


class ProviderRefusalError(AnalysisIntegrityError):
    """The provider declined to answer (stop_reason "refusal").

    Deterministic for a given request, and the client has already tried its
    refusal fallback, so repeating the identical call cannot help. A batch is
    still split -- that isolates the source that was blocked and keeps the
    rest -- but a single refused source stops after one attempt.
    """


class AnalysisRecoveryExhausted(AnalysisIntegrityError):
    """A bounded child retry failed; parents must not restart its budget."""


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    """Read a positive integer from the environment."""
    raw_value = os.environ.get(name)
    if not raw_value:
        return default
    try:
        value = int(raw_value)
    except ValueError:
        logger.warning(f"Ignoring invalid {name}={raw_value!r}; using {default}")
        return default
    if value < minimum:
        logger.warning(f"Ignoring {name}={value}; minimum is {minimum}, using {default}")
        return default
    return value


def extract_json_str(
    content: str, *, required_keys: tuple[str, ...] = (), repair_json=None,
) -> str:
    """Extract a JSON object/array substring from an LLM response.

    Mirrors the robust extraction used by BaseAnalyzer._parse_json_response so
    callers outside that class hierarchy (e.g. the orchestrator's topic
    detection) can survive models that wrap JSON in ```json fences or emit a
    prose preamble before the object. Raw control characters inside string
    values are escaped so the result is parseable as-is; json.loads is left
    to the caller. Kept fully self-contained (no module-level helpers): the
    regression suite lifts this exact function out via ast and runs it
    standalone.

    When required_keys is supplied, prefer the last complete fenced object
    with those fields. This lets ranking responses replace an initial draft
    with a correction without mistaking later, unrelated JSON for the result.
    repair_json lets the caller use its existing syntax repairs while deciding
    which object is complete, before an earlier draft can be selected.
    """

    def _escape_control_chars_in_strings(text: str) -> str:
        """Escape raw ASCII control characters inside JSON string literals.

        Some models emit literal newlines/tabs inside string values (ox-alpha
        did throughout the 2026-08-22 run); json.loads rejects those with
        "Invalid control character" even when the content is otherwise
        perfect, which stubbed two category summaries and sent link
        enrichment to its regex fallback. Characters outside strings are left
        untouched (whitespace between tokens is legal JSON).
        """
        if not text:
            return text
        out: List[str] = []
        replacements = {'\n': '\\n', '\r': '\\r', '\t': '\\t'}
        in_string = False
        escape_next = False
        for char in text:
            if escape_next:
                out.append(char)
                escape_next = False
                continue
            if char == '\\' and in_string:
                out.append(char)
                escape_next = True
                continue
            if char == '"':
                in_string = not in_string
                out.append(char)
                continue
            if in_string and ord(char) < 0x20:
                out.append(replacements.get(char, f'\\u{ord(char):04x}'))
                continue
            out.append(char)
        return ''.join(out)

    def _escape_embedded_quotes(text: str) -> str:
        """Escape unescaped ASCII quotes that sit INSIDE string values.

        The reddit reduce response on 2026-08-22 contained **"be concise"**
        with literal 0x22 quotes mid-value; the parser ends the string there
        and everything after is garbage ("Expecting ',' delimiter"). In valid
        JSON a string-closing quote is ALWAYS followed by structural text --
        ``,`` ``}`` ``]`` or ``:`` -- so any in-string quote whose next
        non-whitespace character is something else must be an embedded quote.
        Escaping it is a no-op on already-valid JSON.
        """
        out: List[str] = []
        in_string = False
        escape_next = False
        n = len(text)
        for i, char in enumerate(text):
            if escape_next:
                out.append(char)
                escape_next = False
                continue
            if char == '\\' and in_string:
                out.append(char)
                escape_next = True
                continue
            if char == '"':
                if not in_string:
                    in_string = True
                    out.append(char)
                    continue
                # Candidate close: structural only if next non-ws is , } ] :
                j = i + 1
                while j < n and text[j] in ' \t\r\n':
                    j += 1
                if j >= n or text[j] in ',}]:':
                    in_string = False
                    out.append(char)
                else:
                    out.append('\\"')
                continue
            out.append(char)
        return ''.join(out)

    content = (content or "").strip()

    if required_keys:
        import json

        blocks = re.findall(r'```(?:json)?\s*\n?([\s\S]*?)\n?```', content)
        for block in reversed(blocks):
            candidate = extract_json_str(block)
            try:
                parsed = json.loads(candidate)
            except (ValueError, TypeError):
                if repair_json is None:
                    continue
                candidate = repair_json(candidate)
                try:
                    parsed = json.loads(candidate)
                except (ValueError, TypeError):
                    continue
            if isinstance(parsed, dict) and all(key in parsed for key in required_keys):
                return candidate

    # Prefer JSON inside a markdown code block when present.
    code_block_match = re.search(r'```(?:json)?\s*\n?([\s\S]*?)\n?```', content)
    if code_block_match:
        content = code_block_match.group(1).strip()

    # Repair unescaped inner quotes BEFORE the depth walk: one stray quote
    # mid-value derails string tracking for the rest of the document.
    content = _escape_embedded_quotes(content)

    # Skip any leading prose before the first { or [.
    if not content.startswith(('{', '[')):
        obj_start = content.find('{')
        arr_start = content.find('[')
        if obj_start == -1 and arr_start == -1:
            return _escape_control_chars_in_strings(content)
        start = min(s for s in [obj_start, arr_start] if s != -1)
        content = content[start:]

    # Walk braces/brackets to find the matching close, ignoring string bodies.
    open_char = content[0]
    close_char = '}' if open_char == '{' else ']'
    depth = 0
    in_string = False
    escape_next = False
    end = None
    for i, char in enumerate(content):
        if escape_next:
            escape_next = False
            continue
        if char == '\\':
            escape_next = True
            continue
        if char == '"':
            in_string = not in_string
        if not in_string:
            if char == open_char:
                depth += 1
            elif char == close_char:
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
    if end is None:
        end = len(content)

    return _escape_control_chars_in_strings(content[:end])


@dataclass
class CollectedItem:
    """Standardized item from any gatherer."""
    id: str
    title: str
    content: str
    url: str
    author: str
    published: str
    source: str
    source_type: str  # 'rss', 'arxiv', 'twitter', 'reddit', 'bluesky', 'mastodon', 'linked_article'
    tags: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    collected_at: str = field(default_factory=lambda: datetime.now().isoformat())
    keywords: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'CollectedItem':
        """Create from dictionary."""
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class StoryMatch:
    """A potential match between today's item and historical item."""
    today_item_id: str
    today_category: str
    historical_item_id: str
    historical_category: str
    historical_date: str
    historical_title: str
    confidence: float  # 0-1


@dataclass
class ContinuationInfo:
    """Information about a story continuation from a previous day."""
    original_item_id: str
    original_date: str
    original_category: str
    original_title: str
    continuation_type: str  # 'new_development' | 'mainstream_pickup' | 'community_reaction' | 'rehash' | 'follow_up'
    should_demote: bool     # True = don't headline on homepage
    reference_text: str     # "as first reported in Social yesterday"

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            'original_item_id': self.original_item_id,
            'original_date': self.original_date,
            'original_category': self.original_category,
            'original_title': self.original_title,
            'continuation_type': self.continuation_type,
            'should_demote': self.should_demote,
            'reference_text': self.reference_text
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'ContinuationInfo':
        """Create from dictionary."""
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class AnalyzedItem:
    """Item with analysis added."""
    item: CollectedItem
    summary: str
    importance_score: float  # 0-100
    reasoning: str  # Brief explanation of the score
    themes: List[str]  # Detected themes
    thinking: Optional[str] = None  # Extended thinking content (if available)
    continuation: Optional['ContinuationInfo'] = None  # Story continuation info

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        result = self.item.to_dict()
        result.update({
            'summary': self.summary,
            'importance_score': self.importance_score,
            'reasoning': self.reasoning,
            'themes': self.themes,
            'thinking': self.thinking,
            'continuation': self.continuation.to_dict() if self.continuation else None
        })
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'AnalyzedItem':
        """Create from a flat dictionary (as produced by to_dict)."""
        # Extract analysis fields
        continuation_data = data.get('continuation')
        continuation = ContinuationInfo.from_dict(continuation_data) if continuation_data else None

        # Build CollectedItem from the remaining fields
        item = CollectedItem.from_dict(data)

        return cls(
            item=item,
            summary=data.get('summary', ''),
            importance_score=data.get('importance_score', 50),
            reasoning=data.get('reasoning', ''),
            themes=data.get('themes', []),
            thinking=data.get('thinking'),
            continuation=continuation
        )


@dataclass
class CategoryTheme:
    """A detected theme within a category."""
    name: str
    description: str
    item_count: int
    example_items: List[str]  # Item IDs
    importance: float  # 0-100

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'CategoryTheme':
        """Create from dictionary."""
        return cls(
            name=data.get('name', ''),
            description=data.get('description', ''),
            item_count=data.get('item_count', 0),
            example_items=data.get('example_items', []),
            importance=data.get('importance', 50)
        )


@dataclass
class CategoryReport:
    """
    Report produced by each category analyzer.

    This is the standard output format that each analyzer produces
    and the orchestrator consumes.
    """
    category: str  # 'news', 'papers', 'social', 'reddit'
    top_items: List[AnalyzedItem]  # Top 10 with full analysis + thinking
    all_items: List[AnalyzedItem]  # All items for comprehensive page
    category_summary: str  # Executive summary for this category
    themes: List[CategoryTheme]  # Detected themes within category
    cross_signals: List[str]  # Hints for orchestrator (e.g., "OpenAI news trending")
    total_collected: int
    analysis_timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    thinking: Optional[str] = None  # Extended thinking from analysis
    # Non-fatal analysis failures that degraded this report (e.g. "reduce_rank
    # failed: http_429", "2/6 map batches failed"). Empty means the report is
    # whole. Added 2026-08-24: a provider brownout silently replaced every
    # category summary with a placeholder while the run reported success, so
    # degradation now has to travel with the data instead of only reaching a
    # log line. `degraded` is what the publish gate reads.
    degradations: List[str] = field(default_factory=list)

    @property
    def degraded(self) -> bool:
        return bool(self.degradations)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            'category': self.category,
            'top_items': [item.to_dict() for item in self.top_items],
            'all_items': [item.to_dict() for item in self.all_items],
            'category_summary': self.category_summary,
            'themes': [asdict(theme) for theme in self.themes],
            'cross_signals': self.cross_signals,
            'total_collected': self.total_collected,
            'analysis_timestamp': self.analysis_timestamp,
            'thinking': self.thinking,
            'degradations': list(self.degradations)
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'CategoryReport':
        """Create from dictionary."""
        top_items = [AnalyzedItem.from_dict(item) for item in data.get('top_items', [])]
        all_items = [AnalyzedItem.from_dict(item) for item in data.get('all_items', [])]
        themes = [CategoryTheme.from_dict(t) for t in data.get('themes', [])]

        return cls(
            category=data.get('category', ''),
            top_items=top_items,
            all_items=all_items,
            category_summary=data.get('category_summary', ''),
            themes=themes,
            cross_signals=data.get('cross_signals', []),
            total_collected=data.get('total_collected', 0),
            analysis_timestamp=data.get('analysis_timestamp', ''),
            thinking=data.get('thinking'),
            degradations=list(data.get('degradations') or [])
        )


@dataclass
class BatchResult:
    """Result from a single batch analysis in map-reduce processing."""
    batch_index: int
    item_analyses: List[Dict[str, Any]]  # Per-item analysis results
    batch_themes: List[Dict[str, Any]]   # Themes detected in this batch
    cross_signals: List[str]             # Cross-category signals
    thinking: Optional[str] = None       # Extended thinking content
    failed: bool = False                 # True when the batch yielded nothing due to an error


# Ceiling on units recorded per source key. Well above every real configuration
# (26 RSS feeds is the largest today) and low enough that a runaway loop cannot
# inflate replay-index.json past its documented 15-60 KB budget.
MAX_STEPS_PER_SOURCE = 250


def step_label_for_url(url: str) -> str:
    """Short, publishable label for a feed URL: its host, minus `www.`.

    Step names land in `replay-index.json`, which is committed publicly and screened
    by `replay_generator._assert_publishable`. Full URLs are unsafe there for two
    reasons: a path slug can trip the secret guard -- on 2026-07-31 a DeepMind URL
    ending `...ta|sk-orchestration...` matched the bare-key pattern and destroyed that
    day's replay -- and a URL can carry `user:pass@` credentials, which the guard
    treats as a hard leak. A host has neither a path nor a userinfo section.

    Falls back to the raw string only when it contains no `://`, i.e. it was already a
    plain label rather than a URL.
    """
    raw = (url or '').strip()
    if '://' not in raw:
        return raw[:64]
    try:
        host = (urlparse(raw).hostname or '').lower()
    except ValueError:
        host = ''
    if not host:
        return 'unknown source'
    return host[4:] if host.startswith('www.') else host


class _SourceStep:
    """Mutable handle yielded by `BaseGatherer.time_step`.

    Exists so the caller can report how many items its unit produced -- the context
    manager wraps the block and cannot observe what the block returned.
    """

    __slots__ = ('items', 'status')

    def __init__(self) -> None:
        self.items: int = 0
        # Callers may downgrade a unit that returned but returned short, the same way
        # `note_degradation` downgrades a whole source.
        self.status: Optional[str] = None


class BaseGatherer(ABC):
    """
    Base class for all gatherers.

    Gatherers are responsible for collecting items from specific sources
    and normalizing them to the CollectedItem format.
    """

    def __init__(
        self,
        config_dir: str = './config',
        data_dir: str = './data',
        lookback_hours: int = 24,
        target_date: Optional[str] = None
    ):
        """
        Initialize gatherer.

        Args:
            config_dir: Directory containing configuration files.
            data_dir: Directory for storing collected data.
            lookback_hours: Hours to look back for items (if target_date not set).
            target_date: Specific date to collect (YYYY-MM-DD format).
        """
        self.config_dir = config_dir
        self.data_dir = data_dir
        self.target_date = target_date

        # Per-source wall-clock spans, filled in by `time_source`. Keys match the
        # source keys the orchestrator reports in `collection_status`, so the replay
        # can join the two. Empty when a gatherer records nothing, which the replay
        # treats as "not measured" rather than as zero.
        self.source_timing: Dict[str, Dict[str, float]] = {}

        # Optional per-source item counts, for gatherers whose single category row
        # covers several independently-timed streams (research = arXiv + blogs).
        self.source_counts: Dict[str, int] = {}

        # Per-unit spans *within* a source, filled in by `time_step`: one entry per
        # subreddit, RSS feed, Twitter chunk, handle. Keyed by the same source key as
        # `source_timing`, so the replay can nest them under the right bar. Guarded by
        # a lock because most gatherers fan their units out across a thread pool.
        self.source_steps: Dict[str, List[Dict[str, Any]]] = {}
        self._source_steps_lock = threading.Lock()
        self._source_steps_dropped: Dict[str, int] = {}

        # Reasons this gatherer's output is incomplete even though gather() returned
        # normally. The orchestrator downgrades such a source from 'success' to
        # 'partial' in collection_status.
        #
        # Existed because status was effectively binary: a gatherer reported success
        # unless gather() raised, so a source that swallowed its own transport errors
        # and returned a short list was indistinguishable from a genuinely quiet day.
        # That is how the 2026-08-17 arXiv outage published as `research: success`
        # with 12 items against a Monday median of 334.
        self.degradation_reasons: List[str] = []

        # Facts for the reader that do NOT make the source partial: an unreachable
        # feed among healthy ones, or a gap the publisher scheduled (`expected_gap`,
        # which also keeps the day out of the anomaly detector's alerts).
        self.collection_notes: List[str] = []
        self.expected_gap: Optional[str] = None

        # A window of <= 0 hours collects nothing, and would do so silently: every
        # source would report success with zero items. Refuse it rather than publish
        # an empty report.
        if lookback_hours <= 0:
            raise ValueError(
                f"lookback_hours must be positive, got {lookback_hours}. "
                "The collection window would be empty."
            )
        self.lookback_hours = lookback_hours

        # Set up date range.
        #
        # `target_date` is the REPORT date; coverage ends at the close of the day
        # BEFORE it. `lookback_hours` then sets how far back from that the window
        # reaches. At the default 24 this is exactly the coverage day, 00:00:00 to
        # 23:59:59.999999 — the behaviour every published report has used. Raising it
        # extends backward into earlier days without moving the end of the window, so
        # the report still covers "up to end of yesterday" and simply reaches further.
        #
        # Scope, so this is not oversold: the window governs every source that filters
        # by item timestamp — all of Twitter/Bluesky/Mastodon, Reddit's paging stop,
        # RSS, and the research blog feeds. It does NOT widen arXiv or LessWrong,
        # which query their APIs by calendar date (`report_date` / `coverage_date`)
        # rather than by this range; widening those means changing those queries too.
        if target_date:
            self.report_date = target_date
            report_date_obj = datetime.strptime(target_date, '%Y-%m-%d')
            coverage_date_obj = report_date_obj - timedelta(days=1)
        else:
            # Default: report today, coverage yesterday.
            now = datetime.now()
            self.report_date = now.strftime('%Y-%m-%d')
            coverage_date_obj = now - timedelta(days=1)

        self.coverage_date = coverage_date_obj.strftime('%Y-%m-%d')

        # Anchor on the exclusive end (midnight opening the report day) so that
        # subtracting exactly 24h lands on 00:00:00 of the coverage day rather than
        # a second short of it.
        window_end_exclusive = coverage_date_obj.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        self.start_time = window_end_exclusive - timedelta(hours=lookback_hours)
        self.end_time = window_end_exclusive - timedelta(microseconds=1)

        span_note = "" if lookback_hours == 24 else f" [LOOKBACK_HOURS={lookback_hours}]"
        logger.info(
            f"{self.__class__.__name__} initialized: report={self.report_date}, "
            f"coverage={self.coverage_date} ({self.start_time} to {self.end_time}){span_note}"
        )

    def note_degradation(self, reason: str) -> None:
        """Record that this gatherer's output is incomplete.

        Idempotent per distinct reason, so a retry loop that reports the same
        problem twice does not inflate the status message.
        """
        if reason and reason not in self.degradation_reasons:
            self.degradation_reasons.append(reason)

    def get_degradation(self) -> Optional[str]:
        """One human-readable summary of why this source is short, or None.

        Combines what the gatherer noted itself with what its own per-unit steps
        prove: a source key whose every recorded fetch failed is degraded even if
        no code path remembered to say so (see `step_failure_reasons`).
        """
        reasons = list(self.degradation_reasons)
        for reason in self.step_failure_reasons():
            if reason not in reasons:
                reasons.append(reason)
        if not reasons:
            return None
        return "; ".join(reasons)

    # Gatherers whose status is better described some other way (the social
    # gatherer reports per platform) opt out of deriving degradation from steps.
    derive_failures_from_steps: bool = True

    # Human label per step source key, for the "all N <label> fetches failed"
    # message. Unlisted keys fall back to the key with underscores as spaces.
    step_failure_labels: Dict[str, str] = {}

    def step_failure_reasons(self) -> List[str]:
        """One reason per source key whose every recorded step failed.

        On 2026-11-15 a dead SOCKS proxy failed every RSS and research-blog fetch.
        Each feed caught its own error and returned an empty list, so news and
        research published as `success, count 0` -- indistinguishable from a quiet
        day. A step that ran and failed is direct evidence; a source where *all* of
        them failed collected nothing because it could not, not because nothing
        happened.

        Deliberately narrow:
        - a key with no steps (arXiv skipped on a weekend) says nothing;
        - one success among the steps (a quiet but reachable source) says nothing;
        - a key whose steps were capped (`_source_steps_dropped`) says nothing,
          because the unrecorded steps might have succeeded.
        """
        if not self.derive_failures_from_steps:
            return []
        with self._source_steps_lock:
            snapshot = {key: list(entries) for key, entries in self.source_steps.items()}
            dropped = dict(self._source_steps_dropped)
        reasons = []
        for key in sorted(snapshot):
            entries = snapshot[key]
            if not entries or dropped.get(key):
                continue
            if all(entry.get('status') == 'failed' for entry in entries):
                label = self.step_failure_labels.get(key, key.replace('_', ' '))
                n = len(entries)
                reasons.append(
                    f"all {n} {label} fetches failed" if n > 1 else f"the only {label} fetch failed"
                )
        return reasons

    def degraded_status(self, item_count: int) -> str:
        """Status for a source that reported degradation: 'partial' or 'failed'.

        Default: failed only when nothing came back. Gatherers that aggregate
        independent sub-sources (social) override this so one dead sub-source
        beside quiet-but-healthy ones reads as partial, not failed.
        """
        return 'partial' if item_count else 'failed'

    @contextmanager
    def time_source(self, key: str):
        """Record wall-clock start/end for one named source.

        The replay draws a bar per source. Without this every source was stretched
        across the whole gathering phase, so four scouts that finished minutes apart
        all rendered as one identical slab.

        Timestamps are ``time.time()`` epoch floats, matching ``PhaseTracker``'s
        convention exactly -- the replay generator subtracts the run's ``t0`` from
        them the same way it does for phases. Deliberately *not* the recorder's
        ``_ms()``: that is private, and it mutates a shared monotonic clamp whose
        ordering guarantee assumes the event loop, whereas these run in worker
        threads (RSS, Reddit and all three social platforms are thread-pooled).

        Writes into ``self.source_timing[key]``, which subclasses expose alongside
        their counts. Always records an end, including on the exception path -- a
        source that died at 40s is a fact worth drawing, and leaving it open would
        make the bar run to the end of the phase and read as a hang.
        """
        started = time.time()
        try:
            yield
        finally:
            self.source_timing[key] = {
                'started_at': started,
                'ended_at': time.time(),
            }

    @contextmanager
    def time_step(self, source_key: str, name: str):
        """Record wall-clock start/end for one unit of work inside a source.

        A source row in the replay covers many independent fetches -- 15 subreddits,
        26 RSS feeds, 7 Twitter chunks. `time_source` measures the whole row, which
        left the fill between its ends as linear interpolation: an animation, not a
        measurement. This records each unit so the bar can advance in real jumps as
        requests actually come back.

        Yields a small mutable handle so the caller can attach the item count, which
        the context manager cannot see from outside the block::

            with self.time_step('reddit', f'r/{sub}') as step:
                posts = self._fetch_subreddit(sub)
                step.items = len(posts)

        `name` must be a short label -- a host, a handle, `r/foo` -- and never a full
        URL. Step names are published inside `replay-index.json`, and the generator's
        secret guard once cost this project an entire day's replay over a kebab-case
        slug in a URL path. Hostnames carry no path segments.

        Always records an end, including on the exception path, marked `failed` and
        re-raised: a feed that died at 4s is a fact worth drawing, and leaving the step
        open would make the bar read as a hang.

        Recording can never fail a run. The bookkeeping is guarded so a bug here cannot
        mask the caller's real exception -- the same rule `replay_recorder` holds.
        """
        started = time.time()
        step = _SourceStep()
        failed = False
        try:
            yield step
        except BaseException:
            failed = True
            raise
        finally:
            try:
                self._record_step(source_key, name, started, step, failed)
            except Exception as exc:  # pragma: no cover - defensive
                logger.debug(f"time_step bookkeeping failed for {source_key}/{name}: {exc}")

    def _record_step(
        self,
        source_key: str,
        name: str,
        started: float,
        step: '_SourceStep',
        failed: bool,
    ) -> None:
        """Append one finished step, respecting the per-source cap."""
        entry = {
            'name': str(name),
            'started_at': started,
            'ended_at': time.time(),
            'items': int(step.items or 0),
            'status': 'failed' if failed else (step.status or 'success'),
        }
        with self._source_steps_lock:
            bucket = self.source_steps.setdefault(source_key, [])
            if len(bucket) >= MAX_STEPS_PER_SOURCE:
                # Bounded, and never silently: the generator surfaces the drop count
                # so a truncated bar is legible as truncated rather than as complete.
                self._source_steps_dropped[source_key] = (
                    self._source_steps_dropped.get(source_key, 0) + 1
                )
                return
            bucket.append(entry)

    @property
    @abstractmethod
    def category(self) -> str:
        """Return the category this gatherer collects for."""
        pass

    @abstractmethod
    async def gather(self) -> List[CollectedItem]:
        """
        Gather items from the source.

        Returns:
            List of CollectedItem objects.
        """
        pass

    def generate_id(self, *components: str) -> str:
        """Generate a unique ID from components (12 chars = ~280 trillion values)."""
        content = ':'.join(str(c) for c in components).encode('utf-8')
        return hashlib.sha256(content).hexdigest()[:12]

    def normalize_url(self, url: str) -> str:
        """Normalize URL for deduplication."""
        if not url:
            return ""
        try:
            parsed = urlparse(url)
            normalized = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
            return normalized.rstrip('/').lower()
        except:
            return url.lower()

    def is_in_date_range(self, dt: datetime) -> bool:
        """Check if datetime is within the collection date range."""
        return self.start_time <= dt <= self.end_time

    def extract_keywords(self, text: str, top_n: int = 10) -> List[str]:
        """Extract keywords from text."""
        if not text:
            return []

        stop_words = {
            'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for',
            'of', 'with', 'by', 'from', 'as', 'is', 'was', 'are', 'were', 'been',
            'be', 'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would',
            'could', 'should', 'may', 'might', 'can', 'this', 'that', 'these',
            'those', 'i', 'you', 'he', 'she', 'it', 'we', 'they', 'what', 'which',
            'who', 'when', 'where', 'why', 'how', 'all', 'each', 'every', 'both',
            'few', 'more', 'most', 'other', 'some', 'such', 'no', 'nor', 'not',
            'only', 'own', 'same', 'so', 'than', 'too', 'very', 'just', 'new'
        }

        words = re.findall(r'\b[a-z]{3,}\b', text.lower())
        word_freq = {}
        for word in words:
            if word not in stop_words:
                word_freq[word] = word_freq.get(word, 0) + 1

        top_words = sorted(word_freq.items(), key=lambda x: x[1], reverse=True)[:top_n]
        return [word for word, freq in top_words]

    def load_config_list(self, filename: str) -> List[str]:
        """Load a list from a config file (one item per line).

        Comments (full-line `#`) are skipped. Any trailing whitespace-separated
        directive tokens (e.g. `proxy=off`) are stripped so this stays usable for
        plain URL/handle lists; use load_config_feeds() when you need the directives.
        """
        return [spec.url for spec in self.load_config_feeds(filename)]

    def load_config_feeds(self, filename: str) -> List['FeedSpec']:
        """Load feed specs from a config file, one feed per line.

        Line format:
            https://example.com/feed                  # default routing
            https://example.com/feed   proxy=off      # try direct first
            https://example.com/feed   proxy=on        # force proxy
            https://example.com/feed   direct          # shorthand for proxy=off

        - Full-line `#` comments and blank lines are ignored.
        - The first whitespace-separated token is the URL.
        - Remaining tokens are directives (`key=value` or bare flags). An inline
          token beginning with `#` starts a trailing comment.
        - `proxy` accepts off/no/false/direct/0 (-> direct) or on/yes/true/1 (-> proxied).
          When unset, the gatherer's default routing applies (proxied when a proxy
          is configured), preserving historical behavior for untagged feeds.
        """
        filepath = os.path.join(self.config_dir, filename)
        if not os.path.exists(filepath):
            logger.warning(f"Config file not found: {filepath}")
            return []

        specs: List['FeedSpec'] = []
        with open(filepath, 'r') as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith('#'):
                    continue
                parts = line.split()
                url = parts[0]
                use_proxy: Optional[bool] = None
                for tok in parts[1:]:
                    if tok.startswith('#'):
                        break  # inline comment
                    key, sep, val = tok.partition('=')
                    key = key.strip().lower()
                    val = val.strip().lower()
                    if key == 'proxy' and sep:
                        if val in ('off', 'no', 'false', 'direct', '0'):
                            use_proxy = False
                        elif val in ('on', 'yes', 'true', '1'):
                            use_proxy = True
                        else:
                            logger.warning(
                                f"Unknown proxy directive '{tok}' for feed {url} in {filename}; ignoring"
                            )
                    elif not sep and key in ('direct', 'no-proxy', 'noproxy'):
                        use_proxy = False
                    else:
                        logger.warning(
                            f"Unknown feed directive '{tok}' for feed {url} in {filename}; ignoring"
                        )
                specs.append(FeedSpec(url=url, use_proxy=use_proxy))
        return specs

    def save_to_file(self, items: List[CollectedItem], filename: str):
        """Save collected items to JSON file."""
        raw_dir = os.path.join(self.data_dir, 'raw')
        os.makedirs(raw_dir, exist_ok=True)
        filepath = os.path.join(raw_dir, filename)

        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump({
                'collected_at': datetime.now().isoformat(),
                'category': self.category,
                'count': len(items),
                'items': [item.to_dict() for item in items]
            }, f, indent=2, ensure_ascii=False)

        logger.info(f"Saved {len(items)} items to {filepath}")


class BaseAnalyzer(ABC):
    """
    Base class for all analyzers.

    Analyzers are responsible for analyzing collected items using LLM
    and producing CategoryReport outputs.
    """

    def __init__(
        self,
        llm_client: Optional[AnthropicClient] = None,
        async_client: Optional[AsyncAnthropicClient] = None,
        data_dir: str = './data',
        config_dir: str = './config',
        target_date: Optional[str] = None,
        web_dir: str = './web',
        grounding_context: Optional[str] = None,
        prompt_accessor: Optional['PromptAccessor'] = None,
        evidence_store: Any = None,
        replay_context: Any = None,
    ):
        """
        Initialize analyzer.

        Args:
            llm_client: Anthropic client for LLM calls (sync).
            async_client: Async Anthropic client for parallel LLM calls.
            data_dir: Directory containing collected data.
            config_dir: Directory containing pipeline configuration.
            target_date: Report date used for freshness policy.
            web_dir: Directory containing generated web data.
            grounding_context: System prompt with AI ecosystem context for grounding.
            prompt_accessor: Optional PromptAccessor for config-based prompts.
            evidence_store: Optional frozen/capturing freshness evidence store.
            replay_context: Optional strict replay context. This is deliberately
                dependency injection rather than an environment-controlled route.
        """
        self.llm_client = llm_client
        self.async_client = async_client
        self.data_dir = data_dir
        self.config_dir = config_dir
        self.target_date = target_date or os.getenv('TARGET_DATE') or datetime.now().strftime('%Y-%m-%d')
        self.web_dir = web_dir
        self.grounding_context = grounding_context
        self.prompt_accessor = prompt_accessor
        self.evidence_store = evidence_store
        self.replay_context = replay_context

        if not llm_client and not async_client:
            logger.warning("No LLM client provided - analysis will be limited")

    @property
    @abstractmethod
    def category(self) -> str:
        """Return the category this analyzer handles."""
        pass

    @property
    def thinking_budget(self) -> int:
        """Default thinking budget for this analyzer (used in reduce phase)."""
        return ThinkingLevel.DEEP

    # Map-reduce batch processing constants
    BATCH_SIZE = _env_int("ANALYZER_BATCH_SIZE", 75)  # Items per batch for map phase
    MAX_CONCURRENT_BATCHES = _env_int("ANALYZER_MAX_CONCURRENT_BATCHES", 3)  # Per-category API calls

    # --- Map-Reduce Methods ---

    def _format_batch_sample(self, batch_items: List[CollectedItem], max_items: int = 2) -> str:
        samples = []
        for item in batch_items[:max_items]:
            title = re.sub(r'\s+', ' ', item.title or '').strip()
            if len(title) > 80:
                title = title[:77] + "..."
            samples.append(f"{item.id}:{title}")
        return " | ".join(samples)

    @staticmethod
    def _identity_title(value: str) -> str:
        """Fold presentation differences, never words, numbers, IDs or URLs."""
        text = normalize_untrusted_text(html.unescape(value))
        text = text.translate(str.maketrans({'‘': "'", '’': "'", '“': '"', '”': '"'}))
        return ' '.join(text.split())

    def _validate_batch_identity(self, result: dict, batch_items: List[CollectedItem]) -> dict:
        """Reject omissions, invented/duplicate IDs and swapped source titles.

        Validate BEFORE sanitization: coercing or dropping an identity field can
        conceal a corrupt response. Never guess a mapping from output position.
        """
        records = json.loads(self._build_items_context(batch_items, max_items=len(batch_items)))
        expected = {record['id']: record.get('title', '') for record in records}
        if len(expected) != len(batch_items):
            raise AnalysisIntegrityError("Duplicate IDs in collected batch")
        rows = result.get('items') if isinstance(result, dict) else None
        if not isinstance(rows, list) or len(rows) != len(expected):
            raise AnalysisIntegrityError(f"Expected {len(expected)} analysis items")
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                raise AnalysisIntegrityError("Analysis entry is not an object")
            item_id = row.get('id')
            if not isinstance(item_id, str) or item_id not in expected or item_id in seen:
                raise AnalysisIntegrityError("Unknown or duplicate analysis ID")
            source_title = row.get('source_title')
            # Some feeds retain trailing spaces in titles. Ignoring outer
            # whitespace avoids repeatedly retrying the same correct identity.
            if not isinstance(source_title, str) or self._identity_title(source_title) != self._identity_title(expected[item_id]):
                raise AnalysisIntegrityError(f"Source title mismatch for {item_id}")
            if not isinstance(row.get('summary'), str) or not row['summary'].strip():
                raise AnalysisIntegrityError(f"Missing summary for {item_id}")
            if not isinstance(row.get('reasoning'), str) or not row['reasoning'].strip():
                raise AnalysisIntegrityError(f"Missing reasoning for {item_id}")
            score = row.get('importance_score')
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 100:
                raise AnalysisIntegrityError(f"Invalid score for {item_id}")
            seen.add(item_id)
        clean = sanitize_batch_result(result, where=f"{self.category} identity-checked batch")
        if len(clean.get('items', [])) != len(expected):
            raise AnalysisIntegrityError("Sanitization lost analysis items")
        return clean

    def _batch_cache_path(self, batch_items, batch_index, total_batches):
        clients = getattr(self.async_client, 'clients', [self.async_client])
        fingerprint = json.dumps({
            'version': 2,
            'items': self._build_items_context(batch_items, max_items=len(batch_items)),
            'prompt': self._get_batch_analysis_prompt(DATA_POINTER, batch_index, total_batches),
            'grounding': self.grounding_context,
            'models': [getattr(client, 'model', '') for client in clients],
        }, sort_keys=True)
        digest = hashlib.sha256(fingerprint.encode()).hexdigest()
        directory = os.path.join(self.data_dir, 'checkpoints', self.target_date,
                                 'analysis_batches', self.category)
        return os.path.join(directory, digest + '.json')

    def _write_batch_cache(self, path, result):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + '.tmp', 'w', encoding='utf-8') as handle:
                json.dump(asdict(result), handle, ensure_ascii=False)
            os.replace(path + '.tmp', path)
        except OSError as exc:
            logger.warning('%s: could not checkpoint batch (%s)', self.category, type(exc).__name__)

    async def _save_validated_rows(self, rows, items, batch_index, total_batches):
        by_id = {item.id: item for item in items}
        for row in rows:
            result = BatchResult(batch_index=batch_index, item_analyses=[row],
                                 batch_themes=[], cross_signals=[])
            self._write_batch_cache(self._batch_cache_path([by_id[row['id']]], batch_index, total_batches), result)

    async def _analyze_batch(self, batch_items, batch_index, total_batches, sub_label="") -> BatchResult:
        """Checkpoint every completed recovery unit, not just its parent batch."""
        path = self._batch_cache_path(batch_items, batch_index, total_batches)
        try:
            with open(path, encoding='utf-8') as handle:
                saved = json.load(handle)
            self._validate_batch_identity({'items': saved['item_analyses']}, batch_items)
            if saved.get('failed'):
                raise AnalysisIntegrityError('Cached batch was marked failed')
            saved['batch_index'] = batch_index
            logger.info('%s map %s%s: restored %d validated items',
                        self.category, batch_index + 1, sub_label, len(batch_items))
            return BatchResult(**saved)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AnalysisIntegrityError) as exc:
            logger.warning('%s: ignoring invalid batch cache (%s)', self.category, type(exc).__name__)
        # A previously interrupted parent may already have validated source units.
        accepted = []
        if len(batch_items) > 1:
            for item in batch_items:
                try:
                    with open(self._batch_cache_path([item], batch_index, total_batches), encoding='utf-8') as handle:
                        saved = json.load(handle)
                    if not saved.get('failed'):
                        accepted.extend(self._validate_batch_identity({'items': saved['item_analyses']}, [item])['items'])
                except (OSError, ValueError, KeyError, TypeError, AnalysisIntegrityError):
                    pass
        if accepted:
            accepted_ids = {row['id'] for row in accepted}
            missing = [item for item in batch_items if item.id not in accepted_ids]
            recovered = (await self._analyze_batch(missing, batch_index, total_batches, sub_label + 'r')
                         if missing else BatchResult(batch_index=batch_index, item_analyses=[], batch_themes=[], cross_signals=[]))
            result = BatchResult(batch_index=batch_index, item_analyses=accepted + recovered.item_analyses,
                                 batch_themes=recovered.batch_themes, cross_signals=recovered.cross_signals,
                                 thinking=recovered.thinking)
        else:
            result = await self._analyze_batch_uncached(batch_items, batch_index, total_batches, sub_label)
        self._validate_batch_identity({'items': result.item_analyses}, batch_items)
        self._write_batch_cache(path, result)
        return result

    async def _analyze_batch_uncached(
        self,
        batch_items: List[CollectedItem],
        batch_index: int,
        total_batches: int,
        sub_label: str = "",
    ) -> BatchResult:
        """Analyze only complete, source-bound results; split bad batches and retry.

        Content/identity failures shrink the request down to single sources.
        At singleton size, retry at most ANALYZER_RESULT_MAX_ATTEMPTS (default 3);
        exhaustion raises
        instead of publishing guessed summaries. Transport retries happen only
        in the client; exhaustion stops analysis without multiplying its budget.
        """
        items_context = self._build_items_context(batch_items, max_items=len(batch_items))
        nonce = new_fence_nonce()
        instructions = self._get_batch_analysis_prompt(DATA_POINTER, batch_index, total_batches)
        instructions += """

MANDATORY SOURCE IDENTITY CONTRACT:
Return exactly one items entry for EACH supplied source, with no extra entries.
Copy its id exactly. Also include source_title, copying that source's title
exactly as supplied (including an empty title). Keep id, source_title, summary,
reasoning and score together; describe ONLY that source's content. Do not use
another source's ID, infer IDs, reorder IDs independently, or omit any source.
Do not expand a truncated title from the content or rewrite its wording.
Every entry needs a nonempty summary and reasoning and a numeric score 0-100.
"""
        system_prompt = build_hardened_system(instructions, nonce, grounding=self.grounding_context)
        user_message = build_fenced_user_message(items_context, nonce)
        label = f"{batch_index + 1}{sub_label}/{total_batches}"
        caller = f"{self.category}_analyzer.batch_{batch_index}{sub_label}"
        attempts = _env_int("ANALYZER_RESULT_MAX_ATTEMPTS", 3)
        base_delay = _env_int("ANALYZER_RESULT_RETRY_SECONDS", 5)
        attempt = 0
        while True:
            attempt += 1
            try:
                logger.info("%s map %s: %d items, attempt %d", self.category, label, len(batch_items), attempt)
                response = await self.async_client.call_with_thinking(
                    messages=[{"role": "user", "content": user_message}],
                    system=system_prompt,
                    profile=ThinkingLevel.STANDARD,
                    caller=caller,
                )
                if response.stop_reason == "max_tokens":
                    raise TruncatedJSONError("Analysis output exhausted its token budget")
                if response.stop_reason == "refusal":
                    raise ProviderRefusalError("Provider refused the request")
                result = self._parse_json_response(response.content, expected_items=len(batch_items))
                # In a one-source request, an exact ID binds the result without
                # asking the model to faithfully reproduce a display title.
                # Never infer this association from array position in a batch.
                rows = result.get('items') if isinstance(result, dict) else None
                if (len(batch_items) == 1 and isinstance(rows, list) and len(rows) == 1
                        and isinstance(rows[0], dict) and rows[0].get('id') == batch_items[0].id):
                    records = json.loads(self._build_items_context(batch_items, max_items=1))
                    rows[0]['source_title'] = records[0]['title']
                # Keep independently validated rows; retry unresolved sources.
                # Never infer a missing/foreign ID from title or position, and
                # discard ALL rows sharing a duplicate ID (not just the later
                # one). An unrelated bad ID need not waste verified analyses.
                if len(batch_items) > 1 and isinstance(rows, list):
                    expected = {item.id: item for item in batch_items}
                    ids = [r.get('id') if isinstance(r, dict) else None for r in rows]
                    unique_rows = [r for r, item_id in zip(rows, ids)
                                   if isinstance(item_id, str) and item_id in expected
                                   and ids.count(item_id) == 1]
                    if unique_rows:
                        accepted = []
                        for row in unique_rows:
                            try:
                                clean = self._validate_batch_identity({'items': [row]}, [expected[row['id']]])
                                accepted.extend(clean['items'])
                            except AnalysisIntegrityError:
                                pass
                        if accepted and len(accepted) < len(batch_items):
                            accepted_ids = {r['id'] for r in accepted}
                            # Persist accepted sources before attempting recovery.
                            await self._save_validated_rows(accepted, batch_items, batch_index, total_batches)
                            missing = [i for i in batch_items if i.id not in accepted_ids]
                            logger.warning('%s: keeping %d validated items; recovering %d', caller, len(accepted), len(missing))
                            recovered = await self._analyze_batch(missing, batch_index, total_batches, sub_label + 'r')
                            metadata = sanitize_batch_result(result, where=f'{caller} recovered batch')
                            return BatchResult(batch_index=batch_index,
                                item_analyses=accepted + recovered.item_analyses,
                                batch_themes=metadata.get('themes', metadata.get('category_themes', [])) + recovered.batch_themes,
                                cross_signals=metadata.get('cross_signals', []) + recovered.cross_signals,
                                thinking='\n'.join(p for p in (response.thinking, recovered.thinking) if p) or None)
                result = self._validate_batch_identity(result, batch_items)
                return BatchResult(
                    batch_index=batch_index,
                    item_analyses=result['items'],
                    batch_themes=result.get('themes', result.get('category_themes', [])),
                    cross_signals=result.get('cross_signals', []),
                    thinking=response.thinking,
                )
            except AnalysisRecoveryExhausted:
                raise
            except (AnalysisIntegrityError, TruncatedJSONError, MalformedJSONError) as exc:
                if len(batch_items) > 1:
                    return await self._handle_truncated_batch(
                        batch_items, batch_index, total_batches, sub_label, str(exc)
                    )
                reason = str(exc)
                if isinstance(exc, ProviderRefusalError):
                    raise AnalysisRecoveryExhausted(
                        f"{caller}: provider refused this source "
                        f"(id={batch_items[0].id}); not retrying an identical request"
                    ) from exc
            except Exception as exc:
                if _is_replay_integrity_error(exc):
                    raise
                from .llm_client import _transient_retry_reason
                if _transient_retry_reason(exc) is None:
                    # Bad credentials/request configuration and programming errors
                    # need intervention; retrying them cannot fix the response.
                    raise AnalysisIntegrityError(f"{caller}: {type(exc).__name__}") from exc
                # The client already exhausted its transport retry budget.
                # Restarting it here multiplies paid attempts and can turn an
                # upstream outage into recursive content recovery in parents.
                raise AnalysisRecoveryExhausted(
                    f"{caller}: transport retries exhausted ({type(exc).__name__})"
                ) from exc
            if attempts and attempt >= attempts:
                raise AnalysisRecoveryExhausted(f"{caller}: no valid result after {attempt} attempts ({reason})")
            delay = min(60, base_delay * 2 ** min(attempt - 1, 6))
            logger.warning("%s: %s; retrying in %ss", caller, reason, delay)
            await asyncio.sleep(delay)

    async def _handle_truncated_batch(
        self, batch_items: List[CollectedItem], batch_index: int,
        total_batches: int, sub_label: str, reason: str = "truncated",
    ) -> BatchResult:
        """Shrink malformed or misidentified batches without dropping sources."""
        if len(batch_items) <= 1:
            raise AnalysisIntegrityError(f"Cannot split singleton: {reason}")
        mid = len(batch_items) // 2
        logger.warning("%s batch %s%s: %s; splitting %d into %d+%d",
                       self.category, batch_index, sub_label, reason,
                       len(batch_items), mid, len(batch_items) - mid)
        # Stay inside the current category concurrency slot during recovery.
        left = await self._analyze_batch(batch_items[:mid], batch_index, total_batches, sub_label + "a")
        right = await self._analyze_batch(batch_items[mid:], batch_index, total_batches, sub_label + "b")
        return BatchResult(
            batch_index=batch_index,
            item_analyses=left.item_analyses + right.item_analyses,
            batch_themes=left.batch_themes + right.batch_themes,
            cross_signals=left.cross_signals + right.cross_signals,
            thinking="\n\n".join(t for t in (left.thinking, right.thinking) if t),
            failed=left.failed or right.failed,
        )

    def _get_batch_analysis_prompt(
        self,
        items_context: str,
        batch_index: int,
        total_batches: int
    ) -> str:
        """
        Get the analysis prompt for batch processing.
        Subclasses must override to provide category-specific prompts.
        """
        raise NotImplementedError("Subclasses must implement _get_batch_analysis_prompt")

    async def _map_phase(
        self,
        items: List[CollectedItem]
    ) -> Tuple[List[BatchResult], List[CollectedItem]]:
        """
        MAP phase: Process all items in parallel batches.

        Returns:
            Tuple of (batch_results, items) for reduce phase
        """
        if not items:
            return [], items

        # Keep identity association manageable even with a large legacy batch setting.
        batch_size = min(self.BATCH_SIZE, _env_int("ANALYZER_IDENTITY_BATCH_SIZE", 25))
        if len({item.id for item in items}) != len(items):
            raise AnalysisIntegrityError(f"{self.category}: duplicate collected IDs")
        batches = [
            items[i:i + batch_size]
            for i in range(0, len(items), batch_size)
        ]
        total_batches = len(batches)

        logger.info(
            f"  {self.category} MAP: processing {len(items)} items in {total_batches} batches "
            f"(batch_size={batch_size}, per_category_concurrency={self.MAX_CONCURRENT_BATCHES})"
        )
        for i, batch in enumerate(batches):
            logger.info(
                f"  {self.category} MAP queue {i + 1}/{total_batches}: "
                f"{len(batch)} items, sample={self._format_batch_sample(batch)}"
            )

        # Process batches with concurrency limit
        semaphore = asyncio.Semaphore(self.MAX_CONCURRENT_BATCHES)

        async def process_with_semaphore(batch, index):
            async with semaphore:
                return await self._analyze_batch(batch, index, total_batches)

        # Run all batches concurrently (up to MAX_CONCURRENT_BATCHES at a time)
        tasks = [
            process_with_semaphore(batch, i)
            for i, batch in enumerate(batches)
        ]

        batch_results = await asyncio.gather(*tasks)

        # Log batch completion stats
        successful = sum(1 for r in batch_results if r.item_analyses)
        logger.info(f"  {self.category} MAP: complete, {successful}/{total_batches} batches successful")

        return list(batch_results), items

    def _merge_batch_results(
        self,
        batch_results: List[BatchResult],
        items: List[CollectedItem]
    ) -> Tuple[List[AnalyzedItem], List[CategoryTheme], List[str]]:
        """
        REDUCE phase helper: Merge results from all batches.
        """
        # Build lookup of all item analyses
        all_analyses = {}
        all_themes = {}
        all_signals = set()

        for batch in batch_results:
            # Merge item analyses
            for analysis in batch.item_analyses:
                item_id = analysis.get('id')
                if not item_id or item_id in all_analyses:
                    raise AnalysisIntegrityError(f"{self.category}: duplicate or missing merged ID")
                all_analyses[item_id] = analysis

            # Aggregate themes (combine counts for same theme name)
            for theme in batch.batch_themes:
                theme_name = theme.get('name', '')
                if theme_name:
                    if theme_name in all_themes:
                        # Merge theme data
                        all_themes[theme_name]['item_count'] = all_themes[theme_name].get('item_count', 0) + theme.get('item_count', 0)
                        all_themes[theme_name]['importance'] = max(
                            all_themes[theme_name].get('importance', 50),
                            theme.get('importance', 50)
                        )
                    else:
                        all_themes[theme_name] = theme.copy()

            # Collect cross signals
            all_signals.update(batch.cross_signals)

        expected_ids = {item.id for item in items}
        if len(expected_ids) != len(items) or set(all_analyses) != expected_ids:
            raise AnalysisIntegrityError(f"{self.category}: merged analysis does not cover exactly the collected IDs")

        # Build AnalyzedItem list
        analyzed_items = []
        for item in items:
            if item.id in all_analyses:
                a = all_analyses[item.id]
                analyzed_items.append(AnalyzedItem(
                    item=item,
                    summary=a.get('summary', ''),
                    importance_score=a.get('importance_score', 50),
                    reasoning=a.get('reasoning', ''),
                    themes=a.get('themes', [])
                ))
        # Sort by importance
        analyzed_items.sort(key=lambda x: x.importance_score, reverse=True)

        # Build theme list
        themes = [
            CategoryTheme(
                name=t.get('name', ''),
                description=t.get('description', ''),
                item_count=t.get('item_count', 0),
                example_items=[],
                importance=t.get('importance', 50)
            )
            for t in all_themes.values()
        ]
        themes.sort(key=lambda t: t.importance, reverse=True)

        return analyzed_items, themes, list(all_signals)

    def _build_ranking_context(
        self,
        top_candidates: List[AnalyzedItem],
        themes: List[CategoryTheme]
    ) -> str:
        """Build context for final ranking phase.

        Every block gets a `=== X ===` header so no section is the unlabeled
        one -- _reduce_phase appends a third block in the same style.
        """
        parts = []

        # Add top candidates
        parts.append("=== TOP CANDIDATES (by initial score) ===\n")
        for i, item in enumerate(top_candidates[:30], 1):
            parts.append(f"{i}. [{item.item.id}] {self._clip_context_text(item.item.title, 300)}")
            parts.append(f"   Score: {item.importance_score} | {item.reasoning[:100] if item.reasoning else 'N/A'}")
            parts.append(f"   Summary: {item.summary[:150] if item.summary else 'N/A'}")
            parts.append("")

        # Add aggregated themes
        parts.append("\n=== DETECTED THEMES ===\n")
        for theme in themes[:5]:
            parts.append(f"- {theme.name}: {theme.description} ({theme.item_count} items)")

        return "\n".join(parts)

    def _get_ranking_prompt(self, ranking_context: str) -> str:
        """
        Get the ranking prompt for reduce phase.
        Subclasses must override to provide category-specific prompts.
        """
        raise NotImplementedError("Subclasses must implement _get_ranking_prompt")

    @staticmethod
    def _map_degradations(batch_results: List[BatchResult]) -> List[str]:
        """Describe map batches that produced nothing, for the report's degradations.

        A lost batch means those items were never analyzed -- they are missing
        from themes and ranking entirely. That is invisible in the output (the
        page still renders, just with less on it), so it has to be stated.
        """
        lost = [b for b in batch_results if getattr(b, 'failed', False)]
        if not lost:
            return []
        return [f"{len(lost)}/{len(batch_results)} analysis batches failed after retry"]

    async def _reduce_phase(
        self,
        analyzed_items: List[AnalyzedItem],
        themes: List[CategoryTheme],
        cross_signals: List[str],
        batch_thinking: str,
        map_degradations: Optional[List[str]] = None
    ) -> CategoryReport:
        """
        REDUCE phase: Final ranking and summary generation.

        Takes merged results from map phase and produces final CategoryReport.
        """
        if not analyzed_items:
            return self._empty_report()

        reduce_degradations: List[str] = list(map_degradations or [])

        try:
            from .staleness_checker import StalenessChecker

            freshness_checker = StalenessChecker(
                config_dir=self.config_dir,
                target_date=self.target_date,
                web_dir=self.web_dir,
                evidence_store=self.evidence_store,
                replay_context=self.replay_context,
            )
            demoted = await freshness_checker.process_items(
                self.category,
                analyzed_items,
                async_client=self.async_client,
            )
            if demoted:
                logger.info(
                    f"  {self.category} REDUCE: freshness policy demoted/excluded "
                    f"{demoted} item(s) before ranking and summary generation"
                )
        except Exception as exc:
            # A frozen replay must fail closed when a dependency is absent. The
            # production reduce path still keeps its historical best-effort
            # behaviour for ordinary freshness errors.
            if _is_replay_integrity_error(exc):
                raise
            logger.warning(f"  {self.category} REDUCE: freshness policy failed: {exc}")

        # Select top candidates for final ranking (top 50 by score)
        eligible_items = [item for item in analyzed_items if not self._exclude_from_top(item)]
        excluded_count = len(analyzed_items) - len(eligible_items)
        if excluded_count:
            logger.info(f"  {self.category} REDUCE: excluding {excluded_count} freshness/continuation item(s) from top ranking")
        if not eligible_items:
            logger.warning(f"  {self.category} REDUCE: no eligible top-ranking items after exclusions")
            return CategoryReport(
                category=self.category,
                top_items=[],
                all_items=analyzed_items,
                category_summary="No fresh eligible items to summarize.",
                themes=themes[:10],
                cross_signals=cross_signals,
                total_collected=len(analyzed_items),
                thinking=f"Batch Analysis:\n{batch_thinking}\n\nRanking:\nNo eligible items",
                degradations=reduce_degradations
            )

        top_candidates = eligible_items[:50]
        logger.info(f"  {self.category} REDUCE: ranking {len(top_candidates)} candidates...")

        # Build ranking context
        ranking_context = self._build_ranking_context(top_candidates, themes)
        excluded_summary_items = [
            item for item in analyzed_items
            if self._exclude_from_summaries(item)
        ]
        if excluded_summary_items:
            ranking_context += "\n\n=== FRESHNESS-EXCLUDED ITEMS (do not include in top_10 or category_summary) ===\n"
            for item in excluded_summary_items[:12]:
                metadata = item.item.metadata if isinstance(item.item.metadata, dict) else {}
                freshness = metadata.get('freshness') if isinstance(metadata.get('freshness'), dict) else {}
                reason = freshness.get('reason', 'freshness policy')
                ranking_context += f"- [{item.item.id}] {self._clip_context_text(item.item.title, 300)} ({reason})\n"

        # CWE-1427: ranking instructions travel in the system prompt; the
        # candidate context (which quotes untrusted titles) travels in the
        # user message inside a nonce fence.
        nonce = new_fence_nonce()
        ranking_instructions = self._get_ranking_prompt(DATA_POINTER)
        system_prompt = build_hardened_system(
            ranking_instructions, nonce, grounding=self.grounding_context
        )
        ranking_user = build_fenced_user_message(
            ranking_context, nonce,
            task_line="Rank the fenced analysis results below according to your system instructions.",
        )

        try:
            response = await self.async_client.call_with_thinking(
                messages=[{"role": "user", "content": ranking_user}],
                system=system_prompt,
                profile=self.thinking_budget,  # DEEP
                caller=f"{self.category}_analyzer.reduce_rank",
                # Ranking + summary is a single max-effort call whose thinking
                # and visible output share one token budget. Give it the full
                # output ceiling so a deep ranking pass cannot truncate the
                # category_summary mid-word (effort stays at max).
                full_output_budget=True,
            )

            if response.stop_reason == "max_tokens":
                logger.error(
                    f"  {self.category} REDUCE: ranking response still truncated at max_tokens "
                    f"after escalation; sanitizing a possibly-incomplete category_summary."
                )

            ranking_result = sanitize_ranking_result(
                self._parse_json_response(
                    response.content, required_keys=("top_10", "category_summary")
                ),
                where=f"{self.category} reduce",
            )
            if response.stop_reason == "max_tokens" and ranking_result.get('category_summary'):
                ranking_result['category_summary'] = self._sanitize_truncated_summary(
                    ranking_result['category_summary']
                )
            ranking_thinking = response.thinking

        except Exception as e:
            if _is_replay_integrity_error(e):
                raise
            # The transport layer already retried this with backoff, so reaching
            # here means the provider stayed down for the whole retry window.
            # Fall back to score-ordering so the page still has items, but record
            # the degradation: this placeholder is not a summary, and publishing
            # it as though it were is what made 2026-08-24 look healthy.
            logger.error(f"Reduce phase ranking failed: {e}")
            reduce_degradations.append(
                f"reduce_rank failed ({type(e).__name__}): category_summary and "
                f"themes are placeholders"
            )
            ranking_result = {
                'top_10': [item.item.id for item in top_candidates[:10]],
                'category_summary': f"Analysis complete. Top items selected by score."
            }
            ranking_thinking = ""

        # Get top 10 items by ranking
        top_ids = ranking_result.get('top_10', [])[:10]
        id_to_rank = {id: i for i, id in enumerate(top_ids)}

        # Build top_items list in rank order
        top_items = []
        for id in top_ids:
            for item in analyzed_items:
                if item.item.id == id and not self._exclude_from_top(item):
                    top_items.append(item)
                    break

        # Fill to 10 if needed (in case some IDs weren't found)
        if len(top_items) < 10:
            remaining = [
                i for i in analyzed_items
                if i not in top_items and not self._exclude_from_top(i)
            ]
            top_items.extend(remaining[:10 - len(top_items)])

        logger.info(f"  {self.category} REDUCE: complete, {len(top_items)} top items ranked")

        # Log stats
        self._log_map_reduce_stats(analyzed_items, themes, top_items)

        return CategoryReport(
            category=self.category,
            top_items=top_items,
            all_items=analyzed_items,  # ALL items with analysis
            category_summary=ranking_result.get('category_summary', ''),
            themes=themes[:10],  # Top 10 themes
            cross_signals=cross_signals,
            total_collected=len(analyzed_items),
            thinking=f"Batch Analysis:\n{batch_thinking}\n\nRanking:\n{ranking_thinking}",
            degradations=reduce_degradations
        )

    def _sanitize_truncated_summary(self, summary: str) -> str:
        """Best-effort cleanup of a category summary cut off mid-generation.

        Only invoked when the reduce response stopped at ``max_tokens`` even
        after the escalation retry (rare). Removes a dangling incomplete
        markdown link, balances an unclosed ``**`` bold marker, and marks an
        unterminated tail with an ellipsis so we never publish text ending
        mid-word with broken markup.
        """
        if not summary:
            return summary
        text = summary.rstrip()

        # Drop a dangling, incomplete markdown link like "... [label](/partial".
        open_link = re.search(r'\[[^\]]*\]\([^)]*$', text)
        if open_link:
            text = text[:open_link.start()].rstrip()

        # Balance bold markers: an odd count means one was left open.
        if text.count('**') % 2 == 1:
            idx = text.rfind('**')
            if idx != -1:
                text = (text[:idx] + text[idx + 2:]).rstrip()

        # Signal an unterminated tail rather than leaving it reading as broken.
        if text and text[-1] not in '.!?:)]"’”`' and not text.endswith('...'):
            text = text + '...'

        return text

    def _exclude_from_top(self, item: AnalyzedItem) -> bool:
        """Return True when an analyzed item must not be used for top-story ranking."""
        if item.continuation and item.continuation.should_demote:
            return True
        metadata = item.item.metadata if isinstance(item.item.metadata, dict) else {}
        freshness = metadata.get('freshness') if isinstance(metadata.get('freshness'), dict) else {}
        return bool(freshness.get('exclude_from_top'))

    def _exclude_from_summaries(self, item: AnalyzedItem) -> bool:
        """Return True when an item must not shape summaries or topic context."""
        metadata = item.item.metadata if isinstance(item.item.metadata, dict) else {}
        freshness = metadata.get('freshness') if isinstance(metadata.get('freshness'), dict) else {}
        return bool(freshness.get('exclude_from_summaries'))

    def _empty_report(self) -> CategoryReport:
        """Return an empty CategoryReport."""
        return CategoryReport(
            category=self.category,
            top_items=[],
            all_items=[],
            category_summary="No items to analyze.",
            themes=[],
            cross_signals=[],
            total_collected=0
        )

    def _log_map_reduce_stats(
        self,
        analyzed_items: List[AnalyzedItem],
        themes: List[CategoryTheme],
        top_items: List[AnalyzedItem]
    ):
        """Log comprehensive stats for map-reduce pipeline."""
        logger.info(f"═══ {self.category.upper()} MAP-REDUCE STATS ═══")
        logger.info(f"  Total items analyzed: {len(analyzed_items)}")
        logger.info(f"  Themes detected: {len(themes)}")
        if top_items:
            scores = [item.importance_score for item in top_items]
            logger.info(f"  Top 10 score range: {min(scores):.0f}-{max(scores):.0f}")
        logger.info(f"═══════════════════════════════════════")

    @abstractmethod
    async def analyze(self, items: List[CollectedItem]) -> CategoryReport:
        """
        Analyze collected items and produce a category report.

        Args:
            items: List of CollectedItem objects to analyze.

        Returns:
            CategoryReport with analysis results.
        """
        pass

    def _build_item_summary(self, item: CollectedItem) -> str:
        """Build a concise summary of an item for LLM context."""
        return json.dumps(
            {
                "id": item.id,
                "title": self._clip_context_text(item.title),
                "author": self._clip_context_text(item.author),
                "source": item.source,
                "published": item.published,
                "content": self._clip_context_text(item.content, 500),
                "url": self._clip_context_text(item.url, 512),
            },
            ensure_ascii=False,
            indent=2,
        )

    def _clip_context_text(self, value: Any, max_chars: int = 800) -> str:
        """Normalize and trim untrusted source text before placing it in LLM context."""
        if value is None:
            return ""
        text = normalize_untrusted_text(str(value))
        return text[:max_chars] + "..." if len(text) > max_chars else text

    def _json_items_context(self, records: List[Dict[str, Any]]) -> str:
        """Render source items as JSON so quote-heavy content stays inert."""
        return json.dumps(records, ensure_ascii=False, indent=2)

    def _build_items_context(self, items: List[CollectedItem], max_items: int = 50) -> str:
        """Build context string from multiple items."""
        records = []
        for position, item in enumerate(items[:max_items], 1):
            records.append({
                "position": position,
                "id": item.id,
                "title": self._clip_context_text(item.title),
                "author": self._clip_context_text(item.author),
                "source": item.source,
                "published": item.published,
                "content": self._clip_context_text(item.content, 500),
                "url": self._clip_context_text(item.url, 512),
            })
        return self._json_items_context(records)

    def load_items(self, filename: str) -> List[CollectedItem]:
        """Load items from a JSON file."""
        filepath = os.path.join(self.data_dir, 'raw', filename)
        if not os.path.exists(filepath):
            logger.warning(f"Data file not found: {filepath}")
            return []

        with open(filepath, 'r', encoding='utf-8') as f:
            data = json.load(f)

        items_data = data.get('items', data.get('articles', data.get('papers', [])))
        return [CollectedItem.from_dict(item) for item in items_data]

    def save_report(self, report: CategoryReport, filename: str):
        """Save category report to JSON file."""
        processed_dir = os.path.join(self.data_dir, 'processed')
        os.makedirs(processed_dir, exist_ok=True)
        filepath = os.path.join(processed_dir, filename)

        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(report.to_dict(), f, indent=2, ensure_ascii=False)

        logger.info(f"Saved report to {filepath}")

    def _parse_json_response(
        self, content: str, expected_items: Optional[int] = None,
        *, required_keys: tuple[str, ...] = (),
    ) -> dict:
        """Parse JSON from LLM response, handling various formats.

        Handles:
        - JSON wrapped in ```json ... ``` code blocks
        - JSON wrapped in ``` ... ``` code blocks
        - Raw JSON followed by explanation text
        - JSON with text before it
        """
        content = content.strip()

        # Delegate to the shared extractor FIRST: it trims fences/preamble
        # and neutralizes the two ox-alpha failure modes (raw control chars
        # and unescaped inner quotes) that this method's own walk cannot
        # recover from. Everything below (truncation detection, repair,
        # recovery) then operates on sanitized text.
        content = extract_json_str(
            content, required_keys=required_keys,
            repair_json=self._repair_common_json_errors,
        )

        # Try to extract JSON from markdown code block first
        code_block_match = re.search(r'```(?:json)?\s*\n?([\s\S]*?)\n?```', content)
        if code_block_match:
            content = code_block_match.group(1).strip()

        # Find start of JSON object or array
        if not content.startswith(('{', '[')):
            obj_start = content.find('{')
            arr_start = content.find('[')
            if obj_start == -1 and arr_start == -1:
                logger.error(f"No JSON found in content: {content[:200]}...")
                return {}
            start = min(s for s in [obj_start, arr_start] if s != -1)
            content = content[start:]

        # Find end of JSON by matching braces/brackets
        open_char = content[0]
        close_char = '}' if open_char == '{' else ']'
        depth = 0
        in_string = False
        escape_next = False

        for i, char in enumerate(content):
            if escape_next:
                escape_next = False
                continue
            if char == '\\':
                escape_next = True
                continue
            if char == '"':
                in_string = not in_string
            if not in_string:
                if char == open_char:
                    depth += 1
                elif char == close_char:
                    depth -= 1
                    if depth == 0:
                        content = content[:i+1]
                        break

        # Check for truncation: depth > 0 means JSON is incomplete
        truncated = depth > 0
        if truncated:
            logger.warning(f"JSON appears truncated (unclosed depth={depth}). Last 100 chars: ...{content[-100:]}")

        try:
            return json.loads(content)
        except json.JSONDecodeError as e:
            # Models occasionally emit raw (unescaped) control characters
            # inside string values -- most often a literal newline in a
            # category_summary. Strict json.loads rejects these with
            # "Invalid control character at ...", which would otherwise drop
            # the whole ranking response into the hardcoded fallback summary.
            # strict=False permits control chars in strings; retry before any
            # heavier repair/recovery so we keep the model's real content.
            if 'control character' in str(e).lower():
                try:
                    logger.warning(f"Retrying JSON parse with strict=False after control-char error: {e}")
                    return json.loads(content, strict=False)
                except json.JSONDecodeError as lenient_e:
                    logger.warning(f"strict=False parse attempt failed: {lenient_e}")

            repaired = self._repair_common_json_errors(content)
            if repaired != content:
                try:
                    logger.warning(f"Repaired malformed JSON response after parse error: {e}")
                    return json.loads(repaired, strict=False)
                except json.JSONDecodeError as repair_e:
                    logger.warning(f"JSON repair attempt failed: {repair_e}")

            # If the brace-walk left the object unclosed, the decode failure
            # is almost certainly truncation rather than malformed JSON.
            # Surface that to the caller so it can split-and-retry instead
            # of silently dropping the batch.
            if truncated:
                logger.error(f"Truncated JSON (parse failed at {e}); last 100 chars: ...{content[-100:]}")
                raise TruncatedJSONError(str(e)) from e
            recovered = self._recover_malformed_map_response(content, expected_items)
            if recovered is not None:
                return recovered
            logger.error(f"Failed to parse JSON: {e}")
            logger.error(f"JSON error context: {self._json_error_excerpt(content, e.pos)}")
            logger.error(f"Content was: {content[:500]}...")
            raise MalformedJSONError(str(e)) from e

    def _json_error_excerpt(self, content: str, pos: int, radius: int = 220) -> str:
        """Show a small parse-error window without dumping the full response."""
        start = max(0, pos - radius)
        end = min(len(content), pos + radius)
        excerpt = content[start:end].replace("\n", "\\n")
        pointer = " " * (pos - start) + "^"
        return f"...{excerpt}...\n...{pointer}..."

    def _repair_common_json_errors(self, content: str) -> str:
        """Repair common local syntax errors in otherwise complete JSON.

        The LLM sometimes emits a valid-looking object with a missing comma,
        especially in large map batches. Keep repairs narrow so genuinely bad
        responses still fall through to split-and-retry.
        """
        repaired = content

        # Missing comma between adjacent objects in an array:
        # [{"id": "a"} {"id": "b"}] -> [{"id": "a"}, {"id": "b"}]
        repaired = re.sub(r'}\s+(?={)', '}, ', repaired)

        # Missing comma between an object/array value and the next object key:
        # {"items": [...]\n"themes": []} -> {"items": [...], "themes": []}
        repaired = re.sub(
            r'([}\]])\s+(?="(?:items|themes|category_themes|cross_signals|top_10|category_summary)"\s*:)',
            r'\1, ',
            repaired
        )

        # Missing comma between a scalar value and the next known object key:
        # {"reasoning": "text"\n"themes": []} -> {"reasoning": "text", "themes": []}
        key_lookahead = (
            r'(?="(?:id|summary|importance_score|reasoning|themes|name|description|'
            r'item_count|importance|cross_signals|top_10|category_summary)"\s*:)'
        )
        repaired = re.sub(r'("(?:[^"\\]|\\.)*")\s+' + key_lookahead, r'\1, ', repaired)
        repaired = re.sub(
            r'(-?\d+(?:\.\d+)?|true|false|null)\s+' + key_lookahead,
            r'\1, ',
            repaired
        )

        # Trailing commas before object/array close are common and safe to drop.
        repaired = re.sub(r',\s*([}\]])', r'\1', repaired)

        return repaired

    def _recover_malformed_map_response(
        self,
        content: str,
        expected_items: Optional[int],
        min_ratio: float = 0.7,
    ) -> Optional[Dict[str, Any]]:
        """Recover a mostly complete map response without another LLM call.

        This is intentionally limited to map responses where we know roughly
        how many item objects should be present. If recovery coverage is low,
        callers still split and retry so we do not silently drop most of a
        batch.
        """
        if expected_items is None or expected_items <= 0:
            return None

        items = self._extract_object_array(content, "items")
        if not items:
            return None

        min_items = max(1, int(expected_items * min_ratio))
        if len(items) < min_items:
            logger.warning(
                f"Recovered only {len(items)}/{expected_items} item analyses from malformed JSON; "
                "splitting batch instead"
            )
            return None

        themes = (
            self._extract_object_array(content, "themes")
            or self._extract_object_array(content, "category_themes")
        )
        cross_signals = self._extract_string_array(content, "cross_signals")

        logger.warning(
            f"Recovered {len(items)}/{expected_items} item analyses from malformed JSON "
            "without an extra split retry"
        )
        return {
            "items": items,
            "themes": themes,
            "cross_signals": cross_signals,
        }

    def _find_array_bounds(self, content: str, key: str) -> Optional[Tuple[int, int]]:
        match = re.search(rf'"{re.escape(key)}"\s*:\s*\[', content)
        if not match:
            return None

        start = content.find('[', match.start())
        depth = 0
        in_string = False
        escape_next = False

        for i in range(start, len(content)):
            char = content[i]
            if escape_next:
                escape_next = False
                continue
            if char == '\\':
                escape_next = True
                continue
            if char == '"':
                in_string = not in_string
            if in_string:
                continue
            if char == '[':
                depth += 1
            elif char == ']':
                depth -= 1
                if depth == 0:
                    return start, i + 1

        return start, len(content)

    def _extract_object_array(self, content: str, key: str) -> List[Dict[str, Any]]:
        bounds = self._find_array_bounds(content, key)
        if not bounds:
            return []

        start, end = bounds
        array_text = content[start:end]
        objects = []
        depth = 0
        in_string = False
        escape_next = False
        obj_start = None

        for i, char in enumerate(array_text):
            if escape_next:
                escape_next = False
                continue
            if char == '\\':
                escape_next = True
                continue
            if char == '"':
                in_string = not in_string
            if in_string:
                continue
            if char == '{':
                if depth == 0:
                    obj_start = i
                depth += 1
            elif char == '}' and depth > 0:
                depth -= 1
                if depth == 0 and obj_start is not None:
                    raw_object = array_text[obj_start:i + 1]
                    try:
                        objects.append(json.loads(self._repair_common_json_errors(raw_object)))
                    except json.JSONDecodeError:
                        logger.debug(f"Skipping unrecoverable object in malformed {key} array")
                    obj_start = None

        return objects

    def _extract_string_array(self, content: str, key: str) -> List[str]:
        bounds = self._find_array_bounds(content, key)
        if not bounds:
            return []

        start, end = bounds
        try:
            values = json.loads(self._repair_common_json_errors(content[start:end]))
        except json.JSONDecodeError:
            return []
        return [str(value) for value in values if isinstance(value, str)]


def deduplicate_items(items: List[CollectedItem]) -> List[CollectedItem]:
    """
    Deduplicate items based on ID and URL.

    Args:
        items: List of items to deduplicate.

    Returns:
        List of unique items.
    """
    unique = []
    seen_ids: Set[str] = set()
    seen_urls: Set[str] = set()

    for item in items:
        if item.id in seen_ids:
            continue

        normalized_url = item.url.lower().rstrip('/') if item.url else ''
        if normalized_url and normalized_url in seen_urls:
            continue

        unique.append(item)
        seen_ids.add(item.id)
        if normalized_url:
            seen_urls.add(normalized_url)

    logger.info(f"Deduplicated {len(items)} items to {len(unique)} unique items")
    return unique
