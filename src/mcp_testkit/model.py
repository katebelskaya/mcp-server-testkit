"""Result types shared by the checks, the runner and the report writers."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any


class Status(enum.Enum):
    """Outcome of a finding or a check. A check's status is the worst severity among its findings."""

    PASS = "pass"
    INFO = "info"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"
    ERROR = "error"

    @property
    def rank(self) -> int:
        return _RANK[self]

    @property
    def label(self) -> str:
        return self.value.upper()


_RANK = {
    Status.PASS: 0,
    Status.INFO: 0,
    Status.SKIP: 0,
    Status.WARN: 1,
    Status.FAIL: 2,
    Status.ERROR: 3,
}


@dataclass(frozen=True)
class Finding:
    """One observation in a check. Subjects: `server`, `tool:<name>`, `prompt:<name>`, `resource:<uri>`."""

    severity: Status
    subject: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def line(self) -> str:
        return f"{self.severity.label:<4} {self.subject}: {self.message}"


@dataclass
class CheckResult:
    id: str
    category: str
    title: str
    status: Status
    summary: str
    findings: list[Finding] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    duration_s: float = 0.0

    def problems(self) -> list[Finding]:
        """Findings at warn level or above, worst on top."""
        return sorted(
            (f for f in self.findings if f.severity.rank >= Status.WARN.rank), key=lambda f: -f.severity.rank
        )

    def describe(self) -> str:
        lines = [f"{self.id}: {self.status.label} - {self.summary}"]
        lines += [f"  {f.line()}" for f in self.findings]
        return "\n".join(lines)

    def assert_ok(self) -> None:
        """Raise AssertionError (with every finding) when the check failed or could not run."""
        if self.status in (Status.FAIL, Status.ERROR):
            raise AssertionError(self.describe())


@dataclass
class BudgetRow:
    """Latency and error figures for one tool, from the shared sampling run."""

    tool: str
    samples: int
    planned: int
    p50_ms: float | None
    p95_ms: float | None
    max_ms: float | None
    errors: int
    error_rate: float
    p50_budget_ms: float
    p95_budget_ms: float
    max_error_rate: float
    latency_status: Status
    error_status: Status
    stopped_early: bool = False
    last_error: str | None = None

    @property
    def status(self) -> Status:
        return max((self.latency_status, self.error_status), key=lambda s: s.rank)


@dataclass
class ServerIdentity:
    name: str | None = None
    version: str | None = None
    title: str | None = None
    protocol_version: str | None = None
    capabilities: dict[str, Any] = field(default_factory=dict)
    instructions: str | None = None


@dataclass
class SuiteReport:
    tool_version: str
    sdk_version: str
    started_at: str
    duration_s: float
    target: dict[str, Any]
    server: ServerIdentity
    checks: list[CheckResult]
    budgets: list[BudgetRow] = field(default_factory=list)
    restarts: int = 0
    connect_error: str | None = None
    settings: dict[str, Any] = field(default_factory=dict)

    def result(self, check_id: str) -> CheckResult:
        for result in self.checks:
            if result.id == check_id:
                return result
        raise KeyError(f"no result for check {check_id!r} in this report")

    def counts(self) -> dict[str, int]:
        counts = {s.value: 0 for s in (Status.PASS, Status.WARN, Status.FAIL, Status.SKIP, Status.ERROR)}
        for result in self.checks:
            key = Status.PASS.value if result.status is Status.INFO else result.status.value
            counts[key] += 1
        return counts

    def exit_code(self, fail_on: str = "fail") -> int:
        """Exit code: 0 clean, 1 on a failed check (or a warning with fail_on="warn"), 2 if it did not run."""
        counts = self.counts()
        if self.connect_error is not None or counts[Status.ERROR.value]:
            return 2
        if counts[Status.FAIL.value]:
            return 1
        if fail_on == "warn" and counts[Status.WARN.value]:
            return 1
        return 0
