# mcp-server-testkit: specification

Status: v0.1. This file is the contract. Code, tests and docs follow it; a change in behavior starts here.

## 1. Scope

`mcp-server-testkit` tests an MCP server from the outside, the way a client sees it. It starts the server (stdio) or
connects to it (Streamable HTTP), drives it with the official MCP Python SDK, and reports what a client would trip over:

- **protocol**: the handshake, listings, calls and error paths behave as the MCP specification says;
- **schema lint**: tool definitions are valid, complete and usable by an LLM;
- **robustness**: bad input gets a proper error, never a crash or a hang;
- **budgets**: per-tool latency (p50, p95) and error rate stay within thresholds.

It ships four ways: a Python package (`mcp_testkit`), a CLI (`mcp-testkit`), a pytest plugin, and a GitHub composite
action (`action.yml`).

Out of scope for v0.1: the 2026-07-28 stateless request envelope as a test mode (the handshake check already reports
whether the server answers `server/discover`), the deprecated HTTP+SSE transport, OAuth flows, and server-to-client
features (sampling, elicitation, roots).

### Protocol baseline

- MCP Python SDK `mcp` 2.3.x. The client offers the newest handshake revision the SDK knows, `2025-11-25`, and
  accepts any revision the SDK can negotiate.
- JSON Schema: a schema without `$schema` is read as draft 2020-12, the MCP default.
- Tool names follow SEP-986 (MCP 2025-11-25, "Tool names"): 1 to 128 characters from `A-Z a-z 0-9 _ - .`.

## 2. Vocabulary

- **Target**: how to reach the server. `stdio` (a command line the testkit starts) or `http` (a Streamable HTTP URL).
- **Check**: one named test with one status. IDs are `<category>.<name>`.
- **Finding**: one observation inside a check, with a severity, a subject (`tool:<name>`, `prompt:<name>`,
  `resource:<uri>`, `server`) and a message.
- **Severity / status**: `pass`, `info`, `warn`, `fail`, `skip`, `error`. A check's status is the worst severity of
  its findings (`info` counts as `pass`). `skip` means the check does not apply (the server does not offer the
  feature); `error` means the testkit itself could not run the check.
- **Callable tool**: a listed tool the testkit is allowed to call. Tools annotated `destructiveHint: true` (and not
  `readOnlyHint: true`) are not called unless `allow_destructive` is set; tools with `skip = true` in the config are
  not called. Skipped tools appear as `info` findings.
- **Happy-path arguments** for a tool, in this order of preference: `args` from the config; values built from the
  schema's `examples`, `default`, `const` or `enum`; values synthesized from the declared types and constraints. The
  result is validated against the tool's `inputSchema`; if no valid instance can be built, the tool is not called
  and a `warn` finding says which arguments to add to the config.

## 3. Checks

19 checks in four categories. Each one must flag `examples/flawed_server` and pass `examples/good_server` (§7).

### 3.1 Protocol

| ID | What it verifies | fail | warn |
|---|---|---|---|
| `protocol.initialize` | Handshake and capabilities | handshake error or timeout; empty `serverInfo.name`; an advertised capability whose method answers `-32601` (tools → `tools/list`, resources → `resources/list`, prompts → `prompts/list`, completions → `completion/complete`, logging → `logging/setLevel`); `ping` fails | empty `serverInfo.version`; `tools/list`, `resources/list` or `prompts/list` answers although the capability is not advertised |
| `protocol.tools` | `tools/list` and one `tools/call` per callable tool | listing error; pagination repeats a cursor or exceeds 100 pages; a call times out, closes the connection, or returns something that is not a valid `CallToolResult`; `isError: true` for configured or example arguments; `outputSchema` declared but `structuredContent` missing or invalid | `isError: true` for synthesized arguments; empty content; no tools although `tools` is advertised |
| `protocol.resources` | `resources/list` and `resources/read` | listing error; a listed resource (up to 20) cannot be read, returns no contents, or returns contents for another URI or invalid base64 | reading an unknown URI returns contents instead of an error |
| `protocol.prompts` | `prompts/list` and `prompts/get` | listing error; a listed prompt (up to 20) fails with its required arguments filled, or returns no messages | getting an unknown prompt name succeeds |
| `protocol.unknown-tool` | Calling a tool that does not exist | the call succeeds (`isError` false), times out, or the server crashes | a JSON-RPC error other than `-32602` |
| `protocol.timeout` | Timeout and cancellation handling | while the slowest tool call is in flight, `ping` misses the ping deadline; after the client abandons a call (deadline a quarter of its observed latency, then `notifications/cancelled`), `ping` misses the deadline, the connection dies, or a follow-up call fails | none |
| `protocol.stdout-hygiene` | stdio servers write only JSON-RPC to stdout (whole run, across restarts) | any other line on stdout | none |

`protocol.initialize` also reports, as `info`, the negotiated revision, the capabilities, and whether a fresh
connection answers `server/discover` (the 2026-07-28 stateless revision). Accepted answers to an unknown tool: a
JSON-RPC error `-32602`, or a `CallToolResult` with `isError: true`. `protocol.resources` and `protocol.prompts` are
`skip` when the capability is not advertised; `protocol.stdout-hygiene` is `skip` for HTTP targets.

### 3.2 Schema lint

Static checks on the listed definitions. No tool is called.

| ID | fail | warn |
|---|---|---|
| `schema.json-schema` | `inputSchema` is not an object, is not valid JSON Schema (its `$schema` dialect, else 2020-12), lacks `type: "object"` at the root, or has a local `$ref` that does not resolve; the same for `outputSchema` when present | none |
| `schema.required` | a tool definition does not validate against the MCP `Tool` type (for example, no `name` or no `inputSchema`); a name in `required` is not defined in `properties`; `required` lists a name twice | none |
| `schema.descriptions` | a tool has no description | a tool description is shorter than `description_min` (20) or longer than `description_max` (1024) characters; a top-level parameter, prompt or prompt argument has no description; a description contains invisible or control characters |
| `schema.naming` | a tool name breaks SEP-986 | a name outside the portable subset `^[A-Za-z0-9_-]{1,64}$` (dots and long names are valid MCP but some LLM tool-calling APIs reject them); tool names mix naming styles (snake_case, camelCase, kebab-case, dotted) |
| `schema.duplicates` | two tools, two prompts or two resources share a name or URI | two tool names differ only by case |

### 3.3 Robustness

Each probe is one `tools/call` to a callable tool, followed by a liveness `ping`.

| ID | Probes per tool |
|---|---|
| `robustness.malformed-args` | each top-level parameter replaced by a value of another JSON type; `arguments` sent as an array; one call per server without `name` |
| `robustness.missing-args` | each required parameter omitted; `arguments` omitted |
| `robustness.oversized` | a 1 MiB string (configurable) in each string parameter |
| `robustness.unicode` | three strings in each string parameter: bidi controls with zero-width characters, emoji ZWJ sequences with astral-plane letters, combining marks with mixed scripts |
| `robustness.null-bytes` | `"\u0000"` and `"before\u0000after"` in each string parameter |

Rules for every probe:
- **fail**: no answer within the call timeout; the connection closes (the server crashed); the answer is neither a
  JSON-RPC error nor a valid `CallToolResult`; the liveness `ping` fails after the answer.
- **warn**: invalid input accepted (`isError` false) in `malformed-args` and `missing-args`; the answer leaks a stack
  trace (`Traceback (most recent call last)` or `File "...", line N`).
- A valid `CallToolResult` that only breaks the tool's own `outputSchema` is left to `protocol.tools` and
  `budgets.error-rate`; here it counts as an accepted call.
- While a probe waits for its answer, a watchdog pings the server after 0.25 s and then every second, so a crash
  shows at once even when the dying process lingers.
- After a crash the testkit restarts a stdio server and skips that tool's remaining probes in the same check, at
  most `max_restarts` (20) times per run. An HTTP server is not restarted.
- `skip` when no callable tool has a parameter the check can probe.

### 3.4 Budgets

Both checks share one sampling run: `samples` (20) sequential happy-path calls per callable tool. The `protocol.tools`
call serves as warm-up and is not counted.

| ID | fail |
|---|---|
| `budgets.latency` | a tool's p50 above `p50_ms` (250) or p95 above `p95_ms` (1000) |
| `budgets.error-rate` | a tool's error rate above `max_error_rate` (0.05); an error is a JSON-RPC error, an `isError` result, an invalid result or a timeout |

Percentiles use linear interpolation between closest ranks (NumPy's default). Sampling of a tool stops early once
its outcome is decided: when enough samples are over the p95 threshold (or erroneous) that no later sample can bring
it back within budget. Thresholds can be set per tool.

## 4. Interfaces

### 4.1 CLI

```
mcp-testkit run [--config FILE] [--stdio CMD | --url URL] [--header 'K: V']... [--checks GLOB[,GLOB]]
                [--json PATH] [--markdown PATH] [--junit PATH] [--fail-on fail|warn]
                [--allow-destructive] [--samples N] [--quiet] [--no-color] [-- CMD ARG...]
mcp-testkit list-checks [--markdown]
mcp-testkit --version
```

- The server command comes from `-- CMD ARG...`, `--stdio "CMD ARG"` (shell-split), or the config.
- Header values expand `${VAR}` from the environment; a `.env` file in the working directory is loaded when present.
- Exit codes: `0` no `fail` or `error` (and no `warn` with `--fail-on warn`); `1` at least one `fail` (or `warn` with
  `--fail-on warn`); `2` usage error, server unreachable, or any check in `error`.

### 4.2 Configuration (`mcp-testkit.toml`, or `[tool.mcp-testkit]` in `pyproject.toml`)

```toml
[server]
command = ["python", "server.py"]      # or a single shell-style string
# url = "http://127.0.0.1:8000/mcp"
# headers = { Authorization = "Bearer ${MCP_TOKEN}" }
env = {}                               # extra environment for the server process
inherit_env = true                     # pass the caller's environment through

[run]
checks = ["*"]
allow_destructive = false
max_restarts = 20

[timeouts]
connect_s = 30.0
call_s = 10.0
ping_s = 0.5

[lint]
description_min = 20
description_max = 1024

[robustness]
oversized_bytes = 1048576

[budgets]
samples = 20
p50_ms = 250
p95_ms = 1000
max_error_rate = 0.05

[budgets.tools.my_slow_tool]
p95_ms = 3000

[tools.my_tool]
args = { city = "Warsaw" }
# skip = true
```

Unknown keys are an error. Command-line flags override the file.

### 4.3 Python API

```python
from mcp_testkit import Config, StdioTarget, HttpTarget, run_suite, run_suite_sync

report = run_suite_sync(StdioTarget(command=["python", "server.py"]), Config())
report.result("protocol.tools").status  # Status.PASS
```

`run_suite` is the async form. `SuiteReport` holds the server identity, one `CheckResult` per check (status, summary,
findings, metrics, duration) and the budget table.

### 4.4 pytest plugin

Registered through the `pytest11` entry point; inert unless a test requests its fixtures.

- Options: `--mcp-server CMD`, `--mcp-url URL`, `--mcp-config FILE`, `--mcp-checks GLOBS`; ini keys `mcp_server`,
  `mcp_url`, `mcp_config`, `mcp_checks`.
- Fixtures: `mcp_target` (override it to build the target in code), `mcp_testkit_config`, `mcp_report` (runs the
  suite once per session), `mcp_check` (parametrized: one test item per selected check).

```python
def test_mcp_server(mcp_check):
    mcp_check.assert_ok()  # fails the item on `fail` or `error`, with the findings as the message
```

### 4.5 GitHub composite action

Inputs: `command`, `url`, `config`, `checks`, `fail-on` (default `fail`), `report-dir` (default
`mcp-testkit-report`), `python` (interpreter used to build the testkit's own virtual environment, default
`python3`). The action installs the testkit into an isolated venv under `$RUNNER_TEMP`, runs it, writes
`report.json`, `report.md` and `junit.xml`, appends the Markdown to the job summary, and sets outputs `status`
(`pass` or `fail`) and `report-dir`. All inputs reach the shell through environment variables, never by template
expansion inside the script. The step logic lives in `action/run.sh` so it can be run locally.

### 4.6 Reports

- **Console**: one line per check (ID, status, summary), the top findings of each non-passing check, the budget
  table, and a totals line.
- **JSON**: `"schema": "mcp-testkit/report/v1"`; validated by `src/mcp_testkit/report.schema.json`.
- **Markdown**: summary table, budget table and findings, for `$GITHUB_STEP_SUMMARY`.
- **JUnit XML**: one `<testcase>` per check; `fail` → `<failure>`, `error` → `<error>`, `skip` → `<skipped>`,
  `warn` → passed with the findings in `<system-out>`.

## 5. Behavior under failure

- Every request carries a deadline. A missing answer is a finding, never a hang of the testkit.
- The connection runs in its own task. When a stdio server dies, the next request reconnects (new process, new
  handshake) and the restart is counted in the report.
- Starting a server process can take seconds, so that cost is overlapped: the `server/discover` side connection
  opens next to the main one, dead processes close in the background, and after a crash one spare process is kept
  warm for the next restart.
- Server stderr is captured per connection; crash findings quote the exception line it ends with.
- A bug in a check becomes `error` for that check only; the run continues.

## 6. Example servers

`examples/good_server` (built on `MCPServer`) is a recipe box: search, scaling, unit conversion, a pantry lookup with
100 ms of simulated I/O, a destructive delete (annotated, so never called), resources and a prompt, all with
descriptions and examples.

`examples/flawed_server` (built on the low-level `Server`) is a notes app with one planted flaw per check:

| Check | Planted flaw |
|---|---|
| `protocol.initialize` | advertises `completions` but has no `completion/complete` handler; empty version |
| `protocol.tools` | `word_stats` returns `structuredContent` that breaks its own `outputSchema` |
| `protocol.resources` | lists `notes://archive`, which cannot be read |
| `protocol.prompts` | `summarize_notes` declares argument `topic` but reads `subject` |
| `protocol.unknown-tool` | unknown names fall through to a success result |
| `protocol.timeout` | `slow_report` blocks the event loop for 1.5 s |
| `protocol.stdout-hygiene` | prints a start-up banner to stdout |
| `schema.json-schema` | `search` declares `"minimum": "1"` (a string) |
| `schema.required` | `save_note` requires `tags`, which is not in `properties` |
| `schema.descriptions` | `word_stats` has no description; `save_note` parameters have none |
| `schema.naming` | a tool named `Fetch Report` |
| `schema.duplicates` | `search` is listed twice |
| `robustness.*` | `save_note` does not validate input and the server runs with `raise_exceptions=True`, so wrong types, missing keys, a body over 64 KiB, non-ASCII titles and NUL bytes all kill the process |
| `budgets.latency` | `slow_report` (1.5 s per call) |
| `budgets.error-rate` | `word_stats` (every result is invalid) |

## 7. Acceptance tests

| ID | Test | Where |
|---|---|---|
| AT-1 | Every check is `pass` against the good server over stdio, with no `warn` | `tests/acceptance/test_checks.py` |
| AT-2 | Every check is `fail` against the flawed server over stdio, and its findings name the planted flaw | `tests/acceptance/test_checks.py` |
| AT-3 | CLI: exit `0` for the good server, `1` for the flawed one, `2` for an unreachable server or bad usage; the JSON report validates against its schema; JUnit has one testcase per check; Markdown has the summary table | `tests/acceptance/test_cli.py` |
| AT-4 | pytest plugin: one item per check, all passing for the good server; failing items for the flawed one | `tests/acceptance/test_pytest_plugin.py` |
| AT-5 | Streamable HTTP: protocol and schema checks pass against the good server served over HTTP | `tests/acceptance/test_http.py` |
| AT-6 | `make demo` runs both servers end to end; its summary matches AT-1 and AT-2 | `examples/run_demo.py` |
| AT-7 | `action/run.sh` produces the three reports and the job summary, with `GITHUB_*` files pointed at a temp dir | `tests/acceptance/test_action.py` |

Unit tests cover the lint rules, argument synthesis, probe generation, percentile math and early stopping, the
report writers and the config loader. The test gate (see `CONTRIBUTING.md`) is `make lint` and `make test`, both
green.
