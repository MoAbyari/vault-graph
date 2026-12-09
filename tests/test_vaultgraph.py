"""Tests.

The important one is `test_matches_reference_exporter`: it diffs this adapter's
output against Vault-LD's own `scripts/vault_to_rdf.py`. If the spec moves, that
test tells you before your users do. Set VAULT_LD_REPO to a checkout to enable
it; it skips otherwise.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from vaultgraph import adapters
from vaultgraph.config import Config
from vaultgraph.graph import GraphService
from vaultgraph.mdutil import as_wikilink, parse_wikilink

FIXTURE = Path(__file__).parent.parent / "fixtures" / "Vault-LD Example"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"


def vault_config(**overrides) -> Config:
    config = Config()
    config.source.path = FIXTURE
    config.layout.cache = None
    for key, value in overrides.items():
        setattr(config.source, key, value)
    return config


@pytest.fixture(scope="module")
def ingested():
    return adapters.build(vault_config().source).load()


@pytest.fixture(scope="module")
def service(ingested):
    graph = GraphService(vault_config())
    graph.reload(ingested)
    return graph


# ── SPEC 4.4.1: link grammar ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,name,alias,fragment",
    [
        ("Recipe", "Recipe", None, None),
        ("Recipe|the recipe class", "Recipe", "the recipe class", None),
        ("Classes/Recipe", "Recipe", None, None),
        ("Recipe#Usage", "Recipe", None, "Usage"),
        ("Ontologies/Culinary/Classes/Recipe#Usage|a recipe", "Recipe", "a recipe", "Usage"),
    ],
)
def test_link_grammar(raw, name, alias, fragment):
    """The alias is display-only, a path disambiguates but resolution uses the
    final segment, and a fragment addresses a location, not a resource."""
    link = parse_wikilink(raw)
    assert (link.name, link.alias, link.fragment) == (name, alias, fragment)


def test_only_a_bare_link_is_an_edge():
    assert as_wikilink('"[[Recipe]]"'.strip('"')) is not None
    assert as_wikilink("see [[Recipe]] for more") is None  # prose, not a value
    assert as_wikilink(25) is None


# ── SPEC 4.5: identity ───────────────────────────────────────────────────────


def test_schema_notes_mint_against_the_scoped_base(ingested):
    """Recipe.md lives in Classes/ but mints as cul:Recipe — the folder never
    enters the IRI."""
    assert "https://example.org/culinary#Recipe" in ingested.notes
    assert not any("Classes" in iri for iri in ingested.notes)


def test_instance_notes_mint_against_the_root_base(ingested):
    assert "https://example.org/hummus" in ingested.notes
    assert ingested.notes["https://example.org/hummus"].path == "Recipes/hummus.md"


def test_location_travels_as_vld_path(ingested):
    paths = {
        q.object.value for q in ingested.quads if q.predicate.value == "https://vault-ld.org/ns#path"
    }
    assert "Recipes/hummus.md" in paths


# ── SPEC 4.3: field-naming contract ──────────────────────────────────────────


def test_host_tool_keys_are_not_triples(ingested):
    """`tags` is an affordance of the editing surface, not a predicate — and it
    must not be warned about either."""
    assert not any("tags" in q.predicate.value for q in ingested.quads)
    assert not any("tags" in w.detail for w in ingested.warnings)


def test_datatype_coercion_from_context(ingested):
    prep = [
        q for q in ingested.quads
        if q.predicate.value == "https://example.org/culinary#prepTimeMinutes"
    ]
    assert prep and prep[0].object.datatype.value == "http://www.w3.org/2001/XMLSchema#integer"


def test_curie_values_expand_through_the_context(ingested):
    """subClassOf: [ "[[CreativeWork]]", sdo:Recipe ] mixes a wiki link and a
    foreign CURIE in one list; both must resolve."""
    parents = {
        q.object.value for q in ingested.quads
        if q.subject.value == "https://example.org/culinary#Recipe"
        and q.predicate.value.endswith("subClassOf")
    }
    assert parents == {"https://example.org/culinary#CreativeWork", "https://schema.org/Recipe"}


# ── layers ───────────────────────────────────────────────────────────────────


def test_external_references_are_not_reported_as_dangling(service):
    """sdo:Recipe is a deliberate reference to a foreign vocabulary. Painting it
    as a broken link would train people to ignore the broken-link colour."""
    nodes = {node["curie"]: node for node in service.build()["nodes"]}
    assert nodes["sdo:Recipe"]["layer"] == "external"
    assert nodes["cul:Recipe"]["layer"] == "schema"
    assert nodes["data:hummus"]["layer"] == "instance"


def test_dangling_links_are_flagged_not_dropped(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "context.jsonld").write_text(
        '{"@context":{"@base":"https://x.org/","type":"@type","id":"@id",'
        '"rdfs":"http://www.w3.org/2000/01/rdf-schema#","label":"rdfs:label",'
        '"needs":{"@id":"https://x.org/needs","@type":"@id"}}}'
    )
    (vault / "a.md").write_text('---\ntype: "[[Thing]]"\nneeds: "[[Nowhere]]"\n---\n# A\n')

    config = Config()
    config.source.path = vault
    result = adapters.build(config.source).load()

    assert any(w.kind == "dangling-link" for w in result.warnings)
    # The edge survives — flagged, not silently discarded (SPEC 5.6).
    assert any(q.object.value.endswith("Nowhere") for q in result.quads)
    assert result.notes["https://x.org/Nowhere"].layer == "dangling"


# ── projection ───────────────────────────────────────────────────────────────


def test_projection_yields_typed_edges(service):
    graph = service.build()
    predicates = {link["predicateLabel"] for link in graph["links"]}
    assert {"cul:requiresIngredient", "rdfs:subClassOf", "skos:broader"} <= predicates


def test_every_node_has_baked_3d_and_2d_positions(service):
    for node in service.build()["nodes"]:
        assert {"x", "y", "z", "x2", "y2"} <= node.keys()


def test_layout_holds_edge_length_and_keeps_pieces_apart():
    """Edge length is the invariant, not extent: a tiny vault must not stretch its
    edges to fill a fixed box, and unlinked notes must not collapse onto a cluster."""
    import math

    import networkx as nx

    from vaultgraph.graph import _packed_layout

    graph = nx.Graph()
    graph.add_edges_from([("hub", f"leaf{i}") for i in range(6)])  # a star
    graph.add_edge("a", "b")  # a pair
    graph.add_nodes_from(f"lone{i}" for i in range(40))  # unlinked notes
    config = Config().layout
    for dim in (2, 3):
        positions = _packed_layout(graph, config, dim)
        lengths = sorted(math.dist(positions[u], positions[v]) for u, v in graph.edges())
        assert lengths[len(lengths) // 2] == pytest.approx(config.link_length, rel=0.15)
        names = list(positions)
        closest = min(
            math.dist(positions[p], positions[q])
            for i, p in enumerate(names)
            for q in names[i + 1 :]
            if not graph.has_edge(p, q) and {p, q} & {f"lone{i}" for i in range(40)}
        )
        assert closest >= 0.6 * config.link_length


def test_provenance_survives_to_the_detail_panel(service):
    detail = service.node_detail("https://example.org/hummus")
    assert all(row["graph"] == "Recipes/hummus.md" for row in detail["outgoing"])


def test_edge_query_is_configurable(ingested):
    """The seam that makes this work against any ontology: narrow the edge query
    and the graph narrows with it, no code change."""
    config = vault_config()
    config.projection.edges = """
        SELECT ?source ?predicate ?target WHERE {
          VALUES ?predicate { rdfs:subClassOf }
          ?source ?predicate ?target .
        }
    """
    graph = GraphService(config)
    graph.reload(ingested)
    assert {link["predicateLabel"] for link in graph.build()["links"]} == {"rdfs:subClassOf"}


# ── other adapters ───────────────────────────────────────────────────────────


def test_exclude_matches_at_the_vault_root(tmp_path):
    """The default excludes must catch a top-level Templates/ — PurePath.match
    treats '**' as '*' before 3.13, which made root-level exclusion silently
    fail while nested exclusion worked."""
    (tmp_path / "Templates").mkdir()
    (tmp_path / "Notes").mkdir()
    (tmp_path / "Notes" / "real.md").write_text("# Real\n")
    (tmp_path / "Templates" / "Daily.md").write_text("# Daily\n")

    config = Config()
    config.source.kind = "wikilink"
    config.source.path = tmp_path
    result = adapters.build(config.source).load()

    assert sorted(n.path for n in result.notes.values() if n.path) == ["Notes/real.md"]


def test_wikilink_adapter_handles_relative_markdown_links(tmp_path):
    (tmp_path / "Harness.md").write_text("---\ndescription: The wrapper.\n---\n# Harness\n")
    (tmp_path / "Agent.md").write_text("# Agent\nA [harness](./Harness.md) plus a model.\n")

    config = Config()
    config.source.kind = "wikilink"
    config.source.path = tmp_path
    result = adapters.build(config.source).load()

    mentions = [q for q in result.quads if q.predicate.value.endswith("mentions")]
    assert len(mentions) == 1
    assert mentions[0].object.value.endswith("Harness")


def test_wikilink_asset_embeds_are_not_dangling(tmp_path):
    """[[image.jpg]] pointing at a file the vault holds is a correct Obsidian
    embed. It must produce no edge, no ghost node and no warning — flagging it
    buries the real broken links (invariant 7's lesson applied to attachments)."""
    (tmp_path / "Assets").mkdir()
    (tmp_path / "Assets" / "diagram.png").write_bytes(b"\x89PNG")
    (tmp_path / "Note.md").write_text("# Note\n![[diagram.png]] and ![[gone.png]]\n")

    config = Config()
    config.source.kind = "wikilink"
    config.source.path = tmp_path
    result = adapters.build(config.source).load()

    assert not any(o.value.endswith("diagram.png") for o in (q.object for q in result.quads))
    dangling = [w for w in result.warnings if w.kind == "dangling-link"]
    assert len(dangling) == 1 and "gone.png" in dangling[0].detail
    assert any(iri.endswith("gone.png") for iri in result.dangling)


def test_render_distinguishes_assets_from_dangling(tmp_path):
    from vaultgraph.render import render_markdown

    (tmp_path / "pic.png").write_bytes(b"\x89PNG")
    (tmp_path / "Note.md").write_text("# Note\n![[pic.png]] ![[gone.png]]\n")

    config = Config()
    config.source.kind = "wikilink"
    config.source.path = tmp_path
    result = adapters.build(config.source).load()

    html = render_markdown("![[pic.png]] ![[gone.png]]", result.notes, result.assets)
    assert '<span class="wl wl--asset">pic.png</span>' in html
    # The broken embed minted a dangling node, so it stays navigable — the
    # link flies to the red node rather than pretending nothing is there.
    assert 'data-iri="urn:vault:gone.png"' in html
    assert "!" not in html.replace("<!", "")  # embed marker never leaks into prose


def test_rdf_roundtrip_is_lossless(ingested, tmp_path):
    """vault -> Turtle -> store must be the same graph, which is what lets the
    server treat Markdown and RDF as two faces of one thing."""
    from pyoxigraph import DefaultGraph, Quad, RdfFormat, Store

    flat = Store()
    flat.extend(Quad(q.subject, q.predicate, q.object, DefaultGraph()) for q in ingested.quads)
    turtle = tmp_path / "graph.ttl"
    with turtle.open("wb") as handle:
        flat.dump(handle, RdfFormat.TURTLE, from_graph=DefaultGraph())

    config = Config()
    config.source.kind = "rdf"
    config.source.path = turtle
    reloaded = adapters.build(config.source).load()

    assert _triples(ingested.quads) == _triples(reloaded.quads)


# ── conformance against the reference implementation ─────────────────────────


@pytest.mark.skipif(
    not os.environ.get("VAULT_LD_REPO"),
    reason="set VAULT_LD_REPO to a vault-ld checkout to run the parity check",
)
def test_matches_reference_exporter(ingested, tmp_path):
    repo = Path(os.environ["VAULT_LD_REPO"])
    subprocess.run(
        [sys.executable, str(repo / "scripts" / "vault_to_rdf.py"),
         str(FIXTURE), "--out-dir", str(tmp_path)],
        check=True, capture_output=True,
    )
    rdflib = pytest.importorskip("rdflib")
    reference = rdflib.Graph()
    for name in ("schema.ttl", "data.ttl"):
        if (tmp_path / name).exists():
            reference.parse(tmp_path / name)

    expected = {
        (str(s), str(p), str(o), _datatype(getattr(o, "datatype", None)))
        for s, p, o in reference
    }
    # vld:path is this tool's addition, so the view can link a node to its file.
    actual = {
        (q.subject.value, q.predicate.value, q.object.value,
         _datatype(getattr(getattr(q.object, "datatype", None), "value", None)))
        for q in ingested.quads
        if q.predicate.value != "https://vault-ld.org/ns#path"
    }
    assert actual == expected


def _datatype(value):
    value = str(value) if value is not None else None
    return None if value in (None, XSD_STRING) else value


def _triples(quads):
    return {
        (q.subject.value, q.predicate.value, q.object.value,
         _datatype(getattr(getattr(q.object, "datatype", None), "value", None)))
        for q in quads
    }
