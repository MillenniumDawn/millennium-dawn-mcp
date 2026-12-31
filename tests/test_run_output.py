"""Read-only uploaded log and save tools, including the analysis subprocess boundary."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import stdio_client

from md_mcp.analysis import run_output
from md_mcp.tools import upstream_analysis
from md_mcp.tools.upstream_analysis_shim import run
from md_mcp.util.response import BUDGET_BYTES
from tests.support.mcp_protocol import mcp_result_size, tool_payload
from tests.support.stdio import server_parameters


@pytest.fixture
def uploads(tmp_path):
    directory = tmp_path / "uploads"
    directory.mkdir()
    (directory / "game.LOG").write_text(
        "[2000.01.01.01]: 1:00, 1 Jan, 2000: BRA: Monthly Benchmark: GDP: 100 Inflation: 0.15\n"
        "[2000.02.01.01]: 1:00, 1 Feb, 2000: BRA: Focus BRA_test\n"
        "[2000.07.01.01]: 1:00, 1 Jul, 2000: BRA: Monthly Benchmark: GDP: 110 Inflation: 0.05\n",
        encoding="utf-8",
    )
    (directory / "save.HOI4").write_text(
        'HOI4txt\ndate="2000.1.1"\nname="{ # }"\n# ignored={\nstates={\n\t1={\n\t\towner="BRA"\n'
        "\t}\n}\ncountries={\n\tBRA={\n\t\tstability=0.5\n\t}\n}\n",
        encoding="utf-8-sig",
        newline="\r\n",
    )
    return directory


@pytest.fixture
def read_output(fake_mod_root, uploads):
    directory = fake_mod_root / "tools/analysis"
    directory.mkdir()
    log = uploads / "game.LOG"
    save = uploads / "save.HOI4"

    def read(reader, section=None, *, limit=1, offset=0, path=log, **options):
        if section is not None:
            options["section"] = section
        return run(
            "run_output",
            fake_mod_root,
            {
                "reader": reader,
                "path": str(path),
                "uploads_dir": str(uploads),
                "limit": limit,
                "offset": offset,
                "options": options,
            },
        )

    yield read, directory, save
    run_output._UPSTREAM.reset()


def test_focus_pacing_uses_log_only_and_keeps_global_verdict(read_output):
    read, scripts, _ = read_output
    (scripts / "focus_pacing.py").write_text(
        """from pathlib import Path
def report(args):
    assert args.log.name == 'game.LOG' and args.save == []
    assert args.mod_root == Path(__file__).parents[2]
    assert (args.gap_days, args.max_gaps) == (60, 1)
    return dict(countries={tag: dict(start='2000', end='2001', gaps=[dict(days=70)],
                    completions=[dict(focus=tag+'_a')]) for tag in ('BRA', 'CAN')},
                unattributed=[dict(name='Brazil')], gap_count=2,
                observed_threshold_exceeded=True, verdict='incomplete')
""",
        encoding="utf-8",
    )
    args = {"gap_days": 60, "max_gaps": 1}
    result = read("focus_pacing", "countries", **args)
    assert result["verdict"] == "incomplete" and result["gap_count"] == 2
    assert result["total"] == 2 and result["truncated"] and result["returned"] == 1
    assert result["rows"][0]["completions"] == 1
    gaps = read("focus_pacing", "gaps", offset=1, **args)
    assert gaps["rows"] == [{"tag": "CAN", "days": 70}] and not gaps["truncated"]
    assert read("focus_pacing", "unattributed", **args)["rows"] == [{"name": "Brazil"}]
    assert not read("focus_pacing", "gaps", gap_days=-1, max_gaps=0)["ok"]


def test_content_coverage_pages_across_kinds(read_output):
    read, scripts, _ = read_output
    (scripts / "content_coverage.py").write_text(
        """KINDS = ['focuses', 'decisions']
CONTENT_DIRS = ['common/national_focus', 'missing']
def scan_static(root, tag, namespaces):
    assert tag == 'BRA' and not namespaces
    return {'focuses': [tag+'_focus']}, ['brazil']
def scan_log(path, tag, namespaces):
    assert namespaces == ['brazil']
    return {'focuses': ['BRA_focus']}
def build_report(tag, path, defined, namespaces, hits):
    assert defined == hits
    return {k: dict(defined=2, fired=1, percent=50, never_fired=[k+'_miss'],
            fired_list=[dict(id=k, count=2)], fired_not_found=[]) for k in KINDS}
""",
        encoding="utf-8",
    )
    result = read("content_coverage", "never_fired", tag="bra", offset=1)
    assert result["total"] == 2 and result["tag"] == "BRA"
    assert result["counts"]["decisions"]["input_status"] == "missing"
    assert result["counts"]["focuses"]["percent"] == 50
    assert result["rows"] == [{"kind": "decisions", "id": "decisions_miss"}]
    fired = read("content_coverage", "fired", tag="BRA")
    assert fired["truncated"] and fired["rows"][0]["count"] == 2
    assert read("content_coverage", "namespaces", tag="BRA")["rows"] == ["brazil"]
    assert not read("content_coverage", "other", tag="BRA")["ok"]
    assert not read("content_coverage", "fired", tag="*")["ok"]


def test_economy_trend_preserves_insufficient_data_and_streaks(read_output):
    read, scripts, _ = read_output
    (scripts / "economy_trend.py").write_text(
        """def build_report(path, threshold, months):
    assert (threshold, months) == (3.5, 6)
    years = {1999: {'months_observed': 1}, 2000: {'months_observed': 2}}
    return dict(status='insufficient_data', world_country_quartiles={1999: {}},
                condition=dict(assessed_tags=[], unassessed_tags=['BRA'], flagged_tags=[]),
                countries={'BRA': dict(years=years, sustained_inflation=[],
                           longest_observed_inflation_window=2)}), 2
""",
        encoding="utf-8",
    )
    args = {"inflation_above": 3.5, "months": 6}
    result = read("economy_trend", "years", **args)
    assert result["status"] == "insufficient_data" and result["unassessed"] == 1
    assert result["truncated"] and result["rows"][0]["year"] == 1999
    assert read("economy_trend", "world", **args)["rows"] == [{"year": 1999, "quartiles": {}}]
    assert read("economy_trend", "sustained_inflation", **args)["total"] == 0
    assert not read("economy_trend", "years", months=0, inflation_above=10)["ok"]


def test_benchmark_months_and_noise_filtered_errors(read_output):
    read, scripts, save = read_output
    (scripts / "benchmark_report.py").write_text(
        """from collections import Counter
from pathlib import Path
from types import SimpleNamespace
VALIDATION_CONFIG = Path(__file__).parent / 'config.json'
DEFAULT_SKIP = 'GRA'
def split_csv(tags): return tags.split(',')
def load_run(label, path, skip):
    assert skip == {'GRA'}
    return SimpleNamespace(months={1: 50, 2: 60, 3: 4} if path.stat().st_size else {})
def full_months(months): return [1, 2]
def fmt_month(month): return str(month)
def world(data): return {'World GDP': data}
def error_groups(path, start, noise):
    assert noise == {'known': 'expected'} and start == 0
    return Counter({'bad': 3, 'worse': 1}), {'bad': 'sample', 'worse': 'example'}, 2
""",
        encoding="utf-8",
    )
    result = read("benchmark_report", "world")
    assert result["partial_month_excluded"] and result["total"] == 2 and result["truncated"]
    assert result["rows"] == [{"month": "1", "World GDP": 50}]
    empty = save.parent / "empty.txt"
    empty.touch()
    assert "no Monthly" in read("benchmark_report", "world", path=empty)["error"]
    assert "config" in read("benchmark_report", "errors")["error"]
    config = scripts / "config.json"
    config.write_text('{"benchmark_errors":{"ignore_substrings":[""]}}', encoding="utf-8")
    assert not read("benchmark_report", "errors")["ok"]
    config.write_text(
        '{"benchmark_errors":{"ignore_substrings":{"known":"expected"}}}', encoding="utf-8"
    )
    errors = read("benchmark_report", "errors", offset=1)
    assert errors["lines"] == 4 and errors["noise_dropped"] == 2
    assert errors["rows"] == [{"shape": "worse", "count": 1, "example": "example"}]


def test_script_tests_bound_each_section_before_sending_the_page(read_output):
    read, scripts, _ = read_output
    (scripts / "script_test_report.py").write_text(
        """def read_lines(path): return [path.name]
def parse_report(lines): return lines[0]
def summarize(parsed, names, minimum):
    assert parsed == ['game.LOG'] and names[0].endswith('game.LOG') and minimum == 2
    return 'summary'
def to_json(summary):
    assert summary == 'summary'
    failures = [dict(date='1', values=['x']), dict(date='2', values=['界'*50000])]
    return dict(verdict='fail', tests=[dict(name='broken', failures=failures, fail=2)],
                didnt_run={'bundle': ['new']}, inconclusive=['new'], over_threshold=1)
""",
        encoding="utf-8",
    )
    result = read("script_test_report", "tests", min_runs=2)
    assert result["verdict"] == "fail" and result["over_threshold"] == 1
    assert result["rows"] == [{"name": "broken", "fail": 2}]
    first = read("script_test_report", "failures", limit=20, min_runs=2)
    assert first["total"] == 2 and first["truncated"] and first["returned"] == 1
    assert first["rows"][0]["values"] == ["x"] and mcp_result_size(first) <= BUDGET_BYTES
    large = read("script_test_report", "failures", offset=1, min_runs=2)
    assert not large["ok"] and "budget" in large["error"]
    assert read("script_test_report", "inconclusive", min_runs=2)["rows"] == ["new"]
    assert read("script_test_report", "didnt_run", min_runs=2)["rows"][0]["bundle"] == "bundle"
    assert not read("script_test_report", "tests", min_runs=0)["ok"]


def test_inspect_save_limits_countries_and_never_returns_raw_blocks(read_output):
    read, scripts, save = read_output
    (scripts / "inspect_save.py").write_text(
        """from types import SimpleNamespace
ECONOMY = {'budget': ['treasury']}
def read_save(path, tags, every_country):
    assert not every_country and len(tags) == 1
    states = {i: SimpleNamespace(owner=tag, controller='CAN', buildings={}, category='city')
              for i, tag in enumerate(['BRA', 'CAN', 'BRA'])}
    return SimpleNamespace(date='2000', countries={'BRA': 'raw block'}, states=states)
def _block(block, name, indent): return name
def _value(block, name, indent): return '5' if name == 'treasury' and block == 'variables' else None
def resource_balance(block): return {'oil': {'net': 1}}
""",
        encoding="utf-8",
    )
    result = read("inspect_save", "states", path=save, tag="bra")
    assert result["tag"] == "BRA" and result["economy"] == {"treasury": "5"}
    assert result["total"] == 2 and result["truncated"] and result["rows"][0]["id"] == 0
    assert "raw block" not in str(result)
    resources = read("inspect_save", "resources", path=save, tag="BRA")
    assert resources["rows"] == [{"resource": "oil", "net": 1}]
    assert "not in this save" in read("inspect_save", "states", path=save, tag="CAN")["error"]


def test_save_structure_finishes_scan_even_after_page_fills(read_output):
    read, scripts, save = read_output
    (scripts / "save_structure.py").write_text(
        """class SaveStructure:
    depth = 0
    quote_line = None
    def scan(self, line, number):
        if line.startswith('#'):
            return ''
        self.depth += line.count('{') - line.count('}')
        return line
    def finish(self): pass
""",
        encoding="utf-8",
    )
    first = read("save_structure", path=save)
    assert first["total"] == 2 and first["truncated"]
    assert first["rows"] == [{"name": "states", "line": 5}]
    second = read("save_structure", offset=1, path=save)
    assert second["rows"] == [{"name": "countries", "line": 10}] and not second["truncated"]
    save.write_text("HOI4txt\nstates={}\ncountries={\n", encoding="utf-8")
    assert "incomplete" in read("save_structure", path=save)["error"]


def test_save_integrity_reports_invalid_data_separately_from_reader_errors(read_output):
    read, scripts, save = read_output
    (scripts / "save_integrity.py").write_text(
        """from types import SimpleNamespace
def inspect(path):
    return SimpleNamespace(bytes=path.stat().st_size, country_blocks=3, alive_by_state_owner=2,
                           final_depth=0, errors=['duplicate', 'unknown owner'])
""",
        encoding="utf-8",
    )
    result = read("save_integrity", path=save)
    assert result["ok"] and not result["valid"] and result["country_blocks"] == 3
    assert result["truncated"] and result["rows"] == ["duplicate"]
    assert read("save_integrity", path=save, limit=0)["rows"] == []


@pytest.mark.parametrize(
    ("reader", "suffix", "mib"),
    [
        ("save_integrity", ".hoi4", 512),
        ("economy_trend", ".log", 256),
    ],
)
def test_size_and_path_checks_precede_upstream_import(read_output, tmp_path, reader, suffix, mib):
    read, _, save = read_output
    outside = tmp_path / f"elsewhere{suffix}"
    outside.touch()
    alias = save.parent / f"alias{suffix}"
    alias.symlink_to(outside)
    assert "outside" in read(reader, path=alias)["error"]
    other = save.parent / "data.csv"
    other.touch()
    wrong = save.parent / f"wrong{suffix}"
    wrong.symlink_to(other)
    assert "resolved path" in read(reader, path=wrong)["error"]
    assert "must end" in read(reader, path=other)["error"]
    large = save.parent / f"large{suffix}"
    with large.open("wb") as handle:
        handle.truncate(mib * 1024**2 + 1)
    assert f"{mib} MiB" in read(reader, path=large)["error"]


def test_rejects_binary_saves_before_loading_upstream(read_output):
    read, _, save = read_output
    save.write_bytes(b"HOI4bin\x00\xff")
    assert "HOI4txt" in read("inspect_save", path=save)["error"]


def test_stdio_reads_only_configured_uploads_without_writing_bytecode(
    read_output, fake_mod_root, cache_dir, monkeypatch
):
    _, scripts, save = read_output
    (scripts / "save_integrity.py").write_text(
        """from save_structure import snapshot
def inspect(path): return snapshot
""",
        encoding="utf-8",
    )
    (scripts / "save_structure.py").write_text(
        """from types import SimpleNamespace
snapshot = SimpleNamespace(bytes=1, country_blocks=2, alive_by_state_owner=1, final_depth=0,
                           errors=[str(i) for i in range(120)])
""",
        encoding="utf-8",
    )
    before = save.read_bytes()
    denied = upstream_analysis.run_output_tool(fake_mod_root, None, "save_integrity", str(save))
    assert not denied["ok"] and "outside" in denied["error"]
    monkeypatch.setenv("MD_MCP_UPLOADS_DIR", str(save.parent))

    async def probe():
        async with (
            stdio_client(server_parameters(fake_mod_root, cache_dir)) as (read, write),
            ClientSession(read, write, read_timeout_seconds=30) as session,
        ):
            await session.initialize()
            return await session.call_tool(
                "save_integrity", {"path": str(save), "limit": 1000, "offset": 5}
            )

    response = asyncio.run(probe())
    assert not response.is_error
    allowed = tool_payload(response)
    assert allowed["rows"][0] == "5" and allowed["returned"] == 100 and allowed["truncated"]
    assert save.read_bytes() == before and not list(scripts.rglob("*.pyc"))


def test_run_output_timeout_is_bounded(monkeypatch, fake_mod_root):
    def timeout(args, *, timeout, text, env, input):
        assert timeout == 120 and text
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(upstream_analysis, "run_in_group", timeout)
    result = upstream_analysis.run_output_tool(fake_mod_root, None, "focus_pacing", "game.log")
    assert not result["ok"] and "timed out" in result["error"]


@pytest.mark.integration
def test_uploaded_readers_over_stdio(real_mod_root, tmp_path, uploads, monkeypatch):
    monkeypatch.setenv("MD_MCP_UPLOADS_DIR", str(uploads))
    game = uploads / "game.LOG"
    save = uploads / "save.HOI4"
    tests = uploads / "tests_1.log"
    tests.write_text("FAIL - test1 ( 2000.1.1 )\nOK - test2 ( 2000.1.2 )\n", encoding="utf-8")

    async def probe():
        async with (
            stdio_client(server_parameters(real_mod_root, tmp_path / "cache")) as (read, write),
            ClientSession(read, write, read_timeout_seconds=150) as session,
        ):
            await session.initialize()

            async def call(reader: str, path: Path, **options):
                response = await session.call_tool(
                    reader, {"path": str(path), "limit": 1, **options}
                )
                assert not response.is_error
                result = tool_payload(response)
                assert result["ok"], result
                assert result["returned"] <= 1 and mcp_result_size(result) <= BUDGET_BYTES
                return result

            assert (await call("focus_pacing", game))["gap_count"] == 1
            assert (await call("content_coverage", game, tag="BRA"))["counts"]["focuses"]["defined"]
            assert (await call("economy_trend", game, months=1))["status"] == "fail"
            assert (await call("benchmark_report", game))["rows"][0]["World GDP"] == 100
            assert (await call("script_test_report", tests))["verdict"] == "fail"
            assert (await call("inspect_save", save, tag="BRA"))["stability"] == "0.5"
            assert (await call("save_structure", save))["total"] == 2
            assert (await call("save_integrity", save))["valid"]

    asyncio.run(probe())
