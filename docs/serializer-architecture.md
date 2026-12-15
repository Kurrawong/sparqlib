# SPARQL Serializer Architecture

This document describes the architecture of the SPARQL serializer implemented in `sparql/serializer.py`.

## Overview

The serializer uses an iterative stack-based approach to traverse and serialize Lark AST trees. This design avoids Python's recursion limit, allowing serialization of queries with arbitrary nesting depth. It also includes robust support for preserving comments and formatting code with proper indentation.

## Core Design

### 1. Stack-Based Traversal

The traversal is managed by a `while` loop that pops frames from an explicit stack. Each frame consists of:

- `node`: The Lark `Tree` or `Token` to process.
- `phase`: Either `ENTER` or `EXIT`.
- `context`: An optional dictionary for passing state down the tree.

```
       +-------------------+
       |    Stack          |
       |                   |
       |  [Node A, ENTER]  | <--- Initial State
       +---------+---------+
                 |
                 v
       +-------------------+
       |   Pop Frame       |
       +---------+---------+
                 |
      Is Node a Tree or Token?
      /                    \
  Token                    Tree
    |                        |
Append value            Lookup Handler
to Output                    |
                    +--------v---------+
                    |   ENTER Handler  |
                    +--------+---------+
                             |
                   +---------v---------+
                   | Returns True?     |
                   | (Skip Children)   |
                   +----+---------+----+
                        |         |
                      Yes         No
                       |          |
                   Continue       v
                               +-----------------------+
                               | Push [Node A, EXIT]   |
                               | Push Children (Rev)   |
                               +-----------------------+
                                          |
                                          v
                                   (Loop continues)
                                          |
                                          v
                               +-----------------------+
                               |   EXIT Handler        |
                               | (After children proc) |
                               +-----------------------+
```

### 2. Handler Pattern

The serializer uses a pre-computed `_handler_map` that associates each `Tree` data type with handlers:

- `enter`: Called before processing children.
- `exit`: Called after processing children.

To optimize performance, the `_handler_map` is cached at the class level and uses unbound methods.

### 3. Traversal Phases

For each `Tree` node:

1. **ENTER**: The `enter` handler is called.
2. If `enter` returns `True`, children are skipped (handled by the handler itself).
3. If `enter` returns `False` or `None`, an `EXIT` frame is pushed, followed by all children in reverse order.
4. **EXIT**: After all children are processed, the `exit` handler is called.

For each `Token`:

- It is processed immediately by `_handle_token`, which appends its value to the result list.

### 4. String Building

The serializer avoids repeated string concatenation. It maintains a list of string parts (`_parts`) and joins them once at the end, which is O(n) instead of O(n²).

## Comment Handling

Comments are not part of the parse tree. The serializer formats the tree without them, then
`sparqlib/comments.py` puts each comment back:

- **Recording**: when `parse`, `format_string` and friends parse a query that has comments (the
  LALR lexer reports each comment it skips), `attach_comments(tree, query, start, algorithm)` stores
  the query text and the parser used on `tree.meta`. Queries without comments record nothing.
- **Reinsertion**: after formatting, `SparqlSerializer.visit_topdown` calls
  `reinsert_comments(source, formatted, indent, parser_key)`. It lexes the source and the
  formatted text with a comment-keeping lexer built from that parser's terminals, then lines the two
  token lists up: greedily first (the output is normally the source with some optional tokens
  dropped). For edited trees it compares the changed region in bounded windows so repeated
  replacements don't trigger a full diff of the remaining query at each edit.
- **Placement**: a comment that ended a line of code stays at the end of the line, after the token
  it followed (the rest of the formatted line moves to an indented continuation line). A comment on
  its own line goes on its own line before the token that followed it, one level deeper before a
  closing `}`, `)` or `]`. Comments after the last token go at the end.

Hand-built trees can still carry `COMMENT` tokens, which the serializer writes on their own lines.

## Formatting and Indentation

The `SparqlSerializer` (and its base `IterativeTreeVisitor`) implements intelligent formatting logic:

- **Indentation**: An internal `_indent` counter tracks the current nesting level. The `_indent_prefix()` method generates the appropriate number of spaces (default 2 per level) based on this counter. Handlers (e.g., for `group_graph_pattern`) increment and decrement this counter.
- **Spacing Rules**: The visitor maintains sets of tokens that should not have spaces around them:
  - `_NO_SPACE_BEFORE`: Tokens like `,`, `;`, `)`, `]` that shouldn't be preceded by a space.
  - `_NO_SPACE_AFTER`: Tokens like `(`, `[` that shouldn't be followed by a space.
- **Stateful Spacing**: A `_no_space_after` flag allows handlers to suppress the space that would normally follow a token.
- **Trailing Space Trim**: `_trim_trailing_space()` is used frequently before emitting newlines or indentation to ensure clean output.

## Token Handling

Token processing in `_handle_token` is the low-level engine of the serializer:

- **Standard Tokens**: Their values are appended to `_parts`, with automatic space insertion unless suppressed by the rules above.
- **Special Tokens**:
  - `DOT_NEWLINE`: Represents a `.` followed by a newline. Used to terminate triples.
  - `RAW`: Allows handlers to inject raw strings directly into the output stream, bypassing some standard spacing rules. This is useful for manual formatting control.
  - `SPACE`: Explicitly inserts a space if permitted by the current context.

## Extending the Serializer

You can extend `SparqlSerializer` to handle custom AST nodes or override existing behavior:

```python
from sparql.serializer import SparqlSerializer
from lark import Tree

class MySerializer(SparqlSerializer):
    def _build_handler_map(self):
        handlers = super()._build_handler_map()
        handlers["my_custom_node"] = {
            "enter": self.__class__._my_node_enter,
            "exit": None
        }
        return handlers

    def _my_node_enter(self, tree: Tree, context: dict) -> bool:
        self._parts.append("CUSTOM_START ")
        return False  # Process children normally
```

## Performance Characteristics

- **Initialization**: The `_handler_map` is cached at the class level for fast instance creation.
- **Traversal**: The iterative approach handles queries of any depth without stack overflow.
- **Memory**: Memory usage is generally lower than recursion due to avoiding Python stack frame overhead.
