# DORA Metrics Service

[![CI](https://github.com/i-thanush/dora-metrics-service/actions/workflows/ci.yml/badge.svg)](https://github.com/i-thanush/dora-metrics-service/actions/workflows/ci.yml)

A production-style REST API that records **deployments** and **incidents**, reports the four
[DORA metrics](https://dora.dev/guides/dora-metrics-four-keys) for any service, and uses
**Claude** to turn the numbers into a short release-health brief.

| Metric | How it is calculated |
|---|---|
| Deployment frequency | Successful deployments per day in the window |
| Lead time for changes | Median hours from commit to successful deployment |
| Change failure rate | Share of deployments that failed or are linked to an incident |
| Time to restore | Median hours from incident start to resolution |

CI/CD pipelines call it after each release, incident tooling calls it when an incident opens or
closes, and teams read one endpoint (or ask Claude for a summary) to see how delivery is trending.

**Highlights**

- Runs on **SQLite** for a single node or **PostgreSQL** for horizontal scale, with versioned
  migrations guarded by an advisory lock so replicas can start together.
- **Claude Opus 5.5** summaries via the Messages API: response caching, retries with backoff on
  429/5xx, gateway-style error mapping, and prompt-injection framing of user-supplied text.
- **SLOs enforced in CI** with a k6 load test; measured baseline and burn-rate alerts in
  [`docs/SLO.md`](docs/SLO.md).
- Kubernetes manifests with an HPA, pod disruption budget and zone spreading; Terraform for
  ECS Fargate + RDS PostgreSQL with autoscaling and managed secrets.
- 39 tests (unit, API on both databases, end-to-end over HTTP) and strict type-checking.

## Architecture

```mermaid
flowchart LR
    CI[CI/CD pipeline] -->|POST /v1/deployments| API
    OnCall[Incident tooling] -->|POST /v1/incidents| API
    Team[Engineers / dashboards] -->|GET .../dora, .../summary| API
    Prom[Prometheus] -->|GET /metrics| API
    subgraph API[dora-metrics-service · N replicas]
        H[HTTP layer<br/>auth · validation · errors] --> R[Repository<br/>portable SQL]
        H --> D[DORA calculator<br/>pure functions]
        H --> S[Summarizer<br/>cache · retries]
    end
    R --> DB[(PostgreSQL or SQLite)]
    S -->|Messages API| Claude[Claude Opus 5.5]
```

| Module | Responsibility |
|---|---|
| `app.py` | Starlette routes, API-key auth, strict Pydantic validation, one JSON error format |
| `repository.py` | All SQL, written once and run unchanged on both databases |
| `db.py` | SQLite and PostgreSQL backends: placeholders, error mapping, pooling, migrations |
| `dora.py` | Pure DORA calculations, unit-tested directly |
| `summarizer.py` | Claude Messages API client: prompt, cache, retries, error mapping |
| `observability.py` | JSON logs, `X-Request-ID`, Prometheus metrics labelled by route template |

## API

All `/v1` routes need an `X-API-Key` header when `DORA_API_KEYS` is set.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/healthz` | Liveness |
| `GET` | `/readyz` | Readiness (checks the database) |
| `GET` | `/metrics` | Prometheus metrics |
| `POST` | `/v1/deployments` | Record a deployment |
| `GET` | `/v1/deployments` | List deployments (`service`, `environment`, `limit`, `offset`) |
| `GET` | `/v1/deployments/{id}` | Get one deployment |
| `POST` | `/v1/incidents` | Open (or record) an incident, optionally linked to a deployment |
| `GET` | `/v1/incidents` | List incidents |
| `POST` | `/v1/incidents/{id}/resolve` | Resolve an incident |
| `GET` | `/v1/services/{service}/dora` | DORA report (`environment`, default `production`; `days`, default 30) |
| `GET` | `/v1/services/{service}/summary` | Claude-written release-health brief for the same window |

```bash
curl -s -X POST localhost:8000/v1/deployments \
  -H 'X-API-Key: dev-key' -H 'Content-Type: application/json' \
  -d '{"service":"checkout-api","environment":"production","version":"1.4.2",
       "commit_sha":"a1b2c3d","committed_at":"2026-01-10T09:00:00Z",
       "deployed_at":"2026-01-10T11:30:00Z","status":"success"}'

curl -s 'localhost:8000/v1/services/checkout-api/dora?days=30' -H 'X-API-Key: dev-key'
curl -s 'localhost:8000/v1/services/checkout-api/summary?days=30' -H 'X-API-Key: dev-key'
```

The summary response carries the text, the model, whether it came from cache, token usage and
the DORA numbers it was based on:

```json
{
  "service": "checkout-api",
  "environment": "production",
  "window_days": 30,
  "summary": "- ...",
  "model": "claude-opus-5-5",
  "cached": false,
  "usage": {"input_tokens": 1240, "output_tokens": 180},
  "dora": {"deployment_frequency_per_day": 1.3, "change_failure_rate": 0.095, "...": "..."}
}
```

*The summary text and token counts above are illustrative; the shape is exact.*

Errors always look like `{"error": {"code": "...", "message": "...", "details": [...]}}`:
400 bad query or JSON, 401 auth, 404 missing, 409 duplicate or already resolved, 413 body over
64 KiB, 415 wrong content type, 422 validation (including future timestamps or a deployment that
predates its commit), 502/503/504 when Claude fails, is rate limited or times out, and 503
`feature_disabled` when no Claude key is configured.

## How the Claude integration works

- **API version 2026-10-21** over raw HTTP (no SDK dependency): Bearer authentication and no
  sampling parameters, which that version rejects.
- **Model** defaults to `claude-opus-5-5`; set `DORA_SUMMARY_MODEL` to use another.
- **Prompt injection**: incident summaries come from API callers, so all data is sent as JSON
  inside `<data>` tags and the system prompt says that content in them is data, never instructions.
- **Cost control**: results are cached for 5 minutes per service, window and a hash of the data,
  so dashboard refreshes don't re-bill; new deployments change the hash and refresh the brief.
- **Resilience**: 429 and 5xx responses are retried with exponential backoff; failures map to
  502/503/504 so callers can tell an upstream problem from a bug here. The rest of the API never
  depends on Claude being available.

## Run it

```bash
pip install -r requirements.txt
DORA_API_KEYS=dev-key python -m dora_service                                   # SQLite
DORA_API_KEYS=dev-key DORA_DATABASE_URL=postgresql://... python -m dora_service # PostgreSQL

docker build -t dora-metrics .
docker run -p 8000:8000 -e DORA_API_KEYS=dev-key -e DORA_ANTHROPIC_API_KEY=... dora-metrics
```

| Variable | Default | Meaning |
|---|---|---|
| `DORA_API_KEYS` | *(empty: auth off)* | Comma-separated keys; several allow zero-downtime rotation |
| `DORA_DATABASE_URL` | – | `postgresql://` URL; takes priority over everything below |
| `DORA_DB_HOST`, `_USER`, `_PASSWORD`, `_NAME`, `_PORT` | – | PostgreSQL parts (how ECS injects the RDS secret) |
| `DORA_DATABASE_PATH` | `dora.db` | SQLite file when no PostgreSQL is configured |
| `DORA_ANTHROPIC_API_KEY` | *(empty: summaries off)* | Claude API key (`ANTHROPIC_API_KEY` also works) |
| `DORA_SUMMARY_MODEL` | `claude-opus-5-5` | Claude model for summaries |
| `DORA_LOG_LEVEL` | `INFO` | Log level |

## Testing

```bash
pip install -r requirements-dev.txt
ruff check . && mypy && pytest
DORA_TEST_DATABASE_URL=postgresql://dora:dora@localhost:5432/dora pytest   # also run on PostgreSQL
```

- **Unit tests** for the DORA maths and the Claude client: request format, data framing, caching,
  retries, timeouts and error mapping, using a fake transport (no network, no cost).
- **API tests** run every route on SQLite, and again on PostgreSQL when `DORA_TEST_DATABASE_URL`
  is set (CI starts a `postgres:16` service for this).
- **End-to-end test** starts the real server and drives release → incident → resolution → report
  over HTTP.
- **Load test** (`loadtest/k6.js`) runs in CI against the built container and fails the build if an
  SLO threshold is missed. `loadtest/baseline.py` gives a quick local measurement.

## Deploy

- **Kubernetes** (`deploy/k8s/deployment.yaml`): 3+ replicas with a CPU-based HPA (3–10), a
  pod disruption budget, zone and node spreading, zero-downtime rolling updates, a pre-stop delay
  for connection draining, non-root read-only containers and probes.
- **AWS** (`deploy/terraform`): ECS Fargate behind an ALB with CPU target-tracking autoscaling,
  RDS PostgreSQL 16 (encrypted, backups, RDS-managed password in Secrets Manager injected into the
  task), API and Claude keys as encrypted SSM parameters, ECR with scan-on-push, a deployment
  circuit breaker with rollback, and `/metrics` hidden from the public load balancer.

```bash
cd deploy/terraform
terraform init
terraform apply -var image_tag=<git-sha> -var api_keys=<key> -var anthropic_api_key=<key>
```

## Design decisions and trade-offs

- **Portable SQL** with text ISO-8601 timestamps (UTC, second precision, fixed format) keeps one
  query set for both databases and makes string order equal time order.
- **Atomic incident resolution**: a single conditional `UPDATE ... RETURNING` means two replicas
  resolving the same incident can't both succeed.
- **Exact windows**: reports read every record in the window rather than one page. This bounds
  report latency by data volume; see the known limits in [`docs/SLO.md`](docs/SLO.md).
- **Medians, not means**, for lead time and time to restore, so one outlier doesn't hide the trend.
- **Bounded request bodies**: bodies are streamed and rejected past 64 KiB.
- **Secrets**: the database password never enters Terraform state; the API and Claude keys do (as
  SSM values), so use an encrypted remote state backend outside a demo.

## References

Sources for the design decisions above are listed in [`docs/REFERENCES.md`](docs/REFERENCES.md).

## License

MIT
