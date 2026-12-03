"""Runtime configuration, read once from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import quote

from .summarizer import DEFAULT_MODEL


def _split_keys(raw: str) -> frozenset[str]:
    return frozenset(k.strip() for k in raw.split(",") if k.strip())


def _database_from_env() -> str:
    """DORA_DATABASE_URL wins; otherwise build a PostgreSQL URL from DORA_DB_* parts
    (how ECS injects an RDS-managed secret); otherwise fall back to a SQLite file."""
    if url := os.getenv("DORA_DATABASE_URL"):
        return url
    host = os.getenv("DORA_DB_HOST")
    if host:
        user = quote(os.getenv("DORA_DB_USER", "dora"), safe="")
        password = quote(os.getenv("DORA_DB_PASSWORD", ""), safe="")
        name = os.getenv("DORA_DB_NAME", "dora")
        port = os.getenv("DORA_DB_PORT", "5432")
        sslmode = os.getenv("DORA_DB_SSLMODE", "require")
        return f"postgresql://{user}:{password}@{host}:{port}/{name}?sslmode={sslmode}"
    return os.getenv("DORA_DATABASE_PATH", "dora.db")


@dataclass(frozen=True)
class Settings:
    database: str = "dora.db"  # SQLite path or postgresql:// URL
    api_keys: frozenset[str] = field(default_factory=frozenset, repr=False)
    log_level: str = "INFO"
    max_page_size: int = 200
    anthropic_api_key: str = field(default="", repr=False)
    summary_model: str = DEFAULT_MODEL

    @property
    def auth_enabled(self) -> bool:
        return bool(self.api_keys)

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database=_database_from_env(),
            api_keys=_split_keys(os.getenv("DORA_API_KEYS", "")),
            log_level=os.getenv("DORA_LOG_LEVEL", "INFO").upper(),
            anthropic_api_key=os.getenv("DORA_ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_API_KEY") or "",
            summary_model=os.getenv("DORA_SUMMARY_MODEL", DEFAULT_MODEL),
        )
