"""HTTP surface.

Jinja renders the shell; everything after that is JSON. The watcher debounces
file events, re-ingests, and pushes a nudge over SSE — the client refetches and
morphs the graph in place, so editing a note in Obsidian updates the view
without a reload.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import adapters
from .config import Config
from .graph import GraphService

HERE = Path(__file__).parent


class Hub:
    """Fan-out for reload events. One queue per connected browser."""

    def __init__(self) -> None:
        self.clients: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=8)
        self.clients.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.clients.discard(queue)

    def publish(self, event: dict) -> None:
        for queue in list(self.clients):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)


def create_app(config: Config, *, watch: bool = True) -> FastAPI:
    service = GraphService(config)
    hub = Hub()

    def ingest() -> None:
        service.reload(adapters.build(config.source).load())

    ingest()

    async def watcher() -> None:
        from watchfiles import awatch

        if not config.source.path.exists():
            return
        async for _changes in awatch(config.source.path, debounce=400, step=100):
            try:
                await asyncio.to_thread(ingest)
                service.build()
                hub.publish({"type": "reload"})
            except Exception as exc:  # a bad save should not take the server down
                hub.publish({"type": "error", "detail": str(exc)})

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(watcher()) if watch else None
        yield
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="vaultgraph", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        payload = service.build()
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "meta": payload["meta"],
                "node_count": len(payload["nodes"]),
                "link_count": len(payload["links"]),
            },
        )

    @app.get("/api/graph")
    async def graph():
        return JSONResponse(service.build())

    @app.get("/api/node")
    async def node(iri: str = Query(...)):
        detail = service.node_detail(iri)
        if detail is None:
            raise HTTPException(404, "no such node")
        return JSONResponse(detail)

    @app.get("/api/search")
    async def search(q: str = Query(""), limit: int = 20):
        needle = q.strip().lower()
        if not needle:
            return JSONResponse([])
        hits = []
        for node in service.build()["nodes"]:
            haystack = f"{node['label']} {node['curie']} {node.get('description') or ''}".lower()
            if needle in haystack:
                score = 0 if node["label"].lower().startswith(needle) else 1
                hits.append((score, node))
        hits.sort(key=lambda pair: (pair[0], -pair[1]["degree"]))
        return JSONResponse([node for _, node in hits[:limit]])

    @app.post("/api/sparql")
    async def sparql(request: Request):
        body = await request.json()
        query = body.get("query", "")
        try:
            results = service.query(query)
        except Exception as exc:
            raise HTTPException(400, str(exc)) from exc
        if hasattr(results, "variables"):
            variables = [str(v)[1:] for v in results.variables]
            rows = [
                {name: (solution[name].value if solution[name] is not None else None)
                 for name in variables}
                for solution in results
            ]
            return JSONResponse({"variables": variables, "rows": rows})
        return JSONResponse({"boolean": bool(results)})

    @app.get("/api/events")
    async def events():
        async def stream():
            queue = hub.subscribe()
            try:
                yield "retry: 2000\n\n"
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=20)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    yield f"data: {json.dumps(event)}\n\n"
            finally:
                hub.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
