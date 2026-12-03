"""Request and response schemas. Validation lives here so handlers stay thin."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{0,62}$"
SHA_PATTERN = r"^[0-9a-f]{7,40}$"
CLOCK_SKEW = timedelta(minutes=5)


def _not_in_future(*values: datetime | None) -> None:
    limit = datetime.now(UTC) + CLOCK_SKEW
    if any(v is not None and v > limit for v in values):
        raise ValueError("timestamps must not be in the future")


class DeploymentStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DeploymentIn(_Strict):
    service: str = Field(pattern=NAME_PATTERN)
    environment: str = Field(pattern=NAME_PATTERN)
    version: str = Field(min_length=1, max_length=64)
    commit_sha: str = Field(pattern=SHA_PATTERN)
    committed_at: AwareDatetime
    deployed_at: AwareDatetime
    status: DeploymentStatus

    @model_validator(mode="after")
    def _deploy_after_commit(self) -> DeploymentIn:
        if self.deployed_at < self.committed_at:
            raise ValueError("deployed_at must not be earlier than committed_at")
        _not_in_future(self.committed_at, self.deployed_at)
        return self


class IncidentIn(_Strict):
    service: str = Field(pattern=NAME_PATTERN)
    environment: str = Field(pattern=NAME_PATTERN)
    started_at: AwareDatetime
    resolved_at: AwareDatetime | None = None
    deployment_id: int | None = Field(default=None, ge=1)
    summary: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _resolved_after_start(self) -> IncidentIn:
        if self.resolved_at is not None and self.resolved_at < self.started_at:
            raise ValueError("resolved_at must not be earlier than started_at")
        _not_in_future(self.started_at, self.resolved_at)
        return self


class IncidentResolve(_Strict):
    resolved_at: AwareDatetime

    @model_validator(mode="after")
    def _not_future(self) -> IncidentResolve:
        _not_in_future(self.resolved_at)
        return self


def to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)
