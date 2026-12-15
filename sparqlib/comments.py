"""Keep ``# comments`` when a query is formatted.

The serializer formats the parse tree without comments. Afterwards,
:func:`reinsert_comments` puts each comment from the source back into the
formatted text. It lexes both texts and lines up their tokens; formatting only
drops optional tokens (such as a final ``.``) and normalises keyword case and
the whitespace inside ``()`` and ``[]``, so the two token lists match closely.

Each comment is then placed next to the token it belonged to in the source:

- A comment that ends a line of code stays at the end of the line, after the
  token it followed. If the formatted line goes on after that token, the rest
  moves to an indented continuation line.
- A comment on a line of its own goes on its own line before the token that
  followed it, at that line's indentation (one level deeper before a closing
  ``}``, ``)`` or ``]``, so it stays inside the block it was written in).
- Comments after the last token go at the end.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cache
from typing import Any, NamedTuple

from lark import Token, Tree
from lark.lexer import BasicLexer, LexerState
from lark.utils import TextSlice  # Lark >= 1.3

from sparqlib.parser import ParserAlgorithm, StartRule, get_parser


@cache
def _comment_lexer(
    start: StartRule = "unit", algorithm: ParserAlgorithm = "lalr"
) -> BasicLexer:
    """Return a lexer that keeps comments, built once per parser on first use.

    It reuses the terminals of the parser that parsed the query (already built),
    so no other grammar or parse tables have to be built, with COMMENT taken off
    the ignore list and without the parser's lexer callbacks.
    """
    conf = copy.copy(get_parser(start, algorithm).lexer_conf)
    conf.ignore = tuple(name for name in conf.ignore if name != "COMMENT")
    conf.callbacks = {}
    return BasicLexer(conf)


_CLOSERS = ("}", ")", "]")
# Source tokens the formatter can leave out (a final "." or a trailing ";").
_DROPPABLE = frozenset((".", ";", ","))
# Bound the work of SequenceMatcher on repetitive edited trees.
_DIFF_WINDOW = 64
_WHITESPACE = re.compile(r"\s+")
_SPACED_EMPTY_BRACES = re.compile(r"\{\s+\}")
_PROTECTED_TEXT = (
    r'"""(?:[^"\\]|\\.|"(?!""))*"""'
    r"|'''(?:[^'\\]|\\.|'(?!''))*'''"
    r'|"(?:[^"\\\n]|\\.)*"'
    r"|'(?:[^'\\\n]|\\.)*'"
    # Match IRIREF including UCHAR, so a fragment's # never starts a comment.
    r"|<(?:[^<>\"{}|^`\\\x00-\x20]|\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8})*>"
    r"|#[^\r\n]*"
    r"|\\."
)
_EMPTY_BLOCK_SCANNER = re.compile(_PROTECTED_TEXT + r"|(?P<empty>\{\s+\})", re.DOTALL)
_NEWLINE_SCANNER = re.compile(_PROTECTED_TEXT + r"|(?P<newline>\r?\n)", re.DOTALL)


class _Lexeme(NamedTuple):
    """One token; a NamedTuple, as large inputs make hundreds of thousands."""

    key: str  # normalised text, for matching source and output tokens
    start: int
    end: int
    value: str


@dataclass(frozen=True)
class _Comment:
    value: str
    inline: bool  # code comes before it on its line
    prev_token: int | None  # index of the source token before it
    next_token: int | None  # index of the source token after it


def attach_comments(
    tree: Tree[Any],
    source: str,
    start: StartRule = "unit",
    algorithm: ParserAlgorithm = "lalr",
) -> None:
    """Remember the source of ``tree`` so its comments survive serialization.

    The tree's structure is not changed. :class:`SparqlSerializer` reads the
    source back when it serializes the tree with ``preserve_comments=True``.
    ``start`` and ``algorithm`` name the parser that parsed it, whose lexer is
    then reused to find the comments.
    """
    tree.meta.sparql_source = source  # type: ignore[attr-defined]
    tree.meta.sparql_parser = (start, algorithm)  # type: ignore[attr-defined]


def source_of(tree: Tree[Any]) -> str | None:
    """Return the source recorded by :func:`attach_comments`, if any."""
    meta = getattr(tree, "_meta", None)
    source = getattr(meta, "sparql_source", None) if meta is not None else None
    return source if isinstance(source, str) else None


def parser_of(tree: Tree[Any]) -> tuple[StartRule, ParserAlgorithm]:
    """Return the parser recorded by :func:`attach_comments` (default: unit, lalr)."""
    meta = getattr(tree, "_meta", None)
    key = getattr(meta, "sparql_parser", None) if meta is not None else None
    return key if isinstance(key, tuple) else ("unit", "lalr")


def reinsert_comments(
    source: str,
    formatted: str,
    indent: str = "  ",
    parser_key: tuple[StartRule, ParserAlgorithm] = ("unit", "lalr"),
) -> str:
    """Return ``formatted`` with the comments of ``source`` put back in place.

    :param source: The original query text, with its comments.
    :param formatted: The same query formatted without comments.
    :param indent: The indentation string used for one level.
    :param parser_key: ``(start, algorithm)`` of the parser whose lexer to reuse.
    """
    if "#" not in source:
        return formatted  # no comments: skip the (slow) lexer
    lexer = _comment_lexer(*parser_key)
    source_tokens, comments = _lex_source(source, lexer)
    if not comments:
        return formatted
    output_tokens = [t for t in _lex(formatted, lexer) if t.key != "#"]
    match = _align(source_tokens, output_tokens)

    # For each source token, the output index of the nearest matched token at
    # or before it, and at or after it. Built in two passes, so a long run of
    # unmatched tokens (for example triples removed from the tree) is not
    # walked again for every comment.
    n = len(source_tokens)
    nearest_before: list[int | None] = [None] * n
    nearest_after: list[int | None] = [None] * n
    last: int | None = None
    for i in range(n):
        last = match.get(i, last)
        nearest_before[i] = last
    last = None
    for i in range(n - 1, -1, -1):
        last = match.get(i, last)
        nearest_after[i] = last

    def matched_before(i: int | None) -> int | None:
        return nearest_before[i] if i is not None and 0 <= i < n else None

    def matched_after(i: int | None) -> int | None:
        return nearest_after[i] if i is not None and 0 <= i < n else None

    # Edits keyed by output position. "after" edits (end-of-line comments) are
    # applied before "before" edits (own-line comments) at the same position.
    after: dict[int, list[str]] = {}
    before: dict[int, list[str]] = {}
    at_end: list[str] = []
    for c in comments:
        out_prev = matched_before(c.prev_token) if c.inline else None
        if out_prev is not None:
            after.setdefault(out_prev, []).append(c.value)
            continue
        if c.next_token is None:
            at_end.append(c.value)  # own line after the last token
            continue
        out_next = matched_after(c.next_token)
        if out_next is not None:
            before.setdefault(out_next, []).append(c.value)
            continue
        out_prev = matched_before(c.prev_token)
        if out_prev is not None:
            after.setdefault(out_prev, []).append(c.value)
        else:
            at_end.append(c.value)

    return _apply(formatted, output_tokens, after, before, at_end, indent)


def _lex(text: str, lexer: BasicLexer | None = None) -> list[_Lexeme]:
    lexer = lexer or _comment_lexer("unit", "lalr")
    lexemes = []
    state = LexerState(TextSlice.cast_from(text))
    for token in lexer.lex(state, None):
        start = token.start_pos or 0
        end = token.end_pos if token.end_pos is not None else start + len(token)
        # Earley can format "?x+1" as "?x + 1". Give the sign and magnitude
        # separate spans for comment matching in both spellings.
        if token.type.endswith(("_POSITIVE", "_NEGATIVE")):
            sign, number = token[0], token[1:]
            lexemes.append(_Lexeme(sign, start, start + 1, sign))
            lexemes.append(_Lexeme(number, start + 1, end, number))
            continue
        lexemes.append(_Lexeme(_key(token, lexer), start, end, str(token)))
    return lexemes


def _key(token: Token, lexer: BasicLexer) -> str:
    if token.type == "COMMENT":
        return "#"
    text = str(token)
    if token.type in ("NIL", "ANON"):
        return _WHITESPACE.sub("", text)
    # Fold only terminals the grammar marks as case-insensitive. Edited trees
    # can contain distinct terms whose spellings differ only in case.
    pattern = lexer.terminals_by_name[token.type].pattern
    return text.upper() if "i" in pattern.flags else text


def _lex_source(
    source: str, lexer: BasicLexer | None = None
) -> tuple[list[_Lexeme], list[_Comment]]:
    lexemes = _lex(source, lexer)
    tokens = [lexeme for lexeme in lexemes if lexeme.key != "#"]
    comments: list[_Comment] = []
    seen = 0  # number of source tokens before the current comment
    for i, lexeme in enumerate(lexemes):
        if lexeme.key != "#":
            seen += 1
            continue
        gap = source[lexemes[i - 1].end : lexeme.start] if i else ""
        inline = i > 0 and "\n" not in gap and "\r" not in gap
        comments.append(
            _Comment(
                value=lexeme.value.rstrip(),
                inline=inline,
                prev_token=seen - 1 if seen else None,
                next_token=seen if seen < len(tokens) else None,
            )
        )
    return tokens, comments


def _align(source: list[_Lexeme], output: list[_Lexeme]) -> dict[int, int]:
    """Map source token indexes to output token indexes."""
    # Fast path: the output is usually the source with some tokens dropped.
    match: dict[int, int] = {}
    j = 0
    for i, token in enumerate(source):
        if j < len(output) and token.key == output[j].key:
            match[i] = j
            j += 1
    if j == len(output):
        return match
    # Otherwise (for example a tree edited after parsing) diff the tokens. The
    # diff is quadratic on repetitive token lists, so first match the common
    # start and end greedily and diff only the window between them.
    match = {}
    i, j = 0, 0
    while i < len(source) and j < len(output):
        if source[i].key == output[j].key:
            match[i] = j
            i, j = i + 1, j + 1
        elif source[i].key in _DROPPABLE:
            i += 1  # the formatter may have dropped it
        else:
            break
    i_end, j_end = len(source), len(output)
    while i_end > i and j_end > j:
        if source[i_end - 1].key == output[j_end - 1].key:
            match[i_end - 1] = j_end - 1
            i_end, j_end = i_end - 1, j_end - 1
        elif source[i_end - 1].key in _DROPPABLE:
            i_end -= 1
        else:
            break
    # A pure insertion can split a triple's match across two statements:
    # "?s <q> ?new . ?s <p> ?o" shares its first ?s with "?s <p> ?o".
    # Extend the matching suffix back to the start of the original triple.
    if i == i_end and j < j_end:
        start = i
        while start > 0 and source[start - 1].key not in ("{", ".", "}"):
            start -= 1
        offset = j_end - i
        if (
            start + offset > j
            and output[start + offset - 1].key == "."
            and all(source[k].key == output[k + offset].key for k in range(start, i))
        ):
            for k in range(start, i):
                match[k] = k + offset
        return match

    # Diff fixed-size windows. Resume after the last real match so insertions
    # and deletions can shift the two windows independently. With no match,
    # the zero-length sentinel advances both windows past unrelated text.
    while i < i_end and j < j_end:
        matcher = SequenceMatcher(
            None,
            [t.key for t in source[i : min(i + _DIFF_WINDOW, i_end)]],
            [t.key for t in output[j : min(j + _DIFF_WINDOW, j_end)]],
            autojunk=False,
        )
        blocks = matcher.get_matching_blocks()
        for block in blocks:
            for k in range(block.size):
                match[i + block.a + k] = j + block.b + k
        last = blocks[-2] if len(blocks) > 1 else blocks[-1]
        i += last.a + last.size
        j += last.b + last.size
    return match


def _line_indent(text: str, pos: int) -> str:
    line_start = text.rfind("\n", 0, pos) + 1
    # Scan instead of slicing text[line_start:], which would copy the rest of
    # the text for every comment.
    end = line_start
    while end < len(text) and text[end] in " \t":
        end += 1
    return text[line_start:end]


def _apply(
    text: str,
    tokens: list[_Lexeme],
    after: dict[int, list[str]],
    before: dict[int, list[str]],
    at_end: list[str],
    indent: str,
) -> str:
    n = len(tokens)
    if n == 0:
        return "\n".join([*at_end, text]) if at_end else text

    def mid_line(k: int) -> bool:
        """True if token k shares its output line with token k - 1."""
        return 0 < k < n and "\n" not in text[tokens[k - 1].end : tokens[k].start]

    # "WHERE ⏎ # c ⏎ {" is formatted "WHERE {": keep the brace with its keyword
    # and put the comments after the brace, where the block starts.
    for k in range(1, n):
        if tokens[k].value != "{" or not mid_line(k):
            continue
        if k in before:
            # Keep standalone comments on their own lines. A comment on the
            # brace itself must follow them to preserve source order.
            moved = before.pop(k) + after.pop(k, [])
            before[k + 1] = moved + before.get(k + 1, [])
        if k - 1 in after:
            after[k] = after.pop(k - 1) + after.get(k, [])

    # Rebuild the text gap by gap; gap k lies before token k (gap n is the end).
    pieces: list[str] = []
    for k in range(n + 1):
        gap_start = tokens[k - 1].end if k > 0 else 0
        gap_end = tokens[k].start if k < n else len(text)
        gap = text[gap_start:gap_end]
        a = after.get(k - 1, [])
        b = before.get(k, [])
        if a or b:
            gap = _fill_gap(text, tokens, k, gap, a, b, indent, mid_line(k))
        pieces.append(gap)
        if k < n:
            pieces.append(text[tokens[k].start : tokens[k].end])

    result = "".join(pieces)
    if at_end:
        result = result.rstrip() + "".join(f"\n{v}" for v in at_end)
    return result


def _fill_gap(
    text: str,
    tokens: list[_Lexeme],
    k: int,
    gap: str,
    after_prev: list[str],
    before_next: list[str],
    indent: str,
    mid_line: bool,
) -> str:
    n = len(tokens)
    next_indent = _line_indent(text, tokens[k].start) if k < n else ""

    if mid_line:
        # Both tokens are on one line: end the line with the comments and
        # continue on an indented line.
        cont = next_indent + indent
        out = ""
        for j, v in enumerate(after_prev):
            out += f" {v}" if j == 0 else f"\n{cont}{v}"
        for v in before_next:
            out += f"\n{cont}{v}"
        if k < n and tokens[k].value in _CLOSERS:
            # The comments end the line, so the closer ("}" of a block that only
            # holds comments, or ")" / "]" after a commented last item) goes on
            # a line of its own at the indent of the line that opened it.
            return out + f"\n{next_indent}"
        return out + f"\n{cont}"

    # The next token starts a new line (or there is no next token).
    comment_indent = next_indent
    if k < n and tokens[k].value in _CLOSERS:
        comment_indent += indent  # keep the comment inside the block
    out = ""
    if after_prev:
        out += f" {after_prev[0]}"
        for v in after_prev[1:]:
            out += f"\n{comment_indent}{v}"
    newline = gap.rfind("\n")
    head, tail = (gap[: newline + 1], gap[newline + 1 :]) if newline >= 0 else ("", gap)
    if not before_next:
        return out + gap
    lines = "".join(f"{comment_indent}{v}\n" for v in before_next)
    if k == 0:
        return lines + gap
    if not head:
        head = "\n"
        tail = next_indent
    return out + head + lines + tail


def collapse_empty_braces(text: str) -> str:
    """Write every empty block as "{}", however its handler laid it out.

    A single regex pass: strings, IRIs, comments and escapes are matched first
    and kept as they are, so a "{ }" inside them is never touched.
    """
    if not _SPACED_EMPTY_BRACES.search(text):
        return text
    return _EMPTY_BLOCK_SCANNER.sub(
        lambda m: "{}" if m.lastgroup == "empty" else m.group(), text
    )


def use_crlf(text: str) -> str:
    """Convert formatted line endings to CRLF, preserving multiline literals."""
    return _NEWLINE_SCANNER.sub(
        lambda m: "\r\n" if m.lastgroup == "newline" else m.group(), text
    )
