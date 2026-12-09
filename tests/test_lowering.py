import json
import os
import sys

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

import pytest
from lowering_cases import CASES
from lowering_cases import PEOPLE

import gqlparser
from gqlparser import GqlNotSupportedError
from gqlparser import GqlSemanticError
from gqlparser import GqlSyntaxError
from gqlparser.graph import EdgeEndpoint
from gqlparser.graph import SqlName

with open(os.path.join(HERE, "fixtures", "lowering.json")) as f:
    FIXTURES = json.load(f)


def normalise(tree):
    if type(tree) is dict:
        return {k: normalise(v) for k, v in tree.items() if k != "span"}
    if type(tree) in (list, tuple):
        return [normalise(v) for v in tree]
    return tree


def lower(gql, ddl=PEOPLE):
    return gqlparser.lower(gqlparser.parse(gql), gqlparser.parse_property_graph(ddl))


def refused(gql, error, ddl=PEOPLE):
    with pytest.raises(error) as err:
        lower(gql, ddl)
    return err.value


# --- lowering matches sqlparser's own parse of the expected SQL ---------------------


def test_every_case_has_a_fixture():
    assert sorted(FIXTURES) == sorted(c.name for c in CASES), "run dev/make_lowering_fixtures.py"


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_lowering_matches_fixture(case):
    assert normalise(lower(case.gql, case.ddl)) == FIXTURES[case.name]


def test_format_version_is_declared():
    assert gqlparser.SQLPARSER_FORMAT == "0.63"


def test_every_identifier_value_and_token_has_a_span():
    # sqlparser refuses to render a tree with any of these missing
    missing = []

    def walk(tree, path):
        if type(tree) is dict:
            is_word = "keyword" in tree  # a token's Word carries no span; its AttachedToken does
            needs_span = not is_word and (
                "quote_style" in tree or "token" in tree or (path and path[-1] == "Value")
            )
            if needs_span and "span" not in tree:
                missing.append(path)
            for key, value in tree.items():
                walk(value, path + [key])
        elif type(tree) in (list, tuple):
            for value in tree:
                walk(value, path)

    for case in CASES:
        walk(lower(case.gql, case.ddl), [])
    assert missing == []


def test_spans_carry_gql_positions():
    statement = lower("USE g MATCH (p:Person)\n  WHERE p.age > 30 RETURN p.name")
    where = statement["Query"]["body"]["Select"]["selection"]["BinaryOp"]
    age = where["left"]["CompoundIdentifier"][1]
    assert (age["span"]["start"]["line"], age["span"]["start"]["column"]) == (2, 11)


def test_lowering_is_repeatable_and_returns_fresh_trees():
    first, second = lower(CASES[1].gql), lower(CASES[1].gql)
    assert first == second and first is not second


# --- semantic errors -------------------------------------------------------------


@pytest.mark.parametrize(
    "gql, message",
    [
        ("MATCH (p:Person) RETURN p.name", "has no USE; start it with `USE g`"),
        ("USE other MATCH (p:Person) RETURN p.name", "uses `other`, but the graph is `g`"),
        ("USE g MATCH (p:Persn) RETURN p.name", "no label `Persn`. Did you mean `Person`?"),
        ("USE g MATCH (p:KNOWS) RETURN p.name", "`KNOWS` is an edge label, used here on a node"),
        ("USE g MATCH (p)-[:Person]->(q) RETURN p.name", "`Person` is a node label, used here on an edge"),
        ("USE g MATCH (p:Person) RETURN p.nmae", "no property `nmae`"),
        ("USE g MATCH (c:Company)-[:WORKS_AT]->(p:Person) RETURN c.name",
         "`WORKS_AT` points from `Person` to `Company`, but here it points from `Company` to `Person`; reverse the arrow"),
        ("USE g MATCH (a:Person)-[:KNOWS]->(c:Company) RETURN a.name",
         "`KNOWS` connects `Person` to `Person`, not `Person` to `Company`"),
        ("USE g MATCH (p:Person) MATCH (p:Company) RETURN p.name", "`p` is already a `Person`"),
        ("USE g MATCH (x) RETURN x.name", "this node needs a label"),
        ("USE g MATCH (a:Person)-[]->(b:Person) RETURN a.name", "this edge needs a label"),
        ("USE g MATCH (a)-[:KNOWS]->(b)-[:WORKS_AT]->(c), (c)-[:KNOWS]->(d) RETURN a.name",
         "`KNOWS` connects `Person` to `Person`, not `Company` to `Person`"),
        ("USE g MATCH (a:Person)-[e:KNOWS]->(b) MATCH (e)-[:KNOWS]->(b) RETURN a.name",
         "`e` is an edge variable, used here on a node"),
        ("USE g MATCH (p:Person) WHERE q.age > 1 RETURN p.name", "`q` is not a variable here"),
        ("USE g MATCH (p:Person) RETURN p.name AS n GROUP BY m", "`GROUP BY m` names no RETURN item"),
        ("USE g MATCH (p:Person) RETURN p.name, p.age AS name", "two RETURN items are both named `name`"),
        ("USE g MATCH (p:Person) RETURN ELEMENT_ID() AS i", "ELEMENT_ID takes one element variable"),
        ("USE g MATCH (p:Person) RETURN ELEMENT_ID(p, p) AS i", "ELEMENT_ID takes one element variable"),
        ("USE g MATCH (p:Person) RETURN ELEMENT_ID(p.name) AS i", "ELEMENT_ID takes one element variable"),
        ("USE g MATCH (p:Person) RETURN ELEMENT_ID(DISTINCT p) AS i", "ELEMENT_ID takes one element variable"),
        ("USE g MATCH (p:Person) RETURN ELEMENT_ID(q) AS i", "`q` is not a variable here"),
    ],
)  # fmt: skip
def test_semantic_errors(gql, message):
    err = refused(gql, GqlSemanticError)
    assert message in err.message, err.message


# --- quantified edges --------------------------------------------------------------


def test_a_quantified_edge_must_end_where_it_starts():
    err = refused(
        "USE g MATCH (p:Person)-[:WORKS_AT]->{1,2}(c:Company) RETURN c.name AS n", GqlSemanticError
    )
    assert "`WORKS_AT` runs from `Person` to `Company`, so it can't be repeated" in err.message


def test_one_repeat_of_an_edge_between_different_nodes_is_fine():
    lower("USE g MATCH (p:Person)-[:WORKS_AT]->{1}(c:Company) RETURN c.name AS n")


def test_a_quantified_edge_where_cannot_name_other_variables():
    err = refused(
        "USE g MATCH (a:Person)-[e:KNOWS WHERE a.age > 1]->{1,2}(b:Person) RETURN b.name AS n",
        GqlSemanticError,
    )
    assert "`a` is not a variable here" in err.message


@pytest.mark.parametrize(
    "gql, message",
    [
        ("USE g MATCH (a:Person)-[k:KNOWS]->{1,2}(b:Person) RETURN k.x AS x", "`k` is a quantified edge"),
        ("USE g MATCH (a:Person)-[k:KNOWS]->{1,2}(b:Person) RETURN k AS x", "`k` is a quantified edge"),
        ("USE g MATCH (a:Person)-[k:KNOWS]->{1,2}(b:Person) WHERE k.x = 1 RETURN a.name AS n", "`k` is a quantified edge"),
        ("USE g MATCH (a:Person) OPTIONAL MATCH (a)-[:KNOWS]->{1,2}(b:Person) RETURN b.name AS n",
         "a quantified edge inside OPTIONAL MATCH"),
        ("USE g MATCH (a:Person)-[k:KNOWS]->{1,2}(b:Person)-[k:KNOWS]->{1,2}(c:Person) RETURN a.name AS n",
         "`k` is used twice"),
    ],
)  # fmt: skip
def test_quantified_edge_refusals(gql, message):
    err = refused(gql, GqlNotSupportedError)
    assert message in err.message, err.message


def test_a_quantified_edge_lowers_to_one_branch_per_length():
    statement = lower("USE g MATCH (a:Person)-[:KNOWS]->{2,5}(b:Person) RETURN b.name AS n")
    derived = statement["Query"]["body"]["Select"]["from"][0]["joins"][0]["relation"]["Derived"]
    body, branches = derived["subquery"]["body"], 1
    while "SetOperation" in body:
        assert (
            body["SetOperation"]["op"] == "Union"
            and body["SetOperation"]["set_quantifier"] == "All"
        )
        body, branches = body["SetOperation"]["left"], branches + 1
    assert branches == 4  # lengths 2, 3, 4 and 5


def test_inferred_labels_that_conflict():
    err = refused(
        "USE g MATCH (c:Company)<-[:WORKS_AT]-(x)<-[:WORKS_AT]-(p:Person) RETURN c.name",
        GqlSemanticError,
    )
    assert "would have to be both" in err.message


def test_wrong_way_edge_points_at_the_edge():
    err = refused(
        "USE g MATCH (c:Company)\n  -[:WORKS_AT]->(p:Person) RETURN c.name", GqlSemanticError
    )
    assert (err.line, err.column) == (2, 3)


# --- not supported -----------------------------------------------------------------


@pytest.mark.parametrize(
    "gql, message",
    [
        ("USE g OPTIONAL MATCH (p:Person) RETURN p.name", "starts with OPTIONAL MATCH"),
        ("USE g MATCH (p:Person) OPTIONAL MATCH (c:Company) RETURN p.name", "shares no variable"),
        ("USE g MATCH (p:Person), (q:Person) OPTIONAL MATCH (p)-[:KNOWS]->(r) WHERE r.age > q.age RETURN p.name",
         "refers to `q`, which its own pattern doesn't mention"),
        ("USE g MATCH (p:Person) RETURN p", "or ELEMENT_ID(p) to identify it"),
        ("USE g MATCH (a:Person)-[k:KNOWS]->{1,2}(b:Person) RETURN ELEMENT_ID(k) AS i",
         "`k` is a quantified edge"),
        ("USE g MATCH (p:Person) RETURN COUNT(p) AS n", "using the element variable `p` as a value"),
        ("USE g MATCH (p:Person) RETURN p.age + 1", "isn't a property needs `AS name`"),
        ("USE g MATCH (p:Person) RETURN p.name AS n, COUNT(*) AS c", "mixes aggregates"),
        ("USE g MATCH (p:Person) RETURN COUNT(*) AS c GROUP BY p", "grouping by an element variable"),
        ("USE g MATCH (p:Person) RETURN p.name.first AS f", "property access on anything but an element variable"),
        ("USE g MATCH (p:Person) WHERE p.born < CURRENT_DATE + DURATION 'P1Y2M' RETURN p.name", "the duration 'P1Y2M'"),
        ("USE g MATCH (`$x`:Person) RETURN `$x`.name AS n", "variable names starting with `$`"),
        ("USE g MATCH (p:Person) RETURN p.name IN ('a') AS x, COUNT(*) IN (1) AS c", "mixes aggregates"),
        ("USE g MATCH (p:Person) WHERE p.name IN ('a', p) RETURN p.name", "using the element variable `p` as a value"),
    ],
)  # fmt: skip
def test_not_supported(gql, message):
    err = refused(gql, GqlNotSupportedError)
    assert message in err.message, err.message
    assert "not supported yet" in err.message


def test_all_aggregates_need_no_group_by():
    statement = lower("USE g MATCH (p:Person) RETURN COUNT(*) AS c, MAX(p.age) AS oldest")
    assert statement["Query"]["body"]["Select"]["group_by"] == {"Expressions": [[], []]}


def test_use_names_a_qualified_graph_in_full_or_by_its_last_part():
    ddl = PEOPLE.replace("PROPERTY GRAPH g", "PROPERTY GRAPH ws.coll.g")
    assert lower("USE ws.coll.g MATCH (p:Person) RETURN p.name", ddl)
    assert lower("USE g MATCH (p:Person) RETURN p.name", ddl)


@pytest.mark.parametrize("use", ["coll.g", "other.coll.g", "`ws.coll.g`"])
def test_use_refuses_any_other_name_for_a_qualified_graph(use):
    ddl = PEOPLE.replace("PROPERTY GRAPH g", "PROPERTY GRAPH ws.coll.g")
    err = refused(f"USE {use} MATCH (p:Person) RETURN p.name", GqlSemanticError, ddl)
    assert "but the graph is `ws.coll.g`" in err.message


@pytest.mark.parametrize("duration, amount, field", [("P3D", "3", "Day"), ("P2W", "14", "Day"),
                         ("P1Y", "1", "Year"), ("P6M", "6", "Month"), ("PT12H", "12", "Hour"),
                         ("PT5M", "5", "Minute"), ("PT30S", "30", "Second")])  # fmt: skip
def test_durations(duration, amount, field):
    statement = lower(f"USE g MATCH (p:Person) WHERE p.born > DURATION '{duration}' RETURN p.name")
    interval = statement["Query"]["body"]["Select"]["selection"]["BinaryOp"]["right"]["Interval"]
    assert interval["value"]["Value"]["value"] == {"SingleQuotedString": amount}
    assert interval["leading_field"] == field


# --- parse_property_graph ------------------------------------------------------------


def test_parse_property_graph_structure():
    graph = gqlparser.parse_property_graph(PEOPLE)
    assert graph.name == (SqlName("g", False),)
    people, companies = graph.vertex_tables
    assert people.name == "people" and people.label == "Person"
    assert people.relation == (SqlName("db", False), SqlName("people", False))
    assert people.key == (SqlName("id", False),)
    assert companies.properties == (
        ("id", SqlName("id", False)),
        ("name", SqlName("legal_name", False)),
    )
    employment, knows, managed = graph.edge_tables
    assert employment.source == EdgeEndpoint(
        (SqlName("person_id", False),), "people", (SqlName("id", False),)
    )
    assert employment.properties == (("since", SqlName("since", False)),)
    assert knows.properties == ()
    assert managed.name == "managed" and managed.relation[-1].value == "people"


def test_label_defaults_to_the_element_name():
    graph = gqlparser.parse_property_graph(
        "CREATE PROPERTY GRAPH g VERTEX TABLES (db.people KEY (id) PROPERTIES (id))"
    )
    assert graph.vertex_tables[0].label == "people"


def test_quoting_and_dollar_names_are_kept():
    graph = gqlparser.parse_property_graph(
        'CREATE OR REPLACE PROPERTY GRAPH IF NOT EXISTS "G" VERTEX TABLES '
        '($planets AS p KEY ("Id") LABEL Planet PROPERTIES ("Id" AS id, name));'
    )
    planet = graph.vertex_tables[0]
    assert graph.name == (SqlName("G", True),)
    assert planet.relation == (SqlName("$planets", False),)
    assert planet.properties == (("id", SqlName("Id", True)), ("name", SqlName("name", False)))


@pytest.mark.parametrize(
    "ddl, message",
    [
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t LABEL A PROPERTIES (x))", "no KEY clause"),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A)", "no PROPERTIES clause"),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES ALL COLUMNS)", "ALL COLUMNS"),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) DEFAULT LABEL)", "`DEFAULT LABEL`"),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x) LABEL B PROPERTIES (x))",
         "more than one label"),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x * 2 AS y))", "expression properties"),
        (("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x)) EDGE TABLES "
         "(e KEY (k) SOURCE t DESTINATION t LABEL E NO PROPERTIES)"), "no KEY ... REFERENCES"),
    ],
)  # fmt: skip
def test_graph_forms_needing_a_schema_are_not_supported(ddl, message):
    with pytest.raises(GqlNotSupportedError) as err:
        gqlparser.parse_property_graph(ddl)
    assert message in err.value.message


@pytest.mark.parametrize(
    "ddl, message, position",
    [
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x),\n  t KEY (x) LABEL B PROPERTIES (x))",
         "two element tables are both named `t`", (1, 40)),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x), u KEY (x) LABEL A PROPERTIES (x))",
         "the label `A` is on more than one element table", (1, 74)),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x, x))",
         "declares the property `x` twice", (1, 40)),
        (("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x)) EDGE TABLES "
         "(e KEY (k) SOURCE KEY (a) REFERENCES nope (x) DESTINATION KEY (b) REFERENCES t (x) LABEL E NO PROPERTIES)"),
         "SOURCE references `nope`", (1, 123)),
        (("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x)) EDGE TABLES "
         "(e KEY (k) SOURCE KEY (a, b) REFERENCES t (x) DESTINATION KEY (b) REFERENCES t (x) LABEL E NO PROPERTIES)"),
         "SOURCE KEY has 2 column(s) but REFERENCES has 1", (1, 126)),
    ],
)  # fmt: skip
def test_graph_definitions_that_contradict_themselves(ddl, message, position):
    with pytest.raises(GqlSemanticError) as err:
        gqlparser.parse_property_graph(ddl)
    assert message in err.value.message, err.value.message
    assert (err.value.line, err.value.column) == position


@pytest.mark.parametrize(
    "ddl, message",
    [
        ("CREATE GRAPH g", "expected `PROPERTY`"),
        ("CREATE PROPERTY GRAPH g EDGE TABLES ()", "expected `VERTEX`"),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY x LABEL A PROPERTIES (x))", "expected `(`"),
        (
            "CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x)) extra",
            "expected the end",
        ),
    ],
)
def test_graph_syntax_errors(ddl, message):
    with pytest.raises(GqlSyntaxError) as err:
        gqlparser.parse_property_graph(ddl)
    assert message in err.value.message


# --- INCLUDES ------------------------------------------------------------------------

PLATFORM = """CREATE PROPERTY GRAPH platform.sec.threats
  VERTEX TABLES (
    platform.sec.cves KEY (cve_id) LABEL Cve PROPERTIES (cve_id, epss),
    platform.sec.packages KEY (purl) LABEL Package PROPERTIES (purl)
  )
  EDGE TABLES (
    platform.sec.package_cves AS has_vuln KEY (purl, cve_id)
      SOURCE KEY (purl) REFERENCES packages (purl)
      DESTINATION KEY (cve_id) REFERENCES cves (cve_id)
      LABEL HAS_VULN NO PROPERTIES
  )"""

ESTATE = """CREATE PROPERTY GRAPH my.estate INCLUDES platform.sec.threats
  VERTEX TABLES (my.images KEY (id) LABEL Image PROPERTIES (id, name))
  EDGE TABLES (
    my.sbom AS contains KEY (image_id, purl)
      SOURCE KEY (image_id) REFERENCES images (id)
      DESTINATION KEY (purl) REFERENCES packages (purl)
      LABEL CONTAINS NO PROPERTIES
  )"""


def estate(ddl=ESTATE, *others):
    included = [gqlparser.parse_property_graph(o) for o in (others or (PLATFORM,))]
    return gqlparser.parse_property_graph(ddl, included=included)


def test_includes_are_listed_until_their_definitions_are_given():
    graph = gqlparser.parse_property_graph(ESTATE)
    assert [[p.value for p in name] for name in graph.includes] == [["platform", "sec", "threats"]]
    assert [v.name for v in graph.vertex_tables] == ["images"]
    with pytest.raises(GqlSemanticError) as err:
        gqlparser.lower(gqlparser.parse("USE estate MATCH (i:Image) RETURN i.name"), graph)
    assert "includes platform.sec.threats" in err.value.message
    assert (err.value.line, err.value.column) == (1, 5)


def test_included_graph_names_match_as_sql_names_do():
    assert estate(ESTATE.replace("platform.sec.threats", "Platform.SEC.Threats")).includes == ()
    with pytest.raises(GqlSemanticError, match="was not supplied"):
        estate(ESTATE.replace("platform.sec.threats", 'platform.sec."Threats"'))
    with pytest.raises(GqlSemanticError, match="included twice"):
        gqlparser.parse_property_graph("CREATE PROPERTY GRAPH g INCLUDES a.b, A.B")


def test_included_elements_come_first_and_a_match_crosses_the_boundary():
    graph = estate()
    assert graph.includes == ()
    assert [v.name for v in graph.vertex_tables] == ["cves", "packages", "images"]
    assert [e.name for e in graph.edge_tables] == ["has_vuln", "contains"]
    lowered = gqlparser.lower(
        gqlparser.parse(
            "USE my.estate MATCH (i:Image)-[:CONTAINS]->(:Package)-[:HAS_VULN]->(c:Cve) "
            "RETURN i.name, c.cve_id"
        ),
        graph,
    )
    text = json.dumps(lowered)
    for table in ("images", "sbom", "packages", "package_cves", "cves"):
        assert f'"value": "{table}"' in text


def test_a_graph_may_include_several_graphs_and_add_nothing():
    other = PLATFORM.replace("threats", "more").replace("Cve", "X").replace("Package", "Y")
    other = other.replace("cves KEY", "cves AS x KEY").replace("packages KEY", "packages AS y KEY")
    other = other.replace("has_vuln", "z").replace("HAS_VULN", "Z")
    other = other.replace("REFERENCES packages", "REFERENCES y").replace(
        "REFERENCES cves", "REFERENCES x"
    )
    graph = estate(
        "CREATE PROPERTY GRAPH g INCLUDES platform.sec.threats, platform.sec.more", PLATFORM, other
    )
    assert [v.label for v in graph.vertex_tables] == ["Cve", "Package", "X", "Y"]


@pytest.mark.parametrize(
    "ddl, message, position",
    [
        (ESTATE.replace("LABEL Image", "LABEL Cve"),
         "the label `Cve` is in both `platform.sec.threats` and `my.estate`", (2, 18)),
        (ESTATE.replace("my.images KEY", "my.images AS cves KEY"),
         "the element table `cves` is in both `platform.sec.threats` and `my.estate`", (2, 18)),
        (ESTATE.replace("REFERENCES packages", "REFERENCES nope"),
         "DESTINATION references `nope`", (6, 41)),
        (ESTATE.replace("threats", "other"),
         "the included graph `platform.sec.other` was not supplied", (1, 42)),
        ("CREATE PROPERTY GRAPH g INCLUDES a.b, a.b", "`a.b` is included twice", (1, 39)),
    ],
)  # fmt: skip
def test_includes_that_cannot_be_merged(ddl, message, position):
    with pytest.raises(GqlSemanticError) as err:
        estate(ddl)
    assert message in err.value.message, err.value.message
    assert (err.value.line, err.value.column) == position


def test_two_included_graphs_cannot_share_a_label():
    twin = PLATFORM.replace("threats", "twin")
    with pytest.raises(GqlSemanticError) as err:
        estate(
            "CREATE PROPERTY GRAPH g INCLUDES platform.sec.threats, platform.sec.twin",
            PLATFORM,
            twin,
        )
    assert "is in both `platform.sec.threats` and `platform.sec.twin`" in err.value.message
    assert (err.value.line, err.value.column) == (1, 56)


def test_an_included_graph_cannot_itself_include():
    with pytest.raises(GqlNotSupportedError, match="nested INCLUDES"):
        estate("CREATE PROPERTY GRAPH g INCLUDES my.estate", ESTATE)


def test_a_graph_given_but_not_included_is_refused():
    with pytest.raises(ValueError, match=r"`g` does not include `platform\.sec\.threats`"):
        estate("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x))")


# --- case --------------------------------------------------------------------------------


def test_labels_and_element_names_match_whatever_their_case():
    ddl = PEOPLE.replace("REFERENCES companies", "REFERENCES COMPANIES")
    graph = gqlparser.parse_property_graph(ddl)
    assert graph.edge_tables[0].destination.vertex == "companies"
    assert normalise(
        lower("USE g MATCH (p:person)-[:works_at]->(c:COMPANY) RETURN p.name", ddl)
    ) == normalise(lower("USE g MATCH (p:Person)-[:WORKS_AT]->(c:Company) RETURN p.name"))


@pytest.mark.parametrize(
    "ddl, message, position",
    [
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL A PROPERTIES (x), T KEY (x) LABEL B PROPERTIES (x))",
         "two element tables are both named `T`", (1, 40)),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t KEY (x) LABEL Aa PROPERTIES (x), u KEY (x) LABEL aA PROPERTIES (x))",
         "the label `aA` is on more than one element table", (1, 75)),
        (ESTATE.replace("LABEL Image", "LABEL CVE"),
         "the label `CVE` is in both `platform.sec.threats` and `my.estate`", (2, 18)),
    ],
)  # fmt: skip
def test_names_that_differ_only_by_case_collide(ddl, message, position):
    with pytest.raises(GqlSemanticError) as err:
        estate(ddl) if "INCLUDES" in ddl else gqlparser.parse_property_graph(ddl)
    assert message in err.value.message, err.value.message
    assert (err.value.line, err.value.column) == position
