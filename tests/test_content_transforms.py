"""Parity checks for in-memory adapters over the upstream transforms."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from md_mcp.tools import content_transforms as transforms
from md_mcp.tools.standardize_tools import standardize_tool


def _require_upstream(root: Path, name: str) -> None:
    """Skip when this checkout no longer ships the script. The tool reports that itself."""
    candidates = (
        root / "tools" / "standardization" / f"{name}.py",
        root / "tools" / f"{name}.py",
    )
    if not any(path.is_file() for path in candidates):
        pytest.skip(f"{name} is not in this upstream checkout")


@pytest.mark.integration
def test_ai_path_mapping_parity(real_mod_root: Path):
    _require_upstream(real_mod_root, "apply_ai_path_weights")
    text = "focus_tree = {\n focus = {\n  id = TST_a\n }\n}\n"
    mapping = "TST_a -\n"
    upstream = transforms._load(real_mod_root, "apply_ai_path_weights")
    expected = "".join(
        upstream.apply(text.splitlines(keepends=True), upstream.parse_mapping(mapping), "TST")[0]
    )
    result = transforms.transform_tool(
        real_mod_root,
        content=text,
        transform="apply_ai_path_weights",
        mapping=mapping,
        tag="TST",
    )
    assert result["txt"] == expected
    assert result["changed"] is True


@pytest.mark.integration
def test_technology_logging_remove_captures_upstream_stdout(real_mod_root: Path):
    _require_upstream(real_mod_root, "logging_tool")
    content = (
        "technologies = {\n TST_example = {\n  on_research_complete = {\n"
        '   log = "[GetDateText]: [Root.GetName]: add tech TST_example"\n'
        "  }\n }\n}\n# keep this input above logging_tool's 100-byte threshold\n"
    )
    result = transforms.transform_tool(
        real_mod_root,
        content=content,
        transform="logging_tool",
        action="remove",
        content_type="technology",
    )
    assert result["ok"] is True
    assert result["summary"]["logs_changed"] > 0
    assert 'log = "[GetDateText]' not in result["txt"]


@pytest.mark.integration
def test_event_logging_preserves_bom_and_crlf_like_upstream(real_mod_root: Path):
    _require_upstream(real_mod_root, "logging_tool")
    content = (
        "\ufeffcountry_event = {\r\n id = TST.1\r\n immediate = {\r\n"
        "  add_political_power = 1\r\n }\r\n}\r\n"
        "# pad above upstream's minimum file size before logging this event\r\n"
    )
    result = transforms.transform_tool(
        real_mod_root,
        content=content,
        transform="logging_tool",
        action="add",
        content_type="event",
    )
    assert result["ok"] is True
    assert result["changed"] is True
    assert result["txt"].startswith("\ufeff")
    assert "\r\n" in result["txt"]
    assert "\r" not in result["txt"].replace("\r\n", "")
    assert 'log = "[GetDateText]' in result["txt"]


@pytest.mark.integration
@pytest.mark.parametrize("content_type", ["focus", "event", "idea", "decision", "technology"])
@pytest.mark.parametrize("action", ["add", "remove"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("bom", [False, True])
def test_logging_matches_upstream_written_bytes(
    real_mod_root: Path,
    tmp_path: Path,
    content_type: str,
    action: str,
    newline: str,
    bom: bool,
):
    _require_upstream(real_mod_root, "logging_tool")
    log_line = 'log = "[GetDateText]: [Root.GetName]: test"'
    effect = {
        "focus": (
            "focus_tree = {\n focus = {\n id = TST_focus\n",
            " completion_reward",
            " }\n}\n",
        ),
        "event": ("country_event = {\n id = TST.1\n", " immediate", "}\n"),
        "idea": (
            "ideas = {\n country = {\n TST_idea = {\n",
            " on_add",
            " }\n }\n}\n",
        ),
        "decision": (
            "TST_category = {\n TST_decision = {\n",
            " complete_effect",
            " }\n}\n",
        ),
        "technology": (
            "technologies = {\n TST_tech = {\n",
            " on_research_complete",
            " }\n}\n",
        ),
    }
    head, effect_key, tail = effect[content_type]
    body_line = f"\t{log_line}" if action == "remove" else "\tadd_political_power = 1"
    script = f"{head}{effect_key} = {{\n{body_line}\n }}\n{tail}"
    script += "# pad this text beyond upstream's minimum file size\n"
    script = (("\ufeff" if bom else "") + "# initial comment\n" + script).replace("\n", newline)

    upstream = transforms._load(real_mod_root, "logging_tool")
    relative = {
        "focus": "common/national_focus/test.txt",
        "event": "events/test.txt",
        "idea": "common/ideas/test.txt",
        "decision": "common/decisions/test.txt",
        "technology": "common/technologies/test.txt",
    }[content_type]
    source = tmp_path / relative
    source.parent.mkdir(parents=True)
    source.write_bytes(script.encode("utf-8"))
    entrypoint = getattr(
        upstream, f"{content_type if content_type != 'technology' else 'tech'}_{action}"
    )
    with contextlib.redirect_stdout(io.StringIO()):
        entrypoint(str(tmp_path))
    expected = source.read_bytes()

    result = transforms.transform_tool(
        real_mod_root,
        content=script,
        transform="logging_tool",
        action=action,
        content_type=content_type,
    )
    assert result["ok"] is True
    assert result["txt"].encode("utf-8") == expected


@pytest.mark.integration
def test_missing_fixture_standardizer_cannot_fall_through_to_real_mod(
    real_mod_root: Path, tmp_path: Path
):
    _require_upstream(real_mod_root, "logging_tool")
    transforms._load(real_mod_root, "logging_tool")
    (tmp_path / "tools" / "standardization").mkdir(parents=True)
    result = standardize_tool(tmp_path, content="focus\n", content_type="focus")
    assert result["ok"] is False
    assert "standardize_api" in result["error"]


def test_removed_upstream_sweeps_are_rejected(tmp_path: Path):
    for name in (
        "strip_idea_allowed_gates",
        "strip_dynmod_tag_gates",
        "add_idea_equipment_bonus_instant",
    ):
        result = transforms.transform_tool(tmp_path, content="text", transform=name)
        assert result["ok"] is False
        assert result["error"] == f"Unsupported transform: {name}"


def test_unknown_transform_is_rejected(tmp_path: Path):
    result = transforms.transform_tool(tmp_path, content="same", transform="unknown")
    assert result == {"ok": False, "error": "Unsupported transform: unknown"}


def test_transform_upstream_error_is_bounded(tmp_path: Path, monkeypatch):
    def fail(_root, _name):
        raise ValueError("bad mapping")

    monkeypatch.setattr(transforms, "_load", fail)
    result = transforms.transform_tool(
        tmp_path, content="text", transform="apply_ai_path_weights", mapping="TST_a -", tag="TST"
    )
    assert result == {
        "ok": False,
        "error": "bad mapping",
        "transform": "apply_ai_path_weights",
    }


@pytest.mark.parametrize(
    ("stdout", "returncode", "error"),
    [
        ("not-json", 0, "invalid output"),
        (json.dumps({"ok": False, "error": "bad input"}), 1, "bad input"),
    ],
)
def test_logging_child_errors_surface(
    tmp_path: Path, monkeypatch, stdout: str, returncode: int, error: str
):
    result = subprocess.CompletedProcess([], returncode, stdout, "diagnostic")
    monkeypatch.setattr(transforms, "run_in_group", lambda *_args, **_kwargs: result)
    with pytest.raises(RuntimeError, match=error):
        transforms._logging_transform(tmp_path, "text", "add", "focus")


def test_logging_child_reports_invalid_input_as_json(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("{"))

    assert transforms._logging_child_main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False
    assert result["error"].startswith("JSONDecodeError:")


def test_logging_child_protocol_success_and_upstream_stdout_capture(monkeypatch):
    request = json.dumps(
        {"mod_root": "/unused", "content": "source", "action": "add", "content_type": "focus"}
    )
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(request))
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(
        transforms,
        "_logging_transform_virtual",
        lambda *_args: ("updated", 1),
    )
    assert transforms._logging_child_main() == 0
    assert json.loads(stdout.getvalue()) == {"ok": True, "txt": "updated", "count": 1}
    stdout.seek(0)
    stdout.truncate()
    monkeypatch.setattr(sys, "stdin", io.StringIO(request))

    def fail(*_args):
        raise ValueError("bad content")

    monkeypatch.setattr(transforms, "_logging_transform_virtual", fail)
    assert transforms._logging_child_main() == 1
    assert json.loads(stdout.getvalue()) == {
        "ok": False,
        "error": "ValueError: bad content",
    }


def test_logging_parent_protocol_success(tmp_path: Path, monkeypatch):
    response = {"ok": True, "txt": "updated", "count": 2}
    result = subprocess.CompletedProcess([], 0, json.dumps(response), "")
    monkeypatch.setattr(transforms, "run_in_group", lambda *_args, **_kwargs: result)
    assert transforms._logging_transform(tmp_path, "input", "remove", "event") == (
        "updated",
        2,
    )


def test_transform_output_budget_clips_large_upstream_text(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        transforms,
        "_load",
        lambda _root, _name: SimpleNamespace(
            parse_mapping=lambda _value: SimpleNamespace(assignments={"TST_a": None}),
            apply=lambda lines, _parsed, _tag: (["x" * 120_000], []),
        ),
    )
    clipped = transforms.transform_tool(
        tmp_path,
        content="x",
        transform="apply_ai_path_weights",
        mapping="TST_a -",
        tag="TST",
    )
    assert clipped["txt_truncated"] is True
    assert len(clipped["txt"]) < 120_000


def test_transform_offset_pages_the_whole_output(tmp_path: Path, monkeypatch):
    output = "".join(f"line {i}\n" for i in range(40_000))
    monkeypatch.setattr(
        transforms,
        "_load",
        lambda _root, _name: SimpleNamespace(
            parse_mapping=lambda _value: SimpleNamespace(assignments={"TST_a": None}),
            apply=lambda lines, _parsed, _tag: ([output], []),
        ),
    )
    pages, offset = [], 0
    while offset is not None:
        page = transforms.transform_tool(
            tmp_path,
            content="x",
            transform="apply_ai_path_weights",
            mapping="TST_a -",
            tag="TST",
            offset=offset,
        )
        assert page["ok"] is True and page["txt_offset"] == offset
        pages.append(page["txt"])
        offset = page["txt_next_offset"]
    assert len(pages) > 1
    assert "".join(pages) == output


def test_transform_path_reads_the_file_as_it_is_on_disk(tmp_path: Path, monkeypatch):
    mod, submod = tmp_path / "mod", tmp_path / "submod"
    for root, name in ((mod, "base"), (submod, "overlay")):
        (root / "events").mkdir(parents=True)
        (root / "events" / "a.txt").write_bytes(f"\ufeff# {name}\r\n".encode())
    monkeypatch.setattr(
        transforms, "_logging_transform", lambda _root, content, *_args: (content + "x", 1)
    )

    base = transforms.transform_tool(mod, transform="logging_tool", path="events/a.txt")
    overlay = transforms.transform_tool(mod, submod, transform="logging_tool", path="events/a.txt")

    assert base["txt"] == "\ufeff# base\r\nx" and base["changed"] is True
    assert overlay["txt"] == "\ufeff# overlay\r\nx"


def test_transform_path_errors_are_reported(tmp_path: Path):
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "latin.txt").write_bytes(b"# caf\xe9\n")
    (tmp_path / "events" / "loc.yml").write_text("l_english:\n", encoding="utf-8")

    def error(**kwargs) -> str:
        result = transforms.transform_tool(tmp_path, transform="logging_tool", **kwargs)
        assert result["ok"] is False
        return result["error"]

    assert error() == error(content="x", path="events/latin.txt")
    assert error() == "Provide exactly one of content= or path=."
    assert "Invalid UTF-8 at byte 5" in error(path="events/latin.txt")
    assert "unsupported extension" in error(path="events/loc.yml")
    assert "outside the allowed content roots" in error(path="../secret.txt")
    assert "not a regular file" in error(path="events/missing.txt")


def test_transform_offset_must_be_a_whole_number(tmp_path: Path):
    result = transforms.transform_tool(
        tmp_path, content="x", transform="logging_tool", offset="next"
    )
    assert result == {"ok": False, "error": "offset must be an integer, got 'next'"}


def test_ai_path_transform_calls_upstream_helpers(tmp_path: Path, monkeypatch):
    upstream = SimpleNamespace(
        parse_mapping=lambda value: SimpleNamespace(assignments={"TST_a": "-", "TST_b": "-"}),
        apply=lambda lines, parsed, tag: (["updated\n"], [f"{tag}: applied"]),
    )
    monkeypatch.setattr(transforms, "_load", lambda _root, _name: upstream)
    result = transforms.transform_tool(
        tmp_path,
        content="source\n",
        transform="apply_ai_path_weights",
        mapping="TST_a -",
        tag="TST",
    )
    assert result["txt"] == "updated\n"
    assert result["summary"] == {
        "target_focuses": 2,
        "notes_count": 1,
        "notes_sample": ["TST: applied"],
        "notes_truncated": False,
    }


def test_ai_path_summary_bounds_large_upstream_notes(tmp_path: Path, monkeypatch):
    note = "focus: " + "x" * 1000
    upstream = SimpleNamespace(
        parse_mapping=lambda _value: SimpleNamespace(
            assignments={str(i): None for i in range(100)}
        ),
        apply=lambda lines, _parsed, _tag: (lines, [note] * 100),
    )
    monkeypatch.setattr(transforms, "_load", lambda _root, _name: upstream)
    result = transforms.transform_tool(
        tmp_path,
        content="source\n",
        transform="apply_ai_path_weights",
        mapping="TST_a -",
        tag="TST",
    )
    assert result["txt"] == "source\n"
    assert result["txt_truncated"] is False
    assert result["summary"]["target_focuses"] == 100
    assert result["summary"]["notes_count"] == 100
    assert result["summary"]["notes_truncated"] is True
    assert len(result["summary"]["notes_sample"]) == 20
    assert all(len(sample) == 240 for sample in result["summary"]["notes_sample"])


def _fake_path_weights(monkeypatch, notes=(), rewrite=lambda lines: ["updated\n"]):
    """Stand in for the mod's script. `rewrite` turns one pass's lines into its result."""
    upstream = SimpleNamespace(
        SHARED_MARKERS=("_shared.txt",),
        parse_mapping=lambda text: SimpleNamespace(
            assignments={
                line.split()[0]: None for line in text.splitlines() if line.startswith("TST_")
            }
        ),
        apply=lambda lines, _parsed, tag: (rewrite(lines), [f"TST_a: tag {tag}", *notes]),
    )
    monkeypatch.setattr(transforms, "_load", lambda _root, _name: upstream)


def _path_weights(root: Path, **kwargs) -> dict:
    if "path" not in kwargs:
        kwargs = {"content": "source\n", **kwargs}
    kwargs = {"mapping": "TST_a -", "tag": "TST", **kwargs}
    return transforms.transform_tool(root, transform="apply_ai_path_weights", **kwargs)


def test_ai_path_tag_may_be_lower_case(tmp_path: Path, monkeypatch):
    _fake_path_weights(monkeypatch)
    result = _path_weights(tmp_path, tag="tst")
    assert result["ok"] is True
    assert result["summary"]["notes_sample"] == ["TST_a: tag TST"]


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"tag": ""}, "tag must be a 2-4 character country tag"),
        ({"tag": "T.T"}, "tag must be a 2-4 character country tag"),
        ({"tag": "FRA"}, "tag FRA fits no focus, group or path modifier of this mapping"),
        (
            {"tag": "FRA", "mapping": "TST_a - # FRA_comment"},
            "tag FRA fits no focus, group or path modifier of this mapping",
        ),
        ({"mapping": ""}, "mapping names no focus"),
        ({"mapping": "# TST_a -\n"}, "mapping names no focus"),
        ({"mapping": "TST_a -\n\nboost # 30"}, "mapping line 3: 'boost' needs a value"),
        ({"mapping": "TST_a"}, "mapping line 1: 'TST_a' needs a value"),
    ],
)
def test_ai_path_bad_requests_are_refused(tmp_path: Path, monkeypatch, kwargs, error):
    _fake_path_weights(monkeypatch)
    assert _path_weights(tmp_path, **kwargs) == {
        "ok": False,
        "error": error,
        "transform": "apply_ai_path_weights",
    }


def test_ai_path_tag_may_fit_only_the_replaced_modifiers(tmp_path: Path, monkeypatch):
    # Bahrain's path flags sit on Gulf focuses that start with GCC_.
    _fake_path_weights(monkeypatch, notes=["TST_a: removed modifier = { BHR_X_FOCUS_PATH }"])
    assert _path_weights(tmp_path, tag="BHR")["ok"] is True


def test_ai_path_result_that_a_second_run_changes_is_refused(tmp_path: Path, monkeypatch):
    _fake_path_weights(monkeypatch, rewrite=lambda lines: [*lines, "modifier = { }\n"])
    result = _path_weights(tmp_path)
    assert result["ok"] is False
    assert "a second run would change the result again" in result["error"]
    assert "txt" not in result


def test_ai_path_shared_focus_file_is_refused(tmp_path: Path, monkeypatch):
    _fake_path_weights(monkeypatch)
    (tmp_path / "common").mkdir()
    for name in ("EU_shared.txt", "TST.txt"):
        (tmp_path / "common" / name).write_text("source\n", encoding="utf-8")
    refused = _path_weights(tmp_path, path="common/EU_shared.txt")
    assert refused["ok"] is False
    assert "common/EU_shared.txt is a shared focus file" in refused["error"]
    assert _path_weights(tmp_path, path="common/TST.txt")["ok"] is True


def test_ai_path_rewrite_keeps_crlf(tmp_path: Path, monkeypatch):
    _fake_path_weights(monkeypatch, rewrite=lambda _lines: ["kept\r\n", "written\n"])
    assert _path_weights(tmp_path, content="kept\r\nold\r\n")["txt"] == "kept\r\nwritten\r\n"
    assert _path_weights(tmp_path, content="kept\nold\n")["txt"] == "kept\r\nwritten\n"


@pytest.mark.integration
def test_ai_path_matches_upstream_command_line(real_mod_root: Path, tmp_path: Path):
    _require_upstream(real_mod_root, "apply_ai_path_weights")
    text = (
        "focus_tree = {\n\tfocus = {\n\t\tid = TST_a\n\t\tai_will_do = {\n\t\t\tbase = 2\n"
        "\t\t\tmodifier = {\n\t\t\t\tfactor = 3\n\t\t\t\tTST_ai_left_path = yes\n\t\t\t}\n"
        "\t\t}\n\t}\n\tfocus = {\n\t\tid = TST_b\n\t}\n}\n"
    )
    mapping = (
        "group right owner=TST_ai_right_path not=TST_ai_not_right_path\nTST_a right 40\nTST_b -\n"
    )
    focus_file, map_file = tmp_path / "focus.txt", tmp_path / "map.txt"
    focus_file.write_text(text, encoding="utf-8", newline="\n")
    map_file.write_text(mapping, encoding="utf-8")
    script = real_mod_root / "tools" / "standardization" / "apply_ai_path_weights.py"

    def upstream(tag: str) -> int:
        command = [sys.executable, str(script), "--tag", tag, "--map", str(map_file)]
        return subprocess.run([*command, "--file", str(focus_file)], capture_output=True).returncode

    def server(tag: str) -> dict:
        return _path_weights(real_mod_root, content=text, mapping=mapping, tag=tag)

    assert upstream("fra") == 1 and server("fra")["ok"] is False
    assert upstream("tst") == 0
    result = server("tst")
    assert result["ok"] is True
    assert result["txt"] == focus_file.read_text(encoding="utf-8")
    assert "TST_ai_left_path" not in result["txt"]


def test_logging_transform_dispatches_arguments(tmp_path: Path, monkeypatch):
    calls = []

    def apply(root, content, action, content_type):
        calls.append((root, content, action, content_type))
        return "logged", 3

    monkeypatch.setattr(transforms, "_logging_transform", apply)
    result = transforms.transform_tool(
        tmp_path,
        content="source",
        transform="logging_tool",
        action="remove",
        content_type="decision",
    )
    assert calls == [(tmp_path, "source", "remove", "decision")]
    assert result["summary"] == {
        "action": "remove",
        "content_type": "decision",
        "logs_changed": 3,
    }


@pytest.mark.parametrize("content_type", ["focus", "event", "idea", "decision", "technology"])
@pytest.mark.parametrize("action", ["add", "remove"])
def test_logging_virtual_io_never_writes_files(
    tmp_path: Path, monkeypatch, content_type: str, action: str
):
    source_bytes = b"content"
    writes = []
    shared = SimpleNamespace()

    class VirtualPath:
        def __init__(self, path):
            self.path = str(path)

        def exists(self):
            return self.path == f"<md-mcp-content:{content_type}>"

        def read_bytes(self):
            return source_bytes

    def atomic_write_text(path, text, encoding="utf-8", **_kwargs):
        virtual = shared.Path(path)
        shared._reject_symlink_path(virtual)
        if virtual.exists():
            virtual.read_bytes()
        shared.atomic_write_bytes(path, text.encode(encoding))

    shared.Path = Path
    shared._reject_symlink_path = lambda _path: None
    shared.atomic_write_bytes = lambda path, data: writes.append((path, data))
    shared.atomic_write_text = atomic_write_text
    upstream = SimpleNamespace()

    class Output(io.StringIO):
        def __init__(self, path, encoding):
            super().__init__()
            self.path = path
            self.encoding_name = encoding or "utf-8"

        def close(self):
            if not self.closed:
                shared.atomic_write_text(self.path, self.getvalue(), self.encoding_name)
            super().close()

    def upstream_open(path, mode="r", *args, **kwargs):
        if "w" in mode:
            return Output(path, kwargs.get("encoding"))
        return io.TextIOWrapper(
            io.BytesIO(source_bytes), encoding=kwargs.get("encoding", "utf-8"), newline=None
        )

    def entrypoint(root):
        ((_filename, path),) = list(upstream._iter_directory_paths(root, "virtual"))
        with upstream.open(path, "r", encoding="utf-8") as source:
            content = source.read()
        with upstream.open(path, "w", encoding="utf-8", newline="") as target:
            target.write(content + " transformed")
        return 1

    upstream.open = upstream_open
    for kind in ("focus", "event", "idea", "decision", "tech"):
        setattr(upstream, f"{kind}_add", entrypoint)
        setattr(upstream, f"{kind}_remove", entrypoint)
    monkeypatch.setattr(
        transforms,
        "_load",
        lambda _root, name: upstream if name == "logging_tool" else shared,
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("logging transform attempted a filesystem write")

    monkeypatch.setattr(Path, "write_text", forbidden)
    output, count = transforms._logging_transform_virtual(
        tmp_path, source_bytes.decode("utf-8"), action, content_type
    )
    assert output == "content transformed"
    assert count == 1
    assert writes == []
