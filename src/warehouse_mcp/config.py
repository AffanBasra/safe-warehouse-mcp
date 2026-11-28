"""Settings, from environment variables, a settings file, or the demo default.

Order: environment variables win, then ~/.safe-warehouse-mcp.env, then the
demo warehouse. The file exists because Claude Desktop drops a plugin server
whose config references plugin settings, so the plugin passes none and the
server has to find them itself.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

CONFIG_FILE = Path.home() / ".safe-warehouse-mcp.env"
# The docker compose demo warehouse. Its dev-only password is already public in this repo.
DEMO_DSN = "postgresql://claude_readonly:readonly_dev_only@localhost:5433/shop"


def _read_config_file(path: Path) -> dict[str, str]:
    """KEY=value lines; blank lines and # comments are skipped; quotes around a value are removed."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not key.strip():
            raise SystemExit(f"{path} line {number}: expected KEY=value, got {line!r}")
        values[key.strip()] = value.strip().strip("\"'")
    return values


def _int(source: Mapping[str, str], name: str, default: int) -> int:
    raw = source.get(name)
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
    def from_env(cls, config_file: Path = CONFIG_FILE) -> Settings:
        source = {**_read_config_file(config_file), **os.environ}  # environment wins

        dsn = source.get("WAREHOUSE_DSN")
        if not dsn:
            log.warning(
                "WAREHOUSE_DSN is not set; using the demo warehouse at localhost:5433. "
                "To use your own database, put WAREHOUSE_DSN=... in %s",
                config_file,
            )
            dsn = DEMO_DSN
        schemas = source.get("WAREHOUSE_ALLOWED_SCHEMAS", "public")
        allowed = frozenset(s.strip().lower() for s in schemas.split(",") if s.strip())
        if not allowed:
            raise SystemExit("WAREHOUSE_ALLOWED_SCHEMAS must list at least one schema")

        settings = cls(
            dsn=dsn,
            allowed_schemas=allowed,
            default_page_size=_int(source, "WAREHOUSE_DEFAULT_PAGE_SIZE", 50),
            max_page_size=_int(source, "WAREHOUSE_MAX_PAGE_SIZE", 200),
            statement_timeout_ms=_int(source, "WAREHOUSE_STATEMENT_TIMEOUT_MS", 15_000),
            max_cell_chars=_int(source, "WAREHOUSE_MAX_CELL_CHARS", 500),
            max_query_cost=_int(source, "WAREHOUSE_MAX_QUERY_COST", 0),
            pool_max_size=_int(source, "WAREHOUSE_POOL_MAX_SIZE", 4),
        )
        if not 1 <= settings.default_page_size <= settings.max_page_size:
            raise SystemExit("Need 1 <= WAREHOUSE_DEFAULT_PAGE_SIZE <= WAREHOUSE_MAX_PAGE_SIZE")
        return settings
