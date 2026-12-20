import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from jellyfin_mcp.client import JellyfinClient, JellyfinError
from jellyfin_mcp.config import Config

Owner = Literal["mine", "theirs"]
AlbumSort = Literal["name", "date_added", "year", "random"]
TrackSort = Literal["name", "play_count", "last_played", "date_added", "random"]

ITEM_FIELDS = ["Path", "ProviderIds", "Tags", "Genres", "DateCreated", "SortName", "ChildCount"]


@dataclass(frozen=True)
class _Sort:
    by: str
    order: str
    key: Callable[[dict], Any]
    reverse: bool


SORTS = {
    "name": _Sort("SortName", "Ascending", lambda i: (i.get("SortName") or i["Name"]).lower(), False),
    "date_added": _Sort("DateCreated", "Descending", lambda i: i.get("DateCreated") or "", True),
    "year": _Sort("ProductionYear", "Descending", lambda i: i.get("ProductionYear") or 0, True),
    "play_count": _Sort("PlayCount", "Descending", lambda i: _user_data(i).get("PlayCount") or 0, True),
    "last_played": _Sort(
        "DatePlayed", "Descending", lambda i: _user_data(i).get("LastPlayedDate") or "", True
    ),
}


@dataclass(frozen=True)
class Library:
    """One of Jellyfin's libraries (virtual folders), and whose music it holds."""

    id: str
    name: str
    owner: Owner
    locations: tuple[str, ...]


class MusicLibrary:
    """The user's view of the Jellyfin music libraries named in the config: their
    favorites, play counts and playlists, and which library each item belongs to."""

    def __init__(self, client: JellyfinClient, user_id: str, libraries: list[Library]):
        self.client = client
        self.user_id = user_id
        self.libraries = libraries

    @classmethod
    def connect(cls, client: JellyfinClient, config: Config) -> "MusicLibrary":
        if not config.user:
            raise JellyfinError("JELLYFIN_USER is not set in the jellyfin-mcp server's environment")
        users = client.get("/Users")
        user = next((u for u in users if u["Name"].lower() == config.user.lower()), None)
        if user is None:
            raise JellyfinError(f"no Jellyfin user named {config.user}")
        folders = {f["Name"].lower(): f for f in client.get("/Library/VirtualFolders")}
        libraries = []
        for owner, names in (("mine", config.my_libraries), ("theirs", config.friend_libraries)):
            for name in names:
                folder = folders.get(name.lower())
                if folder is None:
                    known = ", ".join(f["Name"] for f in folders.values())
                    raise JellyfinError(f"no Jellyfin library named {name}; there are: {known}")
                libraries.append(
                    Library(folder["ItemId"], folder["Name"], owner, tuple(folder.get("Locations") or []))
                )
        return cls(client, user["Id"], libraries)

    def owner_of(self, path: str | None) -> Owner | None:
        """Whose library a file is in, by the library folders it sits under. A symlinked
        album counts as being where the link is."""
        if not path:
            return None
        best: tuple[int, Owner] | None = None
        for library in self.libraries:
            for location in library.locations:
                prefix = location.rstrip("/") + "/"
                if path.startswith(prefix) and (best is None or len(prefix) > best[0]):
                    best = (len(prefix), library.owner)
        return best[1] if best else None

    def _library_items(self, library: Library, **params: Any) -> dict:
        return self.client.get(
            "/Items",
            userId=self.user_id,
            parentId=library.id,
            recursive=True,
            fields=ITEM_FIELDS,
            enableUserData=True,
            enableImages=False,
            **params,
        )

    def _search(
        self,
        owner: Owner | None,
        sort: str,
        limit: int,
        offset: int,
        keep: Callable[[dict], bool] | None = None,
        **params: Any,
    ) -> tuple[int, list[tuple[Owner, dict]]]:
        """Items from each library of the owner (or all), merged in sort order, each
        with the owner of the library it came from. With keep, only the items it keeps:
        every match is fetched, then filtered, sorted and paged here."""
        libraries = [lib for lib in self.libraries if owner is None or lib.owner == owner]
        if not libraries:
            raise JellyfinError(f"no Jellyfin libraries are configured as {owner}")
        if keep is not None:
            kept = [
                (library.owner, item)
                for library in libraries
                for item in self._library_items(library, **params).get("Items") or []
                if keep(item)
            ]
            if sort == "random":
                random.shuffle(kept)
                return len(kept), kept[:limit]
            order = SORTS[sort]
            kept.sort(key=lambda pair: order.key(pair[1]), reverse=order.reverse)
            return len(kept), kept[offset : offset + limit]
        if sort == "random":
            return self._sample(libraries, limit, params)
        order = SORTS[sort]
        merged = len(libraries) > 1
        total = 0
        items: list[tuple[Owner, dict]] = []
        for library in libraries:
            # Page k of the merge is within the first offset + limit of every library.
            page = self._library_items(
                library,
                sortBy=order.by,
                sortOrder=order.order,
                startIndex=0 if merged else offset,
                limit=offset + limit if merged else limit,
                **params,
            )
            total += page.get("TotalRecordCount", 0)
            items.extend((library.owner, item) for item in page.get("Items") or [])
        if merged:
            items.sort(key=lambda pair: order.key(pair[1]), reverse=order.reverse)
            items = items[offset:]
        return total, items[:limit]

    def _sample(
        self, libraries: list[Library], limit: int, params: dict[str, Any]
    ) -> tuple[int, list[tuple[Owner, dict]]]:
        """limit items drawn evenly from all the libraries' matches, so a big library
        isn't outweighed by a small one."""
        counts = [
            self._library_items(library, limit=1, **params).get("TotalRecordCount", 0)
            for library in libraries
        ]
        total = sum(counts)
        draws = [0] * len(libraries)
        for index in random.sample(range(total), min(limit, total)):
            for i, count in enumerate(counts):
                if index < count:
                    draws[i] += 1
                    break
                index -= count
        items: list[tuple[Owner, dict]] = []
        for library, n in zip(libraries, draws):
            if n:
                page = self._library_items(library, sortBy="Random", limit=n, **params)
                items.extend((library.owner, item) for item in page.get("Items") or [])
        random.shuffle(items)
        return total, items

    def search_albums(
        self,
        text: str | None = None,
        artist: str | None = None,
        owner: Owner | None = None,
        favorites_only: bool = False,
        tags: list[str] | None = None,
        genres: list[str] | None = None,
        sort: AlbumSort = "name",
        limit: int = 25,
        offset: int = 0,
        not_in_my_library: bool = False,
    ) -> dict:
        mine: dict[tuple, dict] | None = None
        keep = None
        if not_in_my_library:
            if owner == "mine":
                return {"matching": 0, "albums": []}
            owner = "theirs"
            mine = self._my_albums()

            def keep(item: dict) -> bool:
                return self.my_copy(item, mine) is None

        total, albums = self._search(
            owner,
            sort,
            limit,
            offset,
            keep,
            includeItemTypes="MusicAlbum",
            searchTerm=text or None,
            artists=artist,
            isFavorite=True if favorites_only else None,
            tags=_pipe(tags),
            genres=_pipe(genres),
        )
        plays = self._album_plays([a["Id"] for _, a in albums])
        if mine is None and any(o == "theirs" for o, _ in albums):
            mine = self._my_albums()
        return {
            "matching": total,
            "albums": [
                self.album(
                    a, o, plays.get(a["Id"], []), o == "mine" or self.my_copy(a, mine or {}) is not None
                )
                for o, a in albums
            ],
        }

    def search_tracks(
        self,
        text: str | None = None,
        artist: str | None = None,
        album_id: str | None = None,
        owner: Owner | None = None,
        favorites_only: bool = False,
        tags: list[str] | None = None,
        genres: list[str] | None = None,
        sort: TrackSort = "name",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        total, tracks = self._search(
            owner,
            sort,
            limit,
            offset,
            includeItemTypes="Audio",
            searchTerm=text or None,
            artists=artist,
            albumIds=album_id,
            isFavorite=True if favorites_only else None,
            tags=_pipe(tags),
            genres=_pipe(genres),
        )
        return {"matching": total, "tracks": [self.track(t, owner) for owner, t in tracks]}

    def _album_plays(self, album_ids: list[str]) -> dict[str, list[dict]]:
        """The user data of each album's tracks: Jellyfin keeps plays per track."""
        if not album_ids:
            return {}
        page = self.client.get(
            "/Items",
            userId=self.user_id,
            albumIds="|".join(album_ids),
            includeItemTypes="Audio",
            recursive=True,
            enableUserData=True,
            enableImages=False,
        )
        plays: dict[str, list[dict]] = {}
        for track in page.get("Items") or []:
            plays.setdefault(track.get("AlbumId"), []).append(_user_data(track))
        return plays

    def get_album(self, album_id: str) -> dict:
        album = self.item(album_id)
        if album.get("Type") != "MusicAlbum":
            raise JellyfinError(f"{album_id} is a {album.get('Type')}, not an album")
        page = self.client.get(
            "/Items",
            userId=self.user_id,
            parentId=album_id,
            recursive=True,
            includeItemTypes="Audio",
            fields=ITEM_FIELDS,
            enableUserData=True,
            enableImages=False,
            sortBy=["ParentIndexNumber", "IndexNumber", "SortName"],
        )
        tracks = page.get("Items") or []
        owner = self.owner_of(album.get("Path"))
        return {
            **self.album(
                album,
                owner,
                [_user_data(t) for t in tracks],
                owner == "mine" or self.my_copy(album) is not None,
            ),
            "tracks": [self.track(t, owner) for t in tracks],
        }

    def _my_albums(self) -> dict[tuple, dict]:
        """Every album in my libraries, by each of its _album_keys."""
        index: dict[tuple, dict] = {}
        for library in self.libraries:
            if library.owner != "mine":
                continue
            for item in self._library_items(library, includeItemTypes="MusicAlbum").get("Items") or []:
                for key in _album_keys(item):
                    index.setdefault(key, item)
        return index

    def my_copy(self, album: dict, mine: dict[tuple, dict] | None = None) -> dict | None:
        """My album that is the same as this one, e.g. a linked copy of the friend's: same
        MusicBrainz release group, or same artist and name. mine is from _my_albums."""
        mine = self._my_albums() if mine is None else mine
        return next((mine[key] for key in _album_keys(album) if key in mine), None)

    def item(self, item_id: str) -> dict:
        try:
            try:
                return self.client.get(f"/Items/{item_id}", userId=self.user_id)
            except JellyfinError as e:
                # Jellyfin hides items in libraries the user can't open, e.g. the friend's;
                # the item query can still find them with the API key alone.
                if e.status != 404:
                    raise
                page = self.client.get("/Items", ids=item_id, fields=ITEM_FIELDS, enableImages=False)
                if not (items := page.get("Items")):
                    raise
                return items[0]
        except JellyfinError as e:
            raise JellyfinError(f"no Jellyfin item {item_id}: {e}", e.status) from e

    def album(
        self, item: dict, owner: Owner | None, track_plays: list[dict], in_my_library: bool
    ) -> dict:
        user_data = _user_data(item)
        played = [p["LastPlayedDate"] for p in track_plays if p.get("LastPlayedDate")]
        return {
            "id": item["Id"],
            "name": item["Name"],
            "artists": _artists(item),
            "year": item.get("ProductionYear"),
            "owner": owner,
            "in_my_library": in_my_library,
            "favorite": bool(user_data.get("IsFavorite")),
            "play_count": sum(p.get("PlayCount") or 0 for p in track_plays),
            "last_played": max(played) if played else None,
            "track_count": item.get("ChildCount"),
            "date_added": item.get("DateCreated"),
            "genres": item.get("Genres") or [],
            "tags": item.get("Tags") or [],
            "musicbrainz": musicbrainz(item.get("ProviderIds")),
        }

    def track(self, item: dict, owner: Owner | None) -> dict:
        user_data = _user_data(item)
        ticks = item.get("RunTimeTicks")
        return {
            "id": item["Id"],
            "name": item["Name"],
            "album": item.get("Album"),
            "album_id": item.get("AlbumId"),
            "artists": item.get("Artists") or [],
            "disc": item.get("ParentIndexNumber"),
            "number": item.get("IndexNumber"),
            "seconds": round(ticks / 10_000_000) if ticks else None,
            "owner": owner,
            "favorite": bool(user_data.get("IsFavorite")),
            "play_count": user_data.get("PlayCount") or 0,
            "last_played": user_data.get("LastPlayedDate"),
            "genres": item.get("Genres") or [],
            "tags": item.get("Tags") or [],
            "musicbrainz": musicbrainz(item.get("ProviderIds")),
        }

    def list_playlists(self) -> list[dict]:
        page = self.client.get(
            "/Items",
            userId=self.user_id,
            includeItemTypes="Playlist",
            recursive=True,
            fields=["ChildCount", "SortName"],
            enableImages=False,
            sortBy="SortName",
        )
        return [
            {"id": p["Id"], "name": p["Name"], "track_count": p.get("ChildCount")}
            for p in page.get("Items") or []
        ]

    def _entries(self, playlist_id: str) -> list[dict]:
        page = self.client.get(
            f"/Playlists/{playlist_id}/Items",
            userId=self.user_id,
            fields=ITEM_FIELDS,
            enableUserData=True,
            enableImages=False,
        )
        return page.get("Items") or []

    def get_playlist(self, playlist_id: str) -> dict:
        playlist = self.item(playlist_id)
        if playlist.get("Type") != "Playlist":
            raise JellyfinError(f"{playlist_id} is a {playlist.get('Type')}, not a playlist")
        return {
            "id": playlist["Id"],
            "name": playlist["Name"],
            "tracks": [self.track(t, self.owner_of(t.get("Path"))) for t in self._entries(playlist_id)],
        }

    def _mine(self, item_ids: list[str]) -> list[dict]:
        """The items, if every one is in my library: playlists and tags are only for
        music linked into it, never the friend's own copies."""
        items = [self.item(item_id) for item_id in item_ids]
        if others := [i for i in items if self.owner_of(i.get("Path")) != "mine"]:
            names = ", ".join(f"{i['Name']} ({i['Id']})" for i in others)
            raise JellyfinError(
                f"not in the user's library (owner 'mine'): {names}. Only music linked "
                "into it can go in playlists or be tagged."
            )
        return items

    def create_playlist(self, name: str, item_ids: list[str]) -> dict:
        self._mine(item_ids)
        created = self.client.request(
            "POST",
            "/Playlists",
            json={"Name": name, "Ids": item_ids, "UserId": self.user_id, "MediaType": "Audio"},
        )
        return self.get_playlist(created["Id"])

    def add_to_playlist(self, playlist_id: str, item_ids: list[str]) -> dict:
        if not item_ids:
            return self.get_playlist(playlist_id)
        self._mine(item_ids)
        self.client.request(
            "POST", f"/Playlists/{playlist_id}/Items", {"ids": item_ids, "userId": self.user_id}
        )
        return self.get_playlist(playlist_id)

    def remove_from_playlist(self, playlist_id: str, item_ids: list[str]) -> dict:
        if not item_ids:
            return self.get_playlist(playlist_id)
        entries = self._entries(playlist_id)
        present = {e["Id"] for e in entries}
        if missing := [i for i in item_ids if i not in present]:
            raise JellyfinError(f"not in playlist {playlist_id}: {', '.join(missing)}")
        wanted = set(item_ids)
        entry_ids = [e["PlaylistItemId"] for e in entries if e["Id"] in wanted]
        self.client.request("DELETE", f"/Playlists/{playlist_id}/Items", {"entryIds": entry_ids})
        return self.get_playlist(playlist_id)

    def list_tags(self, owner: Owner | None = None) -> list[str]:
        tags: dict[str, str] = {}
        for library in self.libraries:
            if owner is not None and library.owner != owner:
                continue
            filters = self.client.get(
                "/Items/Filters",
                userId=self.user_id,
                parentId=library.id,
                includeItemTypes=["MusicAlbum", "Audio"],
            )
            for tag in filters.get("Tags") or []:
                tags.setdefault(tag.lower(), tag)
        return sorted(tags.values(), key=str.lower)

    def update_tags(self, item_ids: list[str], add: list[str], remove: list[str]) -> list[dict]:
        removing = {t.lower() for t in remove}
        result = []
        for item in self._mine(item_ids):
            item_id = item["Id"]
            before = item.get("Tags") or []
            tags = [t for t in before if t.lower() not in removing]
            for tag in add:
                if tag.lower() not in {t.lower() for t in tags}:
                    tags.append(tag)
            if tags != before:
                # Jellyfin replaces the item's metadata with what is posted, so send it all back.
                self.client.request("POST", f"/Items/{item_id}", json={**item, "Tags": tags})
            result.append({"id": item_id, "name": item["Name"], "type": item.get("Type"), "tags": tags})
        return result

    def scan(self) -> None:
        self.client.request("POST", "/Library/Refresh")


def musicbrainz(provider_ids: dict | None) -> dict[str, str]:
    """MusicBrainz IDs by what they identify, e.g. MusicBrainzReleaseGroup -> release_group."""
    return {
        re.sub(r"(?<!^)(?=[A-Z])", "_", key.removeprefix("MusicBrainz")).lower(): value
        for key, value in (provider_ids or {}).items()
        if key.startswith("MusicBrainz") and value
    }


def _artists(item: dict) -> list[str]:
    return [a["Name"] for a in item.get("AlbumArtists") or []] or (
        [item["AlbumArtist"]] if item.get("AlbumArtist") else []
    )


def _album_keys(item: dict) -> list[tuple[str, ...]]:
    """What another copy of the album would share with it: its MusicBrainz release
    group, or an artist and its name, ignoring case."""
    name = item["Name"].strip().casefold()
    keys: list[tuple[str, ...]] = [("name", a.strip().casefold(), name) for a in _artists(item)]
    if release_group := (item.get("ProviderIds") or {}).get("MusicBrainzReleaseGroup"):
        keys.insert(0, ("release_group", release_group))
    return keys


def _user_data(item: dict) -> dict:
    return item.get("UserData") or {}


def _pipe(values: list[str] | None) -> str | None:
    return "|".join(values) if values else None
