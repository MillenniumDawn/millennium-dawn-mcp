"""Tokenizer for HOI4 paradox script.

Ported from the `tokenizer()` function in `hoiparser.ts`. The TS implementation uses a
sticky-flag regex (`y`); the Python equivalent is `re.compile(...).match(string, pos=...)`,
which anchors at `pos` and returns None if the pattern doesn't match there.
"""

from __future__ import annotations

import re
from typing import NoReturn, Optional

from ..util.line_numbers import line_and_column, line_starts
from .nodes import Token

# Order matches the priority sort in `hoiparser.ts`: lower priority value first.
#   comment(0) < operator(10), string(10) < symbol(40) < date(45) < unitnumber(49)
#                    < number(50) < eof(1000)
#
# `symbol` must come BEFORE `date`/`number` so that `539.productivity_state_var` and
# `2.Square_Frame` parse as single symbols (the `(?:\d+\.)?` prefix lets a symbol
# start with `<int>.`), not as `539` followed by an invalid `.productivity_state_var`
# token.
#
# Deliberate divergences from `hoiparser.ts`: leading-`+` decimals, acute-initial
# symbols, unsigned hex. Details and vanilla examples in docs/parser.md.
SYMBOL_PATTERN = (
    r"-\[\??[\w:\._@\-\^\/\u00A0-\u024F|][\w:\._@\-\?\^\/\u00A0-\u024F|]*\]"
    r"|(?:(?!0x[0-9a-fA-F])\d+|(?:\d+\.)?)"
    r"[a-zA-Z_@\[\]\u00B4][\w:\._@\[\]\-\?\^\/\u00A0-\u024F|']*"
)

_TOKEN_TYPES: list[tuple[str, str]] = [
    ("comment", r"#.*(?:[\r\n]|$)"),
    ("operator", r">=|<=|!=|[={}<>;,]"),
    # Differs from hoiparser.ts on purpose (docs/parser.md): a backslash always
    # starts an escape, so an unterminated string fails in linear time. Plain runs
    # sit outside the group so the regex keeps state per escape, not per character.
    ("string", r'"[^"\\]*(?:\\[\s\S][^"\\]*)*"'),
    ("symbol", SYMBOL_PATTERN),
    ("date", r"\d+(?:\.\d+){2,}"),
    ("unitnumber", r"(?:[+-]?\d*\.\d+|[+-]?\d+)(?:%%?)"),
    # Hex first: behind the others, the `0` of `0xffffffff` was the whole number.
    # Hex keeps no sign — only decimal literals carry one in vanilla files.
    ("number", r"0x[0-9a-fA-F]+|[+-]?\d*\.\d+|[+-]?\d+\.?"),
    ("eof", r"$"),
]

_TOKEN_REGEX = re.compile(
    r"\s*(?:" + "|".join(f"(?P<{name}>{pat})" for name, pat in _TOKEN_TYPES) + ")"
)


class LexError(Exception):
    """Text the tokenizer or parser cannot accept, with its 1-based line and column."""

    def __init__(self, message: str, line: int, column: int, snippet: str):
        super().__init__(f"{message} at ({line}, {column}): {snippet}")
        self.line = line
        self.column = column
        self.snippet = snippet


class Tokenizer:
    """Stateful token stream with one-token lookahead.

    Comments are silently consumed.
    """

    __slots__ = ("_error_prefix", "_input", "_line_starts", "_pending", "_pos", "_prev_pos")

    def __init__(self, input_text: str, error_prefix: str = ""):
        self._input = input_text
        # Skip the BOM without shifting token spans or diagnostic columns.
        self._pos = 1 if input_text.startswith("\ufeff") else 0
        self._prev_pos = self._pos
        self._pending: Optional[Token] = None
        self._error_prefix = error_prefix
        # Line table is only needed to report errors; build it on first use.
        self._line_starts: Optional[list[int]] = None

    def _advance(self) -> Token:
        """Consume the next non-comment token from the input."""
        while True:
            self._prev_pos = self._pos
            match = _TOKEN_REGEX.match(self._input, self._pos)
            if match is None:
                self.throw("Invalid token")

            name = match.lastgroup
            if name is None:  # pragma: no cover — every alternative is a named group
                self.throw("Invalid token")
            start, end = match.span(name)
            self._pos = end
            if name != "comment":
                return Token(self._input[start:end], start, end, name)

    def peek(self) -> Token:
        """Return the next token without consuming it."""
        token = self._pending
        if token is None:
            token = self._pending = self._advance()
        return token

    def next(self) -> Token:
        """Consume and return the next token."""
        token = self._pending
        if token is None:
            return self._advance()
        self._pending = None
        return token

    def throw(self, message: str, prev: bool = False) -> NoReturn:
        """Raise `LexError` at the current position, or at the start of the last token read."""
        pos = self._prev_pos if prev else self._pos
        starts = self._line_starts
        if starts is None:
            starts = self._line_starts = line_starts(self._input)
        line, column = line_and_column(pos, starts)

        snippet = (self._input + "(EOF)")[pos : min(pos + 30, len(self._input) + 5)]
        raise LexError(self._error_prefix + message, line, column, snippet)
