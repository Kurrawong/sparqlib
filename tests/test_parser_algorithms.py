"""Tests for the LALR (default) and Earley parsing algorithms.

LALR follows SPARQL's longest-match tokenisation. Earley's dynamic lexer can
split some inputs differently, so the two can give differently shaped trees
for the same query (see TestSpecTokenisation), but both must accept every
valid query in the test data.
"""

import time
from pathlib import Path
from typing import Any

import pytest
from lark import Token, Tree

import sparqlib
from sparqlib import SparqlSyntaxError
from sparqlib.parser import ParserAlgorithm, get_parser

DATA_DIR = Path(__file__).parent / "data"
NEGATIVE_DIR = DATA_DIR / "sparql11_syntax_query_test_suite/negative"
ALGORITHMS: tuple[ParserAlgorithm, ...] = ("lalr", "earley")

POSITIVE_FILES = sorted(
    path
    for path in DATA_DIR.glob("**/*")
    if path.suffix in (".rq", ".ru") and NEGATIVE_DIR not in path.parents
)

# These queries are grammatically valid but break SPARQL's variable scoping and
# grouping rules, which are checked after parsing. sparqlib only checks the
# grammar and leaves these to the query engine (see the negative/README.md).
SCOPING_RULE_FILES = {
    "syn-bad-01.rq",
    "syn-bad-02.rq",
    "syn-bad-03.rq",
    "syntax-BINDscope6.rq",
    "syntax-BINDscope7.rq",
    "syntax-BINDscope8.rq",
    "syntax-SELECTscope2.rq",
}
# Malformed prefixed names that Earley's dynamic lexer splits into valid tokens.
EARLEY_ACCEPTS = {"syn-bad-pname-08.rq", "syn-bad-pname-09.rq", "syn-bad-pname-12.rq"}


def _negative_cases():
    for path in sorted(NEGATIVE_DIR.glob("*.rq")):
        for algorithm in ALGORITHMS:
            if path.name in SCOPING_RULE_FILES:
                reason = "scoping rule, checked after parsing, not by the grammar"
            elif algorithm == "earley" and path.name in EARLEY_ACCEPTS:
                reason = "Earley's dynamic lexer accepts this malformed name"
            else:
                yield pytest.param(path, algorithm, id=f"{algorithm}-{path.name}")
                continue
            yield pytest.param(
                path,
                algorithm,
                id=f"{algorithm}-{path.name}",
                marks=pytest.mark.xfail(reason=reason, strict=True),
            )


def _has_rule(tree: Tree[Any], name: str) -> bool:
    return any(subtree.data == name for subtree in tree.iter_subtrees())


def _tokens(tree: Tree[Any], rule: str) -> list[Token]:
    return [
        child
        for subtree in tree.iter_subtrees()
        if subtree.data == rule
        for child in subtree.children
        if isinstance(child, Token)
    ]


@pytest.mark.parametrize("algorithm", ALGORITHMS)
@pytest.mark.parametrize("path", POSITIVE_FILES, ids=lambda p: p.name)
def test_valid_queries_parse(path: Path, algorithm: ParserAlgorithm):
    get_parser("unit", algorithm).parse(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("path", "algorithm"), _negative_cases())
def test_invalid_queries_are_rejected(path: Path, algorithm: ParserAlgorithm):
    with pytest.raises(SparqlSyntaxError):
        sparqlib.validate_query(path.read_text(encoding="utf-8"), algorithm=algorithm)


@pytest.mark.parametrize("algorithm", ALGORITHMS)
@pytest.mark.parametrize("modifier", ["+", "*", "?"])
def test_property_path_modifiers(modifier: str, algorithm: ParserAlgorithm):
    query = f"""
        PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
        SELECT * WHERE {{ ?concept skos:broader{modifier} ?top }}
    """
    tree = sparqlib.parse_query(query, algorithm=algorithm)
    assert [token.value for token in _tokens(tree, "path_mod")] == [modifier]


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_property_path_modifier_in_sequence(algorithm: ParserAlgorithm):
    query = "SELECT * WHERE { ?a (<http://x/p>+/<http://x/q>*)? ?b }"
    tree = sparqlib.parse_query(query, algorithm=algorithm)
    assert [token.value for token in _tokens(tree, "path_mod")] == ["+", "*", "?"]


class TestSpecTokenisation:
    """LALR splits input into tokens by longest match, as SPARQL specifies."""

    def test_signed_number_after_expression(self):
        tree = sparqlib.parse_query("SELECT (?o +1 AS ?v) WHERE {}")
        assert _has_rule(tree, "numeric_literal_positive")

    def test_signed_number_after_predicate_is_the_object(self):
        # From the SPARQL 1.0 syntax tests: the object is the literal +11, not
        # the path <b>+ followed by 11.
        tree = sparqlib.parse_query("SELECT * WHERE { <a><b>+11 }")
        assert not _has_rule(tree, "path_mod")
        assert _has_rule(tree, "numeric_literal_positive")

    def test_negative_number(self):
        tree = sparqlib.parse_query("SELECT * WHERE { FILTER(-1 < ?x) }")
        assert _tokens(tree, "numeric_literal_negative")[0].value == "-1"

    def test_empty_parentheses_are_nil(self):
        tree = sparqlib.parse_query("SELECT * WHERE { VALUES () { ( ) } }")
        assert "NIL" in {
            child.type
            for subtree in tree.iter_subtrees()
            if subtree.data == "data_block_value_group"
            for child in subtree.children
            if isinstance(child, Token)
        }


@pytest.mark.parametrize("algorithm", ALGORITHMS)
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("SELECT (?o + 100 AS ?v) WHERE {}", "?o + 100"),
        ("SELECT (?o - 100 AS ?v) WHERE {}", "?o - 100"),
        ("SELECT (?a + -1 AS ?v) WHERE {}", "?a + -1"),
    ],
)
def test_binary_operators_keep_their_spaces(
    query: str, expected: str, algorithm: ParserAlgorithm
):
    formatted = sparqlib.format_query(query, algorithm=algorithm)
    assert expected in formatted
    # The formatted query must parse back to the same tree.
    assert sparqlib.parse_query(formatted, preserve_comments=False) == (
        sparqlib.parse_query(query, preserve_comments=False)
    )


@pytest.mark.parametrize("algorithm", ALGORITHMS)
@pytest.mark.parametrize(
    "where",
    [
        "SERVICE <http://example.org/sparql> { ?s ?p ?o }",
        "SERVICE SILENT ?endpoint { ?s ?p ?o }",
        "{ SELECT * WHERE { SERVICE <http://x> { ?s ?p ?o } } }",
        "?a ?b ?c OPTIONAL { SERVICE <http://x> { ?s ?p ?o } }",
        "BIND(1 AS ?x) FILTER EXISTS { SERVICE <http://x> { ?s ?p ?o } }",
    ],
)
def test_service_patterns_are_found(where: str, algorithm: ParserAlgorithm):
    tree = sparqlib.parse_query(f"SELECT * WHERE {{ {where} }}", algorithm=algorithm)
    assert _has_rule(tree, "service_graph_pattern")


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_service_word_in_string_is_not_a_service_pattern(algorithm: ParserAlgorithm):
    query = 'SELECT * WHERE { ?s ?p "SERVICE <http://x>" } # SERVICE <http://x>'
    tree = sparqlib.parse_query(query, algorithm=algorithm)
    assert not _has_rule(tree, "service_graph_pattern")


def test_lalr_parses_large_queries_quickly():
    patterns = " ".join(f"?a{i} ?b{i} ?c{i} ." for i in range(1000))
    query = f"SELECT * WHERE {{ {patterns} }}"
    get_parser("query_unit")  # build the parser outside the timed section
    start = time.perf_counter()
    sparqlib.parse_query(query, preserve_comments=False)
    # Takes about 40 ms; Earley took about 34 seconds on this query.
    assert time.perf_counter() - start < 5


def test_lalr_is_the_default():
    assert get_parser("unit").options.parser == "lalr"
    assert get_parser("unit") is get_parser("unit", "lalr")


def test_parsers_are_cached():
    assert get_parser("query_unit", "earley") is get_parser("query_unit", "earley")


def test_module_level_parsers_are_the_default_parsers():
    from sparqlib.parser import (
        sparql_parser,
        sparql_query_parser,
        sparql_update_parser,
    )

    assert sparql_parser is get_parser("unit")
    assert sparql_query_parser is get_parser("query_unit")
    assert sparql_update_parser is get_parser("update_unit")


def test_unknown_algorithm_is_rejected():
    with pytest.raises(ValueError, match="Unknown parser algorithm"):
        sparqlib.parse_query("SELECT * {}", algorithm="glr")


def test_unknown_start_rule_is_rejected():
    with pytest.raises(ValueError, match="Unknown start rule"):
        get_parser("select_query")
