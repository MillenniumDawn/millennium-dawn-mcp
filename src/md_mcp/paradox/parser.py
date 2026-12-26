"""HOI4 paradox-script parser.

Ported from `MD-VSCode-Utility-Tool/src/hoiformat/hoiparser.ts`. The structure mirrors
the TS source one-to-one: a recursive-descent over `parseBlockContent` / `parseNode` /
`parseNodeValue`, using a single-token-lookahead tokenizer.

Public entry point:
    * `parse_string(text)` — parse a snippet to a root Node whose `value` is the list of children
      `parse_string(text, close_blocks_at_eof=True)` mirrors the TS `closeBlocksAtEof`
      ParseOptions flag: blocks left open at EOF close there instead of failing the parse
      (the game reads vanilla files this way — see docs/parser.md). Default False keeps
      malformed-input diagnostics strict; the indexes enable it only for vanilla files.
"""

from __future__ import annotations

import gc
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from .lexer import LexError, Tokenizer
from .nodes import Node, SymbolNode, Token


class ParseError(Exception):
    """Raised when input is not valid paradox script. Wraps LexError for the public API."""


_SEPARATORS = (",", ";")
_NAME_BREAKS = (",", ";", "}")
_STRING_ESC_DQUOTE = re.compile(r'\\"')
_STRING_ESC_BSLASH = re.compile(r"\\\\")


_gc_lock = threading.Lock()
_gc_pauses = 0
_gc_was_enabled = False


@contextmanager
def _gc_paused() -> Iterator[None]:
    """Hold off the cyclic garbage collector while a tree is built.

    A tree has no reference cycles, so collections during a parse free nothing,
    yet they took about half the parse time. Parses overlap across threads, so
    only the last one to finish turns the collector back on.
    """
    global _gc_pauses, _gc_was_enabled
    with _gc_lock:
        if _gc_pauses == 0:
            _gc_was_enabled = gc.isenabled()
            gc.disable()
        _gc_pauses += 1
    try:
        yield
    finally:
        with _gc_lock:
            _gc_pauses -= 1
            if _gc_pauses == 0 and _gc_was_enabled:
                gc.enable()


def parse_string(text: str, error_prefix: str = "", *, close_blocks_at_eof: bool = False) -> Node:
    """Parse a snippet of paradox script. Returns the file-root node.

    The root node has name=None, operator=None, and value=list[Node] holding top-level entries.
    """
    with _gc_paused():
        return Node(value=list(_iter_file_nodes(text, error_prefix, close_blocks_at_eof, False)))


def iter_top_level_nodes(
    text: str, error_prefix: str = "", *, close_blocks_at_eof: bool = False
) -> Iterator[Node]:
    """Yield file-level nodes without retaining their nested children."""
    return _iter_file_nodes(text, error_prefix, close_blocks_at_eof, True)


def _iter_file_nodes(
    text: str, error_prefix: str, close_blocks_at_eof: bool, skip_children: bool
) -> Iterator[Node]:
    try:
        tokens = Tokenizer(text, error_prefix)
        yield from _iter_block_content(tokens, close_blocks_at_eof, skip_children)
        if tokens.peek().type != "eof":
            tokens.throw("File content can't be completely parsed")
    except LexError as e:
        raise ParseError(str(e)) from e


def _unescape_string(quoted: str) -> str:
    """Strip surrounding quotes and resolve `\\"` and `\\\\` escapes."""
    inner = quoted[1:-1]
    if "\\" not in inner:
        return inner
    inner = _STRING_ESC_DQUOTE.sub('"', inner)
    inner = _STRING_ESC_BSLASH.sub("\\\\", inner)
    return inner


def _parse_node(tokens: Tokenizer, close_blocks_at_eof: bool, skip_children: bool) -> Node:
    name = tokens.next()
    if name.type not in ("string", "symbol", "number", "date"):
        tokens.throw("Expect name to be symbol, string or number", prev=True)

    next_token = tokens.peek()
    if next_token.type != "operator" or next_token.value in _NAME_BREAKS:
        # Bare keyword (e.g. inside an enum-style block): consume any trailing , or ;
        while next_token.value in _SEPARATORS:
            tokens.next()
            next_token = tokens.peek()

        return Node(
            name=name.value,
            name_token=name,
        )

    # An implicit `name { ... }` block reads as `name = { ... }`.
    operator = "=" if next_token.value == "{" else tokens.next().value

    value, value_end = _parse_node_value(tokens, close_blocks_at_eof, skip_children)

    # Handle `value @attachment` — a symbol followed by another block becomes attachment + block.
    value_attachment: SymbolNode | None = None
    if isinstance(value, SymbolNode) and tokens.peek().value == "{":
        value_attachment = value
        value, value_end = _parse_node_value(tokens, close_blocks_at_eof, skip_children)

    # Skip trailing separators.
    tail = tokens.peek()
    while tail.value in _SEPARATORS:
        tokens.next()
        tail = tokens.peek()

    return Node(
        name=name.value,
        name_token=name,
        operator=operator,
        value=value,
        value_end_token=value_end,
        value_attachment=value_attachment,
    )


def _parse_node_value(
    tokens: Tokenizer, close_blocks_at_eof: bool, skip_children: bool
) -> tuple[str | int | float | SymbolNode | list | None, Token]:
    """Parse one value. Returns it with its last token (the `}` of a block, or the
    eof token when `close_blocks_at_eof` closed an unterminated block there)."""
    next_token = tokens.next()
    t = next_token.type
    if t == "string":
        return _unescape_string(next_token.value), next_token

    if t == "number":
        # The lexer only emits "number" tokens for strings matching its number
        # regex, so these int()/float() conversions cannot fail.
        v = next_token.value
        # Every branch is guaranteed parseable by the lexer's `number` regex.
        if v.startswith("0x"):
            # pi-lens-ignore: unchecked-throwing-call-python
            num: int | float = int(v[2:], 16)
        elif "." in v:
            # pi-lens-ignore: unchecked-throwing-call-python
            num = float(v)
        else:
            # pi-lens-ignore: unchecked-throwing-call-python
            num = int(v)
        return num, next_token

    if t in ("symbol", "unitnumber", "date"):
        return SymbolNode(name=next_token.value), next_token

    if t == "operator" and next_token.value == "{":
        nodes = _iter_block_content(tokens, close_blocks_at_eof, skip_children)
        children: list[Node] = []
        if skip_children:
            for _ in nodes:
                pass
        else:
            children = list(nodes)
        if close_blocks_at_eof and tokens.peek().type == "eof":
            # The same recovery the TS parser guards: a block still open at EOF closes
            # there instead of failing the parse. value_end_token stays a real token
            # (the eof token) so source-extent slicing keeps working.
            return children, tokens.peek()
        right = tokens.next()
        if right.value != "}":
            tokens.throw("Expect a '}'", prev=True)
        return children, right

    tokens.throw("Expect string, number, symbol, or {", prev=True)


def _iter_block_content(
    tokens: Tokenizer, close_blocks_at_eof: bool, skip_children: bool
) -> Iterator[Node]:
    while True:
        peek = tokens.peek()
        if peek.type == "eof" or peek.value == "}":
            return
        if peek.type == "operator" and peek.value == "{":
            value, value_end = _parse_node_value(tokens, close_blocks_at_eof, skip_children)
            # The compact map uses the opening brace to locate nameless entries.
            yield Node(
                name_token=peek if skip_children else None, value=value, value_end_token=value_end
            )
        else:
            yield _parse_node(tokens, close_blocks_at_eof, skip_children)
