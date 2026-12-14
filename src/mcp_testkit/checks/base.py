"""The check registry, the per-check recorder and the context every check receives."""

from __future__ import annotations

import fnmatch
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from mcp import types

from mcp_testkit.argsynth import ArgsPlan, happy_arguments
from mcp_testkit.calls import CallVerdict, classify_call
from mcp_testkit.config import Config
from mcp_testkit.connection import ServerLink, Target, WireLog
from mcp_testkit.inventory import Inventory
from mcp_testkit.model import CheckResult, Finding, Status

CATEGORIES = ("protocol", "schema", "robustness", "budgets")


class Recorder:
    """Collects one check's findings; the runner turns them into a CheckResult."""

    def __init__(self) -> None:
        self.findings: list[Finding] = []
        self.metrics: dict[str, Any] = {}
        self.skip_reason: str | None = None
        self.pass_summary: str | None = None

    def fail(self, subject: str, message: str, **details: Any) -> None:
        self.findings.append(Finding(Status.FAIL, subject, message, details))

    def warn(self, subject: str, message: str, **details: Any) -> None:
        self.findings.append(Finding(Status.WARN, subject, message, details))

    def info(self, subject: str, message: str, **details: Any) -> None:
        self.findings.append(Finding(Status.INFO, subject, message, details))

    def skip(self, reason: str) -> None:
        self.skip_reason = reason

    def passed(self, summary: str) -> None:
        self.pass_summary = summary

    def result(self, spec: CheckSpec, duration_s: float) -> CheckResult:
        problems = sorted(
            (f for f in self.findings if f.severity in (Status.WARN, Status.FAIL)),
            key=lambda f: -f.severity.rank,
        )
        if problems:
            status = problems[0].severity
            top = problems[0]
            summary = f"{top.subject}: {top.message}"
            if len(problems) > 1:
                summary += f" (+{len(problems) - 1} more)"
        elif self.skip_reason is not None:
            status, summary = Status.SKIP, self.skip_reason
        else:
            status, summary = Status.PASS, self.pass_summary or "no problems found"
        return CheckResult(
            id=spec.id,
            category=spec.category,
            title=spec.title,
            status=status,
            summary=summary,
            findings=list(self.findings),
            metrics=dict(self.metrics),
            duration_s=duration_s,
        )


@dataclass(frozen=True)
class ToolPlan:
    name: str
    definition: dict[str, Any]
    args: ArgsPlan
    skip_reason: str | None

    @property
    def schema(self) -> Any:
        return self.definition.get("inputSchema")

    @property
    def callable(self) -> bool:
        return self.skip_reason is None and self.args.args is not None

    @property
    def call_args(self) -> dict[str, Any]:
        return dict(self.args.args or {})


@dataclass
class HappyCall:
    plan: ToolPlan
    verdict: CallVerdict

    @property
    def latency_s(self) -> float:
        return self.verdict.reply.elapsed_s


class CheckContext:
    """What a check can see and do: settings, the live server, the listings and cached measurements."""

    def __init__(
        self,
        config: Config,
        target: Target,
        link: ServerLink,
        init: types.InitializeResult,
        inventory: Inventory,
        wire: WireLog,
    ) -> None:
        self.config = config
        self.target = target
        self.link = link
        self.init = init
        self.inventory = inventory
        self.wire = wire
        self.cache: dict[str, Any] = {}
        self._plans: list[ToolPlan] | None = None
        self._happy: dict[str, HappyCall] | None = None

    @property
    def capabilities(self) -> dict[str, Any]:
        caps: dict[str, Any] = self.init.capabilities.model_dump(
            by_alias=True, mode="json", exclude_none=True
        )
        return caps

    @property
    def protocol_version(self) -> str:
        return self.init.protocol_version

    def tool_plans(self) -> list[ToolPlan]:
        """One plan per listed tool name: its happy-path arguments, or why it is not called."""
        if self._plans is None:
            plans: list[ToolPlan] = []
            for definition in self.inventory.unique_tools():
                name = str(definition["name"])
                settings = self.config.tool(name)
                args = happy_arguments(definition.get("inputSchema"), settings.args)
                annotations = definition.get("annotations")
                annotations = annotations if isinstance(annotations, dict) else {}
                skip: str | None = None
                if settings.skip:
                    skip = "not called: skip = true in the config"
                elif (
                    annotations.get("destructiveHint") is True
                    and annotations.get("readOnlyHint") is not True
                    and not self.config.run.allow_destructive
                ):
                    skip = "not called: annotated destructiveHint (set allow_destructive to include it)"
                elif args.args is None:
                    skip = f"not called: {args.problem}"
                plans.append(ToolPlan(name, definition, args, skip))
            self._plans = plans
        return self._plans

    def callable_plans(self) -> list[ToolPlan]:
        return [plan for plan in self.tool_plans() if plan.callable]

    async def happy_calls(self) -> dict[str, HappyCall]:
        """One happy-path call per callable tool, made once per run and shared by the checks that need it."""
        if self._happy is None:
            happy: dict[str, HappyCall] = {}
            for plan in self.callable_plans():
                connection = await self.link.live()
                reply = await connection.request(
                    "tools/call",
                    {"name": plan.name, "arguments": plan.call_args},
                    timeout=self.config.timeouts.call_s,
                )
                happy[plan.name] = HappyCall(
                    plan, classify_call(reply, plan.definition, self.protocol_version)
                )
            self._happy = happy
        return self._happy


CheckFn = Callable[[CheckContext, Recorder], Awaitable[None]]


@dataclass(frozen=True)
class CheckSpec:
    id: str
    title: str
    description: str
    func: CheckFn
    runs_last: bool = False

    @property
    def category(self) -> str:
        return self.id.split(".", 1)[0]


_REGISTRY: dict[str, CheckSpec] = {}


def check(
    check_id: str, title: str, description: str, *, runs_last: bool = False
) -> Callable[[CheckFn], CheckFn]:
    """Register a check under `<category>.<name>`."""

    def decorator(func: CheckFn) -> CheckFn:
        if check_id in _REGISTRY:
            raise ValueError(f"check {check_id!r} is registered twice")
        if check_id.split(".", 1)[0] not in CATEGORIES:
            raise ValueError(f"check {check_id!r} has an unknown category")
        _REGISTRY[check_id] = CheckSpec(check_id, title, description, func, runs_last)
        return func

    return decorator


def registry() -> list[CheckSpec]:
    """Every check, grouped by category in report order."""
    return sorted(_REGISTRY.values(), key=lambda spec: CATEGORIES.index(spec.category))


class UnknownCheck(ValueError):
    """A --checks pattern matches no check."""


def select(patterns: Sequence[str]) -> list[CheckSpec]:
    """Checks matching any of the glob patterns, in registry order. Raises UnknownCheck for a dead pattern."""
    specs = registry()
    wanted: set[str] = set()
    for raw in patterns:
        pattern = raw.strip()
        if not pattern:
            continue
        matched = [spec.id for spec in specs if fnmatch.fnmatchcase(spec.id, pattern)]
        if not matched:
            raise UnknownCheck(f"no check matches {pattern!r}; `mcp-testkit list-checks` shows them all")
        wanted.update(matched)
    if not wanted:
        raise UnknownCheck("no checks selected")
    return [spec for spec in specs if spec.id in wanted]
