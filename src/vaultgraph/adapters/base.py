"""The adapter contract.

Every input format lands in the same place: a list of quads plus a side index of
note bodies. The store never learns which format it came from, so adding a new
input means writing one class, not touching the server.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pyoxigraph import Quad

VLD = "https://vault-ld.org/ns#"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
OWL = "http://www.w3.org/2002/07/owl#"
XSD = "http://www.w3.org/2001/XMLSchema#"

# Frontmatter keys that belong to the editor, not the graph (SPEC 4.3).
HOST_TOOL_KEYS = {"tags", "aliases", "cssclasses", "cssclass", "publish"}


@dataclass
class NoteRecord:
    """Everything about a note that isn't a triple.

    Vault-LD is explicit that the body is documentation, not data (SPEC 5.3), so
    bodies live here rather than in the store — and the detail panel reads from
    here while the graph reads from SPARQL.
    """

    iri: str
    path: str  # vault-relative, POSIX
    title: str
    body: str = ""
    layer: str = "instance"  # instance | schema | dangling
    frontmatter: dict = field(default_factory=dict)


@dataclass
class Warning:
    kind: str  # dangling-link | unmapped-term | collision | parse-error
    path: str
    detail: str


@dataclass
class IngestResult:
    quads: list[Quad] = field(default_factory=list)
    notes: dict[str, NoteRecord] = field(default_factory=dict)
    warnings: list[Warning] = field(default_factory=list)
    prefixes: dict[str, str] = field(default_factory=dict)
    # IRIs a wiki link named but no note supplied. Distinct from external
    # vocabulary references like sdo:Recipe, which are correct, not broken.
    dangling: set[str] = field(default_factory=set)
    # File names of non-note files the vault holds. Obsidian resolves
    # [[image.jpg]] against these, so link resolution must too — otherwise
    # every attachment embed reads as a broken link.
    assets: set[str] = field(default_factory=set)

    def merge(self, other: "IngestResult") -> None:
        self.quads.extend(other.quads)
        self.notes.update(other.notes)
        self.warnings.extend(other.warnings)
        self.prefixes.update(other.prefixes)
        self.dangling |= other.dangling
        self.assets |= other.assets


class Adapter(Protocol):
    def load(self) -> IngestResult: ...


def iter_markdown(root: Path, include: list[str], exclude: list[str]) -> list[Path]:
    import pathspec

    # gitignore semantics, because PurePath.match treats '**' as '*' on
    # Python < 3.13 — which silently stopped exclusions matching at the vault
    # root, the common place for a Templates/ folder.
    spec = pathspec.PathSpec.from_lines("gitignore", exclude)
    seen: set[Path] = set()
    for pattern in include:
        seen.update(p for p in root.glob(pattern) if p.is_file())
    kept = []
    for path in sorted(seen):
        rel = path.relative_to(root)
        if spec.match_file(rel.as_posix()):
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        kept.append(path)
    return kept


def asset_names(root: Path, exclude: list[str]) -> set[str]:
    """Names of every non-markdown file in the vault, under the same exclusion
    rules as the notes. Identity is the bare file name because that is the unit
    Obsidian resolves [[image.jpg]] against, wherever the file lives."""
    import pathspec

    spec = pathspec.PathSpec.from_lines("gitignore", exclude)
    names: set[str] = set()
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() == ".md":
            continue
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if spec.match_file(rel.as_posix()):
            continue
        names.add(path.name)
    return names


def graph_name_for(root: Path, path: Path) -> str:
    """One named graph per file. Makes provenance queryable and a future
    incremental reload a single DROP GRAPH away."""
    rel = path.relative_to(root).as_posix()
    from urllib.parse import quote

    return "urn:vaultgraph:file:" + quote(rel, safe="/")
