#!/usr/bin/env python3
"""Make one hero draft that the admin panel asked for.

    python3 scripts/hero_draft.py /var/lib/aatf-admin/heroes/2026-12-30-001

The folder holds what the panel wrote:
    request.json   job, date, number, mode ("edit" or "new"), instructions
    start.webp     the picture an edit starts from
    summary.json   the report, when it is one that is not published
and gets what this script made:
    hero.webp      the draft, only when there is one
    highlight.webp the draft with everything the edit left alone dimmed
    result.json    the outcome, always

An edit is HeroGenerator.edit(), the function behind
`regenerate_hero.py <date> -e "..."`. "new" is the full generation. Neither
falls back to the other. Nothing under web/ is written.

Exit: 0 there is a draft | 1 there is none, and result.json says why
"""

import argparse
import asyncio
import hashlib
import io
import json
import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional

project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))

from agents.config import EnvVarError
from generators.hero_generator import HeroGenerator
from generators.hero_settings import load_hero_config
from generators.image_client import BaseImageClient
from generators.image_compare import compare

logger = logging.getLogger("hero_draft")

# How a blocked request reads in an error from the image service. OpenRouter
# documents no code for it on the images endpoint, so this goes by the words
# that OpenRouter and Google use.
BLOCKED = re.compile(
    r"moderation|flagged|safety|prohibited|blocked|content[ _-]?(policy|filter)", re.I)


class NoDraft(Exception):
    """There is no draft. The message is what the operator reads."""

    def __init__(self, reason: str, outcome: str = "failed"):
        super().__init__(reason)
        self.outcome = outcome


def one_line(text: str) -> str:
    """`text` with every line break and control character spelled out."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)


class OneLineFormatter(logging.Formatter):
    """A typed instruction appears in some messages and must not start a line."""

    def format(self, record: logging.LogRecord) -> str:
        return one_line(super().format(record))


class _Watched(BaseImageClient):
    """HeroGenerator logs an error and returns None. This keeps the error."""

    def __init__(self, client: BaseImageClient):
        self._client = client
        self.error: Optional[Exception] = None

    async def generate(self, *args, **kwargs):
        try:
            return await self._client.generate(*args, **kwargs)
        except Exception as exc:
            self.error = exc
            raise


def _explain(error: Optional[Exception]) -> NoDraft:
    if error is None:
        return NoDraft("The answer from the image service could not be saved as a picture.")
    text = one_line(str(error).split("\n\n")[0]).strip()
    status = re.search(r"\(status=(\d+)\)", text)
    code = int(status.group(1)) if status else None
    if BLOCKED.search(text):
        return NoDraft("The image service blocked this request. The same request often "
                       "works on the next try.", "blocked")
    if code == 401:
        return NoDraft("The image service did not accept the host's key.")
    if code == 402:
        return NoDraft("The image service account is out of credit.")
    if "timed out" in text:
        return NoDraft("The image service did not answer in time.")
    if text.startswith("No image returned"):
        return NoDraft("The image service returned no picture. It may have blocked the "
                       "request; the same request often works on the next try.")
    return NoDraft(f"The image service returned an error: {text[:300]}")


def _save(path: Path, data: bytes) -> None:
    """Write next to `path`, then move into place, so nobody reads half a file."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.chmod(name, 0o664)  # the panel's user is in this group
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


def _webp(image) -> bytes:
    out = io.BytesIO()
    image.save(out, "WEBP", quality=75)
    return out.getvalue()


def _default_generator() -> HeroGenerator:
    try:
        return HeroGenerator.from_config(load_hero_config())
    except EnvVarError as exc:
        raise NoDraft("The host has no key for the image service "
                      "(OPENROUTER_API_KEY in hero.env).") from exc


def _make(draft: Path, web_dir: Path, request: dict, make_generator) -> dict:
    date, mode = request["date"], request["mode"]
    instructions = request["instructions"]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or mode not in ("edit", "new"):
        raise NoDraft("The request could not be read.")
    start = draft / "start.webp"

    generator = make_generator()
    generator.client = watched = _Watched(generator.client)
    with tempfile.TemporaryDirectory(prefix="hero-draft-") as tmp:
        output = Path(tmp)
        if mode == "edit":
            made = asyncio.run(generator.edit(
                existing_image_path=start, edit_instructions=instructions,
                date=date, output_dir=output))
        else:
            report = draft / "summary.json"
            if not report.is_file():
                report = web_dir / "data" / date / "summary.json"
            summary = json.loads(report.read_text(encoding="utf-8"))
            topics = summary.get("top_topics") or []
            if not topics and not instructions:
                raise NoDraft("This report has no topics to draw. Describe a scene instead.")
            made = asyncio.run(generator.generate(
                top_topics=topics, date=date, output_dir=output,
                custom_prompt=instructions or None))
        if not made:
            raise _explain(watched.error)

        picture = output / "data" / date / "hero.webp"
        comparison = compare(start, picture) if start.is_file() else None
        if comparison and comparison.share == 0:
            raise NoDraft("The image service returned the same picture.", "unchanged")
        data = picture.read_bytes()

    edited = mode == "edit"
    if edited:
        _save(draft / "highlight.webp", _webp(comparison.highlight()))
    _save(draft / "hero.webp", data)
    return {
        "outcome": "ready",
        "reason": "",
        "sha256": hashlib.sha256(data).hexdigest(),
        "changed": comparison.share if edited else None,
        "hero_image_prompt": made["prompt"],
        "hero_image_usage": made.get("usage"),
    }


def run(draft: Path, web_dir: Path,
        make_generator: Callable[[], HeroGenerator] = _default_generator) -> int:
    request: dict = {}
    for name in ("hero.webp", "highlight.webp", "result.json"):
        (draft / name).unlink(missing_ok=True)
    try:
        request = json.loads((draft / "request.json").read_text(encoding="utf-8"))
        result = _make(draft, web_dir, request, make_generator)
        logger.info("job %s: draft ready", request.get("job"))
    except NoDraft as exc:
        logger.error("job %s: %s", request.get("job"), exc)
        result = {"outcome": exc.outcome, "reason": str(exc)}
    except Exception as exc:  # the panel must learn about any other failure too
        logger.exception("job %s failed", request.get("job"))
        result = {"outcome": "failed", "reason": one_line(
            f"The image job stopped with an error: {type(exc).__name__}: {exc}")[:300]}
    _save(draft / "result.json",
          json.dumps({"job": request.get("job"), **result}, ensure_ascii=False).encode())
    return 0 if result["outcome"] == "ready" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Make one hero draft for the admin panel")
    parser.add_argument("draft", type=Path, help="the draft folder with request.json")
    parser.add_argument("--web-dir", type=Path, default=project_root / "web")
    args = parser.parse_args()

    handler = logging.StreamHandler()
    handler.setFormatter(OneLineFormatter("%(asctime)s - %(levelname)s - %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    return run(args.draft, args.web_dir)


if __name__ == "__main__":
    sys.exit(main())
