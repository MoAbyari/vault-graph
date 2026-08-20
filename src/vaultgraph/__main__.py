from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from . import adapters
from .config import Config
from .graph import GraphService

app = typer.Typer(add_completion=False, help="Explore a Markdown vault or an RDF file as a graph.")


def _config(config_path: Optional[Path], vault: Optional[Path], kind: Optional[str]) -> Config:
    cfg = Config.load(config_path)
    if vault is not None:
        cfg.source.path = vault.resolve()
    if kind is not None:
        cfg.source.kind = kind  # type: ignore[assignment]
    if not cfg.source.path.exists():
        raise typer.BadParameter(f"source path does not exist: {cfg.source.path}")
    return cfg


@app.command()
def serve(
    vault: Optional[Path] = typer.Argument(None, help="Vault directory or RDF file."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="graphview.yaml"),
    kind: Optional[str] = typer.Option(None, "--kind", help="vault-ld | wikilink | rdf"),
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8000),
    watch: bool = typer.Option(True, help="Re-ingest on file change and push to the browser."),
):
    """Start the server."""
    import uvicorn

    from .server import create_app

    cfg = _config(config, vault, kind)
    typer.echo(f"  source  {cfg.source.kind}  {cfg.source.path}")
    typer.echo(f"  open    http://{host}:{port}")
    uvicorn.run(create_app(cfg, watch=watch), host=host, port=port, log_level="warning")


@app.command()
def export(
    vault: Optional[Path] = typer.Argument(None),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    kind: Optional[str] = typer.Option(None, "--kind"),
    out: Path = typer.Option(Path("build"), "--out", "-o"),
    fmt: str = typer.Option("turtle", "--format", help="turtle | nquads | json"),
):
    """Write the ingested graph to disk — Turtle, N-Quads, or the view's JSON."""
    from pyoxigraph import RdfFormat

    cfg = _config(config, vault, kind)
    service = GraphService(cfg)
    service.reload(adapters.build(cfg.source).load())
    out.mkdir(parents=True, exist_ok=True)

    if fmt == "json":
        target = out / "graph.json"
        target.write_text(json.dumps(service.build(), indent=2))
    elif fmt == "nquads":
        # Keeps the per-file named graphs, so provenance survives the export.
        target = out / "graph.nq"
        with target.open("wb") as handle:
            service.store.dump(handle, RdfFormat.N_QUADS)
    else:
        # Turtle has no place to put a graph name, so flatten every named graph
        # into the default graph. Use nquads if you need to keep which file said
        # what.
        from pyoxigraph import DefaultGraph, Quad, Store

        flat = Store()
        flat.extend(
            Quad(quad.subject, quad.predicate, quad.object, DefaultGraph())
            for quad in service.store
        )
        target = out / "graph.ttl"
        with target.open("wb") as handle:
            flat.dump(
                handle,
                RdfFormat.TURTLE,
                from_graph=DefaultGraph(),
                prefixes=service.prefixes,
            )
    typer.echo(f"wrote {target}")


@app.command()
def check(
    vault: Optional[Path] = typer.Argument(None),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    kind: Optional[str] = typer.Option(None, "--kind"),
):
    """Report dangling links, unmapped terms, and name collisions. Exits non-zero
    if anything was flagged, so it works as a CI gate on the vault."""
    cfg = _config(config, vault, kind)
    result = adapters.build(cfg.source).load()
    for warning in result.warnings:
        typer.echo(f"{warning.kind:<16} {warning.path}: {warning.detail}")

    notes = sum(1 for note in result.notes.values() if note.path)
    dangling = sum(1 for note in result.notes.values() if note.layer == "dangling")
    external = sum(1 for note in result.notes.values() if note.layer == "external")
    typer.echo(
        f"\n{notes} notes, {len(result.quads)} triples, "
        f"{external} external references, {dangling} dangling, "
        f"{len(result.warnings)} flagged"
    )
    raise typer.Exit(1 if result.warnings else 0)


if __name__ == "__main__":
    app()
