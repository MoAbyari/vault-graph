"""Two adapters for vaults that aren't Vault-LD.

WikilinkAdapter covers the ordinary Obsidian case and degrades in tiers:

  tier 0  body [[wikilinks]] only         -> one predicate, vld:mentions
  tier 1  + frontmatter keys as predicates -> coined into the vault namespace

Tier 0 is what produces an AI-Coding-Dictionary-shaped graph: every edge means
the same thing. Tier 1 gets you typed edges without asking anyone to write a
JSON-LD context.

RdfFileAdapter skips markdown entirely and loads Turtle, N-Triples, TriG,
N-Quads, RDF/XML or JSON-LD straight into the store.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, unquote

from pyoxigraph import Literal, NamedNode, Quad, RdfFormat, Store

from ..mdutil import (
    as_wikilink,
    derive_title,
    find_markdown_links,
    find_wikilinks,
    split_frontmatter,
)
from .base import (
    HOST_TOOL_KEYS,
    RDF,
    RDFS,
    VLD,
    IngestResult,
    NoteRecord,
    Warning,
    asset_names,
    graph_name_for,
    iter_markdown,
)

CONVENTIONAL = {
    "description": RDFS + "comment",
    "summary": RDFS + "comment",
    "definition": "http://www.w3.org/2004/02/skos/core#definition",
}

FORMATS = {
    ".ttl": RdfFormat.TURTLE,
    ".nt": RdfFormat.N_TRIPLES,
    ".nq": RdfFormat.N_QUADS,
    ".trig": RdfFormat.TRIG,
    ".rdf": RdfFormat.RDF_XML,
    ".xml": RdfFormat.RDF_XML,
    ".jsonld": RdfFormat.JSON_LD,
    ".n3": RdfFormat.N3,
}


class WikilinkAdapter:
    def __init__(
        self,
        root: Path,
        *,
        base: str = "urn:vault:",
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        frontmatter_predicates: bool = True,
        body_links: bool = True,
        markdown_links: bool = True,
    ):
        self.root = root
        self.base = base
        self.include = include or ["**/*.md"]
        self.exclude = exclude or []
        self.frontmatter_predicates = frontmatter_predicates
        self.body_links = body_links
        self.markdown_links = markdown_links

    def load(self) -> IngestResult:
        result = IngestResult(prefixes={"vld": VLD, "vault": self.base})
        files = iter_markdown(self.root, self.include, self.exclude)
        # [[image.jpg]] pointing at a real attachment is a correct Obsidian
        # embed, not a broken note link. It resolves here instead of minting a
        # dangling IRI — but it makes no edge either, because the graph is a
        # graph of notes and an attachment has nothing to say in it.
        result.assets = asset_names(self.root, self.exclude)

        index: dict[str, str] = {}
        parsed = []
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as exc:
                result.warnings.append(
                    Warning("parse-error", str(path.relative_to(self.root)), str(exc))
                )
                continue
            frontmatter, body = split_frontmatter(text)
            iri = self.base + quote(path.stem, safe="")
            if path.stem in index:
                result.warnings.append(
                    Warning("collision", path.relative_to(self.root).as_posix(),
                            f"second note named '{path.stem}' mints the same IRI")
                )
            index[path.stem] = iri
            parsed.append((path, iri, frontmatter, body))

        for path, iri, frontmatter, body in parsed:
            rel = path.relative_to(self.root).as_posix()
            graph = NamedNode(graph_name_for(self.root, path))
            subject = NamedNode(iri)
            title = derive_title(frontmatter, body, path.stem)
            result.notes[iri] = NoteRecord(
                iri=iri, path=rel, title=title, body=body,
                layer="instance", frontmatter=frontmatter,
            )
            emit = lambda p, o: result.quads.append(Quad(subject, NamedNode(p), o, graph))
            emit(RDFS + "label", Literal(title))
            emit(VLD + "path", Literal(rel))

            # Folders carry meaning in an ordinary vault even though they don't
            # in Vault-LD, so the top folder becomes the node's type. It is the
            # only grouping signal an untyped vault offers.
            folder = path.relative_to(self.root).parts[0] if len(path.relative_to(self.root).parts) > 1 else "Root"
            emit(RDF + "type", NamedNode(self.base + quote(folder, safe="")))

            if self.frontmatter_predicates:
                for key, value in frontmatter.items():
                    if key in HOST_TOOL_KEYS:
                        continue
                    # Two frontmatter keys are near-universal convention, so map
                    # them onto the standard terms the node query already asks
                    # for rather than coining vault:description.
                    predicate = CONVENTIONAL.get(key) or self.base + quote(key, safe="")
                    for item in value if isinstance(value, list) else [value]:
                        link = as_wikilink(item)
                        if link is not None:
                            target = index.get(link.name)
                            if target:
                                emit(predicate, NamedNode(target))
                            elif link.name not in result.assets:
                                result.warnings.append(
                                    Warning("dangling-link", rel, f"[[{link.name}]] resolves to nothing")
                                )
                                missing = self.base + quote(link.name, safe="")
                                result.dangling.add(missing)
                                emit(predicate, NamedNode(missing))
                        elif isinstance(item, (str, int, float, bool)):
                            emit(predicate, Literal(str(item)))

            if self.body_links:
                found = find_wikilinks(body)
                if self.markdown_links:
                    found += find_markdown_links(body)
                for link in found:
                    target = index.get(link.name)
                    if target:
                        emit(VLD + "mentions", NamedNode(target))
                    elif link.name not in result.assets:
                        result.warnings.append(
                            Warning("dangling-link", rel, f"[[{link.name}]] resolves to nothing")
                        )
                        missing = self.base + quote(link.name, safe="")
                        result.dangling.add(missing)
                        emit(VLD + "mentions", NamedNode(missing))

        _ghosts(result, set(index.values()))
        return result


class RdfFileAdapter:
    """A file or a directory of files. No markdown, no bodies — the graph is
    whatever the RDF says it is."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> IngestResult:
        result = IngestResult()
        scratch = Store()
        targets = (
            [self.path]
            if self.path.is_file()
            else sorted(p for p in self.path.rglob("*") if p.suffix.lower() in FORMATS)
        )
        for target in targets:
            fmt = FORMATS.get(target.suffix.lower())
            if fmt is None:
                continue
            graph = NamedNode("urn:vaultgraph:file:" + quote(target.name, safe="/"))
            try:
                scratch.load(
                    path=str(target),
                    format=fmt,
                    to_graph=graph if fmt not in (RdfFormat.N_QUADS, RdfFormat.TRIG) else None,
                )
            except Exception as exc:  # malformed input should not kill the server
                result.warnings.append(Warning("parse-error", target.name, str(exc)))
        result.quads = list(scratch)
        subjects = {q.subject.value for q in result.quads if isinstance(q.subject, NamedNode)}
        labels = {
            q.subject.value: q.object.value
            for q in result.quads
            if isinstance(q.object, Literal) and q.predicate.value in (RDFS + "label", "http://www.w3.org/2004/02/skos/core#prefLabel")
        }
        for iri in subjects:
            result.notes[iri] = NoteRecord(
                iri=iri, path="", title=labels.get(iri, _local(iri)), layer="instance"
            )
        _ghosts(result, subjects)
        return result


def _ghosts(result: IngestResult, known: set[str]) -> None:
    for quad in result.quads:
        target = quad.object
        if not isinstance(target, NamedNode) or target.value in known or target.value in result.notes:
            continue
        if target.value.startswith(("http://www.w3.org/", "urn:vaultgraph:")):
            continue
        result.notes[target.value] = NoteRecord(
            iri=target.value,
            path="",
            title=_local(target.value),
            layer="dangling" if target.value in result.dangling else "external",
        )


def _local(iri: str) -> str:
    return unquote(iri.rsplit("/", 1)[-1].rsplit("#", 1)[-1].rsplit(":", 1)[-1])
