from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from dora_service.app import create_app
from dora_service.config import Settings
from dora_service.db import open_database
from dora_service.summarizer import DEFAULT_MODEL, LLMSummarizer

from .asgi_client import AsgiClient

API_KEY = "test-key-123"


POSTGRES_URL = os.getenv("DORA_TEST_DATABASE_URL", "")
BACKENDS = ["sqlite"] + (["postgres"] if POSTGRES_URL else [])


def _memory_db() -> str:
    return f"file:dora-{uuid.uuid4().hex}?mode=memory&cache=shared"


@pytest.fixture(params=BACKENDS)
def database(request: pytest.FixtureRequest) -> str:
    """Every API test runs on SQLite, and also on PostgreSQL when DORA_TEST_DATABASE_URL is set."""
    if request.param == "sqlite":
        return _memory_db()
    db = open_database(POSTGRES_URL)
    db.migrate()
    with db.connect() as conn:
        conn.execute("TRUNCATE incidents, deployments RESTART IDENTITY")
    db.close()
    return POSTGRES_URL


@pytest.fixture
def client(database: str) -> Iterator[AsgiClient]:
    app = create_app(Settings(database=database, api_keys=frozenset({API_KEY})))
    yield AsgiClient(app)
    app.state.db.close()


def _fake_transport(calls: list[Any], status: int = 200) -> Any:
    def transport(url: str, body: bytes, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        calls.append(json.loads(body))
        if status != 200:
            return status, b'{"type":"error","error":{"type":"rate_limit_error","message":"slow down"}}'
        reply = {
            "model": DEFAULT_MODEL,
            "content": [{"type": "text", "text": "- One failed release caused an incident."}],
            "usage": {"input_tokens": 100, "output_tokens": 20},
        }
        return 200, json.dumps(reply).encode()

    return transport


@pytest.fixture
def summary_client(database: str) -> Iterator[tuple[AsgiClient, list[Any]]]:
    calls: list[Any] = []
    summarizer = LLMSummarizer("sk-test", transport=_fake_transport(calls), sleep=lambda _s: None)
    app = create_app(Settings(database=database, api_keys=frozenset({API_KEY})), summarizer=summarizer)
    yield AsgiClient(app), calls
    app.state.db.close()


@pytest.fixture
def failing_summary_client() -> Iterator[AsgiClient]:
    summarizer = LLMSummarizer(
        "sk-test", transport=_fake_transport([], status=429), sleep=lambda _s: None, max_retries=0
    )
    app = create_app(Settings(database=_memory_db(), api_keys=frozenset({API_KEY})), summarizer=summarizer)
    yield AsgiClient(app)
    app.state.db.close()


@pytest.fixture
def open_client() -> Iterator[AsgiClient]:
    """Client for an app with auth disabled (local development mode)."""
    app = create_app(Settings(database=_memory_db()))
    yield AsgiClient(app)
    app.state.db.close()


@pytest.fixture
def auth() -> dict[str, str]:
    return {"X-API-Key": API_KEY}
