import sys
from pathlib import Path

import pytest
from bright_protocol import TextPart

from bright_registry.acp import AcpHarness
from bright_registry.harness import message_text
from bright_registry.registry import ME, Registry
from bright_registry.store import Store

pytestmark = pytest.mark.anyio

ECHO_AGENT = str(Path(__file__).parent / "echo_agent.py")


@pytest.fixture
def anyio_backend():
    return "asyncio"


def echo_harness() -> AcpHarness:
    return AcpHarness(
        command=sys.executable,
        args=[ECHO_AGENT],
        sessions_mcp_url="http://registry.test/mcp",
    )


def replies(registry: Registry, session_id: str) -> list[str]:
    return [
        message_text(e.message)
        for e in registry.transcript(session_id)
        if e.message.role.root == "agent"
    ]


async def test_drives_an_acp_agent_with_the_sessions_mcp_server(tmp_path):
    db = tmp_path / "registry.db"
    registry = Registry(Store(db), {"echo": echo_harness()})
    s = registry.create_session(
        ME, harness="echo", task=[TextPart(type="text", text="hello")]
    )
    await registry.idle()
    registry.send(ME, s.id, [TextPart(type="text", text="again")])
    await registry.idle()

    assert replies(registry, s.id) == ["[sessions:Bearer ] hello", "[sessions:Bearer ] again"]
    assert registry.session(s.id).status.root == "idle"
    await registry.shutdown()

    restarted = Registry(Store(db), {"echo": echo_harness()})
    restarted.send(ME, s.id, [TextPart(type="text", text="after restart")])
    await restarted.idle()
    await restarted.shutdown()

    last = replies(restarted, s.id)[-1]
    assert "Transcript of this session so far" in last
    assert "[user] hello" in last and "[agent] [sessions:Bearer ] again" in last
    assert last.endswith(" / after restart")
