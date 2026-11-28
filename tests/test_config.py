"""Unit tests for where settings come from. No database needed.

Order: environment variables, then the settings file in the home folder,
then the demo warehouse. Claude Desktop drops a plugin server whose config
references plugin settings, so the plugin passes no settings at all and the
server has to find them itself.
"""

import pytest

from warehouse_mcp.config import DEMO_DSN, Settings


@pytest.fixture
def clean_env(monkeypatch):
    for name in ("WAREHOUSE_DSN", "WAREHOUSE_ALLOWED_SCHEMAS", "WAREHOUSE_MAX_QUERY_COST"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_reads_settings_from_the_file(clean_env, tmp_path):
    config = tmp_path / ".safe-warehouse-mcp.env"
    config.write_text(
        "# my warehouse\n"
        "WAREHOUSE_DSN=postgresql://reader:secret@db.internal:5432/sales\n"
        "\n"
        "WAREHOUSE_ALLOWED_SCHEMAS = marts, finance\n"
        'WAREHOUSE_MAX_QUERY_COST="250000"\n',
        encoding="utf-8",
    )
    settings = Settings.from_env(config_file=config)
    assert settings.dsn == "postgresql://reader:secret@db.internal:5432/sales"
    assert settings.allowed_schemas == frozenset({"marts", "finance"})
    assert settings.max_query_cost == 250_000


def test_environment_wins_over_the_file(clean_env, tmp_path):
    config = tmp_path / ".safe-warehouse-mcp.env"
    config.write_text("WAREHOUSE_DSN=postgresql://from-file/db\nWAREHOUSE_MAX_QUERY_COST=1\n", encoding="utf-8")
    clean_env.setenv("WAREHOUSE_DSN", "postgresql://from-env/db")
    settings = Settings.from_env(config_file=config)
    assert settings.dsn == "postgresql://from-env/db"
    assert settings.max_query_cost == 1  # values the environment doesn't set still come from the file


def test_falls_back_to_the_demo_warehouse(clean_env, tmp_path):
    settings = Settings.from_env(config_file=tmp_path / "missing.env")
    assert settings.dsn == DEMO_DSN
    assert "localhost:5433" in DEMO_DSN


def test_a_bad_line_in_the_file_names_the_file_and_line(clean_env, tmp_path):
    config = tmp_path / ".safe-warehouse-mcp.env"
    config.write_text("WAREHOUSE_DSN=postgresql://x/db\nthis is not a setting\n", encoding="utf-8")
    with pytest.raises(SystemExit, match=r"line 2"):
        Settings.from_env(config_file=config)
