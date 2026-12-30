#!/usr/bin/env python3
"""Open the report that a re-run uploaded, and decide whether it can be used.

    rerun_report.py open report.zip 2026-12-29 <folder> <when the run began>
    rerun_report.py prepare <re-run folder> <work folder> 2026-12-29-001
    rerun_report.py names

"open" is the panel's: it unpacks and checks the report, for the review.
"prepare" is the publishing job's (scripts/publish_rerun.sh). That job trusts
nothing the panel wrote, so it asks GitHub again which run made the archive,
and unpacks and checks it a second time.

The archive is untrusted. Only files on the list below are taken from it, under
names that are written here, and never as links. Only the standard library is
used, so both can run this with `python3 -I`.

Prints JSON; "names" prints the list. Exit: 0 usable | 4 not usable, and "reason" says why
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

# The files that the pipeline publishes for a date.
PUBLISHABLE = (
    "summary.json",
    "hero.webp",
    "news.json",
    "research.json",
    "social.json",
    "reddit.json",
    "replay-index.json",
    "replay-stream.json.gz",
    "replay-prompts.json.gz",
)
CATEGORIES = ("news", "research", "social", "reddit")
RELEASES = "model_releases.yaml"
WORKFLOW = ".github/workflows/daily-pipeline.yml"
ARTIFACT = "report-for-review"
NAME = re.compile(r"\d{4}-\d{2}-\d{2}-\d{3}")


class Unusable(Exception):
    """The report cannot be used. The message is what the operator reads."""


def fingerprint(summary: bytes | None, hero: bytes | None) -> str:
    """Names one report: it changes with the report's text and with its hero."""
    return "-".join(hashlib.sha256(part).hexdigest() if part is not None else "none"
                    for part in (summary, hero))


def fingerprint_of(folder: Path, hero: Path | None = None) -> str:
    def data(path: Path) -> bytes | None:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
    return fingerprint(data(folder / "summary.json"), data(hero or folder / "hero.webp"))


# --- unpacking ----------------------------------------------------------------


def extract(archive: Path, date: str, folder: Path) -> None:
    """The published files of `date` and the model releases, and nothing else."""
    wanted = {f"web/data/{date}/{name}": name for name in PUBLISHABLE}
    wanted[f"config/{RELEASES}"] = RELEASES
    try:
        with zipfile.ZipFile(archive) as opened:
            entries: dict[str, zipfile.ZipInfo] = {}
            for entry in opened.infolist():
                name = wanted.get(entry.filename)
                if name is None:
                    continue  # never unpacked, so its name does not matter
                kind = stat.S_IFMT(entry.external_attr >> 16)
                if name in entries or kind not in (0, stat.S_IFREG):
                    raise Unusable("The uploaded report has a file that should not be there.")
                entries[name] = entry
            if sum(entry.file_size for entry in entries.values()) > shutil.disk_usage(folder).free:
                raise Unusable("There is not enough free space on the host for the report.")
            for name, entry in entries.items():
                with opened.open(entry) as source, open(folder / name, "wb") as target:
                    shutil.copyfileobj(source, target, 1 << 16)
    except (zipfile.BadZipFile, EOFError, NotImplementedError, RuntimeError) as exc:
        raise Unusable("The uploaded report could not be unpacked.") from exc
    if "summary.json" not in entries:
        raise Unusable("The run uploaded no report for this date.")


# --- checking -------------------------------------------------------------------


def _object(path: Path) -> dict:
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        raise Unusable(f"{path.name} is missing from the new report.") from None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise Unusable(f"{path.name} in the new report could not be read.")
    return data


def _when(value: object) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def check(folder: Path, date: str, began: str) -> list[str]:
    """What the publish gate holds against the report. Raises if it is no report.

    The run starts from a checkout, so files of the earlier report are still in
    the date's folder when a step that replaces them did not work. They do not
    belong to this report and are removed.
    """
    summary = _object(folder / "summary.json")
    if summary.get("date") != date:
        raise Unusable("The uploaded report is for another date.")
    for category in CATEGORIES:
        items = _object(folder / f"{category}.json").get("items")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise Unusable(f"{category}.json in the new report could not be read.")

    hero = folder / "hero.webp"
    if not summary.get("hero_image_url"):
        hero.unlink(missing_ok=True)
    elif not hero.is_file():
        raise Unusable("The new report names a hero that was not uploaded.")
    else:
        with open(hero, "rb") as file:
            start = file.read(12)
        if start[:4] != b"RIFF" or start[8:12] != b"WEBP":
            raise Unusable("The new hero is not a WebP picture.")

    replay = [folder / name for name in PUBLISHABLE if name.startswith("replay-")]
    try:
        fresh = _when(_object(replay[0])["t0"]) >= _when(began)
    except (Unusable, KeyError, TypeError, ValueError):
        fresh = False
    if not fresh:
        for path in replay:
            path.unlink(missing_ok=True)

    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))  # -I leaves it out, and the check imports from it
    spec = importlib.util.spec_from_file_location("validate_report", here / "validate_report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate(summary, date)["failures"]


# --- preparing to publish ---------------------------------------------------------


def _copy(source: Path, target: Path) -> str:
    """Copy one of the panel's files, and return its checksum.

    Never through a symlink: the panel's user can create one, and the publishing
    user can read files that it cannot.
    """
    digest = hashlib.sha256()
    try:
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as read, \
                open(target, "wb") as write:
            while chunk := read.read(1 << 16):
                digest.update(chunk)
                write.write(chunk)
    except OSError:
        raise Unusable("The re-run's files are incomplete.") from None
    return digest.hexdigest()


def _github(path: str) -> dict:
    # Runs and lists of artifacts of a public repository need no token.
    base = os.environ.get("GITHUB_API", "https://api.github.com")
    repo = os.environ.get("GITHUB_REPO", "flyryan/ai-news-aggregator")
    request = urllib.request.Request(
        f"{base}/repos/{repo}{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "aatf-admin"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except (OSError, ValueError) as exc:
        raise Unusable("GitHub could not confirm which run made this report. Try again.") from exc


def confirm(run_id: int, job: int, date: str, digest: str) -> dict:
    """The run that made this archive, if it is the one that the panel queued."""
    run = _github(f"/actions/runs/{run_id}")
    listed = _github(f"/actions/runs/{run_id}/artifacts?per_page=100").get("artifacts") or []
    if not (run.get("id") == run_id
            and str(run.get("path")).split("@")[0] == WORKFLOW
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and run.get("display_title") == f"Daily Pipeline · {date} · panel {job}"
            and run.get("conclusion") == "success"
            and any(a.get("name") == ARTIFACT and a.get("digest") == f"sha256:{digest}"
                    for a in listed)):
        raise Unusable("This report was not made by the run that the panel queued.")
    return run


def prepare(rerun: Path, work: Path, name: str) -> dict:
    """Fill work/report with the files to publish.

    work/live holds the live report as it is on main now, if there is one.
    """
    if not NAME.fullmatch(name):
        raise Unusable("That is not a re-run.")
    date = name[:10]
    _copy(rerun / "publish.json", work / "publish.json")
    try:
        asked = json.loads((work / "publish.json").read_bytes())
        job, queued, run_id = int(asked["job"]), int(asked["rerun"]), int(asked["run_id"])
        reviewed, compared, edited = asked["report"], asked["live"], asked["hero"]
    except (KeyError, TypeError, ValueError):
        raise Unusable("The re-run's files are incomplete.") from None

    run = confirm(run_id, queued, date, _copy(rerun / "report.zip", work / "report.zip"))
    report = work / "report"
    report.mkdir()
    extract(work / "report.zip", date, report)
    failures = check(report, date, run["created_at"])
    if failures:
        raise Unusable("The new report failed its check: " + "; ".join(failures))

    if edited:
        _copy(rerun / "edited.webp", work / "edited.webp")
        prompt, usage = edited.get("hero_image_prompt"), edited.get("hero_image_usage")
        if not isinstance(prompt, str) or not (usage is None or isinstance(usage, dict)):
            raise Unusable("The re-run's files are incomplete.")
    if fingerprint_of(report, work / "edited.webp" if edited else None) != reviewed:
        raise Unusable("The new report is not the one you reviewed.")
    if fingerprint_of(work / "live") != compared:
        raise Unusable("The live report changed after you compared it with the new one.")

    summary = json.loads((report / "summary.json").read_bytes())
    if edited:
        os.replace(work / "edited.webp", report / "hero.webp")
        # A new value makes browsers and Cloudflare fetch the new picture.
        summary.update(hero_image_url=f"/data/{date}/hero.webp?v={int(time.time())}",
                       hero_image_prompt=prompt, hero_image_usage=usage)
        with open(report / "summary.json", "w", encoding="utf-8") as file:
            json.dump(summary, file, indent=2, ensure_ascii=False)
    new = {"generated_at": summary.get("generated_at"),
           "hero_image_url": summary.get("hero_image_url")}
    (work / "new.json").write_text(json.dumps(new))
    return {"named": f"job {job}, re-run {queued}, run {run_id}", "head_sha": run["head_sha"]}


def main(args: list[str]) -> int:
    try:
        if len(args) == 5 and args[0] == "open":
            folder = Path(args[3])
            extract(Path(args[1]), args[2], folder)
            answer = {"failures": check(folder, args[2], args[4])}
        elif len(args) == 4 and args[0] == "prepare":
            answer = prepare(Path(args[1]), Path(args[2]), args[3])
        elif args == ["names"]:
            print(*PUBLISHABLE, sep="\n")
            return 0
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Unusable as exc:
        print(json.dumps({"reason": str(exc)}))
        return 4
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
