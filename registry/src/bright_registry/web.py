from pathlib import Path

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

RESERVED = ("api/", "mcp")


class _ClientFiles(StaticFiles):
    """Serves the browser client; client routes such as /sessions/<id> get index.html."""

    async def get_response(self, path: str, scope: Scope):
        try:
            response = await super().get_response(path, scope)
        except HTTPException as e:
            if e.status_code != 404 or path.startswith(RESERVED):
                raise
            response = await super().get_response("index.html", scope)
        if path.startswith("assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


def mount(app: FastAPI, root: Path) -> None:
    """Mount last: it answers every path no other route takes."""
    app.mount("/", _ClientFiles(directory=root, html=True), name="web")
