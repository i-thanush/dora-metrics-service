# Service level objectives

These are the targets the service is built and tested against. The load test in
`loadtest/k6.js` encodes them as thresholds, so CI fails if a change breaks one.

## SLIs and objectives

| SLI | How it is measured | Objective (30-day window) |
|---|---|---|
| Availability | Share of `/v1` requests that don't return 5xx (`http_requests_total`) | 99.9% |
| Write latency | p95 / p99 of `POST /v1/deployments` (`http_request_duration_seconds`) | p95 < 150 ms, p99 < 300 ms |
| Report latency | p95 / p99 of `GET /v1/services/{service}/dora` | p95 < 250 ms, p99 < 500 ms |
| Summary latency | p95 of `GET /v1/services/{service}/summary` on a cache miss | p95 < 30 s (bounded by the model call) |

A 99.9% objective allows about **43 minutes** of errors in 30 days. Summaries are a
best-effort feature: when the LLM provider is rate limited or unavailable the endpoint returns 503/502,
the rest of the API is unaffected, and those responses are excluded from the availability SLI.

## Measured baseline

Measured with `loadtest/baseline.py` against one Uvicorn worker on SQLite, on a 2-vCPU
machine that was also running the load generator (16 concurrent clients, 70% reads, 30% writes,
20 seconds):

| Endpoint | Throughput | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|
| `POST /v1/deployments` | 97 req/s | 32 ms | 56 ms | 80 ms | 0 |
| `GET /v1/services/{service}/dora` | 225 req/s | 46 ms | 132 ms | 183 ms | 0 |

Both are inside the objectives with headroom.

CI runs the k6 scenario (20 writes/s and 50 reads/s for 60 s) against the built container on
every push. The first run on GitHub Actions (3 Dec 2026, SQLite, one container):

| Scenario | p95 | p99 | Failed requests | Checks |
|---|---|---|---|---|
| Writes (`POST /v1/deployments`) | 4.23 ms | 9.49 ms | 0% | 4,200 / 4,200 passed (both scenarios) |
| Reads (`GET .../dora`) | 4.10 ms | 4.77 ms | 0% | |

## Alerting (Prometheus)

Burn-rate alerts on the availability objective, following the multi-window approach in the
Google SRE workbook:

```yaml
groups:
  - name: dora-metrics-slo
    rules:
      - alert: DoraMetricsFastBurn        # 2% of the monthly budget in 1 hour
        expr: |
          (
            sum(rate(http_requests_total{route=~"/v1/.*",route!~".*/summary",status=~"5.."}[1h]))
            / sum(rate(http_requests_total{route=~"/v1/.*",route!~".*/summary"}[1h]))
          ) > (14.4 * 0.001)
          and
          (
            sum(rate(http_requests_total{route=~"/v1/.*",route!~".*/summary",status=~"5.."}[5m]))
            / sum(rate(http_requests_total{route=~"/v1/.*",route!~".*/summary"}[5m]))
          ) > (14.4 * 0.001)
        labels: { severity: page }
      - alert: DoraMetricsReportLatency
        expr: |
          histogram_quantile(0.95, sum by (le) (rate(
            http_request_duration_seconds_bucket{route="/v1/services/{service}/dora"}[10m]))) > 0.25
        for: 15m
        labels: { severity: ticket }
```

## Known limits

- The DORA report reads every record in the window, so report latency grows with the number
  of deployments per service. Up to a few thousand per window this is well inside the
  objective; beyond that, pre-aggregating daily rollups is the next step.
- On SQLite there is one writer at a time. Use PostgreSQL (`DORA_DATABASE_URL`) to run
  several replicas.
