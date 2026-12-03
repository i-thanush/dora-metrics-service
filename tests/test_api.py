from __future__ import annotations

from datetime import UTC, datetime, timedelta

from dora_service.summarizer import DEFAULT_MODEL

from .asgi_client import AsgiClient

NOW = datetime.now(UTC).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def deployment(**overrides: object) -> dict:
    body = {
        "service": "checkout-api",
        "environment": "production",
        "version": "1.4.2",
        "commit_sha": "a1b2c3d4e5f6",
        "committed_at": iso(NOW - timedelta(hours=5)),
        "deployed_at": iso(NOW - timedelta(hours=2)),
        "status": "success",
    }
    body.update(overrides)
    return body


# ---- health & ops ------------------------------------------------------
def test_health_ready_and_request_id(client: AsgiClient) -> None:
    r = client.get("/healthz")
    assert r.status == 200 and r.json()["status"] == "ok"
    assert len(r.headers["x-request-id"]) == 32
    assert client.get("/readyz").json() == {"status": "ready"}


def test_request_id_is_propagated(client: AsgiClient) -> None:
    r = client.get("/healthz", headers={"X-Request-ID": "trace-abc"})
    assert r.headers["x-request-id"] == "trace-abc"


def test_metrics_use_route_templates(client: AsgiClient, auth: dict) -> None:
    client.get("/v1/deployments/12345", headers=auth)
    text = client.get("/metrics").text
    assert 'route="/v1/deployments/{deployment_id:int}"' in text
    assert "/v1/deployments/12345" not in text
    assert "http_request_duration_seconds_bucket" in text


# ---- auth ----------------------------------------------------------------
def test_v1_requires_api_key(client: AsgiClient) -> None:
    r = client.get("/v1/deployments")
    assert r.status == 401 and r.json()["error"]["code"] == "unauthorized"
    assert client.get("/v1/deployments", headers={"X-API-Key": "wrong"}).status == 401


def test_auth_disabled_mode(open_client: AsgiClient) -> None:
    assert open_client.get("/v1/deployments").status == 200


# ---- deployments ---------------------------------------------------------
def test_create_get_and_list_deployment(client: AsgiClient, auth: dict) -> None:
    r = client.post("/v1/deployments", json_body=deployment(), headers=auth)
    assert r.status == 201, r.text
    created = r.json()
    assert r.headers["location"] == f"/v1/deployments/{created['id']}"
    assert created["deployed_at"].endswith("Z")

    assert client.get(f"/v1/deployments/{created['id']}", headers=auth).json() == created

    listed = client.get(
        "/v1/deployments", params={"service": "checkout-api"}, headers=auth
    ).json()
    assert listed["count"] == 1 and listed["items"][0]["id"] == created["id"]


def test_duplicate_deployment_conflicts(client: AsgiClient, auth: dict) -> None:
    assert client.post("/v1/deployments", json_body=deployment(), headers=auth).status == 201
    r = client.post("/v1/deployments", json_body=deployment(), headers=auth)
    assert r.status == 409 and r.json()["error"]["code"] == "conflict"


def test_timezones_are_normalised_to_utc(client: AsgiClient, auth: dict) -> None:
    body = deployment(committed_at="2026-01-01T10:00:00+05:30", deployed_at="2026-01-01T06:00:00Z")
    r = client.post("/v1/deployments", json_body=body, headers=auth)
    assert r.status == 201, r.text
    assert r.json()["committed_at"] == "2026-01-01T04:30:00Z"


def test_deployment_validation_errors(client: AsgiClient, auth: dict) -> None:
    cases = [
        deployment(service="Checkout API"),  # bad name
        deployment(commit_sha="xyz"),  # bad sha
        deployment(status="rolled_back"),  # bad enum
        deployment(deployed_at=iso(NOW - timedelta(hours=9))),  # before commit
        deployment(committed_at="2026-01-01T10:00:00"),  # naive timestamp
        {**deployment(), "unexpected": True},  # unknown field
    ]
    for body in cases:
        r = client.post("/v1/deployments", json_body=body, headers=auth)
        assert r.status == 422, (body, r.text)
        assert r.json()["error"]["details"]


def test_bad_requests(client: AsgiClient, auth: dict) -> None:
    r = client.post(
        "/v1/deployments", raw_body=b"{not json", headers={**auth, "Content-Type": "application/json"}
    )
    assert r.status == 400
    r = client.post("/v1/deployments", raw_body=b"{}", headers={**auth, "Content-Type": "text/plain"})
    assert r.status == 415
    big = b'{"x":"' + b"a" * 70_000 + b'"}'
    r = client.post("/v1/deployments", raw_body=big, headers={**auth, "Content-Type": "application/json"})
    assert r.status == 413
    assert client.get("/v1/deployments", params={"limit": 0}, headers=auth).status == 400
    assert client.get("/v1/deployments", params={"limit": "ten"}, headers=auth).status == 400
    assert client.get("/v1/deployments", params={"service": "Bad Name"}, headers=auth).status == 400
    assert client.get("/v1/deployments/999", headers=auth).status == 404
    assert client.get("/nope").json()["error"]["code"] == "not_found"


def test_pagination(client: AsgiClient, auth: dict) -> None:
    for i in range(5):
        body = deployment(commit_sha=f"abcdef{i}", deployed_at=iso(NOW - timedelta(minutes=i)))
        assert client.post("/v1/deployments", json_body=body, headers=auth).status == 201
    first = client.get("/v1/deployments", params={"limit": 2}, headers=auth).json()["items"]
    second = client.get("/v1/deployments", params={"limit": 2, "offset": 2}, headers=auth).json()["items"]
    assert len(first) == 2 and len(second) == 2
    assert first[0]["deployed_at"] >= first[1]["deployed_at"] >= second[0]["deployed_at"]
    assert {d["id"] for d in first}.isdisjoint({d["id"] for d in second})


# ---- incidents -----------------------------------------------------------
def test_incident_lifecycle(client: AsgiClient, auth: dict) -> None:
    dep_id = client.post("/v1/deployments", json_body=deployment(), headers=auth).json()["id"]
    started = NOW - timedelta(hours=1)
    r = client.post(
        "/v1/incidents",
        json_body={
            "service": "checkout-api",
            "environment": "production",
            "started_at": iso(started),
            "deployment_id": dep_id,
            "summary": "elevated 5xx after release",
        },
        headers=auth,
    )
    assert r.status == 201, r.text
    inc_id = r.json()["id"]

    resolved = iso(started + timedelta(minutes=45))
    r = client.post(f"/v1/incidents/{inc_id}/resolve", json_body={"resolved_at": resolved}, headers=auth)
    assert r.status == 200 and r.json()["resolved_at"] == resolved

    again = client.post(f"/v1/incidents/{inc_id}/resolve", json_body={"resolved_at": resolved}, headers=auth)
    assert again.status == 409
    missing = client.post("/v1/incidents/999/resolve", json_body={"resolved_at": resolved}, headers=auth)
    assert missing.status == 404


def test_incident_rejects_resolution_before_start(client: AsgiClient, auth: dict) -> None:
    inc = client.post(
        "/v1/incidents",
        json_body={"service": "checkout-api", "environment": "production", "started_at": iso(NOW)},
        headers=auth,
    ).json()
    r = client.post(
        f"/v1/incidents/{inc['id']}/resolve",
        json_body={"resolved_at": iso(NOW - timedelta(minutes=5))},
        headers=auth,
    )
    assert r.status == 422


def test_incident_reference_checks(client: AsgiClient, auth: dict) -> None:
    dep_id = client.post("/v1/deployments", json_body=deployment(), headers=auth).json()["id"]
    base = {"environment": "production", "started_at": iso(NOW)}
    missing_dep = {**base, "service": "checkout-api", "deployment_id": 999}
    r = client.post("/v1/incidents", json_body=missing_dep, headers=auth)
    assert r.status == 422
    wrong_svc = {**base, "service": "other-svc", "deployment_id": dep_id}
    r = client.post("/v1/incidents", json_body=wrong_svc, headers=auth)
    assert r.status == 422 and "different service" in r.json()["error"]["message"]


# ---- DORA report ---------------------------------------------------------
def test_dora_report(client: AsgiClient, auth: dict) -> None:
    ids = []
    for i, (lead_h, status) in enumerate([(2, "success"), (4, "success"), (1, "failed")]):
        deployed = NOW - timedelta(days=i + 1)
        body = deployment(
            commit_sha=f"feed{i:03d}",
            status=status,
            committed_at=iso(deployed - timedelta(hours=lead_h)),
            deployed_at=iso(deployed),
        )
        ids.append(client.post("/v1/deployments", json_body=body, headers=auth).json()["id"])
    # an old deployment outside the 7-day window must be ignored
    old = NOW - timedelta(days=40)
    assert client.post(
        "/v1/deployments",
        json_body=deployment(
            commit_sha="0a0a0a0", committed_at=iso(old - timedelta(hours=1)), deployed_at=iso(old)
        ),
        headers=auth,
    ).status == 201
    started = NOW - timedelta(days=1, hours=-1)
    client.post(
        "/v1/incidents",
        json_body={
            "service": "checkout-api",
            "environment": "production",
            "started_at": iso(started),
            "resolved_at": iso(started + timedelta(hours=2)),
            "deployment_id": ids[0],
        },
        headers=auth,
    )

    r = client.get("/v1/services/checkout-api/dora", params={"days": 7}, headers=auth)
    assert r.status == 200, r.text
    report = r.json()
    assert report["service"] == "checkout-api" and report["environment"] == "production"
    assert report["deployments_total"] == 3
    assert report["deployment_frequency_per_day"] == round(2 / 7, 3)
    assert report["lead_time_hours_median"] == 3.0
    assert report["change_failure_rate"] == round(2 / 3, 3)
    assert report["time_to_restore_hours_median"] == 2.0

    assert client.get("/v1/services/checkout-api/dora", params={"days": 0}, headers=auth).status == 400
    assert client.get("/v1/services/Bad_Name/dora", headers=auth).status == 400


def test_subsecond_resolution_is_not_treated_as_before_start(client: AsgiClient, auth: dict) -> None:
    # Regression: "…:00.500000Z" sorts before "…:00Z" as a string, which used to reject this.
    started = NOW - timedelta(hours=1)
    inc = client.post(
        "/v1/incidents",
        json_body={"service": "checkout-api", "environment": "production", "started_at": iso(started)},
        headers=auth,
    ).json()
    resolved = iso(started + timedelta(milliseconds=500))
    r = client.post(f"/v1/incidents/{inc['id']}/resolve", json_body={"resolved_at": resolved}, headers=auth)
    assert r.status == 200, r.text


def test_future_timestamps_are_rejected(client: AsgiClient, auth: dict) -> None:
    future = iso(NOW + timedelta(hours=2))
    r = client.post("/v1/deployments", json_body=deployment(deployed_at=future), headers=auth)
    assert r.status == 422
    r = client.post(
        "/v1/incidents",
        json_body={"service": "checkout-api", "environment": "production", "started_at": future},
        headers=auth,
    )
    assert r.status == 422


def test_declared_oversized_body_is_rejected_before_reading(client: AsgiClient, auth: dict) -> None:
    headers = {**auth, "Content-Type": "application/json", "Content-Length": "10000000"}
    assert client.post("/v1/deployments", raw_body=b"{}", headers=headers).status == 413


def test_method_not_allowed_uses_route_template(client: AsgiClient, auth: dict) -> None:
    assert client.request("DELETE", "/v1/deployments", headers=auth).status == 405
    assert 'route="/v1/deployments",status="405"' in client.get("/metrics").text


# ---- LLM summaries ----------------------------------------------------
def test_summary_disabled_without_api_key(client: AsgiClient, auth: dict) -> None:
    r = client.get("/v1/services/checkout-api/summary", headers=auth)
    assert r.status == 503 and r.json()["error"]["code"] == "feature_disabled"


def test_summary_endpoint(summary_client: tuple[AsgiClient, list], auth: dict) -> None:
    client, calls = summary_client
    dep = client.post("/v1/deployments", json_body=deployment(status="failed"), headers=auth).json()
    client.post(
        "/v1/incidents",
        json_body={
            "service": "checkout-api",
            "environment": "production",
            "started_at": iso(NOW - timedelta(hours=1)),
            "deployment_id": dep["id"],
            "summary": "card payments failing",
        },
        headers=auth,
    )
    r = client.get("/v1/services/checkout-api/summary", params={"days": 7}, headers=auth)
    assert r.status == 200, r.text
    body = r.json()
    assert body["summary"].startswith("- ")
    assert body["model"] == DEFAULT_MODEL
    assert body["dora"]["change_failure_rate"] == 1.0
    assert body["usage"] == {"input_tokens": 100, "output_tokens": 20}

    sent = calls[0]["messages"][0]["content"]
    assert "card payments failing" in sent and dep["version"] in sent

    # identical data within the TTL is served from cache, not billed again
    assert client.get("/v1/services/checkout-api/summary", params={"days": 7}, headers=auth).json()["cached"]
    assert len(calls) == 1


def test_summary_upstream_failure_is_a_gateway_error(failing_summary_client: AsgiClient, auth: dict) -> None:
    r = failing_summary_client.get("/v1/services/checkout-api/summary", headers=auth)
    assert r.status == 503 and r.json()["error"]["code"] == "upstream_rate_limited"
