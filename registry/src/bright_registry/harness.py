from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from bright_protocol import Message, Part, Session, ToolCallEvent


async def no_env(*args: object) -> Mapping[str, str]:
    return {}


class TurnCutOff(Exception):
    """A turn ended with no reply and without the user stopping it: the agent's
    connection went away mid-turn, or it stopped with "cancelled" on its own. The
    registry leaves the session's mail unacked, so resume()/sweep() re-run the
    turn instead of dropping it."""

    def __init__(self, session_id: str, reason: str | None = None):
        self.session_id = session_id
        super().__init__(
            f"the turn of session {session_id} was cut off" + (f" ({reason})" if reason else "")
        )


@dataclass
class Turn:
    session: Session
    prompt: list[Message]
    history: Callable[[], list[Message]]
    emit: Callable[[list[Part]], None]
    emit_delta: Callable[[str], None]
    emit_tool_call: Callable[[ToolCallEvent], None]
    request_approval: Callable[[str, str | None], Awaitable[bool]]
    ask: Callable[[str, list[str]], Awaitable[str | None]]
    issue_token: Callable[[], str]
    agent_session_id: str | None
    set_agent_session_id: Callable[[str], None]
    note: str | None = None
    """Told to the agent before the prompt, e.g. that it was sent mid-turn."""
    env: Callable[[], Awaitable[Mapping[str, str]]] = no_env
    """Variables for the session's agent process, read when it starts, e.g. a token
    its loop mints."""


class Harness(Protocol):
    async def run_turn(self, turn: Turn) -> None: ...

    async def cancel(self, session_id: str) -> None:
        """Asks the session's running turn to stop early."""
        ...

    async def close(self, session_id: str) -> None: ...

    async def aclose(self) -> None: ...


def part_text(part: Part) -> str:
    p = part.root
    match p.type:
        case "text":
            return p.text
        case "link" | "artifact":
            return f"{p.title or p.url} <{p.url}>"
        case "file":
            return f"File {p.name} <{p.url}>"
        case "question":
            return f"Question {p.question_id} from child session {p.session_id}: {p.text}"
        case "answer":
            return f"Answer to your question {p.question_id}: {p.text}"
        case "approval":
            return f"Approval {p.approval_id} for {p.action}: {p.decision or 'requested'}"
        case "status":
            return f"Session {p.session_id} is now {p.status}."


def message_text(message: Message) -> str:
    return "\n\n".join(part_text(p) for p in message.parts)
