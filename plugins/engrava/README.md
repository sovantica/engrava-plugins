# Engrava for Claude Code

Memory for Claude Code that carries over between sessions, kept in one file on
your machine. Built on [Engrava](https://github.com/sovantica/engrava), the
memory database for AI agents.

## Requirements

The server is launched with [`uv`](https://docs.astral.sh/uv/)'s `uvx`, so
`uv` must be installed and on your `PATH` before you install this plugin.

This plugin needs Claude Code 2.1.275 or later.

## Install

If you already added the `engrava-mcp` server to Claude Code yourself, read
[If you already use engrava-mcp](https://github.com/sovantica/engrava-plugins/blob/main/README.md#if-you-already-use-engrava-mcp)
first: you would get two servers and two memory files, and the plugin can
upgrade an older file, which cannot be undone.

You need Claude Code 2.1.275 or later. In Claude Code, add the marketplace and
install the plugin:

```
/plugin marketplace add sovantica/engrava-plugins
/plugin install engrava@sovantica
```

Then start a new session. The plugin points Claude to engrava from then on; see
[Claude Code's own auto memory](#turn-off-claude-codes-own-auto-memory).

## Before your first session

The first time Claude Code starts the server, `uvx` downloads it. On a slow
link that can take longer than Claude Code waits for an MCP server to start,
and the session then shows the engrava server as not connected. So fetch it
once, after you install the plugin and before you open a session:

```
uvx --from "engrava-mcp>=0.8,<0.9" engrava-mcp --version
```

That prints the server's version and does not open your memory. If a first
session already showed the engrava server as not connected, let that command
finish and start a new session. Claude Code may wait a while before it tries a
server that failed to start again, so if the new session still shows it as not
connected, start another later.

If engrava does not seem to be used, open `/mcp` and look whether the server is
connected. Claude Code may give no other sign when the server could not start,
for example because `uv` is not installed.

## What it does

The plugin adds the engrava memory server, a memory skill and a short note at the
start of each session. Together they ask Claude to save decisions, preferences,
corrections and facts about you or your project as they come up, without asking
you each time, and to search the memory before it assumes that it does not know
something. Claude is also told to leave out passwords, keys and other secrets.

Everything goes into one SQLite database on your machine (see
[Where your memory lives](#where-your-memory-lives)). To stop it, disable or
uninstall the plugin; the database stays until you delete it.

### Turn off Claude Code's own auto memory

Claude Code has a built-in auto memory that is on by default. It writes notes to
files under `~/.claude/projects/<project>/memory/`, separately for each project,
while engrava by default keeps one memory for all your projects on this machine.

You can leave it on. When a session starts, the plugin gives Claude a short note,
[hooks/session-start.md](hooks/session-start.md), about 160 words: use engrava
instead, and save what matters before starting a task. Claude Code runs it with
`cat`; it reads nothing of yours. The note guides Claude, it does not block
anything. Claude can still miss something, or save to those files, and it still
reads the notes that are already in them. The note goes away when you disable or
uninstall the plugin.

A session that was open when you installed or updated the plugin does not have
the note, so start a new one.

To be sure that Claude does not use the built-in memory, turn it off, in any one
of these ways:

- for all your projects: open `/memory` in a session and use the auto memory
  toggle, which saves `autoMemoryEnabled` to `~/.claude/settings.json`;
- for one project: put `{ "autoMemoryEnabled": false }` in the project's
  `.claude/settings.json`;
- for the sessions you start that way: start Claude Code with
  `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` in the environment.

To check that engrava is in use, ask Claude to remember something and look for a
successful `store_thought` call in the tool output.

## Where your memory lives

Memory is stored in a SQLite database at:

```
${HOME}/.engrava-memory.db
```

That is a path you own, not a directory managed by the plugin host, and that
is on purpose. It means two things:

- Your memory **survives a plugin update.**
- **Uninstalling this plugin leaves the file in place.** This is deliberate,
  not an oversight: memory you have accumulated should not be deleted by the
  same action that stops the plugin from loading.

If you want to remove it yourself, **close every agent session using it first**,
then delete that file and any `-wal` or `-shm` sibling files sitting next to it
(SQLite creates those alongside the main file while it is in use). Deleting the
database out from under a running server can leave uncheckpointed writes in the
`-wal` file and give sessions that are still open an inconsistent view.

**To copy or back up your memory, take all its files.** Close every agent
session, then copy everything that matches `~/.engrava-memory.db*` into a new,
empty folder, so that files of two different moments cannot mix. After a
session, recent memories, and sometimes all of them, can still be only in the
`-wal` file: a copy of `.engrava-memory.db` alone can open as an empty memory.

**The file is not encrypted.** Anything that can read your files can read your
memory, and with common system defaults that can include other accounts on the
machine. To limit it to your own account, close every agent session and run
`chmod 600 ~/.engrava-memory.db*`. The `*` matters: the `-wal` file that SQLite
leaves beside the store can hold the same text. If you give a project a store of
its own, restrict that one the same way. Claude is told to leave secrets out,
but that is an instruction, not a filter. If one was saved anyway, change the
secret.

**By default, one memory for all your projects.** What Claude saves while you
work on one project can come up in another. To keep a project apart, such as
work for a client, give it its own store: write a small `engrava.yaml` with its
own absolute `database.path`, and set `ENGRAVA_MCP_CONFIG` only for the command
that starts Claude Code in that project:
`ENGRAVA_MCP_CONFIG=/absolute/path/to/engrava.yaml claude`. Do not export it in
your shell profile for this, or every project you start from that shell uses the
same store.

**By default, one store per operating-system account per machine.** If you use
this agent from two machines, or two accounts, you get two separate memories.
They are not synced or merged.

**And one store shared by every session that uses it.** Each agent session
starts its own server process against the same file, which is what makes your
memory continuous between sessions. Read this limitation before you rely on it:

> **Engrava's contract is one writer per database file.** The database itself
> is never corrupted. Same-field edits still resolve last-write-wins; a write
> that races another session's edit to the exact same memory can instead fail
> and apply nothing: re-read and retry rather than replay it blindly.

Storing *new* memories from several sessions is an ordinary insert and is not
affected. With deduplication enabled, a second session storing identical
content waits for the first instead of racing it; deduplication is off by
default in this bundle.

If you want strict isolation today, run one agent session at a time against
this store.

## Search

Out of the box, search is **lexical full-text search**, not semantic
(meaning-based) search. This bundle ships with no embedding model
configured, so vector search is inert. The knowledge graph is unaffected, and
structured `FIND` queries still work. That is the only MindQL (Engrava's query
language) command this server exposes, so treat "query support" as `FIND` and
nothing else.

A note is found by the words it is written in. A question in other words can
miss it, and a question in another language usually will: a note saved in Polish
is rarely found by an English question.

**Semantic search is off, and turning it on later is a migration, not a
configuration flag.** Everything you store while it is off carries no
embeddings, and existing memories do not gain them automatically once you
turn it on: making them searchable that way afterward requires a separate,
deliberate migration step against your existing store.

## Turning on semantic search

Turning semantic search on is a **migration you run once against your existing
store**, not a setting you flip. It has to be done with the `engrava`
command-line tool (the plugin itself has no button for it), and the steps
below matter in this order. Doing them out of order is exactly what causes the
trap described at the end of this section.

### Reach the matching CLI

The `engrava` command is not a separate install: `engrava-mcp`, the server
this plugin already launches, depends on it, so it is already inside the
environment `uv` builds. Reach it the same way the plugin reaches the server:
through `uvx`.

Use the **same version range this plugin's `.mcp.json` pins for the server**
(`>=0.8,<0.9` at the time of writing; check the file if you're reading this
later; `engrava-mcp` pins the identical range, so both resolve to the
`0.8.x` line).

**The first open by this range upgrades a store last written by the 0.7 line,
and the upgrade is one way:** 0.7 cannot open the store afterwards. If another
Engrava client on 0.7 may still use it, take the snapshot described under
*Snapshot, then migrate* first; restoring that snapshot into a new database
with a 0.7 CLI is the way back.

**Always pass the active store's absolute path through `--db`.** Use
`$HOME/.engrava-memory.db` for the default route, or your own exported
`ENGRAVA_MCP_CONFIG`'s `database.path` if you set one. Set `DB` to it once,
and reuse it for every command below. Without `--db`, the CLI falls back to
`ENGRAVA_DB`, a `--config` file's `database.path` or `./engrava.db`, depending
on the command, and none of them necessarily identifies the plugin's active
store:

```bash
DB="$HOME/.engrava-memory.db"
uvx --from "engrava>=0.8,<0.9" engrava --db "$DB" info
```

### Close every session first

Close every agent session that has this plugin loaded before you start. The
migration opens its own connection to the same file a running server may
still hold open; running both at once is the same one-writer hazard described
above, just self-inflicted during a migration instead of during ordinary use.

### Pick a provider

Neither option is required by the bundle. Both are your choice, made when
you decide to turn semantic search on.

**Ollama, first, because it costs nothing.** It needs no account and no key. It
is **not free of setup**, though: it requires a running Ollama server with the
embedding model already pulled (`ollama pull nomic-embed-text`, run on whichever
machine is actually running Ollama; it does not have to be this one, and the
example `base_url` below is only the default for a local install; point it at
your server's real address if Ollama runs elsewhere). If you have not done that,
nothing fails when you configure it. Later `search_memory` fails, and storing a
memory ends in an error that names neither the model nor the embedding. The
memory is stored all the same, without an embedding, so do not store it again:
pull the model, and both work. It also needs one extra pulled into the CLI's
environment, the same way the OpenAI path below does:
`engrava[embeddings-ollama]` rather than bare `engrava`: without it the CLI
fails with `ImportError: httpx is required for OllamaProvider`.

`nomic-embed-text` is also **instruction-tuned**: it was trained expecting a
role prefix on every input (`"search_query: "` on a search query and
`"search_document: "` on a stored document), and retrieves noticeably worse
without them. The config below sets both so you get that quality from the
start:

```yaml
embeddings:
  provider: ollama
  model: nomic-embed-text
  base_url: http://localhost:11434
  query_prefix: "search_query: "
  document_prefix: "search_document: "
  auto_embed: true
```

**A paid provider, second.** OpenAI is the example here. It needs an API key and
bills per embedding call. For a personal memory store the amounts are small, but
it is a real account, unlike Ollama. OpenAI then receives the text of your
memories: all of those you already have when you migrate, after that every one
that is stored or gets a new text, and every query sent to `search_memory`. This
route also needs one extra pulled into the CLI's environment at invocation time:
`engrava[embeddings-openai]` rather than bare `engrava`: without it the CLI
fails with `ImportError: httpx is required for OpenAICompatibleProvider`.

```yaml
embeddings:
  provider: openai-compatible
  model: text-embedding-3-small
  auto_embed: true
  api_key: "${OPENAI_API_KEY}"
```

Export `OPENAI_API_KEY` in the environment running the migration CLI, and in
the environment from which you start the host (the server reads it from its
own process environment, not from this file).

Either way, write the block into a small `engrava.yaml`, and give it an
**absolute** `database` path pointing at your store:

```yaml
database:
  path: /home/you/.engrava-memory.db   # your $HOME, spelled out (see warning below)
  wal_mode: true
```

**Do not use `${HOME}` or a relative path inside this file.** The plugin's own
`.mcp.json` can expand `${HOME}` because the host does that substitution
before launch; this YAML is read by `engrava` itself, which does not expand
it. A relative path resolves against the server's working directory, which is
the directory you started Claude Code in. So a path like `memory.db` gives
each project you start Claude Code in its own separate store. Spell the path
out.

### Snapshot, then migrate

```bash
uvx --from "engrava>=0.8,<0.9" engrava --db "$DB" snapshot -o "$HOME/.engrava-memory.snapshot.jsonl"
```

Take the snapshot first, before anything else touches the store. It is your
way back, so it has to reflect the store before any change, not after.

**If your store predates this bundle's current engine line, bring it to the
current schema before restoring**: `restore --re-embed` refuses otherwise,
naming this command as the fix:

```bash
uvx --from "engrava>=0.8,<0.9" engrava --db "$DB" migrate
```

`migrate` upgrades the schema in place. For a store written before the 0.7 line
it also adds an internal revision counter to each row and can rewrite stored
timestamps into one canonical form; it does not change your thoughts', edges'
or actions' own content.

Use a migration YAML without a `services` section. With that section
present, restore selects its default service even when `--db` names
another file.

```bash
uvx --from "engrava[embeddings-openai]>=0.8,<0.9" engrava --db "$DB" \
  --config /path/to/your/engrava.yaml restore -i "$HOME/.engrava-memory.snapshot.jsonl" --re-embed
```

(If you configured Ollama instead, use `--from "engrava[embeddings-ollama]>=0.8,<0.9"`
in place of `[embeddings-openai]`.)

That restores into the same file it just snapshotted, which needs no
`--clear` on a target with no existing embeddings. A restore writes every
thought, edge and action back with a higher revision than it had and raises the
database's restore epoch by one; the snapshot records the epoch it was taken at.
If you have enabled the journal
yourself (only through your own exported `ENGRAVA_MCP_CONFIG`;
the default route never does), this self-restore can instead refuse on a
collision; add `--orphan-journal-entries` only if you accept that the
journal can then describe replaced data while verification still reports it
valid.

The snapshot is a complete, readable JSON Lines copy of every thought, edge
and action, not just the embeddings being added. Treat it with the same care
as the database itself, and delete it once you've checked the result below.

```bash
uvx --from "engrava>=0.8,<0.9" engrava --db "$DB" --format json query "COUNT thoughts"
uvx --from "engrava>=0.8,<0.9" engrava --db "$DB" --format json query "COUNT embeddings"
```

The two counts should now match (edges and actions are not embedded), and
apart from their revision, restoring does not touch your thoughts, edges or
actions.

### Changing the embedding model later

A plain restore (no `--re-embed`) refuses before anything is written if the
snapshot's *provider* embeddings declare a different model name or vector
dimension than the ones already in the target:

```
Error: Embedding model mismatch: the target's stored embedding model declares
'text-embedding-3-large' at dimension 3072, but a row in the snapshot declares
'text-embedding-3-small' at dimension 1536. Restore with "--skip-embeddings" to
skip importing vectors, or with "--clear --re-embed" to replace the target's
data and regenerate embeddings (an embedding provider must be configured).
```

To switch models or providers deliberately: take a fresh snapshot and restore
it with `--clear --re-embed`, using the new configuration throughout.

### Point the plugin at the new configuration

Migrating the file is not the same as telling the *plugin* to use the new
configuration. The bundle's `.mcp.json` sets only `ENGRAVA_DB_PATH`; it never
sets `ENGRAVA_MCP_CONFIG`. Because the launcher overlays the server's own
environment on top of what it inherits from the process that starts it, an
`ENGRAVA_MCP_CONFIG` you export yourself (in your shell profile, before you
start the host) passes straight through and **outranks** the bundle's own
setting. Point it at the same `engrava.yaml` you just used to migrate, and
start a new agent session; sessions already running keep whatever
configuration they started with. Exported in your shell profile, it applies to
every project you start from that shell. If you keep a project in a store of its
own (see [Where your memory lives](#where-your-memory-lives)), set the variable
on that project's command, which takes precedence over the exported one.

### A provider failure after this does not roll back the write

With `auto_embed: true`, a new thought is committed first and embedded
afterward as a separate step. If the embedding call itself fails (the
Ollama server is down, the OpenAI request times out, a key is rejected), the
thought you just wrote **stays in the store, without an embedding**, and the
call that wrote it reports failure. Do not read that failure as "nothing
happened": retrying the same write creates a **second**, separate thought,
because the first one already exists. Check whether the original made it in
before you retry.

### The trap: turning this on, then writing, then migrating

Do the steps above **before** you let the plugin write anything with the new
configuration active. If you do it the other way around (export
`ENGRAVA_MCP_CONFIG` first and use the plugin for a while, *then* try to
migrate), the store already has embeddings in it (from what you wrote in the
meantime), and the migration refuses:

```
Error: --re-embed requires an empty embedding target or --clear;
the target already contains N embedding record(s).
```

The flag that clears that refusal, `--clear`, deletes every thought, edge and
action already in the target **before** importing the snapshot. Anything
written since that snapshot was taken and is not in it is gone, silently,
with an exit code of `0` and no warning. That is not hypothetical: run
against a store with one record written after the snapshot, `--clear` reports
a normal-looking success and the record is simply no longer there afterward.

**If you have already fallen into this**, do not reach for `--clear` against
your old snapshot. Instead, take a **new** snapshot right now, one that
includes everything you have written since, embedded or not, and restore
with `--clear --re-embed` from *that* one. Your thoughts, edges and actions
are preserved this way; if you journal, `--clear` still empties it, and a
snapshot never contains journal entries, so that journal history is lost
either way.

### What you lose by skipping a step

- **Skip the snapshot:** nothing to restore from if the migration goes wrong,
  and no way back to the state before it, unless you copied the memory's files
  first.
- **Skip `--db` on any command:** you can migrate a different, most likely empty,
  database while believing you migrated your real one; your actual memory is
  untouched and still uninspected.
- **Turn on the new configuration and use the plugin before migrating:** you
  create the refusal above, and the natural-looking fix (`--clear` from the
  old snapshot) silently deletes everything written since.
- **Use `${HOME}` or a relative path in `engrava.yaml`:** the server can open
  a database that is not the one you meant, and nothing about that is loud:
  you would be looking at what appears to be an empty, freshly-inert store.

## Supported platforms

This bundle is tested on Linux. It resolves `${HOME}`, which POSIX systems set, so macOS is expected to work the same way, but it has not been tested there.
On a host that does not set `${HOME}`, the server does not start, and no store
is opened somewhere unexpected. Claude Code does not say so by itself: `/mcp`
does not show the server as connected, and `claude --debug` names the missing
variable.

## License

MIT.
