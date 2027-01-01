"""Settings loading: precedence of explicit argument, environment, and config file."""

from __future__ import annotations

import dataclasses
import sys

import pytest

from md_mcp import __version__, config
from md_mcp.server import main
from md_mcp.util.pathing import ModRootNotFound
from tests.support.mod import make_mod_root


def test_malformed_config_file_fails_loudly(tmp_path, monkeypatch):
    bad = tmp_path / "config.toml"
    bad.write_text("this is not = valid = toml", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", bad)
    with pytest.raises(RuntimeError, match="Could not load configuration file"):
        config._load_file_config()


def test_backslashes_in_the_config_file_get_a_hint(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text('mod_root = "C:\\Users\\me\\Millennium-Dawn"\n', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    with pytest.raises(RuntimeError, match="in single quotes"):
        config._load_file_config()


def test_unknown_config_keys_are_named(tmp_path, monkeypatch, caplog):
    root = make_mod_root(tmp_path / "Mod")
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f"modroot = '{root}'\nmod_root = '{root}'\n[server]\nloc_langs = 'de'\n",
        encoding="utf-8-sig",
    )
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    monkeypatch.delenv("MD_MOD_ROOT", raising=False)

    assert config.load().mod_root == root

    [warning] = caplog.messages
    assert f"Unknown settings in {cfg} are ignored: modroot, server." in warning


def test_env_mod_root_wins_over_config_file(tmp_path, monkeypatch):
    env_root = make_mod_root(tmp_path / "EnvMod")
    file_root = make_mod_root(tmp_path / "FileMod")
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'mod_root = "{file_root.as_posix()}"\n', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    monkeypatch.setenv("MD_MOD_ROOT", str(env_root))
    assert config.load().mod_root == env_root


def test_explicit_mod_root_wins_over_env(tmp_path, monkeypatch):
    explicit_root = make_mod_root(tmp_path / "ExplicitMod")
    env_root = make_mod_root(tmp_path / "EnvMod")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "no-such-config.toml")
    monkeypatch.setenv("MD_MOD_ROOT", str(env_root))
    assert config.load(str(explicit_root)).mod_root == explicit_root


@pytest.mark.parametrize("source", ["--mod-root", "MD_MOD_ROOT", "mod_root"])
def test_a_wrong_mod_root_is_an_error_even_inside_a_checkout(tmp_path, monkeypatch, source):
    checkout = make_mod_root(tmp_path / "Millennium-Dawn")
    wrong = tmp_path / "md_wrok"
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    monkeypatch.delenv("MD_MOD_ROOT", raising=False)
    monkeypatch.chdir(checkout)
    if source == "MD_MOD_ROOT":
        monkeypatch.setenv("MD_MOD_ROOT", str(wrong))
    elif source == "mod_root":
        cfg.write_text(f"mod_root = '{wrong}'\n", encoding="utf-8")
        source = f"mod_root in {cfg}"

    with pytest.raises(ModRootNotFound) as exc:
        config.load(str(wrong) if source == "--mod-root" else None)

    assert str(exc.value).startswith(f"{source} is not a Millennium-Dawn checkout: {wrong}\n")


def test_empty_mod_root_does_not_fall_back_to_a_lower_priority_setting(tmp_path, monkeypatch):
    checkout = make_mod_root(tmp_path / "Millennium-Dawn")
    monkeypatch.chdir(checkout)
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    cfg.write_text(f"mod_root = '{checkout}'\n", encoding="utf-8")
    monkeypatch.setenv("MD_MOD_ROOT", str(checkout))
    with pytest.raises(ModRootNotFound, match="--mod-root must be a nonempty path"):
        config.load("")

    monkeypatch.setenv("MD_MOD_ROOT", "")
    with pytest.raises(ModRootNotFound, match="MD_MOD_ROOT must be a nonempty path"):
        config.load()


@pytest.mark.parametrize("value", ['""', '"  "', "false", "123"])
def test_invalid_config_root_does_not_trigger_discovery(tmp_path, monkeypatch, value):
    monkeypatch.chdir(make_mod_root(tmp_path / "Millennium-Dawn"))
    monkeypatch.delenv("MD_MOD_ROOT", raising=False)
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    cfg.write_text(f"mod_root = {value}\n", encoding="utf-8")

    with pytest.raises(ModRootNotFound) as exc:
        config.load()
    assert str(exc.value) == f"mod_root in {cfg} must be a nonempty path"


def test_unrecognized_validator_mode_fails_loudly(tmp_path, monkeypatch):
    root = make_mod_root(tmp_path / "Mod")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "no-such-config.toml")
    monkeypatch.setenv("MD_MCP_VALIDATOR_MODE", "in-process")
    with pytest.raises(RuntimeError, match="in-process"):
        config.load(str(root))


@pytest.mark.parametrize(
    ("setting", "expected"),
    [("subprocess", "isolated"), ("isolated", "isolated"), ("in_process", "in_process")],
)
def test_load_resolves_the_subprocess_mode_alias(tmp_path, monkeypatch, setting, expected):
    root = make_mod_root(tmp_path / "Mod")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "no-such-config.toml")
    monkeypatch.setenv("MD_MCP_VALIDATOR_MODE", setting)
    assert config.load(str(root)).validator_mode == expected

    cfg = tmp_path / "config.toml"
    cfg.write_text(f'validator_mode = "{setting}"\n', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    monkeypatch.delenv("MD_MCP_VALIDATOR_MODE")
    assert config.load(str(root)).validator_mode == expected


def test_submod_root_loads_from_env_and_moves_default_cache(tmp_path, monkeypatch):
    root = make_mod_root(tmp_path / "Mod")
    submod = tmp_path / "Overlay"
    submod.mkdir()
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "no-such-config.toml")
    monkeypatch.setenv("MD_MCP_SUBMOD_ROOT", str(submod))
    settings = config.load(str(root))
    assert vars(settings)["submod_root"] == submod.resolve()
    assert settings.cache_dir == submod / config.DEFAULT_CACHE_DIRNAME


def test_submod_root_loads_from_toml_without_mod_layout(tmp_path, monkeypatch):
    root = make_mod_root(tmp_path / "Mod")
    submod = tmp_path / "OverlayOnly"
    submod.mkdir()
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'mod_root = "{root.as_posix()}"\nsubmod_root = "{submod.as_posix()}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    monkeypatch.delenv("MD_MCP_SUBMOD_ROOT", raising=False)
    settings = config.load()
    assert vars(settings)["submod_root"] == submod.resolve()


def test_uploads_dir_is_optional_and_env_overrides_toml(tmp_path, monkeypatch):
    root = make_mod_root(tmp_path / "Mod")
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    monkeypatch.delenv("MD_MCP_UPLOADS_DIR", raising=False)
    assert config.load(root).uploads_dir is None
    cfg.write_text(f'uploads_dir = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    assert config.load(root).uploads_dir == tmp_path.resolve()
    uploads = tmp_path / "uploads"
    monkeypatch.setenv("MD_MCP_UPLOADS_DIR", str(uploads))
    with pytest.raises(RuntimeError, match="uploads_dir must be an existing directory"):
        config.load(root)
    uploads.mkdir()
    assert config.load(root).uploads_dir == uploads.resolve()


def test_invalid_submod_root_fails_loudly(tmp_path, monkeypatch):
    root = make_mod_root(tmp_path / "Mod")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "no-such-config.toml")
    with pytest.raises(RuntimeError, match="existing directory"):
        config.load(str(root), **{"submod_root": str(tmp_path / "missing-overlay")})


@pytest.mark.parametrize("exists", [True, False])
def test_vanilla_path_is_set_only_when_hoi4_path_is_a_directory(
    tmp_path, monkeypatch, caplog, exists
):
    root = make_mod_root(tmp_path / "Mod")
    vanilla = tmp_path / "Hearts of Iron IV"
    if exists:
        vanilla.mkdir()
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "no-such-config.toml")
    monkeypatch.setenv("HOI4_PATH", str(vanilla))

    assert config.load(str(root)).vanilla_path == (vanilla.resolve() if exists else None)
    assert [str(vanilla) in message for message in caplog.messages] == ([] if exists else [True])


def _run_cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["md-mcp", *args])
    with pytest.raises(SystemExit) as stop:
        main()
    return stop.value.code


def test_doctor_prints_every_setting(tmp_path, monkeypatch, capsys):
    root = make_mod_root(tmp_path / "Mod")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "no-such-config.toml")

    assert _run_cli(monkeypatch, "doctor", "--mod-root", str(root)) == 0

    printed = [line.split(":")[0] for line in capsys.readouterr().out.splitlines()]
    assert sorted(printed) == sorted(field.name for field in dataclasses.fields(config.Settings))


def test_a_configuration_error_ends_with_its_message(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "no-such-config.toml")

    code = _run_cli(monkeypatch, "doctor", "--mod-root", str(tmp_path))

    assert str(code).startswith(f"md-mcp: --mod-root is not a Millennium-Dawn checkout: {tmp_path}")


def test_version_option(monkeypatch, capsys):
    assert _run_cli(monkeypatch, "--version") == 0
    assert capsys.readouterr().out == f"md-mcp {__version__}\n"
