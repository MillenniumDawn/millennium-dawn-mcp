"""Named AI strategies, not the nested ai_strategy directives."""

from functools import partial

from ..paradox.nodes import Node, symbol_or_str
from ..paradox.schema import summarize_fields
from .base import ParsedTxtIndex
from .definitions import parse_named_blocks_file


def _strategy_fields(node: Node, text: str) -> dict:
    allowed = node.get("allowed")
    tag = symbol_or_str(allowed.get("original_tag") or allowed.get("tag")) if allowed else None
    return {"tag": tag, **summarize_fields(node, text, "enable")}


class AiStrategyIndex(ParsedTxtIndex):
    """Named strategies in `common/ai_strategy`, with the country `allowed` limits them to."""

    cache_name = "ai_strategy"
    subdir = "common/ai_strategy"
    parser_fn = staticmethod(
        partial(parse_named_blocks_file, kind="ai_strategy", project=_strategy_fields)
    )
    track_parse_errors = True
