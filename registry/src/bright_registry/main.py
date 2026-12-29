import argparse
import json
import logging
import os
import secrets
import sqlite3
import sys
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from bright_registry import chat_api, config, sessions_mcp, tracing, web
from bright_registry import github as github_source
from bright_registry.github import NAME as GITHUB
from bright_registry.github import GitHub
from bright_registry.linear import NAME as LINEAR
from bright_registry.linear import Linear
from bright_registry.loops import Loops, Source
from bright_registry.notifier import Notifier, Telegram
from bright_registry.registry import Registry
from bright_registry.store import Store

log = logging.getLogger(__name__)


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
        store = telegram = notifier = tracer_provider = github = linear = None
        apps: dict[int, GitHub] = {}
        reg = registry
        loop_sources = dict(sources or {})
        if reg is None:
            cfg = config.load()
            if cfg.tracing:
                tracer_provider = tracing.setup(cfg.tracing.endpoint, cfg.tracing.project)
                app.state.trace_ui_url = cfg.tracing.ui_url
            store = Store(cfg.db)
            reg = Registry(store, cfg.harnesses, cfg.default_harness)
            reg.skills = cfg.skills
            if cfg.telegram:
                if cfg.telegram.bot_token is None:
                    raise ValueError("[telegram] needs bot_token_file")
                if not cfg.web_url:
                    log.warning(
                        "[telegram] web_url is not set; pushes will not link the conversation"
                    )
                telegram = Telegram(cfg.telegram.bot_token, cfg.telegram.chat_id, cfg.web_url)
                notifier = Notifier(reg, telegram)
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
            if cfg.linear:
                if not (cfg.linear.client_id and cfg.linear.client_secret):
                    raise ValueError(
                        "[linear] needs LINEAR_CLIENT_ID and LINEAR_CLIENT_SECRET"
                    )
                linear = loop_sources[LINEAR] = Linear(
                    cfg.linear.client_id,
                    cfg.linear.client_secret,
                    team_key=cfg.linear.team_key,
                    label=cfg.linear.label,
                    status=cfg.linear.status,
                    poll_interval=cfg.linear.poll_interval,
                )
        app.state.registry = reg
        app.state.github = loop_sources.get(GITHUB)
        app.state.loops = loops = Loops(reg, loop_sources)
        if registry is None:
            loops.seed(cfg.loops)
            if github:
                apps[github.app_id] = github
            repos = {}
            for entry, token in cfg.github_repos.items():
                app = token.app or cfg.github
                if app.app_id not in apps:
                    if app.private_key is None:
                        raise ValueError(f"harness {entry!r}'s GitHub App needs private_key_file")
                    apps[app.app_id] = GitHub(app.app_id, app.private_key, store)
                repos[entry] = (apps[app.app_id], token.repos)
            if repos:
                reg.session_env = github_source.with_repo_tokens(reg.session_env, repos)
        reg.resume()
        reg.start_sweeping()
        loops.start()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            await loops.aclose()
            for app in apps.values():
                await app.aclose()
            if linear:
                await linear.aclose()
            await reg.shutdown()
            if notifier:
                await notifier.aclose()
                await telegram.aclose()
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
            case "loops":
                seeded = store.seeded_loops()
                loops = [json.loads(d) for d, _ in store.loops()]
                print(json.dumps([{**lp, "seeded": lp["name"] in seeded} for lp in loops], indent=2))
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
