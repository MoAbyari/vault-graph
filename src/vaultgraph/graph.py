"""Store, projection, layout.

The store holds one named graph per source file, so every triple knows which
file asserted it. The projection is two SPARQL queries from config — that is the
seam that makes this work against any ontology without a code change. Layout is
baked server-side, both 3D and 2D, so the client draws a settled graph on first
paint instead of simulating one for two seconds.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

import networkx as nx
import numpy as np
from pyoxigraph import NamedNode, Quad, Store

from .adapters import IngestResult
from .adapters.base import OWL, RDF, RDFS, SKOS, VLD, XSD

STANDARD_PREFIXES = {
    "rdf": RDF,
    "rdfs": RDFS,
    "owl": OWL,
    "skos": SKOS,
    "xsd": XSD,
    "vld": VLD,
    "dcterms": "http://purl.org/dc/terms/",
    "sdo": "https://schema.org/",
}


class GraphService:
    def __init__(self, config):
        self.config = config
        self.store = Store()
        self.ingest = IngestResult()
        self.prefixes: dict[str, str] = dict(STANDARD_PREFIXES)
        self._graph_cache: dict | None = None

    # -- ingest ------------------------------------------------------------

    def reload(self, ingest: IngestResult) -> None:
        self.store = Store()
        self.store.extend(ingest.quads)
        self.ingest = ingest
        self.prefixes = {**STANDARD_PREFIXES, **ingest.prefixes}
        self._graph_cache = None

    def query(self, sparql: str, **kwargs):
        return self.store.query(
            sparql,
            prefixes=self.prefixes,
            use_default_graph_as_union=True,
            **kwargs,
        )

    # -- projection --------------------------------------------------------

    def build(self) -> dict:
        if self._graph_cache is not None:
            return self._graph_cache

        projection = self.config.projection
        hidden = set(projection.hide_predicates)
        notes = self.ingest.notes

        nodes: dict[str, dict] = {}
        for solution in self.query(projection.nodes):
            iri = _value(solution, "id")
            if iri is None:
                continue
            node = nodes.setdefault(
                iri,
                {"id": iri, "label": None, "groups": [], "description": None},
            )
            group = _value(solution, "group")
            if group and group not in node["groups"]:
                node["groups"].append(group)
            node["label"] = node["label"] or _value(solution, "label")
            node["description"] = node["description"] or _value(solution, "description")

        links: list[dict] = []
        seen_links: set[tuple[str, str, str]] = set()
        predicate_counts: Counter[str] = Counter()
        for solution in self.query(projection.edges):
            source = _value(solution, "source")
            target = _value(solution, "target")
            predicate = _value(solution, "predicate")
            if not source or not target or not predicate or predicate in hidden:
                continue
            if source == target:
                continue
            key = (source, predicate, target)
            if key in seen_links:
                continue
            seen_links.add(key)
            predicate_counts[predicate] += 1
            links.append(
                {
                    "source": source,
                    "target": target,
                    "predicate": predicate,
                    "predicateLabel": self.shorten(predicate),
                }
            )

        # Endpoints the node query missed — dangling targets, mostly.
        for link in links:
            for endpoint in (link["source"], link["target"]):
                if endpoint not in nodes:
                    if not projection.include_dangling and endpoint not in notes:
                        continue
                    nodes[endpoint] = {
                        "id": endpoint,
                        "label": None,
                        "groups": [],
                        "description": None,
                    }

        degree: Counter[str] = Counter()
        for link in links:
            degree[link["source"]] += 1
            degree[link["target"]] += 1

        for iri, node in nodes.items():
            record = notes.get(iri)
            node["label"] = node["label"] or (record.title if record else _local(iri))
            node["curie"] = self.shorten(iri)
            node["layer"] = record.layer if record else "external"
            node["path"] = record.path if record else ""
            node["group"] = self.shorten(node["groups"][0]) if node["groups"] else "untyped"
            node["groups"] = [self.shorten(g) for g in node["groups"]]
            node["degree"] = degree.get(iri, 0)
            if not node["description"] and record and record.body:
                from .mdutil import first_paragraph

                node["description"] = first_paragraph(record.body)

        links = [link for link in links if link["source"] in nodes and link["target"] in nodes]
        positions = self._layout(nodes, links)
        for iri, node in nodes.items():
            node.update(positions[iri])

        payload = {
            "nodes": list(nodes.values()),
            "links": links,
            "meta": {
                "title": self.config.style.title,
                "source": str(self.config.source.path),
                "kind": self.config.source.kind,
                "nodeColorBy": self.config.style.node_color_by,
                "predicates": [
                    {"id": p, "label": self.shorten(p), "count": c}
                    for p, c in predicate_counts.most_common()
                ],
                "groups": [
                    {"id": g, "count": c}
                    for g, c in Counter(n["group"] for n in nodes.values()).most_common()
                ],
                "layers": dict(Counter(n["layer"] for n in nodes.values())),
                "warnings": [
                    {"kind": w.kind, "path": w.path, "detail": w.detail}
                    for w in self.ingest.warnings
                ],
                "tripleCount": len(self.store),
            },
        }
        self._graph_cache = payload
        return payload

    # -- layout ------------------------------------------------------------

    def _layout(self, nodes: dict, links: list[dict]) -> dict[str, dict]:
        cfg = self.config.layout
        # The layout parameters are part of the key: a cache baked under other
        # settings (or an older algorithm) must not be served as current.
        signature = hashlib.sha256(
            json.dumps(
                [
                    LAYOUT_VERSION,
                    [cfg.link_length, cfg.iterations, cfg.seed],
                    sorted(nodes),
                    [(l["source"], l["predicate"], l["target"]) for l in links],
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()

        cache_path = Path(cfg.cache) if cfg.cache else None
        if cache_path and cache_path.exists():
            try:
                cached = json.loads(cache_path.read_text())
                if cached.get("signature") == signature:
                    return cached["positions"]
            except (OSError, json.JSONDecodeError, KeyError):
                pass

        graph = nx.Graph()
        graph.add_nodes_from(nodes)
        for link in links:
            graph.add_edge(link["source"], link["target"])

        positions: dict[str, dict] = {}
        if graph.number_of_nodes():
            random.seed(cfg.seed)
            three = _packed_layout(graph, cfg, dim=3)
            two = _packed_layout(graph, cfg, dim=2)
            for iri in nodes:
                x, y, z = three[iri]
                fx, fy = two[iri]
                positions[iri] = {
                    "x": round(float(x), 2), "y": round(float(y), 2), "z": round(float(z), 2),
                    "x2": round(float(fx), 2), "y2": round(float(fy), 2),
                }

        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({"signature": signature, "positions": positions}))
        return positions

    # -- helpers -----------------------------------------------------------

    def shorten(self, iri: str) -> str:
        best = None
        for prefix, namespace in self.prefixes.items():
            if iri.startswith(namespace) and (best is None or len(namespace) > len(best[1])):
                best = (prefix, namespace)
        if best:
            return f"{best[0]}:{unquote(iri[len(best[1]):])}"
        return unquote(_local(iri))

    def node_detail(self, iri: str) -> dict | None:
        record = self.ingest.notes.get(iri)
        node = next((n for n in self.build()["nodes"] if n["id"] == iri), None)
        if record is None and node is None:
            return None

        outgoing, incoming = [], []
        for quad in self.store.quads_for_pattern(NamedNode(iri), None, None, None):
            outgoing.append(self._describe(quad, "object"))
        for quad in self.store.quads_for_pattern(None, None, NamedNode(iri), None):
            incoming.append(self._describe(quad, "subject"))

        body_html = ""
        if record and record.body:
            from .render import render_markdown

            body_html = render_markdown(record.body, self.ingest.notes, self.ingest.assets)

        return {
            "id": iri,
            "curie": self.shorten(iri),
            "label": node["label"] if node else (record.title if record else _local(iri)),
            "layer": node["layer"] if node else "external",
            "path": record.path if record else "",
            "bodyHtml": body_html,
            "outgoing": sorted(outgoing, key=lambda t: t["predicate"]),
            "incoming": sorted(incoming, key=lambda t: t["predicate"]),
        }

    def _describe(self, quad: Quad, side: str) -> dict:
        other = quad.object if side == "object" else quad.subject
        is_iri = isinstance(other, NamedNode)
        return {
            "predicate": self.shorten(quad.predicate.value),
            "predicateIri": quad.predicate.value,
            "value": self.shorten(other.value) if is_iri else other.value,
            "iri": other.value if is_iri else None,
            "isIri": is_iri,
            "graph": unquote(quad.graph_name.value.replace("urn:vaultgraph:file:", ""))
            if isinstance(quad.graph_name, NamedNode)
            else "",
        }


# Bump when the algorithm changes, so caches baked by the old one are rebuilt.
LAYOUT_VERSION = 3


def _packed_layout(graph: nx.Graph, cfg, dim: int) -> dict:
    """Positions in which an edge has the same length at any vault size.

    Scaling the whole layout to a fixed extent fails both ways: a 14-node vault
    stretched its edges to ~30 node radii, while AI-PKG (1,317 of 1,448 nodes
    unlinked) spent the extent on loose notes and crushed its clusters to 2
    units. So each connected component is laid out alone, scaled so its median
    edge is `link_length`, and the pieces are packed around the largest one.
    The extent then follows the content.
    """
    link = cfg.link_length
    # A note's personal space: lone notes sit ~0.7 link lengths apart, close
    # enough to read as a field, far enough not to touch.
    clearance, gap = 0.25 * link, 0.2 * link

    pieces = []
    for component in sorted(nx.connected_components(graph), key=len, reverse=True):
        names = sorted(component)
        if len(names) == 1:
            coords = np.zeros((1, dim))
        else:
            coords = _spring(graph.subgraph(names), names, cfg, dim)
            index = {name: i for i, name in enumerate(names)}
            lengths = [
                np.linalg.norm(coords[index[u]] - coords[index[v]])
                for u, v in graph.subgraph(names).edges()
            ]
            median = float(np.median(lengths)) if lengths else 0.0
            if median > 1e-9:
                coords = coords * (link / median)
            coords = coords - coords.mean(axis=0)
        radius = float(np.linalg.norm(coords, axis=1).max()) + clearance
        pieces.append((names, coords, radius))

    centres = _pack([radius for _, _, radius in pieces], dim, gap, step=2 * clearance + gap)
    positions = {}
    for (names, coords, _), centre in zip(pieces, centres):
        for name, point in zip(names, coords + centre):
            positions[name] = point
    return positions


def _spring(graph: nx.Graph, names: list[str], cfg, dim: int) -> np.ndarray:
    """Force-directed positions for one connected component, rows in `names` order.

    igraph's Fruchterman-Reingold is a C implementation and roughly 17x faster
    than networkx's Python one — on a 2,000-node vault that is 2.3s against
    40s, which is the difference between a startup pause and an unusable one.
    networkx stays as the fallback so igraph is optional, not required.
    """
    try:
        import igraph
    except ImportError:
        layout = nx.spring_layout(graph, dim=dim, seed=cfg.seed, iterations=cfg.iterations)
        return np.array([layout[name] for name in names], dtype=float)

    position_of = {name: index for index, name in enumerate(names)}
    ig = igraph.Graph(n=len(names))
    ig.add_edges([(position_of[u], position_of[v]) for u, v in graph.edges()])
    if dim == 3:
        layout = ig.layout_fruchterman_reingold_3d(niter=cfg.iterations * 2)
    else:
        layout = ig.layout_fruchterman_reingold(niter=cfg.iterations * 2)
    return np.array(layout.coords, dtype=float)


def _pack(radii: list[float], dim: int, gap: float, step: float) -> np.ndarray:
    """Greedy packing of discs (2D) or balls (3D), largest first, around the origin.

    Candidates walk outward along an even spiral (Vogel in 2D; in 3D a ball
    lattice whose height and angle come from the two independent R2
    low-discrepancy constants); each piece takes the first spot clear of every
    placed one. The walk never rewinds, which keeps this linear in candidates at the
    cost of a few unfilled gaps — invisible at the scale where it matters.
    """
    golden = math.pi * (3 - math.sqrt(5))
    placed = np.zeros((0, dim))
    placed_radii = np.zeros(0)
    centres = []
    k = 0
    for radius in radii:
        while True:
            if dim == 2:
                rho = step * 0.55 * math.sqrt(k)
                candidate = np.array([rho * math.cos(k * golden), rho * math.sin(k * golden)])
            else:
                # Height and angle must be independent sequences. Taking both
                # from the golden ratio (golden angle = 2*pi*(1 - 1/phi)) locks
                # them together and every point lands on one curved sheet.
                rho = step * 0.62 * k ** (1 / 3)
                z = 1 - 2 * ((k * 0.7548776662466927) % 1)
                theta = 2 * math.pi * ((k * 0.5698402909980532) % 1)
                ring = math.sqrt(max(0.0, 1 - z * z))
                candidate = rho * np.array([ring * math.cos(theta), ring * math.sin(theta), z])
            k += 1
            if not len(placed) or np.all(
                np.linalg.norm(placed - candidate, axis=1) >= placed_radii + radius + gap
            ):
                break
        placed = np.vstack([placed, candidate])
        placed_radii = np.append(placed_radii, radius)
        centres.append(candidate)
    return np.array(centres)


def _value(solution, name: str) -> str | None:
    try:
        term = solution[name]
    except (KeyError, IndexError):
        return None
    return term.value if term is not None else None


def _local(iri: str) -> str:
    return iri.rsplit("/", 1)[-1].rsplit("#", 1)[-1].rsplit(":", 1)[-1]
