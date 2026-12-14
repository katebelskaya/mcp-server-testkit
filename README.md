# mcp-server-testkit

Conformance and robustness tests for anyone shipping an MCP server, as a CLI, a pytest plugin and a GitHub Action.

**The problem.** An MCP server is quick to write and easy to get subtly wrong: a tool without a description, a
schema no client can read, a crash on a NUL byte, a slow tool that freezes every other request. Clients fail in
confusing ways when that happens, and unit tests of the tool functions catch none of it.

`mcp-testkit` starts your server (stdio) or connects to it (Streamable HTTP), drives it with the official MCP Python
SDK, and runs 19 checks in four groups. Each finding names the tool and says what a client would trip over.
Against a reference server with one planted flaw per check, it catches all 19, crashes included.

## What it checks

| Group | What a failure means |
|---|---|
| **Protocol** (7) | The initialize handshake or an advertised capability is broken; `tools/list`, a happy-path `tools/call`, `resources/read` or `prompts/get` fails or returns an invalid result; an unknown tool "succeeds"; the server stops answering `ping` during a call or after a canceled one; a stdio server prints non-JSON-RPC lines to stdout |
| **Schema lint** (5) | An `inputSchema` is not valid JSON Schema (draft 2020-12 unless `$schema` says otherwise); `required` names an undefined property; a tool has no description, or one out of length bounds; a name breaks SEP-986 or will not port to LLM tool-calling APIs; two tools share a name |
| **Robustness** (5) | Wrong JSON types, missing arguments, 1 MiB strings, bidi and zero-width characters, emoji and combining marks, or NUL bytes crash or hang the server instead of getting an error |
| **Budgets** (2) | A tool's p50 or p95 latency, or its error rate, over repeated calls is above the threshold you set |

`mcp-testkit list-checks` prints all 19. [SPEC.md](SPEC.md) has the exact pass, warn and fail rule for each.

Tools annotated `destructiveHint: true` are never called unless you pass `--allow-destructive`. Point the testkit at
a test instance all the same: the robustness checks send deliberately bad input to every other tool.

## Run it

Python 3.11 or newer. Install from a clone:

```bash
uv tool install .            # or: pip install .
mcp-testkit run -- python -m my_server
mcp-testkit run --checks 'protocol.*,schema.*' --json report.json --junit junit.xml -- python server.py
mcp-testkit run --url http://127.0.0.1:8000/mcp --header 'Authorization: Bearer ${MCP_TOKEN}'
```

Exit codes: `0` when no check fails, `1` when one does (`--fail-on warn` counts warnings too), `2` when the server
could not be reached or the command line is wrong. Settings live in `mcp-testkit.toml` or `[tool.mcp-testkit]` in
`pyproject.toml`; unknown keys are rejected:

```toml
[timeouts]
call_s = 10.0       # deadline for every request
ping_s = 0.5        # how fast ping must answer while a call runs

[budgets]
p50_ms = 250
p95_ms = 1000
max_error_rate = 0.05

[budgets.tools.generate_report]
p95_ms = 5000       # a tool that is slow by design

[tools.get_forecast]
args = { city = "Warsaw" }   # happy-path arguments when the schema has no examples
```

### pytest plugin

Installing the package registers the plugin. Add one test:

```python
def test_mcp_server(mcp_check):
    mcp_check.assert_ok()
```

and run `pytest --mcp-server "python -m my_server"`. Each check becomes its own item
(`test_mcp_server[schema.naming]`), so CI shows which one broke. The `mcp_report` fixture holds the whole report;
override the `mcp_target` fixture to build the server target in code.

### GitHub Action

```yaml
- uses: actions/checkout@v7
- run: pip install -e .          # whatever your server needs
- uses: katebelskaya/mcp-server-testkit@main
  with:
    command: python -m my_server
    config: mcp-testkit.toml
```

The action builds the testkit in its own virtual environment, writes `report.json`, `report.md` and `junit.xml`,
adds the Markdown report to the job summary, and sets the `status` output. Its shell logic lives in
`action/run.sh`, so `make action-smoke` runs exactly what a runner runs.

## How it works

```mermaid
flowchart LR
    subgraph entry["Ways in"]
        CLI["mcp-testkit CLI"]
        PLUG["pytest plugin"]
        ACT["GitHub Action<br/>action.yml, action/run.sh"]
    end
    ACT --> CLI
    CLI --> RUN["runner"]
    PLUG --> RUN
    RUN --> CHK["19 checks<br/>protocol, schema lint,<br/>robustness, budgets"]
    CHK --> LINK["ServerLink<br/>restarts after a crash,<br/>keeps a warm spare"]
    LINK --> CONN["Connection task<br/>ClientSession on our own<br/>JSONRPCDispatcher"]
    CONN -- "stdio or Streamable HTTP<br/>(MCP Python SDK)" --> SRV[("MCP server<br/>under test")]
    RUN --> REP["reports<br/>console, JSON, Markdown, JUnit"]
```

- **The SDK does the protocol work.** The handshake, version negotiation and transports come from the official MCP
  Python SDK (2.3, protocol revision 2025-11-25). The testkit sends its requests through the SDK's JSON-RPC
  dispatcher in raw form, so a probe can carry params the typed API would refuse.
- **Every request has a deadline.** A missing answer becomes a finding, never a hung test run. When a deadline
  passes, the SDK sends `notifications/cancelled`, which is what the timeout check builds on.
- **Crashes are expected.** Each connection runs in its own task. When a stdio server dies, the next request gets a
  fresh process and the crash is reported with the exception line the server printed to stderr. After a crash,
  one spare process is kept warm, so later restarts are quick.
- **Arguments come from the schema.** Happy-path calls use the config, else the schema's own `examples`, `default`,
  `const` or `enum`, else values built from the declared types and constraints. Robustness probes start from those
  arguments and break one thing at a time.

## Results

<!-- results:start -->
Local run on 2026-12-12: the testkit starts both example servers and talks to them over stdio. Linux x86_64 (WSL2), 20 CPU threads, Python 3.12.16, mcp SDK 2.3.0, mcp-testkit 0.1.0. Produced by `make results`.

| Check | good_server | flawed_server | What the flawed server got wrong |
|---|---|---|---|
| `protocol.initialize` | PASS | FAIL | `server`: advertises the completions capability, but completion/complete answers -32601 Method not found |
| `protocol.tools` | PASS | FAIL | `tool:word_stats`: the happy-path call returned a broken result: its structuredContent does not match its outputSchema: words: '1' is... |
| `protocol.resources` | PASS | FAIL | `resource:notes://archive`: is listed but cannot be read: JSON-RPC error -32602: Resource not found: notes://archive |
| `protocol.prompts` | PASS | FAIL | `prompt:summarize_notes`: prompts/get failed with its required arguments filled (topic): JSON-RPC error -32602: Missing required... |
| `protocol.unknown-tool` | PASS | FAIL | `server`: calling the unknown tool 'mcp_testkit_no_such_tool' succeeded (isError false, text 'ok'), so a client cannot tell a typo from... |
| `protocol.timeout` | PASS | FAIL | `tool:slow_report`: while slow_report ran (about 1502 ms), ping got no answer within 500 ms: the server stops serving other requests... |
| `protocol.stdout-hygiene` | PASS | FAIL | `server`: wrote 8 line(s) to stdout that are not JSON-RPC, such as 'quick-notes 0.3 ready'; on stdio, stdout is the protocol channel, so... |
| `schema.json-schema` | PASS | FAIL | `tool:search`: inputSchema is not valid JSON Schema (draft 2020-12): '1' is not of type 'number' (at properties/limit/minimum) |
| `schema.required` | PASS | FAIL | `tool:save_note`: inputSchema.required lists 'tags', which is not defined in inputSchema.properties, so a client cannot know its type |
| `schema.descriptions` | PASS | FAIL | `tool:word_stats`: has no description, so a model has only the name to decide when to call it |
| `schema.naming` | PASS | FAIL | `tool:Fetch Report`: the name 'Fetch Report' breaks SEP-986 (1 to 128 characters from A-Z, a-z, 0-9, _, - and .): it contains ' ' |
| `schema.duplicates` | PASS | FAIL | `tool:search`: is listed 2 times; a client keeps one definition and drops the others |
| `robustness.malformed-args` | PASS | FAIL | `tool:save_note`: crash: the server process exited on the probe 'title as integer instead of string'; its stderr ends with... |
| `robustness.missing-args` | PASS | FAIL | `tool:save_note`: crash: the server process exited on the probe 'required 'title' left out'; its stderr ends with "KeyError: 'title'" |
| `robustness.oversized` | PASS | FAIL | `tool:save_note`: crash: the server process exited on the probe 'body as a 1,048,576 byte string'; its stderr ends with 'ValueError... |
| `robustness.unicode` | PASS | FAIL | `tool:save_note`: crash: the server process exited on the probe 'title with bidi controls and zero-width characters'; its stderr ends... |
| `robustness.null-bytes` | PASS | FAIL | `tool:save_note`: crash: the server process exited on the probe 'title with a lone NUL byte'; its stderr ends with 'ValueError: embedded... |
| `budgets.latency` | PASS | FAIL | `tool:slow_report`: p95 1502 ms is above the 1000 ms budget (2 calls of 20 planned; sampling stopped once the budget could not be met) |
| `budgets.error-rate` | PASS | FAIL | `tool:word_stats`: error rate 100% (2 of 2 calls) is above the 5% budget; last error: its structuredContent does not match its... |
| **Total** | **19 of 19 pass** | **19 of 19 fail** | the flawed server crashed and was restarted 5 times |

Budgets: up to 20 sequential happy-path calls per tool; p50 at most 250 ms, p95 at most 1000 ms, error rate at most 5%. Sampling stops early once a budget can no longer be met.

| Server | Tool | Calls | p50 ms | p95 ms | Error rate | Verdict |
|---|---|---:|---:|---:|---:|---|
| good_server | `search_recipes` | 20 | 1.1 | 2.0 | 0% | PASS |
| good_server | `scale_recipe` | 20 | 1.2 | 2.2 | 0% | PASS |
| good_server | `convert_units` | 20 | 1.0 | 1.5 | 0% | PASS |
| good_server | `check_pantry` | 20 | 102.5 | 103.1 | 0% | PASS |
| flawed_server | `save_note` | 20 | 0.9 | 1.3 | 0% | PASS |
| flawed_server | `word_stats` | 2 | 0.8 | 0.9 | 100% | FAIL |
| flawed_server | `search` | 20 | 1.0 | 1.6 | 0% | PASS |
| flawed_server | `Fetch Report` | 20 | 0.8 | 1.0 | 0% | PASS |
| flawed_server | `slow_report` | 2 | 1501.9 | 1502.2 | 0% | FAIL |

Wall time: good_server 3.2 s, flawed_server 11.0 s (most of it is starting Python server processes and the deliberately slow tool).
<!-- results:end -->

## How it is evaluated

The two example servers are the test oracle. `examples/good_server` (a recipe box on the SDK's `MCPServer`) must
pass every check with no warnings. `examples/flawed_server` (a notes app on the low-level `Server`) carries one
planted flaw per check, each marked `# FLAW (<check id>)` and listed in [SPEC.md](SPEC.md) section 6, and must fail
every check with a finding that names that flaw. The acceptance tests are parametrized over the check registry, so
a new check cannot land without a flaw that triggers it and a server that passes it.

| Test | What it proves |
|---|---|
| AT-1, AT-2 | each of the 19 checks passes the good server and flags the flawed one, naming the planted flaw |
| AT-3 | CLI exit codes 0, 1 and 2; the JSON report validates against `report.schema.json`; JUnit and Markdown are complete |
| AT-4 | the pytest plugin turns each check into an item, from options or ini settings |
| AT-5 | the suite runs over Streamable HTTP, and an unreachable URL is an error rather than a hang |
| AT-6 | `make demo` runs both servers end to end |
| AT-7 | the action's script writes the reports, the job summary and its outputs |

Unit tests cover the lint rules on hand-made definitions, argument synthesis and probes, percentiles and the
early-stop rule, call classification, the report writers and the config loader. CI runs ruff, `mypy --strict`,
schema validation of the workflow and `action.yml`, the tests on Python 3.11, 3.12 and 3.14, the demo, and the
action itself against both example servers.

## Roadmap

- A PyPI package and tagged releases of the action.
- A baseline mode that diffs reports between commits, and SARIF output for code scanning.
- Property-based fuzzing generated from each tool's schema, next to the fixed probes.
- Concurrent load profiles for the budgets, and the 2026-07-28 stateless revision as a test mode.
- OAuth, and the server-to-client features: sampling, elicitation and roots.

## Development

`SPEC.md` is the contract and [CONTRIBUTING.md](CONTRIBUTING.md) the working rules. `make lint`,
`make typecheck`, `make test`, `make demo`, `make results` and `make action-smoke` run locally exactly what CI
runs. No keys or accounts are needed: see `.env.example` and [DATA.md](DATA.md).

## License

Apache-2.0, see [LICENSE](LICENSE).
