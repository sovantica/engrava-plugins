# Engrava Plugins

[![CI](https://github.com/sovantica/engrava-plugins/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sovantica/engrava-plugins/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fsovantica%2Fengrava-plugins%2Fmain%2Fplugins%2Fengrava%2F.claude-plugin%2Fplugin.json&query=%24.version&prefix=v&label=version)](https://github.com/sovantica/engrava-plugins/releases)
[![Claude Code 2.1.275 or later](https://img.shields.io/badge/Claude%20Code-2.1.275%2B-blue.svg)](#install)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Memory for Claude Code that carries over between sessions.**

For everyone who is tired of re-explaining their project in every session. The
Engrava plugin gives Claude a memory it can search later, and asks it to save
your preferences, decisions and corrections as they come up.

![Terminal recording: in Claude Code the user types "Remember that our releases go out on Thursdays." and Claude saves it to engrava. In a new session, asked what it remembers about our releases, Claude answers Thursdays.](docs/assets/engrava-plugin-demo.svg)

One real run on Claude Code 2.1.355, two separate sessions. Waiting time is
shortened, the subscription name is covered and the exit message is cut. Claude
can miss one.

- **Two commands to install.** No account and no API key for the memory.
- **Saving is part of the work.** The plugin tells Claude to save what matters
  without you asking each time. It does not catch everything, so say "remember"
  when something matters.
- **One memory for all your projects by default.** You can give a project that has
  to stay apart, such as work for a client, a memory of its own.
- **A file you own.** The memory is one SQLite database on your machine. It stays
  when you update or uninstall the plugin.
- **Open source.** MIT licence, built on
  [Engrava](https://github.com/sovantica/engrava), the memory database for AI
  agents.

## Install

If you added `engrava-mcp` to Claude Code yourself, read
[If you already use engrava-mcp](#if-you-already-use-engrava-mcp) first: the
plugin can upgrade an older memory file, and that cannot be undone.

You need Claude Code 2.1.275 or later and [`uv`](https://docs.astral.sh/uv/) on
your `PATH`. In Claude Code, add the marketplace and install the plugin:

```
/plugin marketplace add sovantica/engrava-plugins
/plugin install engrava@sovantica
```

Claude Code then asks where to install it. Enter takes your user account, so the
plugin works in all your projects.

Then, once, [fetch the server](plugins/engrava/README.md#before-your-first-session)
in a terminal, so that the first session does not have to wait for the download:

```
uvx --from "engrava-mcp>=0.8,<0.9" engrava-mcp --version
```

Claude Code's own auto memory can stay on: the plugin asks Claude to use engrava
instead. To be sure that Claude does not save there,
[turn it off](plugins/engrava/README.md#turn-off-claude-codes-own-auto-memory).

## Try it

1. Start a new session and tell Claude something about your work:

   ```
   Remember that our releases go out on Thursdays.
   ```

   Look for a line like "Called plugin:engrava:engrava 2 times" above the answer.
   Press ctrl+o to unfold it: a successful `store_thought` call means that it was
   saved. "Got it" alone does not mean that. If Claude offers to save it, say yes.

2. Start another session and ask:

   ```
   What do you remember about our releases?
   ```

   Look for the same kind of line; unfolded, it shows a `search_memory` call.

If engrava does not seem to be used, open `/mcp` and check that the server is
connected.

## Good to know

- **Claude can miss something.** The plugin asks it to save what matters without
  being told, and small models miss more. "Remember that ..." makes it more
  likely, and a successful `store_thought` call shows that it was saved.
- **Search is by words.** A question in other words can miss a note, and a
  question in another language usually will.
- **The file is not encrypted.** Claude is told to leave passwords and keys out,
  but nothing enforces it.
- **Back up all its files.** Recent notes can sit in a second file next to the
  database, so close every session and [copy them together](plugins/engrava/README.md#where-your-memory-lives).
- **Tested on Linux.** macOS is expected to work and has not been tested.

[The plugin's README](plugins/engrava/README.md) has the rest: where the memory
lives, how to keep a project apart, and search by meaning, which is off until you
set it up and convert the memory you already have.

## If you already use engrava-mcp

The plugin starts an engrava server of its own. If you added `engrava-mcp` to
Claude Code yourself, you then have two servers and, unless both use the same
file, two separate memories. Keep one of them.

To keep the plugin and the memory you already have:

1. Best before you install the plugin: close every agent session that uses your
   memory file, and copy your own file as described in
   [Where your memory lives](plugins/engrava/README.md#where-your-memory-lives).
   The plugin uses the 0.8 line. A file last written by the 0.6 or 0.7 line is
   upgraded when the plugin first opens it, and 0.7 cannot open it afterwards.

2. See how your own server is set up, under the name you gave it. This prints
   its environment, keys included:

   ```
   claude mcp get engrava
   ```

   Write down every variable: step 4 uses `ENGRAVA_MCP_CONFIG` or
   `ENGRAVA_DB_PATH`, and step 5 uses the rest. For example, without
   `ENGRAVA_MCP_READ_ONLY=1` a memory that was read-only becomes writable. A
   read-only server does not upgrade an older file, though: open such a file
   once without that variable first.

3. Remove your own server, with the same name and the scope you added it with.
   Your memory file stays:

   ```
   claude mcp remove --scope user engrava
   ```

4. If your server had an `ENGRAVA_MCP_CONFIG`, keep using that file as it is; it
   outranks `ENGRAVA_DB_PATH`. If not, write a small `engrava.yaml` with the path
   from `ENGRAVA_DB_PATH`, spelled out in full:

   ```yaml
   database:
     path: /home/you/notes/memory.db
     wal_mode: true
   ```

5. Start Claude Code with that file, and with the other variables from step 2. If the
   memory belongs to one project, do it only for the command you use there:

   ```bash
   ENGRAVA_MCP_CONFIG=/home/you/engrava.yaml claude
   ```

   If it is your memory for all projects, export `ENGRAVA_MCP_CONFIG` in your
   shell profile instead. Do not write a key there: every program you start from
   that shell could read it. Let your secret manager set it for the command that
   starts Claude Code.

Memories saved to `~/.engrava-memory.db` in the meantime stay there; they are
not merged.

## Questions

Ask in [GitHub Discussions](https://github.com/sovantica/engrava-plugins/discussions). Report bugs as [issues](https://github.com/sovantica/engrava-plugins/issues). We answer within two working days.

## For contributors

The rest of this page is about how the repository is organised.

### What belongs here, and what does not

`engrava-integrations` owns the framework-interface seam: library adapters
implementing a framework's own memory interface (LangGraph `BaseStore`, Google
ADK `BaseMemoryService`, OpenAI Agents SDK `Session`, CrewAI, LlamaIndex).
`engrava-plugins` owns the harness seam: installable bundles for agent hosts.
`engrava-mcp` owns the tool seam.

That split is the point of three repositories rather than one, so it is checked
rather than merely stated: `docs/seam-boundary.md` holds the canonical wording
and `make gate` fails if this file stops carrying it. See
[`docs/seam-boundary.md`](docs/seam-boundary.md).

Two consequences worth naming up front:

- **A bundle here configures; it does not implement.** The behaviour lives in
  `engrava` and in `engrava-mcp`. A second implementation of memory does not
  belong in this repository, and neither does retrieval tuning.
- **A framework adapter is not a plugin.** If it implements a framework's own
  memory interface, it belongs in `engrava-integrations`.

### Repository shape

| | |
|---|---|
| Unit of distribution | a bundle installed by an agent host, not a package |
| Published to | neither PyPI nor npm: this repository is not a package |
| Branching | one permanent branch, `main`; each release lands as one reviewed pull request, and only changes that leave what users install alone merge directly; `main` always holds the latest release |
| Versioning | none of its own; each bundle carries its own semver in its `plugin.json`, and a release is one tag named `engrava--vX.Y.Z` |
| License | MIT |

### Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first, in particular `make install`,
which installs this repository's git hooks, and `make check`, which runs the
local checks on your branch. CONTRIBUTING.md says what CI adds to them.
