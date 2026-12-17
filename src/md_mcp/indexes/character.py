"""Character and leader-trait indexes."""

from __future__ import annotations

from functools import partial

from .base import ParsedTxtIndex
from .definitions import parse_named_blocks_file, parse_trait_file


class CharacterIndex(ParsedTxtIndex):
    """Index character definitions from ``common/characters``."""

    # v2: parser accepts leading-+ numbers, acute-initial symbols and anonymous
    # blocks, and vanilla files parse with EOF recovery — cached records rebuild.
    cache_version = 3
    cache_name = "character"
    subdir = "common/characters"
    parser_fn = staticmethod(
        partial(parse_named_blocks_file, kind="character", wrapper="characters")
    )
    tag_indexed = True
    source_tag_indexed = True


class TraitIndex(ParsedTxtIndex):
    """Index country and unit leader traits."""

    # v2: parser accepts leading-+ numbers, acute-initial symbols and anonymous
    # blocks, and vanilla files parse with EOF recovery — cached records rebuild.
    cache_version = 3
    cache_name = "trait"
    subdirs = ("common/country_leader", "common/unit_leader")
    parser_fn = staticmethod(parse_trait_file)
    tag_indexed = True
    source_tag_indexed = True
