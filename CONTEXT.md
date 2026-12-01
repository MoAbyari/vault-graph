# CONTEXT.md

Background, decisions, evidence, and remaining work. Written so someone — human
or agent — can pick this up cold, verify what is claimed, and finish it.

---

## 1. Where this came from

The project started as a question about **https://www.aicodingdictionary.com**
(Matt Pocock's *AI Coding Dictionary*): the site is a polished 3D knowledge
graph, but its GitHub repo is nothing but Markdown files. How?

Investigation of `mattpocock/dictionary-of-ai-coding` found:

- `package.json` contains **no web framework** — only `tsx`, `prettier`,
  `husky`, `lint-staged`, `typescript`, and a `generate` script that rebuilds
  the README from the entries.
- The live site's HTML carries `next-size-adjust`, a Next-generated
  `opengraph-image.jpg`, and Vercel's `dpl_…` deployment fingerprint.
- The repo's CI includes a **"Notify webhook on push"** workflow.

So: two codebases. A public content repo, and a separate (private) Next.js app
on Vercel. Content lands in git → webhook → rebuild. Git-as-CMS.

The graph itself is **derived, not authored**. Each `.md` file is a node, the
YAML frontmatter `description` is the hover blurb, and every relative link
(`[harness](./Harness.md)`) is an edge. Writers write prose; the graph falls
out of it.

The user then asked for something more general: **a server you can point at a
vault and get a comparable rendering** — specifically an Obsidian-like vault
following [Vault-LD](https://github.com/The-Knowledge-Graph-Guys/vault-ld), but
configurable enough to also handle a plain folder of Markdown with wikilinks.
They were open to Markdown or Turtle as the source of truth and asked for a
recommendation.

---

## 2. Requirements

**Explicit, from the user:**

- Point a server at a directory; get a 3D knowledge-graph rendering.
- Primary target: a Vault-LD structured vault.
- Must be **configurable** — also work against an arbitrary directory of
  Markdown with wikilinks.
- Recommend between Markdown and TTL if one is more solid.
- Implementation in **Python**, using **uv**, a **venv**, and **Jinja**.
- **3D is the point of the project.** A 2D toggle is a nice-to-have for
  resource management.
- "If TypeScript wins over Python, we can chat further."

**Derived during design:**

- Vault-LD gives **typed** nodes and edges, which the AI Coding Dictionary does
  not. Every edge there means "mentions"; here `requiresIngredient` is a
  predicate. The renderer should exploit that — colour and filter by predicate,
  separate the schema layer from the instance layer.
- Live reload while editing in Obsidian.
- A vault-health story: unresolved links should be visible, not silent.

---

## 3. Key decisions and why

### RDF is the internal model; Markdown is the authoring surface

Rather than choosing between `.md` and `.ttl`, every input is normalised to RDF
and the store is the single downstream truth. Vault-LD guarantees the roundtrip
in both directions (`vault → RDF → vault` is a no-op; `RDF → vault → RDF` is
graph-isomorphic), so nothing has to be canonical. A `.ttl` input just skips the
adapter.

*Verified:* `vault → Turtle → re-ingest as RDF` produces an identical triple
set (53 triples in, 53 out, zero difference).

### Python won over TypeScript

The decisive factor was **parity testing**. Vault-LD's reference tooling is
Python + rdflib, so `scripts/vault_to_rdf.py` can be run as a subprocess and
diffed against this adapter's output on every change. That is worth more than
sharing a language with the frontend — especially since Jinja plus vanilla
`3d-force-graph` needs no build step at all.

### pyoxigraph, one named graph per file

Oxigraph is Rust-backed, embeddable, and speaks SPARQL 1.1. Loading each source
file into `urn:vaultgraph:file:<rel-path>` makes provenance queryable (the
detail panel shows which file asserted each triple) and makes true incremental
reload a single `DROP GRAPH` away.

*Consequence:* every query needs `use_default_graph_as_union=True`, or plain
BGPs match nothing.

### The projection is two SPARQL queries in config

This is the seam that makes "configurable" real. Pointing at a vault with a
different ontology means editing queries, not code. `graphview.yaml` ships
worked alternatives: schema-layer-only, instances-grouped-by-class, and an
n-hop neighbourhood.

### Layout baked server-side, igraph over networkx

The client pins every node (`fx/fy/fz`) and runs `cooldownTicks(0)`, so the
graph is settled on first paint instead of writhing for two seconds. Both 3D
and 2D coordinates are computed and cached against a hash of the graph
structure.

`networkx.spring_layout` was the first implementation and was **unusable**: 40.4
seconds on a 2,000-node synthetic vault. igraph's C Fruchterman-Reingold does
the same work in 2.13s — a 19× improvement. networkx remains as a fallback so
igraph is optional, not required.

**Edge length is fixed; extent is not** (changed 2026-12-01). The first version
stretched every layout to a fixed 320-unit extent. That failed both ways: the
14-node fixture got 126-unit edges (~30 node radii), while AI-PKG (1,317 of
1,448 notes unlinked) spent the extent on loose notes and crushed its clusters
to 2-unit edges in 2D. Now each connected component is laid out alone, scaled so
its median edge is `layout.link_length` (28), and the pieces are packed largest
first along an outward spiral. The client frames, fogs and labels against the
resulting extent instead of assuming one. The cache key includes the layout
parameters and a `LAYOUT_VERSION`, so changing either rebakes. The 3D spiral's
height and angle must come from independent sequences (R2 constants). Taking
both from the golden ratio correlated them and laid every unlinked note on one
curved sheet (fixed in `LAYOUT_VERSION` 3). Side effect: a
faster bake on AI-PKG (1.27s cold, against 2.13s), because FR runs on small
components instead of the whole graph.

### `external` is not `dangling`

The first pass painted `sdo:Recipe`, `sdo:CreativeWork`, and `xsd:integer` as
dangling. They are not — they are deliberate references to foreign
vocabularies, which is Vault-LD working as designed. Only a wiki link naming no
participating note is a defect. These are now separate layers with separate
colours, and `vaultgraph check` exits non-zero only on real problems.

### Attachments are not dangling either

The same lesson repeated on the first real Obsidian vault (AI-PKG, 1,709
notes): 133 of its 188 "dangling" targets were `![[image.jpg]]` embeds whose
files sit in `Assets/`. Obsidian resolves those against every file in the
vault, so the `wikilink` adapter now does too — `IngestResult.assets` carries
the names of all non-markdown files, a link that matches one produces **no
edge, no ghost node and no warning** (the graph is a graph of notes; an
attachment has nothing to say in it), and the detail panel renders it as a
muted `wl--asset` span rather than a rose error. An embed whose file is
genuinely absent still mints a dangling IRI and warns, per SPEC §5.6. The `!`
embed marker is swallowed by the wiki-link grammar because it changes display,
not reference.

### Three tiers of input

| Tier | Input | Edges |
|------|-------|-------|
| 0 | `.md` with `[[wikilinks]]` or `[text](./Target.md)` | one predicate, `vld:mentions` |
| 1 | + frontmatter keys, no context | keys coined into the vault namespace |
| 2 | full Vault-LD with `context.jsonld` | real IRIs, typed, SPARQL-able |

Tier 0 reproduces an AI-Coding-Dictionary-shaped graph. Markdown relative-link
support was added specifically so the original inspiration works as a fixture —
that repo does not use Obsidian syntax.

Vault-LD bodies are explicitly *not* triples (SPEC §5.3), so body links are
**off by default** for `kind: vault-ld`; turning them on drowns the typed edges.
They are **on by default** for `kind: wikilink`, where they are all you have.

### UI design language

The subject is RDF: IRIs, CURIEs, predicates, filenames. Every string in the
interface is an identifier, so **monospace is the default and prose is the
exception** (IBM Plex Mono throughout, Plex Sans only for note bodies).

**Colour encodes the model rather than decorating it** — it *is* the legend:

| Colour | Meaning |
|--------|---------|
| amber `#f0a828` | schema layer, the T-Box: classes, properties, concepts |
| cyan `#47c8dd` | instance layer, the A-Box: typed notes |
| slate `#5d6580` | external vocabulary reference — correct, not broken |
| rose `#e8577f` | dangling — a wiki link naming no participating note |

The signature element is the **triple readout** along the bottom: hovering an
edge prints the actual statement in Turtle syntax, tying what you are looking
at to what the store actually holds.

### Selection: lineage, not component; clicks owned by the app

Added 2026-12-01.

- **Highlight = directed lineage.** A selection keeps lit what the node reaches
  by following edges forward, plus what reaches it, and only the edges on those
  paths. The undirected connected component was rejected: in a real vault
  that component is usually the whole graph, so dimming would show nothing.
  Dimming is a colour accessor with alpha. 3D multiplies colour alpha into
  material opacity, so no node objects are rebuilt, and label sprites are
  dimmed in place.
- **Fly-to frames two hops, undirected**, into the band the detail panel leaves
  uncovered, and **views the node from outside the graph**: the camera sits on
  the line from the centre through the node, so a node on the far side comes
  to the front with its neighbours behind it. (Keeping the current direction
  was tried and rejected: it left far-side nodes buried.) The motion **orbits**:
  the view direction is slerped about the target, rather than using the
  library's straight-line position tween, which cut through the graph. The
  pattern is taken from aicodingdictionary.com, which does the same with
  `camera-controls`' `setLookAt`. Any pointer or wheel input cancels the flight.
- **Lights are app-set, in literal units.** 3d-force-graph passes pi-scaled
  light intensities and sets `useLegacyLights = false` to cancel the pi, but
  that switch only exists from three r150. On the pinned r148 the intensities
  apply literally, so its defaults (and a first fix in pi units) clipped amber
  to yellow. Measured, not guessed: ambient 0.7 + directional 0.3 renders the lit
  face at 0.97x the layer colour and the shadow side at 0.68x. Spheres use 32
  segments, because r148's Lambert shades per vertex and the default 8 showed
  facets.
- **Depth fade, not camera fog.** Linear fog re-anchored every frame to the
  camera's distance from its target: nearer than 0.85x of it is full colour,
  fading to nothing at 2.1x. Exponential fog from the camera dimmed the whole
  AI-PKG overview, front included, to ~85%. The reference site fades relative
  to a focal depth the same way.
- **Occlusion is handled three ways.** (1) The fly-to direction is the
  clearest of 64 candidates: each is scored by the nodes sitting between the
  camera and the selection, preferring outward and small turns. Outward alone
  ran straight through neighbours inside a cluster. (2) The selected node and
  its ring draw last with depth testing off (`renderOrder` 20/21, above the
  library's links at 10), so the selection can never be hidden. (3) Dimmed
  materials stop writing depth and lit nodes are opaque, so a faint unrelated
  node can no longer erase a lit edge behind it.
- **Dragging keeps everything attached.** Links follow a node only while the
  engine ticks, and `cooldownTicks(0)` stopped it after one, so it now runs
  for the length of a drag. Every node is pinned, so ticking redraws without
  moving anything. The ring tracks the node's scene object every frame.
- **The app, not the libraries, decides what a click is.** Both libraries treat
  *any* pointer movement during a press as a drag and drop the click (3D also
  reports hover as null mid-press). A 1 px tremor lost the selection. The stage
  listens in the capture phase and records the hovered node at
  `pointerdown`; a release within 6 px selects it. `onNodeClick` is
  deliberately unset so nothing fires twice.
- **The tooltip is app-owned** (`#tip`), not `nodeLabel`, because the libraries
  show theirs on the first frame of hover with no way to delay it.

---

## 4. Vault-LD conformance map

Implemented in `src/vaultgraph/adapters/vault_ld.py`:

| Clause | What | Status |
|--------|------|--------|
| §4.2 | Composed contexts, array entries left-to-right, string entries as references resolved relative to the naming document | done |
| §4.2 | Scoped `@base` per ontology/vocabulary folder | done |
| §4.2 | Warn on conflicting term redefinition | done |
| §4.3 | Keyword aliases (`type` → `@type`, `id` → `@id`) | done |
| §4.3 | Host-tool keys (`tags`, `aliases`, `cssclasses`) emitted as nothing and warned about as nothing | done |
| §4.3 | Datatype coercion and `@id` coercion from the context | done |
| §4.3 | CURIE values expand through the prefix map | done |
| §4.4 | Wiki links are the edges | done |
| §4.4.1 | Alias is display-only and ignored for resolution | done |
| §4.4.1 | Fragment addresses a location, not a resource; edge resolves to the note | done |
| §4.4.1 | Path disambiguates among same-named notes | **NOT done — see Known issues** |
| §4.4.1 | A note without `@type` does not participate | done |
| §4.5 | Identity mints from file name against the governing `@base`; folder never enters the IRI | done |
| §4.5 | Percent-encoding per RFC 3987 | done |
| §4.5 | Explicit `id` must be an absolute IRI; relative is non-conforming and warned | done |
| §4.5 | Same-name collision warning | done |
| §5.3 | Body is documentation, not triples | done |
| §5.4 | Location travels as `vld:path` | done |
| §5.6 | Dangling flagged, never dropped | done |

The spec's own caveat in §4.2 — that the scoped-`@base` rule is Vault-LD's
assembly rule and *not* stock JSON-LD, and that a generic processor would
resolve subjects against the root base — is why this expands the context by
hand rather than handing frontmatter to `pyld`.

`vld:path` is emitted for **every** note, which the reference exporter does not
do. That is this tool's addition, so the view can link a node back to its file.
Exclude it when diffing.

---

## 5. Verification evidence

Everything below was measured, not estimated.

**Triple-for-triple parity with the reference exporter.** Running Vault-LD's own
`scripts/vault_to_rdf.py` on `fixtures/Vault-LD Example` and diffing:

```
reference: 42   mine (minus vld:path): 42
MISSING from mine: 0
EXTRA in mine: 0
IDENTICAL
```

(after normalising `xsd:string` to plain — RDF 1.1 treats them as the same
thing; pyoxigraph is explicit where rdflib is implicit.)

**Identity minting behaves as specified.** `Ontologies/Culinary/Classes/Recipe.md`
mints `cul:Recipe` against the Culinary folder's scoped base;
`Recipes/hummus.md` mints `data:hummus` against the root base. No folder
segment appears in any IRI.

**Both fixtures ingest clean:**

| Fixture | Mode | Result |
|---------|------|--------|
| Vault-LD Example | `vault-ld` | 14 nodes, 11 links, 53 triples, 7 predicates, 0 flagged |
| AI Coding Dictionary (69 real notes) | `wikilink` | 69 nodes, 675 links, 950 triples, 0 flagged |
| AI-PKG (1,709-file Obsidian vault) | `wikilink` | 1,448 nodes, 290 links, 9,455 triples; 55 dangling and 313 collisions, all genuine |

AI-PKG is the scale check: ingest ~1.2s, layout bakes inside the server's
startup window, `/api/graph` is ~1MB and the browser renders all 1,448 nodes.
Its 313 collisions are real — a triage workflow keeps same-named copies in
`Triage/Contents/` and `Triage/Done/`, and identity-from-filename (SPEC §4.5)
merges each pair into one node, which for that vault is arguably the truth.

**Warnings fire correctly.** A note with `requiresIngredient: "[[Fava beans]]"`
and an unmapped `spiceLevel:` key produces exactly one `dangling-link` and one
`unmapped-term`, and `check` exits 1.

**Roundtrip is lossless.** vault → Turtle → re-ingest as `--kind rdf` gives an
identical triple set.

**All endpoints respond.** `/`, `/api/graph` (with baked `x,y,z,x2,y2`),
`/api/node` (triples + rendered body + per-file provenance), `/api/search`,
`/api/sparql` (correctly answered `?r a cul:Recipe ; cul:requiresIngredient ?i`),
`/api/events` (SSE stream opens).

**Live reload works.** Adding `Recipes/tabbouleh.md` while the server ran took
the node count 14 → 15 and fired one SSE `reload` event.

**Benchmarks**, synthetic 2,000-note vault (7,936 edges, 15,936 triples):

| Stage | Time |
|-------|------|
| parse + ingest | 0.66s |
| projection + layout, cold (igraph) | 2.13s |
| projection + layout, cold (networkx fallback) | 40.41s |
| projection + layout, cached | 0.10s |
| `/api/graph` payload | 1.8 MB |

**21 tests pass**, including the parity check.

---

## 6. Known issues

### 6.1 Exclude patterns fail at the vault root — **fixed 2026-08-07**

`iter_markdown` now matches excludes with `pathspec` (`"gitignore"` patterns,
pathspec ≥ 1.1 — the `"gitwildmatch"` name is deprecated there), so `exclude`
is plain gitignore syntax and `**/Templates/**` matches a top-level
`Templates/` the same as a nested one. The old code used `PurePath.full_match`
when available with a silent fallback to `PurePath.match`, whose `**` means
`*` before Python 3.13 — exclusion worked at depth but not at the root.
Covered by `test_exclude_matches_at_the_vault_root`; `exclude` is documented
as gitignore syntax in `graphview.yaml`.

The hidden-directory guard (`part.startswith(".")`) still covers `.obsidian`
independently of the patterns.

### 6.2 Wiki-link paths do not disambiguate (SPEC §4.4.1)

`VaultLDAdapter._resolve` looks up by note name and returns `entries[0]`,
ignoring `WikiLink.path`. The grammar is parsed correctly and the collision is
warned about, but `[[Classes/Recipe]]` and `[[Properties/Recipe]]` resolve to
the same node. The spec says a tool **SHOULD** use the path to select among
same-named notes. Fix: pass the `WikiLink` rather than the bare name into
`_resolve` and prefer an entry whose vault-relative path ends with `link.path`.

### 6.3 Blank nodes vanish in the RDF adapter

`RdfFileAdapter` builds `NoteRecord`s only for `NamedNode` subjects, and the
default edge query filters `isIRI(?target)`. A Turtle file using blank nodes
loads into the store but is invisible in the view, with no warning. SPEC §5.6's
spirit (flag, never drop) suggests at least a `parse-error`-class warning.

### 6.4 Linear scans

`GraphService.node_detail` scans all nodes to find one, and `/api/search` does a
substring scan across every node on each keystroke. Fine at the current scale,
wrong past a few thousand notes. Build an id→node index at projection time and
back search with SQLite FTS5.

### 6.5 Reload is full, not incremental

The watcher debounces and re-ingests the whole vault. Named graphs are already
structured so `DROP GRAPH <urn:vaultgraph:file:…>` + re-insert would work, but
Vault-LD identity depends on the whole-vault note index (a new file can resolve
someone else's dangling link), so incremental needs index maintenance, not just
a graph swap.

### 6.6 Smaller items

- `check` exits 1 on `unmapped-term`, which may be too strict for CI. Consider
  `--strict` / severity levels.
- `SCHEMA_FOLDERS = ("Ontologies", "Vocabularies")` is hardcoded; should be
  config.
- `WikilinkAdapter` never produces a `schema` layer — everything is `instance`.
  Correct for an untyped vault, but worth stating.
- Unmapped frontmatter keys are coined under `urn:vaultgraph:unmapped:`. Visible
  and flagged, but confirm that is the desired policy.
- `export --format turtle` flattens named graphs, losing provenance. Documented;
  use `nquads` when it matters.
- The server has no authentication. It defaults to `127.0.0.1`; anyone passing
  `--host 0.0.0.0` is exposing an unauthenticated SPARQL endpoint.
- Body HTML is rendered with `html: False` and link substitution happens *after*
  rendering, so injected anchors are the only markup that gets through. This has
  not been adversarially audited.

---

## 7. Unverified surface

**Verified in a real browser on 2026-08-07** (headless Chrome driven over CDP,
macOS, against the vault-ld example vault — screenshots inspected, console
clean):

- All four CDN pins load together: `three@0.148.0` UMD alongside
  `3d-force-graph@1.73.4`, `force-graph@1.43.5`, `three-spritetext@1.8.2`.
  `window.THREE` is present, so the `FogExp2` depth cue is active. (Since
  replaced by a linear depth fade anchored to the camera target — see §3,
  *Selection*.)
- The 3D view renders, coloured by layer, with the legend, filters, and the
  idle triple readout.
- **Initial camera framing was wrong as predicted.** The library's default
  camera distance scales with node count, while positions are baked to the
  configured `layout.scale` — a small graph started cropped. `build3D` now
  frames at 2.8× the baked extent (`frameDistance`), and Reset reuses the same
  computation instead of a hardcoded z=900. (`layout.scale` has since been
  replaced by `layout.link_length`, so the extent varies with the vault;
  `frameDistance` already measures it rather than assuming it.)
- The **2D/3D toggle** works both ways. 2D had the same cropping problem — only
  Reset called `zoomToFit` — so `build2D` now fits on first paint
  (`zoomToFit(0, 60)` after construction).
- Sprite labels (`nodeThreeObjectExtend` path) render; `textHeight` was raised
  4 → 7 to be readable at the framing distance. 2D canvas labels render.
  (Now 4.5, sized against the 28-unit edge length so neighbouring labels do
  not collide.)
- Search → result click → fly-to (`focusOn`) → detail panel, in both modes:
  rendered body HTML, in-app wiki links, asserts/backlinks tables with
  per-file provenance all correct.
- **2026-12-01, selection UX, both modes:** lineage dimming, selection ring,
  neighbourhood framing beside the panel, search kept on a result pick and
  cleared on a canvas click, a canvas click with a 3 px drag mid-press still
  selecting, and the tooltip hidden at 120 ms and shown by 620 ms of hover.
  Driven over CDP with synthetic pointer events; console clean.

Still unexercised in a browser:

- The triple readout on actual edge hover (needs a real pointer; only the idle
  state and node-hover path were seen).
- Window resize handling.
- SSE reconnection after a server restart (live reload itself is verified:
  adding a note pushed one `reload` event and the node count moved 14 → 15).
- Mobile / narrow-viewport layout (`@media (max-width: 860px)`).
- Browser behaviour at the 2,000-node benchmark scale — only the 14-node
  fixture has been rendered.

---

## 8. Suggested order of work

> Items 3–7 are now planned in detail as milestone
> [M1 — Trustworthy at any vault](docs/dev/M1-trustworthy-at-any-vault/MILESTONE.md);
> that plan supersedes this list. Methodology: `DEVELOPMENT.md`.

1. ~~Fix the exclude-glob bug (§6.1)~~ — done 2026-08-07.
2. ~~Open the app in a browser and work through §7~~ — largely done 2026-08-07;
   camera framing and label sizing were tuned as expected. See §7 for the short
   list that still needs a real pointer and a large vault.
3. Fix wiki-link path disambiguation (§6.2) — it is a spec **SHOULD** and a
   one-function change.
4. Wire the reference-parity test into CI with a pinned Vault-LD checkout. It is
   the thing that will tell you when the spec moves.
5. Add SHACL validation as a second `check` mode. This is the genuine payoff of
   the RDF route that no wikilink graph can offer: wrong datatypes, missing
   types, and broken references caught before they reach the view.
6. Index search and node lookup (§6.4), then true incremental reload (§6.5).
7. For very large vaults: paginate the projection and stream an n-hop
   neighbourhood rather than the whole graph. The 2D Canvas renderer is the
   cheap escape hatch up to that point.

---

## 9. Glossary

| Term | Meaning here |
|------|--------------|
| **T-Box / schema layer** | Classes, properties, concepts. In Vault-LD, notes under `Ontologies/` and `Vocabularies/`. Amber. |
| **A-Box / instance layer** | Typed notes that are not schema. Cyan. |
| **external** | An IRI in a foreign vocabulary (`sdo:`, `xsd:`). Correct, not broken. Slate. |
| **dangling** | A wiki link naming no participating note. A defect. Rose. |
| **participating note** | A note whose frontmatter carries `@type` (or its alias). Only these are graph nodes (SPEC §4.4.1). |
| **governing `@base`** | The `@base` from the nearest `context.jsonld` at or above a note's folder. Determines its minted IRI. |
| **projection** | The pair of SPARQL queries that turn the store into nodes and links. |
| **baked layout** | Server-computed 3D and 2D coordinates shipped in `/api/graph`, cached against a hash of graph structure. |

---

## 10. References

- Vault-LD spec: https://github.com/The-Knowledge-Graph-Guys/vault-ld/blob/main/SPEC.md
- Vault-LD reference exporter: `scripts/vault_to_rdf.py` in that repo
- The AI Coding Dictionary (content repo, useful as a tier-0 fixture):
  https://github.com/mattpocock/dictionary-of-ai-coding
- pyoxigraph: https://pyoxigraph.readthedocs.io
- 3d-force-graph: https://github.com/vasturiano/3d-force-graph
- force-graph (2D): https://github.com/vasturiano/force-graph
