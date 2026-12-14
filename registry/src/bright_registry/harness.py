from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from bright_protocol import Message, Part, Session


@dataclass
class Turn:
    session: Session
    prompt: list[Message]
    history: Callable[[], list[Message]]
    emit: Callable[[list[Part]], None]
    issue_token: Callable[[], str]
    agent_session_id: str | None
    set_agent_session_id: Callable[[str], None]


class Harness(Protocol):
    async def run_turn(self, turn: Turn) -> None: ...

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
            return f"Approval {p.approval_id} for {p.action}: {p.decision or 'pending'}"
        case "status":
            return f"Session {p.session_id} is now {p.status}."


def message_text(message: Message) -> str:
    return "\n\n".join(part_text(p) for p in message.parts)
