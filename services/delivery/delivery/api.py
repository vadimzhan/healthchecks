"""HTTP API. Run with: uvicorn --factory delivery.api:create_app --port 8100"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError

from delivery.config import Config, from_env
from delivery.contract import DeliveryRequested, verify
from delivery.store import Store

MAX_BODY = 1_000_000


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or from_env()
    store = Store(cfg.dsn)
    store.migrate()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        store.close()

    app = FastAPI(
        title="Delivery service",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.post("/v1/deliveries")
    async def accept(request: Request) -> Response:
        body = await request.body()
        if len(body) > MAX_BODY:
            return Response(status_code=413)

        timestamp = request.headers.get("X-Delivery-Timestamp", "")
        signature = request.headers.get("X-Delivery-Signature", "")
        if not verify(cfg.secret, timestamp, signature, body):
            return Response(status_code=401)

        try:
            event = DeliveryRequested.model_validate_json(body)
        except ValidationError as e:
            # Do not echo the input: it contains credentials
            fields = [".".join(map(str, err["loc"])) for err in e.errors()]
            return Response("Invalid fields: " + ", ".join(fields), status_code=422)

        # Answer only after the event is committed to the database
        is_new = await run_in_threadpool(store.accept, event)
        return Response(status_code=202 if is_new else 200)

    @app.get("/healthz")
    def healthz() -> Response:
        return Response("ok")

    @app.get("/readyz")
    def readyz() -> Response:
        try:
            store.ping()
        except psycopg.Error:
            return Response("database is not available", status_code=503)
        return Response("ok")

    @app.get("/metrics")
    def metrics() -> Response:
        lines = ["# TYPE delivery_count gauge"]
        for state, n in store.stats().items():
            lines.append(f'delivery_count{{state="{state}"}} {n}')
        return Response("\n".join(lines) + "\n", media_type="text/plain")

    return app
