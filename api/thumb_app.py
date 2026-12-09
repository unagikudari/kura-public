"""The thumbnail route on workers of its own (#432, docs/notes/thumbnail-serving.md).

A grid opens 40–80 thumbnails at once. Each is light (4–9 ms), but in the API's four workers they queued in front of
every other request (12-07 04:17: 183 thumbnails, busy 22, a 936 ms post list behind them). This app serves that one
route, as the API does — the same handler, so a post hidden by its pools is a 404 here too — and nothing else. The
web server's proxy sends thumbnails here after its sign-in check, and to the API when this is not listening."""
from __future__ import annotations

import asyncio
import contextlib

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from api import inflight
from api.errors import KuraError
from api.routers import posts

THUMBNAIL_PATH = "/api/post/{post_id}/thumbnail"


@contextlib.asynccontextmanager
async def lifespan(_app):
    watcher = asyncio.create_task(inflight.watch())   # the slow-request record, as in the API
    stalls = asyncio.create_task(inflight.watch_loop())
    try:
        yield
    finally:
        watcher.cancel()
        stalls.cancel()


app = FastAPI(title="kura thumbnails", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_api_route(THUMBNAIL_PATH, posts.get_post_thumbnail, methods=["GET"])


@app.exception_handler(KuraError)
async def _kura_error(_request, exc: KuraError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.body()})


app.add_middleware(inflight.InflightMiddleware)
