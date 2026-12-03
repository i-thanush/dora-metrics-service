import pytest

from dora_service.dora import compute_dora


def dep(id_: int, status: str, committed: str, deployed: str) -> dict:
    return {"id": id_, "status": status, "committed_at": committed, "deployed_at": deployed}


def test_empty_window_returns_nulls_not_zero_division() -> None:
    result = compute_dora([], [], window_days=30)
    assert result["deployment_frequency_per_day"] == 0
    assert result["lead_time_hours_median"] is None
    assert result["change_failure_rate"] is None
    assert result["time_to_restore_hours_median"] is None


def test_all_four_metrics() -> None:
    deployments = [
        dep(1, "success", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z"),  # 2h
        dep(2, "success", "2026-01-02T00:00:00Z", "2026-01-02T04:00:00Z"),  # 4h, caused incident
        dep(3, "failed", "2026-01-03T00:00:00Z", "2026-01-03T01:00:00Z"),
        dep(4, "success", "2026-01-04T00:00:00Z", "2026-01-04T10:00:00Z"),  # 10h
    ]
    incidents = [
        {"deployment_id": 2, "started_at": "2026-01-02T05:00:00Z", "resolved_at": "2026-01-02T06:30:00Z"},
        {"deployment_id": None, "started_at": "2026-01-05T00:00:00Z", "resolved_at": None},
    ]
    result = compute_dora(deployments, incidents, window_days=10)

    assert result["deployments_total"] == 4
    assert result["deployments_successful"] == 3
    assert result["deployment_frequency_per_day"] == 0.3
    assert result["lead_time_hours_median"] == 4.0  # median of 2, 4, 10
    assert result["change_failure_rate"] == 0.5  # dep 3 failed + dep 2 caused an incident
    assert result["time_to_restore_hours_median"] == 1.5
    assert result["incidents_total"] == 2
    assert result["incidents_open"] == 1


def test_failed_deployment_that_also_caused_incident_counts_once() -> None:
    deployments = [dep(1, "failed", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z")]
    incidents = [{"deployment_id": 1, "started_at": "2026-01-01T01:05:00Z", "resolved_at": None}]
    assert compute_dora(deployments, incidents, 1)["change_failure_rate"] == 1.0


def test_rejects_non_positive_window() -> None:
    with pytest.raises(ValueError):
        compute_dora([], [], window_days=0)
