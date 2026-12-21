---
name: listening-inbox
description: Jack's listening inbox, the music he means to listen to, kept as Linear issues. Use when he asks to add something to listen to, passes on a music rec, asks what's in his inbox or queue, or says he's listened to something.
---

# Listening inbox

The inbox is the open issues in the Linear project **Music & Media** whose title starts with
`Listen:`. Linear is its only store: read and change it with the `linear-triage` tools.

## Adding an item

1. **Dedupe.** Search the inbox with `linear-triage_search_todos`, `project` `Music & Media` and
   `text` the artist or title. For an album, also check Jack's own library with
   `jellyfin-mcp_search_albums`, `owner` `mine` and `text` or `artist`. If either has it, tell
   Jack which and file nothing.
2. **File** it with `linear-triage_add_todo`, `project` `Music & Media`, size and priority unset:
   - `title`: `Listen: <artist> – <album>`, or `Listen: <title>` for a track, a mix or an artist.
   - `description`: who recommended it, if Jack said; the link, if Jack gave one, copied exactly;
     the MusicBrainz ID, if a Jellyfin result carries one. Leave out what you don't have: an item
     with no link is complete.
3. **Done** when the issue exists: reply with its identifier and title.

## Reading the inbox

`linear-triage_search_todos` with `project` `Music & Media` and `text` `Listen:`, sorted by
`created` for oldest first. List titles with identifiers.

## Listened

When Jack has listened to an item, `linear-triage_complete_todo` it. Save what he thought of it
to memory, as a taste.
