from __future__ import annotations

from pathlib import Path

import pytest

from mcp_testkit.config import Config, ConfigError, config_from_mapping, find_config, load_config

FULL = """
[server]
command = "python -m notes_server --verbose"
env = { NOTES_DIR = "/tmp/notes" }

[run]
checks = ["protocol.*", "schema.*"]
allow_destructive = true
max_restarts = 5

[timeouts]
call_s = 3
ping_s = 0.25

[lint]
description_min = 10

[robustness]
oversized_bytes = 4096

[budgets]
samples = 10
p95_ms = 500

[budgets.tools.slow_report]
p95_ms = 3000

[tools.save_note]
args = { title = "Groceries", body = "Milk" }

[tools.delete_note]
skip = true
"""


def test_full_file(tmp_path: Path) -> None:
    path = tmp_path / "mcp-testkit.toml"
    path.write_text(FULL)
    config = load_config(path)
    assert config.server.command == ["python", "-m", "notes_server", "--verbose"]
    assert config.server.env == {"NOTES_DIR": "/tmp/notes"}
    assert config.run.checks == ["protocol.*", "schema.*"]
    assert config.run.allow_destructive is True
    assert config.timeouts.call_s == 3.0
    assert config.timeouts.connect_s == 30.0
    assert config.lint.description_min == 10
    assert config.robustness.oversized_bytes == 4096
    assert config.tool("save_note").args == {"title": "Groceries", "body": "Milk"}
    assert config.tool("delete_note").skip is True
    assert config.tool("unknown").args is None


def test_per_tool_budgets_inherit_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "mcp-testkit.toml"
    path.write_text(FULL)
    budgets = load_config(path).budgets
    assert budgets.for_tool("slow_report").p95_ms == 3000
    assert budgets.for_tool("slow_report").samples == 10
    assert budgets.for_tool("slow_report").p50_ms == 250
    assert budgets.for_tool("other").p95_ms == 500


@pytest.mark.parametrize(
    ("data", "needle"),
    [
        ({"serve": {}}, "unknown key 'serve'"),
        ({"timeouts": {"call": 3}}, "unknown key 'call'"),
        ({"timeouts": {"call_s": "fast"}}, "non-negative number"),
        ({"timeouts": {"ping_s": 0}}, "greater than 0"),
        ({"budgets": {"samples": 0}}, "at least 1"),
        ({"budgets": {"max_error_rate": 2}}, "between 0 and 1"),
        ({"budgets": {"tools": {"x": {"p99_ms": 5}}}}, "unknown key 'p99_ms'"),
        ({"lint": {"description_min": 50, "description_max": 10}}, "larger than"),
        ({"run": {"allow_destructive": "yes"}}, "true or false"),
        ({"server": {"command": []}}, "empty"),
        ({"tools": {"t": {"args": "x"}}}, "args must be a table"),
    ],
)
def test_bad_settings_are_rejected(data: dict[str, object], needle: str) -> None:
    with pytest.raises(ConfigError, match=needle):
        config_from_mapping(data)


def test_pyproject_table_is_found_and_read(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\n\n[tool.mcp-testkit.timeouts]\ncall_s = 7\n'
    )
    found = find_config(tmp_path)
    assert found == tmp_path / "pyproject.toml"
    assert load_config(found).timeouts.call_s == 7.0
    (tmp_path / "mcp-testkit.toml").write_text("[timeouts]\ncall_s = 9\n")
    assert find_config(tmp_path) == tmp_path / "mcp-testkit.toml"


def test_no_config_file_found(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
    assert find_config(tmp_path) is None


def test_overrides() -> None:
    config = config_from_mapping({"budgets": {"tools": {"slow": {"p95_ms": 2000}}}})
    changed = config.with_overrides(checks=["schema.*"], allow_destructive=True, samples=3)
    assert changed.run.checks == ["schema.*"]
    assert changed.run.allow_destructive is True
    assert changed.budgets.default.samples == 3
    assert changed.budgets.for_tool("slow").samples == 3
    assert config.budgets.default.samples == 20
    with pytest.raises(ConfigError):
        Config().with_overrides(samples=0)
