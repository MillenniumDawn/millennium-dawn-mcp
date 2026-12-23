"""suggest_focus_position: free slots under a parent, clear of collisions and spacing."""

from __future__ import annotations

from pathlib import Path

import pytest

from md_mcp.analysis.focus_layout import focus_layout
from md_mcp.analysis.focus_slot import suggest_focus_position
from md_mcp.indexes import FocusIndex

REL = "common/national_focus/tst.txt"


def _focus(ident: str, x: float, y: int, *, relative: str = "", requires: str = "") -> str:
    lines = [f"\tfocus = {{\n\t\tid = {ident}\n\t\tx = {x}\n\t\ty = {y}\n"]
    if relative:
        lines.append(f"\t\trelative_position_id = {relative}\n")
    if requires:
        lines.append(f"\t\tprerequisite = {{ focus = {requires} }}\n")
    lines.append("\t}\n")
    return "".join(lines)


def _mod(tmp_path: Path, *focuses: str) -> tuple[Path, FocusIndex]:
    path = tmp_path / REL
    path.parent.mkdir(parents=True)
    path.write_text("focus_tree = {\n\tid = tst_tree\n" + "".join(focuses) + "}\n", "utf-8")
    return tmp_path, FocusIndex(tmp_path, tmp_path / ".cache", None)


def test_suggests_the_column_under_the_parent_when_the_row_is_empty(tmp_path):
    root, index = _mod(tmp_path, _focus("TST_root", 10, 0))

    result = suggest_focus_position(root, index, "TST_root", count=1)

    assert result["ok"] is True and result["file"] == REL and result["trees"] == ["tst_tree"]
    assert result["parent_position"] == {"x": 10.0, "y": 0.0}
    assert result["suggestions"] == [
        {"x": 10.0, "y": 1.0, "relative_position_id": "TST_root", "relative_x": 0, "relative_y": 1}
    ]


def test_steps_around_children_and_keeps_suggestions_apart(tmp_path):
    root, index = _mod(
        tmp_path,
        _focus("TST_root", 10, 0),
        _focus("TST_left", -1, 1, relative="TST_root", requires="TST_root"),
        _focus("TST_right", 1, 1, relative="TST_root", requires="TST_root"),
    )

    result = suggest_focus_position(root, index, "TST_root", count=3)

    assert [s["relative_x"] for s in result["suggestions"]] == [3, -3, 5]
    assert result["children_total"] == 2
    assert [c["id"] for c in result["children"]] == ["TST_left", "TST_right"]


@pytest.mark.parametrize("root_x", [4, 4.5])
def test_every_suggestion_is_clear_in_focus_layout(tmp_path, root_x):
    focuses = [_focus("TST_root", root_x, 2), _focus("TST_near", 4, 3), _focus("TST_far", 19.5, 3)]
    focuses += [_focus(f"TST_c{n}", 6 + n * 2, 3) for n in range(3)]
    root, index = _mod(tmp_path, *focuses)
    before = focus_layout(root, file=REL)
    assert before["collisions_total"] == 0 and before["spacing_warnings_total"] == 0
    suggestions = suggest_focus_position(root, index, "TST_root", count=8)["suggestions"]

    added = [
        _focus(f"TST_new{n}", s["relative_x"], s["relative_y"], relative="TST_root")
        for n, s in enumerate(suggestions)
    ]
    (root / REL).write_text(
        "focus_tree = {\n\tid = tst_tree\n" + "".join(focuses + added) + "}\n", "utf-8"
    )
    layout = focus_layout(root, file=REL)

    assert len(suggestions) == 8
    assert layout["collisions_total"] == 0 and layout["spacing_warnings_total"] == 0


def test_a_full_row_points_to_the_next_one(tmp_path):
    row = [_focus(f"TST_f{n}", n, 2) for n in range(-60, 62, 2)]
    root, index = _mod(tmp_path, _focus("TST_root", 0, 0), *row)

    result = suggest_focus_position(root, index, "TST_root", below=2)

    assert result["ok"] is True and result["suggestions"] == []
    assert result["hint"].endswith("try below=3.")


def test_below_picks_a_lower_row(tmp_path):
    root, index = _mod(tmp_path, _focus("TST_root", 0, 0), _focus("TST_other", 0, 2))

    result = suggest_focus_position(root, index, "TST_root", count=1, below=2)

    assert result["suggestions"][0]["relative_x"] in (2, -2)
    assert result["suggestions"][0]["y"] == 2.0


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"parent": "TST_missing"}, "Focus not found"),
        ({"parent": "TST_root", "below": 0}, "below must be at least 1"),
        ({"parent": "TST_root", "count": "many"}, "count must be an integer"),
        ({"parent": "TST_missing", "file": REL}, "Focus not in file"),
        ({"parent": "TST_orphan"}, "Parent position does not resolve"),
    ],
)
def test_reports_bad_input(tmp_path, kwargs, error):
    root, index = _mod(
        tmp_path, _focus("TST_root", 0, 0), _focus("TST_orphan", 1, 1, relative="TST_gone")
    )

    result = suggest_focus_position(root, index, **kwargs)

    assert result["ok"] is False and error in result["error"]


def test_a_shared_parent_is_checked_in_every_tree_that_imports_it(tmp_path):
    shared = tmp_path / "common/national_focus/shared.txt"
    shared.parent.mkdir(parents=True)
    shared.write_text(
        "shared_focus = {\n\tid = SHR_root\n\tx = 10\n\ty = 0\n}\n"
        "shared_focus = {\n\tid = SHR_next\n\tx = 0\n\ty = 1\n"
        "\trelative_position_id = SHR_root\n\tprerequisite = { focus = SHR_root }\n}\n",
        "utf-8",
    )
    for tag, child_x in (("AAA", 12), ("BBB", 8)):
        (tmp_path / f"common/national_focus/{tag}.txt").write_text(
            f"focus_tree = {{\n\tid = {tag}_tree\n\tshared_focus = SHR_root\n"
            + _focus(f"{tag}_taken", child_x, 2)
            + "}\n",
            "utf-8",
        )
    (tmp_path / "common/national_focus/CCC.txt").write_text(
        "focus_tree = {\n\tid = CCC_tree\n" + _focus("CCC_alone", 10, 2) + "}\n", "utf-8"
    )
    index = FocusIndex(tmp_path, tmp_path / ".cache", None)

    result = suggest_focus_position(tmp_path, index, "SHR_next", count=2)

    assert result["trees"] == ["AAA_tree", "BBB_tree"]
    assert result["parent_position"] == {"x": 10.0, "y": 1.0}
    # 12 and 8 are taken in one tree each, so 10 is the only near column free in both.
    assert [s["x"] for s in result["suggestions"]] == [10.0, 14.0]
    one = suggest_focus_position(tmp_path, index, "SHR_next", file="common/national_focus/AAA.txt")
    assert one["trees"] == ["AAA_tree"]


def test_a_shared_parent_beside_a_tree_is_still_checked_in_other_files(tmp_path):
    root = tmp_path / "common/national_focus"
    root.mkdir(parents=True)
    importing = "focus_tree = {{\n\tid = {}_tree\n\tshared_focus = SHR_root\n{}}}\n"
    (root / "AAA.txt").write_text(
        "shared_focus = {\n\tid = SHR_root\n\tx = 10\n\ty = 0\n}\n" + importing.format("AAA", ""),
        "utf-8",
    )
    (root / "BBB.txt").write_text(importing.format("BBB", _focus("BBB_taken", 10, 1)), "utf-8")
    index = FocusIndex(tmp_path, tmp_path / ".cache", None)

    result = suggest_focus_position(tmp_path, index, "SHR_root", count=1)
    only = suggest_focus_position(tmp_path, index, "SHR_root", file="common/national_focus/AAA.txt")

    assert result["trees"] == ["AAA_tree", "BBB_tree"]
    assert result["suggestions"][0]["x"] == 12.0
    assert only["trees"] == ["AAA_tree"]
