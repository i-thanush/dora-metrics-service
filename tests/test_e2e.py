"""End-to-end: run the real server as a subprocess and drive it over HTTP."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

API_KEY = "e2e-key"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    port = _free_port()
    db = tmp_path_factory.mktemp("e2e") / "dora.db"
    env = {
        **os.environ,
        "DORA_PORT": str(port),
        "DORA_HOST": "127.0.0.1",
        "DORA_DATABASE_PATH": str(db),
        "DORA_API_KEYS": f"{API_KEY},rotated-key",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "dora_service"],
        env=env,
        cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"{base}/healthz", timeout=1)
            break
        except OSError:
            if proc.poll() is not None:
                out = proc.stdout.read().decode() if proc.stdout else ""
                pytest.fail(f"server exited early:\n{out}")
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("server did not start in time")
    yield base
    proc.terminate()
    proc.wait(timeout=10)
    assert db.exists(), "database file should be created on disk"


def call(base: str, method: str, path: str, body: Any = None, key: str | None = API_KEY) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{base}{path}", data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("X-API-Key", key)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, json.loads(raw) if "json" in ctype else raw.decode()
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def test_full_release_flow(server: str) -> None:
    now = datetime.now(UTC).replace(microsecond=0)

    assert call(server, "GET", "/readyz")[0] == 200
    assert call(server, "GET", "/v1/deployments", key=None)[0] == 401
    assert call(server, "GET", "/v1/deployments", key="rotated-key")[0] == 200

    # A team ships three releases; one fails and one causes an incident.
    dep_ids = []
    for i, status in enumerate(["success", "success", "failed"]):
        deployed = now - timedelta(days=i + 1)
        code, body = call(
            server,
            "POST",
            "/v1/deployments",
            {
                "service": "payments-api",
                "environment": "production",
                "version": f"2.{i}.0",
                "commit_sha": f"c0ffee{i}",
                "committed_at": iso(deployed - timedelta(hours=3)),
                "deployed_at": iso(deployed),
                "status": status,
            },
        )
        assert code == 201, body
        dep_ids.append(body["id"])

    code, incident = call(
        server,
        "POST",
        "/v1/incidents",
        {
            "service": "payments-api",
            "environment": "production",
            "started_at": iso(now - timedelta(hours=20)),
            "deployment_id": dep_ids[0],
            "summary": "latency spike",
        },
    )
    assert code == 201, incident
    code, resolved = call(
        server,
        "POST",
        f"/v1/incidents/{incident['id']}/resolve",
        {"resolved_at": iso(now - timedelta(hours=19, minutes=30))},
    )
    assert code == 200 and resolved["resolved_at"]

    code, report = call(server, "GET", "/v1/services/payments-api/dora?days=30")
    assert code == 200, report
    assert report["deployments_total"] == 3
    assert report["lead_time_hours_median"] == 3.0
    assert report["change_failure_rate"] == round(2 / 3, 3)
    assert report["time_to_restore_hours_median"] == 0.5

    code, metrics = call(server, "GET", "/metrics", key=None)
    assert code == 200
    assert 'dora_deployments_recorded_total{status="failed"} 1' in metrics
    assert 'dora_deployments_recorded_total{status="success"} 2' in metrics
