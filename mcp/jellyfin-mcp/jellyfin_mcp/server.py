from mcp.server.mcpserver import MCPServer

from jellyfin_mcp import tracing
from jellyfin_mcp.client import JellyfinClient
from jellyfin_mcp.config import load_config
from jellyfin_mcp.library import AlbumSort, MusicLibrary, Owner, TrackSort
from jellyfin_mcp.linker import Action, Linker
from jellyfin_mcp.serve import serve

mcp = MCPServer(
    "jellyfin-mcp",
    instructions=(
        "The user's music in Jellyfin, and their friend's library on the same server. "
        "Every album and track says whose it is: owner 'mine' (the user's) or 'theirs' "
        "(the friend's); pass owner to search one side only. Favorites and play counts "
        "are the user's own. Find music with search_albums and search_tracks, and read "
        "an album's tracks with get_album; page through results with offset. "
        "Playlists: list_playlists, get_playlist, create_playlist, add_to_playlist, "
        "remove_from_playlist; they take album or track ids from the searches. Tags are "
        "Jellyfin tags on albums and tracks: list_tags to see which exist, update_tags "
        "to add or remove them, and the searches' tags filter to find music by tag. "
        "Only the user's own music (owner 'mine') can go in playlists or be tagged; the "
        "friend's albums must be linked into it first, with link_album, which also "
        "starts a scan; the linked copy is then a new album of the user's, with its own "
        "id. To recommend the friend's albums, search with not_in_my_library so you "
        "don't suggest ones the user already has. unlink_album undoes a link. After files are added to a library some other "
        "way, scan_library makes Jellyfin pick them up. "
        "If a call fails, tell the user; never list music you didn't get from these tools."
    ),
)

_context: tuple[MusicLibrary, Linker] | None = None


def _get_context() -> tuple[MusicLibrary, Linker]:
    global _context
    if _context is None:
        config = load_config()
        library = MusicLibrary.connect(JellyfinClient(config.url, config.api_key), config)
        _context = library, Linker(library, config.link_command)
    return _context


def _get_library() -> MusicLibrary:
    return _get_context()[0]


@mcp.tool()
def search_albums(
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
    """Search albums. Every filter is optional and they combine: text in the album's
    name, artist by exact name, owner ('mine' or 'theirs'), favorites_only, and tags or
    genres (an album with any of them). not_in_my_library keeps only the friend's
    albums the user doesn't already have, linked or otherwise: use it to recommend
    albums to link. sort is name, date_added (newest first), year
    (newest first) or random. offset skips that many matches, to page through them;
    random ignores it and draws evenly from all matches. Returns how many matched and
    up to limit albums, each with
    its owner, in_my_library (for the friend's: whether the user has the same album,
    by MusicBrainz release group or artist and name), MusicBrainz IDs, whether it's a
    favorite, play_count (its tracks' plays summed), last_played, tags and genres."""
    return _get_library().search_albums(
        text=text,
        artist=artist,
        owner=owner,
        favorites_only=favorites_only,
        tags=tags,
        genres=genres,
        sort=sort,
        limit=limit,
        offset=offset,
        not_in_my_library=not_in_my_library,
    )


@mcp.tool()
def search_tracks(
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
    """Search tracks, with the same filters as search_albums plus album_id. sort is
    name, play_count (most played first), last_played (most recent first), date_added
    (newest first) or random, with offset as in search_albums. Returns how many matched
    and up to limit tracks, each with
    its album, owner, MusicBrainz IDs, favorite, play_count, last_played, tags and
    genres."""
    return _get_library().search_tracks(
        text=text,
        artist=artist,
        album_id=album_id,
        owner=owner,
        favorites_only=favorites_only,
        tags=tags,
        genres=genres,
        sort=sort,
        limit=limit,
        offset=offset,
    )


@mcp.tool()
def get_album(album_id: str) -> dict:
    """An album by id, as search_albums gives it, with its tracks in order."""
    return _get_library().get_album(album_id)


@mcp.tool()
def list_playlists() -> list[dict]:
    """The user's playlists, with their ids and track counts."""
    return _get_library().list_playlists()


@mcp.tool()
def get_playlist(playlist_id: str) -> dict:
    """A playlist's name and its tracks in order."""
    return _get_library().get_playlist(playlist_id)


@mcp.tool()
def create_playlist(name: str, item_ids: list[str] | None = None) -> dict:
    """Create a playlist owned by the user, with these tracks or albums (an album adds
    all its tracks), all of them the user's own (owner 'mine'). Returns the playlist
    with its tracks."""
    return _get_library().create_playlist(name, item_ids or [])


@mcp.tool()
def add_to_playlist(playlist_id: str, item_ids: list[str]) -> dict:
    """Append tracks or albums (an album adds all its tracks) to a playlist, all of them
    the user's own (owner 'mine'). Returns the playlist with its tracks."""
    return _get_library().add_to_playlist(playlist_id, item_ids)


@mcp.tool()
def remove_from_playlist(playlist_id: str, item_ids: list[str]) -> dict:
    """Remove tracks from a playlist by track id; a track that is in it more than once
    is removed every time. Returns the playlist with its tracks."""
    return _get_library().remove_from_playlist(playlist_id, item_ids)


@mcp.tool()
def list_tags(owner: Owner | None = None) -> list[str]:
    """Every tag on albums or tracks, in both libraries or the owner's."""
    return _get_library().list_tags(owner)


@mcp.tool()
def update_tags(
    item_ids: list[str], add: list[str] | None = None, remove: list[str] | None = None
) -> list[dict]:
    """Add and remove tags on albums or tracks by id, all of them the user's own (owner
    'mine'). Tags match without regard to case. Tagging an album doesn't tag its tracks.
    Returns each item's tags after the change."""
    return _get_library().update_tags(item_ids, add or [], remove or [])


@mcp.tool()
def scan_library() -> str:
    """Start a scan of every Jellyfin library, so files added since show up. It runs in
    the background and takes from seconds to minutes."""
    _get_library().scan()
    return "Library scan started."


def _link(action: Action, album_id: str) -> dict:
    library, linker = _get_context()
    result = linker.album(action, album_id)
    if result.get("changed"):
        library.scan()
        result = {**result, "scan_started": True}
    return result


@mcp.tool()
def link_album(album_id: str) -> dict:
    """Link one of the friend's albums (owner 'theirs', an id from search_albums) into
    the user's library, then start a library scan so it shows up as the user's own,
    under a new id. Fails if the user already has the album (in_my_library), linked or
    otherwise, naming their copy; or on a conflict, e.g. the user already has a real
    folder of the same name. Returns the linker's result."""
    return _link("link", album_id)


@mcp.tool()
def unlink_album(album_id: str) -> dict:
    """Remove the link to one of the friend's albums (owner 'theirs', the id of their
    copy, not the user's linked one) from the user's library, then start a library
    scan. The friend's files are untouched. Returns the linker's result."""
    return _link("unlink", album_id)


def main() -> None:
    tracing.setup(mcp)
    serve(mcp, load_config().token)


if __name__ == "__main__":
    main()
