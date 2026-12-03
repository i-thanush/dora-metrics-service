"""HTTP layer: routing, auth, validation and error mapping."""

from __future__ import annotations

import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from . import __version__
from .config import Settings
from .db import open_database
from .dora import compute_dora
from .models import NAME_PATTERN, DeploymentIn, IncidentIn, IncidentResolve
from .observability import Metrics, RequestContextMiddleware, configure_logging
from .repository import ConflictError, InvalidReferenceError, NotFoundError, Repository
from .summarizer import ClaudeSummarizer, SummaryError

MAX_BODY_BYTES = 64 * 1024


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None) -> None:
        self.status, self.code, self.message, self.details = status, code, message, details


def _error(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(body, status_code=status)


def create_app(settings: Settings | None = None, summarizer: ClaudeSummarizer | None = None) -> Starlette:
    settings = settings or Settings.from_env()
    logger = configure_logging(settings.log_level)
    db = open_database(settings.database)
    db.migrate()
    if summarizer is None and settings.anthropic_api_key:
        summarizer = ClaudeSummarizer(settings.anthropic_api_key, settings.summary_model)
    repo = Repository(db)
    metrics = Metrics()

    logger.info(
        "starting",
        extra={"fields": {"database": db.dialect, "summaries": summarizer is not None}},
    )
    if not settings.auth_enabled:
        logger.warning("auth disabled: set DORA_API_KEYS to require an API key on /v1 routes")

    # ---- helpers -----------------------------------------------------
    def authorize(request: Request) -> None:
        if not settings.auth_enabled:
            return
        supplied = request.headers.get("x-api-key", "")
        if not any(hmac.compare_digest(supplied, key) for key in settings.api_keys):
            raise ApiError(401, "unauthorized", "missing or invalid X-API-Key header")

    async def parse_body(request: Request, model: type[BaseModel]) -> Any:
        if "application/json" not in request.headers.get("content-type", ""):
            raise ApiError(415, "unsupported_media_type", "Content-Type must be application/json")
        too_large = ApiError(413, "payload_too_large", "request body exceeds 64 KiB")
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            raise too_large
        # Read in chunks and stop early, so a huge body is never held in memory.
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                raise too_large
            chunks.append(chunk)
        raw = b"".join(chunks)
        try:
            data = json.loads(raw or b"null")
        except json.JSONDecodeError as exc:
            raise ApiError(400, "invalid_json", f"body is not valid JSON: {exc.msg}") from exc
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            details = [
                {"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
                for e in exc.errors(include_url=False)
            ]
            raise ApiError(422, "validation_error", "request body is invalid", details) from exc

    def int_param(request: Request, name: str, default: int, lo: int, hi: int) -> int:
        raw = request.query_params.get(name)
        if raw is None:
            return default
        try:
            value = int(raw)
        except ValueError as exc:
            raise ApiError(400, "invalid_query", f"{name} must be an integer") from exc
        if not lo <= value <= hi:
            raise ApiError(400, "invalid_query", f"{name} must be between {lo} and {hi}")
        return value

    def name_param(request: Request, name: str) -> str | None:
        value = request.query_params.get(name)
        if value is not None and not re.fullmatch(NAME_PATTERN, value):
            raise ApiError(400, "invalid_query", f"{name} has an invalid format")
        return value

    def list_filters(request: Request) -> dict[str, Any]:
        return {
            "service": name_param(request, "service"),
            "environment": name_param(request, "environment"),
            "limit": int_param(request, "limit", 50, 1, settings.max_page_size),
            "offset": int_param(request, "offset", 0, 0, 1_000_000),
        }

    def path_int(request: Request, name: str) -> int:
        value: int = request.path_params[name]
        if value < 1:
            raise ApiError(404, "not_found", f"{name} not found")
        return value

    def load_window(
        service: str, environment: str, days: int
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        # Pull the whole window (not one page) so metrics are exact.
        since = datetime.now(UTC) - timedelta(days=days)
        deps = repo.list_deployments(service=service, environment=environment, since=since, limit=1_000_000)
        incs = repo.list_incidents(service=service, environment=environment, since=since, limit=1_000_000)
        return compute_dora(deps, incs, days), deps, incs

    # ---- handlers ----------------------------------------------------
    async def healthz(request: Request) -> Response:
        return JSONResponse({"status": "ok", "version": __version__})

    async def readyz(request: Request) -> Response:
        ok = await run_in_threadpool(db.ping)
        return JSONResponse(
            {"status": "ready" if ok else "unavailable"}, status_code=200 if ok else 503
        )

    async def prometheus(request: Request) -> Response:
        return PlainTextResponse(metrics.render(), media_type="text/plain; version=0.0.4")

    async def create_deployment(request: Request) -> Response:
        authorize(request)
        payload: DeploymentIn = await parse_body(request, DeploymentIn)
        try:
            row = await run_in_threadpool(repo.add_deployment, payload)
        except ConflictError as exc:
            raise ApiError(409, "conflict", str(exc)) from exc
        metrics.record_deployment(row["status"])
        return JSONResponse(row, status_code=201, headers={"Location": f"/v1/deployments/{row['id']}"})

    async def list_deployments(request: Request) -> Response:
        authorize(request)
        filters = list_filters(request)
        rows = await run_in_threadpool(lambda: repo.list_deployments(**filters))
        return JSONResponse({"items": rows, "count": len(rows)})

    async def get_deployment(request: Request) -> Response:
        authorize(request)
        try:
            row = await run_in_threadpool(repo.get_deployment, path_int(request, "deployment_id"))
        except NotFoundError as exc:
            raise ApiError(404, "not_found", str(exc)) from exc
        return JSONResponse(row)

    async def create_incident(request: Request) -> Response:
        authorize(request)
        payload: IncidentIn = await parse_body(request, IncidentIn)
        try:
            row = await run_in_threadpool(repo.add_incident, payload)
        except NotFoundError as exc:
            raise ApiError(422, "invalid_reference", str(exc)) from exc
        except InvalidReferenceError as exc:
            raise ApiError(422, "invalid_reference", str(exc)) from exc
        return JSONResponse(row, status_code=201, headers={"Location": f"/v1/incidents/{row['id']}"})

    async def list_incidents(request: Request) -> Response:
        authorize(request)
        filters = list_filters(request)
        rows = await run_in_threadpool(lambda: repo.list_incidents(**filters))
        return JSONResponse({"items": rows, "count": len(rows)})

    async def resolve_incident(request: Request) -> Response:
        authorize(request)
        payload: IncidentResolve = await parse_body(request, IncidentResolve)
        try:
            row = await run_in_threadpool(
                repo.resolve_incident, path_int(request, "incident_id"), payload.resolved_at
            )
        except NotFoundError as exc:
            raise ApiError(404, "not_found", str(exc)) from exc
        except ConflictError as exc:
            raise ApiError(409, "conflict", str(exc)) from exc
        except InvalidReferenceError as exc:
            raise ApiError(422, "validation_error", str(exc)) from exc
        return JSONResponse(row)

    async def service_dora(request: Request) -> Response:
        authorize(request)
        service = request.path_params["service"]
        if not re.fullmatch(NAME_PATTERN, service):
            raise ApiError(400, "invalid_path", "service has an invalid format")
        environment = name_param(request, "environment") or "production"
        days = int_param(request, "days", 30, 1, 365)

        result = await run_in_threadpool(lambda: load_window(service, environment, days)[0])
        return JSONResponse({"service": service, "environment": environment, **result})

    async def service_summary(request: Request) -> Response:
        authorize(request)
        if summarizer is None:
            raise ApiError(
                503, "feature_disabled", "set DORA_ANTHROPIC_API_KEY to enable Claude summaries"
            )
        service = request.path_params["service"]
        if not re.fullmatch(NAME_PATTERN, service):
            raise ApiError(400, "invalid_path", "service has an invalid format")
        environment = name_param(request, "environment") or "production"
        days = int_param(request, "days", 30, 1, 365)
        dora, deps, incs = await run_in_threadpool(load_window, service, environment, days)
        payload = {
            "service": service,
            "environment": environment,
            "dora": dora,
            "recent_deployments": [
                {k: d[k] for k in ("id", "version", "status", "committed_at", "deployed_at")}
                for d in deps[:25]
            ],
            "recent_incidents": [
                {k: i[k] for k in ("id", "deployment_id", "started_at", "resolved_at", "summary")}
                for i in incs[:25]
            ],
        }
        try:
            result = await run_in_threadpool(summarizer.summarize, payload)
        except SummaryError as exc:
            logger.warning("summary failed", extra={"fields": {"code": exc.code}})
            raise ApiError(exc.status, exc.code, exc.message) from exc
        return JSONResponse(
            {
                "service": service,
                "environment": environment,
                "window_days": days,
                "summary": result.text,
                "model": result.model,
                "cached": result.cached,
                "usage": {"input_tokens": result.input_tokens, "output_tokens": result.output_tokens},
                "dora": dora,
            }
        )

    # ---- error mapping -----------------------------------------------
    async def on_api_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, ApiError)
        return _error(exc.status, exc.code, exc.message, exc.details)

    async def on_http_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, HTTPException)
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _error(exc.status_code, code, str(exc.detail))

    async def on_unhandled(request: Request, exc: Exception) -> Response:
        logger.exception("unhandled error")
        return _error(500, "internal_error", "an unexpected error occurred")

    routes = [
        Route("/healthz", healthz, methods=["GET"]),
        Route("/readyz", readyz, methods=["GET"]),
        Route("/metrics", prometheus, methods=["GET"]),
        Route("/v1/deployments", create_deployment, methods=["POST"]),
        Route("/v1/deployments", list_deployments, methods=["GET"]),
        Route("/v1/deployments/{deployment_id:int}", get_deployment, methods=["GET"]),
        Route("/v1/incidents", create_incident, methods=["POST"]),
        Route("/v1/incidents", list_incidents, methods=["GET"]),
        Route("/v1/incidents/{incident_id:int}/resolve", resolve_incident, methods=["POST"]),
        Route("/v1/services/{service}/dora", service_dora, methods=["GET"]),
        Route("/v1/services/{service}/summary", service_summary, methods=["GET"]),
    ]

    app = Starlette(
        routes=routes,
        middleware=[Middleware(RequestContextMiddleware, metrics=metrics, logger=logger)],
        exception_handlers={
            ApiError: on_api_error,
            HTTPException: on_http_error,
            Exception: on_unhandled,
        },
    )
    app.state.db = db
    app.state.metrics = metrics
    return app
