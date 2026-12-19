"""An ACP form elicitation (an agent's question tool, e.g. opencode's) as questions to
me: one per form field, offering its choices, then my text answers as the form's
content."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

CUSTOM = "_custom"
"""Suffix of a free-text field that goes with a choice field: opencode's "other"."""


@dataclass
class Field:
    key: str
    text: str
    choices: dict[str, Any]
    """Each choice's title, to the value it stands for."""
    schema: dict[str, Any]
    custom: str | None


def fields(message: str, schema: dict[str, Any]) -> list[Field]:
    properties: dict[str, dict[str, Any]] = schema.get("properties") or {}
    out = []
    for key, p in properties.items():
        if key.endswith(CUSTOM) and key.removesuffix(CUSTOM) in properties:
            continue
        lines = [message] if not out else []
        lines += [s for s in (p.get("title"), p.get("description")) if s and s not in lines]
        custom = key + CUSTOM
        out.append(
            Field(
                key=key,
                text="\n\n".join(lines),
                choices=_choices(p),
                schema=p,
                custom=custom if custom in properties else None,
            )
        )
    return out


async def ask(
    message: str,
    schema: dict[str, Any],
    ask_me: Callable[[str, list[str]], Awaitable[str | None]],
) -> dict[str, Any] | None:
    """The form's content from my answers, or None once a question goes unanswered."""
    content: dict[str, Any] = {}
    for f in fields(message, schema):
        answer = await ask_me(f.text, list(f.choices))
        if answer is None:
            return None
        content.update(values(f, answer))
    return content


def values(f: Field, answer: str) -> dict[str, Any]:
    """My answer to one field as form values: a choice's value when it names one,
    else the field's free-text companion, else the field itself."""
    answer = answer.strip()
    match f.schema.get("type"):
        case "array":
            parts = [s.strip() for s in answer.split(",") if s.strip()]
            picked = [v for a in parts if (v := _choice(f, a)) is not None]
            rest = [a for a in parts if _choice(f, a) is None]
            if rest and f.custom:
                return {f.key: picked, f.custom: ", ".join(rest)}
            return {f.key: picked + rest}
        case "boolean":
            return {f.key: _choice(f, answer) or answer.lower() in ("y", "true")}
        case "number" | "integer" as t:
            try:
                return {f.key: (int if t == "integer" else float)(answer)}
            except ValueError:
                return {}
    if (value := _choice(f, answer)) is not None:
        return {f.key: value}
    return {f.custom or f.key: answer}


def _choices(p: dict[str, Any]) -> dict[str, Any]:
    if p.get("type") == "boolean":
        return {"Yes": True, "No": False}
    source = (p.get("items") or {}) if p.get("type") == "array" else p
    options = source.get("oneOf") or source.get("anyOf")
    if options:
        return {o.get("title") or str(o["const"]): o["const"] for o in options}
    return {str(v): v for v in source.get("enum") or []}


def _choice(f: Field, answer: str) -> Any:
    for title, value in f.choices.items():
        if answer.casefold() in (title.casefold(), str(value).casefold()):
            return value
    return None
