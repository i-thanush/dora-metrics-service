"""Structured JSON logging, request IDs and a small Prometheus exposition.

Metrics are labelled by route *template* (e.g. /v1/incidents/{incident_id}),
never by raw path, so label cardinality stays bounded.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import defaultdict
from typing import Any

from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def configure_logging(level: str) -> logging.Logger:
    logger = logging.getLogger("dora")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests: dict[tuple[str, str, int], int] = defaultdict(int)
        self.latency_buckets: dict[tuple[str, str], list[int]] = defaultdict(
            lambda: [0] * len(BUCKETS)
        )
        self.latency_sum: dict[tuple[str, str], float] = defaultdict(float)
        self.latency_count: dict[tuple[str, str], int] = defaultdict(int)
        self.deployments: dict[str, int] = defaultdict(int)

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        key = (method, route)
        with self._lock:
            self.requests[(method, route, status)] += 1
            self.latency_sum[key] += seconds
            self.latency_count[key] += 1
            buckets = self.latency_buckets[key]
            for idx, bound in enumerate(BUCKETS):
                if seconds <= bound:
                    buckets[idx] += 1

    def record_deployment(self, status: str) -> None:
        with self._lock:
            self.deployments[status] += 1

    def render(self) -> str:
        lines = [
            "# HELP http_requests_total HTTP requests by method, route and status.",
            "# TYPE http_requests_total counter",
        ]
        with self._lock:
            for (method, route, status), count in sorted(self.requests.items()):
                lines.append(
                    f'http_requests_total{{method="{method}",route="{route}",status="{status}"}} {count}'
                )
            lines += [
                "# HELP http_request_duration_seconds Request latency.",
                "# TYPE http_request_duration_seconds histogram",
            ]
            for (method, route), buckets in sorted(self.latency_buckets.items()):
                labels = f'method="{method}",route="{route}"'
                for bound, count in zip(BUCKETS, buckets, strict=True):
                    lines.append(
                        f'http_request_duration_seconds_bucket{{{labels},le="{bound}"}} {count}'
                    )
                total = self.latency_count[(method, route)]
                lines.append(f'http_request_duration_seconds_bucket{{{labels},le="+Inf"}} {total}')
                lines.append(
                    f"http_request_duration_seconds_sum{{{labels}}} {self.latency_sum[(method, route)]:.6f}"
                )
                lines.append(f"http_request_duration_seconds_count{{{labels}}} {total}")
            lines += [
                "# HELP dora_deployments_recorded_total Deployments recorded by status.",
                "# TYPE dora_deployments_recorded_total counter",
            ]
            for dep_status, count in sorted(self.deployments.items()):
                lines.append(f'dora_deployments_recorded_total{{status="{dep_status}"}} {count}')
        return "\n".join(lines) + "\n"


class RequestContextMiddleware:
    """Adds X-Request-ID, logs one JSON line per request and records metrics."""

    def __init__(self, app: ASGIApp, metrics: Metrics, logger: logging.Logger) -> None:
        self.app = app
        self.metrics = metrics
        self.logger = logger

    def _route_template(self, scope: Scope) -> str:
        router = getattr(scope.get("app"), "router", None)
        partial = "unmatched"
        for route in getattr(router, "routes", []):
            match, _ = route.matches(scope)
            if match == Match.FULL:
                return str(getattr(route, "path", "unmatched"))
            if match == Match.PARTIAL and partial == "unmatched":
                partial = str(getattr(route, "path", "unmatched"))  # path matched, method did not
        return partial

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = dict(scope.get("headers") or []).get(b"x-request-id", b"").decode()
        request_id = incoming if 0 < len(incoming) <= 128 else uuid.uuid4().hex
        start = time.perf_counter()
        status_holder = {"status": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - start
            route = self._route_template(scope)
            status = status_holder["status"]
            self.metrics.observe(scope["method"], route, status, elapsed)
            self.logger.info(
                "request",
                extra={
                    "fields": {
                        "request_id": request_id,
                        "method": scope["method"],
                        "route": route,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    }
                },
            )
