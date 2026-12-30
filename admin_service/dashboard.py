"""Cost per run and the newest report, for the earlier panel page and the Hero screen.

Read from what the pipeline publishes into web/data, without any network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["cost_series", "latest_report"]


def _published_dates(web_dir: Path) -> list[str]:
    data_dir = Path(web_dir) / "data"
    if not data_dir.is_dir():
        return []
    return sorted(p.parent.name for p in data_dir.glob("*/summary.json"))


def cost_series(web_dir: Path, days: int = 90) -> list[dict[str, Any]]:
    """Per-run cost and token totals from committed replay indexes.

    replay-index.json already carries everything the cost panel needs, so no
    artifact download or ingest is required. Days without a replay index are
    simply absent -- the feature is new and most of the archive predates it.
    """
    web_dir = Path(web_dir)
    rows: list[dict[str, Any]] = []

    for date in _published_dates(web_dir)[-days:]:
        index_path = web_dir / "data" / date / "replay-index.json"
        if not index_path.is_file():
            continue
        try:
            payload = json.loads(index_path.read_text())
        except (OSError, json.JSONDecodeError):
            continue

        run = payload.get("run") or {}
        rows.append({
            "date": date,
            "cost_usd": float(run.get("total_cost_usd") or 0.0),
            "llm_calls": int(run.get("llm_calls") or 0),
            "input_tokens": int(run.get("total_input_tokens") or 0),
            "output_tokens": int(run.get("total_output_tokens") or 0),
            "items": int(run.get("total_items_analyzed") or 0),
            "status": str(run.get("status") or "unknown"),
            "duration_ms": int(payload.get("duration_ms") or 0),
            # False means the run was reconstructed offline; wait_ms and
            # first_token_ms are unrecoverable after the fact. The UI must not
            # present a reconstruction as a measurement.
            "timings_measured": bool(run.get("timings_measured", False)),
        })

    return rows


def latest_report(web_dir: Path) -> dict[str, Any] | None:
    """Headline numbers for the most recent published day."""
    web_dir = Path(web_dir)
    dates = _published_dates(web_dir)
    if not dates:
        return None

    date = dates[-1]
    try:
        index = json.loads((web_dir / "data" / "index.json").read_text())
    except (OSError, json.JSONDecodeError):
        index = {}

    entry = next((d for d in index.get("dates", []) if d.get("date") == date), {})

    try:
        summary = json.loads((web_dir / "data" / date / "summary.json").read_text())
    except (OSError, json.JSONDecodeError):
        summary = {}

    return {
        "date": date,
        "total_items": entry.get("total_items", 0),
        "categories": entry.get("categories", {}),
        "topics": len(summary.get("top_topics") or []),
        "generated_at": summary.get("generated_at"),
        "has_replay": (web_dir / "data" / date / "replay-index.json").is_file(),
    }
