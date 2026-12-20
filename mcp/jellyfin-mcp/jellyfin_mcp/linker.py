import json
import shlex
import subprocess
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Literal

from jellyfin_mcp.client import JellyfinError
from jellyfin_mcp.library import Library, MusicLibrary

Action = Literal["link", "unlink"]
Run = Callable[[list[str], str], subprocess.CompletedProcess]


def _run(command: list[str], request: str) -> subprocess.CompletedProcess:
    return subprocess.run(command, input=request, capture_output=True, text=True, timeout=120)


class Linker:
    """Links the friend's album folders into my library on the media host, with a
    command (e.g. ssh to a forced command) that reads one JSON request on stdin and
    prints one JSON result."""

    def __init__(self, library: MusicLibrary, command: str, run: Run = _run):
        self.library = library
        self.command = shlex.split(command)
        self.run = run

    def album(self, action: Action, album_id: str) -> dict:
        if not self.command:
            raise JellyfinError(
                "JELLYFIN_LINK_COMMAND is not set in the jellyfin-mcp server's environment"
            )
        item = self.library.item(album_id)
        if item.get("Type") != "MusicAlbum":
            raise JellyfinError(f"{album_id} is a {item.get('Type')}, not an album")
        if action == "link" and (copy := self.library.my_copy(item)):
            raise JellyfinError(
                f"{item['Name']} ({album_id}) is already in the user's library as "
                f"{copy['Name']} ({copy['Id']}); use that one instead of linking"
            )
        source, folder = self._friends_folder(item)
        target = self._my_folder()
        request = json.dumps({"action": action, "from": source, "to": target, "album": folder})
        try:
            done = self.run(self.command, request)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise JellyfinError(f"the link command failed: {type(e).__name__}: {e}") from e
        try:
            result = json.loads(done.stdout)
        except ValueError:
            result = None
        if done.returncode != 0 or not isinstance(result, dict):
            raise JellyfinError(
                f"{action} of {folder} from {source} into {target} failed (exit "
                f"{done.returncode}): {(done.stdout or done.stderr).strip()[:500]}"
            )
        return result

    def _friends_folder(self, item: dict) -> tuple[str, str]:
        """The library folder and album folder names link-cli knows the album by: the
        album must be a folder right under one of the friend's library folders."""
        path = PurePosixPath(item.get("Path") or "")
        for library in self.library.libraries:
            if library.owner != "theirs":
                continue
            for location in library.locations:
                root = PurePosixPath(location)
                if path.parent == root:
                    return root.name, path.name
        raise JellyfinError(
            f"{item['Name']} ({item['Id']}) is not an album folder right under one of the "
            f"friend's library folders (its path is {path}); only those can be linked"
        )

    def _my_folder(self) -> str:
        mine: list[Library] = [lib for lib in self.library.libraries if lib.owner == "mine"]
        locations = [location for lib in mine for location in lib.locations]
        if not locations:
            raise JellyfinError("my library has no folders to link into")
        return PurePosixPath(locations[0]).name
