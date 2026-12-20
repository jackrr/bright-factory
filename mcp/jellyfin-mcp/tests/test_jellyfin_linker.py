import json
import subprocess

import pytest

from jellyfin_mcp.client import JellyfinError
from jellyfin_mcp.library import Library, MusicLibrary
from jellyfin_mcp.linker import Linker

LIBRARIES = [
    Library("lib-mine", "Music", "mine", ("/media/music",)),
    Library("lib-theirs", "Friend's Music", "theirs", ("/media/friend-music",)),
]


class FakeLibrary(MusicLibrary):
    def __init__(self, items: dict, copies: dict | None = None):
        super().__init__(client=None, user_id="user-jack", libraries=LIBRARIES)
        self.items = items
        self.copies = copies or {}

    def item(self, item_id: str) -> dict:
        return self.items[item_id]

    def my_copy(self, album: dict, mine: dict | None = None) -> dict | None:
        return self.copies.get(album["Id"])


def album(id: str, path: str) -> dict:
    return {"Id": id, "Name": path.rsplit("/", 1)[-1], "Type": "MusicAlbum", "Path": path}


def linker(items: dict, exit_code: int = 0, stdout: str = '{"changed": true}', copies: dict | None = None):
    calls = []

    def run(command, request):
        calls.append((command, json.loads(request)))
        return subprocess.CompletedProcess(command, exit_code, stdout=stdout, stderr="")

    return Linker(FakeLibrary(items, copies), "ssh -i /run/keys/agent-linker media-host", run), calls


def test_link_sends_the_library_and_album_folder_names():
    items = {"a-1": album("a-1", "/media/friend-music/Lali Puna - Tridecoder")}
    link, calls = linker(items)

    assert link.album("link", "a-1") == {"changed": True}
    assert calls == [
        (
            ["ssh", "-i", "/run/keys/agent-linker", "media-host"],
            {"action": "link", "from": "friend-music", "to": "music", "album": "Lali Puna - Tridecoder"},
        )
    ]


def test_only_the_friends_albums_can_be_linked():
    items = {"a-1": album("a-1", "/media/music/Tender Buttons")}
    link, calls = linker(items)

    with pytest.raises(JellyfinError, match="not an album folder right under one of the friend's"):
        link.album("link", "a-1")
    assert not calls


def test_nested_album_folders_cannot_be_linked():
    items = {"a-1": album("a-1", "/media/friend-music/Broadcast/Ha Ha Sound")}
    link, calls = linker(items)

    with pytest.raises(JellyfinError, match="its path is /media/friend-music/Broadcast/Ha Ha Sound"):
        link.album("link", "a-1")
    assert not calls


def test_a_conflict_is_reported_with_the_linkers_answer():
    items = {"a-1": album("a-1", "/media/friend-music/CD1")}
    link, _ = linker(items, exit_code=1, stdout='{"ok": false, "error": "conflict"}')

    with pytest.raises(JellyfinError, match=r'link of CD1 from friend-music into music failed \(exit 1\): \{"ok": false'):
        link.album("link", "a-1")


def test_tracks_cannot_be_linked():
    link, _ = linker({"t-1": {"Id": "t-1", "Name": "x", "Type": "Audio", "Path": "/x"}})

    with pytest.raises(JellyfinError, match="t-1 is a Audio, not an album"):
        link.album("link", "t-1")


def test_an_album_i_already_have_is_not_linked_but_can_be_unlinked():
    items = {"a-1": album("a-1", "/media/friend-music/Tridecoder")}
    copies = {"a-1": album("m-1", "/media/music/Tridecoder")}
    link, calls = linker(items, copies=copies)

    with pytest.raises(JellyfinError, match=r"already in the user's library as Tridecoder \(m-1\)"):
        link.album("link", "a-1")
    assert not calls

    link.album("unlink", "a-1")
    assert [request["action"] for _, request in calls] == ["unlink"]


def test_linking_needs_a_command():
    link = Linker(FakeLibrary({}), "")

    with pytest.raises(JellyfinError, match="JELLYFIN_LINK_COMMAND is not set"):
        link.album("link", "a-1")
