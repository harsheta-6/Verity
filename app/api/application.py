import asyncio
import base64
import json
import logging
import secrets
from contextlib import asynccontextmanager
from importlib.resources import files
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from app.actions.models import ActionRequest
from app.actions.store import ActionConflict, ActionError, ActionStore
from app.api.jobs import CapacityError, JobManager
from app.api.models import ActionDecision, StartRun
from app.api.store import DEMO_SEED_VERSION, SERVER_LOCK, TERMINAL, JobStore
from app.api.workflow import draft_action
from app.cache import secret_scope
from app.datasets import DATASETS
from app.ledger import Ledger, LedgerError
from app.reports.models import ReportSnapshot
from app.reports.renderer import CSP as REPORT_CSP
from app.reports.renderer import render_evidence, render_report
from app.reports.store import ReportStore
from app.retry.ledger import RetryLedger

logger = logging.getLogger(__name__)
APP_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _basic_credentials(header: str) -> tuple[str, str]:
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() == "basic" and len(encoded) <= 2048:
        try:
            username, separator, password = (
                base64.b64decode(encoded, validate=True).decode("utf-8").partition(":")
            )
            if separator:
                return username, password
        except ValueError:
            pass
    return "", ""


def create_app(settings, *, runner=None):
    if settings.database_url is None or settings.analytics_database_url is None:
        raise ValueError("The local app requires state and analytics database configuration")
    ledger = Ledger(settings.database_url)
    store = JobStore(ledger)
    manager = JobManager(settings, store, **({"runner": runner} if runner else {}))
    actions, reports, history = ActionStore(ledger), ReportStore(ledger), RetryLedger(ledger)
    token = secrets.token_urlsafe(32)
    origin = str(settings.public_origin).rstrip("/") if settings.public_origin else None
    authority = urlsplit(origin).netloc if origin else None
    password_required = settings.access_mode == "password"
    expected_user = secret_scope(settings.operator_username)
    expected_password = (
        secret_scope(settings.operator_password.get_secret_value()) if password_required else ""
    )

    @asynccontextmanager
    async def lifespan(app):
        await asyncio.to_thread(ledger.initialize)
        owner = await asyncio.to_thread(ledger._connect)
        try:
            owner.commit()
            owner.autocommit = True
            if not owner.execute("SELECT pg_try_advisory_lock(%s)", (SERVER_LOCK,)).fetchone()[0]:
                raise RuntimeError("Another Verity API worker already owns this state database")
            await asyncio.to_thread(manager.recover)
            app.state.demo_job_id = await asyncio.to_thread(store.seed_job_id, DEMO_SEED_VERSION)
            yield
        finally:
            await manager.close()
            owner.close()

    app = FastAPI(
        title="Verity local API",
        lifespan=lifespan,
        max_body_size=16_384,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.manager, app.state.store = manager, store
    app.state.demo_job_id = None

    @app.middleware("http")
    async def access_boundary(request, call_next):
        if request.method == "GET" and request.scope["path"] == "/healthz":
            return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})
        host = request.headers.get("host", "").lower()
        if authority:
            trusted_host = host == authority
        else:
            hostname, separator, port = host.partition(":")
            trusted_host = hostname in ("127.0.0.1", "localhost", "testserver") and (
                not separator or (port.isascii() and port.isdecimal() and len(port) <= 5)
            )
        if not trusted_host:
            return JSONResponse({"error": "invalid_host"}, status_code=400)
        if password_required:
            username, password = _basic_credentials(request.headers.get("authorization", ""))
            user_matches = secrets.compare_digest(secret_scope(username), expected_user)
            password_matches = secrets.compare_digest(secret_scope(password), expected_password)
            if not (user_matches and password_matches):
                return JSONResponse(
                    {"error": "authentication_required", "message": "Sign in as a Verity operator"},
                    status_code=401,
                    headers={
                        "WWW-Authenticate": 'Basic realm="Verity", charset="UTF-8"',
                        "Cache-Control": "no-store",
                    },
                )
        if request.method not in ("GET", "HEAD"):
            supplied_origin = request.headers.get("origin")
            expected = origin or f"{request.scope['scheme']}://{host}"
            supplied = request.headers.get("x-verity-token", "")
            if (
                supplied_origin is not None and supplied_origin != expected
            ) or not secrets.compare_digest(supplied.encode(), token.encode()):
                return JSONResponse(
                    {
                        "error": "forbidden",
                        "message": "Refresh the workspace to renew its request token",
                    },
                    status_code=403,
                )
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse({"error": "json_required"}, status_code=415)
        response = await call_next(request)
        response.headers.update(
            {
                "Content-Security-Policy": REPORT_CSP
                if request.url.path.startswith("/reports/")
                else APP_CSP,
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            }
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse(
            {"error": "invalid_request", "message": "Invalid request fields"}, status_code=422
        )

    @app.exception_handler(LedgerError)
    async def storage_error(request, exc):
        if isinstance(exc, CapacityError):
            return JSONResponse({"error": "busy", "message": str(exc)}, status_code=429)
        if isinstance(exc, ActionConflict):
            return JSONResponse({"error": "conflict", "message": str(exc)}, status_code=409)
        if isinstance(exc, ActionError):
            return JSONResponse({"error": "action_invalid", "message": str(exc)}, status_code=422)
        logger.error("api.storage_failed")
        return JSONResponse(
            {"error": "storage_unavailable", "message": "Saved state is unavailable"},
            status_code=503,
        )

    @app.exception_handler(ValueError)
    async def invalid_operation(request, exc):
        return JSONResponse(
            {"error": "invalid_operation", "message": "Invalid operation or saved evidence"},
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        logger.error("api.operation_failed")
        return JSONResponse(
            {"error": "operation_failed", "message": "Operation failed; try again"}, status_code=500
        )

    @app.get("/api/config")
    def config():
        from bench.retry_cases import RetryFixtures

        return {
            "csrf_token": token,
            "local_only": settings.access_mode == "local",
            "simulation_only": True,
            "live_available": settings.live_model_available,
            "demo_job_id": app.state.demo_job_id,
            "demo_seed_version": DEMO_SEED_VERSION if app.state.demo_job_id else None,
            "fixture_question": RetryFixtures(settings, "retry_browser_demo").case.question,
            "datasets": [
                {"id": item.id, "description": item.description} for item in DATASETS.values()
            ],
        }

    @app.get("/api/runs")
    def list_runs():
        return store.list()

    @app.post("/api/runs", status_code=202)
    async def start_run(body: StartRun):
        if body.mode == "live" and not settings.live_model_available:
            if password_required:
                raise HTTPException(503, "This workspace runs scripted analyses only")
            raise HTTPException(503, "Configure a model API key and a distinct judge model locally")
        return await manager.start(body)

    @app.get("/api/runs/{job_id}")
    def get_run(job_id: UUID):
        job = store.get(job_id)
        if job is None:
            raise HTTPException(404, "Run not found")
        saved = history.get(job_id)
        proposed, report_paths = [], {}
        if saved:
            for attempt in saved.attempts:
                run_id = attempt.analysis.run.id
                proposed.extend(actions.list(run_id=run_id))
                with ledger._connect() as connection:
                    row = connection.execute(
                        "SELECT id FROM verity.reports WHERE run_id=%s", (run_id,)
                    ).fetchone()
                if row:
                    report_paths[str(run_id)] = {"id": str(row[0]), "path": f"/reports/{row[0]}"}
        return {"job": job, "history": saved, "actions": proposed, "reports": report_paths}

    @app.get("/api/runs/{job_id}/events")
    async def events(
        job_id: UUID,
        request: Request,
        after: Annotated[int, Query(ge=0)] = 0,
        last_event_id: Annotated[str | None, Header()] = None,
    ):
        if await asyncio.to_thread(store.get, job_id) is None:
            raise HTTPException(404, "Run not found")
        if last_event_id is not None:
            try:
                after = max(after, int(last_event_id))
                if after < 0 or int(last_event_id) < 0:
                    raise ValueError()
            except ValueError:
                raise HTTPException(422, "Invalid event position") from None

        async def stream():
            cursor, ticks = after, 0
            while not await request.is_disconnected():
                batch = await asyncio.to_thread(store.events, job_id, cursor)
                for event in batch:
                    cursor = event.sequence
                    yield f"id: {cursor}\nevent: progress\ndata: {event.model_dump_json()}\n\n"
                job = await asyncio.to_thread(store.get, job_id)
                if job.status in TERMINAL:
                    # Drain an event committed between the last read and the terminal status.
                    tail = await asyncio.to_thread(store.events, job_id, cursor)
                    for event in tail:
                        yield (
                            f"id: {event.sequence}\nevent: progress\n"
                            f"data: {event.model_dump_json()}\n\n"
                        )
                    yield "event: end\ndata: " + json.dumps({"status": job.status}) + "\n\n"
                    return
                ticks += 1
                if ticks % 40 == 0:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(0.25)

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.get("/api/analyses/{run_id}")
    def analysis(run_id: UUID):
        saved = ledger.get(run_id)
        if saved is None:
            raise HTTPException(404, "Analysis not found")
        return saved

    @app.get("/api/analyses/{run_id}/claims/{claim_id}")
    def evidence(run_id: UUID, claim_id: UUID):
        saved, review = ledger.get(run_id), ledger.get_review(run_id)
        if saved is None or review is None:
            raise HTTPException(404, "Reviewed analysis not found")
        snapshot = ReportSnapshot(analysis=saved, review=review)
        pair = next(
            (
                (c, v)
                for c, v in zip(review.claims, review.verdicts, strict=True)
                if c.id == claim_id
            ),
            None,
        )
        if pair is None:
            raise HTTPException(404, "Claim not found")
        return {
            "claim": pair[0],
            "verdict": pair[1],
            "review": snapshot.review,
            "queries": snapshot.analysis.queries,
        }

    @app.post("/api/analyses/{run_id}/actions", status_code=201)
    async def create_action(run_id: UUID, body: ActionRequest):
        source = await asyncio.to_thread(ledger.get, run_id)
        if source is None:
            raise HTTPException(404, "Analysis not found")
        if password_required and source.provider_mode == "live":
            raise HTTPException(503, "This workspace drafts actions from scripted analyses only")
        return await draft_action(settings, ledger, run_id, body, source.provider_mode)

    @app.get("/api/actions/{action_id}")
    def action(action_id: UUID):
        record = actions.get(action_id)
        if record is None:
            raise HTTPException(404, "Action not found")
        return record

    @app.post("/api/actions/{action_id}/{operation}")
    def decide_action(
        action_id: UUID, operation: Literal["approve", "reject", "simulate"], body: ActionDecision
    ):
        if actions.get(action_id) is None:
            raise HTTPException(404, "Action not found")
        return actions.transition(action_id, operation, **body.model_dump())

    @app.post("/api/analyses/{run_id}/reports", status_code=201)
    def create_report(run_id: UUID):
        return reports.create(run_id)

    @app.get("/api/reports/{report_id}")
    def get_report(report_id: UUID):
        report = reports.get(report_id)
        if report is None:
            raise HTTPException(404, "Report not found")
        return report

    @app.get("/reports/{report_id}", response_class=HTMLResponse)
    def report_page(report_id: UUID):
        return render_report(get_report(report_id))

    @app.get("/reports/{report_id}/claims/{claim_id}", response_class=HTMLResponse)
    def claim_page(report_id: UUID, claim_id: UUID):
        try:
            return render_evidence(get_report(report_id), claim_id)
        except KeyError:
            raise HTTPException(404, "Claim not found") from None

    @app.get("/api/benchmarks")
    def benchmarks():
        return json.loads(files("bench").joinpath("benchmark-summary.json").read_text("utf-8"))

    @app.get("/", response_class=HTMLResponse)
    def index():
        return files("app").joinpath("web/index.html").read_text("utf-8")

    @app.get("/assets/{name}")
    def asset(name: Literal["app.js", "app.css"]):
        return Response(
            files("app").joinpath(f"web/{name}").read_text("utf-8"),
            media_type="text/javascript" if name.endswith(".js") else "text/css",
        )

    return app
