import os
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from bright_registry import config
from bright_registry.registry import Registry
from bright_registry.store import Store


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = config.load()
    store = Store(cfg.db)
    registry = Registry(store, cfg.harnesses)
    app.state.registry = registry
    registry.resume()
    try:
        yield
    finally:
        await registry.shutdown()
        store.close()


app = FastAPI(title="Bright Factory registry", lifespan=lifespan)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


def main() -> None:
    uvicorn.run(
        app,
        host=os.environ.get("BRIGHT_REGISTRY_HOST", "127.0.0.1"),
        port=int(os.environ.get("BRIGHT_REGISTRY_PORT", "8100")),
    )
