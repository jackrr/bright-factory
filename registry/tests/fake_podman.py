"""Stands in for podman: keeps containers as files in FAKE_PODMAN_DIR, logs each call to
its calls.jsonl, and runs `exec`'s command on the host with only the env it was given,
plus FAKE_EGRESS: the proxy's socket, which a real sandbox reaches at LISTEN."""

import json
import os
import sys
from pathlib import Path

state = Path(os.environ["FAKE_PODMAN_DIR"])
args = sys.argv[1:]
if args[:1] == ["--remote"]:
    args = args[3:]
with open(state / "calls.jsonl", "a") as f:
    f.write(json.dumps(args) + "\n")


def container(name: str) -> Path:
    return state / f"{name}.json"


def save(name: str, **fields) -> None:
    old = json.loads(container(name).read_text()) if container(name).exists() else {}
    container(name).write_text(json.dumps(old | fields))


match args:
    case ["container", "inspect", "--format", _, name]:
        if not container(name).exists():
            sys.exit(125)
        c = json.loads(container(name).read_text())
        print(f"{str(c['running']).lower()} {c['socket_dir']}")
    case ["create", "--name", name, *rest]:
        mount = rest[rest.index("--mount") + 1]
        save(name, running=False, socket_dir=mount.split("src=")[1].split(",")[0])
    case ["start", name]:
        save(name, running=True)
    case ["cp", src, _]:
        (state / "cp-mode").write_text(oct(Path(src).stat().st_mode & 0o777))
    case ["rm", *_, name]:
        container(name).unlink(missing_ok=True)
    case ["exec", "-i", "--user", _, "--workdir", _, *rest]:
        env = {"PATH": os.environ["PATH"]}
        while rest[0].startswith("--env="):
            key, _, value = rest.pop(0).removeprefix("--env=").partition("=")
            env[key] = value
        name, command, *command_args = rest
        env["FAKE_EGRESS"] = json.loads(container(name).read_text())["socket_dir"] + "/egress.sock"
        os.execvpe(command, [command, *command_args], env)
    case _:
        sys.exit(f"fake podman: unexpected {args}")
