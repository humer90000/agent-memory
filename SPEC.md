# Local agent memory

A small local program. It remembers a few facts about a project between chats. The notes stay in a folder on disk. Nothing is sent anywhere.

This is not shrink-mcp. Shrink cuts a diff or a log. This one keeps what a person or an agent asked to keep, so the next chat in the same project can read it.

claude-mem already does a version of this. The gap is boring and local: one store, readable files, the same MCP for Cursor, VS Code, Claude Code, Claude Desktop, and Codex. No account.

## Who it is for

Someone who works with a coding agent every day in one repo, and is tired of typing the same warning again. "Don't touch payments." "The test command is py -3." "Yesterday's bug was a stale lock."

## First version

Four tools. The editor calls them. There is no chat window of our own.

`memory_save`

- text, required, one note
- tag, optional, a short word like `payments` or `tests`
- writes one note and returns its id

`memory_search`

- query, required
- looks for those words in the text and the tag
- returns at most 8 notes, newest first among the matches

`memory_list`

- no arguments, or an optional limit
- returns the latest notes, 20 by default

`memory_forget`

- id, required
- deletes that note
- a missing id is an error the agent can read, not a crash

Search in v1 is words. No embeddings, no model, no vector database.

## Where the notes live

Inside the project:

```
.agent-memory/
  notes.jsonl
```

One JSON object per line. A person can open the file. Fields:

- id, short, unique in this file
- text
- tag, or empty
- created, ISO time, local is fine

`memory_forget` rewrites the file without that line. Write to a temp file, then rename, so a crash does not leave a half file.

The folder is for the machine, not for git. A setup step adds `.agent-memory/` to `.gitignore` only if that line is not already there. It does not delete a gitignore the person wrote.

If the person wants the notes in git, they remove that line themselves.

## No network

The process does not open a port and does not call out. No API key. Unplugging the network must not change save or search.

## How an editor starts it

Same shape as shrink. Stdio MCP. The editor starts the process. The person does not run it by hand.

`setup` prints the snippet. `setup <target> --write` merges it into the existing file and leaves other servers alone.

Targets:

- cursor: the user mcp config, key `mcpServers`
- vscode: `.vscode/mcp.json` in the current folder, key `servers`, type `stdio`
- claude: `.mcp.json` in the current folder, key `mcpServers`
- claude-desktop: `%APPDATA%\Claude\claude_desktop_config.json`
- codex: `%USERPROFILE%\.codex\config.toml`, append `[mcp_servers.agent-memory]`, do not add a second block

On Windows the command is `py -3`, plus the script path, plus `mcp`. `python` on this machine is the store stub and sits there doing nothing.

Stdout is JSON only. Debug goes to stderr. Answer the empty lists Cursor and VS Code ask for (`prompts/list`, `resources/list`, `resources/templates/list`) so they do not mark the server dead. Echo the client's `protocolVersion`.

## What a save refuses

Do not store secrets just because they were pasted.

Refuse the note, do not write it, return a clear error, when the text contains:

- a GitHub token (`ghp_`, `github_pat_`)
- a key shaped like `sk-`
- a line that looks like a `.env` assignment of a token, password, or secret

A normal sentence that merely says the word "password" can be stored. The check is the shape of a secret, not the English word.

Do not read the whole repo and decide what to remember. A note exists only because `memory_save` was called.

## Limits

- one note, about 2000 characters, then cut and say so
- 500 notes in one project, then refuse a new save until one is deleted
- search returns at most 8
- the path is the current project, or a path the caller passed that is inside it

A path outside the project is an error. Do not follow it.

## Done when

1. In one chat, save "do not touch the payments folder". In a new chat of the same project, search for `payments` and get that sentence back.
2. `memory_forget` on that id removes it from search and from `notes.jsonl`.
3. Save and search still work with the network off.
4. `setup cursor --write` adds this server and does not remove a server that was already in the file.
5. A note that contains `ghp_...` or `sk-...` is not written.
6. On Windows, `py -3` starts it. The store `python` is not used.

## Not in v1

Pictures, voice, one memory shared by every project on the machine, meaning search, a website, an account, sync between computers. Add those only if people actually use the four tools.

## Name

Working name: agent-memory. The command can be the same. The package name is a later problem. `memory` is already taken on PyPI often enough that the published name should be checked before the first upload, the way `shrink` was taken.
