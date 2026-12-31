# Development

Contributor notes — setting up, testing, releasing, and the patterns we
expect new tools to follow.

## Setup

```bash
cd /path/to/millennium-dawn-mcp
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
pre-commit install
```

`pip install -e .` exposes the `md-mcp` console script and lets you edit
`src/md_mcp/` without reinstalling. The `[dev]` extras pull `pytest`,
`pytest-xdist`, `coverage`, `diff-cover`, `ruff`, `mypy`, and `pre-commit`.
The wrapped validators are stdlib-only; no extra deps needed for validator work.

A fresh git worktree has no `.venv`. `uv run pytest` (or `mypy`) then falls
back to whatever the ambient interpreter provides. On a machine with a stale
editable install or `.pth` pointing at the main checkout, tests collect from
the worktree but import the main checkout's `md_mcp`. Edits appear to have no
effect, or new modules raise `ModuleNotFoundError`.

After creating a worktree, run this before any `uv run` command:

```bash
uv sync --extra dev
```

## Running tests

```bash
pytest -q                            # unit suite, about 20 s, no checkout needed
pytest -q -n auto                    # parallelised
pytest -m integration                # requires MD_MOD_ROOT (real mod)
pytest tests/test_focus_graph.py -v  # focused
```

CI has two coverage gates, both at 85%: total coverage of `src`, and coverage
of the lines a PR changes. To check both for the current branch:

```bash
coverage run -m pytest -q -n auto
coverage combine -q
coverage report --fail-under=85
coverage xml
diff-cover coverage.xml --compare-branch=origin/main --fail-under=85
```

Markers are defined in [`pyproject.toml`](../pyproject.toml)
(`--strict-markers` is on, so typos fail loudly):

- `integration` — needs `MD_MOD_ROOT` or `--md-mod-root` for a single run.
- `differential` — needs a built TypeScript parser. See [Parser comparison](#parser-comparison).

`tests/conftest.py` provides the fixtures:

- **`fake_mod_root`** — minimal mod tree under `tmp_path`: `descriptor.mod` and
  one file each of focuses, loc, events, decisions, ideas, sprites, tags,
  characters, traits, and scripted effects and triggers. Use for fast unit tests.
- **`shared_fake_mod_root`** — the same tree built once per module. Only for
  tests that never write to it.
- **`cache_dir`** — an empty cache path under `tmp_path`.
- **`real_mod_root`** — uses `--md-mod-root` or `MD_MOD_ROOT`. An invalid explicit path
  fails the test. An unset or invalid environment path skips it.
  Use for integration tests that need realistic content volume.
- An autouse fixture clears the process-wide AST cache around every test.
- An autouse fixture sets `MD_MCP_SERIAL_PARSE=1`, so index builds run
  in-process. The pool forks, and a pytest-xdist worker is already
  multi-threaded, so a pooled build there warns and can deadlock the child. A
  test of the pooled path deletes the variable with `monkeypatch.delenv`.
  Integration tests are exempt and keep the pool: they index the real mod, and
  `tests/test_perf.py` budgets the pooled cold build.

Helpers that more than one test module uses live in `tests/support/`: mod
roots, settings, and git repos in `mod.py`, index state helpers in
`indexes.py`, and planted stand-ins for upstream `tools/` in `upstream.py`.
Put a helper there once a second module needs it. Test modules do not import
from each other.

Tests that construct a server must close its bounded worker pool during fixture
teardown (`server._md_blocking_tools.close()`). This prevents worker threads
from surviving into later tests that fork processes.

## Repo conventions

- **No `Co-Authored-By` lines** in commits (per workspace `AGENTS.md`).
- **Imperative subject** for commit messages; body explains *why*.
- **No `--no-verify`** unless explicitly required. Diagnose hook failures
  rather than skipping.
- **Don't edit `Hearts of Iron IV/`** — it's a read-only symlink to the
  vanilla install (workspace rule).
- **Don't edit non-English `.yml`** files — Paratranz manages them
  (Millennium-Dawn rule, but it's worth respecting in tests/fixtures too).

## Adding a new tool

1. **Implementation location** (never directly in `server.py`):
   - Pure queries → `src/md_mcp/analysis/<name>.py`
   - Wraps a `Millennium-Dawn/tools/` script → `src/md_mcp/tools/<name>_tools.py`
   - Index-only lookup → `src/md_mcp/tools/resolver_tools.py`
2. **Defaults**:
   - Counts + sample, not full list.
   - `limit=100`–`200`, `offset=0`.
   - `detail="summary"` if the response has natural tiering.
3. **Always**:
   - `enforce_budget(result, heavy_keys=("most-likely-too-big-first",))` on
     every list-returning return path.
   - `ok: True | False` discriminator.
   - On error, include the target (id/key/path) so the agent can correlate.
4. **Register** in `server.py` with `@mcp.tool()`. The one-line description
   shows up in the agent's prompt **every turn** — make it count. Mention the
   important knobs (`detail`, `limit`, mode flags).
5. **Test** under `tests/test_<name>.py`:
   - Happy path with small input.
   - One truncation/budget case.
   - One error case (missing id, malformed input).

   Then add the tool to both tables in `tests/test_server.py`. A tool missing
   from either fails the suite.

   - `TOOL_SIGNATURES` lists every tool's agent-facing parameters and
     defaults, and `test_tool_signatures` compares it with the live server.
     Arguments the server supplies itself (settings, indexes) are not in the
     table: mypy checks them in the wrappers `server.py` writes out, and for a
     tool bound with `_bind_tool` a change to them shifts the parameters left
     in the table.
   - `TOOL_CALLS` holds one call per tool against the fake mod and the fields
     its payload must carry. Pick fields that show the arguments arrived. If
     the tool depends on server-owned state and a row cannot show it, add a
     test beside the tables that does.
6. **Document** in [`docs/tools.md`](./tools.md).

Skeleton:

```python
def my_query(mod_root, *, detail="summary", limit=100, offset=0) -> dict:
    raw = _expensive_scan(mod_root)
    sliced, truncated, total = paginate(raw, offset, limit)
    return enforce_budget(
        {
            "ok": True,
            "detail": detail,
            "total": total,
            "returned": len(sliced),
            "truncated": truncated,
            "items": sliced if detail != "summary" else [],
        },
        heavy_keys=("items",),
    )
```

## Adding a new index

See [`docs/indexes.md`](./indexes.md#adding-a-new-index). Key gotcha: the parser
function MUST be a **module-level** function, not a method, so
`ProcessPoolExecutor` can pickle it.

## Adding a new resource

`md://` resource handlers live in [`src/md_mcp/resources.py`](../src/md_mcp/resources.py).
They take the same index objects as the resolvers but slice source text by
token byte offset to preserve original formatting.

```python
def my_resource(target: str, settings: Settings, idx: SomeIndex) -> str:
    rec = idx.resolve(target)
    if rec is None:
        raise KeyError(f"{target!r} not found")
    abs_path = _resolve(rec["file"], settings)
    text = read_text(abs_path)
    return _extract_named_block(text, target)
```

Then register in `server.py` with `@mcp.resource("md://kind/{target}")`.

## Linting / formatting

ruff and mypy are enforced. Pre-commit runs ruff on every commit; CI runs
all three:

```bash
ruff check .            # lint (B, D100-D104, E, F, I, RUF, SIM, W)
ruff format .           # formatter, line length 100
mypy                    # type-check src/ + tests/
```

The ruff version is pinned in `pyproject.toml` dev extras and mirrored in
`.pre-commit-config.yaml`; bump both together (`pre-commit autoupdate`).
Conventions the tools don't cover:

- Type hints required on public function signatures.
- `from __future__ import annotations` at the top of every module.
- The first line of a docstring explains the contract. Ruff only checks that
  every public module, class, function and method outside `tests/` has one.
- `src/md_mcp/server.py` is exempt from line-length checks: tool docstrings
  are the exact MCP descriptions sent to agents, so they stay one-line.

## Integration tests against a moving mod

The nightly runs against Millennium-Dawn `main`, so an integration test must fail
only when the server stops working there, not when the mod changes. Helpers for this
are in `tests/support/real_mod.py`:

- Pick content by what the test needs. `focus_file`, `focus_tag` and `script_file` take
  a preferred file and fall back to another that fits when it is renamed or removed.
- Read expected values from upstream's live definitions. Never copy its lists,
  arguments or workflow layout into a test.
- Use `copy_tools` to plant upstream scripts in a temporary mod. A hand-picked list of
  files breaks when a script gains an import.
- Wrap a call to an upstream internal that only the test uses in `reference_only`. It
  skips when that internal changes. Never wrap an API the server uses.
- Call `note_drift` for a list in this repo that went stale without breaking anything.

## Performance budgets

The only budget under test is the cold index build: `tests/test_perf.py`
asserts per-index ceilings (Focus/Loc 10 s, Event/Gfx 5 s, Decision/Idea 3 s)
and 30 s total. It is integration-marked, so it needs `MD_MOD_ROOT` and runs
in the nightly workflow, not per-PR CI.

Budgets were calibrated on a 14-core Mac. `MD_PERF_BUDGET_SCALE` (default 1.0)
multiplies every budget for slower runners; the nightly workflow sets it to 3
for CI.

The rest are targets to hold by hand, not assertions:

| Operation | Target |
| --- | --- |
| Warm `ensure_fresh()` (no changes) | < 50 ms |
| Single `resolve_*` after fresh | < 1 ms |
| `parse_string` on 50 KB input | < 10 ms |
| `find_references` warm path | < 2 s |
| Full validator suite (all fast) | < 60 s |

Treat regressions as bugs. If a feature legitimately needs more time, add a
new test rather than relaxing the existing budget.

## Registering in a mod repo

To expose the tools to an agent working inside a Millennium-Dawn checkout, drop
a project-scope `.mcp.json` there (see the README's "Register with Claude Code"
for the shape and the `md` naming note — Millennium-Dawn pre-approves
`mcp__md__*` tools, so use that name). The server auto-discovers the mod from
`cwd`, so no env block is needed. Note `.mcp.json` is gitignored in
Millennium-Dawn, so the file is local-only and isn't shared with teammates via
git.

## Live MCP probing

For end-to-end checks against a real mod, spin a stdio client in-process:

```python
import asyncio
from mcp.client.stdio import stdio_client, StdioServerParameters
from mcp.client.session import ClientSession


async def main():
    params = StdioServerParameters(
        command="md-mcp", args=["serve"], env={"MD_MOD_ROOT": "/path/to/Millennium-Dawn"}
    )
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            result = await s.call_tool("focus_graph", {"tag": "ISR", "detail": "summary"})
            print(len(str(result.content)))  # bytes after MCP framing


asyncio.run(main())
```

Use this before claiming a budget optimisation is correct — unit fixtures
are smaller than real data.

## CI

Two workflows under `.github/workflows/`:

- **`ci.yml`** (every PR + push to main): `lint` runs ruff check, ruff format
  check, mypy and actionlint, then installs the server without dev extras and
  starts it; `test` runs `pytest -q -n auto` on a 3.14/3.15 matrix, with the
  coverage gates on 3.14; `test-windows` runs the same tests on Windows.
  Integration tests (including the perf budget) skip there — no `MD_MOD_ROOT` on
  the runner.
- **`nightly.yml`** (cron + manual dispatch): sparse-clones Millennium-Dawn
  main (~380 MB instead of the 8 GB full tree) and runs every fast validator
  through `pytest -m integration`. This is the validator-coupling drift check
  from [`docs/validators.md`](./validators.md). The read-only integration job
  does not persist checkout credentials. A dependent job with only
  `issues: write` opens or updates a `nightly-failure` issue after integration
  failures or job timeouts. It also runs the parser comparison and, on main,
  the tests of `portable-cache (macos-latest)`. The issue and the run summary
  name the Millennium-Dawn commit, the failed tests, and any drift that did not
  fail.

### Required PR checks

[Required PR checks](../.github/rulesets/required-ci.json) describes the GitHub
ruleset. Committing the file does not change GitHub settings. When switching
from individual checks, land outstanding PRs that lack `CI result` first. Verify
`CI result` passed on the migration PR. In **Settings > Rules > Rulesets**, edit
**Required PR checks** to replace the old checks with `CI result` from GitHub
Actions. Adding a second ruleset would still require the old checks. Leave the
review and push rules in place.

`CI result` requires successful lint and Python tests, on Linux and on Windows.
Update both its `needs` list and its verdict when changing jobs. The Ubuntu
26.04 trial and nightly integration are not merge gates.

`portable-cache (macos-latest)` may skip only when lint reports that the PR is
out of scope. In scope, a failed job blocks merging but a cancelled job does
not. Neither does one GitHub gave up on because no runner was free, which it
reports as `abandoned`. The verdict cannot distinguish cancellation reasons.
Nightly runs the same tests on main.

### Parser comparison

Use Node 24 or newer and a trusted checkout of `MD-VSCode-Utility-Tool`. From
this repo, build the extension's test output and run the comparison:

```bash
npm ci --ignore-scripts --prefix ../MD-VSCode-Utility-Tool
npm --prefix ../MD-VSCode-Utility-Tool run compile-test
pytest -m differential --ts-parser-root ../MD-VSCode-Utility-Tool
```

`MD_TS_PARSER_ROOT` also works. Rebuild after switching extension revisions.
Without a root, the comparisons skip. With one, missing build output or a Node
failure fails the test. Add `--md-mod-root ../Millennium-Dawn` to include real
mod files. See [what the comparison checks](./parser.md#differential-testing).

## Releasing

Versioning lives in [`pyproject.toml`](../pyproject.toml) (`project.version`).
There are no release artefacts; users install with `pip install -e .` from a
local checkout.

## Debugging the running server

### Logs

`md-mcp serve -v` enables `INFO` logs. `-vv` enables `DEBUG`. Logs go to
stderr; the MCP client typically captures and displays them.

### Direct tool calls (bypass MCP)

```python
from md_mcp.config import load
from md_mcp.indexes import FocusIndex
from md_mcp.analysis.focus_graph import focus_graph

settings = load("/path/to/Millennium-Dawn")
focus_index = FocusIndex(settings.mod_root, settings.cache_dir, settings.vanilla_path)
print(focus_graph("USA", settings.mod_root, focus_index, detail="summary"))
```

Exceptions surface directly — much easier than tracing through the MCP
framing layer.

### Validator-coupling failures

If `validate` starts failing after an upstream change:

1. Call `_collect` from `validators/runner.py` outside the server for the raw
   traceback (snippet in [validators.md](./validators.md#debugging)). Does it
   fail while building the validator or reading `_issues`?
2. If yes: `Issue.to_dict()` or `_issues` semantics changed. Patch
   `_collect` in `runner.py`.
3. If no: the validator script itself is broken. File against
   `Millennium-Dawn`.

### Stale indexes

See [Debugging stale data](./indexes.md#debugging-stale-data).

## Useful reading order for newcomers

1. [`README.md`](../README.md) — what the project is.
2. [`AGENTS.md`](../AGENTS.md) — invariants and how to add stuff.
3. [`docs/architecture.md`](./architecture.md) — the layering.
4. [`docs/output-budgets.md`](./output-budgets.md) — the most-violated invariant.
5. [`docs/tools.md`](./tools.md) — what we expose.
6. [`docs/indexes.md`](./indexes.md) and [`docs/parser.md`](./parser.md) — the
   load-bearing internals.
7. [`docs/validators.md`](./validators.md) — wrapping caveats.
