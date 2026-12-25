"""Compare the shared grammar with the compiled VS Code parser, not a snapshot."""

import json
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest

from md_mcp.paradox import ParseError, parse_string
from md_mcp.util.encoding import read_text
from tests.support.real_mod import script_file

pytestmark = pytest.mark.differential
HERE = Path(__file__).parent


@pytest.fixture(scope="module")
def ts_parser(pytestconfig):
    root = pytestconfig.getoption("--ts-parser-root")
    if root is None:
        pytest.skip("Set MD_TS_PARSER_ROOT or pass --ts-parser-root")
    parser = root.resolve() / "out-test/src/hoiformat/hoiparser.js"
    assert parser.is_file(), f"Missing {parser}. Run npm run compile-test in {root}"

    def parse(source, *, recover=False):
        result = subprocess.run(
            ["node", HERE / "support/parse_hoi4.cjs", parser],
            input=json.dumps({"source": source, "closeBlocksAtEof": recover}),
            stdout=subprocess.PIPE,
            encoding="utf-8",
            check=True,
            timeout=15,
        )
        return json.loads(result.stdout)

    return parse


@pytest.mark.parametrize(
    "filename",
    [
        "decisions_minimal.txt",
        "events_minimal.txt",
        "focus_minimal.txt",
        "history_dates_minimal.txt",
        "ideas_minimal.txt",
        "sprites_minimal.gfx",
    ],
)
def test_fixture_tree_and_tokens(ts_parser, filename):
    source = read_text(HERE / "fixtures" / filename)
    assert asdict(parse_string(source)) == ts_parser(source)


@pytest.mark.integration
@pytest.mark.parametrize("preferred", ["events/Algeria.txt", "common/ideas/00_eu_ideas.txt"])
def test_mod_tree_and_tokens(ts_parser, real_mod_root, preferred):
    source = read_text(real_mod_root / script_file(real_mod_root, preferred))
    assert asdict(parse_string(source)) == ts_parser(source)


@pytest.mark.parametrize(
    "source",
    [
        "color = rgb { 255, 0; 0 } list { A B C } empty = {}",
        "a >= -.5 b <= 0. c != 0xffffffff rate = 42%% other = -5%",
        "check = { 539.var > -[?delta] design = FRA_d'estienne }",
        '# 🌐\r\nname = "café 🌍" # comment\r\nflag = yes flag = "yes"',
        r'path = "gfx\\test\\foo" message = "say \"hello\""',
    ],
)
def test_shared_syntax(ts_parser, source):
    assert asdict(parse_string(source)) == ts_parser(source)


@pytest.mark.parametrize("source", ["a = }", "x = 1 }", "a = $", "outer = { inner = { x = 1"])
def test_strict_diagnostics(ts_parser, source):
    with pytest.raises(ParseError) as error:
        parse_string(source)
    assert ts_parser(source) == {"error": str(error.value)}


def test_recover_nested_blocks_at_eof(ts_parser):
    source = "outer = { inner = { x = 1"
    assert asdict(parse_string(source, close_blocks_at_eof=True)) == ts_parser(source, recover=True)
