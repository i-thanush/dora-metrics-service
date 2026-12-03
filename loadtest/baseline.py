"""Dependency-free load generator for a quick local baseline (k6 is the CI tool).

    python loadtest/baseline.py http://127.0.0.1:8000 dev-key
"""

from __future__ import annotations

import json
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

BASE, KEY = sys.argv[1], sys.argv[2]
DURATION, WORKERS = float(sys.argv[3]) if len(sys.argv) > 3 else 20.0, 16
SERVICES = ["checkout-api", "payments-api", "search-api", "orders-api"]
lat: dict[str, list[float]] = {"write": [], "read": []}
errors = {"write": 0, "read": 0}
lock = threading.Lock()


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def call(kind: str, req: urllib.request.Request) -> None:
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310
            r.read()
            ok = True
    except urllib.error.HTTPError as e:
        ok = e.code == 409
    except OSError:
        ok = False
    ms = (time.perf_counter() - start) * 1000
    with lock:
        lat[kind].append(ms)
        errors[kind] += 0 if ok else 1


def worker(stop: float) -> None:
    rnd = random.Random()
    while time.monotonic() < stop:
        svc = rnd.choice(SERVICES)
        if rnd.random() < 0.3:
            now = datetime.now(UTC)
            body = {
                "service": svc, "environment": "production", "version": "1.0.0",
                "commit_sha": f"{rnd.getrandbits(32):08x}",
                "committed_at": iso(now - timedelta(hours=3)),
                "deployed_at": iso(now - timedelta(seconds=rnd.randint(0, 3600))),
                "status": "failed" if rnd.random() < 0.1 else "success",
            }
            req = urllib.request.Request(
                f"{BASE}/v1/deployments", data=json.dumps(body).encode(), method="POST",
                headers={"Content-Type": "application/json", "X-API-Key": KEY},
            )
            call("write", req)
        else:
            req = urllib.request.Request(
                f"{BASE}/v1/services/{svc}/dora?days=30", headers={"X-API-Key": KEY}
            )
            call("read", req)


stop = time.monotonic() + DURATION
threads = [threading.Thread(target=worker, args=(stop,)) for _ in range(WORKERS)]
for t in threads:
    t.start()
for t in threads:
    t.join()

for kind, values in lat.items():
    values.sort()
    q = statistics.quantiles(values, n=100)
    print(
        f"{kind:5}  requests={len(values):6}  rps={len(values) / DURATION:7.1f}  "
        f"p50={q[49]:6.1f}ms  p95={q[94]:6.1f}ms  p99={q[98]:6.1f}ms  errors={errors[kind]}"
    )
