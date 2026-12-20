import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from test_registry import FakeHarness

from bright_registry import tracing
from bright_registry.egress import CA
from bright_registry.main import create_app
from bright_registry.registry import Registry
from bright_registry.sandbox import Podman
from bright_registry.store import Store

TOKEN = "device-token"
FAKE_PODMAN = Path(__file__).parent / "fake_podman.py"

exporter = InMemorySpanExporter()
provider = tracing.provider()
provider.add_span_processor(SimpleSpanProcessor(exporter))
trace.set_tracer_provider(provider)


@pytest.fixture
def spans():
    exporter.clear()
    return exporter


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def harness():
    return FakeHarness()


@pytest.fixture
def registry(harness):
    store = Store()
    store.add_device("laptop", TOKEN)
    return Registry(store, {"assistant": harness, "fake": harness, "other": harness})


@pytest.fixture
def client(registry):
    with TestClient(
        create_app(registry), headers={"Authorization": f"Bearer {TOKEN}"}
    ) as c:
        yield c


def idle(client, registry):
    client.portal.call(registry.idle)


@pytest.fixture
def podman(tmp_path, monkeypatch):
    state = tmp_path / "podman"
    state.mkdir()
    monkeypatch.setenv("FAKE_PODMAN_DIR", str(state))
    command = tmp_path / "podman.sh"
    command.write_text(f'#!/bin/sh\nFAKE_PODMAN_DIR={state} exec {sys.executable} {FAKE_PODMAN} "$@"\n')
    command.chmod(0o755)
    with tempfile.TemporaryDirectory(prefix="sb", dir="/tmp") as sockets:
        ca = CA(tmp_path / "ca")
        yield Podman(dir=Path(sockets), ca=ca, command=str(command), url="unix:///podman.sock")
        ca.close()
