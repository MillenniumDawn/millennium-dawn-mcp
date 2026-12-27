"""Decision index — decision_id ↔ file/category lookup."""

from __future__ import annotations

import logging
from functools import partial
from pathlib import Path

from ..paradox import parse_string
from ..paradox.nodes import Node
from ..paradox.schema import extract_decision_records, is_ai_only_decision, summarize_fields
from ..util.encoding import read_text
from .base import ParsedTxtIndex, ParseResult
from .definitions import parse_named_blocks_file

logger = logging.getLogger(__name__)


def _parse_decision_file(
    abs_path: str, relpath: str, close_blocks_at_eof: bool = False
) -> ParseResult:
    """Vanilla-root files get parser EOF recovery; mod files stay strict."""
    try:
        text = read_text(abs_path)
    except OSError as e:
        logger.warning("decision index: cannot read %s: %s", abs_path, e)
        return ParseResult.failed("read", e)
    try:
        root = parse_string(
            text, error_prefix=f"In file {relpath}:\n", close_blocks_at_eof=close_blocks_at_eof
        )
        return ParseResult(extract_decision_records(root, source=text))
    except Exception as e:
        logger.warning("decision index: parse failed for %s: %s", relpath, e)
        return ParseResult.failed("parse", e)


def _decision_file(path: Path) -> bool:
    return "/common/decisions/categories/" not in f"/{path.as_posix()}"


class DecisionIndex(ParsedTxtIndex):
    """Decisions by id, with their category and a summary of cost, timer and conditions."""

    cache_version = 5
    file_predicate = staticmethod(_decision_file)
    cache_name = "decision"
    subdir = "common/decisions"
    parser_fn = staticmethod(_parse_decision_file)
    track_parse_errors = True
    tag_indexed = True


def _category_fields(node: Node, text: str) -> dict:
    return {
        "parsed": summarize_fields(node, text, "allowed", "visible", "icon"),
        "ai_only": is_ai_only_decision(node),
    }


class DecisionCategoryIndex(ParsedTxtIndex):
    """Category definitions, which live in their own `categories` folder."""

    cache_name = "decision_category"
    cache_version = 2
    subdir = "common/decisions/categories"
    parser_fn = staticmethod(
        partial(parse_named_blocks_file, kind="decision_category", project=_category_fields)
    )
    track_parse_errors = True
