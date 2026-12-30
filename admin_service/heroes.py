"""Hero drafts: make one, compare it with the live hero, publish it.

Drafts live in the state directory, one folder each, named YYYY-MM-DD-NNN:

    request.json    what to do, written here before the job starts
    start.webp      the image an edit starts from
    result.json     what came out          (scripts/hero_draft.py)
    hero.webp       the draft              (scripts/hero_draft.py)
    highlight.webp  what the edit changed  (scripts/hero_draft.py)
    publish.json    what was reviewed, written here before publishing starts
    published.json  what came out of that  (scripts/publish_hero.sh)

A draft can also be for the report of a re-run that waits for its review. Then
`review` in request.json names the re-run, the draft is compared with that
report's hero instead of the live one, and it is used there, not published.

The folder name is the only thing a host job is given on its command line.
Typed text is only ever in request.json.

This process cannot make or publish anything itself: it has no image key, no
write access to the checkout and no signing key. It starts two host jobs and
reads their results (host_jobs.py).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .host_jobs import HostJobs, Refused, elapsed, read_json, sha256, write, write_json

__all__ = ["HeroDrafts"]

logger = logging.getLogger("admin_service.heroes")

MAKE, PUBLISH = "hero-regen", "publish-hero"
HERO_FIELDS = ("hero_image_url", "hero_image_prompt", "hero_image_usage")
_NAME = re.compile(r"\d{4}-\d{2}-\d{2}-\d{3}")
_COMMIT = re.compile(r"[0-9a-f]{40}")


class HeroDrafts(HostJobs):
    folder = "heroes"
    reviews: Any = None  # the re-runs (admin_service/reruns.py), set by the app

    # --- what is there ----------------------------------------------------

    @staticmethod
    def check_date(date: str) -> str:
        try:
            if datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d") == date:
                return date
        except ValueError:
            pass
        raise Refused(400, "That is not a date.")

    def _live(self, date: str, review: str | None = None) -> bytes | None:
        """The hero that drafts are compared with."""
        if review:
            return self.reviews.hero(review)
        try:
            return (self._day(date) / "hero.webp").read_bytes()
        except FileNotFoundError:
            return None

    def _history(self, date: str) -> list[dict[str, str]] | None:
        """Every published hero of a date, newest first. None if unreadable."""
        since = datetime.strptime(date, "%Y-%m-%d") - timedelta(days=2)
        try:
            out = self._git(
                "log", f"--since={since:%Y-%m-%d}", "--raw", "--no-abbrev",
                "--format=%x01%H%x00%cI%x00%s", "--", f"web/data/{date}/hero.webp",
            ).decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            logger.warning("the hero history of %s could not be read", date)
            return None
        history = []
        for entry in out.split("\x01")[1:]:
            head, _, raw = entry.partition("\n")
            commit, made_at, subject = head.split("\0", 2)
            blob = raw.split()[3] if raw.strip() else ""
            if not blob.strip("0"):
                continue  # this commit removed the hero
            if subject.startswith("data: Auto-update"):
                made_by = "pipeline"
            elif subject.startswith("Publish hero for "):
                made_by = "panel"
            else:
                made_by = "other"
            history.append({"commit": commit, "blob": blob, "made_at": made_at,
                            "made_by": made_by, "subject": subject})
        return history

    def _versions(self, date: str, review: str | None) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
        """The live hero, and the earlier ones without repeats."""
        if review:
            image = self._live(date, review)
            digest = image and sha256(image)
            return image and {
                "sha256": digest, "made_by": "rerun", "made_at": None, "subject": "",
                "url": f"/preview/rerun-{review}/data/{date}/hero.webp?v={digest[:12]}",
            }, []
        image, history = self._live(date), self._history(date)
        live = None
        seen = set()
        if image is not None:
            blob = hashlib.sha1(b"blob %d\0" % len(image) + image).hexdigest()
            seen.add(blob)
            made = next((h for h in history or [] if h["blob"] == blob), {})
            digest = sha256(image)
            live = {
                "sha256": digest,
                "url": f"/data/{date}/hero.webp?v={digest[:12]}",
                "made_by": made.get("made_by", "unknown"),
                "made_at": made.get("made_at"),
                "subject": made.get("subject", ""),
            }
        if history is None:
            return live, None
        versions = []
        for entry in history:
            if entry["blob"] not in seen:
                seen.add(entry["blob"])
                versions.append({
                    "commit": entry["commit"],
                    "url": f"/preview/hero-versions/{date}/{entry['commit']}.webp",
                    "made_by": entry["made_by"],
                    "made_at": entry["made_at"],
                    "subject": entry["subject"],
                })
        return live, versions

    def version(self, date: str, commit: str) -> bytes:
        """An earlier published hero. Only commits that made one are accepted."""
        if _COMMIT.fullmatch(commit) and any(
            entry["commit"] == commit for entry in self._history(self.check_date(date)) or []
        ):
            try:
                return self._git("cat-file", "blob", f"{commit}:web/data/{date}/hero.webp")
            except (OSError, subprocess.SubprocessError):
                pass
        raise Refused(404, "That earlier version could not be found.")

    def find(self, name: str) -> dict[str, Any] | None:
        """A finished draft by its folder name, or None."""
        if not _NAME.fullmatch(name):
            return None
        folder = self.root / name
        request, result = read_json(folder / "request.json"), read_json(folder / "result.json")
        if result.get("outcome") != "ready" or result.get("job") != request.get("job"):
            return None
        try:
            image = (folder / "hero.webp").read_bytes()
        except OSError:
            return None
        digest = sha256(image)
        base = f"/preview/hero-{name}"
        date = request["date"]
        return {
            "id": name,
            "date": date,
            "number": request["number"],
            "mode": request["mode"],
            "instructions": request["instructions"],
            "start": request["start"],
            "review": request.get("review"),
            "compared_with": request["compared_with"],
            "created_at": request["created_at"],
            "sha256": digest,
            "changed": result.get("changed"),
            "url": f"{base}/data/{date}/hero.webp?v={digest[:12]}",
            "highlight_url": f"{base}/highlight.webp?v={digest[:12]}"
            if (folder / "highlight.webp").is_file() else None,
            "page_url": f"/?preview=hero-{name}&date={date}",
        }

    def _drafts(self, date: str, live: str | None, review: str | None) -> list[dict[str, Any]]:
        drafts = []
        for folder in sorted(self.root.glob(f"{date}-*"), reverse=True):
            draft = self.find(folder.name)
            if draft and draft["review"] == review:
                draft["is_live"] = draft["sha256"] == live
                draft["live_changed"] = not draft["is_live"] and draft["compared_with"] != live
                drafts.append(draft)
        return drafts

    def _check_review(self, date: str, review: str | None) -> None:
        self.check_date(date)
        entry = self.reviews.named(review) if review else None
        if review and (entry is None or entry["date"] != date or entry["state"] != "ready"):
            raise Refused(409, "This re-run is no longer waiting for your review.")

    def page(self, date: str, review: str | None = None) -> dict[str, Any]:
        """Everything the Hero screen shows for a date, or for a re-run's report."""
        self._check_review(date, review)
        # Results first: a draft that is finished now must be in the list.
        attempt = self._attempt(date, review)
        publish = None if review else self._publishing(date)
        live, versions = self._versions(date, review)
        if publish and publish["state"] not in self.UNFINISHED:
            newest = self._store.last_job(MAKE, f"{date}-")
            if newest and newest["id"] > publish["job"]:
                publish = None  # work has moved on since
        return {
            "date": date,
            "report": bool(review) or (self._day(date) / "summary.json").is_file(),
            "live": live,
            "versions": versions,
            "drafts": self._drafts(date, live and live["sha256"], review),
            "attempt": attempt,
            "publish": publish,
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def file(self, name: str, path: str) -> Path | bytes | None:
        """A file for `/preview/hero-<name>/<path>`: the report with the draft
        in place, and the images of the Hero screen."""
        draft = self.find(name)
        if draft is None:
            return None
        folder, day, review = self.root / name, f"data/{draft['date']}", draft["review"]
        if review and self.reviews.named(review) is None:
            return None
        if path in ("start.webp", "highlight.webp"):
            return folder / path if (folder / path).is_file() else None
        if path == f"{day}/hero.webp":
            return folder / "hero.webp"
        if path == f"{day}/summary.json":
            result = read_json(folder / "result.json")
            summary = (self.reviews.summary(draft["review"]) if draft["review"]
                       else read_json(self._day(draft["date"]) / "summary.json"))
            values = (f"/{day}/hero.webp?v={draft['sha256'][:12]}",
                      result.get("hero_image_prompt"), result.get("hero_image_usage"))
            return json.dumps({**summary, **dict(zip(HERO_FIELDS, values))},
                              ensure_ascii=False).encode()
        if review:
            return self.reviews.file(review, path)
        if path.startswith("data/"):
            root = (self._settings.repo_dir / "web" / "data").resolve()
            live = (root.parent / path).resolve()
            return live if live.is_relative_to(root) and live.is_file() else None
        return None

    # --- the two jobs -----------------------------------------------------

    def _make_state(self, job: dict[str, Any]) -> tuple[str, str]:
        if job["state"] != "running":
            return ("ready" if job["state"] == "succeeded" else "failed"), job["reason"]
        unit = self._unit(job)  # before the result: a job ends after it wrote one
        result = read_json(self.root / job["target"] / "result.json")
        if result.get("job") == job["id"]:
            if result.get("outcome") == "ready":
                self._finish(job, "succeeded")
                return "ready", ""
            reason = str(result.get("reason") or "The job gave no reason.")
        elif unit.active_state == "unknown":
            return "unknown", "The result of the image job could not be read."
        elif not unit.finished:
            return "making", ""
        else:
            reason = self._ended(job, unit)
        self._finish(job, "failed", reason)
        return "failed", reason

    def _deployed(self, job: dict[str, Any], published: dict[str, Any]) -> tuple[str, str]:
        """Live only when the public site itself returns the new image."""
        date = job["inputs"]["date"]
        live = self._live(date)
        if live is None or sha256(live) not in (
            published["sha256"], job["inputs"]["live_sha256"]
        ):
            reason = "A newer hero replaced it before it was seen on the site."
            self._finish(job, "replaced", reason)
            return "replaced", reason
        try:
            # The report first. The image is cached under its address, so asking
            # for it before the site has it would keep the old one there.
            url = published["hero_image_url"]
            summary = json.loads(self.fetch_public(f"/data/{date}/summary.json"))
            if (summary.get("hero_image_url") != url
                    or sha256(self.fetch_public(url)) != published["sha256"]):
                return "deploying", ""
        except (OSError, ValueError) as exc:
            logger.info("the public site could not be checked: %r", exc)
            return "deploying", "The public site could not be read just now."
        self._finish(job, "succeeded")
        return "live", ""

    def _attempt(self, date: str, review: str | None = None) -> dict[str, Any] | None:
        """The last draft that was asked for, unless it became one."""
        job = next((job for job in self._store.jobs(action=MAKE, target=f"{date}-")
                    if job["inputs"].get("review") == review), None)
        if job is None:
            return None
        state, reason = self._make_state(job)
        if state == "ready":
            return None
        inputs = job["inputs"]
        return {
            "job": job["id"], "state": state, "reason": reason, "elapsed": elapsed(job),
            "number": inputs["number"], "mode": inputs["mode"],
            "instructions": inputs["instructions"], "start_from": inputs["start_from"],
        }

    def _publishing(self, date: str) -> dict[str, Any] | None:
        job = self._store.last_job(PUBLISH, f"{date}-")
        if job is None:
            return None
        state, reason = self._publish_state(job)
        return {"job": job["id"], "number": job["inputs"]["number"], "state": state,
                "reason": reason, "elapsed": elapsed(job)}

    def settle(self) -> None:
        """Record the result of every job that ended."""
        for job in self._store.jobs(running=True):
            if job["action"] == MAKE:
                self._make_state(job)
            elif job["action"] == PUBLISH:
                self._publish_state(job)

    # --- changes ----------------------------------------------------------

    def _start_image(self, date: str, start_from: str, review: str | None) -> tuple[bytes, dict[str, Any]]:
        kind, _, value = start_from.partition(":")
        if kind == "live" and not value:
            image = self._live(date, review)
            if image is not None:
                return image, {"kind": "live"}
            raise Refused(400, "This date has no hero to start from.")
        if kind == "draft" and re.fullmatch(r"\d{1,3}", value):
            draft = self.find(f"{date}-{int(value):03d}")
            if draft and draft["review"] == review:
                return ((self.root / draft["id"] / "hero.webp").read_bytes(),
                        {"kind": "draft", "number": int(value)})
        if kind == "version" and not review:
            try:
                return self.version(date, value), {"kind": "version", "commit": value}
            except Refused:
                pass
        raise Refused(400, "The image to start from is no longer there.")

    def create(self, date: str, principal: str, mode: str, instructions: str,
               start_from: str, review: str | None = None) -> None:
        self._check_review(date, review)
        if mode not in ("edit", "new"):
            raise Refused(400, "Choose an edit or a new image.")
        if mode == "edit" and not instructions.strip():
            raise Refused(400, "Say what should change.")
        with self._lock:
            if not review and not (self._day(date) / "summary.json").is_file():
                raise Refused(404, "There is no report for this date.")
            # One at a time for a date: the drafts for its live report and for
            # a re-run's share their numbers.
            for attempt in (self._attempt(date), self._attempt(date, review)):
                if attempt and attempt["state"] in ("making", "unknown"):
                    raise Refused(409, attempt["reason"] or "A draft is already being made.")
            live = self._live(date, review)
            if mode == "edit":
                image, start = self._start_image(date, start_from, review)
            else:
                # Only to notice an image that did not change.
                image, start, start_from = live, None, ""

            # A number that was once a draft is not used again, so "Draft 2"
            # always means the same picture. A failed try does not use one up.
            number = 1 + max(
                (job["inputs"]["number"]
                 for job in self._store.jobs(action=MAKE, target=f"{date}-", state="succeeded")),
                default=0,
            )
            if number > 999:
                raise Refused(409, "This date has had 999 drafts, which is as far as the "
                                     "numbers go.")
            name = f"{date}-{number:03d}"
            folder = self.root / name
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir()
            folder.chmod(0o2770)  # the host job's user writes here through the group

            inputs = {"date": date, "number": number, "mode": mode,
                      "instructions": instructions, "start_from": start_from}
            if review:
                inputs["review"] = review
                # A new image is drawn from this report's topics.
                write_json(folder / "summary.json", self.reviews.summary(review))
            job = self._store.start_job(principal, MAKE, name, inputs)
            if image is not None:
                write(folder / "start.webp", image)
            write_json(folder / "request.json", {
                "job": job, "date": date, "number": number, "mode": mode,
                "instructions": instructions, "start": start, "review": review,
                "compared_with": live and sha256(live),
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            })
            self._start(job, MAKE, principal, name)

    def _get(self, date: str, number: int) -> dict[str, Any]:
        draft = self.find(f"{self.check_date(date)}-{number:03d}")
        if draft is None:
            raise Refused(404, "That draft is no longer there.")
        return draft

    def draft(self, date: str, number: int) -> dict[str, Any]:
        review = self._get(date, number)["review"]
        self._check_review(date, review)
        live = self._live(date, review)
        return next(d for d in self._drafts(date, live and sha256(live), review)
                    if d["number"] == number)

    def discard(self, date: str, number: int, principal: str) -> None:
        with self._lock:
            draft = self._get(date, number)
            self._attempt(date, draft["review"])  # records the result before its file is gone
            publishing = self._publishing(date)
            if publishing and publishing["number"] == number and (
                publishing["state"] in self.UNFINISHED
            ):
                raise Refused(409, "This draft is being published.")
            job = self._store.start_job(principal, "hero-discard", draft["id"],
                                        {"date": date, "number": number})
            shutil.rmtree(self.root / draft["id"])
            self._store.finish_job(job, "succeeded")

    def _check_live(self, date: str, seen: str | None, review: str | None = None) -> None:
        live = self._live(date, review)
        if (live and sha256(live)) != seen:
            raise Refused(409, "The live hero changed. Compare the draft with the new one first.")

    def keep(self, date: str, number: int, principal: str, live_sha256: str) -> None:
        """The operator has seen the new live hero and still wants this draft."""
        with self._lock:
            draft = self._get(date, number)
            self._check_live(date, live_sha256, draft["review"])
            job = self._store.start_job(
                principal, "hero-keep", draft["id"],
                {"date": date, "number": number, "live_sha256": live_sha256})
            path = self.root / draft["id"] / "request.json"
            write_json(path, {**read_json(path), "compared_with": live_sha256})
            self._store.finish_job(job, "succeeded")

    def publish(self, date: str, number: int, principal: str, draft_sha256: str,
                live_sha256: str | None) -> None:
        """Publish the draft that was on the screen next to the live hero that
        was on the screen. scripts/publish_hero.sh checks both again."""
        with self._lock:
            draft = self._get(date, number)
            if draft["review"]:
                raise Refused(409, "This draft is for a report that is not live. Use it there.")
            publishing = self._publishing(date)
            if publishing and publishing["state"] in ("saving", "unknown"):
                raise Refused(409, publishing["reason"] or "A hero is already being published.")
            if draft["sha256"] != draft_sha256:
                raise Refused(409, "The draft changed. Look at it again first.")
            self._check_live(date, live_sha256)
            if draft["compared_with"] != live_sha256:
                raise Refused(
                    409, "The live hero changed after this draft was made. Keep the draft or "
                         "make it again first.")
            if draft["sha256"] == live_sha256:
                raise Refused(409, "This draft is already the live hero.")
            folder = self.root / draft["id"]
            (folder / "published.json").unlink(missing_ok=True)
            seen = {"draft_sha256": draft_sha256, "live_sha256": live_sha256}
            job = self._store.start_job(principal, PUBLISH, draft["id"],
                                        {"date": date, "number": number, **seen})
            write_json(folder / "publish.json", {"job": job, **seen})
            self._start(job, PUBLISH, principal, draft["id"])

    def use(self, date: str, number: int, principal: str, draft_sha256: str) -> str:
        """Put a draft into the re-run's report that it was made for."""
        with self._lock:
            draft = self._get(date, number)
            review = draft["review"]
            if not review:
                raise Refused(409, "This draft is for the live report.")
            if draft["sha256"] != draft_sha256:
                raise Refused(409, "The draft changed. Look at it again first.")
            folder = self.root / draft["id"]
            job = self._store.start_job(principal, "hero-use", draft["id"], {
                "date": date, "number": number, "review": review, "draft_sha256": draft_sha256})
            try:
                self.reviews.use_hero(review, (folder / "hero.webp").read_bytes(),
                                      read_json(folder / "result.json"))
            except Refused as exc:
                self._store.finish_job(job, "failed", str(exc))
                raise
            self._store.finish_job(job, "succeeded")
            return review

    # --- retention --------------------------------------------------------

    def reap(self, max_age_days: int = 7, now: datetime | None = None) -> int:
        """Delete old drafts, as PreviewManager.reap does with previews."""
        self.settle()
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=max_age_days)
        removed = 0
        with self._lock:
            running = {job["target"] for job in self._store.jobs(running=True)}
            for folder in self.root.iterdir():
                if not _NAME.fullmatch(folder.name) or folder.name in running:
                    continue
                created = read_json(folder / "request.json").get("created_at")
                if created is None or datetime.fromisoformat(created) < cutoff:
                    shutil.rmtree(folder, ignore_errors=True)
                    removed += 1
        return removed
