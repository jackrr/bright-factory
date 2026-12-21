from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str


def load(dirs: Iterable[str | Path]) -> dict[str, Skill]:
    """The skills in each directory: one per <name>/SKILL.md, in the Agent Skills format."""
    skills: dict[str, Skill] = {}
    for d in dirs:
        for path in sorted(Path(d).glob("*/SKILL.md")):
            skill = parse(path.read_text(), path)
            if skill.name in skills:
                raise ValueError(f"skill {skill.name!r} is configured twice")
            skills[skill.name] = skill
    return skills


def parse(text: str, path: Path) -> Skill:
    head, sep, body = text.removeprefix("---\n").partition("\n---\n")
    if not text.startswith("---\n") or not sep:
        raise ValueError(f"{path} has no frontmatter")
    fields = dict(
        (k.strip(), v.strip()) for k, _, v in (line.partition(":") for line in head.splitlines())
    )
    if fields.get("name") != path.parent.name:
        raise ValueError(f"{path}: name must be its directory's, {path.parent.name!r}")
    if not fields.get("description"):
        raise ValueError(f"{path} has no description")
    return Skill(fields["name"], fields["description"], body.strip())


def index(skills: Mapping[str, Skill]) -> str | None:
    """What the agent is told of its skills up front; it loads one's body with the tool."""
    if not skills:
        return None
    lines = "\n".join(f"- {s.name}: {s.description}" for s in skills.values())
    return (
        "# Skills\n\n"
        "Before acting on a request one of these skills covers, call `load_skill` with its name "
        f"and follow what it returns.\n\n{lines}"
    )
