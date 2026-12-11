import threading
from importlib.resources import files
from typing import Literal

from lark import Lark

grammar = files(__package__).joinpath("grammar.lark").read_text(encoding="utf-8")

ParserAlgorithm = Literal["lalr", "earley"]
"""The Lark parsing algorithm.

``"lalr"`` (the default) is a deterministic parser with Lark's contextual lexer,
which follows SPARQL's longest-match tokenisation rule in practice. It runs in
linear time.

``"earley"`` uses Lark's Earley parser with its dynamic lexer. It is much slower
on large inputs (time grows faster than linearly with query size) and can split
some inputs into tokens differently from LALR, for example reading
``<a><b>+11`` as the path ``<b>+`` followed by ``11``.
"""

StartRule = Literal["unit", "query_unit", "update_unit"]

_START_RULES: tuple[StartRule, ...] = ("unit", "query_unit", "update_unit")
_ALGORITHMS: tuple[ParserAlgorithm, ...] = ("lalr", "earley")

_parsers: dict[tuple[StartRule, ParserAlgorithm], Lark] = {}
_parsers_lock = threading.Lock()


def get_parser(start: StartRule = "unit", algorithm: ParserAlgorithm = "lalr") -> Lark:
    """Return the Lark parser for a start rule and algorithm.

    Parsers are built on first use and reused afterwards, so importing sparqlib
    stays fast and each parser is only built once per process, even when several
    threads ask for it at the same time.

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
    key = (start, algorithm)
    parser = _parsers.get(key)
    if parser is None:
        with _parsers_lock:
            parser = _parsers.get(key)
            if parser is None:
                # No propagate_positions: nothing reads node positions (comments
                # are realigned from the source text), and recording them
                # roughly doubles parse time.
                parser = Lark(grammar, start=start, parser=algorithm)
                _parsers[key] = parser
    return parser
