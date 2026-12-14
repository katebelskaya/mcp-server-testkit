"""Run mcp-server-testkit against both example servers: `make demo` and the README's results section.

    python examples/run_demo.py --out reports
    python examples/run_demo.py --out reports --update-readme README.md

Writes report.json, report.md and junit.xml per server under --out, plus results.md, and exits 1 unless every
check passes the good server and flags the flawed one.
"""

from __future__ import annotations

import argparse
import os
import platform
import sys
from datetime import date
from pathlib import Path

from mcp_testkit import Status, StdioTarget, SuiteReport, load_config, run_suite_sync
from mcp_testkit.reporting import render_console, write_json, write_junit, write_markdown

HERE = Path(__file__).resolve().parent
SERVERS = {
    "good_server": HERE / "good_server" / "server.py",
    "flawed_server": HERE / "flawed_server" / "server.py",
}
EXPECTED = {"good_server": Status.PASS, "flawed_server": Status.FAIL}
START, END = "<!-- results:start -->", "<!-- results:end -->"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="reports", help="directory for the reports")
    parser.add_argument("--update-readme", metavar="README", help="rewrite the README's results section")
    args = parser.parse_args()
    config = load_config(HERE / "mcp-testkit.toml")
    out = Path(args.out)
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    reports: dict[str, SuiteReport] = {}
    for name, path in SERVERS.items():
        print(f"\n=== {name} ===", flush=True)
        report = run_suite_sync(StdioTarget(command=[sys.executable, str(path)]), config)
        print(render_console(report, color=color))
        write_json(report, out / name / "report.json")
        write_markdown(report, out / name / "report.md")
        write_junit(report, out / name / "junit.xml")
        reports[name] = report

    results = results_markdown(reports)
    (out / "results.md").write_text(results, encoding="utf-8")
    print("\n" + side_by_side(reports))
    if args.update_readme:
        update_readme(Path(args.update_readme), results)
        print(f"updated the results section of {args.update_readme}")

    misses = [
        f"{name}: {result.id} is {result.status.label}, expected {EXPECTED[name].label}"
        for name, report in reports.items()
        for result in report.checks
        if result.status is not EXPECTED[name]
    ]
    if misses:
        print("demo expectations not met:\n  " + "\n  ".join(misses))
        return 1
    total = len(reports["good_server"].checks)
    print(f"demo ok: all {total} checks pass the good server and flag the flawed one")
    return 0


def side_by_side(reports: dict[str, SuiteReport]) -> str:
    names = list(reports)
    lines = [f"{'check':<27} " + " ".join(f"{name:<14}" for name in names)]
    for index, result in enumerate(reports[names[0]].checks):
        statuses = [reports[name].checks[index].status.label for name in names]
        lines.append(f"{result.id:<27} " + " ".join(f"{status:<14}" for status in statuses))
    return "\n".join(lines)


def _machine() -> str:
    system = f"{platform.system()} {platform.machine()}"
    if "microsoft" in platform.release().lower():
        system += " (WSL2)"
    return f"{system}, {os.cpu_count()} CPU threads"


def _cell(text: str, limit: int = 140) -> str:
    text = text.replace("|", "\\|").replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[: limit - 3].rsplit(" ", 1)[0].rstrip(",;:(") + "..."


def results_markdown(reports: dict[str, SuiteReport]) -> str:
    good, flawed = reports["good_server"], reports["flawed_server"]
    lines = [
        f"Local run on {date.today().isoformat()}: the testkit starts both example servers "
        f"and talks to them over stdio. {_machine()}, Python {platform.python_version()}, "
        f"mcp SDK {good.sdk_version}, mcp-testkit {good.tool_version}. Produced by `make results`.",
        "",
        "| Check | good_server | flawed_server | What the flawed server got wrong |",
        "|---|---|---|---|",
    ]
    for index, result in enumerate(good.checks):
        bad = flawed.checks[index]
        problems = bad.problems()
        top = f"`{problems[0].subject}`: {problems[0].message}" if problems else ""
        lines.append(f"| `{result.id}` | {result.status.label} | {bad.status.label} | {_cell(top)} |")
    good_pass = sum(r.status is Status.PASS for r in good.checks)
    flawed_fail = sum(r.status is Status.FAIL for r in flawed.checks)
    lines.append(
        f"| **Total** | **{good_pass} of {len(good.checks)} pass** "
        f"| **{flawed_fail} of {len(flawed.checks)} fail** "
        f"| the flawed server crashed and was restarted {flawed.restarts} times |"
    )
    budget = good.settings["budgets"]
    lines += [
        "",
        f"Budgets: up to {budget['samples']} sequential happy-path calls per tool; p50 at most "
        f"{budget['p50_ms']:.0f} ms, p95 at most {budget['p95_ms']:.0f} ms, error rate at most "
        f"{budget['max_error_rate']:.0%}. Sampling stops early once a budget can no longer be met.",
        "",
        "| Server | Tool | Calls | p50 ms | p95 ms | Error rate | Verdict |",
        "|---|---|---:|---:|---:|---:|---|",
    ]
    for name, report in reports.items():
        for row in report.budgets:
            p50 = f"{row.p50_ms:.1f}" if row.p50_ms is not None else "-"
            p95 = f"{row.p95_ms:.1f}" if row.p95_ms is not None else "-"
            lines.append(
                f"| {name} | `{_cell(row.tool)}` | {row.samples} | {p50} | {p95} | {row.error_rate:.0%} "
                f"| {row.status.label} |"
            )
    lines += [
        "",
        f"Wall time: good_server {good.duration_s:.1f} s, flawed_server {flawed.duration_s:.1f} s "
        "(most of it is starting Python server processes and the deliberately slow tool).",
    ]
    return "\n".join(lines) + "\n"


def update_readme(path: Path, results: str) -> None:
    text = path.read_text(encoding="utf-8")
    if START not in text or END not in text:
        raise SystemExit(f"{path} has no {START} ... {END} section")
    head, rest = text.split(START, 1)
    _, tail = rest.split(END, 1)
    path.write_text(f"{head}{START}\n{results}{END}{tail}", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
