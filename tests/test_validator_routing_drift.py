"""Integration contract between lint auto-routing and upstream CI routing.

Expected values come from upstream's live definitions. A copied list only says that
Millennium-Dawn changed, not that the server stopped following it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from md_mcp.tools.lint_validators import (
    AUTO_ROUTING_EXCLUDED,
    _upstream_args,
    _upstream_routing,
    select_validators,
)
from md_mcp.validators import SLOW_VALIDATORS, available_validators


def _probe(pattern: str) -> str:
    return pattern.replace("**", "__routing_probe").replace("*", "routing_probe")


@pytest.mark.integration
def test_auto_routing_matches_current_upstream_groups(real_mod_root):
    routing = _upstream_routing(str(real_mod_root.resolve()))
    assert routing is not None
    batches, change_groups = routing
    available = {info.name for info in available_validators(real_mod_root)}
    excluded = {
        Path(script).stem.removeprefix("validate_").replace("-", "_")
        for script in batches._IMPACT_EXCLUDED_SCRIPTS
    }

    # Exercise representative files from every current CI group. The expected
    # set is computed from upstream's live specs and classifier, not a copied
    # list that can drift independently.
    covered_groups = set()
    for spec in batches.ALL_SPECS:
        for group in spec.groups:
            patterns = change_groups.GROUP_PATTERNS[group]
            probe = _probe(patterns[0])
            changed = change_groups.classify([probe])
            assert changed[group] is True, f"upstream does not classify {probe} as {group}"
            selected = {
                Path(candidate.script).stem.removeprefix("validate_").replace("-", "_")
                for candidate in batches.ALL_SPECS
                if set(candidate.groups).intersection(
                    name for name, value in changed.items() if value is True
                )
            }
            expected = (selected - SLOW_VALIDATORS - excluded) & available
            expected -= AUTO_ROUTING_EXCLUDED
            if changed.get("file-paths"):
                expected.add("file_paths")
            if changed.get("style"):
                expected.add("style")
            expected &= available
            actual = set(select_validators([probe], available, mod_root=real_mod_root))
            assert actual == expected, f"auto route drift for {probe}: {actual ^ expected}"
            covered_groups.add(group)

    assert set().union(*(set(s.groups) for s in batches.ALL_SPECS)) <= covered_groups


@pytest.mark.integration
def test_impact_exclusions_and_validator_arguments_follow_upstream(real_mod_root):
    routing = _upstream_routing(str(real_mod_root.resolve()))
    assert routing is not None
    batches, _groups = routing
    available = {info.name for info in available_validators(real_mod_root)}
    excluded_names = {
        Path(script).stem.removeprefix("validate_").replace("-", "_")
        for script in batches._IMPACT_EXCLUDED_SCRIPTS
    }
    for script in batches._IMPACT_EXCLUDED_SCRIPTS:
        assert (
            select_validators([f"tools/validation/{script}"], available, mod_root=real_mod_root)
            == []
        )
    run_all = set(select_validators(None, available, mod_root=real_mod_root))
    assert not (excluded_names & available & run_all)

    expected_args = {
        Path(spec.script).stem.removeprefix("validate_").replace("-", "_"): tuple(spec.args)
        for spec in (*batches.ALL_SPECS, *batches.IMPACT_ONLY_SPECS)
        if spec.args
    }
    assert _upstream_args(real_mod_root) == expected_args


@pytest.mark.integration
@pytest.mark.parametrize(
    "path",
    [
        "tools/validation/validate_decisions.py",
        "tools/shared_utils.py",
        "tools/report_lib/foo.py",
    ],
)
def test_tooling_auto_selection_matches_upstream_impact_selector(real_mod_root, path):
    routing = _upstream_routing(str(real_mod_root.resolve()))
    assert routing is not None
    batches, _groups = routing
    available = {info.name for info in available_validators(real_mod_root)}
    selected, adhoc = batches.select_for_changed_files([path])
    expected = {
        Path(spec.script).stem.removeprefix("validate_").replace("-", "_")
        for spec in [*selected, *adhoc]
    }
    excluded = {
        Path(script).stem.removeprefix("validate_").replace("-", "_")
        for script in batches._IMPACT_EXCLUDED_SCRIPTS
    }
    expected -= SLOW_VALIDATORS | AUTO_ROUTING_EXCLUDED | excluded
    expected &= available

    actual = set(select_validators([path], available, mod_root=real_mod_root))

    assert actual == expected
