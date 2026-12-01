"""Configuration. Everything that varies between vaults lives here, not in code."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

# The projection is a pair of SPARQL queries. Change these and you change what the
# graph *is* — no code edit required. Defaults suit any typed RDF graph.
DEFAULT_NODE_QUERY = """
SELECT DISTINCT ?id ?label ?group ?description WHERE {
  ?id a ?group .
  OPTIONAL { ?id rdfs:label ?label }
  OPTIONAL { ?id skos:prefLabel ?label }
  OPTIONAL { ?id rdfs:comment ?description }
  OPTIONAL { ?id skos:definition ?description }
}
"""

DEFAULT_EDGE_QUERY = """
SELECT DISTINCT ?source ?predicate ?target WHERE {
  ?source ?predicate ?target .
  FILTER(isIRI(?target))
  FILTER(?predicate != rdf:type)
}
"""


class SourceConfig(BaseModel):
    kind: Literal["vault-ld", "wikilink", "rdf"] = "vault-ld"
    path: Path = Path(".")

    # --- wikilink adapter -------------------------------------------------
    #  Tier 0/1 knobs for a plain Obsidian vault with no Vault-LD context.
    base: str = "urn:vault:"
    frontmatter_predicates: bool = True  # tier 1: frontmatter keys become predicates
    body_links: bool = True  # emit body links as vld:mentions edges
    markdown_links: bool = True  # also follow [text](./Target.md), not just [[Target]]
    include: list[str] = Field(default_factory=lambda: ["**/*.md"])
    exclude: list[str] = Field(
        default_factory=lambda: [
            "**/.obsidian/**",
            "**/.trash/**",
            "**/Templates/**",
            "**/node_modules/**",
        ]
    )

    # --- vault-ld adapter -------------------------------------------------
    #  Vault-LD bodies are explicitly *not* triples (SPEC 5.3), so body links are
    #  off by default here; turning them on drowns the typed edges.
    vault_ld_body_links: bool = False


class ProjectionConfig(BaseModel):
    nodes: str = DEFAULT_NODE_QUERY
    edges: str = DEFAULT_EDGE_QUERY
    # Predicates never worth drawing — structural bookkeeping, not knowledge.
    hide_predicates: list[str] = Field(
        default_factory=lambda: ["https://vault-ld.org/ns#path"]
    )
    include_dangling: bool = True


class StyleConfig(BaseModel):
    node_color_by: Literal["group", "layer"] = "layer"
    title: str = "Vault Graph"


class LayoutConfig(BaseModel):
    iterations: int = 120
    seed: int = 7
    # Target median edge length, in layout units. The graph's overall extent
    # follows from this and the vault's size; it is not configured directly.
    link_length: float = 28.0
    cache: Path | None = Path(".vaultgraph/layout.json")


class Config(BaseModel):
    source: SourceConfig = Field(default_factory=SourceConfig)
    projection: ProjectionConfig = Field(default_factory=ProjectionConfig)
    style: StyleConfig = Field(default_factory=StyleConfig)
    layout: LayoutConfig = Field(default_factory=LayoutConfig)

    @classmethod
    def load(cls, path: Path | None) -> "Config":
        if path is None:
            return cls()
        raw = yaml.safe_load(path.read_text()) or {}
        cfg = cls.model_validate(raw)
        # Relative paths in the config resolve against the config file, which is
        # what anyone editing that file expects.
        if not cfg.source.path.is_absolute():
            cfg.source.path = (path.parent / cfg.source.path).resolve()
        return cfg
