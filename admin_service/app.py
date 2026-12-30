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
from .auth import CF_JWT_HEADER, AccessVerifier, AuthError, NotAuthorized, Principal
from .balances import Balances
from .config import AdminSettings
from .dashboard import cost_series, latest_report
from .github import GitHubClient, GitHubError
from .heroes import HeroDrafts, HeroError
from .preview import PreviewError, PreviewManager
from .reports import EASTERN, SOURCES, Reports
from .store import AdminStore
from .today import attention, did_real_work, run_seconds, run_state, unchecked

logger = logging.getLogger("admin_service")


class DraftRequest(BaseModel):
    mode: str = "edit"  # "edit" the starting image, or make a "new" one
    instructions: str = ""
    start_from: str = "live"  # "live", "draft:<number>" or "version:<commit>"


class KeepRequest(BaseModel):
    live_sha256: str


class PublishRequest(BaseModel):
    """What was on the screen when Publish was pressed."""

    draft_sha256: str
    live_sha256: str | None = None  # null when the date had no hero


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
) -> FastAPI:
    settings = settings or AdminSettings.from_env()
    verifier = verifier or AccessVerifier(settings)
    store = store or AdminStore(settings.state_db)

    runner = ActionRunner(store)
    previews = PreviewManager(settings, store)
    heroes = HeroDrafts(settings, store, runner)
    github = GitHubClient(settings.github_repo, settings.github_token)
    reports = Reports(settings.repo_dir, settings.public_site_url)
    balances = Balances(store, settings.repo_dir)

    def _reap_previews() -> None:
        # The previous admin service left 2.4 GB of orphaned worktrees behind;
        # retention is load-bearing, not tidiness. Never let it hurt the app.
        try:
            removed = previews.reap() + heroes.reap()
            if removed:
                logger.info("reaped %d expired preview(s) and draft(s)", removed)
        except Exception:  # noqa: BLE001 - retention must never take the panel down
            logger.exception("preview reaping failed")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        _log_to_journal()
        _reap_previews()

        async def daily() -> None:
            while True:
                await asyncio.sleep(24 * 3600)
                _reap_previews()

        async def hourly() -> None:
            while True:
                try:
                    await asyncio.to_thread(balances.sample)
                except Exception:  # noqa: BLE001 - nor must a balance
                    logger.exception("the balances could not be sampled")
                await asyncio.sleep(3600)

        tasks = [asyncio.create_task(daily()), asyncio.create_task(hourly())]
        try:
            yield
        finally:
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
    app.state.previews = previews
    app.state.heroes = heroes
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
            runs = github.list_runs(limit=max(1, min(limit, 100)))
        except GitHubError as exc:
            # A GitHub outage or missing token must degrade this panel, not the page.
            return {"runs": [], "error": str(exc)}

        # Join each run to what it published. The nominal run fires at 3 AM ET
        # and produces that ET day's report, so the run's ET calendar date IS
        # the report date (backfill dispatches with an explicit target_date are
        # the rare exception, and for those `published` simply reflects the
        # nominal date).
        web_dir = settings.repo_dir / "web"
        costs = {row["date"]: row["cost_usd"] for row in cost_series(web_dir, days=120)}

        for run in runs:
            report_date = None
            if run.get("created_at"):
                try:
                    started = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
                    report_date = started.astimezone(EASTERN).strftime("%Y-%m-%d")
                except ValueError:
                    pass
            run["duration_seconds"] = run_seconds(run)
            run["report_date"] = report_date
            run["published"] = bool(
                report_date and (web_dir / "data" / report_date / "summary.json").is_file()
            )
            run["cost_usd"] = costs.get(report_date)
            # 13 of 50 "successful" runs are 15-second schedule-gate no-ops.
            # Counting them halves the apparent success rate and wrecks duration
            # averages, so mark them rather than filtering silently -- a hidden
            # filter is its own kind of distortion.
            run["did_real_work"] = did_real_work(run)

        return {"runs": runs}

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
            text = github.job_logs(run_id)
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        tail = text.splitlines()[-max(50, min(lines, 2000)):]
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

    @app.post("/api/pipeline/dispatch")
    def dispatch_pipeline(
        target_date: str | None = None,
        resume_from: str | None = None,
        commit_outputs: bool = False,
        principal: Principal = Depends(require_principal),
    ) -> dict:
        # Dispatching while a run is active CANCELS it: daily-pipeline.yml sets
        # cancel-in-progress for workflow_dispatch. Refuse rather than silently
        # killing a run that may be 30 minutes into an expensive pipeline.
        try:
            active = github.in_flight()
        except GitHubError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if active:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"A pipeline run is already {active['status']} "
                    f"({active['html_url']}). Dispatching now would cancel it."
                ),
            )

        inputs: dict[str, str] = {"commit_outputs": str(bool(commit_outputs)).lower()}
        if target_date:
            inputs["target_date"] = target_date
        if resume_from:
            inputs["resume_from"] = resume_from

        try:
            github.dispatch("daily-pipeline.yml", inputs)
        except GitHubError as exc:
            store.record_action(principal.email, "pipeline-dispatch", target_date,
                                "error", str(exc)[:500])
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        store.record_action(principal.email, "pipeline-dispatch", target_date,
                            "started", f"commit_outputs={commit_outputs}")
        return {"dispatched": True, "inputs": inputs}

    # --- heroes ---------------------------------------------------------------

    @app.exception_handler(HeroError)
    def hero_error(_: Request, exc: HeroError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.get("/api/heroes/{date}")
    def hero_page(date: str, principal: Principal = Depends(require_principal)) -> dict:
        return heroes.page(date)

    @app.post("/api/heroes/{date}/drafts")
    def make_hero_draft(
        date: str, body: DraftRequest, principal: Principal = Depends(require_person)
    ) -> dict:
        heroes.create(date, principal.email, body.mode, body.instructions, body.start_from)
        return heroes.page(date)

    @app.get("/api/heroes/{date}/drafts/{number}")
    def hero_draft(
        date: str, number: int, principal: Principal = Depends(require_principal)
    ) -> dict:
        return heroes.draft(date, number)

    @app.delete("/api/heroes/{date}/drafts/{number}")
    def discard_hero_draft(
        date: str, number: int, principal: Principal = Depends(require_person)
    ) -> dict:
        heroes.discard(date, number, principal.email)
        return heroes.page(date)

    @app.post("/api/heroes/{date}/drafts/{number}/keep")
    def keep_hero_draft(
        date: str, number: int, body: KeepRequest,
        principal: Principal = Depends(require_person),
    ) -> dict:
        heroes.keep(date, number, principal.email, body.live_sha256)
        return heroes.page(date)

    @app.post("/api/heroes/{date}/drafts/{number}/publish")
    def publish_hero_draft(
        date: str, number: int, body: PublishRequest,
        principal: Principal = Depends(require_person),
    ) -> dict:
        heroes.publish(date, number, principal.email, body.draft_sha256, body.live_sha256)
        return heroes.page(date)

    # --- jobs -----------------------------------------------------------------

    @app.get("/api/jobs")
    def list_jobs(
        running: bool = False, principal: Principal = Depends(require_principal)
    ) -> dict:
        """Recent jobs, or with ?running=1 what is queued or running now."""
        heroes.settle()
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
        job = store.job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="No such job.")
        output = heroes.output(job) if job["action"] in ACTIONS else []
        return {**job, "output": output}

    # --- previews -----------------------------------------------------------

    @app.get("/api/previews")
    def list_previews(principal: Principal = Depends(require_principal)) -> dict:
        return {"previews": [p.to_dict() for p in previews.list()]}

    @app.post("/api/previews")
    def create_preview(
        kind: str, date: str, principal: Principal = Depends(require_principal)
    ) -> dict:
        try:
            preview = previews.create(kind, date)
            previews.seed_from_live(preview.job_id, date)
        except PreviewError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.record_action(principal.email, "preview-create", preview.job_id, "success", kind)
        return preview.to_dict()

    @app.post("/api/previews/{job_id}/promote")
    def promote_preview(
        job_id: str, principal: Principal = Depends(require_principal)
    ) -> dict:
        """Start the publish unit for a preview.

        Publishing is asynchronous: this returns the systemd unit, the panel
        polls /api/actions/status/{unit}, and scripts/promote_preview.sh (as
        ubuntu) copies, signs, pushes, and deletes the preview on success.
        """
        try:
            files = previews.publishable_files(job_id)
        except PreviewError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if not files:
            store.record_action(
                principal.email, "preview-promote", job_id, "refused",
                "no publishable files",
            )
            raise HTTPException(
                status_code=400,
                detail=(
                    "This preview has no publishable files yet -- generation "
                    "may still be running, or it may have failed."
                ),
            )
        try:
            unit = runner.start("promote", principal.email, arg=job_id)
        except ActionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"started": True, "unit": unit, "files": files}

    @app.delete("/api/previews/{job_id}")
    def discard_preview(
        job_id: str, principal: Principal = Depends(require_principal)
    ) -> dict:
        try:
            previews.discard(job_id)
        except PreviewError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        store.record_action(principal.email, "preview-discard", job_id, "success", "")
        return {"discarded": True}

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
        """Serve a preview's data files, and route its page to the SPA.

        Only `data/...` is served from the preview tree. The page itself lives
        at `/?preview=<job>&date=<date>`: the SvelteKit router has no
        /preview/... route, so serving the bundle at this path would hydrate
        straight into the 404 page instead of the report. The redirect keeps
        old-style preview URLs working.
        """
        if job_id.startswith("hero-"):
            found = heroes.file(job_id.removeprefix("hero-"), path)
            if found is None:
                raise HTTPException(status_code=404, detail="Not in this draft.")
            if isinstance(found, bytes):
                return Response(found, media_type="application/json",
                                headers={"Cache-Control": "no-store"})
            return FileResponse(found, media_type=_MEDIA_TYPES.get(found.suffix), headers=_PRIVATE)

        preview = previews.get(job_id)
        if preview is None:
            raise HTTPException(status_code=404, detail="No such preview.")

        # Data requests resolve against the preview tree.
        if path.startswith("data/"):
            root = previews.web_dir(job_id).resolve()
            candidate = (root / path).resolve()
            if not candidate.is_relative_to(root):
                raise HTTPException(status_code=400, detail="Invalid path.")
            if candidate.is_file():
                return FileResponse(candidate)
            raise HTTPException(status_code=404, detail="Not in this preview.")

        if path in ("", "index.html"):
            return RedirectResponse(
                f"/?preview={preview.job_id}&date={preview.date}", status_code=307
            )
        raise HTTPException(status_code=404, detail="Previews serve only their data files.")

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
            if draft is None:
                return None
            day = datetime.strptime(draft["date"], "%Y-%m-%d")
            return f"Hero draft {draft['number']} for {day:%B} {day.day}, {day.year}"
        preview = previews.get(job_id) if _PREVIEW_ID.fullmatch(job_id) else None
        return preview and f"{preview.kind} preview for {preview.date}"

    _PREVIEW_ID = re.compile(r"report-\d{4}-\d{2}-\d{2}")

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
