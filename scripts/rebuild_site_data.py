#!/usr/bin/env python3
"""Rebuild what is shared between days, with one day's report replaced.

    rebuild_site_data.py index|feeds|search <checkout> <work folder> 2026-12-29
    rebuild_site_data.py releases <checkout> <work folder> 2026-12-29 <base file>

For scripts/publish_rerun.sh. The new report is in <work>/report. Every other
day comes from the checkout, so whatever was published while the re-run was
waiting for its review stays. The same classes as in the pipeline write the
date list, the feeds and the search data. Nothing in the checkout is written:
results go to <work>/web/data and <work>/config.

The host has little memory. So the item texts that neither the feeds nor the
search data use are left out before the days are loaded together, and each part
runs in a process of its own, which gives its memory back at the end.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import sys
import traceback
import types
from datetime import date as Date, timedelta
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CATEGORIES = ("news", "research", "social", "reddit")
# The large fields of an item that neither the feeds nor the search data read.
UNUSED = ("content", "content_html", "reasoning")


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _apart(work: Callable, *args) -> None:
    sys.stdout.flush()
    child = os.fork()
    if child == 0:
        try:
            work(*args)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    if os.waitpid(child, 0)[1]:
        raise SystemExit(f"{work.__name__} failed")


def _tree(checkout: Path, work: Path, date: str) -> Path:
    """<work>/web, with the new report and links to every other day."""
    web = work / "web"
    data = web / "data"
    if not data.is_dir():
        data.mkdir(parents=True)
        for day in (checkout / "web" / "data").iterdir():
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day.name) and day.name != date:
                (data / day.name).symlink_to(day.resolve())
        (data / date).symlink_to((work / "report").resolve())
        shutil.copyfile(checkout / "web" / "data" / "index.json", data / "index.json")
    return web


def _slim(web: Path, dates: list[str]) -> None:
    """Replace the links of these days by small copies, one file at a time."""
    for date in dates:
        day = web / "data" / date
        if not day.is_symlink():
            continue
        full = day.resolve()
        day.unlink()
        day.mkdir()
        for source in full.glob("*.json"):
            if source.stem in CATEGORIES:
                report = _read(source)
                for item in report.get("items") or []:
                    for field in UNUSED:
                        item.pop(field, None)
                with open(day / source.name, "w", encoding="utf-8") as file:
                    json.dump(report, file, ensure_ascii=False)
            elif source.name == "summary.json":
                (day / source.name).symlink_to(source)


def _same_feed(one: Path, other: Path) -> bool:
    """Whether only the time of writing differs."""
    with open(one, "rb") as a, open(other, "rb") as b:
        return all(x == y or (x.startswith(b"  <updated>") and y.startswith(b"  <updated>"))
                   for x, y in itertools.zip_longest(a, b, fillvalue=b""))


def index(checkout: Path, work: Path, date: str) -> None:
    from generators.json_generator import JSONGenerator

    web = _tree(checkout, work, date)
    summary = _read(web / "data" / date / "summary.json")
    counts = {name: _read(web / "data" / date / f"{name}.json")["items"] for name in CATEGORIES}
    # An older day does not say which model runs now.
    newest = date >= max(entry["date"] for entry in _read(web / "data" / "index.json")["dates"])
    JSONGenerator(
        str(web), llm_model=summary.get("llm_model") if newest else None,
        llm_model_display=summary.get("llm_model_display") if newest else None,
    )._update_date_index({
        "date": date, "total_items_analyzed": summary.get("total_items_analyzed", 0),
        "category_reports": {name: {"all_items": items} for name, items in counts.items()},
    })


def feeds(checkout: Path, work: Path, date: str) -> None:
    from generators.feed_generator import FeedGenerator, build_feed_subtitle

    web = _tree(checkout, work, date)
    model = _read(web / "data" / "index.json").get("current_model") or {}

    class Part(FeedGenerator):
        """The feeds of one category, which are the large ones, or all the others."""

        category = None

        def _collect_category_items(self, dates, category):
            return super()._collect_category_items(dates, category) if category == self.category else ([], [])

        def _generate_category_feed(self, category, items, summaries, limit):
            if category == self.category:
                super()._generate_category_feed(category, items, summaries, limit)

    generator = Part(str(web), subtitle=build_feed_subtitle(model.get("display_name")))
    _apart(_slim, web, generator._get_dates_in_window())
    for generator.category in (None, *CATEGORIES):
        _apart(generator.generate_feeds)
    for feed in (web / "data" / "feeds").iterdir():
        published = checkout / "web" / "data" / "feeds" / feed.name
        if published.is_file() and _same_feed(published, feed):
            feed.unlink()  # readers have it already


def search(checkout: Path, work: Path, date: str) -> None:
    from generators.search_indexer import SearchIndexer

    web = _tree(checkout, work, date)
    indexer = SearchIndexer(str(web))
    _apart(_slim, web, indexer._get_dates_in_window())
    indexer.update_index()


def releases(checkout: Path, work: Path, date: str, base: Path) -> None:
    """Add the model releases that the re-run found to the list as it is now."""
    import yaml

    # agents/__init__.py would load the whole pipeline.
    package = types.ModuleType("agents")
    package.__path__ = [str(ROOT / "agents")]
    sys.modules.setdefault("agents", package)
    from agents.ecosystem_context import EcosystemContextManager

    def models(path: Path) -> dict[tuple[str, str], str]:
        content = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return {(provider, str(name)): str((entry or {}).get("ga_date"))
                for provider, entries in content.items() if isinstance(entries, dict)
                for name, entry in entries.items() if isinstance(entry or {}, dict)}

    found = models(work / "report" / "model_releases.yaml")
    known = models(base)
    target = work / "config" / "model_releases.yaml"
    target.parent.mkdir()
    shutil.copyfile(checkout / "config" / "model_releases.yaml", target)
    current = models(target)
    new = [{"provider": provider, "model_name": name, "ga_date": ga_date}
           for (provider, name), ga_date in found.items()
           if (provider, name) not in known and (provider, name) not in current]
    if not EcosystemContextManager(target.parent)._apply_enrichment(new, Date.fromisoformat(date) - timedelta(days=1)):
        target.unlink()
    elif not set(current) < set(models(target)):
        raise SystemExit("the model releases could not be added")


if __name__ == "__main__":
    part, checkout, work, day, *rest = sys.argv[1:]
    {"index": index, "feeds": feeds, "search": search, "releases": releases}[part](
        Path(checkout), Path(work), day, *map(Path, rest))
