"""Minimal GitHub REST client for the admin panel.

Only what the panel needs: list runs, dispatch, read job logs and artifacts.
Logs and artifacts are the reason a token is mandatory rather than optional --
run metadata is public on this repo, but those need one.

The host has little memory, so nothing large is ever held whole: logs are read
line by line and an artifact goes to disk, or is read in ranges.
"""

from __future__ import annotations

import hashlib
import io
import logging
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import httpx

__all__ = ["ACTIVE", "GitHubClient", "GitHubError"]

logger = logging.getLogger("admin_service.github")

API = "https://api.github.com"


# Every state in which a run is still to come or going on.
ACTIVE = ("in_progress", "queued", "requested", "waiting", "pending")

_CHUNK = 1 << 16


class GitHubError(RuntimeError):
    """`uncertain`: a request was sent, and whether it had an effect is unknown.
    `gone`: GitHub does not have what was asked for."""

    def __init__(self, message: str, *, uncertain: bool = False, gone: bool = False) -> None:
        super().__init__(message)
        self.uncertain, self.gone = uncertain, gone


def _expiry(said: str | None) -> str:
    if not said:
        return "none"
    try:
        # "2027-03-30 12:00:00 UTC", or with an offset such as -0500.
        return datetime.strptime(said.replace("UTC", "+0000"), "%Y-%m-%d %H:%M:%S %z").isoformat()
    except ValueError:
        return "unreadable"


def _run(run: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": run.get("id"),
        "run_number": run.get("run_number"),
        "status": run.get("status"),
        "conclusion": run.get("conclusion"),
        "event": run.get("event"),
        "display_title": run.get("display_title"),
        "path": str(run.get("path") or "").split("@")[0],
        "head_branch": run.get("head_branch"),
        "actor": (run.get("actor") or {}).get("login"),
        "head_sha": run.get("head_sha"),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "html_url": run.get("html_url"),
        "run_attempt": run.get("run_attempt"),
    }


class _Ranges(io.RawIOBase):
    """A file on a web server, of which only the parts that are read are fetched."""

    def __init__(self, client: httpx.Client, url: str, size: int) -> None:
        self._client, self._url, self._size, self._at = client, url, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._at

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self._at = offset + {io.SEEK_SET: 0, io.SEEK_CUR: self._at, io.SEEK_END: self._size}[whence]
        return self._at

    def readinto(self, buffer: Any) -> int:
        end = min(self._at + len(buffer), self._size)
        if self._at >= end:
            return 0
        response = self._client.get(
            self._url, headers={"Range": f"bytes={self._at}-{end - 1}"})
        if response.status_code != 206 or len(response.content) != end - self._at:
            raise GitHubError(f"part of an artifact could not be read ({response.status_code})")
        buffer[:len(response.content)] = response.content
        self._at = end
        return len(response.content)


class GitHubClient:
    def __init__(self, repo: str, token: str = "", *, timeout: float = 20.0) -> None:
        self._repo = repo
        self._token = token
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _get(self, path: str, **params: Any) -> Any:
        url = f"{API}/repos/{self._repo}{path}"
        try:
            response = httpx.get(
                url, headers=self._headers(), params=params, timeout=self._timeout
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub request failed: {exc}") from exc
        if response.status_code == 403 and not self._token:
            raise GitHubError(
                "GitHub returned 403. Run metadata is public on this repo but logs "
                "are not; set ADMIN_GITHUB_TOKEN."
            )
        if response.status_code == 429 or (
            response.status_code == 403 and "rate limit" in response.text.lower()
        ):
            raise GitHubError(
                "GitHub rate limit reached. Unauthenticated requests are capped at "
                "60/hour; set ADMIN_GITHUB_TOKEN for 5,000."
            )
        if response.status_code >= 400:
            raise GitHubError(f"GitHub {response.status_code} for {path}",
                              gone=response.status_code == 404)
        return response.json()

    def head(self) -> str:
        """The newest commit on main."""
        return str(self._get("/git/ref/heads/main")["object"]["sha"])

    def token(self) -> dict[str, Any]:
        """Whether GitHub accepts the token, and when it ends. Never the token.

        state: working, failing, not_set, or unknown when GitHub gave no answer
        about it. expires: an ISO time, "none" when GitHub reported no end, or
        "unreadable".
        """
        if not self._token:
            return {"state": "not_set", "expires": None, "reason": None}
        try:
            response = httpx.get(f"{API}/repos/{self._repo}", headers=self._headers(),
                                 timeout=self._timeout)
        except httpx.HTTPError:
            return {"state": "unknown", "expires": None, "reason": "GitHub did not answer."}
        code = response.status_code
        limited = code == 429 or (code == 403 and "rate limit" in response.text.lower())
        if code in (401, 403, 404) and not limited:
            why = ("GitHub refused the token." if code == 401
                   else "The token does not open this repository.")
            return {"state": "failing", "expires": None, "reason": f"{why} (HTTP {code})"}
        if code >= 400:
            return {"state": "unknown", "expires": None, "reason": "GitHub's rate limit is reached."
                    if limited else f"GitHub answered with HTTP {code}."}
        return {"state": "working", "reason": None, "expires": _expiry(
            response.headers.get("github-authentication-token-expiration"))}

    def list_runs(self, workflow: str = "daily-pipeline.yml", limit: int = 30,
                  **where: str) -> list[dict]:
        payload = self._get(f"/actions/workflows/{workflow}/runs", per_page=limit, **where)
        return [_run(run) for run in payload.get("workflow_runs", [])]

    def run(self, run_id: int) -> dict:
        return _run(self._get(f"/actions/runs/{run_id}"))

    def run_jobs(self, run_id: int) -> list[dict]:
        """Jobs and steps for one run — the expandable detail in the panel.

        Public on this repo (unlike logs), so it works without a token.
        """
        def seconds(started: str | None, completed: str | None) -> int | None:
            if not started or not completed:
                return None
            try:
                a = datetime.fromisoformat(started.replace("Z", "+00:00"))
                b = datetime.fromisoformat(completed.replace("Z", "+00:00"))
                return max(0, int((b - a).total_seconds()))
            except ValueError:
                return None

        payload = self._get(f"/actions/runs/{run_id}/jobs", per_page=20)
        jobs = []
        for job in payload.get("jobs", []):
            jobs.append({
                "id": job.get("id"),
                "name": job.get("name"),
                "status": job.get("status"),
                "conclusion": job.get("conclusion"),
                "started_at": job.get("started_at"),
                "completed_at": job.get("completed_at"),
                "duration_seconds": seconds(job.get("started_at"), job.get("completed_at")),
                "html_url": job.get("html_url"),
                "steps": [
                    {
                        "number": step.get("number"),
                        "name": step.get("name"),
                        "status": step.get("status"),
                        "conclusion": step.get("conclusion"),
                        "duration_seconds": seconds(
                            step.get("started_at"), step.get("completed_at")
                        ),
                    }
                    for step in (job.get("steps") or [])
                ],
            })
        return jobs

    def active_runs(self, workflow: str = "daily-pipeline.yml") -> list[dict]:
        """Every run that waits or works, in whichever state GitHub has it."""
        found: dict[int, dict] = {}
        for status in ACTIVE:
            payload = self._get(f"/actions/workflows/{workflow}/runs", status=status, per_page=20)
            for run in payload.get("workflow_runs") or []:
                found[run["id"]] = _run(run)
        return list(found.values())

    def dispatch(self, workflow: str, inputs: dict[str, Any], ref: str = "main") -> dict | None:
        """Start a run. Returns its id and address, or None if GitHub gave none."""
        if not self._token:
            raise GitHubError("Starting a run needs ADMIN_GITHUB_TOKEN with actions:write.")
        url = f"{API}/repos/{self._repo}/actions/workflows/{workflow}/dispatches"
        try:
            response = httpx.post(
                url, headers=self._headers(), timeout=self._timeout,
                json={"ref": ref, "inputs": inputs, "return_run_details": True},
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub did not answer: {exc}", uncertain=True) from exc
        if response.status_code >= 500:
            raise GitHubError(f"GitHub answered with {response.status_code}.", uncertain=True)
        if response.status_code not in (200, 204):
            raise GitHubError(f"GitHub refused ({response.status_code}): {response.text[:200]}")
        try:
            body = response.json()
            return {"id": int(body["workflow_run_id"]), "html_url": str(body["html_url"])}
        except (KeyError, TypeError, ValueError):
            return None

    # --- artifacts --------------------------------------------------------

    def artifacts(self, run_id: int) -> list[dict]:
        payload = self._get(f"/actions/runs/{run_id}/artifacts", per_page=100)
        return [{
            "id": a.get("id"), "name": a.get("name"), "size": a.get("size_in_bytes"),
            "digest": str(a.get("digest") or ""), "expired": bool(a.get("expired")),
            "run_id": (a.get("workflow_run") or {}).get("id"),
        } for a in payload.get("artifacts") or []]

    def _location(self, path: str) -> str:
        """Where GitHub keeps a log or an artifact.

        That is a different host, so the token is never sent there: following
        the redirect with it would hand it to a third party.
        """
        if not self._token:
            raise GitHubError("Reading logs and artifacts needs ADMIN_GITHUB_TOKEN.")
        try:
            response = httpx.get(f"{API}/repos/{self._repo}{path}", headers=self._headers(),
                                 follow_redirects=False, timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub request failed: {exc}") from exc
        if response.status_code not in (301, 302, 307) or not response.headers.get("location"):
            raise GitHubError(f"GitHub {response.status_code} for {path}")
        return response.headers["location"]

    def download_artifact(self, artifact: dict, target: Path) -> None:
        """Save an artifact, and check that it is all there and unchanged."""
        url = self._location(f"/actions/artifacts/{artifact['id']}/zip")
        seen, digest = 0, hashlib.sha256()
        try:
            with httpx.stream("GET", url, timeout=self._timeout) as response:
                if response.status_code != 200:
                    raise GitHubError(f"The report could not be downloaded ({response.status_code}).")
                with open(target, "wb") as file:
                    for chunk in response.iter_bytes(_CHUNK):
                        seen += len(chunk)
                        if seen > artifact["size"]:
                            break
                        digest.update(chunk)
                        file.write(chunk)
        except httpx.HTTPError as exc:
            raise GitHubError(f"The report could not be downloaded: {exc}") from exc
        if seen != artifact["size"] or artifact["digest"] != f"sha256:{digest.hexdigest()}":
            raise GitHubError("The downloaded report is not the file that GitHub describes.")

    @contextmanager
    def open_artifact(self, artifact: dict) -> Iterator[zipfile.ZipFile]:
        """Look into an artifact without downloading it."""
        url = self._location(f"/actions/artifacts/{artifact['id']}/zip")
        try:
            with httpx.Client(timeout=self._timeout) as client:
                file = io.BufferedReader(_Ranges(client, url, artifact["size"]), _CHUNK)
                with zipfile.ZipFile(file) as archive:
                    yield archive
        except (httpx.HTTPError, zipfile.BadZipFile) as exc:
            raise GitHubError(f"An artifact could not be read: {exc}") from exc

    # --- logs -------------------------------------------------------------

    def log_lines(self, job_id: int) -> Iterator[str]:
        """The log of one finished job, line by line, without GitHub's timestamps."""
        url = self._location(f"/actions/jobs/{job_id}/logs")
        try:
            with httpx.stream("GET", url, timeout=self._timeout) as response:
                if response.status_code != 200:
                    raise GitHubError(f"The log could not be read ({response.status_code}).")
                for line in response.iter_lines():
                    stamp, _, text = line.partition(" ")
                    yield text if stamp.endswith("Z") else line
        except httpx.HTTPError as exc:
            raise GitHubError(f"The log could not be read: {exc}") from exc
