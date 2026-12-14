# Data

This repository uses no external dataset. Everything the tests and the demo touch is written in the repository or
generated in code.

| Data | Where | Source | License |
|---|---|---|---|
| Four recipes and a pantry list | `examples/good_server/server.py` | synthetic, written for this repository | Apache-2.0, like the code |
| Three short notes | `examples/flawed_server/server.py` | synthetic, written for this repository | Apache-2.0 |
| Robustness probe values: unicode samples, NUL bytes, 1 MiB strings, wrong JSON types | `src/mcp_testkit/argsynth.py` | generated in code | Apache-2.0 |
| Report and config fixtures | `tests/` | generated in code | Apache-2.0 |

The testkit sends nothing anywhere except to the server under test. Reports stay where you write them.
