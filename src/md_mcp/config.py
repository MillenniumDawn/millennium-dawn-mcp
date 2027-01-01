"""Server configuration: mod-root, optional submod overlay, vanilla path, cache dir.

CLI flags > env vars > config file > defaults. Loaded once at startup and passed
into the index and tool layers.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .indexes.localisation import normalise_loc_langs
from .util.pathing import find_mod_root

logger = logging.getLogger(__name__)

CONFIG_PATH = Path.home() / ".config" / "md-mcp" / "config.toml"
CONFIG_KEYS = frozenset(
    {
        "mod_root",
        "submod_root",
        "hoi4_path",
        "cache_dir",
        "uploads_dir",
        "validator_mode",
        "default_lang",
        "loc_langs",
    }
)
DEFAULT_CACHE_DIRNAME = ".md-mcp-cache"
VALIDATOR_MODES = {"isolated", "in_process", "subprocess"}  # subprocess = alias for isolated


@dataclass
class Settings:
    """Resolved server configuration, built once at startup by `load`."""

    mod_root: Path
    vanilla_path: Optional[Path]
    cache_dir: Path
    validator_mode: str = "isolated"  # or "in_process"
    default_lang: str = "en"
    submod_root: Optional[Path] = None
    # ISO codes of the loc languages to index. Empty means "just `default_lang`".
    # English is always included: every miss falls back to it, and an unindexed
    # fallback would cost a serial scan of the whole English tree per server start.
    loc_langs: tuple[str, ...] = ()
    uploads_dir: Optional[Path] = None

    def __post_init__(self) -> None:
        langs = tuple(self.loc_langs) or (self.default_lang.lower(),)
        if "en" not in langs:
            langs = (*langs, "en")
        self.loc_langs = langs


def _optional_dir(name: str, setting: str | Path | None) -> Path | None:
    if not setting:
        return None
    candidate = Path(setting).expanduser().resolve()
    if not candidate.is_dir():
        raise RuntimeError(f"{name} must be an existing directory: {candidate}")
    return candidate


def load(mod_root: str | Path | None = None, submod_root: str | Path | None = None) -> Settings:
    """Resolve all settings. Explicit roots take precedence over env/config."""
    file_cfg = _load_file_config()

    root_setting, root_source = next(
        (
            (value, source)
            for value, source in (
                (mod_root, "--mod-root"),
                (os.environ.get("MD_MOD_ROOT"), "MD_MOD_ROOT"),
                (file_cfg.get("mod_root"), f"mod_root in {CONFIG_PATH}"),
            )
            if value is not None
        ),
        (None, ""),
    )
    root = find_mod_root(root_setting, source=root_source)

    submod_setting = (
        submod_root or os.environ.get("MD_MCP_SUBMOD_ROOT") or file_cfg.get("submod_root")
    )
    submod = _optional_dir("submod_root", submod_setting)

    # Vanilla support is opt-in. Reason: indexing vanilla doubles cold-build time and
    # forces a full reparse if the cache was built without it. Users rarely need
    # vanilla content for mod work — and when they do, they set `HOI4_PATH` or
    # `hoi4_path` in the config file explicitly.
    vanilla: Optional[Path] = None
    vanilla_setting = os.environ.get("HOI4_PATH") or file_cfg.get("hoi4_path")
    if vanilla_setting:
        candidate = Path(vanilla_setting).expanduser().resolve()
        if candidate.is_dir():
            vanilla = candidate
        else:
            logger.warning("HOI4_PATH (hoi4_path) is ignored, no such directory: %s", candidate)

    cache_setting = os.environ.get("MD_MCP_CACHE_DIR") or file_cfg.get("cache_dir")
    cache_dir = (
        Path(cache_setting).expanduser().resolve()
        if cache_setting
        else (submod or root) / DEFAULT_CACHE_DIRNAME
    )

    uploads_setting = os.environ.get("MD_MCP_UPLOADS_DIR") or file_cfg.get("uploads_dir")
    uploads_dir = _optional_dir("uploads_dir", uploads_setting)

    validator_mode = os.environ.get("MD_MCP_VALIDATOR_MODE") or file_cfg.get(
        "validator_mode", "isolated"
    )
    if validator_mode not in VALIDATOR_MODES:
        raise RuntimeError(
            f"Invalid validator_mode {validator_mode!r}. Must be one of: "
            f"{', '.join(sorted(VALIDATOR_MODES))}"
        )
    if validator_mode == "subprocess":
        validator_mode = "isolated"

    default_lang = os.environ.get("MD_MCP_DEFAULT_LANG") or file_cfg.get("default_lang", "en")
    loc_langs_setting = os.environ.get("MD_MCP_LOC_LANGS") or file_cfg.get("loc_langs")
    try:
        # An explicit loc_langs must be valid; a derived one (just default_lang) is
        # lenient so an unknown MD_MCP_DEFAULT_LANG cannot stop the server starting.
        loc_langs = normalise_loc_langs(
            loc_langs_setting, default=default_lang, strict=loc_langs_setting is not None
        )
    except (TypeError, ValueError) as e:
        raise RuntimeError(f"Invalid loc_langs: {e}") from e
    if not loc_langs:
        # default_lang is not a known code: index English rather than nothing.
        loc_langs = ("en",)

    return Settings(
        mod_root=root,
        vanilla_path=vanilla,
        cache_dir=cache_dir,
        uploads_dir=uploads_dir,
        submod_root=submod,
        validator_mode=validator_mode,
        default_lang=default_lang,
        loc_langs=loc_langs,
    )


def _load_file_config() -> dict:
    """Load ~/.config/md-mcp/config.toml when present.

    Raises RuntimeError when an existing config file cannot be read or parsed.
    """
    if not CONFIG_PATH.exists():
        return {}
    text = ""
    try:
        text = CONFIG_PATH.read_text(encoding="utf-8-sig")
        settings = tomllib.loads(text)
    except (OSError, ValueError) as e:
        hint = "\nWrite Windows paths with / or in single quotes." if "\\" in text else ""
        raise RuntimeError(f"Could not load configuration file {CONFIG_PATH}: {e}{hint}") from e
    unknown = sorted(settings.keys() - CONFIG_KEYS)
    if unknown:
        logger.warning(
            "Unknown settings in %s are ignored: %s. The known ones are: %s",
            CONFIG_PATH,
            ", ".join(unknown),
            ", ".join(sorted(CONFIG_KEYS)),
        )
    return settings
