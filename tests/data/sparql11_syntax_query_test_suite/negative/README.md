These queries must be rejected. They are checked by `tests/test_parser_algorithms.py`.

sparqlib only checks the grammar. Some of these queries are grammatically valid but break SPARQL's variable scoping or grouping rules, which are checked after parsing. Those are marked as expected failures in the test, and we leave them to the upstream database engine.
