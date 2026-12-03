"""Pure DORA metric calculations, kept free of I/O so they are easy to test.

The four DORA metrics:
  * deployment frequency  - successful deployments per day in the window
  * lead time for changes - commit -> successful deploy (median, hours)
  * change failure rate   - share of deployments that failed or caused an incident
  * time to restore       - incident start -> resolution (median, hours)
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from statistics import median
from typing import Any


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _hours(start: str, end: str) -> float:
    return (parse_ts(end) - parse_ts(start)).total_seconds() / 3600


def compute_dora(
    deployments: Iterable[Mapping[str, Any]],
    incidents: Iterable[Mapping[str, Any]],
    window_days: int,
) -> dict[str, Any]:
    if window_days <= 0:
        raise ValueError("window_days must be positive")

    deps = list(deployments)
    incs = list(incidents)
    successful = [d for d in deps if d["status"] == "success"]

    caused_incident = {i["deployment_id"] for i in incs if i.get("deployment_id") is not None}
    failed_changes = sum(
        1 for d in deps if d["status"] == "failed" or d["id"] in caused_incident
    )

    lead_times = [_hours(d["committed_at"], d["deployed_at"]) for d in successful]
    restore_times = [
        _hours(i["started_at"], i["resolved_at"]) for i in incs if i.get("resolved_at")
    ]

    return {
        "window_days": window_days,
        "deployments_total": len(deps),
        "deployments_successful": len(successful),
        "deployment_frequency_per_day": round(len(successful) / window_days, 3),
        "lead_time_hours_median": round(median(lead_times), 2) if lead_times else None,
        "change_failure_rate": round(failed_changes / len(deps), 3) if deps else None,
        "time_to_restore_hours_median": (
            round(median(restore_times), 2) if restore_times else None
        ),
        "incidents_total": len(incs),
        "incidents_open": sum(1 for i in incs if not i.get("resolved_at")),
    }
