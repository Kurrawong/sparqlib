"""Tests for the LALR (default) and Earley parsing algorithms.

LALR follows SPARQL's longest-match tokenisation. Earley's dynamic lexer can
split some inputs differently, so the two can give differently shaped trees
for the same query (see TestSpecTokenisation), but both must accept every
valid query in the test data.
"""

import threading
import time
from pathlib import Path
from typing import Any

import lark
import pytest
from lark import Token, Tree
from lark.exceptions import GrammarError

import sparqlib
from sparqlib import SparqlSyntaxError
from sparqlib import comments as comments_module
from sparqlib import parser as parser_module
from sparqlib.comments import collapse_empty_braces, reinsert_comments
from sparqlib.parser import ParserAlgorithm, get_parser
from sparqlib.serializer import SparqlSerializer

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


@pytest.mark.parametrize("path_and_object", ["<q>+ 1", "<q>? true"])
def test_property_path_after_semicolon_round_trips(path_and_object: str):
    query = f"SELECT * WHERE {{ ?s <p> ?o ; {path_and_object} }}"
    formatted = sparqlib.format_string(query)
    assert sparqlib.parse(formatted) == sparqlib.parse(query)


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
        # LALR reads "-1" as a literal, Earley as unary minus on 1 ("- 1").
        ("SELECT (?a + -1 AS ?v) WHERE {}", "?a + -"),
        # Unary + and - before an unsigned number keep their space, otherwise
        # they would merge into a signed literal.
        ("SELECT (- 1 AS ?v) WHERE {}", "- 1"),
        ("SELECT (- .5 AS ?v) WHERE {}", "- .5"),
        ("SELECT (?a * - 1 AS ?v) WHERE {}", "- 1"),
        ("SELECT (?a - + 1 AS ?v) WHERE {}", "+ 1"),
        ("SELECT (- ?a AS ?v) WHERE {}", "-?a"),
    ],
)
def test_operators_keep_their_spaces(
    query: str, expected: str, algorithm: ParserAlgorithm
):
    formatted = sparqlib.format_query(query, algorithm=algorithm)
    assert expected in formatted
    # The formatted query must parse back to the same tree with the same algorithm.
    assert sparqlib.parse_query(
        formatted, preserve_comments=False, algorithm=algorithm
    ) == sparqlib.parse_query(query, preserve_comments=False, algorithm=algorithm)


def test_binary_operator_after_comment_is_indented():
    query = "SELECT ?v WHERE {\n  BIND(?a # note\n + 1 AS ?v)\n}"
    formatted = sparqlib.format_query(query)
    assert "# note\n    + 1" in formatted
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


def _best_parse_time(size: int) -> float:
    patterns = " ".join(f"?a{i} ?b{i} ?c{i} ." for i in range(size))
    query = f"SELECT * WHERE {{ {patterns} }}"
    parser = get_parser("query_unit")
    timings = []
    for _ in range(3):
        start = time.perf_counter()
        parser.parse(query)
        timings.append(time.perf_counter() - start)
    return min(timings)


def test_lalr_parse_time_grows_linearly():
    # Compare sizes instead of asserting a wall-clock limit, so a slow or busy
    # machine does not fail the test. Linear growth gives a ratio near 4;
    # Earley's growth on this query is far steeper.
    ratio = _best_parse_time(2000) / _best_parse_time(500)
    assert ratio < 10


def test_lalr_is_the_default():
    assert get_parser("unit").options.parser == "lalr"
    assert get_parser("unit") is get_parser("unit", "lalr")


def test_parsers_are_cached():
    assert get_parser("query_unit", "earley") is get_parser("query_unit", "earley")


def test_parsers_are_built_once_under_concurrency(monkeypatch):
    builds = []
    real_lark = lark.Lark

    def counting_lark(*args, **kwargs):
        builds.append(kwargs["parser"])
        return real_lark(*args, **kwargs)

    monkeypatch.setattr(parser_module, "_parsers", {})
    monkeypatch.setattr(parser_module, "Lark", counting_lark)
    barrier = threading.Barrier(8)
    results = []

    def build():
        barrier.wait()
        results.append(get_parser("update_unit", "earley"))

    threads = [threading.Thread(target=build) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert builds == ["earley"]
    assert all(result is results[0] for result in results)


def test_parser_build_errors_are_not_syntax_errors(monkeypatch):
    def broken_parser(*args, **kwargs):
        raise GrammarError("broken grammar")

    monkeypatch.setattr(sparqlib, "get_parser", broken_parser)
    with pytest.raises(GrammarError):
        sparqlib.parse_query("SELECT * {}")


@pytest.mark.parametrize(
    "name", ["sparql_parser", "sparql_query_parser", "sparql_update_parser"]
)
def test_legacy_parser_names_are_removed(name: str):
    assert not hasattr(parser_module, name)
    assert not hasattr(sparqlib, name)


def test_unknown_algorithm_is_rejected():
    with pytest.raises(ValueError, match="Unknown parser algorithm"):
        sparqlib.parse_query("SELECT * {}", algorithm="glr")


def test_unknown_start_rule_is_rejected():
    with pytest.raises(ValueError, match="Unknown start rule"):
        get_parser("select_query")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("SELECT (?a + 1 AS ?v) WHERE {}", "(?a + 1 AS ?v)"),
        ("SELECT ((?a) AS ?v) WHERE {}", "((?a) AS ?v)"),
        ('SELECT * WHERE { BIND("x" AS ?y) }', 'BIND ("x" AS ?y)'),
        ("CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }", "CONSTRUCT {"),
    ],
)
def test_no_double_spaces(query: str, expected: str):
    formatted = sparqlib.format_query(query)
    assert expected in formatted
    assert "  " not in formatted.replace("\n  ", "\n")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("SELECT ?v WHERE {} GROUP BY (?a AS ?v)", "GROUP BY (?a AS ?v)"),
        ("SELECT ?v WHERE {} GROUP BY (?a) ?b", "GROUP BY (?a) ?b"),
        ("SELECT * WHERE { BIND(1 AS ?x) ?s ?p ?o }", "BIND (1 AS ?x)\n"),
        ("CONSTRUCT WHERE { ?s ?p ?o }", "CONSTRUCT\nWHERE"),
        ("SELECT * WHERE { ( \n) <p> ( ?a ?b ) }", "() <p> (?a ?b)"),
    ],
)
def test_tidy_spacing(query: str, expected: str):
    formatted = sparqlib.format_query(query)
    assert expected in formatted
    assert not any(line.endswith(" ") for line in formatted.splitlines())


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("SELECT * WHERE { FILTER(LCASE(?m)= 1) }", "LCASE(?m) = 1"),
        ("SELECT * WHERE { FILTER(COUNT(?x)>1) }", "COUNT(?x) > 1"),
        ("SELECT * WHERE { FILTER(?b NOT IN ()||?c) }", "NOT IN () || ?c"),
        ("SELECT (?Z/2 AS ?a) WHERE {}", "?Z / 2"),
        ("SELECT (?a*?b AS ?c) WHERE {}", "?a * ?b"),
        ("SELECT (?a * -?b AS ?c) WHERE {}", "?a * -?b"),
        ("SELECT (?a - + 1 AS ?c) WHERE {}", "?a - + 1"),
        ("SELECT (?o +1 AS ?c) WHERE {}", "?o +1"),
        ("SELECT * WHERE { FILTER(q:name( )) }", "q:name()"),
        ("SELECT * WHERE { ?s <p>/<q>* ?o }", "<p>/<q>*"),
    ],
)
def test_operator_spacing(query: str, expected: str):
    formatted = sparqlib.format_query(query)
    assert expected in formatted
    assert sparqlib.parse_query(formatted, preserve_comments=False).data == "query_unit"


def test_inline_comment_stays_with_its_token():
    # A comment after the first line's last token used to move after SELECT,
    # because the token at position 0 was sorted as if it had no position.
    query = "SELECT (?a # note\n + 1 AS ?v) WHERE {}"
    formatted = sparqlib.format_query(query)
    assert formatted.startswith("SELECT (?a # note\n")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        # GRAPH inside update templates is indented, and indentation does not
        # leak into the operations that follow.
        (
            "INSERT DATA { GRAPH <g> { <s> <p> <o> . <s> <p> <o> } } ; "
            "DELETE WHERE { ?s ?p ?o }",
            "INSERT DATA {\n  GRAPH <g> {\n    <s> <p> <o> .\n    <s> <p> <o>\n  }\n};"
            "\n\nDELETE WHERE {\n  ?s ?p ?o\n}",
        ),
        ("SELECT * { ?s <p> ?o } VALUES ?s { <a> }", "}\nVALUES ?s {"),
        ("DELETE { ?s ?p ?o } USING <u> WHERE { ?s ?p ?o }", "}\nUSING <u>\nWHERE {"),
        (
            "SELECT * WHERE {} ORDER BY DESC(?o) ASC(?s) ?t",
            "ORDER BY DESC(?o) ASC(?s) ?t",
        ),
        (
            "SELECT * WHERE { ?s ?p ?o OPTIONAL { ?s ?p ?o } . ?a ?b ?c }",
            "  } .\n  ?a ?b ?c",
        ),
        ("DELETE { ?s ?p ?o . } WHERE { ?s ?p ?o }", "DELETE {\n  ?s ?p ?o .\n}"),
        ("CONSTRUCT {} WHERE {}", "CONSTRUCT {}\nWHERE {}"),
        (
            "SELECT (CONCAT(?a, COALESCE(?b, 1)) AS ?c) WHERE {}",
            "CONCAT(?a, COALESCE(?b, 1))",
        ),
        ("SELECT (COUNT(DISTINCT *) AS ?c) WHERE {}", "COUNT(DISTINCT *)"),
        ("SELECT (COUNT(*) AS ?c) WHERE {}", "COUNT(*)"),
        ("SELECT * WHERE { ?s <p> 1 , 2 }", "?s <p> 1, 2"),
        ("SELECT * WHERE { ?s <p> [ \t] , [] }", "?s <p> [], []"),
        ("SELECT * WHERE { [ <p> <q> ; ] }", "    <p> <q> ;\n  ]"),
        # Prologue declarations keep their source order.
        (
            "PREFIX a: <a> BASE <b> PREFIX c: <c> SELECT * {}",
            "PREFIX a: <a>\nBASE <b>\nPREFIX c: <c>\n",
        ),
        # A later update operation's prologue starts after a blank line.
        (
            "INSERT DATA { <a> <b> <c> } ; PREFIX p: <p> DELETE DATA { <a> <b> <c> }",
            "};\n\nPREFIX p: <p>\n\nDELETE DATA {",
        ),
        # ";" in templates is laid out like in WHERE blocks.
        (
            "CONSTRUCT { ?s <p> ?o ; <q> ?o } WHERE {}",
            "CONSTRUCT {\n  ?s <p> ?o ;\n    <q> ?o\n}",
        ),
        ("SELECT * { ?s <p> [ <a> <b> ; <c> <d> ] }", "    <a> <b> ;\n      <c> <d>"),
        (
            "SELECT * { ?s <p> ?o ; <q> [ <a> <b> ; <c> <d> ] }",
            "      <a> <b> ;\n        <c> <d>",
        ),
        (
            "SELECT ?b WHERE {} GROUP BY STR(?a) ?b <f>(?c) (?d AS ?e)",
            "GROUP BY STR(?a) ?b <f>(?c) (?d AS ?e)",
        ),
        (
            "SELECT ?a WHERE {} GROUP BY ?a HAVING (?a) BOUND(?a)",
            "HAVING (?a) BOUND(?a)",
        ),
        ("DESCRIBE * WHERE {}", "DESCRIBE *\n"),
        # Empty blocks are written "{}".
        ("INSERT DATA { GRAPH <g> { } }", "  GRAPH <g> {}\n"),
        ("SELECT * WHERE { VALUES ?x { } }", "  VALUES ?x {}\n"),
        ("SELECT * WHERE { VALUES (?x ?y) { } }", "  VALUES (?x ?y) {}\n"),
        ("SELECT * {} VALUES () { }", "VALUES () {}"),
        ("INSERT {} WHERE {}", "INSERT {}\nWHERE {}"),
        ("DELETE WHERE { }", "DELETE WHERE {}"),
        ("INSERT DATA { }", "INSERT DATA {}"),
        ('SELECT * WHERE { ?s ?p """{ }""" }', '"""{ }"""'),
        # Built-ins use the recommendation's casing; "SEPARATOR=" is written tight.
        (
            "SELECT * WHERE { FILTER(ISIRI(?x) && isuri(?x) && ISBLANK(?x)"
            " && isliteral(?x) && isnumeric(?x) && SAMETERM(?x, ?x)"
            ' && LANGMATCHES(lang(?x), "en")) }',
            "isIRI(?x) && isURI(?x) && isBlank(?x) && isLiteral(?x) && isNumeric(?x)"
            ' && sameTerm(?x, ?x) && langMatches(LANG(?x), "en")',
        ),
        (
            'SELECT (GROUP_CONCAT(?x ; separator = ",") AS ?y) WHERE {}',
            'GROUP_CONCAT(?x; SEPARATOR=",")',
        ),
    ],
)
def test_layout(query: str, expected: str):
    formatted = sparqlib.format_string(query)
    assert expected in formatted
    assert "\n\n  " not in formatted  # no blank lines inside a block
    assert sparqlib.format_string(formatted) == formatted  # idempotent


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("SELECT * WHERE { # c\n}", "SELECT *\nWHERE { # c\n}"),
        ("INSERT DATA { # c\n}", "INSERT DATA { # c\n}"),
        ("SELECT * WHERE { # c\n # d\n}", "SELECT *\nWHERE { # c\n  # d\n}"),
        (
            "INSERT DATA { GRAPH <g> { # c\n } }",
            "INSERT DATA {\n  GRAPH <g> { # c\n  }\n}",
        ),
    ],
)
def test_comment_in_empty_block_keeps_closing_brace_at_block_indent(
    query: str, expected: str
):
    formatted = sparqlib.format_string(query, preserve_comments=True)
    assert formatted == expected
    assert sparqlib.format_string(formatted, preserve_comments=True) == formatted


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{\n  }", "{}"),
        ('"{ }" { }', '"{ }" {}'),
        ("'''{\n}''' { }", "'''{\n}''' {}"),
        ('"a\\"{ }" { }', '"a\\"{ }" {}'),
        ("<http://x#g> {\n  }", "<http://x#g> {}"),
        ("# { }\n{ }", "# { }\n{}"),
        (":a\\#b {\n}", ":a\\#b {}"),
    ],
)
def test_collapse_empty_braces_skips_strings_iris_and_comments(
    text: str, expected: str
):
    assert collapse_empty_braces(text) == expected


@pytest.mark.parametrize("escape", [r"\u0041", r"\U00000041"])
def test_literal_braces_after_escaped_iri_round_trip(escape: str):
    literal = '"""hello\n{ }\nworld"""'
    query = f"SELECT * WHERE {{ ?s <http://ex/{escape}#p> {literal} }}"
    formatted = sparqlib.format_string(query)
    assert sparqlib.parse(formatted) == sparqlib.parse(query)


def test_reinsert_comments_skips_sources_without_comments(monkeypatch):
    def fail(_text: str) -> None:
        raise AssertionError("the lexer should not run")

    monkeypatch.setattr(comments_module, "_lex", fail)
    assert (
        reinsert_comments("SELECT * {}", "SELECT *\nWHERE {}") == "SELECT *\nWHERE {}"
    )


def _best_serialize_time(operations: int) -> float:
    update = " ;\n".join(
        f"PREFIX p: <p> INSERT DATA {{ <a> <b> <c{i}> }}" for i in range(operations)
    )
    tree = get_parser("update_unit").parse(update)
    timings = []
    for _ in range(5):
        start = time.perf_counter()
        SparqlSerializer(preserve_comments=False).visit_topdown(tree)
        timings.append(time.perf_counter() - start)
    return min(timings)


@pytest.mark.performance
def test_update_serialize_time_grows_linearly_with_prologues():
    # Linear growth gives a ratio near 4; the old per-prologue join gave ~16.
    ratio = _best_serialize_time(4000) / _best_serialize_time(1000)
    assert ratio < 10


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_boolean_literals_are_case_insensitive(algorithm: ParserAlgorithm):
    query = "SELECT * WHERE { ?s <p> TRUE, False VALUES ?b { tRuE } }"
    formatted = sparqlib.format_string(query, algorithm=algorithm)
    assert "?s <p> true, false" in formatted
    assert "VALUES ?b {\n    true\n  }" in formatted


def test_import_does_not_build_parsers_or_the_comment_lexer():
    import subprocess
    import sys

    code = (
        "import sparqlib, sparqlib.comments as c, sparqlib.parser as p;"
        "assert not p._parsers;"
        "assert c._comment_lexer.cache_info().currsize == 0"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_parse_trees_do_not_record_positions():
    tree = sparqlib.parse_query("SELECT * WHERE { ?s ?p ?o }")
    assert tree.meta.empty


@pytest.mark.parametrize(
    ("query", "has_comments"),
    [
        (
            "PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> SELECT * {}",
            False,
        ),
        ('SELECT * WHERE { ?s ?p "# not a comment" }', False),
        ("SELECT * WHERE { ?s ?p ?o } # a comment", True),
        ("# only a comment\nSELECT * {}", True),
    ],
)
def test_parse_detects_comments_exactly_with_lalr(query: str, has_comments: bool):
    from sparqlib.parser import parse_and_detect_comments

    _, found = parse_and_detect_comments(get_parser("unit"), query)
    assert found is has_comments
    tree = sparqlib.parse(query)
    assert (comments_module.source_of(tree) is not None) is has_comments


def test_earley_comment_detection_is_conservative():
    from sparqlib.parser import parse_and_detect_comments

    query = 'SELECT * WHERE { ?s ?p "#" }'
    _, found = parse_and_detect_comments(get_parser("unit", "earley"), query)
    assert found is True  # "#" in the text: keep the source to be safe
    commented = "SELECT * WHERE { ?s ?p ?o } # c"
    assert sparqlib.format_string(commented, algorithm="earley").endswith("} # c")


def test_comment_lexer_keeps_comments_and_reuses_lalr_terminals():
    tokens = comments_module._lex("select * # c\nwhere { ?s <p> ( ) }")
    keys = [t.key for t in tokens]
    assert keys == ["SELECT", "*", "#", "WHERE", "{", "?s", "<p>", "()", "}"]
    lexer = comments_module._comment_lexer("unit", "lalr")
    assert "COMMENT" not in lexer.ignore_types


@pytest.mark.parametrize(
    "edit",
    ["add a triple at the top", "remove most triples"],
)
def test_comments_survive_trees_edited_after_parsing(edit: str):
    source = (
        "SELECT * WHERE {\n  ?a <p> ?b . # one\n  ?c <p> ?d . # two\n  ?e <p> ?f\n}"
    )
    if edit == "add a triple at the top":
        formatted = (
            "SELECT *\nWHERE {\n  ?x <q> ?y .\n  ?a <p> ?b .\n  ?c <p> ?d .\n"
            "  ?e <p> ?f\n}"
        )
        expected = "  ?a <p> ?b . # one\n  ?c <p> ?d . # two\n"
    else:
        formatted = "SELECT *\nWHERE {\n  ?e <p> ?f\n}"
        expected = "WHERE { # one\n  # two\n  ?e <p> ?f\n}"
    assert expected in reinsert_comments(source, formatted)


@pytest.mark.parametrize("term", ['"a"', "<a>", "?a", "ex:a"])
def test_comment_stays_on_original_term_after_case_distinct_insertion(term: str):
    source = f"select * where {{ ?s <p> {term} # retained\n}}"
    inserted = f"  ?s <p> {term.replace('a', 'A')} ."
    original = f"  ?s <p> {term}"
    formatted = f"SELECT *\nWHERE {{\n{inserted}\n{original}\n}}"
    assert reinsert_comments(source, formatted).endswith(f"{original} # retained\n}}")


def _best_reinsert_time(triples: int) -> float:
    source = (
        "SELECT * WHERE {\n"
        + "".join(f"  ?s{i} <p> ?o{i} . # c{i}\n" for i in range(triples))
        + "}"
    )
    last = triples - 1
    edited = f"SELECT *\nWHERE {{\n  ?new <p> ?x .\n  ?s{last} <p> ?o{last}\n}}"
    timings = []
    for _ in range(3):
        start = time.perf_counter()
        reinsert_comments(source, edited)
        timings.append(time.perf_counter() - start)
    return min(timings)


@pytest.mark.performance
def test_comment_reinsertion_grows_linearly_on_edited_trees():
    # The output gains a token and loses most others, which takes the diff
    # fallback and leaves long runs of unmatched tokens. Linear: ratio near 4.
    ratio = _best_reinsert_time(8000) / _best_reinsert_time(2000)
    assert ratio < 10


@pytest.mark.performance
def test_repeated_predicate_edits_keep_comments_and_scale_linearly():
    def best_time(count: int) -> float:
        triples = [f"  ?s{i} <p> ?o{i} ." for i in range(count)]
        lines = [f"{triple} # c{i}" for i, triple in enumerate(triples)]
        source = "SELECT *\nWHERE {\n" + "\n".join(lines) + "\n}"
        edited = ("SELECT *\nWHERE {\n" + "\n".join(triples) + "\n}").replace(
            "<p>", "<q>"
        )
        expected = source.replace("<p>", "<q>")
        timings = []
        for _ in range(3):
            start = time.perf_counter()
            result = reinsert_comments(source, edited)
            timings.append(time.perf_counter() - start)
            assert result == expected
        return min(timings)

    assert best_time(240) / best_time(60) < 10


def test_serializer_instance_can_be_reused_across_trees():
    serializer = SparqlSerializer(preserve_comments=False)
    first = get_parser().parse("SELECT * WHERE { ?s ?p ?o }")
    second = get_parser().parse("INSERT DATA { <a> <b> <c> }")
    assert serializer.visit_topdown(first).strip() == "SELECT *\nWHERE {\n  ?s ?p ?o\n}"
    assert serializer.visit_topdown(second).strip() == "INSERT DATA {\n  <a> <b> <c>\n}"


def test_comment_lexer_reuses_the_parser_that_parsed_the_query():
    import subprocess
    import sys

    code = (
        "import sparqlib, sparqlib.parser as p, sparqlib.comments as c;"
        "out = sparqlib.format_query('SELECT * WHERE { ?s ?p ?o # c\\n}');"
        "assert out.endswith('?o # c\\n}'), out;"
        "assert sorted(p._parsers) == [('query_unit', 'lalr')], sorted(p._parsers);"
        "assert c._comment_lexer('query_unit', 'lalr').callback == {}"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_crlf_line_endings_are_whitespace(algorithm: ParserAlgorithm):
    query = "SELECT * # c\r\nWHERE {\r\n  ?s ?p ?o\r\n}\r\n"
    formatted = sparqlib.format_string(query, algorithm=algorithm)
    assert formatted == "SELECT * # c\nWHERE {\n  ?s ?p ?o\n}"
    assert sparqlib.validate(query, algorithm=algorithm)
