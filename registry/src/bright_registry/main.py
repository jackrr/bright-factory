import argparse
import json
import os
import secrets
import sqlite3
import sys
import tomllib
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from bright_registry import chat_api, config, sessions_mcp, tracing, web
from bright_registry import github as github_source
from bright_registry.github import NAME as GITHUB
from bright_registry.github import GitHub
from bright_registry.loops import Loop, Loops, Source, validate
from bright_registry.notifier import Notifier, Ntfy
from bright_registry.registry import Registry, RegistryError
from bright_registry.store import Store


def create_app(
    registry: Registry | None = None,
    web_root: Path | None = None,
    trace_ui_url: str | None = None,
    sources: Mapping[str, Source] | None = None,
) -> FastAPI:
    """Without a registry, builds one from the config and owns its store. With
    web_root, serves the browser client at /. sources are the loops' event sources;
    without a registry, they come from the config."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = ntfy = notifier = tracer_provider = github = None
        reg = registry
        loop_sources = dict(sources or {})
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
            if cfg.github:
                if cfg.github.private_key is None:
                    raise ValueError("[github] needs private_key_file")
                github = loop_sources[GITHUB] = GitHub(
                    cfg.github.app_id,
                    cfg.github.private_key,
                    store,
                    webhook_secret=cfg.github.webhook_secret,
                    poll_interval=cfg.github.poll_interval,
                )
        app.state.registry = reg
        app.state.github = loop_sources.get(GITHUB)
        app.state.loops = loops = Loops(reg, loop_sources)
        reg.resume()
        loops.start()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            await loops.aclose()
            if github:
                await github.aclose()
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
    app.post(github_source.WEBHOOK_PATH, include_in_schema=False)(github_source.webhook)
    chat_api.mount(app)
    mcp, endpoint = sessions_mcp.create(lambda: app.state.registry, lambda: app.state.loops)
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
    sub.add_parser("loops", help="print every loop as JSON")
    sub.add_parser(
        "save-loop", help="create or replace a loop from a TOML or JSON file"
    ).add_argument("file", type=Path)
    sub.add_parser("delete-loop", help="delete a loop").add_argument("name")
    args = parser.parse_args(argv)

    if args.command in (None, "serve"):
        uvicorn.run(
            create_app(web_root=config.load().web_root),
            host=os.environ.get("BRIGHT_REGISTRY_HOST", "127.0.0.1"),
            port=int(os.environ.get("BRIGHT_REGISTRY_PORT", "8100")),
            timeout_graceful_shutdown=5,
        )
        return

    cfg = config.load()
    store = Store(cfg.db)
    try:
        match args.command:
            case "loops":
                print(json.dumps([json.loads(d) for d, _ in store.loops()], indent=2))
            case "save-loop":
                text = args.file.read_text()
                raw = tomllib.loads(text) if args.file.suffix == ".toml" else json.loads(text)
                loop = Loop.model_validate(raw)
                # Only a source's fields are needed to check a loop.
                try:
                    validate(loop, cfg.harnesses, {GITHUB: GitHub} if cfg.github else {})
                except RegistryError as e:
                    sys.exit(str(e))
                store.put_loop(loop.name, loop.model_dump_json())
            case "delete-loop":
                if not store.delete_loop(args.name):
                    sys.exit(f"no loop {args.name!r}")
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
