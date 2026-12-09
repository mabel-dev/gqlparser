# Changelog

Every change to the syntax tree (a node added, renamed or reshaped) is listed
here, because the tree is public API.

## Unreleased

- `ELEMENT_ID(v)`: a string that identifies the vertex or edge the element variable `v`
  is bound to, usable wherever an expression is (`RETURN`, `WHERE`, `COUNT(DISTINCT ...)`).
  `lower` builds it from the element table's name and its `KEY` column values, so it
  works for edges declared `NO PROPERTIES`, tells apart a vertex and an edge over the
  same table, and tells apart the vertex tables that share a label. It is unique within
  one graph, the same wherever an element is matched, and NULL for an `OPTIONAL MATCH`
  element that matched nothing or a NULL key. Its format
  (`<n>:<element name>:<n>:<key>:...:<last key>`, each `<n>` the length of what
  follows) is not API: compare ids, don't parse them. No syntax tree change:
  `ELEMENT_ID(v)` parses as a `FunctionCall`. Anything but one element variable is a
  `GqlSemanticError`; a quantified edge's variable is refused as it is elsewhere. The
  "element variable as a value" error now suggests it.

- `IN` lists: `expr IN (a, b, ...)` and `expr NOT IN (a, b, ...)`, wherever an expression
  is accepted, at the precedence of the comparisons; GQL's list form `expr IN [a, b]`
  reads the same. **Syntax tree change:** new node `InList(operand, items, negated, span)`,
  added to the `Expression` union. `lower` turns it into sqlparser-rs's `InList`. An empty
  list, `IN` with a subquery, and `IN` with anything but a written list (`IN $values`,
  `IN n.tags`) raise `GqlNotSupportedError`. `IN` is now a reserved word: a variable or
  alias named `in` must be quoted with accents.

- `INCLUDES <graph>, ...` in `CREATE PROPERTY GRAPH`, between the graph's name and
  `VERTEX TABLES` (which is then optional). **Model change:** `PropertyGraph` gains
  `includes`, the names not merged in yet. `parse_property_graph(text, included=[...])`
  takes the parsed included graphs and merges their element tables in, ahead of the
  statement's own. An element name or label in two graphs is a `GqlSemanticError` naming
  both; an included graph that itself includes is a `GqlNotSupportedError`. `lower`
  raises `GqlSemanticError` for a graph whose includes were not merged. Included graph
  names match as SQL names do: case counts only in a double-quoted part.

- Element names and labels match whatever their case: `Cve` and `cve` are one label, an
  edge's `REFERENCES People` finds the vertex table `people`, and a query's `:person`
  finds the label `Person`. `EdgeEndpoint.vertex` is now spelled as the vertex table is
  declared. A graph whose names differ only by case is refused.

## 0.0.4 (2026-11-24)

0.0.3 was tagged but never published: its release failed the format check.

- Bounded quantified edges: `-[e:L]->{m}` and `{m,n}` (`1 <= m <= n <= 16`). **Syntax tree
  change:** new node `Quantifier(minimum, maximum, span)`, and `EdgePattern` gains a
  `quantifier` field (`None` when absent) before `span`. `lower` turns a quantified edge
  into a derived table, the `UNION ALL` of the chains of `m` to `n` repeats. `*`, `+`, `?`,
  `{m,}`, `{,n}`, `{0,n}` and bounds above 16 raise `GqlNotSupportedError`.

## 0.0.2 (2026-11-23)

- Lowering to SQL: `lower(query, graph)` returns a sqlparser-rs statement dict,
  in the format of the release named by `SQLPARSER_FORMAT` (`"0.63"`).
- Graph definitions: `parse_property_graph(text)` reads a SQL/PGQ
  `CREATE PROPERTY GRAPH` into a `PropertyGraph`. The model in `gqlparser.graph`
  is `PropertyGraph`, `VertexTable`, `EdgeTable`, `EdgeEndpoint` and `SqlName`.
- A third error, `GqlSemanticError`: well-formed text that means nothing here.
- `USE` takes a qualified graph name. **Syntax tree change:** `Query.graph` is
  now a tuple of `Identifier`s, one per part, instead of one `Identifier`.
  `lower` accepts the graph's full name or its last part; a delimited name
  that contains dots (`` `ws.coll.g` ``) is one part, so it no longer matches.

## 0.0.1 (2026-11-23)

- Scaffold: package layout, `GqlSyntaxError` / `GqlNotSupportedError`, `Span`,
  and a `parse` that supports no constructs yet.
- Lexer: `tokenize`, `Token` and `TokenKind`, covering the lexical subset
  listed in the README.
- Parser: `parse` returns a `Query`. New syntax tree nodes in `gqlparser.ast`:
  - **names:** `Identifier`;
  - **query structure:** `Query`, `MatchStatement`, `PathPattern`,
    `NodePattern`, `EdgePattern` (with `EdgeDirection`), `ReturnStatement`,
    `ReturnItem`, `SortSpecification`;
  - **literals:** `IntegerLiteral`, `ExactNumberLiteral`,
    `ApproximateNumberLiteral`, `StringLiteral`, `BooleanLiteral`,
    `NullLiteral`, `TemporalLiteral`, `CurrentTemporal`;
  - **other expressions:** `Parameter`, `Variable`, `PropertyReference`,
    `UnaryOperation`, `BinaryOperation`, `IsNull`, `FunctionCall`,
    `CountStar`, `Case`, `WhenClause`;
  - the `Expression` union.
