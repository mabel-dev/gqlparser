"""Property graph definitions: SQL/PGQ `CREATE PROPERTY GRAPH` text to a `PropertyGraph`.

This reads structure only. It cannot check that tables or columns exist (it has
no catalog), so forms that need a table's schema to complete (`PROPERTIES ALL
COLUMNS`, a missing `PROPERTIES` or `KEY` clause, foreign-key defaults) are
refused: use the canonical text an engine's `SHOW CREATE PROPERTY GRAPH` returns.

`INCLUDES <graph>, ...` brings in other graphs' element tables. That text has to
come from the caller too: parse once to learn `includes`, fetch those
definitions, then parse again with them as `included`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import replace

from gqlparser.errors import GqlNotSupportedError
from gqlparser.errors import GqlSemanticError
from gqlparser.errors import GqlSyntaxError
from gqlparser.lexer import Token
from gqlparser.lexer import TokenKind
from gqlparser.lexer import tokenize


@dataclass(frozen=True, slots=True)
class SqlName:
    """A SQL identifier as written in the DDL: `quoted` when it was double-quoted."""

    value: str
    quoted: bool


@dataclass(frozen=True, slots=True)
class EdgeEndpoint:
    """`SOURCE KEY (key) REFERENCES vertex (references)`"""

    key: tuple[SqlName, ...]
    vertex: str  # the referenced vertex element's name
    references: tuple[SqlName, ...]


@dataclass(frozen=True, slots=True)
class VertexTable:
    name: str  # element name: the AS name, or the relation's last part
    relation: tuple[SqlName, ...]
    key: tuple[SqlName, ...]
    label: str
    properties: tuple[tuple[str, SqlName], ...]  # (property name, column)


@dataclass(frozen=True, slots=True)
class EdgeTable:
    name: str
    relation: tuple[SqlName, ...]
    key: tuple[SqlName, ...]
    source: EdgeEndpoint
    destination: EdgeEndpoint
    label: str
    properties: tuple[tuple[str, SqlName], ...]


@dataclass(frozen=True, slots=True)
class PropertyGraph:
    name: tuple[SqlName, ...]
    vertex_tables: tuple[VertexTable, ...]
    edge_tables: tuple[EdgeTable, ...]
    # graphs named by INCLUDES whose element tables are not merged in yet
    includes: tuple[tuple[SqlName, ...], ...] = ()


def parse_property_graph(
    text: str, included: Iterable[PropertyGraph] | None = None
) -> PropertyGraph:
    """Read one `CREATE PROPERTY GRAPH` statement.

    `included` is the parsed definition of every graph its INCLUDES clause names;
    their element tables are merged in, ahead of the statement's own. Without it,
    a statement with INCLUDES comes back with those names in `includes`, and
    `lower` refuses it.
    """
    reader = _DdlReader(tokenize(text))
    graph = reader.statement()
    if included is not None:
        graph = _merge(graph, tuple(included), reader.positions)
    return _check(graph, reader.positions)


def _full_name(name: tuple[SqlName, ...]) -> str:
    return ".".join(part.value for part in name)


def _folded(name: tuple[SqlName, ...]) -> tuple[str, ...]:
    """What a SQL name matches by: case counts only in a double-quoted part."""
    return tuple(part.value if part.quoted else part.value.lower() for part in name)


def _merge(graph: PropertyGraph, included: tuple[PropertyGraph, ...], positions: dict):
    """`graph` with the element tables of the graphs its INCLUDES names.

    A name or label may belong to one graph only, so nothing here can shadow
    anything: every collision is refused, naming both graphs.
    """
    supplied: dict[tuple[str, ...], PropertyGraph] = {}
    for other in included:
        key = _folded(other.name)
        if key in supplied:
            raise ValueError(f"the included graph `{_full_name(other.name)}` was given twice")
        supplied[key] = other

    vertices: list[VertexTable] = []
    edges: list[EdgeTable] = []
    name_owner: dict[str, str] = {}
    label_owner: dict[str, str] = {}

    def claim(owner: str, elements, at: tuple[int, int]) -> None:
        for element in elements:
            for what, value, owners in (
                ("element table", element.name, name_owner),
                ("label", element.label, label_owner),
            ):
                # a clash inside one graph is `_check`'s to report, at the element
                first = owners.setdefault(value.lower(), owner)
                if first != owner:
                    raise GqlSemanticError(
                        f"the {what} `{value}` is in both `{first}` and `{owner}`", *at
                    )

    for index, name in enumerate(graph.includes):
        at = positions[("INCLUDES", index)]
        full = _full_name(name)
        other = supplied.pop(_folded(name), None)
        if other is None:
            raise GqlSemanticError(f"the included graph `{full}` was not supplied", *at)
        if other.includes:
            raise GqlNotSupportedError(
                f"`{full}` itself includes other graphs; nested INCLUDES is not supported", *at
            )
        claim(full, (*other.vertex_tables, *other.edge_tables), at)
        vertices.extend(other.vertex_tables)
        edges.extend(other.edge_tables)
    if supplied:
        unnamed = ", ".join(f"`{_full_name(other.name)}`" for other in supplied.values())
        raise ValueError(f"`{_full_name(graph.name)}` does not include {unnamed}")

    for element in (*graph.vertex_tables, *graph.edge_tables):
        claim(_full_name(graph.name), (element,), positions[element.name.lower()])
    return PropertyGraph(
        graph.name, (*vertices, *graph.vertex_tables), (*edges, *graph.edge_tables)
    )


def _check(graph: PropertyGraph, positions: dict) -> PropertyGraph:
    """Structural consistency: everything that can be checked without a catalog.

    `positions` maps an element name (lower-cased), or (edge name, "SOURCE"/"DESTINATION"),
    to the (line, column) where it was written, so each error points at the text at fault.

    Element names and labels are SQL names, so they match whatever their case. The
    graph returned spells each edge's endpoint as its vertex table is declared.
    """
    # shortcut: a double-quoted element name or label folds case too, so "A" and "a"
    # collide; keep the quoting on the model when someone needs both
    elements = [*graph.vertex_tables, *graph.edge_tables]
    names: set[str] = set()
    labels: set[str] = set()
    for element in elements:
        if element.name.lower() in names:
            raise GqlSemanticError(
                f"two element tables are both named `{element.name}`",
                *positions[element.name.lower()],
            )
        names.add(element.name.lower())
        if element.label.lower() in labels:
            raise GqlSemanticError(
                f"the label `{element.label}` is on more than one element table, "
                "which is not supported yet",
                *positions[element.name.lower()],
            )
        labels.add(element.label.lower())
        properties = [p for p, _ in element.properties]
        duplicate = next((p for p in properties if properties.count(p) > 1), None)
        if duplicate is not None:
            raise GqlSemanticError(
                f"`{element.name}` declares the property `{duplicate}` twice",
                *positions[element.name.lower()],
            )
    vertices = {v.name.lower(): v.name for v in graph.vertex_tables}
    edges = []
    for edge in graph.edge_tables:
        declared = {}
        for end, endpoint in (("SOURCE", edge.source), ("DESTINATION", edge.destination)):
            # with INCLUDES still to merge, the vertex may be one of theirs
            declared[end] = vertices.get(endpoint.vertex.lower(), endpoint.vertex)
            if endpoint.vertex.lower() not in vertices and not graph.includes:
                raise GqlSemanticError(
                    f"`{edge.name}` {end} references `{endpoint.vertex}`, "
                    "which is not a vertex table of this graph",
                    *positions[(edge.name, end)],
                )
            if len(endpoint.key) != len(endpoint.references):
                raise GqlSemanticError(
                    f"`{edge.name}` {end} KEY has {len(endpoint.key)} column(s) but "
                    f"REFERENCES has {len(endpoint.references)}",
                    *positions[(edge.name, end)],
                )
        edges.append(
            replace(
                edge,
                source=replace(edge.source, vertex=declared["SOURCE"]),
                destination=replace(edge.destination, vertex=declared["DESTINATION"]),
            )
        )
    return replace(graph, edge_tables=tuple(edges))


def _found(token: Token) -> str:
    return "the end of the statement" if token.kind is TokenKind.END else f"`{token.value}`"


class _DdlReader:
    __slots__ = ("index", "positions", "tokens")

    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.index = 0
        self.positions: dict = {}

    def peek(self) -> Token:
        return self.tokens[self.index]

    def advance(self) -> Token:
        token = self.tokens[self.index]
        if token.kind is not TokenKind.END:
            self.index += 1
        return token

    def is_word(self, word: str) -> bool:
        token = self.peek()
        return token.kind is TokenKind.WORD and token.value.upper() == word

    def is_punct(self, punctuation: str) -> bool:
        token = self.peek()
        return token.kind is TokenKind.PUNCTUATION and token.value == punctuation

    def accept_word(self, word: str) -> bool:
        if self.is_word(word):
            self.advance()
            return True
        return False

    def accept_punct(self, punctuation: str) -> bool:
        if self.is_punct(punctuation):
            self.advance()
            return True
        return False

    def expect_word(self, word: str) -> None:
        if not self.accept_word(word):
            self.syntax(f"expected `{word}`, found {_found(self.peek())}")

    def expect_punct(self, punctuation: str) -> None:
        if not self.accept_punct(punctuation):
            self.syntax(f"expected `{punctuation}`, found {_found(self.peek())}")

    def syntax(self, message: str):
        token = self.peek()
        raise GqlSyntaxError(message, token.span.line, token.span.column)

    def unsupported(self, message: str):
        token = self.peek()
        raise GqlNotSupportedError(message, token.span.line, token.span.column)

    # --- names -----------------------------------------------------------------

    def name(self, what: str) -> SqlName:
        token = self.peek()
        if token.kind is TokenKind.WORD:
            self.advance()
            return SqlName(token.value, False)
        if token.kind is TokenKind.DOUBLE_QUOTED:
            self.advance()
            return SqlName(token.value, True)
        if token.kind is TokenKind.PARAMETER:
            # `$planets`: the lexer reads `$name` as a parameter; in a DDL name it is a relation name
            self.advance()
            return SqlName("$" + token.value, False)
        self.syntax(f"expected {what}, found {_found(token)}")

    def qualified_name(self, what: str) -> tuple[SqlName, ...]:
        parts = [self.name(what)]
        while self.accept_punct("."):
            parts.append(self.name(what))
        return tuple(parts)

    def column_list(self) -> tuple[SqlName, ...]:
        self.expect_punct("(")
        columns = [self.name("a column name")]
        while self.accept_punct(","):
            columns.append(self.name("a column name"))
        self.expect_punct(")")
        return tuple(columns)

    # --- statement -------------------------------------------------------------

    def statement(self) -> PropertyGraph:
        self.expect_word("CREATE")
        if self.accept_word("OR"):
            self.expect_word("REPLACE")
        self.expect_word("PROPERTY")
        self.expect_word("GRAPH")
        if self.accept_word("IF"):
            self.expect_word("NOT")
            self.expect_word("EXISTS")
        name = self.qualified_name("a graph name")

        includes: list[tuple[SqlName, ...]] = []
        if self.accept_word("INCLUDES"):
            while True:
                at = self.peek().span
                included = self.qualified_name("a graph name")
                if _folded(included) in map(_folded, includes):
                    raise GqlSemanticError(
                        f"`{_full_name(included)}` is included twice", at.line, at.column
                    )
                self.positions[("INCLUDES", len(includes))] = (at.line, at.column)
                includes.append(included)
                if not self.accept_punct(","):
                    break

        # a graph that includes others may add edges alone, or nothing at all
        vertices = []
        if not includes or self.is_word("VERTEX"):
            self.expect_word("VERTEX")
            self.expect_word("TABLES")
            self.expect_punct("(")
            vertices.append(self.element(edge=False))
            while self.accept_punct(","):
                vertices.append(self.element(edge=False))
            self.expect_punct(")")

        edges = []
        if self.accept_word("EDGE"):
            self.expect_word("TABLES")
            self.expect_punct("(")
            edges.append(self.element(edge=True))
            while self.accept_punct(","):
                edges.append(self.element(edge=True))
            self.expect_punct(")")

        self.accept_punct(";")
        if self.peek().kind is not TokenKind.END:
            self.syntax(f"expected the end of the statement, found {_found(self.peek())}")
        return PropertyGraph(name, tuple(vertices), tuple(edges), tuple(includes))

    def element(self, edge: bool):
        start = self.peek().span
        relation = self.qualified_name("a table name")
        element_name = relation[-1].value
        if self.accept_word("AS"):
            element_name = self.name("an element name").value
        # the first element of a name keeps its position, so a duplicate points at the original
        self.positions.setdefault(element_name.lower(), (start.line, start.column))
        if not self.is_word("KEY"):
            self.unsupported(
                f"`{element_name}` has no KEY clause; a default key needs the table's "
                "schema, which is not supported yet. Use the definition from "
                "SHOW CREATE PROPERTY GRAPH"
            )
        self.advance()
        key = self.column_list()

        source = destination = None
        if edge:
            source = self.endpoint("SOURCE", element_name)
            destination = self.endpoint("DESTINATION", element_name)

        if self.is_word("DEFAULT"):
            self.unsupported("`DEFAULT LABEL` is not supported yet")
        label = element_name  # SQL/PGQ: without a LABEL clause the label is the element name
        properties = None
        if self.accept_word("LABEL"):
            label = self.name("a label").value
            properties = self.properties(element_name)
        if self.is_word("LABEL"):
            self.unsupported("more than one label on an element table is not supported yet")
        if properties is None:
            properties = self.properties(element_name)

        if edge:
            return EdgeTable(element_name, relation, key, source, destination, label, properties)
        return VertexTable(element_name, relation, key, label, properties)

    def endpoint(self, end: str, element_name: str) -> EdgeEndpoint:
        self.expect_word(end)
        if not self.is_word("KEY"):
            self.unsupported(
                f"`{element_name}` {end} has no KEY ... REFERENCES; a default needs a "
                "foreign key from the schema, which is not supported yet. Use the "
                "definition from SHOW CREATE PROPERTY GRAPH"
            )
        self.advance()
        key = self.column_list()
        self.expect_word("REFERENCES")
        at = self.peek().span
        self.positions[(element_name, end)] = (at.line, at.column)
        vertex = self.name("a vertex table name").value
        references = self.column_list()
        return EdgeEndpoint(key, vertex, references)

    def properties(self, element_name: str) -> tuple[tuple[str, SqlName], ...]:
        if self.accept_word("NO"):
            self.expect_word("PROPERTIES")
            return ()
        if not self.is_word("PROPERTIES"):
            self.unsupported(
                f"`{element_name}` has no PROPERTIES clause, which means all columns; "
                "that needs the table's schema, which is not supported yet. Use the "
                "definition from SHOW CREATE PROPERTY GRAPH"
            )
        self.advance()
        if self.is_word("ALL"):
            self.unsupported(
                "`PROPERTIES ALL COLUMNS` needs the table's schema, which is not supported "
                "yet. Use the definition from SHOW CREATE PROPERTY GRAPH"
            )
        if self.is_word("ARE"):
            self.unsupported("`PROPERTIES ARE ...` is not supported yet")
        self.expect_punct("(")
        properties = [self.property()]
        while self.accept_punct(","):
            properties.append(self.property())
        self.expect_punct(")")
        return tuple(properties)

    def property(self) -> tuple[str, SqlName]:
        column = self.name("a column name")
        if not (self.is_punct(",") or self.is_punct(")") or self.is_word("AS")):
            self.unsupported("expression properties are not supported yet; use a column")
        name = column.value
        if self.accept_word("AS"):
            name = self.name("a property name").value
        return name, column
