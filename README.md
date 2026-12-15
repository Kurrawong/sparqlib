# SPARQLib

This package provides parsers and serializers for the [SPARQL 1.1 Query Language](https://www.w3.org/TR/sparql11-query/).

Note: This is not a SPARQL processing engine.

## Install

```shell
pip install sparqlib
```

For CLI support:

```shell
pip install sparqlib[cli]
```

## CLI

SPARQLib provides a command-line interface for formatting SPARQL files.

```shell
sparqlib --help
sparqlib -h
```

### Commands

#### format

Format SPARQL files in-place:

```shell
sparqlib format path/to/query.rq
sparqlib format path/to/directory/
```

Check if files are formatted without making changes:

```shell
sparqlib format --check path/to/query.rq
```

Files that are already formatted are left untouched. Formatted files end with a newline
and keep their line endings (LF or CRLF).

Use the slower Earley parser instead of the default LALR parser:

```shell
sparqlib format --algorithm earley path/to/directory/
```

## Usage

```python
import sparqlib

query = r'''
PREFIX : <http://www.example.org/>
SELECT * WHERE { ?s ?p ?o }
'''

# Use the convenience function
formatted = sparqlib.format_string(query)
print(formatted)
```

### Statement type detection

Determine the type and sub-type of a SPARQL statement:

```python
import sparqlib

# From a statement string
result = sparqlib.statement_type_from_string("SELECT * WHERE { ?s ?p ?o }")
print(result.type)     # SparqlType.QUERY
print(result.subtype)  # QuerySubType.SELECT

# From a parsed tree
tree = sparqlib.parse("INSERT DATA { <s> <p> <o> }")
result = sparqlib.statement_type(tree)
print(result.type)     # SparqlType.UPDATE
print(result.subtype)  # UpdateSubType.INSERT_DATA
```

Supported query sub-types: `SELECT`, `CONSTRUCT`, `DESCRIBE`, `ASK`

Supported update sub-types: `INSERT_WHERE`, `INSERT_DATA`, `DELETE_WHERE`, `DELETE_DATA`, `MODIFY`, `DROP`, `CLEAR`, `LOAD`, `CREATE`, `ADD`, `MOVE`, `COPY`

Note: `MODIFY` includes both `INSERT` and `DELETE` operations. E.g., `DELETE {…} INSERT {…} WHERE {…}`

### Preserving comments

Comments are preserved end-to-end through `format_string` and `parse`/`serialize` by default.
To disable comment preservation, use `preserve_comments=False`:

```python
import sparqlib

query = "SELECT * WHERE { # comment\n  ?s ?p ?o }\n"
formatted = sparqlib.format_string(query)
print(formatted)

tree = sparqlib.parse(query)
print(sparqlib.serialize(tree))

no_comments = sparqlib.format_string(query, preserve_comments=False)
print(no_comments)
```

Notes:

- The query is formatted without its comments first, then each comment is put back next to
  the tokens it sat between in the source, so formatting never moves a comment to another clause.
- A comment that ended a line in the source still ends a line (`SELECT ?x # comment`,
  `WHERE { # comment`); a comment on its own line stays on its own line, indented with the block.
- Exact original spacing is not kept.

For advanced usage with the AST:

```python
import sparqlib
from sparqlib.serializer import SparqlSerializer

tree = sparqlib.parse_query(query)  # records the source, for its comments
serializer = SparqlSerializer()
result = serializer.visit_topdown(tree)
print(result)
```

`sparqlib.parse`, `parse_query` and `parse_update` record the query's source on the
tree when it has comments, and the serializer uses it to put the comments back; the tree itself has no
comment nodes. A raw Lark parser from `sparqlib.parser.get_parser` records nothing, so
its trees serialize without comments.

## Features

### Parsing algorithm

sparqlib parses with Lark's LALR parser by default. It runs in linear time, and its
contextual lexer follows the SPARQL 1.1 rule of splitting input into tokens by longest
match. For example, in `?o +1` the `+1` is the number +1, and in `<a><b>+11` the
object is the number +11.

The same rule applies inside expressions. `?a +1` and `?a+1` are `?a` followed by the
signed number `+1`, and `1-1` is `1` followed by `-1`. SPARQL still treats both as
additions, but the parse tree holds a signed number rather than a `+` or `-` operator.
The formatter therefore writes them as `?a +1` and `1 -1`: putting a space after the
sign would change the parse tree. Write `?a + 1` if you want the operator form.

Lark's Earley parser is available as a fallback. It is much slower on large queries and
its lexer can split input differently (it reads `<a><b>+11` as the path `<b>+` followed
by `11`). Use it if you depend on the trees that earlier sparqlib versions produced:

```python
import sparqlib

tree = sparqlib.parse_query("SELECT * WHERE { ?s ?p ?o }", algorithm="earley")
```

Every `parse*`, `validate*` and `format_*` function, and `statement_type_from_string`,
accepts `algorithm="lalr"` (default) or `algorithm="earley"`.

The Earley fallback may be deprecated and then removed in a future release. If you rely
on it, please open an issue describing the queries that need it.

To get a Lark parser directly, use `sparqlib.parser.get_parser(start, algorithm)`, where
`start` is `"unit"` (query or update), `"query_unit"` or `"update_unit"`. Parsers are
built on first use and reused for the rest of the process, including across threads.

The module-level `sparql_parser`, `sparql_query_parser` and `sparql_update_parser`
objects have been removed. Use `get_parser("unit")`, `get_parser("query_unit")` and
`get_parser("update_unit")` instead.

`sparqlib.comments.scan_raw_comments` and `RawComment` have been removed, and
`attach_comments` now takes the query text (`attach_comments(tree, query)`) instead of a
list of scanned comments. Use `sparqlib.parse(..., preserve_comments=True)` to get a
tree whose comments the serializer puts back.

Parse trees no longer carry source positions (`tree.meta.line`, `start_pos` and so on):
recording them roughly doubled parse time and nothing in sparqlib reads them.

### Iterative Stack-Based Serializer

The SPARQL serializer uses an iterative stack-based approach, allowing serialization of queries with arbitrary complexity and nesting depth (e.g., 1500+ nested OPTIONALs) without triggering Python's `RecursionError`.

#### Deep Nesting Example

```python
from sparqlib.parser import get_parser
from sparqlib.serializer import SparqlSerializer

# Create a deeply nested query string
depth = 2000
query = "SELECT * WHERE { " + ("OPTIONAL { " * depth) + "?s ?p ?o" + (" }" * depth) + " }"

# Parse and serialize (no RecursionError)
tree = get_parser("query_unit").parse(query)
serializer = SparqlSerializer()
result = serializer.visit_topdown(tree)
print(f"Successfully serialized query with nesting depth {depth}")
```

### Extensibility

The serializer can be extended through subclassing to customize output:

```python
from sparqlib.serializer import SparqlSerializer
from lark import Tree

class CustomSerializer(SparqlSerializer):
    def _build_handler_map(self):
        handlers = super()._build_handler_map()
        handlers["var"] = {"enter": CustomSerializer._custom_var_enter, "exit": None}
        return handlers

    def _custom_var_enter(self, tree: Tree, context: dict) -> bool:
        self._parts.append(tree.children[0].value.upper())
        self._parts.append(" ")
        return True
```

## Conformance

The parser and serializer passes all 1,070+ tests including those from the https://github.com/w3c/rdf-tests repository.
