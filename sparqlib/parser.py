from functools import cache
from importlib.resources import files
from typing import Any, Literal

from lark import Lark

grammar = files(__package__).joinpath("grammar.lark").read_text(encoding="utf-8")

ParserAlgorithm = Literal["lalr", "earley"]
"""The Lark parsing algorithm.

``"lalr"`` (the default) is a deterministic parser with a standard longest-match
lexer, as the SPARQL 1.1 grammar specifies. It runs in linear time.

``"earley"`` uses Lark's Earley parser with its dynamic lexer. It is much slower
on large inputs (time grows faster than linearly with query size) and is kept as
a fallback for any input the LALR parser handles differently.
"""

StartRule = Literal["unit", "query_unit", "update_unit"]

_START_RULES: tuple[StartRule, ...] = ("unit", "query_unit", "update_unit")
_ALGORITHMS: tuple[ParserAlgorithm, ...] = ("lalr", "earley")


def get_parser(start: StartRule = "unit", algorithm: ParserAlgorithm = "lalr") -> Lark:
    """Return the Lark parser for a start rule and algorithm.

    Parsers are built on first use and reused afterwards, so importing sparqlib
    stays fast and each parser is only built once per process.

    :param start: ``"unit"`` (query or update), ``"query_unit"`` or ``"update_unit"``.
    :param algorithm: ``"lalr"`` (default) or ``"earley"``.
    :raises ValueError: If ``start`` or ``algorithm`` is not recognised.
    """
    if start not in _START_RULES:
        raise ValueError(
            f"Unknown start rule: {start!r}. Must be one of {_START_RULES}"
        )
    if algorithm not in _ALGORITHMS:
        raise ValueError(
            f"Unknown parser algorithm: {algorithm!r}. Must be one of {_ALGORITHMS}"
        )
    return _build_parser(start, algorithm)


@cache
def _build_parser(start: StartRule, algorithm: ParserAlgorithm) -> Lark:
    # Cached on positional arguments only, so get_parser("unit") and
    # get_parser("unit", "lalr") share one parser.
    return Lark(grammar, start=start, parser=algorithm, propagate_positions=True)


_LEGACY_NAMES: dict[str, StartRule] = {
    "sparql_parser": "unit",
    "sparql_query_parser": "query_unit",
    "sparql_update_parser": "update_unit",
}


def __getattr__(name: str) -> Any:
    # Keep the module-level parser names working, now backed by the default
    # (LALR) parsers, which are built lazily on first access.
    if name in _LEGACY_NAMES:
        return get_parser(_LEGACY_NAMES[name])
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
