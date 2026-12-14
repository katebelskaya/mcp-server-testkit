"""Budgets: p50/p95 latency and error rate per tool, from one shared sampling run (SPEC.md section 3.4)."""

from __future__ import annotations

from mcp_testkit.calls import classify_call
from mcp_testkit.checks.base import CheckContext, Recorder, ToolPlan, check
from mcp_testkit.config import Budget
from mcp_testkit.connection import ServerGone
from mcp_testkit.model import BudgetRow, Status
from mcp_testkit.stats import allowed_errors, percentile, samples_that_settle_p95


async def budget_rows(ctx: CheckContext) -> list[BudgetRow]:
    """Sample every callable tool once per run; both budget checks read the same rows."""
    cached = ctx.cache.get("budgets")
    if cached is not None:
        rows: list[BudgetRow] = cached
        return rows
    await ctx.happy_calls()  # doubles as the warm-up, so a cold start does not skew the samples
    rows = [await _sample(ctx, plan, ctx.config.budgets.for_tool(plan.name)) for plan in ctx.callable_plans()]
    ctx.cache["budgets"] = rows
    return rows


async def _sample(ctx: CheckContext, plan: ToolPlan, budget: Budget) -> BudgetRow:
    latencies: list[float] = []
    errors = 0
    slow = 0
    last_error: str | None = None
    settle = samples_that_settle_p95(budget.samples)
    allowed = allowed_errors(budget.samples, budget.max_error_rate)
    stopped_early = False
    params = {"name": plan.name, "arguments": plan.call_args}
    for index in range(budget.samples):
        try:
            connection = await ctx.link.live()
        except ServerGone as exc:
            last_error = str(exc)
            errors += 1
            break
        reply = await connection.request("tools/call", params, timeout=ctx.config.timeouts.call_s)
        verdict = classify_call(reply, plan.definition, ctx.protocol_version)
        elapsed_ms = reply.elapsed_s * 1000
        latencies.append(elapsed_ms)
        if not verdict.succeeded:
            errors += 1
            last_error = verdict.detail
        if elapsed_ms > budget.p95_ms:
            slow += 1
        if slow >= settle or errors > allowed:
            stopped_early = index + 1 < budget.samples
            break
    count = len(latencies)
    p50 = percentile(latencies, 0.5) if count else None
    p95 = percentile(latencies, 0.95) if count else None
    error_rate = errors / max(count, 1)
    latency_ok = p50 is not None and p95 is not None and p50 <= budget.p50_ms and p95 <= budget.p95_ms
    return BudgetRow(
        tool=plan.name,
        samples=count,
        planned=budget.samples,
        p50_ms=p50,
        p95_ms=p95,
        max_ms=max(latencies) if latencies else None,
        errors=errors,
        error_rate=error_rate,
        p50_budget_ms=budget.p50_ms,
        p95_budget_ms=budget.p95_ms,
        max_error_rate=budget.max_error_rate,
        latency_status=Status.PASS if latency_ok else Status.FAIL,
        error_status=Status.PASS if error_rate <= budget.max_error_rate else Status.FAIL,
        stopped_early=stopped_early,
        last_error=last_error,
    )


def _calls(row: BudgetRow) -> str:
    text = f"{row.samples} calls"
    if row.stopped_early:
        text += f" of {row.planned} planned; sampling stopped once the budget could not be met"
    return text


@check(
    "budgets.latency",
    "Latency budget (p50, p95)",
    "Each tool's p50 and p95 latency over repeated happy-path calls stay within the thresholds.",
)
async def latency(ctx: CheckContext, rec: Recorder) -> None:
    rows = await budget_rows(ctx)
    if not rows:
        rec.skip("no tool can be called")
        return
    for row in rows:
        subject = f"tool:{row.tool}"
        if row.p50_ms is None or row.p95_ms is None:
            rec.fail(subject, f"no call completed ({row.last_error})")
            continue
        if row.p95_ms > row.p95_budget_ms:
            rec.fail(
                subject,
                f"p95 {row.p95_ms:.0f} ms is above the {row.p95_budget_ms:.0f} ms budget ({_calls(row)})",
            )
        if row.p50_ms > row.p50_budget_ms:
            rec.fail(
                subject,
                f"p50 {row.p50_ms:.0f} ms is above the {row.p50_budget_ms:.0f} ms budget ({_calls(row)})",
            )
        rec.info(subject, f"p50 {row.p50_ms:.1f} ms, p95 {row.p95_ms:.1f} ms over {row.samples} calls")
    measured = [row for row in rows if row.p95_ms is not None]
    if measured:
        top = max(measured, key=lambda row: row.p95_ms or 0.0)
        rec.passed(f"{len(rows)} tools within budget; highest p95 {top.p95_ms:.0f} ms ({top.tool})")


@check(
    "budgets.error-rate",
    "Error-rate budget",
    "Each tool's share of failed happy-path calls stays within the threshold.",
)
async def error_rate(ctx: CheckContext, rec: Recorder) -> None:
    rows = await budget_rows(ctx)
    if not rows:
        rec.skip("no tool can be called")
        return
    for row in rows:
        if row.error_rate > row.max_error_rate:
            rec.fail(
                f"tool:{row.tool}",
                f"error rate {row.error_rate:.0%} ({row.errors} of {row.samples} calls) is above the "
                f"{row.max_error_rate:.0%} budget; last error: {row.last_error}",
            )
    worst = max(rows, key=lambda row: row.error_rate)
    rec.passed(f"{len(rows)} tools within budget; highest error rate {worst.error_rate:.0%} ({worst.tool})")
