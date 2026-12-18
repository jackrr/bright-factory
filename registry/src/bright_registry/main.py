import argparse
import os
import secrets
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from bright_registry import chat_api, config, sessions_mcp, tracing, web
from bright_registry.notifier import Notifier, Ntfy
from bright_registry.registry import Registry
from bright_registry.store import Store


def create_app(
    registry: Registry | None = None,
    web_root: Path | None = None,
    trace_ui_url: str | None = None,
) -> FastAPI:
    """Without a registry, builds one from the config and owns its store. With
    web_root, serves the browser client at /."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = ntfy = notifier = tracer_provider = None
        reg = registry
        if reg is None:
            cfg = config.load()
            if cfg.tracing:
                tracer_provider = tracing.setup(cfg.tracing.endpoint, cfg.tracing.project)
                app.state.trace_ui_url = cfg.tracing.ui_url
            store = Store(cfg.db)
            reg = Registry(store, cfg.harnesses, cfg.default_harness)
            if cfg.ntfy:
                ntfy = Ntfy(cfg.ntfy.url, cfg.ntfy.token, cfg.web_url)
                notifier = Notifier(reg, ntfy)
                notifier.start()
        app.state.registry = reg
        reg.resume()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            await reg.shutdown()
            if notifier:
                await notifier.aclose()
                await ntfy.aclose()
            if store:
                store.close()
            if tracer_provider:
                tracer_provider.shutdown()

    app = FastAPI(
        title="Bright Factory registry",
        lifespan=lifespan,
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
    )
    app.state.trace_ui_url = trace_ui_url
    app.get("/healthz")(healthz)
    chat_api.mount(app)
    mcp, endpoint = sessions_mcp.create(lambda: app.state.registry)
    app.router.add_route(sessions_mcp.PATH, endpoint, methods=["GET", "POST", "DELETE"])
    if web_root:
        web.mount(app, web_root)
    return app


def healthz() -> dict[str, str]:
    return {"status": "ok"}


app = create_app()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bright-registry")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the registry (the default)")
    sub.add_parser("add-device", help="register a client device and print its token").add_argument("name")
    sub.add_parser("revoke-device", help="revoke a client device's token").add_argument("name")
    sub.add_parser("devices", help="list client devices")
    args = parser.parse_args(argv)

    if args.command in (None, "serve"):
        uvicorn.run(
            create_app(web_root=config.load().web_root),
            host=os.environ.get("BRIGHT_REGISTRY_HOST", "127.0.0.1"),
            port=int(os.environ.get("BRIGHT_REGISTRY_PORT", "8100")),
            timeout_graceful_shutdown=5,
        )
        return

    store = Store(config.load().db)
    try:
        match args.command:
            case "add-device":
                token = secrets.token_urlsafe(32)
                try:
                    store.add_device(args.name, token)
                except sqlite3.IntegrityError:
                    sys.exit(f"device {args.name!r} already exists")
                print(token)
            case "revoke-device":
                if not store.remove_device(args.name):
                    sys.exit(f"no device {args.name!r}")
            case "devices":
                print("\n".join(store.devices()))
    finally:
        store.close()
