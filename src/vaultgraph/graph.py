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
        signature = hashlib.sha256(
            json.dumps(
                [sorted(nodes), [(l["source"], l["predicate"], l["target"]) for l in links]],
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
            three, two = _spring(graph, cfg)
            three = _rescale(three, cfg.scale)
            two = _rescale(two, cfg.scale)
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


def _spring(graph: nx.Graph, cfg) -> tuple[dict, dict]:
    """Force-directed positions in 3D and 2D.

    igraph's Fruchterman-Reingold is a C implementation and roughly 17x faster
    than networkx's Python one — on a 2,000-node vault that is 2.3s against
    40s, which is the difference between a startup pause and an unusable one.
    networkx stays as the fallback so igraph is optional, not required.
    """
    try:
        import igraph
    except ImportError:
        return (
            nx.spring_layout(
                graph, dim=3, seed=cfg.seed, iterations=cfg.iterations,
                k=1.4 / math.sqrt(max(graph.number_of_nodes(), 1)),
            ),
            nx.spring_layout(graph, dim=2, seed=cfg.seed, iterations=cfg.iterations),
        )

    order = list(graph.nodes())
    position_of = {name: index for index, name in enumerate(order)}
    ig = igraph.Graph(n=len(order))
    ig.add_edges([(position_of[u], position_of[v]) for u, v in graph.edges()])
    random.seed(cfg.seed)
    three = ig.layout_fruchterman_reingold_3d(niter=cfg.iterations * 2)
    two = ig.layout_fruchterman_reingold(niter=cfg.iterations * 2)
    return (
        {name: np.array(three[i], dtype=float) for i, name in enumerate(order)},
        {name: np.array(two[i], dtype=float) for i, name in enumerate(order)},
    )


def _rescale(positions: dict, scale: float) -> dict:
    array = np.array(list(positions.values()), dtype=float)
    span = np.abs(array).max() or 1.0
    array = array / span * scale
    return {key: array[i] for i, key in enumerate(positions)}


def _value(solution, name: str) -> str | None:
    try:
        term = solution[name]
    except (KeyError, IndexError):
        return None
    return term.value if term is not None else None


def _local(iri: str) -> str:
    return iri.rsplit("/", 1)[-1].rsplit("#", 1)[-1].rsplit(":", 1)[-1]
