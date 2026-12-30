"""The Today screen: what needs attention, and what the daily run is doing.

`attention` reads files and stored balances. `run_state` asks GitHub, so it has
a request of its own and a slow GitHub does not hold up the page.

An entry of either has a title, one sentence, a level ("bad" or "warn"), links
that lead somewhere useful, and in `rerun` the date that a re-run could repair.
"""

from __future__ import annotations

from datetime import date as Date, datetime, timedelta
from typing import Any

from .balances import RUN_HOUR
from .github import GitHubClient, GitHubError
from .reports import EASTERN, PROBLEMS, SOURCE_NAMES, Reports, count_text
from .runs import Runs, asked_for, did_real_work, moment

__all__ = ["attention", "run_state", "unchecked"]

# Most serious first.
_NO_REPORT, _FAILED, _EMPTY, _LOW, _RUNNING_OUT, _CUT_SHORT, _UNKNOWN = range(7)


def _short(date: Date) -> str:
    return f"{date:%b} {date.day}"


def _clock(at: datetime) -> str:
    return f"{at:%I:%M %p}".lstrip("0")


def _link(label: str, href: str, external: bool = False) -> dict[str, Any]:
    return {"label": label, "href": href, "external": external}


def _entry(title: str, text: str, level: str, *links: dict[str, Any],
           rerun: str | None = None) -> dict[str, Any]:
    return {"title": title, "text": text, "level": level, "links": list(links), "rerun": rerun}


# --- reports and balances ---------------------------------------------------


def _day_name(date: Date, today: Date) -> str:
    if date == today:
        return "today"
    if date == today - timedelta(days=1):
        return "yesterday"
    return f"{date:%B} {date.day}"


def _source_entry(
    source: dict[str, Any], date: str, day: str, social: dict[str, Any]
) -> dict[str, Any]:
    name, status, count = SOURCE_NAMES[source["name"]], source["status"], source["count"]
    said = " ".join(source["reasons"])
    look = _link("See what came in", f"/admin/sources?source={source['name']}&date={date}")
    billing = []
    if source["no_credit"]:
        if social["state"] in ("empty", "low"):
            billing = [_link("Open billing", social["billing_url"], external=True)]
            said = "Top up SocialData before you re-run."
        else:
            now = (f"It is {social['text']} now." if social["text"]
                   else "Its balance now is unknown.")
            said = f"{source['reasons'][0]} {now}"
    if status == "failed" and not count:
        title = f"{name} is missing from {day}"
    elif status == "failed":
        title = f"{name} failed {'on ' if day[0].isupper() else ''}{day}"
    elif status == "low":
        title = f"Most of {name} is missing from {day}"
        if not billing or day != "today":
            said, billing = f"{count_text(source['name'], count)}. {source['reasons'][-1]}", []
    else:
        what = "was cut short" if status == "cut_short" else "could not be checked"
        title = f"{name} {what} {'on ' if day[0].isupper() else ''}{day}"
    level = "bad" if status in ("failed", "low") else "warn"
    return _entry(title, said, level, *(billing or [look]),
                  rerun=date if level == "bad" else None)


def _balance_entry(row: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    vendor, state = row["vendor"], row["state"]
    if state not in ("low", "empty"):
        return None
    billing = _link("Open billing", row["billing_url"], external=True)
    if state == "empty":
        title, text = {
            "socialdata": ("SocialData is empty", "Twitter stays out of every report until it is topped up."),
            "scrapecreators": ("Reddit credits are used up", "No report can be made without Reddit."),
            "openrouter": ("OpenRouter is empty", "Reports and hero drafts need it."),
        }[vendor]
        return _EMPTY, _entry(title, text, "bad", billing)
    if vendor == "socialdata":
        return _EMPTY, _entry("The SocialData top-up did not happen",
                              f"{row['text']} left. It should top itself up at $5.", "bad", billing)
    name = "Reddit credits run" if vendor == "scrapecreators" else "OpenRouter credit runs"
    return _RUNNING_OUT, _entry(
        f"{name} out in about {row['days_text']}",
        f"{row['text']} left. A day uses about {row['daily_text']}.", "warn", billing)


def attention(
    reports: Reports, balances: list[dict[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    """The newest report, the day before it and the balances. Most serious first."""
    today = now.astimezone(EASTERN).date()
    social = next(row for row in balances if row["vendor"] == "socialdata")
    found: list[tuple[int, dict[str, Any]]] = []
    days = reports.latest(2)
    for day in days:
        date = Date.fromisoformat(day["date"])
        if Date.fromisoformat(days[0]["date"]) - date > timedelta(days=1):
            before = Date.fromisoformat(days[0]["date"]) - timedelta(days=1)
            found.append((_NO_REPORT, _entry(
                f"There is no report for {_day_name(before, today)}",
                "Readers cannot open that date.", "bad", _link("Open Days", "/admin/days"),
                rerun=before.isoformat())))
            break
        name = _day_name(date, today)
        if day["invalid"]:
            whose = f"{name[0].upper()}{name[1:]}'s" if name[0].islower() else f"The {name}"
            found.append((_NO_REPORT, _entry(
                f"{whose} report failed its check", " ".join(day["invalid"]), "bad",
                _link("See the page", day["page_url"], external=True), rerun=day["date"])))
        rank = {"failed": _FAILED, "low": _LOW, "cut_short": _CUT_SHORT, "unknown": _UNKNOWN}
        found += [
            (rank[source["status"]], _source_entry(source, day["date"], name, social))
            for source in day["sources"].values() if source["status"] in PROBLEMS
        ]
    explained = any(link["href"] == social["billing_url"] for _, e in found for link in e["links"])
    for row in balances:
        entry = _balance_entry(row)
        if entry and not (row is social and explained):
            found.append(entry)
    return [entry for _, entry in sorted(found, key=lambda pair: pair[0])]


def unchecked(balances: list[dict[str, Any]]) -> list[str]:
    """What "Nothing needs attention" cannot vouch for."""
    return [f"the {row['label']} balance" for row in balances
            if row["state"] in ("unknown", "not_connected")]


# --- the daily run ------------------------------------------------------------


def _steps(github: GitHubClient, run: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    try:
        return [(job, step) for job in github.run_jobs(run["id"]) for step in job["steps"]]
    except GitHubError:
        return []  # the run itself was read, so its state is known


def _failure(github: GitHubClient, run: dict[str, Any], today: Date) -> tuple[str, dict[str, Any]]:
    started = moment(run["created_at"])
    when = ""
    if started:
        started = started.astimezone(EASTERN)
        on = "" if started.date() == today else f"on {_short(started.date())} "
        when = f" that started {on}at {_clock(started)}"
    failed = next(((job, step) for job, step in _steps(github, run)
                   if step["conclusion"] in ("failure", "timed_out")), None)
    if failed is None:
        return f"The run{when} failed.", _link("See the run", run["html_url"], external=True)
    job, step = failed
    href = job["html_url"] or run["html_url"]
    if step.get("number"):
        href += f"#step:{step['number']}:1"
    return (f"The run{when} failed at \u201c{step['name']}\u201d.",
            _link("See the failed step", href, external=True))


def run_state(github: GitHubClient, reports: Reports, now: datetime) -> dict[str, Any]:
    """state: running, queued, failed, idle, or unknown when GitHub cannot be read."""
    now = now.astimezone(EASTERN)
    today = now.date()
    latest = reports.latest()
    published = bool(latest) and latest[0]["date"] >= today.isoformat()
    missing = not published and now.hour >= RUN_HOUR
    answer: dict[str, Any] = {"state": "idle", "step": None, "started_at": None, "html_url": None,
                              "report_date": None, "typical_seconds": None, "attention": [], "error": None}

    def no_report(text: str, *links: dict[str, Any], rerun: bool = True) -> dict[str, Any]:
        return _entry("There is no report for today", text, "bad", *links,
                      rerun=today.isoformat() if rerun else None)

    try:
        # The panel's own runs publish nothing and are on the screen as re-runs.
        runs = [run for run in github.list_runs(limit=30)
                if not str(asked_for(run)[1]).startswith("panel ")]
    except GitHubError as exc:
        text = "GitHub could not be read, so it is not known whether a run is working on it."
        return {**answer, "state": "unknown", "error": str(exc),
                "attention": [no_report(text, rerun=False)] if missing else []}

    going = [run for run in runs if run["status"] != "completed"]
    active = next((run for run in going if asked_for(run)[0] in (None, today.isoformat())),
                  going[0] if going else None)
    if active:
        date = asked_for(active)[0]
        step = next((step["name"] for _, step in _steps(github, active)
                     if step["status"] == "in_progress"), None)
        return {**answer, "state": "running" if active["status"] == "in_progress" else "queued",
                "step": step, "started_at": active["created_at"], "html_url": active["html_url"],
                "report_date": date, "typical_seconds": Runs.typical(runs),
                "attention": [no_report(f"The run that is going on is for {_short(Date.fromisoformat(date))}.")]
                if missing and date not in (None, today.isoformat()) else []}

    newest = next((run for run in runs
                   if run["conclusion"] != "success" or did_real_work(run)), None)
    if newest and newest["conclusion"] not in ("success", "cancelled", "skipped", "neutral"):
        text, link = _failure(github, newest, today)
        if missing:
            entry = no_report(text, link)
        else:
            date = asked_for(newest)[0]
            if date is None:
                text += " GitHub does not say for which report."
            elif date != today.isoformat():
                text += f" It was for {_short(Date.fromisoformat(date))}."
            entry = _entry("The newest run failed", text, "bad", link)
        return {**answer, "state": "failed", "started_at": newest["created_at"],
                "html_url": newest["html_url"], "attention": [entry]}
    if missing:
        answer["attention"] = [no_report("No run is working on it.")]
    return answer
