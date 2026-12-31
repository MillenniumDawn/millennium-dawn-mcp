"""check_encoding tests."""

from __future__ import annotations

import json
from typing import Any, cast

from md_mcp.analysis.encoding import check_encoding
from md_mcp.util.response import BUDGET_BYTES  # pyright: ignore[reportMissingImports]


def test_clean_fixtures_have_no_violations(fake_mod_root):
    r = check_encoding(fake_mod_root)
    assert r["ok"]
    # The fake mod has correctly-encoded fixtures (yml with BOM, txt without).
    assert r["violations"] == []


def test_check_encoding_paginates_in_builtin_directory_order(fake_mod_root):
    for relative in (
        "common/national_focus/common_bom.txt",
        "events/events_bom.txt",
        "history/countries/history_bom.txt",
        "interface/interface_bom.txt",
    ):
        path = fake_mod_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xef\xbb\xbf" + b"content\n")

    result = check_encoding(fake_mod_root, limit=2)

    assert result["total"] == 4
    assert [violation["file"] for violation in result["violations"]] == [
        "common/national_focus/common_bom.txt",
        "events/events_bom.txt",
    ]


def test_check_encoding_paginates_violations(fake_mod_root):
    for i in range(3):
        txt = fake_mod_root / "common" / "national_focus" / f"bad_{i}.txt"
        txt.write_bytes(b"\xef\xbb\xbf" + b"focus_tree = {}\n")

    result = check_encoding(fake_mod_root, limit="1.9", offset=1.9)

    assert result["total"] == 3
    assert result["returned"] == 1
    assert result["truncated"] is True
    assert result["counts"]["violations"] == 3
    assert result["violations"][0]["file"].split("/")[-1].startswith("bad_")


def test_check_encoding_cuts_a_page_that_is_too_big(fake_mod_root):
    focus_dir = fake_mod_root / "common" / "national_focus"
    files = []
    for i in range(2_000):
        (focus_dir / f"bom_{i:04d}.txt").write_bytes(b"\xef\xbb\xbf")
        files.append(f"common/national_focus/bom_{i:04d}.txt")

    result = check_encoding(fake_mod_root, files=files, limit=2_000)

    assert result["ok"] is True
    assert result["total"] == 2_000
    assert result["returned"] == len(result["violations"]) > 0
    assert result["violations_dropped"] == 2_000 - result["returned"]
    assert result["truncated"] is True
    assert result["size_truncated"] is True
    assert len(json.dumps(result).encode("utf-8")) <= BUDGET_BYTES


def test_many_missing_files_do_not_truncate_empty_violations(fake_mod_root):
    files = ["common/national_focus/test.txt"] + ["missing/unknown_file.txt"] * 2_000
    result = check_encoding(fake_mod_root, files=files)

    assert result["missing_dropped"] == 2_000 - len(result["missing"]) > 0
    assert result["violations"] == []
    assert result["truncated"] is False


def test_check_encoding_walks_submod_files_once(fake_mod_root, tmp_path):
    submod = tmp_path / "Overlay"
    target = submod / "common" / "national_focus" / "overlay.txt"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"\xef\xbb\xbf" + b"focus_tree = {}\n")

    call_check_encoding = cast(Any, check_encoding)
    result = call_check_encoding(fake_mod_root, submod_root=submod)

    assert result["total"] == 1
    assert result["violations"][0]["file"] == "common/national_focus/overlay.txt"


def test_check_encoding_overlay_duplicate_relpath_walked_once(fake_mod_root, tmp_path):
    submod = tmp_path / "Overlay"
    for root in (submod, fake_mod_root):
        shared = root / "common" / "national_focus" / "shared.txt"
        shared.parent.mkdir(parents=True, exist_ok=True)
        shared.write_bytes(b"\xef\xbb\xbf" + b"focus_tree = {}\n")
    # rglob also yields directories named like the pattern; they must be skipped.
    not_a_file = fake_mod_root / "events" / "fake_event.txt"
    not_a_file.mkdir(exist_ok=True)

    call_check_encoding = cast(Any, check_encoding)
    result = call_check_encoding(fake_mod_root, submod_root=submod)

    shared_violations = [
        v for v in result["violations"] if v["file"] == "common/national_focus/shared.txt"
    ]
    assert len(shared_violations) == 1


def test_detects_bom_on_txt(fake_mod_root):
    # Inject a BOM into a .txt file to ensure it's flagged.
    txt = fake_mod_root / "common" / "national_focus" / "test.txt"
    data = txt.read_bytes()
    txt.write_bytes(b"\xef\xbb\xbf" + data)

    r = check_encoding(fake_mod_root)
    rels = {v["file"] for v in r["violations"]}
    assert any("test.txt" in rel for rel in rels)
    v = next(v for v in r["violations"] if "test.txt" in v["file"])
    assert v["expected"] == "no-bom"
    assert v["actual"] == "bom"


def test_check_encoding_counts_a_repeated_file_once(fake_mod_root):
    txt = fake_mod_root / "common" / "national_focus" / "test.txt"
    txt.write_bytes(b"\xef\xbb\xbf" + txt.read_bytes())

    r = check_encoding(
        fake_mod_root,
        files=["common/national_focus/test.txt", "./common/national_focus/test.txt"],
    )

    assert r["checked"] == 1
    assert [v["file"] for v in r["violations"]] == ["common/national_focus/test.txt"]


def test_detects_missing_bom_on_loc_yml(fake_mod_root):
    yml = fake_mod_root / "localisation" / "english" / "test_l_english.yml"
    data = yml.read_bytes()
    # Strip BOM if present
    if data.startswith(b"\xef\xbb\xbf"):
        yml.write_bytes(data[3:])

    r = check_encoding(fake_mod_root)
    bad = [v for v in r["violations"] if v["file"].endswith("test_l_english.yml")]
    assert bad and bad[0]["expected"] == "bom"


def test_check_encoding_reports_a_limit_it_cannot_read(fake_mod_root):
    assert check_encoding(fake_mod_root, limit="many") == {
        "ok": False,
        "error": "limit must be an integer, got 'many'",
    }


def test_check_encoding_skips_a_listed_file_that_is_missing(fake_mod_root):
    bad = fake_mod_root / "common" / "national_focus" / "test.txt"
    bad.write_bytes(b"\xef\xbb\xbf" + bad.read_bytes())
    files = ["common/national_focus/gone.txt", "common/national_focus/test.txt"]

    result = check_encoding(fake_mod_root, files=files)

    assert [v["file"] for v in result["violations"]] == ["common/national_focus/test.txt"]


def test_check_encoding_reports_missing_requested_files(fake_mod_root):
    out = check_encoding(
        fake_mod_root, files=["common/national_focus/test.txt", "common/national_focus/typo.txt"]
    )

    assert out["ok"] is True
    assert out["checked"] == 1
    assert out["missing"] == ["common/national_focus/typo.txt"]


def test_check_encoding_does_not_count_directories_or_external_files(fake_mod_root):
    outside = fake_mod_root.parent / "other.txt"
    outside.write_text("outside")
    out = check_encoding(fake_mod_root, files=["events", "../other.txt"])
    assert out["ok"] is False
    assert out["missing"] == ["events", "../other.txt"]


def test_empty_file_list_does_not_scan_the_whole_mod(fake_mod_root):
    assert check_encoding(fake_mod_root, files=[])["checked"] == 0


def test_check_encoding_reports_unreadable_files(fake_mod_root, monkeypatch):
    path = "events/test_events.txt"

    def denied(*args, **kwargs):
        raise PermissionError("cannot read")

    monkeypatch.setattr("md_mcp.analysis.encoding.open", denied, raising=False)
    out = check_encoding(fake_mod_root, files=[path])
    assert not out["ok"]
    assert out["checked"] == 0
    assert out["unreadable"] == [path]


def test_check_encoding_fails_when_no_requested_file_exists(fake_mod_root):
    out = check_encoding(fake_mod_root, files=["typo.txt"])

    assert out["ok"] is False
    assert out["missing"] == ["typo.txt"]
