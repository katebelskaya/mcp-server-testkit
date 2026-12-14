"""Settings: defaults, the TOML file (`mcp-testkit.toml` or `[tool.mcp-testkit]`), and strict key checking."""

from __future__ import annotations

import shlex
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

CONFIG_FILE_NAME = "mcp-testkit.toml"


class ConfigError(ValueError):
    """The configuration file or a command-line override is invalid."""


@dataclass(frozen=True)
class ServerSettings:
    command: list[str] | None = None
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    inherit_env: bool = True


@dataclass(frozen=True)
class RunSettings:
    checks: list[str] = field(default_factory=lambda: ["*"])
    allow_destructive: bool = False
    max_restarts: int = 20


@dataclass(frozen=True)
class Timeouts:
    connect_s: float = 30.0
    call_s: float = 10.0
    ping_s: float = 0.5


@dataclass(frozen=True)
class LintSettings:
    description_min: int = 20
    description_max: int = 1024


@dataclass(frozen=True)
class RobustnessSettings:
    oversized_bytes: int = 1024 * 1024


@dataclass(frozen=True)
class Budget:
    samples: int = 20
    p50_ms: float = 250.0
    p95_ms: float = 1000.0
    max_error_rate: float = 0.05


@dataclass(frozen=True)
class BudgetSettings:
    default: Budget = field(default_factory=Budget)
    tools: dict[str, Budget] = field(default_factory=dict)

    def for_tool(self, name: str) -> Budget:
        return self.tools.get(name, self.default)


@dataclass(frozen=True)
class ToolSettings:
    args: dict[str, Any] | None = None
    skip: bool = False


@dataclass(frozen=True)
class Config:
    server: ServerSettings = field(default_factory=ServerSettings)
    run: RunSettings = field(default_factory=RunSettings)
    timeouts: Timeouts = field(default_factory=Timeouts)
    lint: LintSettings = field(default_factory=LintSettings)
    robustness: RobustnessSettings = field(default_factory=RobustnessSettings)
    budgets: BudgetSettings = field(default_factory=BudgetSettings)
    tools: dict[str, ToolSettings] = field(default_factory=dict)

    def tool(self, name: str) -> ToolSettings:
        return self.tools.get(name, ToolSettings())

    def with_overrides(
        self,
        *,
        checks: list[str] | None = None,
        allow_destructive: bool | None = None,
        samples: int | None = None,
    ) -> Config:
        run = self.run
        if checks is not None:
            run = replace(run, checks=checks)
        if allow_destructive is not None:
            run = replace(run, allow_destructive=allow_destructive)
        budgets = self.budgets
        if samples is not None:
            if samples < 1:
                raise ConfigError("--samples must be at least 1")
            budgets = BudgetSettings(
                default=replace(budgets.default, samples=samples),
                tools={k: replace(v, samples=samples) for k, v in budgets.tools.items()},
            )
        return replace(self, run=run, budgets=budgets)


def load_config(path: str | Path) -> Config:
    """Load a TOML file. In `pyproject.toml` the settings live under `[tool.mcp-testkit]`."""
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if path.name == "pyproject.toml":
        data = data.get("tool", {}).get("mcp-testkit", {})
    return config_from_mapping(data, source=str(path))


def find_config(directory: str | Path = ".") -> Path | None:
    """The config file that applies in `directory`: mcp-testkit.toml, else a pyproject.toml with the table."""
    directory = Path(directory)
    candidate = directory / CONFIG_FILE_NAME
    if candidate.is_file():
        return candidate
    pyproject = directory / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return None
        if "mcp-testkit" in data.get("tool", {}):
            return pyproject
    return None


def config_from_mapping(data: Mapping[str, Any], source: str = "config") -> Config:
    top = _table(data, source, {"server", "run", "timeouts", "lint", "robustness", "budgets", "tools"})
    config = Config(
        server=_server(top.get("server", {}), f"{source} [server]"),
        run=_dataclass(RunSettings, top.get("run", {}), f"{source} [run]"),
        timeouts=_dataclass(Timeouts, top.get("timeouts", {}), f"{source} [timeouts]"),
        lint=_dataclass(LintSettings, top.get("lint", {}), f"{source} [lint]"),
        robustness=_dataclass(RobustnessSettings, top.get("robustness", {}), f"{source} [robustness]"),
        budgets=_budgets(top.get("budgets", {}), f"{source} [budgets]"),
        tools=_tools(top.get("tools", {}), f"{source} [tools]"),
    )
    for name in ("connect_s", "call_s", "ping_s"):
        if getattr(config.timeouts, name) <= 0:
            raise ConfigError(f"{source} [timeouts] {name} must be greater than 0")
    for name, budget in [("[budgets]", config.budgets.default), *config.budgets.tools.items()]:
        if budget.samples < 1:
            raise ConfigError(f"{source} {name} samples must be at least 1")
    if config.lint.description_min > config.lint.description_max:
        raise ConfigError(f"{source} [lint] description_min is larger than description_max")
    return config


def _table(value: Any, where: str, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where} must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ConfigError(f"unknown key {unknown[0]!r} in {where}; allowed: {', '.join(sorted(allowed))}")
    return dict(value)


def _dataclass(cls: type[Any], value: Any, where: str) -> Any:
    names = {f.name: f for f in fields(cls)}
    table = _table(value, where, set(names))
    kwargs: dict[str, Any] = {}
    for key, raw in table.items():
        default = getattr(cls(), key)
        kwargs[key] = _coerce(raw, default, f"{where} {key}")
    return cls(**kwargs)


def _coerce(raw: Any, default: Any, where: str) -> Any:
    if isinstance(default, bool):
        if not isinstance(raw, bool):
            raise ConfigError(f"{where} must be true or false")
        return raw
    if isinstance(default, int):
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise ConfigError(f"{where} must be a non-negative integer")
        return raw
    if isinstance(default, float):
        if isinstance(raw, bool) or not isinstance(raw, int | float) or raw < 0:
            raise ConfigError(f"{where} must be a non-negative number")
        return float(raw)
    if isinstance(default, list):
        if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
            raise ConfigError(f"{where} must be a list of strings")
        return list(raw)
    return raw


def _server(value: Any, where: str) -> ServerSettings:
    table = _table(value, where, {"command", "url", "headers", "env", "cwd", "inherit_env"})
    command = table.get("command")
    if isinstance(command, str):
        command = shlex.split(command)
    if command is not None and (
        not isinstance(command, list) or not all(isinstance(c, str) for c in command)
    ):
        raise ConfigError(f"{where} command must be a string or a list of strings")
    if command is not None and not command:
        raise ConfigError(f"{where} command is empty")
    url = table.get("url")
    if url is not None and not isinstance(url, str):
        raise ConfigError(f"{where} url must be a string")
    return ServerSettings(
        command=command,
        url=url,
        headers=_str_map(table.get("headers", {}), f"{where} headers"),
        env=_str_map(table.get("env", {}), f"{where} env"),
        cwd=table.get("cwd"),
        inherit_env=_coerce(table.get("inherit_env", True), True, f"{where} inherit_env"),
    )


def _str_map(value: Any, where: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise ConfigError(f"{where} must map names to strings")
    return dict(value)


def _budgets(value: Any, where: str) -> BudgetSettings:
    table = _table(value, where, {f.name for f in fields(Budget)} | {"tools"})
    per_tool_raw = table.pop("tools", {})
    default = _dataclass(Budget, table, where)
    per_tool: dict[str, Budget] = {}
    for name, raw in _table(per_tool_raw, f"{where}.tools", set(per_tool_raw)).items():
        overrides = _table(raw, f"{where}.tools.{name}", {f.name for f in fields(Budget)})
        merged = {f.name: getattr(default, f.name) for f in fields(Budget)} | overrides
        per_tool[name] = _dataclass(Budget, merged, f"{where}.tools.{name}")
    if not 0 <= default.max_error_rate <= 1:
        raise ConfigError(f"{where} max_error_rate must be between 0 and 1")
    return BudgetSettings(default=default, tools=per_tool)


def _tools(value: Any, where: str) -> dict[str, ToolSettings]:
    table = _table(value, where, set(value) if isinstance(value, Mapping) else set())
    result: dict[str, ToolSettings] = {}
    for name, raw in table.items():
        entry = _table(raw, f"{where}.{name}", {"args", "skip"})
        args = entry.get("args")
        if args is not None and not isinstance(args, Mapping):
            raise ConfigError(f"{where}.{name} args must be a table")
        skip = _coerce(entry.get("skip", False), False, f"{where}.{name} skip")
        result[name] = ToolSettings(args=dict(args) if args is not None else None, skip=skip)
    return result
