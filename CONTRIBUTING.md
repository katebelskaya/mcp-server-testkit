# Contributing to mcp-server-testkit

Contributions are welcome. This guide covers setup, the everyday commands, the conventions the code follows and the
test gate every change has to pass. [SPEC.md](SPEC.md) is the contract: read the part you are changing before you
change it.

## Setup

- Python 3.11 or newer. Development happens on 3.12 with [uv](https://docs.astral.sh/uv/).
- `uv sync` creates `.venv` with the package (editable) and the dev tools.
- The tests and the demo need no keys, accounts or network access: the example servers run locally over stdio and
  Streamable HTTP. `make action-smoke` is the one exception, because it installs the package from source with pip.

## Commands

| Command | What it does |
|---|---|
| `make lint` | ruff check and format check, plus schema validation of the CI workflow and `action.yml` |
| `make format` | apply ruff formatting and safe fixes |
| `make typecheck` | `mypy --strict` on `src/mcp_testkit` |
| `make test` | the whole pytest suite: unit and acceptance tests |
| `make test-unit` | unit tests only: no server processes, a few seconds |
| `make demo` | run the testkit against both example servers and write reports to `reports/` |
| `make results` | the demo, then refresh the results section of `README.md` |
| `make action-smoke` | run the GitHub Action's script (`action/run.sh`) locally, install step included |
| `make ci` | everything `.github/workflows/ci.yml` runs |

A single test: `uv run pytest tests/unit/test_argsynth.py -k enum`. The CLI by hand:
`uv run mcp-testkit run --config examples/mcp-testkit.toml -- python examples/good_server/server.py`.

## Layout

```
src/mcp_testkit/
  model.py          Status, Finding, CheckResult, BudgetRow, SuiteReport (exit codes)
  config.py         TOML settings with strict keys; per-tool budgets and arguments
  connection.py     SDK transport and ClientSession on our own JSONRPCDispatcher; ServerLink restarts a dead
                    stdio server and keeps a warm spare
  inventory.py      raw tools, resources and prompts listings, with pagination checks
  calls.py          classifies one tools/call answer (result, tool error, RPC error, timeout, closed, invalid)
  schemas.py        JSON Schema helpers: dialect, validity, instance errors, local $refs
  argsynth.py       happy-path arguments from the config or the schema; robustness probe values
  stats.py          percentiles and the early-stop rules of budget sampling
  checks/           one module per category; each check registers itself with @check("<category>.<name>", ...)
  runner.py         orders the checks and shares the connection and the cached happy-path calls
  reporting/        console, JSON (with report.schema.json), Markdown, JUnit XML
  cli.py            mcp-testkit run and list-checks
  pytest_plugin.py  the pytest11 plugin: mcp_check and mcp_report fixtures
examples/           good_server, flawed_server, mcp-testkit.toml, run_demo.py
action.yml          the composite action; its shell steps are in action/run.sh
scripts/            action_smoke.py runs action/run.sh locally
tests/unit/         pure functions, no processes
tests/acceptance/   AT-1 to AT-7 from SPEC.md, against the example servers
```

## Conventions

- **Spec before code.** A change in behavior edits `SPEC.md`, then the acceptance test, then the code.
- **A new check needs three things**: its rule in `SPEC.md` section 3, a planted flaw in `examples/flawed_server`
  marked with a `# FLAW (<check id>)` comment and listed in `SPEC.md` section 6, and good-server behavior that
  passes it. The acceptance tests are parametrized over the check registry, so a check without both sides fails
  the suite.
- **Every request carries a deadline.** A missing answer is a finding, never a hung test run.
- **Destructive tools stay untouched.** Never call a tool annotated `destructiveHint: true` unless the user opted
  in with `allow_destructive`.
- **Findings speak plainly.** A finding opens with its subject (`tool:save_note: ...`), says what a client would
  trip over, and quotes the server's own words where it can.
- **Dependencies stay few.** At runtime: `mcp`, `anyio`, `httpx2`, `jsonschema` and `python-dotenv`.
- **Types everywhere.** `mypy --strict` passes on `src/`.
- **Comments say why.** The code already says what it does.
- **Source stays readable.** Unusual characters (bidi controls, zero-width characters) are built from code points,
  never typed as literals.
- **Commits are small** and say what changed and why, in the imperative.

## Test gate

Every change passes this before it is committed:

```
make lint && make test
```

Changes to checks, reports or the example servers also run `make demo`, and `make results` when the README table
would change. CI runs the same targets on Python 3.11, 3.12 and 3.14, then runs the action itself against both
example servers.

## Reporting a problem

Open an issue with the command you ran, the JSON report (`--json report.json`), and the server's SDK and version.
For a false positive, say which check and why the server's behavior is correct, with a pointer to the MCP
specification if you have one.
