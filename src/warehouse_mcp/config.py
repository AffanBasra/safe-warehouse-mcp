"""Settings, read from environment variables (or a .env file you export)."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"{name} must be an integer, got {raw!r}") from None


@dataclass(frozen=True)
class Settings:
    dsn: str
    allowed_schemas: frozenset[str]
    default_page_size: int = 50
    max_page_size: int = 200
    statement_timeout_ms: int = 15_000
    max_cell_chars: int = 500
    max_query_cost: int = 0  # planner cost units; 0 disables the check
    pool_max_size: int = 4

    @classmethod
    def from_env(cls) -> Settings:
        dsn = os.environ.get("WAREHOUSE_DSN")
        if not dsn:
            raise SystemExit(
                "WAREHOUSE_DSN is not set. Example: postgresql://claude_readonly:readonly@localhost:5432/shop"
            )
        schemas = os.environ.get("WAREHOUSE_ALLOWED_SCHEMAS", "public")
        allowed = frozenset(s.strip().lower() for s in schemas.split(",") if s.strip())
        if not allowed:
            raise SystemExit("WAREHOUSE_ALLOWED_SCHEMAS must list at least one schema")

        settings = cls(
            dsn=dsn,
            allowed_schemas=allowed,
            default_page_size=_int("WAREHOUSE_DEFAULT_PAGE_SIZE", 50),
            max_page_size=_int("WAREHOUSE_MAX_PAGE_SIZE", 200),
            statement_timeout_ms=_int("WAREHOUSE_STATEMENT_TIMEOUT_MS", 15_000),
            max_cell_chars=_int("WAREHOUSE_MAX_CELL_CHARS", 500),
            max_query_cost=_int("WAREHOUSE_MAX_QUERY_COST", 0),
            pool_max_size=_int("WAREHOUSE_POOL_MAX_SIZE", 4),
        )
        if not 1 <= settings.default_page_size <= settings.max_page_size:
            raise SystemExit("Need 1 <= WAREHOUSE_DEFAULT_PAGE_SIZE <= WAREHOUSE_MAX_PAGE_SIZE")
        return settings
