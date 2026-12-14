"""MIO inheritance, invalid chains and paging across the cache boundary."""

from md_mcp.indexes import MioIndex
from md_mcp.tools.resolver_tools import resolve_mio_tool
from md_mcp.util.response import BUDGET_BYTES
from tests.support.indexes import force_refresh, write_stepped
from tests.support.mcp_protocol import mcp_result_size


def test_template_edits_update_inherited_gates_and_traits(tmp_path, cache_dir):
    mod = tmp_path / "mod"
    overlay = tmp_path / "overlay"
    template = mod / MioIndex.subdir / "MD_generic_organizations.txt"
    base = """generic_root = {
        allowed = { always = no }
        visible = { has_war = yes }
        available = { always = yes }
        initial_trait = { name = start }
        trait = { token = first }
        trait = { token = second }
        trait = { token = third }
    }"""
    write_stepped(template, base, 1)
    child = "MD_TST_organizations.txt"
    write_stepped(mod / MioIndex.subdir / child, "TST_org = { include = wrong }", 1)
    write_stepped(
        overlay / MioIndex.subdir / child,
        """middle = {
            include = generic_root
            delete_included_values = { available initial_trait }
            remove_trait = { second }
            override_trait = { token = first }
            add_trait = { token = fourth }
        }
        TST_org = { include = middle allowed = { tag = TST } }""",
        1,
    )
    index = MioIndex(mod, cache_dir, submod_root=overlay)
    result = resolve_mio_tool("TST_org", index, limit=2)
    assert result["include_chain"] == ["middle", "generic_root"]
    assert result["gates"] == {
        "allowed": {"source": "TST_org", "summary": "{ tag = TST }"},
        "visible": {"source": "generic_root", "summary": "{ has_war = yes }"},
    }
    assert result["initial_trait_source"] is None
    assert result["traits_total"] == 3 and result["traits_truncated"]
    assert result["traits"] == [
        {"token": "first", "source": "generic_root", "overridden_by": "middle"},
        {"token": "third", "source": "generic_root"},
    ]
    warm = MioIndex(mod, cache_dir, submod_root=overlay)
    tail = resolve_mio_tool("TST_org", warm, offset=2)
    assert tail["traits"] == [{"token": "fourth", "source": "middle"}]
    assert not tail["traits_truncated"]
    write_stepped(template, base.replace("has_war", "is_female_leader"), 2)
    force_refresh(warm)
    refreshed = resolve_mio_tool("TST_org", warm)
    assert "is_female_leader" in refreshed["gates"]["visible"]["summary"]


def test_cycles_and_missing_includes_never_publish_partial_inheritance(tmp_path, cache_dir):
    root = tmp_path / MioIndex.subdir
    write_stepped(root / "a.txt", "a = { include = b } b = { include = a } c = { include = x }", 1)
    write_stepped(root / "bad.txt", "x = {", 1)
    index = MioIndex(tmp_path, cache_dir)
    cycle = resolve_mio_tool("a", index)
    assert not cycle["ok"] and cycle["error"] == "MIO include cycle"
    assert cycle["target"] == "a" and cycle["include_chain"] == ["b"]
    assert "gates" not in cycle
    missing = resolve_mio_tool("c", index)
    assert not missing["ok"] and missing["target"] == "x"
    assert missing["index_errors"]["total"] == 1
    assert "traits" not in missing


def test_large_tree_keeps_a_resumable_page(tmp_path, cache_dir):
    traits = "".join(f"trait = {{ token = item_{i} }}\n" for i in range(1500))
    write_stepped(tmp_path / MioIndex.subdir / "org.txt", "org = {" + traits + "}", 1)
    index = MioIndex(tmp_path, cache_dir)
    page = resolve_mio_tool("org", index, limit=1500)
    assert mcp_result_size(page) <= BUDGET_BYTES
    assert page["traits_total"] == 1500 and page["traits_truncated"]
    count = page["traits_returned"]
    assert 0 < count == len(page["traits"]) < 1500
    assert resolve_mio_tool("org", index, offset=count)["traits"][0]["token"] == f"item_{count}"
