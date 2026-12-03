// k6 load test: a release pipeline writing deployments while dashboards read reports.
// The thresholds are the service's SLOs (see docs/SLO.md); k6 exits non-zero if any fails.
//
//   BASE_URL=http://localhost:8000 API_KEY=dev-key k6 run loadtest/k6.js
import http from "k6/http";
import { check } from "k6";

const BASE = __ENV.BASE_URL || "http://localhost:8000";
const HEADERS = { "Content-Type": "application/json", "X-API-Key": __ENV.API_KEY || "dev-key" };
const SERVICES = ["checkout-api", "payments-api", "search-api", "orders-api"];

export const options = {
  scenarios: {
    writes: { executor: "constant-arrival-rate", rate: 20, timeUnit: "1s", duration: "60s",
              preAllocatedVUs: 20, exec: "recordDeployment" },
    reads: { executor: "constant-arrival-rate", rate: 50, timeUnit: "1s", duration: "60s",
             preAllocatedVUs: 30, exec: "readReport" },
  },
  thresholds: {
    "http_req_failed": ["rate<0.01"],
    "http_req_duration{scenario:writes}": ["p(95)<150", "p(99)<300"],
    "http_req_duration{scenario:reads}": ["p(95)<250", "p(99)<500"],
  },
};

function iso(msAgo) {
  return new Date(Date.now() - msAgo).toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function recordDeployment() {
  const svc = SERVICES[Math.floor(Math.random() * SERVICES.length)];
  const sha = Math.floor(Math.random() * 0xffffffff).toString(16).padStart(8, "0");
  const body = JSON.stringify({
    service: svc,
    environment: "production",
    version: `1.${__ITER % 100}.${__VU}`,
    commit_sha: sha,
    committed_at: iso(3 * 3600 * 1000),
    deployed_at: iso(Math.floor(Math.random() * 3600 * 1000)),
    status: Math.random() < 0.1 ? "failed" : "success",
  });
  const res = http.post(`${BASE}/v1/deployments`, body, { headers: HEADERS });
  // 409 is a legitimate duplicate (same sha + second); anything else is a failure
  check(res, { "recorded": (r) => r.status === 201 || r.status === 409 });
}

export function readReport() {
  const svc = SERVICES[Math.floor(Math.random() * SERVICES.length)];
  const res = http.get(`${BASE}/v1/services/${svc}/dora?days=30`, { headers: HEADERS });
  check(res, { "report ok": (r) => r.status === 200 });
}
