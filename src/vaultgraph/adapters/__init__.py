"""Adapter registry. `build` is the only way the rest of the code obtains an
adapter, so the source `kind` is decided here and nowhere else."""

from __future__ import annotations

from .base import Adapter, IngestResult, NoteRecord, Warning
from .plain import RdfFileAdapter, WikilinkAdapter
from .vault_ld import VaultLDAdapter

__all__ = [
    "Adapter",
    "IngestResult",
    "NoteRecord",
    "RdfFileAdapter",
    "VaultLDAdapter",
    "Warning",
    "WikilinkAdapter",
    "build",
]


def build(source) -> Adapter:
    """One adapter per source kind (see SourceConfig.kind)."""
    if source.kind == "rdf":
        return RdfFileAdapter(source.path)
    if source.kind == "wikilink":
        return WikilinkAdapter(
            source.path,
            base=source.base,
            include=source.include,
            exclude=source.exclude,
            frontmatter_predicates=source.frontmatter_predicates,
            body_links=source.body_links,
            markdown_links=source.markdown_links,
        )
    return VaultLDAdapter(
        source.path,
        body_links=source.vault_ld_body_links,
        include=source.include,
        exclude=source.exclude,
    )
