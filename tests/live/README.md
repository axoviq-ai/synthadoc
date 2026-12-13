# Synthadoc Live Tests

Manual integration tests that run against a live server and LLM.  Not run by CI.

## Test suites

| File | What it tests | Checks |
|---|---|---|
| `live_cli_test.py` | 44 CLI commands via `python -m synthadoc` | 59 |
| `live_mcp_test.py` | 12 MCP tools via SSE transport | ~30 |
| `live_plugin_test.py` | 37 REST API endpoints used by the Obsidian plugin | ~40 |
| `test_adversarial_gate_live.py` | Gate demotion + cycle prevention (v1.3.0) | 2 |
| `test_contradiction_resolver_live.py` | Interactive contradiction resolver workflow (v1.3.0) | varies |
| `test_citation_faithfulness_live.py` | Faithfulness audit: dry-run cost, LLM verdicts, cache write + invalidation (v1.3.1) | 4 |

## Prerequisites

1. **Python** — the command name differs by platform:

   | Platform | Command | One-time fix to use `python` everywhere |
   |---|---|---|
   | **Windows** | `python` | _(already works)_ |
   | **macOS** | `python3` | Add `alias python=python3` to `~/.zshrc`, then `source ~/.zshrc` |
   | **Linux** | `python3` | `sudo apt install python-is-python3` (Debian/Ubuntu) |

   All examples below use `python` — apply the one-time fix above on macOS/Linux
   and every example will work as written.

2. **Wiki installed**
   ```
   synthadoc install history-of-computing
   ```

3. **Server running** (the server needs the LLM API key, not the test client)
   ```
   synthadoc serve -w history-of-computing
   ```

4. **MCP client library** — required only for the MCP suite (`live_mcp_test.py`)
   ```
   pip install mcp
   ```

## Run all suites together

The simplest invocation uses whichever wiki is set as your default
(`synthadoc use`).  No flags required:

```
python -X utf8 tests/live/run_all.py
```

The default wiki is whatever you have set with `synthadoc use` (falls back
to `history-of-computing` if nothing is configured).  The default port is
7070.  Override with `--wiki` / `-w` and `--url` — but **the wiki name must
match what the running server is actually serving**.  The runner validates
this at startup and exits with a clear error if they don't match.

```
# Server on a non-default port
python -X utf8 tests/live/run_all.py --url http://127.0.0.1:7071

# Different wiki (server must be running for that wiki)
python -X utf8 tests/live/run_all.py --wiki my-other-wiki --url http://127.0.0.1:7072
python -X utf8 tests/live/run_all.py -w my-other-wiki --url http://127.0.0.1:7072
```

### One suite only

```
python -X utf8 tests/live/run_all.py --suite cli
python -X utf8 tests/live/run_all.py --suite mcp
python -X utf8 tests/live/run_all.py --suite plugin
python -X utf8 tests/live/run_all.py --suite adversarial_gate
python -X utf8 tests/live/run_all.py --suite contradiction_resolver
python -X utf8 tests/live/run_all.py --suite citation_faithfulness
```

### Two suites, skip one

```
python -X utf8 tests/live/run_all.py --suite cli --suite plugin
```

## Synthadoc home

The unit suite runs with a temporary `SYNTHADOC_HOME`. Live tests do not: they use
your own (`~/.synthadoc` unless `SYNTHADOC_HOME` is set), because the CLI commands
they start must find your installed wikis and their keys.

## Cross-wiki suite and provider selection

`test_cross_wiki_live.py` (`--suite cross_wiki`) is self-contained — it
installs and spins up its own `live-coord`/`live-target` wikis on ports
17070/17071 and tears them down afterward, so no running server is
required first:

```
python -X utf8 tests/live/run_all.py --suite cross_wiki
```

It (and `template_install`) need an LLM but no API key — they use a
coding-tool CLI provider (`claude-code` or `opencode`) instead. Select one
with `--provider`, which sets `SYNTHADOC_LIVE_PROVIDER` for the suite
subprocess and overrides any value already exported in your shell, so the
resolved provider is always exactly what you asked for on the command line:

```
python -X utf8 tests/live/run_all.py --suite cross_wiki --provider opencode
```

Default is `claude-code`. **opencode is not currently verified as
reliable for the cross_wiki suite** — a full run can fail on every
query-based test even with generous timeouts, which looks like one
abnormally slow (or stuck) first call causing every later query on the
same server to queue up behind it and time out too, since
`OpencodeProvider` serializes all opencode calls on a server with a
single process-wide lock that a client-side timeout does not release.
See the comments in `test_cross_wiki_live.py` (`_QUERY_TIMEOUT_BY_PROVIDER`)
and `cross_wiki_query_agent.py` (`_wiki_pick`'s hardcoded 15s LLM-call
timeout, also too short for opencode) before relying on an opencode run.

## Run suites individually

### CLI test

```
python -X utf8 tests/live/live_cli_test.py
python -X utf8 tests/live/live_cli_test.py --help
```

PowerShell / bash — set via environment variable instead of flags:

```powershell
# PowerShell
$env:SYNTHADOC_URL = "http://127.0.0.1:7070/"
python -X utf8 tests/live/live_cli_test.py
```

```bash
# bash
SYNTHADOC_URL=http://127.0.0.1:7070/ python -X utf8 tests/live/live_cli_test.py
```

### MCP test

```
python -X utf8 tests/live/live_mcp_test.py
```

```powershell
# PowerShell
$env:MCP_URL = "http://127.0.0.1:7070/mcp/sse"
python -X utf8 tests/live/live_mcp_test.py
```

```bash
# bash
MCP_URL=http://127.0.0.1:7070/mcp/sse python -X utf8 tests/live/live_mcp_test.py
```

### Plugin REST API test

```
python -X utf8 tests/live/live_plugin_test.py
python -X utf8 tests/live/live_plugin_test.py --help
```

```powershell
# PowerShell
$env:SYNTHADOC_URL = "http://127.0.0.1:7070"
python -X utf8 tests/live/live_plugin_test.py
```

```bash
# bash
SYNTHADOC_URL=http://127.0.0.1:7070 python -X utf8 tests/live/live_plugin_test.py
```

### Citation faithfulness audit test (v1.3.1)

```
pytest tests/live/test_citation_faithfulness_live.py -v -s
```

```powershell
# PowerShell
$env:SYNTHADOC_URL = "http://127.0.0.1:7070"
pytest tests/live/test_citation_faithfulness_live.py -v -s
```

```bash
# bash
SYNTHADOC_URL=http://127.0.0.1:7070 pytest tests/live/test_citation_faithfulness_live.py -v -s
```

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `SYNTHADOC_URL` | `http://127.0.0.1:7070/` | CLI test, plugin test |
| `WIKI_NAME` | wiki set by `synthadoc use`, or `history-of-computing` | CLI test, plugin test |
| `MCP_URL` | `http://127.0.0.1:7070/mcp/sse` | MCP test |
| `SYNTHADOC_LIVE_PROVIDER` | `claude-code` | cross_wiki, template_install |
| `SYNTHADOC_LIVE_TESTS` | unset (must be `1` to run) | cross_wiki — set automatically by `run_all.py` |

CLI flags (`--url`, `--wiki` / `-w`, `--provider`) override environment variables.

## Output format

Each check prints one of:
- `[PASS]` — assertion met
- `[WARN]` — soft quality issue; does not fail the run
- `[FAIL]` — assertion failed; exits non-zero

A results summary is printed at the end of each suite.

## Side effects and rollback

All tests are designed to leave the wiki in its original state:

| Test | Side effect | Rollback |
|---|---|---|
| CLI | `candidates/` — 2 temp pages created | deleted in `finally` block |
| CLI | lifecycle — 1 archived page round-trips | ends back in `archived` state |
| CLI | `ingest` — uses `--analyse-only` | no wiki page written |
| CLI | `schedule` — temp entry added | removed after test |
| Plugin | `candidates/` — 2 temp pages created | deleted in `finally` block |
| Plugin | lifecycle — 1 archived page round-trips (creates one temporarily if none exist) | ends back in original state |
| Plugin | staging policy — changed to `off` | restored before test ends |
| MCP | `synthadoc_write_page` — content modified | original content restored |
| MCP | lifecycle — 1 active page marked stale | restored to `active` |
| Citation faithfulness | `_live-test-faith-audit` page + `_live-test-faith-source.txt` created | archived + deleted in fixture teardown |
| Citation faithfulness | `.synthadoc/faithfulness-cache.json` — entry written for test slug | entry persists but test slug is archived and removed, so it becomes inactive and is ignored by future stale checks |