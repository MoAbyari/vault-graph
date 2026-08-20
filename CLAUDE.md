# CLAUDE.md

Operating instructions for a coding agent working in this repository. Read
`CONTEXT.md` first if you need to know *why* things are the way they are; this
file is about *how to work here without breaking it*.

---

## What this is

A Python server that reads a Markdown vault (Vault-LD or plain Obsidian) or an
RDF file, normalises it to RDF, and serves it as an explorable 3D/2D knowledge
graph in the browser. Jinja renders the shell; the graph is JSON over HTTP.

```
adapters ──▶ RDF quad store ──▶ SPARQL projection ──▶ baked layout ──▶ browser
 vault-ld     (pyoxigraph,        (two queries,         (igraph FR,     (Jinja +
 wikilink      one named graph     from config)          3D and 2D)     force-graph
 rdf           per source file)                                          UMD, no build)
```

---

## Commands

```sh
uv venv && uv pip install -e .        # setup (uv, not pip — see Gotchas)
uv run vaultgraph serve "fixtures/Vault-LD Example"
uv run vaultgraph serve ~/Notes --kind wikilink
uv run vaultgraph serve ontology.ttl --kind rdf
uv run vaultgraph serve --config graphview.yaml --port 8000 --no-watch

uv run vaultgraph check  "fixtures/Vault-LD Example"    # CI gate; exit 1 if flagged
uv run vaultgraph export "fixtures/Vault-LD Example" --format turtle|nquads|json

uv run pytest -q                                   # 24 tests
VAULT_LD_REPO=../vault-ld uv run pytest -q         # + reference-parity check
uv run ruff check src tests --select F,E9          # keep clean
```

---

## Where things live

| Path | Responsibility |
|------|----------------|
| `src/vaultgraph/config.py` | Pydantic config + the two default SPARQL queries |
| `src/vaultgraph/mdutil.py` | Frontmatter splitting, wiki-link and `[x](./y.md)` grammar |
| `src/vaultgraph/adapters/base.py` | `IngestResult`, `NoteRecord`, `Warning`, file walking, graph naming |
| `src/vaultgraph/adapters/vault_ld.py` | Vault-LD spec implementation — the delicate one |
| `src/vaultgraph/adapters/plain.py` | `WikilinkAdapter` (tiers 0/1) + `RdfFileAdapter` |
| `src/vaultgraph/graph.py` | Store, SPARQL projection, layout baking, CURIE shortening, node detail |
| `src/vaultgraph/render.py` | Markdown body → HTML with in-app wiki links |
| `src/vaultgraph/server.py` | FastAPI routes, SSE hub, file watcher |
| `src/vaultgraph/__main__.py` | Typer CLI: `serve`, `export`, `check` |
| `src/vaultgraph/templates/index.html` | Jinja shell; CDN script tags live here |
| `src/vaultgraph/static/app.js` | All client logic |
| `src/vaultgraph/static/style.css` | Design tokens; colour encodes the model |
| `tests/test_vaultgraph.py` | Spec conformance, projection, roundtrip, parity |
| `fixtures/Vault-LD Example/` | Copy of the spec's own example vault |

---

## Invariants — do not break these

These are load-bearing. Changing one means changing a test and updating
`CONTEXT.md` with the reasoning.

1. **RDF is the only internal model.** Adapters are the only code that knows
   about Markdown. Nothing downstream of `IngestResult` may special-case a
   source format. Adding an input format = adding one class, nothing else.

2. **The projection is config, not code.** The set of nodes and edges is
   defined by the two SPARQL queries in `graphview.yaml`. Never hardcode a
   predicate or class into `graph.py` to make a particular vault look right.

3. **One named graph per source file.** `graph_name_for()` produces
   `urn:vaultgraph:file:<rel-path>`. Provenance depends on it, and it is the
   precondition for real incremental reload. Because of this, every SPARQL
   query must run with `use_default_graph_as_union=True` — `GraphService.query`
   already does this; use it rather than `store.query` directly.

4. **Bodies are not triples.** Vault-LD SPEC §5.3 is explicit. Note bodies live
   in `IngestResult.notes[iri].body`, never in the store.

5. **Identity mints from file name alone** (SPEC §4.5). The folder path must
   never enter an IRI. Location travels as `vld:path`.

6. **Dangling links are flagged, never dropped** (SPEC §5.6). An unresolved
   wiki link still produces an edge to a minted IRI, plus a `Warning`.

7. **`external` ≠ `dangling`.** `sdo:Recipe` is a correct reference to a
   foreign vocabulary. Only a wiki link that names no participating note is a
   defect. Collapsing these teaches users to ignore the error colour.

8. **Layout is baked server-side; the client never simulates.** Nodes are
   pinned via `fx/fy/fz` and `cooldownTicks(0)`. If you find yourself enabling
   the client force simulation, you have misunderstood the design.

9. **No build step for the frontend.** Jinja + UMD scripts from a CDN. Do not
   introduce npm, bundlers, or JSX.

10. **No browser storage in the client.** State lives in the `state` object and
    on the server.

---

## Code conventions

- **Comments explain *why*, never *what*.** Every non-obvious block in this
  codebase has a comment naming the constraint or spec clause that forced it.
  Match that register. Delete any comment that merely restates the code.
- Cite the spec clause when implementing one: `# SPEC 4.4.1`.
- Type hints on public functions; `from __future__ import annotations` at top.
- Prefer a dataclass over a dict for anything crossing a module boundary.
- Warnings are data (`Warning(kind, path, detail)`), never `print`. `kind` is
  one of `dangling-link | unmapped-term | collision | parse-error`.
- User-facing copy (CLI output, UI labels): plain verbs, sentence case, say
  what happened and what to do. No apologising, no vagueness.

---

## How to verify a change

Run the ladder in order. Do not skip to the top.

1. **`ruff check src tests --select F,E9`** — clean.
2. **`uv run pytest -q`** — all 24 pass.
3. **Reference parity** — `VAULT_LD_REPO=<checkout> uv run pytest -q`. This
   diffs the adapter's triples against Vault-LD's own `scripts/vault_to_rdf.py`
   on the example vault. If you touched `adapters/vault_ld.py` and this does
   not run, you have not verified your change.
   - Normalise `xsd:string` to plain when comparing — RDF 1.1 treats them as
     identical; pyoxigraph makes the datatype explicit, rdflib does not.
   - Exclude `vld:path` — this tool emits it for every note, the reference
     exporter only where needed.
4. **Both fixtures ingest clean:**
   ```sh
   uv run vaultgraph check "fixtures/Vault-LD Example"     # 11 notes, 53 triples, 0 flagged
   uv run vaultgraph check <ai-coding-dictionary>/dictionary --kind wikilink
   ```
5. **End-to-end HTTP.** Start the server and hit every endpoint. **The server
   does not survive between tool calls** — start it, test it, and kill it
   inside a single shell invocation.
   ```sh
   (vaultgraph serve --config graphview.yaml --port 8899 --no-watch &) ; sleep 6
   curl -s localhost:8899/api/graph | head -c 300
   curl -s "localhost:8899/api/node?iri=https%3A%2F%2Fexample.org%2Fhummus"
   curl -s -X POST localhost:8899/api/sparql -H 'content-type: application/json' \
        -d '{"query":"SELECT ?r ?i WHERE { ?r a cul:Recipe ; cul:requiresIngredient ?i }"}'
   pkill -f "vaultgraph serve"
   ```
6. **Browser.** Open it. See `CONTEXT.md § Unverified surface` for the list of
   things that have never rendered.

---

## Gotchas

- **`uv`, not `pip`.** There is no `.venv/bin/pip`. Use `uv pip install`.
- **pyoxigraph is 0.5.x.** `RdfFormat.TURTLE`, `store.load(path=…, to_graph=…)`,
  `store.query(…, prefixes=…, use_default_graph_as_union=True)`. Do not trust
  0.4 examples.
- **Turtle cannot hold graph names.** To dump, rebuild quads into
  `DefaultGraph()` first — `store.extend` rejects bare `Triple` objects. Use
  `nquads` when provenance matters.
- **The sandbox cannot reach unpkg.** CDN scripts will not load in a headless
  environment, so the 3D view cannot be verified there. The client is defensive
  (`window.THREE` and `SpriteText` are guarded), but only a real browser proves
  it works.
- **`three` dropped its UMD build after r160.** `index.html` pins
  `three@0.148.0/build/three.min.js` deliberately. Verify before bumping.
- **Background processes die between shell invocations.** Chain start, test,
  and kill in one command.
- **Deleting large trees on the mounted output directory is very slow.** Never
  copy `.venv` there.
- **Brace expansion (`{a,b}`) is not available** — the shell is `sh`, not bash.

---

## Planning

Work is structured milestone → phase → task as defined in `DEVELOPMENT.md`
(four required sections on every item, UAT at phase level only, gaps with the
ref-update rule). The active milestone lives under `docs/dev/`. Read
`DEVELOPMENT.md` before planning or closing any work, and record lessons
learned there.

## Definition of done

A change is finished when: ruff is clean, all tests pass, the reference-parity
test passes (if the Vault-LD adapter was touched), both fixtures still ingest
with zero flags, any new invariant or trade-off is written into `CONTEXT.md`,
and any behaviour a user would notice is reflected in `README.md`.
