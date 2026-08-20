"""Vault-LD adapter.

Implements the parts of the spec the graph depends on:

  4.2  composed contexts, resolved left-to-right, string entries as references
  4.3  the field-naming contract, keyword aliases, host-tool keys
  4.4  wiki links are the edges
  4.5  identity minted from file name alone against the governing @base
  5.4  location travels as vld:path, since the IRI never carries the folder

Note the spec's own caveat in 4.2: the scoped-@base rule is Vault-LD's assembly
rule, not stock JSON-LD, and a generic processor would resolve subjects against
the root base instead. That is why this expands the context by hand rather than
handing frontmatter to a JSON-LD library.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from pyoxigraph import Literal, NamedNode, Quad

from ..mdutil import (
    as_wikilink,
    derive_title,
    find_wikilinks,
    split_frontmatter,
)
from .base import (
    HOST_TOOL_KEYS,
    RDF,
    VLD,
    XSD,
    IngestResult,
    NoteRecord,
    Warning,
    graph_name_for,
    iter_markdown,
)

SCHEMA_FOLDERS = ("Ontologies", "Vocabularies")
UNMAPPED_NS = "urn:vaultgraph:unmapped:"


class ComposedContext:
    """The vault's effective context: prefixes, term definitions, keyword
    aliases, and the per-folder @base each note mints against."""

    def __init__(self) -> None:
        self.prefixes: dict[str, str] = {}
        self.terms: dict[str, dict] = {}
        self.aliases: dict[str, str] = {}  # alias -> @type / @id
        self.root_base: str = "urn:vault:"
        self.folder_bases: dict[Path, str] = {}  # folder -> @base

    # -- loading -----------------------------------------------------------

    def load(self, root: Path, warnings: list[Warning]) -> None:
        root_ctx = root / "context.jsonld"
        if root_ctx.exists():
            self._absorb_document(root_ctx, root, warnings, is_root=True)
        else:
            warnings.append(
                Warning("parse-error", "context.jsonld", "no root context; using urn:vault:")
            )
        # Every folder that ships its own context declares a scoped namespace.
        for ctx_path in sorted(root.rglob("context.jsonld")):
            if ctx_path == root_ctx:
                continue
            self._absorb_document(ctx_path, root, warnings, is_root=False)

    def _absorb_document(
        self, path: Path, root: Path, warnings: list[Warning], *, is_root: bool
    ) -> None:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(Warning("parse-error", str(path.relative_to(root)), str(exc)))
            return
        ctx = doc.get("@context", doc)
        base = self._absorb(ctx, path, root, warnings, is_root=is_root)
        if base:
            self.folder_bases[path.parent] = base

    def _absorb(
        self, ctx, path: Path, root: Path, warnings: list[Warning], *, is_root: bool
    ) -> str | None:
        """Returns the @base declared directly by this document, if any."""
        own_base = None
        entries = ctx if isinstance(ctx, list) else [ctx]
        for entry in entries:
            if isinstance(entry, str):
                # A string entry references another context document, resolved
                # relative to the document that names it (SPEC 4.2).
                ref = (path.parent / entry).resolve()
                if ref.exists():
                    self._absorb_document(ref, root, warnings, is_root=False)
                else:
                    rel = path.relative_to(root)
                    warnings.append(
                        Warning("parse-error", str(rel), f"context reference not found: {entry}")
                    )
                continue
            if not isinstance(entry, dict):
                continue
            for key, value in entry.items():
                if key == "@base":
                    own_base = value
                    if is_root:
                        self.root_base = value
                    continue
                if key.startswith("@"):
                    continue
                if isinstance(value, str):
                    if value in ("@type", "@id"):
                        self.aliases[key] = value  # keyword alias (SPEC 4.3)
                    elif value.endswith(("#", "/", ":")):
                        self.prefixes[key] = value
                    else:
                        self._define(key, {"@id": value}, path, root, warnings)
                elif isinstance(value, dict):
                    self._define(key, value, path, root, warnings)
        return own_base

    def _define(self, key, definition, path: Path, root: Path, warnings) -> None:
        existing = self.terms.get(key)
        if existing and existing != definition:
            warnings.append(
                Warning(
                    "collision",
                    str(path.relative_to(root)),
                    f"term '{key}' redefined with a different definition",
                )
            )
        self.terms[key] = definition

    # -- resolution --------------------------------------------------------

    def expand_iri(self, value: str) -> str | None:
        """CURIE or absolute IRI to a full IRI. None if it is neither."""
        if value.startswith(("http://", "https://", "urn:")):
            return value
        if ":" in value:
            prefix, _, local = value.partition(":")
            namespace = self.prefixes.get(prefix)
            if namespace:
                return namespace + local
        return None

    def predicate_for(self, key: str) -> tuple[str, dict] | None:
        definition = self.terms.get(key)
        if definition is None:
            return None
        target = definition.get("@id", key)
        return self.expand_iri(target) or target, definition

    def base_for(self, note_path: Path, root: Path) -> str:
        """The governing @base: nearest context.jsonld at or above the note."""
        folder = note_path.parent
        while True:
            if folder in self.folder_bases:
                return self.folder_bases[folder]
            if folder == root:
                return self.root_base
            if folder.parent == folder:
                return self.root_base
            folder = folder.parent

    def keyword_alias(self, keyword: str) -> set[str]:
        found = {keyword}
        found.update(k for k, v in self.aliases.items() if v == keyword)
        return found


def mint(base: str, name: str) -> str:
    """Identity is the governing base plus the file name, percent-encoded per
    RFC 3987 (SPEC 4.5). The folder never enters the IRI."""
    return base + quote(name, safe="")


class VaultLDAdapter:
    def __init__(self, root: Path, *, body_links: bool = False,
                 include: list[str] | None = None, exclude: list[str] | None = None):
        self.root = root
        self.body_links = body_links
        self.include = include or ["**/*.md"]
        self.exclude = exclude or []

    def load(self) -> IngestResult:
        result = IngestResult()
        context = ComposedContext()
        context.load(self.root, result.warnings)
        result.prefixes = dict(context.prefixes)
        result.prefixes.setdefault("vld", VLD)
        result.prefixes.setdefault("data", context.root_base)

        files = iter_markdown(self.root, self.include, self.exclude)

        # Pass 1 — identity. Wiki-link resolution needs every note's IRI up
        # front, so nothing can be emitted until the whole index exists.
        index: dict[str, list[tuple[Path, str, dict, str]]] = {}
        parsed: list[tuple[Path, str, dict, str]] = []
        type_keys = context.keyword_alias("@type")
        id_keys = context.keyword_alias("@id")

        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as exc:
                result.warnings.append(
                    Warning("parse-error", str(path.relative_to(self.root)), str(exc))
                )
                continue
            frontmatter, body = split_frontmatter(text)
            name = path.stem
            explicit = next((frontmatter[k] for k in id_keys if k in frontmatter), None)
            if isinstance(explicit, str) and explicit.startswith(("http://", "https://", "urn:")):
                iri = explicit
            elif explicit is not None:
                result.warnings.append(
                    Warning(
                        "parse-error",
                        str(path.relative_to(self.root)),
                        "id must be an absolute IRI; a relative value is non-conforming",
                    )
                )
                iri = mint(context.base_for(path, self.root), name)
            else:
                iri = mint(context.base_for(path, self.root), name)
            entry = (path, iri, frontmatter, body)
            parsed.append(entry)
            # A note without @type does not participate in the graph (SPEC 4.4.1).
            if any(k in frontmatter for k in type_keys):
                index.setdefault(name, []).append(entry)

        for name, entries in index.items():
            if len(entries) > 1:
                result.warnings.append(
                    Warning(
                        "collision",
                        ", ".join(str(e[0].relative_to(self.root)) for e in entries),
                        f"{len(entries)} participating notes named '{name}' — bare links are ambiguous",
                    )
                )

        # Pass 2 — triples.
        for path, iri, frontmatter, body in parsed:
            if not any(k in frontmatter for k in type_keys):
                continue
            rel = path.relative_to(self.root).as_posix()
            graph = NamedNode(graph_name_for(self.root, path))
            subject = NamedNode(iri)
            emit = lambda p, o: result.quads.append(Quad(subject, NamedNode(p), o, graph))

            layer = "schema" if path.relative_to(self.root).parts[0] in SCHEMA_FOLDERS else "instance"
            result.notes[iri] = NoteRecord(
                iri=iri,
                path=rel,
                title=derive_title(frontmatter, body, path.stem),
                body=body,
                layer=layer,
                frontmatter=frontmatter,
            )

            # Location must travel separately, because identity is location-free.
            emit(VLD + "path", Literal(rel))

            for key, value in frontmatter.items():
                if key in id_keys:
                    continue
                if key in type_keys:
                    for item in _aslist(value):
                        target = self._object_iri(item, index, context, rel, result)
                        if target:
                            emit(RDF + "type", target)
                    continue
                if key in HOST_TOOL_KEYS and key not in context.terms:
                    continue  # known and deliberately outside the graph (SPEC 4.3)
                mapping = context.predicate_for(key)
                if mapping is None:
                    result.warnings.append(
                        Warning("unmapped-term", rel, f"frontmatter key '{key}' is not in the context")
                    )
                    predicate, definition = UNMAPPED_NS + quote(key, safe=""), {}
                else:
                    predicate, definition = mapping
                for item in _aslist(value):
                    node = self._object(item, definition, index, context, rel, result)
                    if node is not None:
                        emit(predicate, node)

            if self.body_links:
                for link in find_wikilinks(body):
                    target = self._resolve(link.name, index)
                    if target:
                        emit(VLD + "mentions", NamedNode(target))

        _record_dangling(result, index, context, self.root)
        return result

    # -- object construction ----------------------------------------------

    def _resolve(self, name: str, index) -> str | None:
        entries = index.get(name)
        return entries[0][1] if entries else None

    def _object_iri(self, value, index, context, rel, result) -> NamedNode | None:
        link = as_wikilink(value)
        if link is not None:
            target = self._resolve(link.name, index)
            if target:
                return NamedNode(target)
            # Dangling: mint in the data namespace so the edge survives (SPEC 4.4.1).
            result.warnings.append(
                Warning("dangling-link", rel, f"[[{link.name}]] names no participating note")
            )
            missing = mint(context.root_base, link.name)
            result.dangling.add(missing)
            return NamedNode(missing)
        if isinstance(value, str):
            expanded = context.expand_iri(value)
            if expanded:
                return NamedNode(expanded)
            return NamedNode(mint(context.root_base, value))
        return None

    def _object(self, value, definition, index, context, rel, result):
        coercion = definition.get("@type")
        if coercion == "@id" or as_wikilink(value) is not None:
            return self._object_iri(value, index, context, rel, result)
        if coercion and coercion != "@id":
            datatype = context.expand_iri(coercion) or coercion
            return Literal(str(value), datatype=NamedNode(datatype))
        return _literal(value)


def _record_dangling(result: IngestResult, index, context, root: Path) -> None:
    """Give every unresolved target a NoteRecord so the view can draw it rather
    than inventing an unlabelled dot. Two kinds land here and they mean opposite
    things: a *dangling* IRI is a wiki link pointing at nothing, which is a
    defect; an *external* IRI is a deliberate reference to a foreign vocabulary
    like sdo:Recipe, which is the format working as intended."""
    known = {entry[1] for entries in index.values() for entry in entries}
    for quad in result.quads:
        target = quad.object
        if not isinstance(target, NamedNode):
            continue
        if target.value in known or target.value in result.notes:
            continue
        if target.value.startswith("urn:vaultgraph:"):
            continue
        name = target.value.rsplit("/", 1)[-1].rsplit("#", 1)[-1]
        from urllib.parse import unquote

        result.notes[target.value] = NoteRecord(
            iri=target.value,
            path="",
            title=unquote(name),
            layer="dangling" if target.value in result.dangling else "external",
        )


def _aslist(value):
    return value if isinstance(value, list) else [value]


def _literal(value) -> Literal:
    import datetime

    if isinstance(value, bool):
        return Literal("true" if value else "false", datatype=NamedNode(XSD + "boolean"))
    if isinstance(value, int):
        return Literal(str(value), datatype=NamedNode(XSD + "integer"))
    if isinstance(value, float):
        return Literal(str(value), datatype=NamedNode(XSD + "decimal"))
    if isinstance(value, datetime.datetime):
        return Literal(value.isoformat(), datatype=NamedNode(XSD + "dateTime"))
    if isinstance(value, datetime.date):
        return Literal(value.isoformat(), datatype=NamedNode(XSD + "date"))
    return Literal(str(value))
