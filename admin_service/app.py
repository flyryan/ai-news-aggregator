"""FastAPI application for the admin panel.

Auth is a dependency on every route except /api/health, which exists so
systemd and a human with SSH can tell the process is alive without holding a
token. Health returns liveness only -- never configuration or version detail
that would help someone probing the origin.

The Access session rides along on any request a browser makes to this origin,
including one that another site caused. So every /api call except /api/health
must also carry X-Requested-With, and every request that changes something must
come from the panel's own Origin.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from pydantic import BaseModel

from datetime import date as Date, datetime

from .actions import ACTIONS, ActionError, ActionRunner
from .activity import Activity
from .auth import CF_JWT_HEADER, AccessVerifier, AuthError, NotAuthorized, Principal
from .balances import Balances
from .config import AdminSettings
from .dashboard import cost_series, latest_report
from .github import GitHubClient, GitHubError
from .heroes import HeroDrafts
from .host_jobs import Refused
from .reports import EASTERN, SOURCES, Reports
from .reruns import Reruns
from .runs import Runs
from .store import AdminStore
from .today import attention, run_state, unchecked

logger = logging.getLogger("admin_service")


class DraftRequest(BaseModel):
    mode: str = "edit"  # "edit" the starting image, or make a "new" one
    instructions: str = ""
    start_from: str = "live"  # "live", "draft:<number>" or "version:<commit>"
    review: str | None = None  # the re-run whose report the draft is for


class KeepRequest(BaseModel):
    live_sha256: str


class UseRequest(BaseModel):
    draft_sha256: str


class PublishRequest(BaseModel):
    """What was on the screen when Publish was pressed."""

    draft_sha256: str
    live_sha256: str | None = None  # null when the date had no hero


class KeepReportRequest(BaseModel):
    live_id: str


class PublishReportRequest(BaseModel):
    """The two reports that were on the screen when Publish was pressed."""

    report_id: str
    live_id: str


def _log_to_journal() -> None:
    """Send this service's own log lines to stderr, and so to the journal.

    Uvicorn sets up only its own loggers, which would drop the audit lines.
    """
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler())
        logger.setLevel(logging.INFO)
        logger.propagate = False


def create_app(
    settings: AdminSettings | None = None,
    verifier: AccessVerifier | None = None,
    store: AdminStore | None = None,
    github: GitHubClient | None = None,
) -> FastAPI:
    settings = settings or AdminSettings.from_env()
    verifier = verifier or AccessVerifier(settings)
    store = store or AdminStore(settings.state_db)

    runner = ActionRunner(store)
    heroes = HeroDrafts(settings, store, runner)
    github = github or GitHubClient(settings.github_repo, settings.github_token)
    reports = Reports(settings.repo_dir, settings.public_site_url)
    balances = Balances(store, settings.repo_dir)
    runs = Runs(github, store, settings.repo_dir)
    reruns = Reruns(settings, store, runner, github, runs, reports, balances)
    heroes.reviews = reruns
    activity = Activity(store, github, runs, reruns)

    def _reap() -> None:
        # The previous admin service left 2.4 GB of orphaned worktrees behind;
        # retention is load-bearing, not tidiness. Never let it hurt the app.
        try:
            removed = reruns.reap() + heroes.reap()
            if removed:
                logger.info("deleted %d old draft(s) and report(s)", removed)
        except Exception:  # noqa: BLE001 - retention must never take the panel down
            logger.exception("old drafts and reports could not be deleted")

    queue_changed = asyncio.Event()
    wake = lambda: None  # noqa: E731 - set while the service runs

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        _log_to_journal()
        _reap()

        async def daily() -> None:
            while True:
                await asyncio.sleep(24 * 3600)
                _reap()

        async def hourly() -> None:
            while True:
                try:
                    await asyncio.to_thread(balances.sample)
                except Exception:  # noqa: BLE001 - nor must a balance
                    logger.exception("the balances could not be sampled")
                await asyncio.sleep(3600)

        async def follow_reruns() -> None:
            while True:
                queue_changed.clear()
                try:
                    await asyncio.to_thread(reruns.advance)
                    await asyncio.to_thread(runs.learn)
                except Exception:  # noqa: BLE001 - the next round tries again
                    logger.exception("the queue of re-runs could not be followed")
                try:
                    await asyncio.wait_for(queue_changed.wait(), 30)
                except asyncio.TimeoutError:
                    pass

        nonlocal wake
        loop = asyncio.get_running_loop()
        wake = lambda: loop.call_soon_threadsafe(queue_changed.set)  # noqa: E731
        tasks = [asyncio.create_task(work()) for work in (daily, hourly, follow_reruns)]
        try:
            yield
        finally:
            wake = lambda: None  # noqa: E731
            for task in tasks:
                task.cancel()

    app = FastAPI(
        title="AATF admin",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.verifier = verifier
    app.state.store = store
    app.state.runner = runner
    app.state.heroes = heroes
    app.state.reruns = reruns
    app.state.runs = runs
    app.state.github = github

    @app.middleware("http")
    async def check_request(request: Request, call_next):
        # Middleware rather than a dependency, so a route added later cannot
        # forget it. It runs before the Access check and never replaces it.
        path = request.scope["path"]
        problem = None
        if (
            path.startswith("/api/")
            and path != "/api/health"
            and request.headers.get("x-requested-with", "").lower() != "xmlhttprequest"
        ):
            problem = "This request needs the header X-Requested-With: XMLHttpRequest."
        elif (
            request.method not in ("GET", "HEAD", "OPTIONS")
            and request.headers.get("origin", "") not in settings.admin_origins
        ):
            problem = "Changes are accepted only from the admin panel's own address."
        if problem:
            logger.warning("refused %s %r: %s", request.method, path, problem)
            return JSONResponse({"detail": problem}, status_code=403)
        return await call_next(request)

    def require_principal(request: Request) -> Principal:
        # Local development only. ADMIN_DEV is never set on the host: the
        # provisioned env file does not define it, the systemd unit does not
        # pass it, and a guard test fails if it is set while the suite runs.
        # Kept explicit and noisy rather than clever, because an auth bypass
        # that is easy to enable by accident is the bug this whole service was
        # designed to avoid.
        if os.environ.get("ADMIN_DEV") == "1":
            logger.warning("ADMIN_DEV=1: bypassing Access verification (dev only)")
            return Principal(email="dev@localhost", subject="dev", kind="user")

        token = request.headers.get(CF_JWT_HEADER, "")
        try:
            return request.app.state.verifier.verify(token)
        except NotAuthorized as exc:
            logger.warning("authorization refused: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not an authorized operator.",
            ) from exc
        except AuthError as exc:
            logger.warning("authentication refused: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Cloudflare Access authentication required.",
            ) from exc

    def require_person(principal: Principal = Depends(require_principal)) -> Principal:
        """For changes: a service token can read, and that is all."""
        if principal.kind != "user":
            raise HTTPException(status_code=403, detail="Only a signed-in person can do this.")
        return principal

    # Exposed so later modules can reuse the same dependency without rebuilding it.
    app.state.require_principal = require_principal

    @app.get("/api/health")
    def health() -> JSONResponse:
        # Unauthenticated on purpose, and deliberately uninformative.
        return JSONResponse({"status": "ok"})

    @app.get("/api/me")
    def me(principal: Principal = Depends(require_principal)) -> dict:
        return {
            "email": principal.email,
            "kind": principal.kind,
            "subject": principal.subject,
        }

    @app.get("/api/audit")
    def audit(
        limit: int = 50, principal: Principal = Depends(require_principal)
    ) -> dict:
        limit = max(1, min(limit, 500))
        return {"actions": store.recent_actions(limit)}

    # --- Today, Days and Sources ----------------------------------------------

    def _checked_date(value: str) -> str:
        """Dates become paths, so only a real YYYY-MM-DD gets through."""
        try:
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                return Date.fromisoformat(value).isoformat()
        except ValueError:
            pass
        raise HTTPException(status_code=400, detail="Invalid date.")

    @app.get("/api/today")
    def today_screen(principal: Principal = Depends(require_principal)) -> dict:
        now = datetime.now(EASTERN)
        latest = reports.latest()
        date = latest[0]["date"] if latest else None
        rows = balances.rows(now)
        recent = reports.days(now.date().isoformat(), before=date, limit=5) if date else {"days": []}
        return {
            "today": now.date().isoformat(),
            "day": reports.day(date) if date else None,
            "attention": attention(reports, rows, now),
            "unchecked": unchecked(rows),
            "balances": rows,
            "recent": recent["days"],
        }

    @app.get("/api/run")
    def daily_run(principal: Principal = Depends(require_principal)) -> dict:
        return run_state(github, reports, datetime.now(EASTERN))

    @app.get("/api/balances")
    def read_balances(principal: Principal = Depends(require_principal)) -> dict:
        balances.read()
        return {"balances": balances.rows()}

    @app.get("/api/days")
    def list_days(
        before: str | None = None,
        limit: int = 30,
        problems: bool = False,
        principal: Principal = Depends(require_principal),
    ) -> dict:
        return reports.days(
            datetime.now(EASTERN).date().isoformat(),
            before=_checked_date(before) if before else None,
            limit=max(1, min(limit, 100)), problems=problems)

    @app.get("/api/days/{date}")
    def one_day(date: str, principal: Principal = Depends(require_principal)) -> dict:
        day = reports.day(_checked_date(date))
        if day is None:
            raise HTTPException(status_code=404, detail="There is no report for this date.")
        return day

    @app.get("/api/sources")
    def source_grid(days: int = 30, principal: Principal = Depends(require_principal)) -> dict:
        if days not in (30, 90, 180):
            raise HTTPException(status_code=400, detail="Choose 30, 90 or 180 days.")
        return reports.grid(days)

    @app.get("/api/sources/{source}/{date}")
    def source_day(
        source: str, date: str, principal: Principal = Depends(require_principal)
    ) -> dict:
        if source not in SOURCES:
            raise HTTPException(status_code=400, detail="Unknown source.")
        return reports.source_day(source, _checked_date(date))

    # --- the earlier page: runs and cost --------------------------------------

    @app.get("/api/dashboard/latest")
    def dashboard_latest(principal: Principal = Depends(require_principal)) -> dict:
        return {"latest": latest_report(settings.repo_dir / "web")}

    @app.get("/api/dashboard/cost")
    def dashboard_cost(
        days: int = 90, principal: Principal = Depends(require_principal)
    ) -> dict:
        return {"runs": cost_series(settings.repo_dir / "web", days=max(7, min(days, 400)))}

    @app.get("/api/dashboard/runs")
    def dashboard_runs(
        limit: int = 30, principal: Principal = Depends(require_principal)
    ) -> dict:
        try:
            found = runs.newest(max(1, min(limit, 100)))
        except GitHubError as exc:
            # A GitHub outage or missing token must degrade this panel, not the page.
            return {"runs": [], "error": str(exc)}

        # Half of the "successful" runs are 15-second schedule-gate no-ops, so
        # each carries did_real_work: hiding them would be a distortion too.
        return {"runs": found}

    @app.get("/api/dashboard/runs/{run_id}/jobs")
    def dashboard_run_jobs(
        run_id: int, principal: Principal = Depends(require_principal)
    ) -> dict:
        try:
            return {"jobs": github.run_jobs(run_id)}
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/dashboard/runs/{run_id}/logs")
    def dashboard_run_logs(
        run_id: int, lines: int = 400, principal: Principal = Depends(require_principal)
    ) -> dict:
        """Tail of the run's job logs. Requires ADMIN_GITHUB_TOKEN: run
        metadata is public on this repo, but the logs endpoint 403s
        unauthenticated -- which is what makes the PAT mandatory."""
        try:
            tail = github.job_logs(run_id, max(50, min(lines, 2000)))
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"run_id": run_id, "lines": tail}

    # --- privileged actions -------------------------------------------------

    @app.get("/api/actions")
    def list_actions(principal: Principal = Depends(require_principal)) -> dict:
        return {
            "actions": [
                {
                    "name": spec.name,
                    "description": spec.description,
                    "needs_arg": spec.needs_arg,
                    "danger": spec.danger,
                }
                for spec in ACTIONS.values()
                # Internal actions have a screen of their own with a review;
                # listing them here would offer a raw id text box.
                if not spec.internal
            ]
        }

    @app.post("/api/actions/{action}")
    def run_action(
        action: str,
        arg: str | None = None,
        principal: Principal = Depends(require_principal),
    ) -> dict:
        if action in ACTIONS and ACTIONS[action].internal:
            raise HTTPException(status_code=400, detail=f"{action} is not started from here.")
        try:
            unit = runner.start(action, principal.email, arg)
        except ActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"unit": unit, "started": True}

    @app.get("/api/actions/status/{unit}")
    def action_status(
        unit: str, principal: Principal = Depends(require_principal)
    ) -> dict:
        state = runner.status(unit)
        return {
            "unit": state.unit,
            "active_state": state.active_state,
            "result": state.result,
            "exit_code": state.exit_code,
            "finished": state.finished,
            "succeeded": state.succeeded,
        }

    @app.get("/api/actions/logs/{unit}")
    def action_logs(
        unit: str, lines: int = 200, principal: Principal = Depends(require_principal)
    ) -> dict:
        return {"unit": unit, "lines": runner.logs(unit, lines)}

    # --- heroes ---------------------------------------------------------------

    @app.exception_handler(Refused)
    def refused(_: Request, exc: Refused) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.get("/api/heroes/{date}")
    def hero_page(
        date: str, review: str | None = None, principal: Principal = Depends(require_principal)
    ) -> dict:
        return heroes.page(date, review)

    @app.post("/api/heroes/{date}/drafts")
    def make_hero_draft(
        date: str, body: DraftRequest, principal: Principal = Depends(require_person)
    ) -> dict:
        heroes.create(date, principal.email, body.mode, body.instructions, body.start_from,
                      body.review)
        return heroes.page(date, body.review)

    @app.get("/api/heroes/{date}/drafts/{number}")
    def hero_draft(
        date: str, number: int, principal: Principal = Depends(require_principal)
    ) -> dict:
        return heroes.draft(date, number)

    @app.delete("/api/heroes/{date}/drafts/{number}")
    def discard_hero_draft(
        date: str, number: int, principal: Principal = Depends(require_person)
    ) -> dict:
        review = (heroes.find(f"{_checked_date(date)}-{number:03d}") or {}).get("review")
        heroes.discard(date, number, principal.email)
        return heroes.page(date, review)

    @app.post("/api/heroes/{date}/drafts/{number}/keep")
    def keep_hero_draft(
        date: str, number: int, body: KeepRequest,
        principal: Principal = Depends(require_person),
    ) -> dict:
        heroes.keep(date, number, principal.email, body.live_sha256)
        return heroes.page(date, heroes.draft(date, number)["review"])

    @app.post("/api/heroes/{date}/drafts/{number}/use")
    def use_hero_draft(
        date: str, number: int, body: UseRequest,
        principal: Principal = Depends(require_person),
    ) -> dict:
        """Put a draft into the re-run's report, which stays unpublished."""
        return heroes.page(date, heroes.use(date, number, principal.email, body.draft_sha256))

    @app.post("/api/heroes/{date}/drafts/{number}/publish")
    def publish_hero_draft(
        date: str, number: int, body: PublishRequest,
        principal: Principal = Depends(require_person),
    ) -> dict:
        heroes.publish(date, number, principal.email, body.draft_sha256, body.live_sha256)
        return heroes.page(date)

    # --- re-runs --------------------------------------------------------------

    @app.get("/api/queue")
    def rerun_queue(principal: Principal = Depends(require_principal)) -> dict:
        return {"queue": reruns.queue()}

    @app.get("/api/days/{date}/rerun")
    def rerun_offer(date: str, principal: Principal = Depends(require_principal)) -> dict:
        return reruns.offer(_checked_date(date))

    @app.post("/api/days/{date}/rerun")
    def ask_for_rerun(date: str, principal: Principal = Depends(require_person)) -> dict:
        reruns.add(_checked_date(date), principal.email)
        wake()
        return {"queue": reruns.queue()}

    @app.get("/api/days/{date}/runs")
    def runs_of_date(date: str, principal: Principal = Depends(require_principal)) -> dict:
        return reruns.of_date(_checked_date(date))

    @app.delete("/api/queue/{job_id}")
    def remove_rerun(job_id: int, principal: Principal = Depends(require_person)) -> dict:
        reruns.remove(job_id, principal.email)
        wake()
        return {"queue": reruns.queue()}

    @app.get("/api/reviews/{job_id}")
    def show_review(job_id: int, principal: Principal = Depends(require_principal)) -> dict:
        return reruns.review(job_id)

    @app.post("/api/reviews/{job_id}/publish")
    def publish_rerun(
        job_id: int, body: PublishReportRequest, principal: Principal = Depends(require_person)
    ) -> dict:
        reruns.publish(job_id, principal.email, body.report_id, body.live_id)
        return reruns.review(job_id)

    @app.post("/api/reviews/{job_id}/keep")
    def keep_rerun(
        job_id: int, body: KeepReportRequest, principal: Principal = Depends(require_person)
    ) -> dict:
        reruns.keep(job_id, principal.email, body.live_id)
        return reruns.review(job_id)

    @app.delete("/api/reviews/{job_id}")
    def discard_rerun(job_id: int, principal: Principal = Depends(require_person)) -> dict:
        reruns.discard(job_id, principal.email)
        return reruns.review(job_id)

    @app.delete("/api/reviews/{job_id}/hero")
    def undo_rerun_hero(job_id: int, principal: Principal = Depends(require_person)) -> dict:
        reruns.undo_hero(job_id, principal.email)
        return reruns.review(job_id)

    # --- Activity ---------------------------------------------------------------

    @app.get("/api/runs")
    def list_runs(principal: Principal = Depends(require_principal)) -> dict:
        return activity.runs()

    @app.get("/api/runs/{run_id}")
    def show_run(run_id: int, principal: Principal = Depends(require_principal)) -> dict:
        try:
            return activity.run(run_id)
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/history")
    def show_history(limit: int = 50, principal: Principal = Depends(require_principal)) -> dict:
        heroes.settle()
        reruns.settle()
        return activity.history(max(1, limit))

    # --- jobs -----------------------------------------------------------------

    @app.get("/api/jobs")
    def list_jobs(
        running: bool = False, principal: Principal = Depends(require_principal)
    ) -> dict:
        """Recent jobs, or with ?running=1 what is queued or running now."""
        heroes.settle()
        reruns.settle()
        jobs = store.jobs(running=running, limit=50)
        if running:
            # The other actions are not jobs yet; systemd knows if they run.
            for name, spec in ACTIONS.items():
                if spec.needs_arg:
                    continue
                state = runner.status(spec.unit)
                if state.active_state != "unknown" and not state.finished:
                    jobs.append({"id": None, "action": name, "target": None,
                                 "started_at": None, "state": "running"})
        return {"jobs": jobs}

    @app.get("/api/jobs/{job_id}")
    def show_job(job_id: int, principal: Principal = Depends(require_principal)) -> dict:
        heroes.settle()
        reruns.settle()
        job = store.job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="No such job.")
        output = heroes.output(job) if job["action"] in ACTIONS else []
        return {**job, "output": output}

    # `private`: Cloudflare is in front of this address and keeps images.
    _PRIVATE = {"Cache-Control": "private"}

    @app.get("/preview/hero-versions/{date}/{commit}.webp")
    def serve_hero_version(
        date: str, commit: str, principal: Principal = Depends(require_principal)
    ) -> Response:
        return Response(heroes.version(date, commit), media_type="image/webp", headers=_PRIVATE)

    @app.get("/preview/{job_id}/{path:path}")
    def serve_preview(
        job_id: str, path: str = "", principal: Principal = Depends(require_principal)
    ):
        """Serve a draft's data files. Its page is `/?preview=<job>&date=<date>`:
        the SvelteKit router has no /preview/... route."""
        kind, _, name = job_id.partition("-")
        owner = {"hero": heroes, "rerun": reruns}.get(kind)
        found = owner.file(name, path) if owner else None
        if found is None:
            raise HTTPException(status_code=404, detail="Not in this draft.")
        if isinstance(found, bytes):
            return Response(found, media_type="application/json",
                            headers={"Cache-Control": "no-store"})
        return FileResponse(found, media_type=_MEDIA_TYPES.get(found.suffix), headers=_PRIVATE)

    # --- the site itself ------------------------------------------------------
    #
    # The panel is the same built SPA the public site serves; the admin origin
    # must serve it because adminApi fetches relative paths on this origin. The
    # host has no node and web/_app is gitignored, so the bundle comes from
    # deploy/export_web_bundle.sh (extracted from the web Docker image); the
    # checkout fallback exists for local dev, where npm run build populates web/.
    # Registered last: every /api and /preview route above wins first.

    def _bundle_root() -> Path:
        exported = settings.site_dir
        if (exported / "index.html").is_file():
            return exported.resolve()
        return (settings.repo_dir / "web").resolve()

    _MEDIA_TYPES = {".webp": "image/webp", ".gz": "application/gzip", ".xml": "application/xml"}

    def _preview_label(job_id: str) -> str | None:
        """What the draft banner says, or None if there is no such draft."""
        if job_id.startswith("hero-"):
            draft = heroes.find(job_id.removeprefix("hero-"))
            if draft is None or draft["review"] and reruns.named(draft["review"]) is None:
                return None
            day = datetime.strptime(draft["date"], "%Y-%m-%d")
            return f"Hero draft {draft['number']} for {day:%B} {day.day}, {day.year}"
        if job_id.startswith("rerun-"):
            return reruns.label(job_id.removeprefix("rerun-"))
        return None

    @app.get("/{path:path}")
    def serve_site(
        request: Request, path: str = "", principal: Principal = Depends(require_principal)
    ):
        if path.startswith(("api/", "preview/")):
            raise HTTPException(status_code=404, detail="Not found.")

        # Typing the bare hostname should land on the panel -- that is what
        # this origin is for. Only the truly bare root redirects: query-param
        # roots are real pages here (`/?preview=` renders a draft, `/?date=`
        # browses a report) and must not bounce to /admin.
        if path == "" and not request.query_params:
            return RedirectResponse("/admin", status_code=307)

        # Live data and assets come from the checkout, which the git sync keeps
        # current; the exported bundle deliberately excludes both.
        if path.startswith(("data/", "assets/")):
            root = (settings.repo_dir / "web").resolve()
            candidate = (root / path).resolve()
            if not candidate.is_relative_to(root):
                raise HTTPException(status_code=400, detail="Invalid path.")
            if not candidate.is_file():
                raise HTTPException(status_code=404, detail="Not found.")
            return FileResponse(candidate, media_type=_MEDIA_TYPES.get(candidate.suffix))

        root = _bundle_root()
        target = (root / (path or "index.html")).resolve()
        if not target.is_relative_to(root):
            raise HTTPException(status_code=400, detail="Invalid path.")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            # SPA fallback: /admin, /archive?date=..., /replay all hydrate from
            # the shell, same as nginx's try_files on the public origin.
            target = root / "index.html"
        if not target.is_file():
            raise HTTPException(
                status_code=503,
                detail=(
                    "No site bundle. On the host run deploy/export_web_bundle.sh; "
                    "locally run `npm run build` in frontend/."
                ),
            )

        if target.suffix != ".html":
            return FileResponse(target, media_type=_MEDIA_TYPES.get(target.suffix))

        html = target.read_text()

        # ?preview=<job> renders the SPA against that preview's data tree. The
        # base travels as a data-* attribute on the existing <body> tag -- an
        # injected inline <script> would be blocked by the page's CSP hash. An
        # unknown or malformed job 404s: silently serving live data under a
        # preview URL is the exact failure this design exists to prevent.
        job_id = request.query_params.get("preview")
        if job_id is not None:
            label = _preview_label(job_id)
            if label is None:
                raise HTTPException(status_code=404, detail="No such preview.")
            # One targeted attribute insertion on the existing <body> tag; the
            # inline hydration script -- and its CSP hash -- stay untouched.
            html = html.replace(
                "<body ",
                f'<body data-aatf-data-base="/preview/{job_id}" '
                f'data-aatf-preview-label="{label}" ',
                1,
            )
        return HTMLResponse(html)

    return app
