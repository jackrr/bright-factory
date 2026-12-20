import json

import httpx
import pytest

from jellyfin_mcp.client import JellyfinClient, JellyfinError
from jellyfin_mcp.config import Config
from jellyfin_mcp.library import MusicLibrary, musicbrainz

USERS = [{"Name": "admin", "Id": "user-admin"}, {"Name": "Jack", "Id": "user-jack"}]
FOLDERS = [
    {"Name": "Music", "ItemId": "lib-mine", "Locations": ["/srv/music/jack"]},
    {"Name": "Sam's Music", "ItemId": "lib-theirs", "Locations": ["/srv/music/sam"]},
    {"Name": "Movies", "ItemId": "lib-movies", "Locations": ["/srv/movies"]},
]
CONFIG = Config(
    url="http://jellyfin:8096",
    api_key="key",
    user="jack",
    my_libraries=("Music",),
    friend_libraries=("sam's music",),
)


class FakeJellyfin:
    """Jellyfin's REST API: routes maps (method, path) to a handler of the request."""

    def __init__(self, routes: dict):
        self.routes = {
            ("GET", "/Users"): lambda r: USERS,
            ("GET", "/Library/VirtualFolders"): lambda r: FOLDERS,
            **routes,
        }
        self.requests: list[httpx.Request] = []

    def client(self) -> JellyfinClient:
        return JellyfinClient(
            "http://jellyfin:8096", "key", http_client=httpx.Client(transport=httpx.MockTransport(self._handle))
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == 'MediaBrowser Token="key"'
        self.requests.append(request)
        handler = self.routes.get((request.method, request.url.path))
        if handler is None:
            return httpx.Response(404, text="not found")
        body = handler(request)
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(204) if body is None else httpx.Response(200, json=body)

    def sent(self, method: str, path: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and r.url.path == path]


def album(id: str, name: str, path: str, **fields) -> dict:
    return {
        "Id": id,
        "Name": name,
        "Type": "MusicAlbum",
        "Path": path,
        "AlbumArtists": [{"Name": "Broadcast", "Id": "artist-1"}],
        "ProductionYear": 2003,
        "ChildCount": 2,
        "ProviderIds": {"MusicBrainzReleaseGroup": "rg-1", "MusicBrainzAlbum": "rel-1", "Imdb": "x"},
        "UserData": {"IsFavorite": False, "PlayCount": 0},
        **fields,
    }


def track(id: str, album_id: str, path: str, plays: int = 0, last: str | None = None, **fields) -> dict:
    return {
        "Id": id,
        "Name": f"Track {id}",
        "Type": "Audio",
        "Path": path,
        "Album": "Ha Ha Sound",
        "AlbumId": album_id,
        "Artists": ["Broadcast"],
        "IndexNumber": 1,
        "RunTimeTicks": 1_800_000_000,
        "UserData": {"IsFavorite": False, "PlayCount": plays, "LastPlayedDate": last},
        **fields,
    }


def connect(routes: dict) -> tuple[MusicLibrary, FakeJellyfin]:
    fake = FakeJellyfin(routes)
    return MusicLibrary.connect(fake.client(), CONFIG), fake


def test_connect_finds_the_user_and_the_configured_libraries():
    library, _ = connect({})

    assert library.user_id == "user-jack"
    assert [(lib.id, lib.owner) for lib in library.libraries] == [
        ("lib-mine", "mine"),
        ("lib-theirs", "theirs"),
    ]


def test_connect_names_the_libraries_when_one_is_missing():
    fake = FakeJellyfin({})
    config = Config("http://jellyfin:8096", "key", "jack", ("Muzak",), ())

    with pytest.raises(JellyfinError, match="no Jellyfin library named Muzak; there are: Music, Sam's Music, Movies"):
        MusicLibrary.connect(fake.client(), config)


def test_missing_settings_are_reported():
    client = JellyfinClient("", "")

    with pytest.raises(JellyfinError, match="JELLYFIN_URL and JELLYFIN_API_KEY"):
        client.get("/Users")


def test_search_albums_merges_both_libraries_and_marks_whose_each_is():
    albums = {
        "lib-mine": [album("a-1", "Tender Buttons", "/srv/music/jack/Broadcast/Tender Buttons", SortName="tender buttons")],
        # Owner comes from the library searched, even when the path doesn't say.
        "lib-theirs": [album("a-2", "Ha Ha Sound", "/mnt/elsewhere/Ha Ha Sound", SortName="ha ha sound")],
    }

    def items(request):
        params = request.url.params
        if params.get("includeItemTypes") == "Audio":
            assert params["albumIds"] == "a-2|a-1"
            return {
                "Items": [
                    track("t-1", "a-1", "/srv/music/jack/x", plays=3, last="2026-12-01T10:00:00Z"),
                    track("t-2", "a-1", "/srv/music/jack/y", plays=2, last="2026-12-10T10:00:00Z"),
                ],
                "TotalRecordCount": 2,
            }
        assert params["includeItemTypes"] == "MusicAlbum"
        if "searchTerm" not in params:
            return {"Items": [], "TotalRecordCount": 0}
        assert params["tags"] == "dreamy|late night"
        assert params["searchTerm"] == "b"
        assert params["sortBy"] == "SortName"
        assert params["recursive"] == "true"
        assert (params["startIndex"], params["limit"]) == ("0", "25")
        found = albums[params["parentId"]]
        return {"Items": found, "TotalRecordCount": len(found)}

    library, fake = connect({("GET", "/Items"): items})

    result = library.search_albums(text="b", tags=["dreamy", "late night"])

    assert result["matching"] == 2
    [first, second] = result["albums"]
    assert (first["name"], first["owner"], first["play_count"], first["last_played"]) == (
        "Ha Ha Sound", "theirs", 0, None,
    )
    assert (second["name"], second["owner"], second["play_count"], second["last_played"]) == (
        "Tender Buttons", "mine", 5, "2026-12-10T10:00:00Z",
    )
    assert second["musicbrainz"] == {"release_group": "rg-1", "album": "rel-1"}
    assert second["artists"] == ["Broadcast"]
    assert all(r.url.params["userId"] == "user-jack" for r in fake.sent("GET", "/Items"))


MY_ALBUMS = [
    album("m-1", "Tender Buttons", "/srv/music/jack/Tender Buttons", ProviderIds={"MusicBrainzReleaseGroup": "rg-tb"}),
    # A linked copy whose metadata has no MusicBrainz IDs.
    album("m-2", "Ha Ha Sound", "/srv/music/jack/Ha Ha Sound", ProviderIds={}),
]
FRIENDS_ALBUMS = [
    album("f-1", "Tender Buttons (Deluxe)", "/srv/music/sam/TB", ProviderIds={"MusicBrainzReleaseGroup": "rg-tb"}, SortName="a"),
    album("f-2", "ha ha sound ", "/srv/music/sam/HHS", ProviderIds={"MusicBrainzReleaseGroup": "rg-hhs"}, SortName="b"),
    album("f-3", "The Noise Made by People", "/srv/music/sam/NMBP", ProviderIds={}, SortName="c"),
    album("f-4", "Work and Non Work", "/srv/music/sam/WNW", ProviderIds={}, SortName="d"),
]


def two_libraries(request):
    params = request.url.params
    if params.get("includeItemTypes") == "Audio":
        return {"Items": []}
    found = {"lib-mine": MY_ALBUMS, "lib-theirs": FRIENDS_ALBUMS}[params["parentId"]]
    return {"Items": found, "TotalRecordCount": len(found)}


def test_the_friends_albums_say_whether_i_have_them():
    library, _ = connect({("GET", "/Items"): two_libraries})

    result = library.search_albums(owner="theirs")

    assert [(a["id"], a["in_my_library"]) for a in result["albums"]] == [
        ("f-1", True),
        ("f-2", True),
        ("f-3", False),
        ("f-4", False),
    ]


def test_my_own_albums_are_in_my_library():
    library, fake = connect({("GET", "/Items"): two_libraries})

    result = library.search_albums(owner="mine")

    assert all(a["in_my_library"] for a in result["albums"])
    assert {r.url.params["parentId"] for r in fake.sent("GET", "/Items") if "parentId" in r.url.params} == {"lib-mine"}


def test_not_in_my_library_leaves_out_what_i_have_and_pages_what_is_left():
    library, fake = connect({("GET", "/Items"): two_libraries})

    result = library.search_albums(not_in_my_library=True, limit=1, offset=1)

    assert result["matching"] == 2
    assert [(a["id"], a["in_my_library"]) for a in result["albums"]] == [("f-4", False)]
    [search] = [r for r in fake.sent("GET", "/Items") if r.url.params.get("parentId") == "lib-theirs"]
    assert "limit" not in search.url.params


def test_get_album_of_the_friends_says_whether_i_have_it():
    library, _ = connect(
        {("GET", "/Items/f-2"): lambda r: FRIENDS_ALBUMS[1], ("GET", "/Items"): two_libraries}
    )

    assert library.get_album("f-2")["in_my_library"] is True


def test_search_with_an_owner_asks_only_that_owners_libraries():
    def items(request):
        return {"Items": [], "TotalRecordCount": 0}

    library, fake = connect({("GET", "/Items"): items})

    library.search_tracks(owner="mine", favorites_only=True, sort="play_count")

    [request] = fake.sent("GET", "/Items")
    assert request.url.params["parentId"] == "lib-mine"
    assert request.url.params["isFavorite"] == "true"
    assert request.url.params["sortBy"] == "PlayCount"
    assert request.url.params["sortOrder"] == "Descending"


def test_search_tracks_sorts_merged_results_by_play_count():
    tracks = {
        "lib-mine": [track("t-1", "a-1", "/srv/music/jack/a", plays=4), track("t-2", "a-1", "/srv/music/jack/b", plays=1)],
        "lib-theirs": [track("t-3", "a-2", "/srv/music/sam/c", plays=2)],
    }
    library, _ = connect(
        {("GET", "/Items"): lambda r: {"Items": tracks[r.url.params["parentId"]], "TotalRecordCount": 9}}
    )

    result = library.search_tracks(sort="play_count", limit=2)

    assert result["matching"] == 18
    assert [(t["id"], t["owner"], t["seconds"]) for t in result["tracks"]] == [
        ("t-1", "mine", 180),
        ("t-3", "theirs", 180),
    ]


def test_paging_a_merged_search_takes_the_page_from_the_merged_order():
    tracks = {
        "lib-mine": [track(f"m-{n}", "a-1", "/srv/music/jack/a", plays=p) for n, p in enumerate([9, 7, 5, 3])],
        "lib-theirs": [track(f"t-{n}", "a-2", "/srv/music/sam/b", plays=p) for n, p in enumerate([8, 6, 4])],
    }

    def items(request):
        params = request.url.params
        assert (params["startIndex"], params["limit"]) == ("0", "4")
        found = tracks[params["parentId"]][: int(params["limit"])]
        return {"Items": found, "TotalRecordCount": len(tracks[params["parentId"]])}

    library, _ = connect({("GET", "/Items"): items})

    result = library.search_tracks(sort="play_count", limit=2, offset=2)

    assert result["matching"] == 7
    assert [t["id"] for t in result["tracks"]] == ["m-1", "t-1"]


def test_paging_one_library_lets_jellyfin_skip():
    library, fake = connect({("GET", "/Items"): lambda r: {"Items": [], "TotalRecordCount": 0}})

    library.search_albums(owner="theirs", limit=10, offset=30)

    [request] = fake.sent("GET", "/Items")
    assert (request.url.params["startIndex"], request.url.params["limit"]) == ("30", "10")


def test_random_draws_evenly_across_libraries_of_different_sizes(monkeypatch):
    sizes = {"lib-mine": 5000, "lib-theirs": 50}
    paths = {"lib-mine": "/srv/music/jack/x", "lib-theirs": "/srv/music/sam/x"}

    def items(request):
        params = request.url.params
        if "albumIds" in params:
            return {"Items": []}
        library_id = params["parentId"]
        if params.get("sortBy") == "Random":
            n = int(params["limit"])
            return {"Items": [album(f"{library_id}-{i}", "A", paths[library_id]) for i in range(n)]}
        return {"Items": [], "TotalRecordCount": sizes[library_id]}

    # Indices past 5000 fall in the friend's library.
    monkeypatch.setattr("random.sample", lambda population, k: [0, 10, 4999, 5000][:k])
    library, fake = connect({("GET", "/Items"): items})

    result = library.search_albums(sort="random", limit=4)

    assert result["matching"] == 5050
    owners = sorted(a["owner"] for a in result["albums"])
    assert owners == ["mine", "mine", "mine", "theirs"]
    random_requests = [r for r in fake.sent("GET", "/Items") if r.url.params.get("sortBy") == "Random"]
    assert {r.url.params["parentId"]: r.url.params["limit"] for r in random_requests} == {
        "lib-mine": "3",
        "lib-theirs": "1",
    }


def test_symlinked_album_is_mine_and_unknown_paths_are_nobodys():
    library, _ = connect({})

    assert library.owner_of("/srv/music/jack/linked/Album/01.flac") == "mine"
    assert library.owner_of("/srv/music/jackson/01.flac") is None
    assert library.owner_of(None) is None


def test_get_album_lists_its_tracks_in_order():
    def items(request):
        assert request.url.params["parentId"] == "a-1"
        assert request.url.params["sortBy"] == "ParentIndexNumber,IndexNumber,SortName"
        return {"Items": [track("t-1", "a-1", "/srv/music/jack/a", plays=2)], "TotalRecordCount": 1}

    library, _ = connect(
        {
            ("GET", "/Items/a-1"): lambda r: album("a-1", "Tender Buttons", "/srv/music/jack/TB"),
            ("GET", "/Items"): items,
        }
    )

    result = library.get_album("a-1")

    assert result["owner"] == "mine"
    assert result["play_count"] == 2
    assert [t["id"] for t in result["tracks"]] == ["t-1"]


def test_get_album_refuses_other_items():
    library, _ = connect({("GET", "/Items/t-1"): lambda r: track("t-1", "a-1", "/srv/music/jack/a")})

    with pytest.raises(JellyfinError, match="t-1 is a Audio, not an album"):
        library.get_album("t-1")


def test_item_falls_back_to_the_api_key_when_the_user_cant_see_it():
    def get(request):
        if "userId" in request.url.params:
            return httpx.Response(404, text="not found")
        return httpx.Response(400, text="Error processing request.")

    def query(request):
        assert "userId" not in request.url.params
        found = [album("a-2", "Ha Ha Sound", "/srv/music/sam/HHS")]
        items = found if request.url.params["ids"] == "a-2" else []
        assert "Path" in request.url.params["fields"].split(",")
        return {"Items": items, "TotalRecordCount": len(items)}

    library, _ = connect({("GET", "/Items/a-2"): get, ("GET", "/Items"): query})

    assert library.item("a-2")["Path"] == "/srv/music/sam/HHS"


def test_a_missing_item_is_still_reported():
    library, _ = connect({("GET", "/Items"): lambda r: {"Items": [], "TotalRecordCount": 0}})

    with pytest.raises(JellyfinError, match="no Jellyfin item a-9: Jellyfin answered 404"):
        library.item("a-9")


def playlist_routes(entries: list[dict]) -> dict:
    return {
        ("GET", "/Items/pl-1"): lambda r: {"Id": "pl-1", "Name": "Morning", "Type": "Playlist"},
        ("GET", "/Playlists/pl-1/Items"): lambda r: {"Items": entries, "TotalRecordCount": len(entries)},
    }


def test_create_playlist_is_the_users_audio_playlist():
    def create(request):
        assert json.loads(request.content) == {
            "Name": "Morning",
            "Ids": ["a-1"],
            "UserId": "user-jack",
            "MediaType": "Audio",
        }
        return {"Id": "pl-1"}

    library, _ = connect(
        {
            ("POST", "/Playlists"): create,
            ("GET", "/Items/a-1"): lambda r: album("a-1", "Tender Buttons", "/srv/music/jack/TB"),
            **playlist_routes([]),
        }
    )

    assert library.create_playlist("Morning", ["a-1"]) == {"id": "pl-1", "name": "Morning", "tracks": []}


def test_add_to_playlist_sends_comma_separated_ids():
    library, fake = connect(
        {
            ("POST", "/Playlists/pl-1/Items"): lambda r: None,
            ("GET", "/Items/t-1"): lambda r: track("t-1", "a-1", "/srv/music/jack/a"),
            ("GET", "/Items/a-2"): lambda r: album("a-2", "Ha Ha Sound", "/srv/music/jack/linked/HHS"),
            **playlist_routes([]),
        }
    )

    library.add_to_playlist("pl-1", ["t-1", "a-2"])

    [request] = fake.sent("POST", "/Playlists/pl-1/Items")
    assert request.url.params["ids"] == "t-1,a-2"
    assert request.url.params["userId"] == "user-jack"


def test_remove_from_playlist_removes_every_entry_of_the_tracks():
    entries = [
        track("t-1", "a-1", "/srv/music/jack/a", PlaylistItemId="e-1"),
        track("t-2", "a-1", "/srv/music/jack/b", PlaylistItemId="e-2"),
        track("t-1", "a-1", "/srv/music/jack/a", PlaylistItemId="e-3"),
    ]
    library, fake = connect({("DELETE", "/Playlists/pl-1/Items"): lambda r: None, **playlist_routes(entries)})

    library.remove_from_playlist("pl-1", ["t-1"])

    [request] = fake.sent("DELETE", "/Playlists/pl-1/Items")
    assert request.url.params["entryIds"] == "e-1,e-3"


def test_playlists_take_only_my_music():
    library, fake = connect(
        {
            ("GET", "/Items/t-1"): lambda r: track("t-1", "a-1", "/srv/music/jack/a"),
            ("GET", "/Items/a-2"): lambda r: album("a-2", "Ha Ha Sound", "/srv/music/sam/HHS"),
            **playlist_routes([]),
        }
    )

    with pytest.raises(JellyfinError, match=r"not in the user's library \(owner 'mine'\): Ha Ha Sound \(a-2\)"):
        library.add_to_playlist("pl-1", ["t-1", "a-2"])
    with pytest.raises(JellyfinError, match="Ha Ha Sound"):
        library.create_playlist("Morning", ["a-2"])
    assert not fake.sent("POST", "/Playlists/pl-1/Items")
    assert not fake.sent("POST", "/Playlists")


def test_adding_or_removing_nothing_changes_nothing():
    library, fake = connect(playlist_routes([track("t-1", "a-1", "/srv/music/jack/a", PlaylistItemId="e-1")]))

    assert [t["id"] for t in library.add_to_playlist("pl-1", [])["tracks"]] == ["t-1"]
    assert [t["id"] for t in library.remove_from_playlist("pl-1", [])["tracks"]] == ["t-1"]
    assert not [r for r in fake.requests if r.method != "GET"]


def test_remove_from_playlist_refuses_tracks_not_in_it():
    library, fake = connect(playlist_routes([track("t-1", "a-1", "/x", PlaylistItemId="e-1")]))

    with pytest.raises(JellyfinError, match="not in playlist pl-1: t-9"):
        library.remove_from_playlist("pl-1", ["t-1", "t-9"])
    assert not fake.sent("DELETE", "/Playlists/pl-1/Items")


def test_update_tags_posts_the_whole_item_back_with_its_new_tags():
    item = album("a-1", "Tender Buttons", "/srv/music/jack/TB", Tags=["Dreamy", "old"], Genres=["Pop"])
    library, fake = connect(
        {("GET", "/Items/a-1"): lambda r: item, ("POST", "/Items/a-1"): lambda r: None}
    )

    [result] = library.update_tags(["a-1"], add=["dreamy", "winter"], remove=["OLD"])

    assert result == {"id": "a-1", "name": "Tender Buttons", "type": "MusicAlbum", "tags": ["Dreamy", "winter"]}
    [request] = fake.sent("POST", "/Items/a-1")
    assert json.loads(request.content) == {**item, "Tags": ["Dreamy", "winter"]}


def test_update_tags_refuses_the_friends_music_and_changes_nothing():
    mine = album("a-1", "Tender Buttons", "/srv/music/jack/TB", Tags=[])
    theirs = album("a-2", "Ha Ha Sound", "/srv/music/sam/HHS", Tags=[])
    library, fake = connect({("GET", "/Items/a-1"): lambda r: mine, ("GET", "/Items/a-2"): lambda r: theirs})

    with pytest.raises(JellyfinError, match="Ha Ha Sound"):
        library.update_tags(["a-1", "a-2"], add=["dreamy"], remove=[])
    assert not [r for r in fake.requests if r.method == "POST"]


def test_update_tags_leaves_unchanged_items_alone():
    item = album("a-1", "Tender Buttons", "/srv/music/jack/TB", Tags=["dreamy"])
    library, fake = connect({("GET", "/Items/a-1"): lambda r: item})

    library.update_tags(["a-1"], add=["Dreamy"], remove=[])

    assert not fake.sent("POST", "/Items/a-1")


def test_list_tags_unions_the_libraries_ignoring_case():
    tags = {"lib-mine": ["winter", "Dreamy"], "lib-theirs": ["dreamy", "Autumn"]}

    def filters(request):
        assert request.url.params["includeItemTypes"] == "MusicAlbum,Audio"
        return {"Tags": tags[request.url.params["parentId"]]}

    library, _ = connect({("GET", "/Items/Filters"): filters})

    assert library.list_tags() == ["Autumn", "Dreamy", "winter"]
    assert library.list_tags(owner="theirs") == ["Autumn", "dreamy"]


def test_scan_starts_a_library_refresh():
    library, fake = connect({("POST", "/Library/Refresh"): lambda r: None})

    library.scan()

    assert fake.sent("POST", "/Library/Refresh")


def test_errors_say_what_jellyfin_answered():
    library, _ = connect({})

    with pytest.raises(JellyfinError, match="no Jellyfin item nope: Jellyfin answered 404"):
        library.item("nope")


def test_musicbrainz_ids_are_named_by_what_they_identify():
    assert musicbrainz(
        {"MusicBrainzAlbumArtist": "aa", "MusicBrainzTrack": "t", "MusicBrainzArtist": "", "Tmdb": "1"}
    ) == {"album_artist": "aa", "track": "t"}
