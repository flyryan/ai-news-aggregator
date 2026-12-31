"""What the host's deploy log says about the last deploy.

Two scripts write to logs/deploy.log: scripts/deploy.sh, after a push to main,
and scripts/verified_sync.sh, for the nightly sync and the panel's button. Only
the first also pushes the mirror. Each line of theirs starts with the host's
local time; git's own output stands between them without one.

Nothing is filled in: what the log does not say is None.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__all__ = ["read_deploys"]

_TAIL = 64 * 1024  # bytes at the end of the log, which are many deploys

_LINE = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}): (.*)")
_ACCEPTED = re.compile(r"Signature OK: origin/main tip ([0-9a-f]{40}) ")
_REFUSED = re.compile(r"ABORT: origin/main tip ([0-9a-f]{40}) failed signed-commit verification")
_BYPASSED = re.compile(r"WARNING: signature check bypassed .*\(target ([0-9a-f]{40})\)")


def _tail(path: Path) -> str | None:
    try:
        with path.open("rb") as log:
            start = max(0, log.seek(0, os.SEEK_END) - _TAIL)
            log.seek(start)
            data = log.read(_TAIL)
    except OSError:
        return None
    if start:  # the first line is probably only the end of one
        data = data.partition(b"\n")[2]
    return data.decode("utf-8", "replace")


def _signature(said: str) -> tuple[str, str] | None:
    for outcome, pattern in (("accepted", _ACCEPTED), ("refused", _REFUSED),
                             ("bypassed", _BYPASSED)):
        found = pattern.match(said)
        if found:
            return outcome, found[1]
    return None


def read_deploys(path: Path) -> dict[str, Any] | None:
    """The last deploy, and the commit that the newest check refused, if it did.

    None if the log cannot be read. `mirror` is "pushed", "started" when the log
    does not say that the push ended, or None; `ended` tells whether the deploy
    reached its last line.
    """
    text = _tail(path)
    if text is None:
        return None
    deploy: dict[str, Any] | None = None
    in_deploy = False
    refused: str | None = None
    for line in text.splitlines():
        found = _LINE.match(line)
        if not found:
            continue
        said = found[2]
        if said == "=== Deploy started ===":
            in_deploy = True
            at = datetime.strptime(found[1], "%Y-%m-%d %H:%M:%S").astimezone(timezone.utc)
            deploy = {"at": at.isoformat(), "commit": None, "signature": None,
                      "mirror": None, "ended": False}
        elif said == "Fetching origin/main...":
            in_deploy = False
        signature = _signature(said)
        if signature:
            outcome, commit = signature
            refused = commit if outcome == "refused" else None
        if not in_deploy or deploy is None:
            continue
        if signature:
            deploy["signature"], deploy["commit"] = signature
        elif said.startswith("Pushing to github-emu"):
            deploy["mirror"] = "started"
        elif said.startswith("Push to github-emu completed"):
            deploy["mirror"] = "pushed"
        elif said == "=== Deploy completed successfully ===":
            deploy["ended"] = True
            in_deploy = False
    return {"deploy": deploy, "refused": refused}
