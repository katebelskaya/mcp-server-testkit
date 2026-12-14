"""The `mcp-testkit` command line: `run` and `list-checks` (SPEC.md section 4.1)."""

from __future__ import annotations

import argparse
import os
import shlex
import string
import sys
from collections.abc import Sequence
from pathlib import Path

from dotenv import load_dotenv

from mcp_testkit._version import __version__
from mcp_testkit.checks import UnknownCheck, registry, select
from mcp_testkit.config import Config, ConfigError, find_config, load_config
from mcp_testkit.connection import HttpTarget, StdioTarget, Target
from mcp_testkit.model import CheckResult
from mcp_testkit.reporting import (
    render_console,
    render_result_line,
    write_json,
    write_junit,
    write_markdown,
)
from mcp_testkit.runner import run_suite_sync

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


class UsageError(Exception):
    pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-testkit",
        description="Conformance, schema-lint, robustness and latency-budget tests for an MCP server.",
        epilog="Example: mcp-testkit run --json report.json -- python my_server.py",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser(
        "run",
        help="test a server",
        description="Test a server. Give the stdio command after `--`, with --stdio, or with --url for HTTP.",
    )
    run.add_argument("--config", help="TOML config file (default: ./mcp-testkit.toml or [tool.mcp-testkit])")
    run.add_argument("--stdio", metavar="CMD", help="server command line, shell-quoted")
    run.add_argument("--url", help="Streamable HTTP endpoint of a running server")
    run.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="'NAME: VALUE'",
        help="HTTP header; ${VAR} is expanded",
    )
    run.add_argument(
        "--checks", help="comma-separated check ids or globs, such as 'protocol.*,schema.naming'"
    )
    run.add_argument("--json", metavar="PATH", help="write the JSON report")
    run.add_argument("--markdown", metavar="PATH", help="write the Markdown report")
    run.add_argument("--junit", metavar="PATH", help="write the JUnit XML report")
    run.add_argument(
        "--fail-on", choices=["fail", "warn"], default="fail", help="exit 1 on fail (default) or warn"
    )
    run.add_argument(
        "--allow-destructive", action="store_true", help="also call tools annotated destructiveHint"
    )
    run.add_argument("--samples", type=int, help="calls per tool for the budgets (default 20)")
    run.add_argument("--quiet", action="store_true", help="print only the totals line")
    run.add_argument("--no-color", action="store_true", help="no ANSI colors (also when NO_COLOR is set)")

    listing = commands.add_parser("list-checks", help="list every check")
    listing.add_argument("--markdown", action="store_true", help="print a Markdown table")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    command_tail: list[str] | None = None
    if "--" in args_list:
        cut = args_list.index("--")
        command_tail, args_list = args_list[cut + 1 :], args_list[:cut]
    parser = build_parser()
    try:
        args = parser.parse_args(args_list)
    except SystemExit as exit_:
        return EXIT_OK if exit_.code in (0, None) else EXIT_USAGE
    if args.command == "list-checks":
        return _list_checks(markdown=args.markdown)
    try:
        return _run(args, command_tail)
    except (UsageError, ConfigError, UnknownCheck) as exc:
        print(f"mcp-testkit: {exc}", file=sys.stderr)
        return EXIT_USAGE


def _list_checks(*, markdown: bool) -> int:
    specs = registry()
    if markdown:
        print("| Check | What it verifies |\n|---|---|")
        for spec in specs:
            print(f"| `{spec.id}` | {spec.description} |")
    else:
        for spec in specs:
            print(f"{spec.id:<27} {spec.description}")
    return EXIT_OK


def _run(args: argparse.Namespace, command_tail: list[str] | None) -> int:
    if Path(".env").is_file():
        load_dotenv(".env", override=False)
    config = _load_config(args.config)
    checks = [c for c in args.checks.split(",") if c.strip()] if args.checks else None
    if args.samples is not None and args.samples < 1:
        raise UsageError("--samples must be at least 1")
    config = config.with_overrides(
        checks=checks, allow_destructive=True if args.allow_destructive else None, samples=args.samples
    )
    select(config.run.checks)  # fail fast on a pattern that matches nothing, before starting the server
    target = _target(args, command_tail, config)
    color = _color(args.no_color)

    def progress(result: CheckResult) -> None:
        if not args.quiet:
            print(render_result_line(result, color=color), flush=True)

    if not args.quiet:
        print(f"mcp-testkit {__version__}: testing {_describe(target)}", flush=True)
    report = run_suite_sync(target, config, on_result=progress)
    print(render_console(report, color=color, verbose=not args.quiet, header=False))
    if args.json:
        write_json(report, args.json)
    if args.markdown:
        write_markdown(report, args.markdown)
    if args.junit:
        write_junit(report, args.junit)
    return report.exit_code(args.fail_on)


def _load_config(path: str | None) -> Config:
    if path:
        return load_config(path)
    found = find_config(Path.cwd())
    return load_config(found) if found else Config()


def _target(args: argparse.Namespace, command_tail: list[str] | None, config: Config) -> Target:
    given = [
        name for name, value in (("--", command_tail), ("--stdio", args.stdio), ("--url", args.url)) if value
    ]
    if len(given) > 1:
        raise UsageError(f"give the server one way only, not {' and '.join(given)}")
    if command_tail is not None and not command_tail:
        raise UsageError("nothing after `--`: give the server command there")
    command: list[str] | None = command_tail or (shlex.split(args.stdio) if args.stdio else None)
    url: str | None = args.url
    server = config.server
    if command is None and url is None:
        command, url = server.command, server.url
    if command:
        return StdioTarget(command=command, env=server.env, cwd=server.cwd, inherit_env=server.inherit_env)
    if url:
        headers = dict(server.headers)
        for raw in args.header:
            name, sep, value = raw.partition(":")
            if not sep or not name.strip():
                raise UsageError(f"--header needs 'Name: value', got {raw!r}")
            headers[name.strip()] = value.strip()
        expanded = {k: string.Template(v).safe_substitute(os.environ) for k, v in headers.items()}
        return HttpTarget(url=url, headers=expanded)
    raise UsageError("no server given: put its command after `--`, or use --stdio, --url or a config file")


def _describe(target: Target) -> str:
    if isinstance(target, StdioTarget):
        return f"stdio server `{shlex.join(target.command)}`"
    return f"HTTP server {target.url}"


def _color(disabled: bool) -> bool:
    return not disabled and "NO_COLOR" not in os.environ and sys.stdout.isatty()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
