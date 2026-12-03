"""Data access. All SQL lives here and runs unchanged on SQLite and PostgreSQL.

Timestamps are stored as UTC text in one fixed format (second precision, trailing Z),
so string comparison and ORDER BY match chronological order on both backends.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .db import Database, IntegrityError, Row
from .models import DeploymentIn, IncidentIn, to_utc


class NotFoundError(Exception):
    pass


class ConflictError(Exception):
    pass


class InvalidReferenceError(Exception):
    pass


def _iso(value: datetime) -> str:
    return to_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


class Repository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ---- deployments -------------------------------------------------
    def add_deployment(self, d: DeploymentIn) -> Row:
        try:
            with self.db.connect() as conn:
                rows = conn.execute(
                    """INSERT INTO deployments
                       (service, environment, version, commit_sha, committed_at, deployed_at, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       RETURNING *""",
                    (
                        d.service,
                        d.environment,
                        d.version,
                        d.commit_sha,
                        _iso(d.committed_at),
                        _iso(d.deployed_at),
                        d.status.value,
                    ),
                )
        except IntegrityError as exc:
            raise ConflictError("deployment already recorded") from exc
        return rows[0]

    def get_deployment(self, deployment_id: int) -> Row:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM deployments WHERE id = ?", (deployment_id,))
        if not rows:
            raise NotFoundError(f"deployment {deployment_id} not found")
        return rows[0]

    def list_deployments(
        self,
        *,
        service: str | None = None,
        environment: str | None = None,
        since: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Row]:
        where, params = self._filters(service, environment, since, "deployed_at")
        # Only fixed column names are interpolated; values are bound parameters.
        sql = (
            f"SELECT * FROM deployments {where} "  # noqa: S608
            "ORDER BY deployed_at DESC, id DESC LIMIT ? OFFSET ?"
        )
        with self.db.connect() as conn:
            return conn.execute(sql, (*params, limit, offset))

    # ---- incidents ---------------------------------------------------
    def add_incident(self, i: IncidentIn) -> Row:
        if i.deployment_id is not None:
            dep = self.get_deployment(i.deployment_id)  # raises NotFoundError
            if (dep["service"], dep["environment"]) != (i.service, i.environment):
                raise InvalidReferenceError("deployment_id belongs to a different service or environment")
        with self.db.connect() as conn:
            rows = conn.execute(
                """INSERT INTO incidents
                   (service, environment, started_at, resolved_at, deployment_id, summary)
                   VALUES (?, ?, ?, ?, ?, ?)
                   RETURNING *""",
                (
                    i.service,
                    i.environment,
                    _iso(i.started_at),
                    _iso(i.resolved_at) if i.resolved_at else None,
                    i.deployment_id,
                    i.summary,
                ),
            )
        return rows[0]

    def resolve_incident(self, incident_id: int, resolved_at: datetime) -> Row:
        stamp = _iso(resolved_at)
        with self.db.connect() as conn:
            # A single conditional UPDATE is atomic, so two replicas resolving the
            # same incident at once cannot both succeed.
            updated = conn.execute(
                """UPDATE incidents SET resolved_at = ?
                   WHERE id = ? AND resolved_at IS NULL AND started_at <= ?
                   RETURNING *""",
                (stamp, incident_id, stamp),
            )
            if updated:
                return updated[0]
            current = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,))
        if not current:
            raise NotFoundError(f"incident {incident_id} not found")
        if current[0]["resolved_at"] is not None:
            raise ConflictError("incident already resolved")
        raise InvalidReferenceError("resolved_at must not be earlier than started_at")

    def list_incidents(
        self,
        *,
        service: str | None = None,
        environment: str | None = None,
        since: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Row]:
        where, params = self._filters(service, environment, since, "started_at")
        sql = (
            f"SELECT * FROM incidents {where} "  # noqa: S608
            "ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?"
        )
        with self.db.connect() as conn:
            return conn.execute(sql, (*params, limit, offset))

    @staticmethod
    def _filters(
        service: str | None, environment: str | None, since: datetime | None, time_col: str
    ) -> tuple[str, tuple[Any, ...]]:
        parts: list[str] = []
        params: list[Any] = []
        if service:
            parts.append("service = ?")
            params.append(service)
        if environment:
            parts.append("environment = ?")
            params.append(environment)
        if since is not None:
            parts.append(f"{time_col} >= ?")
            params.append(_iso(since))
        where = f"WHERE {' AND '.join(parts)}" if parts else ""
        return where, tuple(params)
