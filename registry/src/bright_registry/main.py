import os

import uvicorn
from fastapi import FastAPI

app = FastAPI(title="Bright Factory registry")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


def main() -> None:
    uvicorn.run(
        app,
        host=os.environ.get("BRIGHT_REGISTRY_HOST", "127.0.0.1"),
        port=int(os.environ.get("BRIGHT_REGISTRY_PORT", "8100")),
    )
