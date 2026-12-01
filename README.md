# vaultgraph

Point it at a Markdown vault or an RDF file and explore the result as a 3D
knowledge graph in the browser. Built for [Vault-LD](https://vault-ld.org)
vaults, but it degrades cleanly to a plain folder of notes with wiki links.

```
adapters ──▶ RDF quad store ──▶ SPARQL projection ──▶ baked layout ──▶ browser
 vault-ld     (pyoxigraph,        (two queries,         (3D and 2D)     (Jinja +
 wikilink      one named graph     from config)                          force-graph)
 rdf           per source file)
```

RDF is the internal model and Markdown is the authoring surface. Nothing has to
be canonical: Vault-LD guarantees the roundtrip in both directions, so a `.ttl`
input and a vault input land in exactly the same store.

## Quickstart

```sh
uv venv && uv pip install -e .
uv run vaultgraph serve "fixtures/Vault-LD Example"
```

Open <http://127.0.0.1:8000>. Edit a note in the vault and the graph rebuilds in
place — the watcher re-ingests and pushes over SSE.

```sh
# any folder of Obsidian notes
uv run vaultgraph serve ~/Notes --kind wikilink

# a Turtle file, no Markdown involved
uv run vaultgraph serve ontology.ttl --kind rdf

# a config file instead of flags
uv run vaultgraph serve --config graphview.yaml
```

## Three tiers of input

The same pipeline handles all of these; only the richness of the edges changes.

| Tier | Input | Edges you get |
|------|-------|---------------|
| 0 | `.md` with `[[wikilinks]]` or `[text](./Target.md)` | one predicate, `vld:mentions` |
| 1 | + frontmatter keys, no context | keys coined into the vault namespace |
| 2 | full Vault-LD with `context.jsonld` | real IRIs, typed, SPARQL-able |

Tier 0 gives you an *AI Coding Dictionary*-shaped graph, where every edge means
the same thing. Tier 2 gives you typed edges you can colour, filter, and query.

## The projection is the configuration

The graph is defined by two SPARQL queries in `graphview.yaml`. Point the server
at a vault with a different ontology and you edit queries, not code:

```yaml
projection:
  nodes: |
    SELECT ?id ?label ?group ?description WHERE {
      ?id a ?group .
      OPTIONAL { ?id rdfs:label ?label }
      OPTIONAL { ?id rdfs:comment ?description }
    }
  edges: |
    SELECT ?source ?predicate ?target WHERE {
      ?source ?predicate ?target .
      FILTER(isIRI(?target))
      FILTER(?predicate != rdf:type)
    }
```

`graphview.yaml` ships with worked alternatives: schema-layer-only, instances
grouped by class, and an n-hop neighbourhood for vaults too big to draw whole.

## What the colours mean

Colour encodes the model rather than decorating it.

- **amber** — schema layer, the T-Box: classes, properties, concepts
- **cyan** — instance layer, the A-Box: typed notes
- **slate** — external vocabulary reference, e.g. `sdo:Recipe`. Correct, not broken
- **rose** — dangling: a wiki link naming no participating note. A defect

That last distinction matters and most graph views miss it. Vault-LD requires a
tool to flag unresolved links rather than drop them (SPEC §5.6), so they are
drawn, not hidden.

Attachment embeds are not defects either: `![[diagram.png]]` resolves against
every file in the vault, the way Obsidian resolves it. An embed whose file
exists produces no node, no edge and no warning — only an embed naming a file
the vault does not hold is flagged as dangling.

## Selecting a node

Click a node, a search result, or a link in the detail panel to select it.

- **Lineage stays lit, the rest dims.** Everything the node reaches by following
  edges forward, everything that reaches it, and the edges on those paths keep
  their colour. The rest of the graph fades but stays visible.
- **A ring marks the selection** in both 3D and 2D.
- **The camera swings round to the node.** It orbits to the clearest view of
  the node, preferring one from outside the graph with its neighbours behind
  it, even if it was on the far side. The selected node and its ring are always
  drawn on top, so a neighbour in a dense cluster cannot hide it. It frames everything up to two edges away, centred in the area the
  detail panel leaves uncovered. Touching the mouse or wheel stops it.
- **The detail panel resizes.** Drag its left edge, or focus the edge and use
  the arrow keys (Shift for bigger steps). It cannot go narrower than its
  default width.
- **The search box empties** when you select a node any other way. Picking a
  search result keeps the query.
- Close the panel (✕) or press **Esc** to clear the selection.
- **Depth fades from the point you are looking at.** Nodes in front of it
  keep full colour; nodes behind it fade out with distance.

Hovering waits about a third of a second before the tooltip and the readout
react, so sweeping across the graph does not flicker. A click still registers
if the pointer moves a few pixels during the press.

## Commands

```sh
vaultgraph serve  [VAULT] [--kind ...] [--config ...] [--port 8000] [--no-watch]
vaultgraph export [VAULT] --format turtle|nquads|json --out build/
vaultgraph check  [VAULT]     # dangling links, unmapped terms, collisions
```

`check` exits non-zero when anything is flagged, so it works as a CI gate on the
vault itself.

## API

| Endpoint | Purpose |
|----------|---------|
| `GET /api/graph` | nodes and links with baked 3D + 2D positions |
| `GET /api/node?iri=` | frontmatter triples, rendered body, backlinks, provenance |
| `GET /api/search?q=` | label, CURIE, and description search |
| `POST /api/sparql` | raw SPARQL 1.1 against the store |
| `GET /api/events` | SSE reload stream |

Every triple carries the file that asserted it, because each source file loads
into its own named graph. The detail panel shows that provenance.

## Conformance

The Vault-LD adapter implements identity minting from the file name against the
governing scoped `@base` (§4.5), composed contexts with string references
(§4.2), keyword aliases and host-tool keys (§4.3), wiki-link resolution
including alias, path and fragment handling (§4.4.1), and `vld:path` for
location (§5.4).

Its output is triple-for-triple identical to the reference exporter
(`scripts/vault_to_rdf.py`) on the example vault, modulo `vld:path`, which this
tool emits for every note so the view can link a node back to its file.

## Tests

```sh
uv run pytest -q                                   # 25 tests
VAULT_LD_REPO=../vault-ld uv run pytest -q         # + parity vs the reference exporter
```

The parity test shells out to `scripts/vault_to_rdf.py` and diffs its triples
against this adapter's. It skips unless `VAULT_LD_REPO` is set, so the suite
still runs without a checkout — but wire it into CI if you can, because it is
what tells you when the spec moves.

## Notes on scale

Edges have the same length at any vault size (`layout.link_length`, default
28). Each connected group of notes is laid out on its own and packed around the
largest, with unlinked notes filling in around them. The graph grows with the
vault rather than being squeezed into a fixed box.

Layout runs server-side and is cached against a hash of the graph structure and
the layout settings, so it happens once per structural or settings change rather
than once per page load. The client
pins every node to its baked coordinates and never simulates.

Measured on a synthetic 2,000-note vault (7,936 edges, 15,936 triples):

| Stage | Time |
|-------|------|
| parse + ingest | 0.66s |
| projection + layout, cold | 2.13s |
| projection + layout, cached | 0.10s |
| `/api/graph` payload | 1.8 MB |

Layout uses igraph's Fruchterman-Reingold, a C implementation. The pure-Python
`networkx.spring_layout` fallback takes **40s** on the same graph, so keep
igraph installed unless you have a reason not to.

Past roughly 5,000 nodes, switch to 2D — Canvas is far cheaper than WebGL — or
narrow the edge query. Past roughly 20,000, paginate the projection and stream
an n-hop neighbourhood rather than the whole graph.
