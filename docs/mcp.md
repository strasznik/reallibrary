# AI clients (MCP)

RealLibrary can be an [MCP](https://modelcontextprotocol.io) server for an AI app you run yourself, such as Claude
Code, Codex CLI or LM Studio. The app then searches your library, sees what you read and, with a key that allows
changes, edits metadata, tags, lists and reading state for you, in a chat.

It is **off by default**. The app's own AI features (AI providers in Admin → Settings) do not need it and are not
affected by it.

> **Careful:** an AI connected through MCP can change metadata, tags, lists and reading state (with a key that
> allows changes). It reads text from your items and articles (titles, descriptions, file names, tags), which can
> contain instructions meant for it, and it sends what it reads to the AI service it uses. Every change is logged.
> Give a key "allow changes" only when you want the AI to edit, and watch what it does.

## Turn it on

1. An administrator switches on **Admin → Settings → AI - details → AI clients (MCP)** (setting `mcp_enabled`).
   While it is off, `/mcp` answers 404 and no key works.
2. Each user makes a key in **Account → AI clients (MCP)**: a name (the app it is for) and, if the AI may edit,
   **Allow changes**. The key is shown once, with the set-up text for Claude Code, Codex CLI and LM Studio on this
   instance's own address. A key can be revoked there at any time.

The endpoint is `http(s)://<your server>:<port>/mcp`, on the same port as the app. The key goes in the
`Authorization: Bearer <key>` header and nowhere else: no `?key=` in the address, no cookie, no user name and
password. Over plain `http://` the key travels unencrypted: use the app's HTTPS port, or keep it to your home network.

## Connect a client

Replace the address and the key with yours (Account shows them filled in).

**Claude Code**

```bash
claude mcp add --transport http reallibrary https://library.example:8443/mcp --header "Authorization: Bearer rc_mcp_..."
```

**Codex CLI** (the key is read from an environment variable, so it stays out of `config.toml`)

```bash
codex mcp add reallibrary --url https://library.example:8443/mcp --bearer-token-env-var REALLIBRARY_MCP_KEY
export REALLIBRARY_MCP_KEY=rc_mcp_...
```

**LM Studio** and other apps that read an `mcp.json` (in LM Studio: the Program tab, Install → Edit mcp.json)

```json
{
  "mcpServers": {
    "reallibrary": {
      "url": "https://library.example:8443/mcp",
      "headers": { "Authorization": "Bearer rc_mcp_..." }
    }
  }
}
```

A client that cannot send a header (some desktop apps that only offer a sign-in with OAuth or a cloud connector)
cannot connect: RealLibrary has no OAuth server.

## What the AI can do

Every tool sees what the key's user sees in the app: no switched-off library, nothing in the trash, no missing file,
a book's other formats only with their book. Answers come from the database only (like browsing), so a question never
wakes a library disk. Lists are capped (at most 50 entries per call, with `offset` for the next ones).

| Tool | What it does | Who |
|---|---|---|
| `search_items` | Finds items by words, kind, series, person, tag, years or reading state | every key |
| `get_item` | One item: metadata, tags, genres, people, series, file name and type, reading state, the user's lists, locked fields | every key |
| `list_series`, `get_series` | Series with counts; one series in reading order with its missing numbers and the next item to read | every key |
| `reading_status` | In progress, recently read, the next item of series in progress, the queue | every key |
| `library_overview` | The libraries with their counts, what the user has read | every key |
| `list_lists`, `get_list` | The read-later queue, favourites, reading statuses and the user's shelves | every key |
| `list_tags` | Tags (universes), genres or details by use | every key |
| `dump_overview` | What waits in the Dump and what the app proposes (read only) | administrators |
| `update_item` | Title, description, year, month, publisher, language, genres, people of one item | administrators, "allow changes" |
| `add_tags`, `remove_tags` | Tags on items | administrators, "allow changes" |
| `set_read`, `set_progress` | Read / unread, the page reached | "allow changes" (the user's own) |
| `update_queue`, `set_favorite`, `update_shelves` | The read-later queue (add, remove, move), favourites, shelves and reading statuses | "allow changes" (the user's own) |

What it never does: move, rename or delete a file, accept anything from the Dump, touch the trash, change settings,
users, keys, sessions or AI providers, start a job, or show a setting, a key or a path on the disk. A write changes the
database only: the sidecar next to the file is brought up to date at the item's next edit in the app, and ComicInfo.xml
inside an archive is never rewritten for it.

Fields you edited by hand are locked: the AI leaves them alone and says so (`skipped`), as ComicVine and the app's own
AI do. A field the AI sets is not locked, so you (or the AI) can correct it later; it also means the AI's value is not
protected like yours: the item's **Refresh** (or a scan after the file changed) reads the file again and puts back
what the file says (a title, a year, a publisher from its name or its ComicInfo.xml), while a value the file does not
carry (a description, genres) stays. Edit a field yourself to keep it for good. Two of the editor's own rules apply to
the AI's edits too: a language it sets counts as chosen (language detection leaves it), and a tag it removes is not
added back by the default tags.

## See and undo what the AI changed

Every change is one line in the app's log, with the key's name, the user, the item, the field and the old and the new
value:

```
INFO app.audit: MCP update_item key="Claude Code" user=anna item=123 field=summary old="..." new="..."
```

**Admin → Diagnostics → Logs → AI changes** shows these lines and the refused calls (a missing or wrong key, a
read-only key asked to write). To undo a change, put the old value back in the item's editor. Pages open in a browser
refresh by themselves within seconds of a change.

## Protocol

Streamable HTTP, stateless: one JSON answer per `POST /mcp` (no SSE, no session; `GET` and `DELETE` answer 405).
Protocol version `2026-07-28` (per-request `_meta`, `server/discover`, the `MCP-Protocol-Version`, `Mcp-Method` and
`Mcp-Name` headers checked against the body) and, for older clients, the `initialize` handshake of `2025-11-25`,
`2025-06-18` and `2025-03-26`. Only tools are offered (no resources, prompts or sampling). A browser's `Origin`
must be the app's own (else 403).
