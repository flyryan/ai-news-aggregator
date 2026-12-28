"""
Main Orchestrator

Coordinates all gatherer and analyzer agents, detects cross-category topics,
assembles the final report, and triggers HTML generation.
"""

import asyncio
import logging
import os
import json
import copy
import hashlib
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

from .llm_client import AnthropicClient, AsyncAnthropicClient, AsyncLLMRouter, ThinkingLevel, LLMResponse
from .base import (
    BaseGatherer, BaseAnalyzer, CollectedItem, AnalyzedItem,
    CategoryReport, CategoryTheme, deduplicate_items, extract_json_str,
    AnalysisIntegrityError,
)
from .gatherers import NewsGatherer, ResearchGatherer, SocialGatherer, RedditGatherer, LinkFollower
from .analyzers import NewsAnalyzer, ResearchAnalyzer, SocialAnalyzer, RedditAnalyzer
from .cost_tracker import get_tracker, reset_tracker
from .replay_recorder import get_recorder
from .link_enricher import LinkEnricher
from .ecosystem_context import EcosystemContextManager
from .prompt_security import (
    DATA_POINTER,
    build_fenced_user_message,
    build_hardened_system,
    new_fence_nonce,
    normalize_untrusted_text,
)
from .staleness_checker import StalenessChecker
from .summary_context import (
    build_executive_context,
    format_previous_coverage,
    load_previous_summaries,
)
from .phase_tracker import PhaseTracker
from .config import ProviderConfig
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config.prompts import PromptAccessor

# Import hero generator (optional, may not be available in all environments)
try:
    from generators.hero_generator import HeroGenerator, initialize_hero_generator
    HERO_GENERATOR_AVAILABLE = True
except ImportError:
    HERO_GENERATOR_AVAILABLE = False
    initialize_hero_generator = None

# Shared "usable Reddit" policy with scripts/validate_report.py (see module
# docstring for why the two gates must not drift). Namespace import matches
# the scripts.lesswrong_cookie_fetch precedent.
try:
    from scripts.reddit_gate_policy import reddit_gate_ok, REDDIT_MIN_PUBLISH_COUNT
except ImportError:
    REDDIT_MIN_PUBLISH_COUNT = 300

    def reddit_gate_ok(status, count):  # strict fallback: success-only
        return (status == 'success' and (count or 0) > 0), None

logger = logging.getLogger(__name__)


def _is_replay_integrity_error(exc: BaseException) -> bool:
    """Recognise strict replay failures without requiring shadow at import time."""
    return exc.__class__.__name__ == "ReplayIntegrityError"


def _optional_capture_class():
    """Return the opt-in capture constructor, if the shadow package is present."""
    try:
        from shadow import capture as capture_module  # type: ignore
    except Exception:
        return None
    for name in ("CaptureObserver", "ExperimentCapture", "CaptureSession", "Capture"):
        candidate = getattr(capture_module, name, None)
        if candidate is not None:
            return candidate
    return None


@dataclass
class TopTopic:
    """A cross-category topic detected by the orchestrator."""
    name: str
    description: str  # Plain text description
    description_html: str  # Description with inline HTML links
    category_breakdown: Dict[str, int]  # category -> item count
    representative_items: List[str]  # Item IDs from each category
    importance: float  # 0-100


@dataclass
class OrchestratorResult:
    """Final result produced by the orchestrator."""
    date: str  # Report date (YYYY-MM-DD)
    executive_summary: str
    top_topics: List[TopTopic]
    category_reports: Dict[str, CategoryReport]  # category -> report
    total_items_collected: int
    total_items_analyzed: int
    coverage_date: str = ''  # Date of news coverage (day before report date)
    coverage_start: str = ''  # ISO datetime string for coverage start
    coverage_end: str = ''  # ISO datetime string for coverage end
    collection_status: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # source -> status
    hero_image_url: Optional[str] = None  # URL path to generated hero image
    hero_image_prompt: Optional[str] = None  # Prompt used to generate hero image
    # Token counts and cost for the hero image, when the provider reported them.
    # None means unreported, which the replay renders as "n/a" -- never as $0.
    hero_image_usage: Optional[Dict[str, Any]] = None
    phase_status: List[Dict[str, Any]] = field(default_factory=list)  # Phase tracker records
    # Non-fatal failures that left the report incomplete (lost analysis batches,
    # a failed reduce pass, unenriched summaries). Empty means the run produced
    # everything it was supposed to. `run_pipeline` reads this to decide whether
    # publishing would misrepresent the day.
    degradations: List[str] = field(default_factory=list)
    orchestrator_thinking: Optional[str] = None
    generated_at: str = field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            'date': self.date,
            'coverage_date': self.coverage_date,
            'coverage_start': self.coverage_start,
            'coverage_end': self.coverage_end,
            'executive_summary': self.executive_summary,
            'top_topics': [asdict(topic) for topic in self.top_topics],
            'category_reports': {k: v.to_dict() for k, v in self.category_reports.items()},
            'total_items_collected': self.total_items_collected,
            'total_items_analyzed': self.total_items_analyzed,
            'collection_status': self.collection_status,
            'hero_image_url': self.hero_image_url,
            'hero_image_prompt': self.hero_image_prompt,
            'hero_image_usage': self.hero_image_usage,
            'phase_status': self.phase_status,
            'degradations': list(self.degradations),
            'orchestrator_thinking': self.orchestrator_thinking,
            'generated_at': self.generated_at
        }


class MainOrchestrator:
    """
    Main orchestrator that coordinates all agents.

    Flow:
    0. Ecosystem Context (fetch AI model state for grounding)
    1. Parallel Gathering (4 gatherers)
    2. Parallel Analysis (4 analyzers with grounding context)
    3. Cross-Category Topic Detection (ULTRATHINK)
    4. Main Page Assembly
    5. Deduplication & QC
    6. HTML Generation
    """

    def __init__(
        self,
        config_dir: str = './config',
        data_dir: str = './data',
        web_dir: str = './web',
        lookback_hours: int = 24,
        target_date: Optional[str] = None,
        provider_config: Optional[ProviderConfig] = None,
        prompt_accessor: Optional['PromptAccessor'] = None,
        replay_context: Any = None,
        capture: Any = None,
        capture_dir: Optional[str] = None,
    ):
        """
        Initialize orchestrator.

        Args:
            config_dir: Directory containing configuration files.
            data_dir: Directory for storing data.
            web_dir: Directory for generated HTML.
            lookback_hours: Hours to look back for items.
            target_date: Specific date to collect (YYYY-MM-DD format).
            provider_config: Provider configuration. If None, loads from env vars.
            prompt_accessor: Optional PromptAccessor for config-based prompts.
            replay_context: Optional strict frozen replay dependency. When supplied,
                gatherers and the image client are intentionally not initialized.
            capture: Optional production capture observer. Capture is best effort.
            capture_dir: Opt-in capture directory; used only when ``capture`` is
                absent and ``NEWS_SHADOW_CAPTURE_DIR`` is set by the caller.
        """
        self.config_dir = config_dir
        self.data_dir = data_dir
        self.web_dir = web_dir
        self.lookback_hours = lookback_hours
        # A verified replay owns the report date.  Accepting a caller supplied
        # date that differs from the bundle would let coverage and history drift
        # while still looking like a paired run.
        frozen_date = None
        if replay_context is not None:
            frozen_date = getattr(replay_context, "frozen_report_date", None)
            if frozen_date is None:
                frozen_date = getattr(replay_context, "report_date", None)
            if frozen_date is not None:
                frozen_date = str(frozen_date)
        requested_date = target_date or frozen_date or self._get_today()
        if frozen_date is not None and str(requested_date) != frozen_date:
            try:
                from shadow.replay_context import ReplayIntegrityError  # type: ignore
            except Exception:
                class ReplayIntegrityError(RuntimeError):
                    pass
            raise ReplayIntegrityError(
                f"Replay report date mismatch: requested {requested_date}, frozen {frozen_date}"
            )
        self.target_date = str(requested_date)
        self.provider_config = provider_config
        self.prompt_accessor = prompt_accessor
        self.replay_context = replay_context
        self.capture = capture
        self.capture_dir = capture_dir or os.getenv("NEWS_SHADOW_CAPTURE_DIR")
        self._replay_coverage: Dict[str, Any] = {}
        self._capture_failed = False

        # A replay is read-only with respect to its sealed bundle.  Even if a
        # parent process happened to inherit NEWS_SHADOW_CAPTURE_DIR, never
        # create a second observer while replaying a frozen dependency set.
        if self.replay_context is None and self.capture is None and self.capture_dir:
            capture_class = _optional_capture_class()
            if capture_class is not None:
                try:
                    try:
                        self.capture = capture_class(self.capture_dir, target_date=self.target_date)
                    except TypeError:
                        self.capture = capture_class(self.capture_dir)
                except Exception as exc:
                    # Capture is an observer. A broken observer must not block
                    # the incumbent publication path.
                    self._capture_failed = True
                    logger.warning("News shadow capture disabled: %s", exc)
        # Non-fatal failures accumulated across phases; see OrchestratorResult.
        self.degradations: List[str] = []
        # Replay bundle recovered from a checkpoint on a resumed run, merged
        # back into the replay so checkpoint-loaded phases keep their cast.
        self._restored_replay: Optional[Dict[str, Any]] = None

        # Initialize LLM clients from config
        if provider_config:
            self.llm_client = AnthropicClient.from_config(provider_config.llm)
            self.async_client = AsyncLLMRouter.from_config(provider_config.llm)
        else:
            # Fallback to env vars for backwards compatibility
            self.llm_client = AnthropicClient()
            self.async_client = AsyncAnthropicClient()

        # A frozen replay has no source gatherers. This is both a safety boundary
        # and a useful invariant for tests: replay construction cannot initialize
        # a source client accidentally.
        if self.replay_context is None:
            self.gatherers: Dict[str, BaseGatherer] = {
                'news': NewsGatherer(
                    config_dir=config_dir,
                    data_dir=data_dir,
                    lookback_hours=lookback_hours,
                    target_date=self.target_date,
                    llm_client=self.llm_client,  # For link following
                    prompt_accessor=prompt_accessor
                ),
                'research': ResearchGatherer(
                    config_dir=config_dir,
                    data_dir=data_dir,
                    lookback_hours=lookback_hours,
                    target_date=self.target_date
                ),
                'social': SocialGatherer(
                    config_dir=config_dir,
                    data_dir=data_dir,
                    lookback_hours=lookback_hours,
                    target_date=self.target_date
                ),
                'reddit': RedditGatherer(
                    config_dir=config_dir,
                    data_dir=data_dir,
                    lookback_hours=lookback_hours,
                    target_date=self.target_date
                )
            }
        else:
            self.gatherers = {}

        replay_evidence = None
        if replay_context is not None:
            replay_evidence = self._context_value(
                ("evidence_store", "evidence"), default=None
            )
        if replay_evidence is None and self.capture is not None:
            # CaptureSession exposes its EvidenceStore so the existing freshness
            # code can record the exact response/failure without a second fetch.
            replay_evidence = getattr(self.capture, "evidence_store", None)
        replay_strategy = self._context_value(
            ("relevance_strategy", "news_relevance_strategy", "candidate_strategy")
        )
        replay_kept_ids = self._context_value(
            ("precomputed_exact_kept_ids", "exact_kept_ids", "news_kept_ids")
        )

        # Initialize analyzers
        self.analyzers: Dict[str, BaseAnalyzer] = {
            'news': NewsAnalyzer(
                llm_client=self.llm_client,
                async_client=self.async_client,
                data_dir=data_dir,
                config_dir=config_dir,
                target_date=self.target_date,
                web_dir=web_dir,
                prompt_accessor=prompt_accessor,
                relevance_strategy=replay_strategy,
                precomputed_exact_kept_ids=replay_kept_ids,
                capture=self.capture,
                evidence_store=replay_evidence,
                replay_context=replay_context,
            ),
            'research': ResearchAnalyzer(
                llm_client=self.llm_client,
                async_client=self.async_client,
                data_dir=data_dir,
                config_dir=config_dir,
                target_date=self.target_date,
                web_dir=web_dir,
                prompt_accessor=prompt_accessor,
            ),
            'social': SocialAnalyzer(
                llm_client=self.llm_client,
                async_client=self.async_client,
                data_dir=data_dir,
                config_dir=config_dir,
                target_date=self.target_date,
                web_dir=web_dir,
                prompt_accessor=prompt_accessor,
            ),
            'reddit': RedditAnalyzer(
                llm_client=self.llm_client,
                async_client=self.async_client,
                data_dir=data_dir,
                config_dir=config_dir,
                target_date=self.target_date,
                web_dir=web_dir,
                prompt_accessor=prompt_accessor,
            )
        }
        for analyzer in self.analyzers.values():
            # The category analyzers retain their historical constructor
            # signatures. Wire the optional BaseAnalyzer fields after creation
            # so production callers and subclasses remain source compatible.
            analyzer.evidence_store = replay_evidence
            analyzer.replay_context = replay_context

        # Initialize hero generator if available AND configured
        self.hero_generator: Optional['HeroGenerator'] = None
        if self.replay_context is None and HERO_GENERATOR_AVAILABLE and initialize_hero_generator:
            image_config = provider_config.image if provider_config else None
            self.hero_generator = initialize_hero_generator(image_config)

        # Initialize ecosystem context manager (Phase 0)
        self.ecosystem_manager = EcosystemContextManager(Path(config_dir), prompt_accessor=prompt_accessor)
        self.grounding_context: Optional[str] = None  # Set in run()

        logger.info(f"Orchestrator initialized for {self.target_date}")

    def _context_value(self, names, default=None):
        """Read a replay-context value while accepting small contract variants."""
        context = self.replay_context
        if context is None:
            return default
        for name in names:
            if isinstance(context, dict) and name in context:
                value = context[name]
            else:
                value = getattr(context, name, None)
            if value is not None:
                if not callable(value):
                    return value
                # Strategy objects are intentionally callable, but invoking one
                # while constructing the orchestrator would spend the candidate
                # budget before the captured input has been loaded.  Only the
                # explicitly named loader methods are invoked here.
                if not str(name).startswith(("load_", "read_", "get_")):
                    return value
                try:
                    return value()
                except TypeError:
                    try:
                        return value(self.target_date)
                    except TypeError:
                        continue
        return default

    def _replay_error(self, message: str) -> Exception:
        try:
            from shadow.replay_context import ReplayIntegrityError  # type: ignore
        except Exception:
            class ReplayIntegrityError(RuntimeError):
                pass
        return ReplayIntegrityError(message)

    def _evidence_dependency(self):
        """Return the frozen store or opt-in capture store for freshness."""
        if self.replay_context is not None:
            value = self._context_value(("evidence_store", "evidence"), default=None)
            if value is not None:
                return value
        if self.capture is not None:
            return getattr(self.capture, "evidence_store", None)
        return None

    def _load_replay_grounding(self) -> str:
        value = self._context_value(
            ("grounding_context", "grounding", "load_grounding", "read_grounding"),
            default=None,
        )
        if value is None:
            raise self._replay_error("frozen replay is missing ecosystem grounding context")
        if isinstance(value, dict):
            value = value.get("text", value.get("grounding_context", value.get("grounding")))
        if value is None or not str(value).strip():
            raise self._replay_error("frozen replay grounding context has no text")
        return str(value)

    def _load_replay_gathering(self):
        """Restore gathered items and coverage without touching source clients."""
        payload = self._context_value(
            ("gathering", "gathered", "gathered_items", "load_gathering", "load_gathered_items"),
            default=None,
        )
        # ReplayContext's sealed bundle exposes one file per category and a
        # metadata file, rather than a mutable aggregate object.  Read those
        # bytes through its API so no source gatherer can be initialized.
        if payload is None and self.replay_context is not None:
            reader = getattr(self.replay_context, "read_gathered", None)
            if callable(reader):
                categories = {
                    category: reader(category)
                    for category in ("news", "research", "social", "reddit")
                }
                metadata_reader = getattr(self.replay_context, "read_json", None)
                metadata = {}
                if callable(metadata_reader):
                    metadata = metadata_reader("gathered/metadata.json") or {}
                payload = {
                    "categories": categories,
                    "collection_status": metadata.get("collection_status", {}),
                    "coverage": metadata.get("coverage", {}),
                }
        if payload is None:
            raise self._replay_error("frozen replay is missing the gathering snapshot")

        collection_status = {}
        coverage = {}
        categories = payload
        if isinstance(payload, tuple):
            if len(payload) >= 1:
                categories = payload[0]
            if len(payload) >= 2 and isinstance(payload[1], dict):
                collection_status = payload[1]
            if len(payload) >= 3 and isinstance(payload[2], dict):
                coverage = payload[2]
        elif isinstance(payload, dict):
            categories = payload.get("categories", payload.get("items", payload))
            collection_status = payload.get("collection_status", payload.get("status", {})) or {}
            coverage = payload.get("coverage", {}) or {}
            for key in ("coverage_date", "coverage_start", "coverage_end", "timezone"):
                if key in payload and key not in coverage:
                    coverage[key] = payload[key]

        if not isinstance(categories, dict):
            raise self._replay_error("frozen gathering snapshot has an invalid category shape")
        restored = {}
        for category, values in categories.items():
            if category not in {"news", "research", "social", "reddit"}:
                raise self._replay_error(f"frozen gathering has an unknown category {category!r}")
            if not isinstance(values, list):
                raise self._replay_error(f"frozen gathering category {category!r} is not a list")
            try:
                restored[category] = [
                    value if isinstance(value, CollectedItem) else CollectedItem.from_dict(value)
                    for value in values
                ]
            except Exception as exc:
                if _is_replay_integrity_error(exc):
                    raise
                raise self._replay_error(
                    f"frozen gathering category {category!r} contains an invalid item"
                ) from exc
        for category in ("news", "research", "social", "reddit"):
            restored.setdefault(category, [])
        self._replay_coverage = dict(coverage)
        if not collection_status and isinstance(payload, dict):
            collection_status = payload.get("collection_status", {}) or {}
        if not collection_status:
            raise self._replay_error("frozen replay is missing recorded collection health")
        missing_status = [
            category for category in ("news", "research", "social", "reddit")
            if category not in collection_status
        ]
        if missing_status:
            raise self._replay_error(
                f"frozen replay is missing collection health for: {', '.join(missing_status)}"
            )
        return restored, collection_status

    def _load_replay_precontinuity(self):
        payload = self._context_value(
            (
                "pre_continuity", "precontinuity", "analysis_pre_continuity",
                "load_pre_continuity", "read_precontinuity",
            ),
            default=None,
        )
        if payload is None:
            return None
        if isinstance(payload, dict):
            payload = payload.get("category_reports", payload.get("reports", payload))
        if not isinstance(payload, dict):
            raise self._replay_error("frozen pre-continuity snapshot has an invalid shape")
        try:
            unknown = set(payload) - {"news", "research", "social", "reddit"}
            if unknown:
                raise self._replay_error(
                    f"frozen pre-continuity has unknown categories: {sorted(unknown)}"
                )
            return {
                category: report if isinstance(report, CategoryReport) else CategoryReport.from_dict(report)
                for category, report in payload.items()
            }
        except Exception as exc:
            if _is_replay_integrity_error(exc):
                raise
            raise self._replay_error(
                "frozen pre-continuity snapshot contains an invalid report"
            ) from exc

    def _load_replay_hero(self):
        value = self._context_value(
            ("hero", "hero_checkpoint", "hero_image", "load_hero"),
            default=None,
        )
        if value is None and self.replay_context is not None:
            # The capture contract stores the original summary JSON.  Reuse its
            # recorded hero metadata when no separate hero checkpoint exists;
            # never initialize the image provider for this path.
            reader = getattr(self.replay_context, "read_original_output", None)
            if callable(reader):
                try:
                    summary = json.loads(reader("summary.json").decode("utf-8"))
                    if any(summary.get(key) for key in (
                        "hero_image_url", "hero_image_prompt", "hero_image_usage"
                    )):
                        value = {
                            "hero_image_url": summary.get("hero_image_url"),
                            "hero_image_prompt": summary.get("hero_image_prompt"),
                            "hero_image_usage": summary.get("hero_image_usage"),
                        }
                except Exception as exc:
                    if _is_replay_integrity_error(exc):
                        # An original output is optional for a filter-only
                        # comparison; keep the valid no-hero representation.
                        logger.debug("No recorded replay hero metadata: %s", exc)
        if value is None:
            # Missing image is a valid historical state; use the fixed no-image
            # representation and never initialize/call the image provider.
            return None
        if isinstance(value, str):
            return {"hero_image_url": value, "hero_image_prompt": None, "hero_image_usage": None}
        if isinstance(value, dict):
            return value
        raise self._replay_error("frozen hero snapshot has an invalid shape")

    def _capture_event(self, names, *args, **kwargs) -> None:
        """Call an optional observer without affecting production publication."""
        if self.capture is None:
            return
        for name in names:
            fn = getattr(self.capture, name, None)
            if not callable(fn):
                continue
            try:
                fn(*args, **kwargs)
            except TypeError:
                try:
                    fn(kwargs)
                except Exception as exc:
                    self._capture_failed = True
                    logger.warning("News shadow capture observer failed: %s", exc)
            except Exception as exc:
                self._capture_failed = True
                logger.warning("News shadow capture observer failed: %s", exc)
            return

    def _capture_begin(self) -> None:
        self._capture_event(
            ("begin_run", "start_run", "begin"),
            report_date=self.target_date,
            config_dir=self.config_dir,
            data_dir=self.data_dir,
            web_dir=self.web_dir,
        )
        if self.capture is None:
            return
        config = None
        if self.provider_config is not None:
            try:
                config = self.provider_config.model_dump(mode="json")
            except AttributeError:
                config = self.provider_config.dict()
        if config is not None:
            self._capture_event(
                ("capture_config", "capture_effective_config"), config
            )
        # Freeze only the pre-existing history, bounded by the report date.  The
        # observer's implementation records missing dates explicitly and never
        # treats them as current data.
        self._capture_event(
            ("capture_history", "capture_history_snapshot"),
            os.path.join(self.web_dir, "data"),
            target_date=self.target_date,
            search_documents_used=os.path.exists(
                os.path.join(self.web_dir, "data", "search-documents.json")
            ),
        )

    def _capture_phase0(self) -> None:
        model_releases = None
        resolved_ecosystem = None
        if self.replay_context is None:
            try:
                releases_path = getattr(self.ecosystem_manager, "releases_path", None)
                if releases_path and Path(releases_path).exists():
                    model_releases = Path(releases_path).read_bytes()
                resolved_ecosystem = getattr(self.ecosystem_manager, "context", None)
            except Exception as exc:
                logger.debug("Could not read model release state for capture: %s", exc)
        self._capture_event(
            ("record_grounding", "capture_grounding", "record_context"),
            grounding_context=self.grounding_context,
            model_releases=model_releases,
            resolved_ecosystem=resolved_ecosystem,
            target_date=self.target_date,
        )

    def _capture_gathering(self, gathered_items, collection_status) -> None:
        coverage = {}
        if self.gatherers:
            any_gatherer = next(iter(self.gatherers.values()))
            coverage = {
                "coverage_date": getattr(any_gatherer, "coverage_date", ""),
                "coverage_start": (
                    any_gatherer.start_time.isoformat()
                    if getattr(any_gatherer, "start_time", None) else ""
                ),
                "coverage_end": (
                    any_gatherer.end_time.isoformat()
                    if getattr(any_gatherer, "end_time", None) else ""
                ),
            }
        self._capture_event(
            ("record_gathering", "capture_gathering", "record_inputs"),
            {
                cat: [item.to_dict() for item in values]
                for cat, values in gathered_items.items()
            },
            collection_status=collection_status,
            coverage=coverage,
            report_date=self.target_date,
        )

    def _materialize_replay_history(self) -> None:
        """Expose sealed prior-day files to the incumbent continuity reader.

        ``ContinuityCoordinator`` predates ``ReplayContext`` and deliberately
        reads ``web/data`` directly.  A replay therefore materializes only the
        verified history files into its separate scratch web root; it never
        points that reader at the frozen bundle or the live checkout.
        """
        context = self.replay_context
        if context is None:
            return
        history_files = getattr(context, "history_files", None)
        read_bytes = getattr(context, "read_bytes", None)
        if not callable(history_files) or not callable(read_bytes):
            return
        try:
            paths = history_files(include_search_documents=True)
            for relative in paths:
                parts = Path(str(relative)).parts
                if not parts or parts[0] != "history":
                    raise self._replay_error(
                        f"frozen history path is outside the history root: {relative}"
                    )
                destination_parts = parts[1:]
                if not destination_parts:
                    continue
                destination = Path(self.web_dir) / "data" / Path(*destination_parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(read_bytes(str(relative)))
        except Exception as exc:
            if _is_replay_integrity_error(exc):
                raise
            raise self._replay_error(
                f"frozen history could not be materialized: {type(exc).__name__}"
            ) from exc

    def _get_today(self) -> str:
        """Get today's date as YYYY-MM-DD."""
        return datetime.now().strftime('%Y-%m-%d')

    async def run(self, resume_from: Optional[float] = None) -> OrchestratorResult:
        """
        Run the full pipeline.

        Args:
            resume_from: If set, load checkpoints for phases before this number
                         and re-run phases at and after this number.
                         E.g., resume_from=3 loads gathering + analysis, re-runs topic detection onward.

        Returns:
            OrchestratorResult with all analysis.
        """
        logger.info(f"Starting orchestrator run for {self.target_date}")
        if resume_from is not None:
            logger.info(f"Resuming from phase {resume_from} (loading earlier phases from checkpoint)")
        start_time = datetime.now()

        # Initialize cost tracking with the ACTUAL model, so reports and the
        # replay price against the right schedule instead of the tracker's
        # Opus default (the 2026-08-22 run billed free ox-alpha at $11.63).
        cost_model = (self.provider_config.llm.model
                      if self.provider_config else None) or "claude-5-opus-aws"
        cost_tracker = reset_tracker(model=cost_model)
        cost_tracker.start()

        # Arm replay capture on the same origin as the cost tracker, so every
        # timestamp in the replay is measured from the true start of the run.
        get_recorder().begin_run(self.target_date)
        self._capture_begin()

        # Initialize phase tracker
        phases = PhaseTracker()
        # Reachable from _save_checkpoint so every checkpoint automatically
        # carries the completed-phase windows for faithful resume replays.
        self._phases = phases

        # Phase 0: Ecosystem Context. Frozen replay restores the exact bytes and
        # deliberately skips the live catalog refresh.
        phases.start_phase("Phase 0: Ecosystem Context")
        try:
            logger.info("Phase 0: Loading ecosystem context...")
            if self.replay_context is not None:
                self.grounding_context = self._load_replay_grounding()
            else:
                from datetime import date as date_type
                report_date = date_type.fromisoformat(self.target_date)
                self.grounding_context = await self.ecosystem_manager.initialize(report_date)
            ctx_len = len(self.grounding_context) if self.grounding_context else 0
            self._capture_phase0()
            phases.end_phase('success', details=f"{ctx_len} chars")
        except Exception as e:
            if _is_replay_integrity_error(e):
                phases.end_phase('failed', error=str(e))
                raise
            logger.warning(f"Ecosystem context failed: {e}")
            self.grounding_context = None
            phases.end_phase('partial', error=str(e))

        # Phase 1: Parallel Gathering
        if self.replay_context is not None:
            phases.start_phase("Phase 1: Gathering")
            gathered_items, collection_status = self._load_replay_gathering()
            total_items = sum(len(items) for items in gathered_items.values())
            phases.end_phase('success', details=f"frozen snapshot ({total_items} items)")
        elif resume_from is not None and resume_from > 1:
            checkpoint = self._load_checkpoint('gathering')
            self._absorb_replay_bundle(checkpoint)
            if not checkpoint:
                raise RuntimeError("Cannot resume: no checkpoint for Phase 1 (gathering)")
            gathered_items = self._restore_gathered_items(checkpoint)
            collection_status = checkpoint.get('collection_status', {})
            total_items = sum(len(items) for items in gathered_items.values())
            self._restore_or_skip_phase(phases, "Phase 1: Gathering", checkpoint, f"loaded from checkpoint ({total_items} items)")
        else:
            phases.start_phase("Phase 1: Gathering")
            try:
                logger.info("Phase 1: Gathering from all sources...")
                gathered_items, collection_status = await self._gather_all()
                total_items = sum(len(items) for items in gathered_items.values())
                degraded = any(
                    s.get('status') in ('failed', 'partial')
                    for s in collection_status.values()
                )
                status = 'partial' if degraded else 'success'
                phases.end_phase(status, details=f"{total_items} items")
                self._save_checkpoint('gathering', {
                    'collection_status': collection_status,
                    'categories': {cat: [item.to_dict() for item in items] for cat, items in gathered_items.items()}
                })
                self._capture_gathering(gathered_items, collection_status)
            except Exception as e:
                phases.end_phase('failed', error=str(e))
                raise

        # Phase 2: Parallel Analysis (with grounding context)
        # Preserve the gathering checkpoint, but do not buy analysis for a
        # report that cannot be published. This also applies to resumed runs.
        #
        # The policy lives in scripts/reddit_gate_policy.py so this pre-filter
        # and the publish validator cannot drift apart (2026-10-15: four runs
        # died here over one degraded subreddit the validator would have
        # published — 537 posts, 14/15 subs at full volume).
        reddit_status = collection_status.get('reddit', {})
        reddit_ok, reddit_reason = reddit_gate_ok(
            reddit_status.get('status'),
            reddit_status.get('count', len(gathered_items.get('reddit') or [])),
        )
        if not reddit_ok:
            raise RuntimeError('Required Reddit collection is empty or incomplete: '
                               + (reddit_status.get('error') or reddit_reason or 'no healthy Reddit collection'))
        if reddit_status.get('status') == 'partial':
            logger.warning(
                "    Proceeding with partial Reddit collection (%s posts, floor %s): %s",
                reddit_status.get('count'), REDDIT_MIN_PUBLISH_COUNT,
                reddit_status.get('error') or 'unspecified degradation',
            )

        if resume_from is not None and resume_from > 2:
            checkpoint = self._load_checkpoint('analysis')
            self._absorb_replay_bundle(checkpoint)
            if not checkpoint:
                raise RuntimeError("Cannot resume: no checkpoint for Phase 2 (analysis)")
            category_reports = self._restore_category_reports(checkpoint)
            try:
                staleness_checker = StalenessChecker(
                    config_dir=self.config_dir,
                    target_date=self.target_date,
                    web_dir=self.web_dir,
                    evidence_store=self._evidence_dependency(),
                    replay_context=self.replay_context,
                )
                category_reports = staleness_checker.process(category_reports)
            except Exception as e:
                if _is_replay_integrity_error(e):
                    raise
                logger.warning(f"Resume freshness repair failed (non-fatal): {e}")
            total_analyzed = sum(len(r.all_items) for r in category_reports.values())
            self._restore_or_skip_phase(phases, "Phase 2: Analysis", checkpoint, f"loaded from checkpoint ({total_analyzed} items)")
            self._restore_or_skip_phase(phases, "Phase 2.5: Continuity Detection", checkpoint, "loaded from checkpoint")
        else:
            phases.start_phase("Phase 2: Analysis")
            try:
                logger.info("Phase 2: Analyzing all categories...")
                category_reports = await self._analyze_all(gathered_items)
                total_analyzed = sum(len(r.all_items) for r in category_reports.values())
                # An analyzer that lost its reduce pass or a map batch still
                # returns a CategoryReport, so "no exception" is not the same as
                # "complete". Surface it as `partial` rather than `success`.
                analysis_degradations = [
                    f"{name}: {note}"
                    for name, report in category_reports.items()
                    for note in getattr(report, 'degradations', [])
                ]
                if analysis_degradations:
                    self.degradations.extend(analysis_degradations)
                    logger.error(
                        "Phase 2 completed DEGRADED: %s", "; ".join(analysis_degradations)
                    )
                    phases.end_phase(
                        'partial',
                        error="; ".join(analysis_degradations),
                        details=f"{total_analyzed} items",
                    )
                else:
                    phases.end_phase('success', details=f"{total_analyzed} items")
            except Exception as e:
                phases.end_phase('failed', error=str(e))
                raise

            # Preserve the exact map/reduce output before continuity and
            # freshness mutate reports. A candidate can then reuse unaffected
            # categories while the joint continuity pass still sees all four.
            self._save_checkpoint('analysis_pre_continuity', {
                'category_reports': {
                    cat: report.to_dict() for cat, report in category_reports.items()
                }
            })
            self._capture_event(
                ("record_pre_continuity", "capture_pre_continuity"),
                category_reports={
                    cat: report.to_dict() for cat, report in category_reports.items()
                },
            )

            # Phase 2.5: Continuity Detection
            phases.start_phase("Phase 2.5: Continuity Detection")
            try:
                logger.info("Phase 2.5: Detecting story continuations...")
                if self.replay_context is not None:
                    self._materialize_replay_history()
                from .continuity import ContinuityCoordinator
                continuity_coordinator = ContinuityCoordinator(
                    async_client=self.async_client,
                    web_dir=self.web_dir,
                    target_date=self.target_date,
                    lookback_days=2
                )
                category_reports = await continuity_coordinator.process(category_reports)
                phases.end_phase('success')
            except Exception as e:
                if _is_replay_integrity_error(e):
                    phases.end_phase('failed', error=str(e))
                    raise
                logger.warning(f"Continuity detection failed: {e}")
                phases.end_phase('failed', error=str(e))

            # Phase 2.7: Staleness Check (deterministic, no LLM calls)
            phases.start_phase("Phase 2.7: Staleness Check")
            try:
                logger.info("Phase 2.7: Checking for stale model release coverage...")
                staleness_checker = StalenessChecker(
                    config_dir=self.config_dir,
                    target_date=self.target_date,
                    web_dir=self.web_dir,
                    evidence_store=self._evidence_dependency(),
                    replay_context=self.replay_context,
                )
                category_reports = staleness_checker.process(category_reports)
                phases.end_phase('success')
            except Exception as e:
                if _is_replay_integrity_error(e):
                    phases.end_phase('failed', error=str(e))
                    raise
                logger.warning(f"Staleness check failed (non-fatal): {e}")
                phases.end_phase('failed', error=str(e))

            # Save analysis checkpoint (post-continuity + staleness)
            self._save_checkpoint('analysis', {
                'category_reports': {cat: report.to_dict() for cat, report in category_reports.items()}
            })

        # Phase 3: Cross-Category Topic Detection
        if resume_from is not None and resume_from > 3:
            checkpoint = self._load_checkpoint('topics')
            self._absorb_replay_bundle(checkpoint)
            if not checkpoint:
                raise RuntimeError("Cannot resume: no checkpoint for Phase 3 (topics)")
            top_topics = self._restore_top_topics(checkpoint)
            topic_thinking = checkpoint.get('thinking', '')
            self._restore_or_skip_phase(phases, "Phase 3: Topic Detection", checkpoint, f"loaded from checkpoint ({len(top_topics)} topics)")
        else:
            phases.start_phase("Phase 3: Topic Detection")
            try:
                logger.info("Phase 3: Detecting cross-category topics...")
                top_topics, topic_thinking = await self._detect_cross_category_topics(category_reports)
                if top_topics:
                    phases.end_phase('success', details=f"{len(top_topics)} topics")
                else:
                    phases.end_phase('failed', error="no topics detected")
            except Exception as e:
                if _is_replay_integrity_error(e):
                    phases.end_phase('failed', error=str(e))
                    raise
                logger.error(f"Topic detection failed: {e}")
                top_topics = []
                topic_thinking = f"Error: {e}"
                phases.end_phase('failed', error=str(e))

            self._save_checkpoint('topics', {
                'top_topics': [asdict(t) for t in top_topics],
                'thinking': topic_thinking
            })

        # Phase 4: Generate Executive Summary
        if resume_from is not None and resume_from > 4.5:
            checkpoint = self._load_summary_checkpoint()
            executive_summary, summary_thinking, top_topics = self._restore_summary_checkpoint(
                checkpoint, category_reports, top_topics
            )
            self._restore_or_skip_phase(phases, "Phase 4: Executive Summary", checkpoint, "loaded from checkpoint")
            self._restore_or_skip_phase(phases, "Phase 4.5: Link Enrichment", checkpoint, "loaded from checkpoint")
        elif resume_from is not None and resume_from > 4:
            # Enrichment repair (--resume-from 4.5). 2026-09-04: the published
            # report lost its internal links on the executive summary and three
            # category summaries, and nothing else about the day was wrong. Yet
            # this resume point re-generated the executive summary and the hero
            # image -- paying to replace good content in order to fix bad. Keep
            # everything Phase 4 produced and re-ask only for the texts that
            # still carry no link.
            checkpoint = self._load_summary_checkpoint()
            executive_summary, summary_thinking, top_topics = self._restore_summary_checkpoint(
                checkpoint, category_reports, top_topics
            )
            self._restore_or_skip_phase(
                phases, "Phase 4: Executive Summary", checkpoint,
                "loaded from checkpoint (enrichment repair)"
            )
            executive_summary, top_topics = await self._run_link_enrichment(
                phases, executive_summary, category_reports, top_topics,
                only_unlinked=True
            )
            self._save_summary_checkpoint(
                executive_summary, summary_thinking, category_reports, top_topics
            )
        else:
            phases.start_phase("Phase 4: Executive Summary")
            try:
                logger.info("Phase 4: Generating executive summary...")
                executive_summary, summary_thinking = await self._generate_executive_summary(
                    category_reports, top_topics
                )
                if executive_summary and not executive_summary.startswith("Executive summary generation failed"):
                    phases.end_phase('success')
                else:
                    phases.end_phase('failed', error="generation failed")
            except Exception as e:
                if _is_replay_integrity_error(e):
                    phases.end_phase('failed', error=str(e))
                    raise
                executive_summary = f"Executive summary generation failed: {e}"
                summary_thinking = f"Error: {e}"
                phases.end_phase('failed', error=str(e))

            executive_summary, top_topics = await self._run_link_enrichment(
                phases, executive_summary, category_reports, top_topics,
                only_unlinked=False
            )

            self._save_summary_checkpoint(
                executive_summary, summary_thinking, category_reports, top_topics
            )

        # Phase 4.6: Ecosystem Enrichment (detect new model releases from news)
        if self.replay_context is not None:
            # Enrichment is an output-side mutation. A frozen replay uses its
            # recorded branch state and never refreshes or writes the live
            # ecosystem catalog.
            phases.skip_phase("Phase 4.6: Ecosystem Enrichment", "frozen replay state")
        elif resume_from is None or resume_from <= 4.6:
            if self.ecosystem_manager and 'news' in category_reports:
                phases.start_phase("Phase 4.6: Ecosystem Enrichment")
                try:
                    logger.info("Phase 4.6: Enriching ecosystem context from news...")
                    news_items = category_reports['news'].all_items
                    enrichment_result = await self.ecosystem_manager.enrich_from_news(
                        news_items, self.async_client
                    )
                    updates = enrichment_result.get('updates_made', 0)
                    if updates > 0:
                        logger.info(f"  Added {updates} new model releases")
                        phases.end_phase('success', details=f"{updates} new releases")
                    else:
                        phases.end_phase('success', details="no new releases")
                except Exception as e:
                    if _is_replay_integrity_error(e):
                        phases.end_phase('failed', error=str(e))
                        raise
                    logger.warning(f"Ecosystem enrichment failed: {e}")
                    phases.end_phase('failed', error=str(e))
            else:
                phases.skip_phase("Phase 4.6: Ecosystem Enrichment", "no news data or manager unavailable")
        else:
            self._restore_or_skip_phase(phases, "Phase 4.6: Ecosystem Enrichment", checkpoint, "loaded from checkpoint")

        # Phase 4.7: Hero Image Generation
        hero_image_url = None
        hero_image_prompt = None
        hero_image_usage = None

        # Any resume past Phase 4 reuses the hero this date already published,
        # when one was checkpointed -- except --resume-from 4.7, which names
        # this phase and therefore re-runs it. The enrichment repair
        # (--resume-from 4.5) is the reason this exists: regenerating is a paid
        # image call that replaces an image the site is already serving.
        hero_checkpoint = (
            self._load_replay_hero()
            if self.replay_context is not None
            else self._load_hero_checkpoint(resume_from)
        )

        # Build hero topics - use top_topics, or fall back to category themes
        hero_topics = top_topics
        hero_fallback_used = False
        if not hero_checkpoint and not hero_topics and category_reports:
            hero_topics = self._build_fallback_hero_topics(category_reports)
            hero_fallback_used = bool(hero_topics)

        if hero_checkpoint:
            hero_image_url = hero_checkpoint.get('hero_image_url')
            hero_image_prompt = hero_checkpoint.get('hero_image_prompt')
            hero_image_usage = hero_checkpoint.get('hero_image_usage')
            logger.info(f"Phase 4.7: Reusing checkpointed hero image: {hero_image_url}")
            self._restore_or_skip_phase(phases, "Phase 4.7: Hero Image", hero_checkpoint, "loaded from checkpoint")
        elif self.replay_context is None and (resume_from is None or resume_from <= 4.7):
            if self.hero_generator and hero_topics:
                phases.start_phase("Phase 4.7: Hero Image")
                try:
                    logger.info("Phase 4.7: Generating hero image...")
                    if hero_fallback_used:
                        logger.info("  Using category themes as fallback (topic detection produced no topics)")
                    from pathlib import Path
                    hero_result = await self.hero_generator.generate(
                        top_topics=hero_topics,
                        date=self.target_date,
                        output_dir=Path(self.web_dir)
                    )
                    if hero_result:
                        hero_image_url = hero_result['path']
                        hero_file = Path(self.web_dir) / "data" / self.target_date / "hero.webp"
                        if hero_file.exists():
                            mtime = int(hero_file.stat().st_mtime)
                            hero_image_url = f"{hero_image_url}?v={mtime}"
                        hero_image_prompt = hero_result['prompt']
                        # Absent when the provider reported no usage; the replay
                        # renders "n/a" in that case rather than a fabricated $0.
                        hero_image_usage = hero_result.get('usage')
                        logger.info(f"Hero image generated: {hero_image_url}")
                        if hero_fallback_used:
                            phases.end_phase('partial', details="used category themes as fallback")
                        else:
                            phases.end_phase('success')
                        # Saved after end_phase so the checkpoint carries this
                        # phase's own measured window for a resumed replay.
                        self._save_checkpoint('hero', {
                            'hero_image_url': hero_image_url,
                            'hero_image_prompt': hero_image_prompt,
                            'hero_image_usage': hero_image_usage,
                        })
                    else:
                        logger.warning("Hero image generation returned no result")
                        phases.end_phase('failed', error="no result returned")
                except Exception as e:
                    logger.error(f"Hero image generation failed: {e}")
                    phases.end_phase('failed', error=str(e))
            else:
                if not self.hero_generator:
                    phases.skip_phase("Phase 4.7: Hero Image", "generator not available")
                elif not hero_topics:
                    phases.skip_phase("Phase 4.7: Hero Image", "no topics")
        elif self.replay_context is not None:
            phases.skip_phase("Phase 4.7: Hero Image", "no recorded hero")
        else:
            # Legacy fallback for a run whose checkpoints predate the `hero`
            # one: there is no image to restore, so this records the phase off
            # the summary checkpoint and leaves hero_image_url None -- which is
            # what --resume-from 4.8+ has always done.
            self._restore_or_skip_phase(phases, "Phase 4.7: Hero Image", checkpoint, "loaded from checkpoint")

        # Phase 5: Assemble Result
        phases.start_phase("Phase 5: Assembly")
        logger.info("Phase 5: Assembling final result...")
        total_collected = sum(len(items) for items in gathered_items.values())
        total_analyzed = sum(len(report.all_items) for report in category_reports.values())

        # Get coverage from the frozen input manifest during replay. A replay has
        # no gatherers by design, and deriving dates from current wall-clock
        # state would silently change the report's meaning.
        if self.replay_context is not None:
            coverage_date = self._replay_coverage.get("coverage_date", "")
            coverage_start = self._replay_coverage.get(
                "coverage_start", self._replay_coverage.get("start", "")
            )
            coverage_end = self._replay_coverage.get(
                "coverage_end", self._replay_coverage.get("end", "")
            )
            if not (coverage_date and coverage_start and coverage_end):
                # Older compatible bundles may carry coverage only in the
                # verified manifest.  Use that recorded value rather than
                # consulting a gatherer or deriving a new wall-clock window.
                frozen_coverage = self._context_value(
                    ("frozen_coverage",), default=None
                )
                if isinstance(frozen_coverage, dict):
                    coverage_date = coverage_date or frozen_coverage.get("coverage_date", "")
                    coverage_start = coverage_start or frozen_coverage.get("start", "")
                    coverage_end = coverage_end or frozen_coverage.get("end", "")
        else:
            # Get coverage info from any gatherer (all have the same dates)
            any_gatherer = next(iter(self.gatherers.values()))
            coverage_date = getattr(any_gatherer, 'coverage_date', '')
            coverage_start = any_gatherer.start_time.isoformat() if any_gatherer.start_time else ''
            coverage_end = any_gatherer.end_time.isoformat() if any_gatherer.end_time else ''

        result = OrchestratorResult(
            date=self.target_date,
            executive_summary=executive_summary,
            top_topics=top_topics,
            category_reports=category_reports,
            total_items_collected=total_collected,
            total_items_analyzed=total_analyzed,
            coverage_date=coverage_date,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            collection_status=collection_status,
            hero_image_url=hero_image_url,
            hero_image_prompt=hero_image_prompt,
            hero_image_usage=hero_image_usage,
            phase_status=phases.to_dict(),
            degradations=list(self.degradations),
            orchestrator_thinking=f"Topic Detection:\n{topic_thinking}\n\nSummary:\n{summary_thinking}"
        )

        # Save result
        self._save_result(result)
        phases.end_phase('success')

        # Stop cost tracking
        cost_tracker.stop()

        elapsed = (datetime.now() - start_time).total_seconds()
        logger.info(f"Orchestrator run completed in {elapsed:.1f}s")
        logger.info(f"  - Total collected: {total_collected}")
        logger.info(f"  - Total analyzed: {total_analyzed}")
        logger.info(f"  - Top topics: {len(top_topics)}")

        # Log collection status summary
        self._log_collection_status(collection_status)

        # Print phase summary before cost report
        print("\n" + phases.get_summary())

        # Print cost report
        print("\n" + cost_tracker.get_summary())

        # Save cost report
        cost_report_path = os.path.join(
            self.data_dir, 'processed',
            f"cost_report_{self.target_date}.json"
        )
        cost_tracker.save_report(cost_report_path)

        return result

    async def _run_link_enrichment(
        self,
        phases: PhaseTracker,
        executive_summary: str,
        category_reports: Dict[str, CategoryReport],
        top_topics: List[TopTopic],
        only_unlinked: bool = False,
    ) -> Tuple[str, List[TopTopic]]:
        """Phase 4.5: add internal links to the summaries and topic descriptions.

        Shared by the fresh run and the `--resume-from 4.5` repair, which passes
        only_unlinked=True so a text that already carries links is left exactly
        as published instead of being re-asked for (and re-billed).

        Enriched category summaries are written back onto `category_reports` in
        place; the executive summary and topics come back as the return value.
        """
        phases.start_phase("Phase 4.5: Link Enrichment")
        try:
            logger.info("Phase 4.5: Enriching summaries with internal links...")
            enricher = LinkEnricher(self.async_client, self.target_date, prompt_accessor=self.prompt_accessor)
            executive_summary, enriched_category_summaries, top_topics = await enricher.enrich_all(
                executive_summary, category_reports, top_topics,
                only_unlinked=only_unlinked
            )
            for category, enriched_summary in enriched_category_summaries.items():
                if category in category_reports:
                    category_reports[category].category_summary = enriched_summary
            # `enrich_all` returns readable prose on every failure path, so
            # the return value alone cannot distinguish enriched from
            # unenriched -- ask the enricher what it lost.
            enrichment_degradations = list(getattr(enricher, 'degradations', []))
            if enrichment_degradations:
                self.degradations.extend(
                    f"link_enrichment {note}" for note in enrichment_degradations
                )
                logger.error(
                    "Phase 4.5 completed DEGRADED, %d summar(ies)/topic(s) unenriched: %s",
                    len(enrichment_degradations),
                    "; ".join(enrichment_degradations),
                )
                phases.end_phase('partial', error="; ".join(enrichment_degradations))
            else:
                phases.end_phase('success')
        except Exception as e:
            if _is_replay_integrity_error(e):
                phases.end_phase('failed', error=str(e))
                raise
            logger.warning(f"Link enrichment failed: {e}")
            self.degradations.append(f"link_enrichment failed entirely: {type(e).__name__}")
            phases.end_phase('failed', error=str(e))

        return executive_summary, top_topics

    def _load_summary_checkpoint(self) -> dict:
        """Load the Phase 4/4.5 checkpoint, or refuse to resume without it."""
        checkpoint = self._load_checkpoint('summary')
        self._absorb_replay_bundle(checkpoint)
        if not checkpoint:
            raise RuntimeError("Cannot resume: no checkpoint for Phase 4 (summary)")
        return checkpoint

    def _restore_summary_checkpoint(
        self,
        checkpoint: dict,
        category_reports: Dict[str, CategoryReport],
        top_topics: List[TopTopic],
    ) -> Tuple[str, str, List[TopTopic]]:
        """Put a saved Phase 4/4.5 result back into this run's state.

        Shared by the two resume paths that start from a saved executive
        summary: a plain resume past Phase 4.5, and the 4.5 enrichment repair,
        which then re-enriches only what is still unlinked.

        Category summaries are written back onto `category_reports` in place;
        the executive summary, its thinking, and the topics are returned.
        """
        executive_summary = checkpoint.get('executive_summary', '')
        summary_thinking = checkpoint.get('thinking', '')
        # Restore enriched category summaries
        enriched_summaries = checkpoint.get('enriched_category_summaries', {})
        for category, enriched_summary in enriched_summaries.items():
            if category in category_reports:
                category_reports[category].category_summary = enriched_summary
        # Restore enriched topic descriptions
        enriched_topics = checkpoint.get('enriched_topics', [])
        if enriched_topics:
            top_topics = self._restore_top_topics({'top_topics': enriched_topics})
        return executive_summary, summary_thinking, top_topics

    def _save_summary_checkpoint(
        self,
        executive_summary: str,
        summary_thinking: str,
        category_reports: Dict[str, CategoryReport],
        top_topics: List[TopTopic],
    ) -> None:
        """Save the post-enrichment Phase 4/4.5 state."""
        self._save_checkpoint('summary', {
            'executive_summary': executive_summary,
            'thinking': summary_thinking,
            'enriched_category_summaries': {cat: report.category_summary for cat, report in category_reports.items()},
            'enriched_topics': [asdict(t) for t in top_topics]
        })

    def _load_hero_checkpoint(self, resume_from: Optional[float]) -> Optional[dict]:
        """The hero this date already generated, when a resume can reuse it.

        Only for a resume past Phase 4 -- a fresh run has no published hero to
        keep -- and only when the checkpoint actually names an image; a payload
        without one would silently publish the day with no hero.

        `--resume-from 4.7` is the exception, and it is the deliberate one:
        naming Phase 4.7 has always meant "run Phase 4.7", so it stays the entry
        point for regenerating a hero. Restoring there too would have left no
        resume point at all that regenerates once a hero.json exists, silently
        inverting the flag's own help text (2026-09-04 review).
        """
        if resume_from is None or resume_from <= 4 or resume_from == 4.7:
            return None
        checkpoint = self._load_checkpoint('hero')
        if not isinstance(checkpoint, dict) or not checkpoint.get('hero_image_url'):
            return None
        return checkpoint

    def _build_fallback_hero_topics(self, category_reports: Dict[str, CategoryReport]) -> List[TopTopic]:
        """Build fallback hero topics from category themes when topic detection fails."""
        all_themes = []
        for category, report in category_reports.items():
            for theme in report.themes[:3]:  # Top 3 per category
                all_themes.append((theme, category))

        # Deduplicate by name (case-insensitive)
        seen_names = set()
        unique_themes = []
        for theme, category in all_themes:
            key = theme.name.lower().strip()
            if key not in seen_names:
                seen_names.add(key)
                unique_themes.append((theme, category))

        # Sort by importance, take top 6
        unique_themes.sort(key=lambda x: x[0].importance, reverse=True)
        unique_themes = unique_themes[:6]

        fallback_topics = []
        for theme, category in unique_themes:
            fallback_topics.append(TopTopic(
                name=theme.name,
                description=theme.description,
                description_html=self._markdown_links_to_html(theme.description),
                category_breakdown={category: theme.item_count},
                representative_items=[],
                importance=theme.importance
            ))

        if fallback_topics:
            logger.info(f"  Built {len(fallback_topics)} fallback hero topics from category themes")
        return fallback_topics

    # --- Checkpoint Methods ---

    def _checkpoint_dir(self) -> str:
        """Get checkpoint directory for current date."""
        path = os.path.join(self.data_dir, 'checkpoints', self.target_date)
        os.makedirs(path, exist_ok=True)
        return path

    def _save_checkpoint(self, phase: str, data: dict, phase_timings=None):
        """Save checkpoint data for a phase.

        ``phase_timings`` (PhaseTracker.export_timings()) rides along so a
        resumed run can replay the loaded phases with their original measured
        windows -- see _restore_or_skip_phase. When omitted, the run()'s live
        tracker (self._phases) is used.
        """
        if phase_timings is None:
            tracker = getattr(self, '_phases', None)
            if tracker is not None:
                phase_timings = tracker.export_timings()
        if phase_timings:
            data['_phase_timings'] = phase_timings

        # Replay bundle: the LLM calls made so far, so a resumed run can put the
        # agents that ran in THIS process back on stage. Without it a
        # --resume-from run replays checkpoint-loaded phases as correctly-sized
        # but empty windows -- the recorder is memory-only and dies with the
        # process, so on 2026-08-24 a resume from phase 3 published a replay with
        # no analyzers and no continuity agent at all. Best-effort: a replay
        # bundle must never cost us a checkpoint.
        try:
            data['_replay'] = self._export_replay_bundle()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"  Could not attach replay bundle to {phase} checkpoint: {e}")

        filepath = os.path.join(self._checkpoint_dir(), f"{phase}.json")
        try:
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            logger.info(f"  Checkpoint saved: {phase}")
        except Exception as e:
            logger.warning(f"  Failed to save checkpoint for {phase}: {e}")

    @property
    def restored_replay(self) -> Optional[Dict[str, Any]]:
        """Replay bundle recovered from a checkpoint, or None for a fresh run.

        Deliberately not on OrchestratorResult: it carries spans and prompt text
        and would bloat every orchestrator_result_*.json for data nothing but
        the replay generator reads.
        """
        return self._restored_replay

    @staticmethod
    def _cost_row_key(row: Any) -> tuple:
        """Identity of a cost row, for de-duplicating a merged bundle.

        Cost rows carry no id at all (`APICallRecord` in agents/cost_tracker.py)
        and the replay generator pairs them with spans by caller and order
        rather than by key, so there is nothing authoritative to reuse. The
        microsecond `datetime.now()` stamp plus the caller and the token counts
        is unique in practice.
        """
        if not isinstance(row, dict):
            return ('', '', None, None, None)
        return (
            row.get('timestamp'), row.get('caller'), row.get('model'),
            row.get('input_tokens'), row.get('output_tokens'),
        )

    def _export_replay_bundle(self) -> Dict[str, Any]:
        """Recorder spans + cost rows so far, for a resuming run to merge back.

        Cumulative on purpose. A bundle absorbed from the checkpoint we resumed
        from is folded back in, so re-saving a checkpoint can only ever widen it.
        Without that, `--resume-from 4.5` rewrote summary.json's bundle with just
        the two or three enrichment calls this process made, and the NEXT resume
        of that date restored the stunted bundle and published a replay with no
        gatherers, no analyzers and no Phase 4 agent -- the 2026-08-24 regression
        this mechanism exists to prevent (2026-09-04 review of the repair mode).

        Absolute anchors travel with them (`t0_epoch` for the spans, each cost
        row's ISO `timestamp`) because the merged timeline a resumed run builds
        has a different origin -- the generator rebases against the restored
        phase windows rather than assuming either process's clock. A bundle
        carries exactly ONE `t0_epoch` and the generator reads it to turn every
        span offset back into an absolute epoch, so restored spans are
        re-expressed against this process's origin (their offsets go negative;
        the absolute instant they name is unchanged, which is all that matters).

        Span ids are a per-process counter that restarts at ``c001``, so a
        restored span can collide with a live one while being a different call
        entirely. Dropping it by id would delete the very history this method
        exists to keep, so a collision is re-keyed instead; only a span that is
        genuinely the same call is dropped.
        """
        snapshot = get_recorder().snapshot()
        t0_epoch = snapshot.get('t0_epoch')
        spans = list(snapshot.get('calls') or [])
        rows = list((get_tracker().get_json_report() or {}).get('calls') or [])

        restored = getattr(self, '_restored_replay', None)
        if not isinstance(restored, dict):
            return {'t0_epoch': t0_epoch, 'spans': spans, 'cost_calls': rows}

        restored_t0 = restored.get('t0_epoch')
        if t0_epoch is None:
            # This process recorded nothing, so it has no spans of its own and
            # no origin to offer; keep the restored frame rather than orphan
            # every restored offset.
            t0_epoch = restored_t0
            shift_ms = 0.0
        elif restored_t0 is None:
            shift_ms = 0.0  # unanchored bundle: no way to rebase, keep as captured
        else:
            shift_ms = (float(restored_t0) - float(t0_epoch)) * 1000.0

        taken_ids = {s.get('id') for s in spans if isinstance(s, dict) and s.get('id')}
        seen_spans = {
            (s.get('id'), s.get('caller'), s.get('queued_ms'), s.get('end_ms'))
            for s in spans if isinstance(s, dict)
        }
        merged_spans: List[Dict[str, Any]] = []
        for span in (restored.get('spans') or []):
            if not isinstance(span, dict):
                continue
            identity = (span.get('id'), span.get('caller'),
                        span.get('queued_ms'), span.get('end_ms'))
            if identity in seen_spans:
                continue  # the same call twice -- a bundle absorbed twice
            seen_spans.add(identity)
            span = dict(span)
            if shift_ms:
                for field in ('queued_ms', 'start_ms', 'end_ms', 'first_token_ms'):
                    value = span.get(field)
                    if value is not None:
                        span[field] = int(round(float(value) + shift_ms))
                if isinstance(span.get('deltas'), dict):
                    deltas = dict(span['deltas'])
                    deltas['t'] = [int(round(float(stamp) + shift_ms))
                                   for stamp in deltas.get('t', [])]
                    span['deltas'] = deltas
            span_id = span.get('id')
            if span_id:
                while span_id in taken_ids:
                    span_id = f"r{span_id}"
                span['id'] = span_id
                taken_ids.add(span_id)
            merged_spans.append(span)

        seen_rows = {self._cost_row_key(r) for r in rows}
        merged_rows: List[Dict[str, Any]] = []
        for row in (restored.get('cost_calls') or []):
            key = self._cost_row_key(row)
            if key in seen_rows:
                continue
            seen_rows.add(key)
            merged_rows.append(row)

        # Restored first: both lists are chronological, and everything restored
        # happened before anything this process did.
        return {
            't0_epoch': t0_epoch,
            'spans': merged_spans + spans,
            'cost_calls': merged_rows + rows,
        }

    def _absorb_replay_bundle(self, checkpoint: Optional[dict]) -> None:
        """Keep the replay bundle from a checkpoint we are resuming from.

        Bundles are cumulative -- each checkpoint snapshots everything recorded
        up to it, and _export_replay_bundle folds this one back in when the
        checkpoint is re-saved -- so the newest one loaded is the complete set
        and simply replaces any earlier one.
        """
        if not isinstance(checkpoint, dict):
            return
        bundle = checkpoint.get('_replay')
        if not isinstance(bundle, dict):
            return
        spans = bundle.get('spans') or []
        rows = bundle.get('cost_calls') or []
        if not spans and not rows:
            return
        self._restored_replay = bundle
        logger.info(
            f"  Replay: restored {len(rows)} call(s) from checkpoint "
            f"so resumed phases keep their agents"
        )

    def _load_checkpoint(self, phase: str) -> Optional[dict]:
        """Load checkpoint data for a phase. Returns None if missing or corrupt."""
        filepath = os.path.join(self._checkpoint_dir(), f"{phase}.json")
        if not os.path.exists(filepath):
            return None
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
            logger.info(f"  Checkpoint loaded: {phase}")
            return data
        except Exception as e:
            logger.warning(f"  Failed to load checkpoint for {phase}: {e}")
            return None

    def _restore_or_skip_phase(self, phases, name: str,
                               checkpoint: dict, details: str):
        """Register a checkpoint-loaded phase, keeping its real timing.

        Legacy checkpoints predate _phase_timings; they fall back to the
        old zero-width skip record.
        """
        timing = (checkpoint.get('_phase_timings') or {}).get(name)
        if timing and timing.get('start_time'):
            phases.restore_phase(name, timing, details=details)
        else:
            phases.skip_phase(name, details)

    def _restore_gathered_items(self, checkpoint: dict) -> Dict[str, List[CollectedItem]]:
        """Restore gathered items from checkpoint data."""
        result = {}
        for category, items_data in checkpoint.get('categories', {}).items():
            result[category] = [CollectedItem.from_dict(item) for item in items_data]
        return result

    def _restore_category_reports(self, checkpoint: dict) -> Dict[str, CategoryReport]:
        """Restore CategoryReport objects from checkpoint data."""
        result = {}
        for category, report_data in checkpoint.get('category_reports', {}).items():
            result[category] = CategoryReport.from_dict(report_data)
        return result

    def _restore_top_topics(self, checkpoint: dict) -> List[TopTopic]:
        """Restore TopTopic objects from checkpoint data."""
        topics = []
        for topic_data in checkpoint.get('top_topics', []):
            topics.append(TopTopic(
                name=topic_data.get('name', ''),
                description=topic_data.get('description', ''),
                description_html=topic_data.get('description_html', ''),
                category_breakdown=topic_data.get('category_breakdown', {}),
                representative_items=topic_data.get('representative_items', []),
                importance=topic_data.get('importance', 50)
            ))
        return topics

    def _detect_resume_point(self) -> Optional[float]:
        """Auto-detect resume point from existing checkpoints."""
        checkpoint_dir = os.path.join(self.data_dir, 'checkpoints', self.target_date)
        if not os.path.exists(checkpoint_dir):
            return None

        # Check in reverse order: hero -> summary -> topics -> analysis -> gathering.
        # A run that died between the summary and hero checkpoints must still
        # generate its hero, so summary.json alone resumes at 4.6 rather than
        # past Phase 4.7 (the old 5.0 published such a day with no hero at all).
        # Re-running 4.6 costs an ecosystem enrichment pass and is idempotent:
        # models it already tracks are excluded.
        checkpoint_phases = [
            ('hero.json', 5.0),        # After Phase 4.7, resume from Phase 5
            ('summary.json', 4.6),     # After Phase 4+4.5, resume from Phase 4.6
            ('topics.json', 4.0),      # After Phase 3, resume from Phase 4
            ('analysis.json', 3.0),    # After Phase 2+2.5, resume from Phase 3
            ('gathering.json', 2.0),   # After Phase 1, resume from Phase 2
        ]

        for filename, resume_point in checkpoint_phases:
            filepath = os.path.join(checkpoint_dir, filename)
            if os.path.exists(filepath):
                logger.info(f"  Auto-resume: found checkpoint {filename}, resuming from phase {resume_point}")
                return resume_point

        return None

    async def _gather_all(self) -> tuple:
        """
        Run all gatherers with proper coordination for link following.

        The workflow is:
        1. Run papers, reddit, and social gatherers in parallel
        2. Pass social posts to news gatherer for link extraction
        3. Run news gatherer (which also collects RSS)

        Returns:
            Tuple of (Dict mapping category to list of collected items, collection_status dict).
        """
        results = {}
        collection_status = {}

        # Phase 1: Run papers, reddit, and social in parallel
        logger.info("  Phase 1: Gathering papers, reddit, social...")

        async def gather_category(name: str) -> tuple:
            gatherer = self.gatherers[name]
            try:
                items = await gatherer.gather()
                logger.info(f"    {name} gatherer collected {len(items)} items")
                return name, items, None
            except Exception as e:
                logger.error(f"    {name} gatherer failed: {e}")
                return name, [], str(e)

        phase1_tasks = [
            gather_category('research'),
            gather_category('reddit'),
            gather_category('social')
        ]
        phase1_results = await asyncio.gather(*phase1_tasks)

        for name, items, error in phase1_results:
            results[name] = items
            if error:
                collection_status[name] = {'status': 'failed', 'count': 0, 'error': error}
            else:
                collection_status[name] = self._status_for(name, items)

        # Capture social sub-platform status from SocialGatherer
        social_gatherer = self.gatherers.get('social')
        if social_gatherer and hasattr(social_gatherer, 'get_collection_status'):
            social_platform_status = social_gatherer.get_collection_status()
            for platform, status in social_platform_status.items():
                collection_status[f'social_{platform}'] = status

        # Phase 2: Run news gatherer with social posts for link following
        logger.info("  Phase 2: Gathering news with link following...")
        social_posts = results.get('social', [])

        try:
            news_gatherer = self.gatherers['news']
            news_items = await news_gatherer.gather(social_posts=social_posts)
            logger.info(f"    news gatherer collected {len(news_items)} items")
            results['news'] = news_items
            collection_status['news'] = self._status_for('news', news_items)
        except Exception as e:
            logger.error(f"    news gatherer failed: {e}")
            results['news'] = []
            collection_status['news'] = {'status': 'failed', 'count': 0, 'error': str(e)}

        self._attach_source_timing(collection_status)

        return results, collection_status

    def _status_for(self, name: str, items: list) -> Dict[str, Any]:
        """Build one source's status row, honouring self-reported degradation.

        A gatherer that returns normally is only 'success' if it also has nothing
        to confess. Before this, status was binary on whether gather() raised, so
        a source that caught its own transport errors and returned a short list
        reported clean -- which is how three weeks of missing arXiv, and again
        2026-08-17, published as green runs.
        """
        gatherer = self.gatherers.get(name)
        degradation = gatherer.get_degradation() if hasattr(gatherer, 'get_degradation') else None

        extras = {
            field: value
            for field, value in (
                ('notes', list(getattr(gatherer, 'collection_notes', None) or [])),
                ('expected_gap', getattr(gatherer, 'expected_gap', None)),
            )
            if value
        }

        if degradation:
            logger.warning(f"    {name} gatherer degraded: {degradation}")
            if hasattr(gatherer, 'degraded_status'):
                status = gatherer.degraded_status(len(items))
            else:
                status = 'partial' if items else 'failed'
            return {'status': status, 'count': len(items), 'error': degradation, **extras}

        return {'status': 'success', 'count': len(items), 'error': None, **extras}

    def _attach_source_timing(self, collection_status: Dict[str, Dict[str, Any]]) -> None:
        """Fold each gatherer's per-source spans into the status dict.

        Gatherers record wall-clock start/end per source key (see
        `BaseGatherer.time_source`); the replay turns those into real staggered
        collection bars instead of stretching every source across the whole phase.

        Keys a gatherer times but never reports a count for are added as their own
        rows — that is how `research_arxiv` / `research_blogs` become two bars from
        one gatherer. Timing is purely additive: a gatherer that records nothing
        leaves its row untouched and the replay falls back to the phase span.

        Per-unit steps (`BaseGatherer.time_step`) ride along the same way. They let
        the replay advance a bar in real jumps as individual subreddits and feeds
        come back, instead of interpolating between the row's two ends.
        """
        for gatherer in self.gatherers.values():
            timing = getattr(gatherer, 'source_timing', None)
            steps = getattr(gatherer, 'source_steps', None) or {}
            if not timing and not steps:
                continue
            counts = getattr(gatherer, 'source_counts', None) or {}
            for key, span in (timing or {}).items():
                row = collection_status.setdefault(
                    key, {'status': 'success', 'count': 0, 'error': None}
                )
                if key in counts:
                    row['count'] = counts[key]
                row['started_at'] = span.get('started_at')
                row['ended_at'] = span.get('ended_at')

            dropped = getattr(gatherer, '_source_steps_dropped', None) or {}
            for key, entries in steps.items():
                if not entries:
                    continue
                row = collection_status.setdefault(
                    key, {'status': 'success', 'count': 0, 'error': None}
                )
                row['steps'] = entries
                if dropped.get(key):
                    row['steps_dropped'] = dropped[key]

    async def _analyze_all(
        self,
        gathered_items: Dict[str, List[CollectedItem]]
    ) -> Dict[str, CategoryReport]:
        """
        Run all analyzers in parallel with grounding context.

        Args:
            gathered_items: Dict mapping category to collected items.

        Returns:
            Dict mapping category to CategoryReport.
        """
        # Reuse the original pre-continuity reports for unaffected categories
        # when a replay supplies them. Candidate news is rerun through its
        # injected relevance strategy; continuity below still sees every
        # category together.
        reused_reports: Dict[str, CategoryReport] = {}
        rerun_categories = None
        if self.replay_context is not None:
            pre_reports = self._load_replay_precontinuity()
            if pre_reports:
                rerun_value = self._context_value(
                    ("rerun_categories", "replay_categories", "changed_categories"),
                    default=None,
                )
                if rerun_value is None:
                    candidate_marker = self._context_value(
                        ("relevance_strategy", "precomputed_exact_kept_ids", "exact_kept_ids"),
                        default=None,
                    )
                    # An empty exact-ID selection is still a supplied
                    # candidate decision.  Test presence rather than truth so
                    # it does not accidentally rerun all four categories.
                    has_candidate = candidate_marker is not None
                    rerun_categories = {"news"} if has_candidate else set(pre_reports)
                else:
                    rerun_categories = set(rerun_value)
                reused_reports = {
                    category: copy.deepcopy(report)
                    for category, report in pre_reports.items()
                    if category not in rerun_categories
                }

        # Re-instantiate analyzers with grounding context
        # (they were created in __init__ without it)
        replay_evidence = self._evidence_dependency()
        replay_strategy = self._context_value(
            ("relevance_strategy", "news_relevance_strategy", "candidate_strategy")
        )
        replay_kept_ids = self._context_value(
            ("precomputed_exact_kept_ids", "exact_kept_ids", "news_kept_ids")
        )
        analyzers_with_context = {
            'news': NewsAnalyzer(
                llm_client=self.llm_client,
                async_client=self.async_client,
                data_dir=self.data_dir,
                config_dir=self.config_dir,
                target_date=self.target_date,
                web_dir=self.web_dir,
                grounding_context=self.grounding_context,
                prompt_accessor=self.prompt_accessor,
                relevance_strategy=replay_strategy,
                precomputed_exact_kept_ids=replay_kept_ids,
                capture=self.capture,
                evidence_store=replay_evidence,
                replay_context=self.replay_context,
            ),
            'research': ResearchAnalyzer(
                llm_client=self.llm_client,
                async_client=self.async_client,
                data_dir=self.data_dir,
                config_dir=self.config_dir,
                target_date=self.target_date,
                web_dir=self.web_dir,
                grounding_context=self.grounding_context,
                prompt_accessor=self.prompt_accessor,
            ),
            'social': SocialAnalyzer(
                llm_client=self.llm_client,
                async_client=self.async_client,
                data_dir=self.data_dir,
                config_dir=self.config_dir,
                target_date=self.target_date,
                web_dir=self.web_dir,
                grounding_context=self.grounding_context,
                prompt_accessor=self.prompt_accessor,
            ),
            'reddit': RedditAnalyzer(
                llm_client=self.llm_client,
                async_client=self.async_client,
                data_dir=self.data_dir,
                config_dir=self.config_dir,
                target_date=self.target_date,
                web_dir=self.web_dir,
                grounding_context=self.grounding_context,
                prompt_accessor=self.prompt_accessor,
            )
        }
        for analyzer in analyzers_with_context.values():
            analyzer.evidence_store = replay_evidence
            analyzer.replay_context = self.replay_context

        async def analyze_category(
            name: str,
            analyzer: BaseAnalyzer,
            items: List[CollectedItem]
        ) -> tuple:
            logger.info(f"  Starting {name} analyzer with {len(items)} items...")
            try:
                report = await analyzer.analyze(items)
                logger.info(f"  {name} analyzer completed. Top items: {len(report.top_items)}")
                return name, report
            except AnalysisIntegrityError:
                # Never turn corrupt/incomplete source mappings into a successful
                # empty category. Keep the previous publication and checkpoint.
                raise
            except Exception as e:
                if _is_replay_integrity_error(e):
                    raise
                logger.error(f"  {name} analyzer failed: {e}")
                # A missing category must not masquerade as a quiet source day.
                raise AnalysisIntegrityError(f"{name}: analyzer failed ({type(e).__name__})") from e

        # Run all analyzers in parallel
        names = (
            set(analyzers_with_context)
            if rerun_categories is None
            else set(rerun_categories) & set(analyzers_with_context)
        )
        tasks = [
            analyze_category(name, analyzers_with_context[name], gathered_items.get(name, []))
            for name in analyzers_with_context.keys() if name in names
        ]
        results = await asyncio.gather(*tasks) if tasks else []

        merged = dict(reused_reports)
        merged.update(dict(results))
        return merged

    def _markdown_links_to_html(self, text: str) -> str:
        """Convert markdown links [text](url) to HTML <a> tags."""
        import re
        pattern = r'\[([^\]]+)\]\(([^)]+)\)'
        return re.sub(pattern, r'<a href="\2" target="_blank">\1</a>', text)

    def _exclude_from_summaries(self, item: AnalyzedItem) -> bool:
        metadata = item.item.metadata if isinstance(item.item.metadata, dict) else {}
        freshness = metadata.get('freshness') if isinstance(metadata.get('freshness'), dict) else {}
        return bool(freshness.get('exclude_from_summaries'))

    async def _detect_cross_category_topics(
        self,
        category_reports: Dict[str, CategoryReport]
    ) -> tuple:
        """
        Detect topics that span multiple categories.

        Uses ULTRATHINK for deep analysis across all categories.

        Returns:
            Tuple of (list of TopTopic, thinking string).
        """
        # Build context from all category reports with URLs for linking
        context_parts = []
        for category, report in category_reports.items():
            context_parts.append(f"=== {category.upper()} ===")
            context_parts.append(f"Summary: {report.category_summary}")
            context_parts.append(f"Themes: {', '.join(t.name for t in report.themes)}")
            summary_items = [
                item for item in report.top_items
                if not self._exclude_from_summaries(item)
            ]
            context_parts.append(f"Top items ({len(summary_items)}):")
            for i, item in enumerate(summary_items[:10], 1):
                # Include URL so LLM can create inline links
                context_parts.append(f"  {i}. {normalize_untrusted_text(item.item.title)[:300]}")
                context_parts.append(f"     URL: {normalize_untrusted_text(item.item.url)[:512]}")
                context_parts.append(f"     Source: {item.item.source}")
                if item.summary:
                    context_parts.append(f"     Summary: {item.summary[:150]}...")
            context_parts.append("")

        context = "\n".join(context_parts)

        # CWE-1427: topic-detection instructions travel in the system prompt;
        # the category-report context (which quotes untrusted titles/URLs)
        # travels in the user message inside a nonce fence.
        nonce = new_fence_nonce()
        if self.prompt_accessor:
            instructions = self.prompt_accessor.get_orchestration_prompt(
                'topic_detection', {'context': DATA_POINTER}
            )
        else:
            # Fallback to inline prompt for backwards compatibility
            instructions = f"""Analyze the following category reports from today's AI news collection and identify the TOP 6 cross-category topics that appear across multiple categories. If there are fewer than 6 distinct topics worth covering, return exactly 3 instead.

{DATA_POINTER}

For each cross-category topic, provide:
1. A concise name (2-5 words)
2. A description (2-3 sentences) as PLAIN TEXT without any links
   - DO NOT include any markdown links or URLs
   - Write factual claims that reference specific sources by name
   - Links will be added automatically in a later processing step
3. Which categories it appears in and roughly how many items
4. An importance score (0-100)

IMPORTANT: Write descriptions as plain text WITHOUT any links. Reference sources by name (e.g., "Google announced...", "A Stanford paper found...") but do NOT include URLs or markdown link syntax.

Example description format:
"Google announced a major breakthrough in reasoning models, while researchers at Stanford published findings showing improved benchmark performance. The Reddit community has been actively discussing implications."

Return your analysis as JSON:
```json
{{
  "topics": [
    {{
      "name": "Topic Name",
      "description": "Plain text description referencing sources by name without any links.",
      "categories": {{"news": 5, "papers": 2, "social": 10, "reddit": 3}},
      "importance": 85
    }}
  ]
}}
```

Focus on genuinely cross-cutting themes representing the day's most significant AI developments.

RELEASE-DATE GROUNDING (mandatory check for any topic that names or implies a model release):
- For every model named in a candidate topic, look up the model in the AI ECOSYSTEM GROUNDING section at the top of your system prompt.
- If the model's GA date is more than 7 days before the coverage date, do NOT frame the topic as a "release", "launch", "strategic shift", "historically significant move", "major upgrade", or similar. Such items are coverage, tutorials, or follow-up discussion of an existing model — frame the topic accordingly (e.g., "Local inference tooling for GPT-OSS" rather than "Open-Weight Models & Local Inference: a strategic shift").
- A "release" topic must center on a model whose GA date is on or within ~7 days of the coverage date.
- Continuation/follow-up topics about a model that was already covered as a release in the prior 1-3 days should be downweighted (importance ≤ 65) unless there is a genuinely new development beyond initial coverage."""

        system_prompt = build_hardened_system(
            instructions, nonce, grounding=self.grounding_context
        )
        user_message = build_fenced_user_message(
            context, nonce,
            task_line="Analyze the fenced category reports below according to your system instructions.",
        )

        try:
            response = await self.async_client.call_with_thinking(
                messages=[{"role": "user", "content": user_message}],
                system=system_prompt,
                profile=ThinkingLevel.ULTRATHINK,
                caller="orchestrator.topics",
                full_output_budget=True,
            )

            if response.stop_reason == "max_tokens":
                logger.error(
                    "Topic detection response truncated at max_tokens after escalation; "
                    "topic JSON may be incomplete."
                )

            # Parse JSON response. Models occasionally wrap the object in a
            # ```json fence or emit a short prose preamble; extract_json_str
            # recovers the JSON substring (the fragile .strip('```json')
            # char-set stripping used to drop the whole day's topics with
            # "Expecting value: line 1 column 1").
            result = json.loads(extract_json_str(response.content))

            topics = []
            for topic_data in result.get('topics', []):
                description = topic_data.get('description', '')
                topics.append(TopTopic(
                    name=topic_data['name'],
                    description=description,
                    description_html=self._markdown_links_to_html(description),
                    category_breakdown=topic_data.get('categories', {}),
                    representative_items=[],
                    importance=topic_data.get('importance', 50)
                ))

            # Sort by importance
            topics.sort(key=lambda t: t.importance, reverse=True)

            return topics, response.thinking or ""

        except Exception as e:
            if _is_replay_integrity_error(e):
                raise
            logger.error(f"Cross-category topic detection failed: {e}")
            return [], f"Error: {e}"

    def _load_previous_summaries(self, lookback_days: int = 3) -> str:
        """
        Load executive summaries from previous days to avoid repetition.

        Args:
            lookback_days: Number of days to look back.

        Returns:
            Formatted string with previous summaries for context.
        """
        pairs = load_previous_summaries(self.web_dir, self.target_date, lookback_days)
        return format_previous_coverage(pairs)

    async def _generate_executive_summary(
        self,
        category_reports: Dict[str, CategoryReport],
        top_topics: List[TopTopic]
    ) -> tuple:
        """
        Generate an executive summary of all AI news for the day.

        Uses DEEP thinking for quality synthesis.

        Returns:
            Tuple of (summary string, thinking string).
        """
        # Load previous days' summaries to avoid repetition
        previous_coverage = self._load_previous_summaries(lookback_days=3)

        # Build context (scaffolding shared with scripts/regenerate_summary.py)
        topics = [(topic.name, topic.description) for topic in top_topics[:6]]
        categories = []
        for category, report in category_reports.items():
            summary_items = [
                item for item in report.top_items
                if not self._exclude_from_summaries(item)
            ]
            top_story = (
                normalize_untrusted_text(summary_items[0].item.title)[:300]
                if summary_items else None
            )
            categories.append((category, report.category_summary, top_story))

        context = build_executive_context(
            self.target_date, previous_coverage, topics, categories
        )

        # CWE-1427: summary instructions travel in the system prompt; the
        # aggregated context travels in the user message inside a nonce fence.
        nonce = new_fence_nonce()
        if self.prompt_accessor:
            instructions = self.prompt_accessor.get_orchestration_prompt(
                'executive_summary', {'context': DATA_POINTER}
            )
        else:
            # Fallback to inline prompt for backwards compatibility
            instructions = f"""Write a structured executive summary of today's AI news using markdown formatting.

{DATA_POINTER}

FORMAT YOUR SUMMARY LIKE THIS:

#### Top Story
One sentence about the most important development of the day.

#### Key Developments
- **[Company/Product Name]**: Brief description of what happened (1 sentence)
- **[Company/Product Name]**: Brief description (1 sentence)
- (Include 3-5 bullet points for the main developments)

#### Safety & Regulation
- Brief bullet points on any safety, ethics, or regulatory news (omit section if none)

#### Research Highlights
- Brief bullet points on notable research or papers (omit section if none)

#### Looking Ahead
One sentence on forward-looking implications or what to watch.

FORMATTING RULES:
- Use **bold** for company names (OpenAI, Google, Anthropic), product names (GPT-4, Claude, Gemini), model names, and key numbers/stats
- Use #### for section headers
- Use - for bullet points
- Keep each bullet to 1-2 sentences maximum
- Only include sections that have relevant content today (skip empty sections)
- Write in factual, professional tone - no hype or speculation
- Do NOT use phrases like "significant developments", "noteworthy", or "thought leaders"

CRITICAL - AVOID REPETITION:
- The fenced context separates PREVIOUS DAYS' COVERAGE (prior reports, context only, closed by the "=== END PREVIOUS DAYS' COVERAGE ===" marker) from TODAY'S DATA. Base the summary ONLY on the TODAY'S DATA section.
- Review the PREVIOUS DAYS' COVERAGE section carefully
- If a story was already a headline/top story in previous days, do NOT present it as breaking news again
- For ongoing stories, frame as "continuing developments" or focus on what's NEW today
- Prioritize genuinely new stories over rehashing recent headlines
- If today's biggest news was already yesterday's headline, find the next most important NEW development

The summary should help a busy professional quickly scan and understand what's NEW in AI today."""

        system_prompt = build_hardened_system(
            instructions, nonce, grounding=self.grounding_context
        )
        user_message = build_fenced_user_message(
            context, nonce,
            task_line="Write the executive summary from the fenced context below according to your system instructions.",
        )

        try:
            response = await self.async_client.call_with_thinking(
                messages=[{"role": "user", "content": user_message}],
                system=system_prompt,
                profile=ThinkingLevel.DEEP,
                caller="orchestrator.summary",
                full_output_budget=True,
            )

            if response.stop_reason == "max_tokens":
                logger.error(
                    "Executive summary truncated at max_tokens after escalation; "
                    "output may be incomplete."
                )

            return response.content, response.thinking or ""

        except Exception as e:
            if _is_replay_integrity_error(e):
                raise
            logger.error(f"Executive summary generation failed: {e}")
            return f"Executive summary generation failed: {e}", f"Error: {e}"

    def _save_result(self, result: OrchestratorResult):
        """Save orchestrator result to JSON file."""
        processed_dir = os.path.join(self.data_dir, 'processed')
        os.makedirs(processed_dir, exist_ok=True)

        filename = f"orchestrator_result_{self.target_date}.json"
        filepath = os.path.join(processed_dir, filename)

        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(result.to_dict(), f, indent=2, ensure_ascii=False)

        logger.info(f"Saved orchestrator result to {filepath}")

    def capture_finished_output(self, result: OrchestratorResult, web_dir: Optional[str] = None) -> None:
        """Record the finished original output after generators have run.

        This is deliberately called by ``run_pipeline`` after JSON/feed/search
        generation. It gives an opt-in observer hashes and bounded metadata while
        leaving publication and the incumbent output untouched.
        """
        if self.capture is None:
            return
        root = os.path.abspath(web_dir or self.web_dir)
        report_dir = os.path.join(root, "data", result.date)
        files: Dict[str, Dict[str, Any]] = {}
        for name in ("summary.json", "news.json", "research.json", "social.json", "reddit.json"):
            path = os.path.join(report_dir, name)
            try:
                with open(path, "rb") as handle:
                    body = handle.read()
                files[name] = {
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "bytes": len(body),
                }
            except OSError:
                files[name] = {"missing": True}
        self._capture_event(
            ("record_finished_output", "capture_finished_output", "record_output"),
            report_date=result.date,
            output_dir=report_dir,
            files=files,
            result=result.to_dict(),
        )
        self._capture_event(
            ("finish_run", "complete", "finalize"),
            report_date=result.date,
            output_files=files,
            result=result.to_dict(),
        )

    def _log_collection_status(self, collection_status: Dict[str, Dict[str, Any]]):
        """Log collection status summary with clear indicators."""
        logger.info("\n" + "=" * 60)
        logger.info("COLLECTION STATUS SUMMARY")
        logger.info("=" * 60)

        has_failures = False
        has_partial = False

        # Group by category vs sub-platform
        main_sources = ['news', 'research', 'social', 'reddit']
        sub_platforms = [k for k in collection_status.keys() if k.startswith('social_')]

        for source in main_sources:
            status = collection_status.get(source, {})
            self._log_source_status(source, status)
            if status.get('status') == 'failed':
                has_failures = True
            elif status.get('status') == 'partial':
                has_partial = True

        if sub_platforms:
            logger.info("\n  Social Platform Breakdown:")
            for platform in sorted(sub_platforms):
                status = collection_status.get(platform, {})
                platform_name = platform.replace('social_', '').capitalize()
                self._log_source_status(f"    {platform_name}", status, indent=True)
                if status.get('status') == 'failed':
                    has_failures = True
                elif status.get('status') == 'partial':
                    has_partial = True

        logger.info("=" * 60)

        # Clear warning at the end if there were issues
        if has_failures:
            logger.warning("⚠️  SOME SOURCES FAILED TO COLLECT - check errors above")
        elif has_partial:
            logger.warning("⚠️  SOME SOURCES HAD PARTIAL COLLECTION - check warnings above")
        else:
            logger.info("✅ All sources collected successfully")

    def _log_source_status(self, source: str, status: Dict[str, Any], indent: bool = False):
        """Log status for a single source."""
        prefix = "  " if indent else ""
        status_val = status.get('status', 'unknown')
        count = status.get('count', 0)
        error = status.get('error')

        if status_val == 'success':
            logger.info(f"{prefix}✓ {source}: {count} items")
        elif status_val == 'partial':
            logger.warning(f"{prefix}⚠ {source}: {count} items (partial - {error})")
        elif status_val == 'failed':
            logger.error(f"{prefix}✗ {source}: FAILED - {error}")
        elif status_val == 'skipped':
            logger.info(f"{prefix}- {source}: skipped ({error})")
        else:
            logger.warning(f"{prefix}? {source}: unknown status")

    async def close(self):
        """Close LLM clients."""
        self.llm_client.close()
        await self.async_client.close()
