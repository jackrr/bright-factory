# jellyfin-mcp

MCP server that gives agents my Jellyfin music library, and my friend's library on the same server.

## Tools

- `search_albums`: albums filtered by any mix of text in the name, artist, owner, favorites, tags and genres; sorted by name, date added, year or at random. `not_in_my_library` keeps only my friend's albums I don't already have (see below). Each album has its owner, `in_my_library`, MusicBrainz IDs, whether it's a favorite, `play_count` (its tracks' plays summed, since Jellyfin counts plays per track), `last_played`, tags and genres. `offset` pages through the matches. `random` draws evenly from every match across the libraries searched, so a small library isn't over-sampled.
- `search_tracks`: the same for tracks, plus `album_id`, and sorts by play count and last played.
- `get_album`: an album with its tracks in order.
- `list_playlists`, `get_playlist`: my playlists, and one with its tracks.
- `create_playlist`, `add_to_playlist`: take track or album IDs, mine only; an album adds all its tracks.
- `remove_from_playlist`: by track ID, every time the track is in the playlist.
- `list_tags`, `update_tags`: Jellyfin tags on albums and tracks. `update_tags` adds and removes them on my music only, matching without regard to case.
- `link_album`, `unlink_album`: link one of my friend's albums into my library, or remove the link, and start a scan. They take the ID of the friend's album.
- `scan_library`: starts a scan of every library, so files added since show up.

## Mine and theirs

Each album and track has an `owner`: `mine` if it's in one of `JELLYFIN_MY_LIBRARIES`, `theirs` if in one of `JELLYFIN_FRIEND_LIBRARIES`. Search results take it from the library they were found in; single items (`get_album`, playlist tracks, tagging) from which library folder the file is under. The searches and `list_tags` take `owner` to look in one side only, and only ever look in the configured libraries. Favorites, play counts and playlists are those of `JELLYFIN_USER`.

Playlists and tags are for my music only. To use one of my friend's albums, `link_album` it first: the linked folder is a symlink in my library, which Jellyfin scans as a separate album of mine with its own ID, so tagging it doesn't touch my friend's copy.

One of my friend's albums is `in_my_library` when one of my albums has the same MusicBrainz release group, or the same name and an artist in common, ignoring case. That covers albums I've linked and ones I have my own copy of. `link_album` refuses those and names my copy. Filtering with `not_in_my_library` happens in the server, not in Jellyfin, so that search fetches every match before paging.

## Linking

`link_album` runs `JELLYFIN_LINK_COMMAND`, a command that reads one JSON request (`{"action", "from", "to", "album"}`, action `link` or `unlink`) on stdin, makes or removes the symlink on the media host, and prints one JSON object, with `changed` true when it made a change; it exits 0 on success. For a remote media host this is typically ssh with a key restricted to a forced command. `from` is the name of the friend's library folder, `album` the album's folder in it, and `to` the name of my library's first folder: Jellyfin's library folders must have the same names as the linker's. Only an album whose folder sits right in a library folder can be linked. A real folder of the same name in my library is a conflict, which the linker refuses.

## Tags

Tags are kept in Jellyfin's database, not written to the files. Jellyfin's item update replaces an item's metadata with what is posted, so `update_tags` reads the whole item and posts it back with the new tags. A metadata refresh set to replace all metadata drops them, unless the library saves metadata to NFO files. Don't turn NFO saving on for my library: Jellyfin would write `album.nfo` into a linked album's folder, which is my friend's real folder.

## Configuration

- `JELLYFIN_URL` (required): e.g. `http://jellyfin.example:8096`.
- `JELLYFIN_API_KEY` (required): an API key from Dashboard → API Keys.
- `JELLYFIN_USER` (required): the Jellyfin user whose favorites, plays and playlists these are.
- `JELLYFIN_MY_LIBRARIES`: my music libraries by name, comma separated; default `Music`.
- `JELLYFIN_FRIEND_LIBRARIES`: the friend's music libraries by name, comma separated; default none.
- `JELLYFIN_LINK_COMMAND`: the command `link_album` runs, split like a shell command line, e.g. `ssh -i <key> -o BatchMode=yes <user>@<media host>`; without it linking is off.
- `MCP_TOKEN`: a bearer token every request must carry, when the server is reachable beyond its socket, e.g. through Tailscale Funnel for one user; without it any request that can open the socket gets through. A credential or an environment variable.

It serves MCP over HTTP at `/mcp`, stateless, on the unix socket systemd passes it (socket activation); the NixOS module's `services.bright-registry.mcp.<name>` runs it so. With `MCP_TOKEN` set, every request must carry `Authorization: Bearer <token>` or gets a 401. A secret variable can instead be a systemd credential of the same name, which it reads first. Tests run offline: `uv run pytest mcp/jellyfin-mcp`.
