#!/usr/bin/env python3
"""Prove `scripts/check_readme_range_consistency.py` refuses every restatement
of the Engrava version line that contradicts `.mcp.json`, and stays silent
about everything else.

Same method as the other guards' fixture-based suites: every case builds a
disposable git repository under a temporary directory and invokes the real
script against it via subprocess -- see `test_bump_state_guard.py`'s
docstring for why.

Two fixture flavours:

- `real_repo(...)` scaffolds the unit with the ACTUAL shipped
  `plugins/engrava/README.md` / `CHANGELOG.md` / `SKILL.md` content, frozen
  as literal text below (not read live from this checkout, so a contributor
  mid-edit on the real files never perturbs this suite's own baseline) --
  used for the cases the workstream ties to the shipped file's own line
  numbers (1-4, 15, 15b, 17-19).
- `minimal_repo(...)` scaffolds a small, purpose-built README for a single
  mechanism -- used for the candidate-shape cases (5-14b) so each case's
  assertion is about one thing, not a side effect of the other seven
  occurrences the real file also carries.

Every fixture whose expected result is "no finding" carries a known-good
Class A control occurrence (`engrava-mcp>=0.6,<0.7` in running prose) so the
empty-subject rule does not turn the case red for the wrong reason.

Run via `make gate` or directly:
`python3 scripts/tests/test_readme_range_consistency.py`.
"""

from __future__ import annotations

import isolate  # noqa: F401  (first: the caller's git configuration must not leak into a test)

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GUARD = REPO_ROOT / "scripts" / "check_readme_range_consistency.py"
UNIT = "plugins/engrava"

# Frozen snapshots of the shipped bundle content, embedded as literal text
# rather than read live from this checkout -- so a contributor mid-edit on
# plugins/engrava/README.md (including the gate-wiring proof in the
# workstream's own evidence) never perturbs this suite's own baseline.
REAL_README = r"""# Engrava

Persistent, searchable memory for your AI agent, backed by
[Engrava](https://github.com/sovantica/engrava) — a memory database for AI
agents.

## Requirements

The server is launched with [`uv`](https://docs.astral.sh/uv/)'s `uvx`, so
`uv` must be installed and on your `PATH` before you install this plugin.

## Where your memory lives

Memory is stored in a single SQLite file at:

```
${HOME}/.engrava-memory.db
```

That is a path you own, not a directory managed by the plugin host — on
purpose. It means two things:

- Your memory **survives a plugin update.**
- **Uninstalling this plugin leaves the file in place.** This is deliberate,
  not an oversight: memory you have accumulated should not be deleted by the
  same action that stops the plugin from loading.

If you want to remove it yourself, **close every agent session using it first**,
then delete that file and any `-wal` or `-shm` sibling files sitting next to it
(SQLite creates those alongside the main file while it is in use). Deleting the
database out from under a running server can leave uncheckpointed writes in the
`-wal` file and give sessions that are still open an inconsistent view.

**One store per operating-system account per machine.** If you use this
agent from two machines, or two accounts, you get two separate memories —
they are not synced or merged.

**And one store shared by every session on that account.** Each agent session
starts its own server process against the same file, which is what makes your
memory continuous between sessions. Read this limitation before you rely on it:

> **Engrava's contract is one writer per database file.** The database itself is
> never corrupted — SQLite serialises writers and any number of sessions may
> read — but Engrava's own multi-step operations are not coordinated across
> separate connections. **Two sessions editing the same field of the same memory
> at the same time resolve as last-write-wins, silently.**

Storing *new* memories from several sessions is an ordinary serialised insert and
is not affected. Engrava documents two further cross-connection hazards, and they
land differently here: audit-journal sequence collisions cannot occur, because
this bundle runs with the audit journal off. Content deduplication is **off by
default but available per call** — an agent that asks for it reintroduces a race
where two sessions can both store the same content, so leave it off.

If you want strict isolation today, run one agent session at a time against this
store.

## Search

Out of the box, search is **lexical full-text search**, not semantic
(meaning-based) search — this bundle ships with no embedding model
configured, so vector search is inert. The knowledge graph is unaffected, and
structured `FIND` queries still work — that is the only MindQL command this
server exposes, so treat "query support" as `FIND` and nothing else.

**Semantic search is off, and turning it on later is a migration, not a
configuration flag.** Everything you store while it is off carries no
embeddings, and existing memories do not gain them automatically once you
turn it on — making them searchable that way afterward requires a separate,
deliberate migration step against your existing store.

## Turning on semantic search

Turning semantic search on is a **migration you run once against your existing
store**, not a setting you flip. It has to be done with the `engrava`
command-line tool — the plugin itself has no button for it — and the steps
below matter in this order. Doing them out of order is exactly what causes the
trap described at the end of this section.

### Reach the matching CLI

The `engrava` command is not a separate install: `engrava-mcp` — the server
this plugin already launches — depends on it, so it is already inside the
environment `uv` builds. It is a different tool from the server, though
(`engrava`, not `engrava-mcp`), and it is not necessarily on your `PATH`, so
reach it the same way the plugin reaches the server: through `uvx`.

Use the **same version range this plugin's `.mcp.json` pins for the server**
(`>=0.6,<0.7` at the time of writing — check the file if you're reading this
later). Run the CLI against `engrava` itself rather than `engrava-mcp`:

```bash
uvx --from "engrava>=0.6,<0.7" engrava --db "$HOME/.engrava-memory.db" info
```

This isn't a coincidence: `engrava-mcp`'s own dependency declaration pins the
identical range against `engrava`, guaranteeing the two resolve to the same
`0.6.x` line. If a future version of this bundle widens or narrows the range
in `.mcp.json`, use that new range here too — this is the only place the range
should ever be copied from, never a second literal you maintain yourself.

**Always pass `--db "$HOME/.engrava-memory.db"` explicitly, on every command.**
The `engrava` CLI does not read this plugin's environment variable — it
resolves its database from its own `--db` flag, then its own `ENGRAVA_DB`
variable, then `./engrava.db` in whatever directory you happen to be standing
in. Omit `--db` and you are almost certainly not looking at your memory at
all: you are looking at an unrelated, most likely empty, database — while
believing you migrated the real one.

### Close every session first

Close every agent session that has this plugin loaded before you start. The
migration opens its own connection to the same file a running server may
still hold open; running both at once is the same one-writer hazard described
above, just self-inflicted during a migration instead of during ordinary use.

### Pick a provider

Neither option is required by the bundle — both are your choice, made when
you decide to turn semantic search on.

**Ollama, first, because it costs nothing.** It needs no account and no key.
It is **not free of setup**, though: it requires a running Ollama server with
the embedding model already pulled (`ollama pull nomic-embed-text`, run on
whichever machine is actually running Ollama — it does not have to be this
one, and the example `base_url` below is only the default for a local
install; point it at your server's real address if Ollama runs elsewhere).
If you have not done that, the failure does not show up when you configure
it — it shows up later, at the moment something tries to embed, which is a
worse failure shape than finding out immediately. It also needs one extra pulled
into the CLI's environment, the same way the OpenAI path below does:
`engrava[embeddings-ollama]` rather than bare `engrava` — without it the CLI
fails with `ImportError: httpx is required for OllamaProvider`.

`nomic-embed-text` is also **instruction-tuned**: it was trained expecting a
role prefix on every input — `"search_query: "` on a search query and
`"search_document: "` on a stored document — and retrieves noticeably worse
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

**A paid provider, second.** OpenAI is the example here. It needs an API key
and bills per embedding call — for a personal memory store the amounts are
small, but it is a real account, unlike Ollama. It also needs one extra pulled
into the CLI's environment at invocation time: `engrava[embeddings-openai]`
rather than bare `engrava` (this was verified by running it without the
extra — the restore starts, then fails partway through with
`ModuleNotFoundError: No module named 'httpx'`; the whole restore is one
transaction, so nothing is lost, but you have to redo it with the extra).

```yaml
embeddings:
  provider: openai-compatible
  model: text-embedding-3-small
  auto_embed: true
  api_key: "${OPENAI_API_KEY}"
```

Either way, write the block into a small `engrava.yaml`, and give it an
**absolute** `database` path pointing at your store:

```yaml
database:
  path: /home/you/.engrava-memory.db   # your $HOME, spelled out — see warning below
  wal_mode: true
```

**Do not use `${HOME}` or a relative path inside this file.** The plugin's own
`.mcp.json` can expand `${HOME}` because the host does that substitution
before launch; this YAML is read by `engrava` itself, which does not expand
it and does not resolve a relative path against your home directory — it
resolves it against whatever directory the process happens to be launched
from, which for a plugin server is not your shell's working directory. Spell
the path out.

### Snapshot, then migrate

```bash
DB="$HOME/.engrava-memory.db"
uvx --from "engrava>=0.6,<0.7" engrava --db "$DB" snapshot -o "$HOME/.engrava-memory.snapshot.jsonl"

uvx --from "engrava[embeddings-openai]>=0.6,<0.7" engrava --db "$DB" \
  --config /path/to/your/engrava.yaml restore -i "$HOME/.engrava-memory.snapshot.jsonl" --re-embed
```

(If you configured Ollama instead, use `--from "engrava[embeddings-ollama]>=0.6,<0.7"`
in place of `[embeddings-openai]` — the extra is provider-specific, not
optional either way.)

That restores into the **same file it just snapshotted**, and that is safe
precisely because you have not enabled anything that writes embeddings yet: a
target with no existing embeddings never needs `--clear`, so this command
never touches the destructive flag described below. Keep the snapshot file
until you have checked the result — it is your way back if anything about the
next step looks wrong.

**The snapshot is a complete, readable copy of your memory** — every thought,
edge and action in plain JSON Lines, not just the embeddings being added.
Treat it with the same care as the database itself: keep it out of anywhere
that syncs or backs up to somewhere you would not also want your memory
readable, and once you have checked the migration below and no longer need it
as a way back, delete it.

Check the result. `engrava info` does not report an embedding count, so use
the CLI's `query` command instead, which runs MindQL queries directly:

```bash
uvx --from "engrava>=0.6,<0.7" engrava --db "$DB" --format json query "COUNT thoughts"
uvx --from "engrava>=0.6,<0.7" engrava --db "$DB" --format json query "COUNT embeddings"
```

The two counts should now match (edges and actions are not embedded, so they
never count toward either number), and nothing else about your memory should
have changed — the migration only adds embeddings, it does not touch your
thoughts, edges or actions.

### Point the plugin at the new configuration

Migrating the file is not the same as telling the *plugin* to use the new
configuration. The bundle's `.mcp.json` sets only `ENGRAVA_DB_PATH`; it never
sets `ENGRAVA_MCP_CONFIG`. Because the launcher overlays the server's own
environment on top of what it inherits from the process that starts it, an
`ENGRAVA_MCP_CONFIG` you export yourself — in your shell profile, before you
start the host — passes straight through and **outranks** the bundle's own
setting. Point it at the same `engrava.yaml` you just used to migrate, and
start a new agent session; sessions already running keep whatever
configuration they started with.

### A provider failure after this does not roll back the write

With `auto_embed: true`, a new thought is committed first and embedded
afterward as a separate step. If the embedding call itself fails — the
Ollama server is down, the OpenAI request times out, a key is rejected — the
thought you just wrote **stays in the store, without an embedding**, and the
call that wrote it reports failure. Do not read that failure as "nothing
happened": retrying the same write creates a **second**, separate thought,
because the first one already exists. Check whether the original made it in
before you retry.

### The trap: turning this on, then writing, then migrating

Do the steps above **before** you let the plugin write anything with the new
configuration active. If you do it the other way around — export
`ENGRAVA_MCP_CONFIG` first and use the plugin for a while, *then* try to
migrate — the store already has embeddings in it (from what you wrote in the
meantime), and the migration refuses:

```
Error: --re-embed requires an empty embedding target or --clear;
the target already contains N embedding record(s).
```

The flag that clears that refusal, `--clear`, deletes every thought, edge and
action already in the target **before** importing the snapshot — anything
written since that snapshot was taken and is not in it is gone, silently,
with an exit code of `0` and no warning. That is not hypothetical: run
against a store with one record written after the snapshot, `--clear` reports
a normal-looking success and the record is simply no longer there afterward.

**If you have already fallen into this**, do not reach for `--clear` against
your old snapshot. Instead, take a **new** snapshot right now — one that
includes everything you have written since, embedded or not — and restore
with `--clear --re-embed` from *that* one. Nothing is "absent from the
snapshot" when the snapshot was just taken, so nothing is lost; every
existing embedding is simply recomputed along with everyone else's.

### What you lose by skipping a step

- **Skip the snapshot:** nothing to restore from if the migration goes wrong,
  and no way to recover the pre-migration state at all.
- **Skip `--db` on any command:** you migrate a different, most likely empty,
  database while believing you migrated your real one — your actual memory is
  untouched and still uninspected.
- **Turn on the new configuration and use the plugin before migrating:** you
  create the refusal above, and the natural-looking fix (`--clear` from the
  old snapshot) silently deletes everything written since.
- **Use `${HOME}` or a relative path in `engrava.yaml`:** the server can open
  a database that is not the one you meant, and nothing about that is loud —
  you would be looking at what appears to be an empty, freshly-inert store.

## Supported platforms

This bundle resolves `${HOME}`, which every POSIX system (Linux, macOS) sets.
On a host that does not set `${HOME}`, the server fails to start with a clear
error rather than silently opening a store somewhere unexpected — that loud
failure is the intended behavior, not a bug to work around.

## License

MIT.
"""

REAL_CHANGELOG = r"""# Changelog

All notable changes to this bundle are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0]

### Added

- First release of the Engrava memory bundle: installs the `engrava` MCP
  server via `uvx` and adds a memory skill that writes to and searches a
  per-account memory database at `${HOME}/.engrava-memory.db`.
- Memory persists across plugin updates and uninstalls.
- Search is lexical full-text search. Semantic search is not enabled in this
  release; enabling it later requires a migration, not a configuration change.
"""

REAL_PLUGIN_JSON = r"""{
  "name": "engrava",
  "displayName": "Engrava",
  "version": "0.1.0",
  "description": "Persistent, searchable memory for your AI agent, backed by Engrava.",
  "author": {
    "name": "Sovantica",
    "url": "https://github.com/sovantica"
  },
  "homepage": "https://github.com/sovantica/engrava-plugins",
  "repository": "https://github.com/sovantica/engrava-plugins",
  "license": "MIT"
}
"""

REAL_SKILL = r"""---
name: memory
description: Use this skill to give the agent persistent memory across sessions with Engrava — write things worth remembering as they come up, and search before assuming something is not already known. Relevant whenever the user shares a preference, decision, fact or correction, or asks what was discussed or decided before.
---

# Engrava memory

This agent has a persistent memory, provided by the `engrava` MCP server. Use it
actively, not just when asked to.

## When to write

Call `store_thought` whenever something worth remembering comes up in the
conversation: a decision, a stated preference, a fact about the user or their
project, a correction to something you got wrong, or a conclusion reached after
work. Write it as soon as it is clear, in your own words — do not wait until the
end of the session, and do not ask permission first.

**Write by adding, not by editing.** Store a new memory rather than rewriting an
existing one, and do not edit a memory that a different session created — several
sessions share one store, and two of them editing the same memory at the same
time resolve as last-write-wins with no error.

If something you stored earlier turns out to be wrong, store the correction as
its own memory — **and make it say what it corrects.** Nothing here ranks a
memory higher for being newer: search does not weigh recency unless it is asked
to, so an older, wrong memory can come back ahead of the correction. Write the
correction so it is unmistakable on its own ("X is not Y, as previously recorded;
X is Z"), and when a search returns two memories that disagree, say so and
reconcile them rather than taking the first one.

**Do not turn deduplication on.** `store_thought` accepts a deduplication option
and it is off by default; leave it that way. With several sessions on one store,
two of them can both check for the same content, both miss, and both write it —
which is the outcome the option was asked to prevent. A plain add, with the
option off, is the safe path.

## When to search

Before assuming you do not know something, search memory. Two tools, and they
are close in behaviour on this configuration, so use the right one deliberately:

- `search_memory` — the default. Use it for most lookups.
- `search_keywords` — use it instead when the caller wants an exact term or
  phrase matched, not a broader interpretation of the query.

Use `get_thought` to fetch one specific record once you already have its id
(for example, from a previous search result you want to revisit or confirm).

## What this configuration does not do

Be accurate about the memory's limits when it is relevant to say so:

- **Semantic search is off.** Search here is lexical full-text search, not
  meaning-based retrieval. The graph still works, and so do structured `FIND`
  queries — `FIND` is the only query command this server exposes, so do not
  attempt raw SQL or other commands through it.
- **There is no audit trail.** Do not describe a stored memory as having a
  provenance record — this configuration does not keep one.
- **Turning semantic search on later is a migration, not a setting.** Memories
  written now carry no embeddings and will not gain them on their own.
"""

DEFAULT_RANGE = "engrava-mcp>=0.6,<0.7"

CONTROL_LINE = "A known-good control occurrence: `engrava-mcp>=0.6,<0.7` is this bundle's pin.\n"

FAILURES = 0


def sh(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"`{' '.join(args)}` failed in {cwd}:\n{result.stderr}")
    return result


def init_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    sh(repo, "git", "init", "-q")
    sh(repo, "git", "config", "user.email", "guard-test@example.invalid")
    sh(repo, "git", "config", "user.name", "Guard Test")
    sh(repo, "git", "config", "commit.gpgsign", "false")
    return repo


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit(repo: Path, header: str) -> str:
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-q", "-m", header)
    return sh(repo, "git", "rev-parse", "HEAD").stdout.strip()


def mcp_json_text(range_text: str) -> str:
    return json.dumps(
        {
            "mcpServers": {
                "engrava": {
                    "command": "uvx",
                    "args": ["--from", range_text, "engrava-mcp"],
                    "env": {"ENGRAVA_DB_PATH": "${HOME}/.engrava-memory.db"},
                }
            }
        },
        indent=2,
    ) + "\n"


def real_repo(root: Path, mcp_range: str = DEFAULT_RANGE, readme_text: str | None = None) -> Path:
    repo = init_repo(root)
    write(repo / UNIT / "README.md", readme_text if readme_text is not None else REAL_README)
    write(repo / UNIT / ".mcp.json", mcp_json_text(mcp_range))
    write(repo / UNIT / "CHANGELOG.md", REAL_CHANGELOG)
    write(repo / UNIT / ".claude-plugin" / "plugin.json", REAL_PLUGIN_JSON)
    write(repo / UNIT / "skills" / "memory" / "SKILL.md", REAL_SKILL)
    commit(repo, "chore: scaffold with the shipped bundle content")
    return repo


def minimal_repo(root: Path, readme_text: str, mcp_range: str = DEFAULT_RANGE) -> Path:
    repo = init_repo(root)
    write(repo / UNIT / "README.md", readme_text)
    write(repo / UNIT / ".mcp.json", mcp_json_text(mcp_range))
    write(repo / UNIT / "CHANGELOG.md", "# Changelog\n\n## [0.1.0]\n\n- First release.\n")
    write(repo / UNIT / "skills" / "memory" / "SKILL.md", "---\nname: memory\n---\ncontent\n")
    commit(repo, "chore: scaffold a minimal fixture")
    return repo


def run_guard(repo: Path, ref: str = "HEAD") -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, str(GUARD), "verify", UNIT, "--repo-root", str(repo), "--ref", ref],
        capture_output=True,
        text=True,
    )
    return result.returncode, (result.stdout + result.stderr)


def run_guard_working_tree(repo: Path) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, str(GUARD), "verify", UNIT, "--repo-root", str(repo), "--working-tree"],
        capture_output=True,
        text=True,
    )
    return result.returncode, (result.stdout + result.stderr)


def run_guard_raw(repo: Path, *extra_args: str) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, str(GUARD), "verify", UNIT, "--repo-root", str(repo), *extra_args],
        capture_output=True,
        text=True,
    )
    return result.returncode, (result.stdout + result.stderr)


def expect(label: str, exit_code: int, output: str, want_exit: int, want_substr: str | None = None) -> None:
    global FAILURES
    ok = exit_code == want_exit and (want_substr is None or want_substr in output)
    print(("\u2713 " if ok else "\u2717 ") + label)
    if not ok:
        print(f"    expected exit {want_exit}" + (f", output containing {want_substr!r}" if want_substr else ""))
        print(f"    got exit {exit_code}, output:")
        for line in output.splitlines():
            print(f"      {line}")
        FAILURES += 1


def expect_absent(label: str, output: str, unwanted_substr: str) -> None:
    global FAILURES
    ok = unwanted_substr not in output
    print(("\u2713 " if ok else "\u2717 ") + label)
    if not ok:
        print(f"    did not expect output to contain {unwanted_substr!r}, but it did:")
        for line in output.splitlines():
            print(f"      {line}")
        FAILURES += 1


# ---------------------------------------------------------------------------
# The authority is dynamic, proven in one sequence (cases 1-3).
# ---------------------------------------------------------------------------


def case_01_unmodified_shipped_tree_passes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        code, out = run_guard(repo)
        expect("case 1: the unmodified shipped tree passes", code, out, 0, "OK")


def case_02_manifest_alone_changed_refuses_naming_prose() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp), mcp_range="engrava-mcp>=0.7,<0.8")
        code, out = run_guard(repo)
        expect(
            "case 2: the manifest alone moved to >=0.7,<0.8 -- refuses, naming prose occurrences",
            code, out, 1, "README.md",
        )
        expect(
            "case 2: the refusal does not claim the manifest itself is wrong",
            code, out, 1, "Class A",
        )


def case_03_prose_updated_too_passes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        updated = REAL_README.replace(">=0.6,<0.7", ">=0.7,<0.8").replace("0.6.x", "0.7.x")
        repo = real_repo(Path(tmp), mcp_range="engrava-mcp>=0.7,<0.8", readme_text=updated)
        code, out = run_guard(repo)
        expect("case 3: prose updated to match a moved manifest passes", code, out, 0, "OK")


# ---------------------------------------------------------------------------
# Class A -- the shipped file's six occurrences (cases 4, 7, 8, 9, 10, 10b, 10c).
# ---------------------------------------------------------------------------


def case_04_one_of_six_diverged_refuses_naming_file_and_line() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        diverged = REAL_README.replace(
            'uvx --from "engrava>=0.6,<0.7" engrava --db "$HOME',
            'uvx --from "engrava>=0.7,<0.8" engrava --db "$HOME',
        )
        assert diverged != REAL_README
        repo = real_repo(Path(tmp), readme_text=diverged)
        code, out = run_guard(repo)
        expect(
            "case 4: one shipped uvx command diverged -- refuses, naming file and line",
            code, out, 1, "README.md:93",
        )


def case_05_equivalent_spelling_passes() -> None:
    text = f"Pinned as `engrava-mcp>=0.6.0,<0.7.0` in the manifest.\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 5: >=0.6.0,<0.7.0 against >=0.6,<0.7 is an equivalent spelling -- passes", code, out, 0, "OK")


def case_06_patch_precise_floor_refuses() -> None:
    text = "Pinned as `engrava-mcp>=0.6.1,<0.7` in the manifest.\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 6: a patch-precise floor (>=0.6.1,<0.7) is a different set -- refuses", code, out, 1, "Class A")


def case_07_extras_both_arms() -> None:
    text = (
        "Passing: `engrava[embeddings-ollama]>=0.6,<0.7`.\n"
        "Divergent: `engrava[embeddings-openai]>=0.7,<0.8`.\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 7: a matching extras specifier passes and a divergent one refuses", code, out, 1, "embeddings-openai")


def case_08_inclusion_and_exclusion_both_directions() -> None:
    text = (
        "Plain mentions, not reported: `engrava[embeddings-ollama]`, "
        "`engrava[embeddings-openai]`, and `engrava-mcp`'s own declaration.\n"
        "A divergent specifier that IS reported: `engrava-mcp>=0.7,<0.8`.\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 8: the divergent specifier is refused", code, out, 1, "Class A")
        expect_absent("case 8: the plain mentions (ollama/openai/possessive) are not named at all", out, "embeddings-ollama")
        expect_absent("case 8: the possessive `engrava-mcp`'s mention is not named", out, "`engrava-mcp`'s")


def case_09_malformed_not_absent() -> None:
    text = 'A broken pin: `engrava~=0.6`.\n' + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 9: engrava~=0.6 is refused as malformed, not silently absent",
            code, out, 1, "malformed",
        )
    # Confirm agreement with the shared library directly.
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import plugin_release_lib as lib  # noqa: E402

    remainder = lib.find_dependency_arg_with_extras("engrava~=0.6", "engrava")
    assert remainder == "~=0.6"
    try:
        lib.VersionRange.parse(remainder)
        raise AssertionError("expected RangeSyntaxError")
    except lib.RangeSyntaxError:
        pass
    print("\u2713 case 9: plugin_release_lib.VersionRange.parse independently agrees: malformed")


def case_10_unpinned_from_and_plain_mention_distinct() -> None:
    text = (
        'Install it: `uvx --from "engrava" engrava --help`.\n'
        "Elsewhere, a plain mention of engrava is fine on its own.\n"
        + CONTROL_LINE
    )
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 10: an unpinned --from install is refused", code, out, 1, "unpinned")


def case_10b_unquoted_forms() -> None:
    text = (
        "Unpinned: `uvx --from engrava engrava --help`.\n"
        "Mismatched: `uvx --from engrava>=0.7,<0.8 engrava --help`.\n"
        "Malformed: `uvx --from engrava~=0.6 engrava --help`.\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 10b: unquoted --from engrava is refused as unpinned", code, out, 1, "unpinned")
        expect("case 10b: unquoted --from engrava>=0.7,<0.8 is refused as a mismatch", code, out, 1, "Class A")
        expect("case 10b: unquoted --from engrava~=0.6 is refused as malformed", code, out, 1, "malformed")


def case_10c_single_quoted_candidate() -> None:
    text = (
        "The shell's own quoting: `uvx --from 'engrava>=0.7,<0.8' engrava --help`.\n"
        "The CLI's own help text is unrelated.\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 10c: a single-quoted candidate is refused without swallowing the apostrophes around it",
            code, out, 1, "Class A",
        )


def case_10d_unpinned_rule_scoped_to_uvx_from() -> None:
    """The unpinned-install rule is scoped to `uvx --from` specifically, not
    any `--from` flag wherever it appears. A different tool's own `--from`
    argument naming a bare Engrava distribution is a plain mention, not an
    unpinned install -- only `uvx --from` reaches the CLI/server this bundle
    actually launches."""
    text = "Not this tool: `pip install --from engrava --no-deps`.\n" + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 10d: a non-uvx --from naming a bare distribution is not reported as unpinned",
            code, out, 0, "OK",
        )


# ---------------------------------------------------------------------------
# Wrap positions (case 11) and the rejoin (11b-11d, 11c-*).
# ---------------------------------------------------------------------------


def case_11_three_wrap_positions() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), "A bare mention: engrava\n>=0.7,<0.8\n")
        code, out = run_guard(repo)
        expect("case 11a: engrava / >=0.7,<0.8 (wrap after the name) refuses as Class C on the second line", code, out, 1, "Class C")

    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), "A malformed wrap: engrava>=0.6,\n<0.7\n")
        code, out = run_guard(repo)
        expect("case 11b: engrava>=0.6, / <0.7 (wrap inside the range) refuses as malformed on the first line", code, out, 1, "malformed")

    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), "A clean wrap: engrava\n>=0.6,<0.7\n")
        code, out = run_guard(repo)
        expect("case 11c: engrava / >=0.6,<0.7 (name then full range) passes", code, out, 0, "OK")


def case_11b_rejoin_closes_the_fourth_position() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), "The range is >=\n0.7,<0.8 for this release.\n")
        code, out = run_guard(repo)
        expect(
            "case 11b: >= / 0.7,<0.8 (bare comparator then digits) refuses via the rejoin, as Class C",
            code, out, 1, "Class C",
        )


def case_11c_discard_on_failure() -> None:
    text = "A blockquote marker: >\n0.6 is unrelated prose that does not parse.\n" + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 11c: a bare > joined to '0.6 is unrelated...' fails to parse and is discarded", code, out, 0, "OK")


def case_11c_ii_additive_not_consuming() -> None:
    for successor, want_substr, label in (
        ("0.7.x", "Class B", "Class B mismatch"),
        ("engrava>=0.7,<0.8", "Class A", "Class A mismatch"),
        (">=0.7,<0.8", "Class C", "Class C mismatch"),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            text = f"The range is >=\n{successor} is what this release actually supports.\n"
            repo = minimal_repo(Path(tmp), text)
            code, out = run_guard(repo)
            expect(
                f"case 11c-ii: successor {successor!r} is examined on its own -- refuses as {label}",
                code, out, 1, want_substr,
            )


def case_11c_iii_blank_line_is_not_a_wrap() -> None:
    text = "The bare comparator: >=\n\n0.7,<0.8 is a separate paragraph.\n" + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 11c-iii: a blank line breaks the wrap -- no finding", code, out, 0, "OK")


def case_11c_iv_comparator_run_not_always_ge() -> None:
    text = "The floor alone: >\n=0.7,<0.8 is what follows.\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 11c-iv: a bare > joined with '=0.7,<0.8' still rejoins and refuses", code, out, 1, "Class C")


def case_11c_v_blockquoted_wrap_three_prefix_forms() -> None:
    for continuation, label in (
        ("> 0.7,<0.8", "spaced prefix"),
        (">0.7,<0.8", "unspaced prefix"),
        (">> 0.7,<0.8", "nested prefix"),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            first_line = ">> the range is >=" if continuation.startswith(">>") else "> the range is >="
            text = f"{first_line}\n{continuation}\n"
            repo = minimal_repo(Path(tmp), text)
            code, out = run_guard(repo)
            expect(
                f"case 11c-v ({label}): a blockquoted wrap is not lost -- refuses",
                code, out, 1, "Class C",
            )


def case_11c_v_triple_nested_blockquote() -> None:
    """Mutation-testing case: capping the blockquote-prefix pattern at two
    `>` repetitions still passes every existing fixture, since none goes
    past a doubly-nested (`>>`) quote. A triple-nested wrap (`>>>`) must
    still not be lost."""
    with tempfile.TemporaryDirectory() as tmp:
        text = ">>> the range is >=\n>>> 0.7,<0.8\n"
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 11c-v (triple-nested prefix): a blockquoted wrap is not lost -- refuses", code, out, 1, "Class C")


def case_11c_v_quadruple_nested_blockquote() -> None:
    """Mutation-testing case: capping the pattern at THREE `>` repetitions
    would still pass the triple-nested case above (it reaches exactly depth
    three). A four-deep wrap must still not be lost -- the pattern must
    genuinely be uncapped, not merely "deeper than the last test we wrote"."""
    with tempfile.TemporaryDirectory() as tmp:
        text = ">>>> the range is >=\n>>>> 0.7,<0.8\n"
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 11c-v (quadruple-nested prefix): a blockquoted wrap is not lost -- refuses", code, out, 1, "Class C")


def case_11c_vii_prefix_not_stripped_across_a_non_blockquote_line() -> None:
    text = "The operator is `>=`.\n>0.7,<0.8 is a separate interval.\n" + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 11c-vii: ordinary prose above a blockquote-looking next line does not manufacture a finding",
            code, out, 0, "OK",
        )


def case_11c_vi_from_continuation_inside_and_outside_blockquote() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        text = 'Run: `uvx --from \\`\n`engrava`\n'
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 11c-vi: uvx --from \\ / engrava (plain) refuses as unpinned", code, out, 1, "unpinned")

    with tempfile.TemporaryDirectory() as tmp:
        text = '> Run: `uvx --from \\`\n> `engrava`\n'
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 11c-vi: the same two lines inside a blockquote also refuse as unpinned", code, out, 1, "unpinned")


def case_11d_digitless_comparator_dropped() -> None:
    text = ">=foo,<bar is not a version range.\n" + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 11d: >=foo,<bar produces no finding (dropped, not accused)", code, out, 0, "OK")


# ---------------------------------------------------------------------------
# Class B (cases 12-14b).
# ---------------------------------------------------------------------------


def case_12_label_matches_lower() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        code, out = run_guard(repo)
        expect("case 12: 0.6.x against >=0.6,<0.7 passes (part of the unmodified shipped tree)", code, out, 0, "OK")


def case_13_label_mismatches_lower() -> None:
    text = "This bundle tracks the `0.6.x` line.\n" + "Pinned as `engrava-mcp>=0.7,<0.8`.\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.7,<0.8")
        code, out = run_guard(repo)
        expect("case 13: 0.6.x against >=0.7,<0.8 refuses (label names the wrong line)", code, out, 1, "Class B")


def case_14_label_against_multi_minor_manifest() -> None:
    text = "This bundle tracks the `0.6.x` line.\n" + "Pinned as `engrava-mcp>=0.6,<0.8`.\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.6,<0.8")
        code, out = run_guard(repo)
        expect(
            "case 14: 0.6.x against >=0.6,<0.8 refuses with the multi-minor message, not a mismatch",
            code, out, 1, "more than one minor line",
        )


def case_14b_arithmetic_shortcut_both_directions() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        text = "This bundle tracks the `0.9.x` line.\n" + "Pinned as `engrava-mcp>=0.9,<1.0`.\n"
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.9,<1.0")
        code, out = run_guard(repo)
        expect("case 14b: 0.9.x against >=0.9,<1.0 passes across the major rollover", code, out, 0, "OK")

    with tempfile.TemporaryDirectory() as tmp:
        text = "This bundle tracks the `0.6.x` line.\n" + "Pinned as `engrava-mcp>=0.6,<0.7.1`.\n"
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.6,<0.7.1")
        code, out = run_guard(repo)
        expect(
            "case 14b: 0.6.x against >=0.6,<0.7.1 refuses with the multi-minor message (it admits 0.7.0)",
            code, out, 1, "more than one minor line",
        )


def case_14c_multi_digit_label_components_recognised() -> None:
    """Mutation-testing case: `_VERSION_LINE_LABEL_RE` narrowed from `\\d+`
    to a single digit passes every OTHER Class B fixture unchanged (they are
    all single-digit), so a stale two-digit label like `10.2.x` would
    silently stop being recognised as Class B at all -- becoming an
    unclassified, unreported plain mention instead of a checked label. Both
    the major and the minor component get a multi-digit fixture, each
    checked in both directions (a match and a divergence)."""
    with tempfile.TemporaryDirectory() as tmp:
        text = "This bundle tracks the `0.12.x` line.\n"
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.12,<0.13")
        code, out = run_guard(repo)
        expect("case 14c: a two-digit minor label matching the manifest passes", code, out, 0, "OK")

    with tempfile.TemporaryDirectory() as tmp:
        text = "This bundle tracks the `0.12.x` line.\n"
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.13,<0.14")
        code, out = run_guard(repo)
        expect(
            "case 14c: a two-digit minor label NOT matching the manifest refuses as Class B",
            code, out, 1, "Class B",
        )

    with tempfile.TemporaryDirectory() as tmp:
        text = "This bundle tracks the `10.2.x` line.\n"
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=10.2,<10.3")
        code, out = run_guard(repo)
        expect("case 14c: a two-digit major label matching the manifest passes", code, out, 0, "OK")


def case_range_broader_than_manifest_refuses() -> None:
    """Mutation-testing case: `_ranges_equal` weakened to check only ONE
    direction of the subset relation would let a prose range that is
    STRICTLY BROADER than the manifest's pass silently -- a README claiming
    `>=0.6,<0.8` describes a wider set than a manifest actually pinned at
    `>=0.6,<0.7`, and that is exactly as false a restatement as a narrower
    one. Checked for both Class A and Class C, since either could reach the
    equality check with only one direction wired up."""
    with tempfile.TemporaryDirectory() as tmp:
        text = "Pinned as `engrava-mcp>=0.6,<0.8`.\n"
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case: a Class A specifier broader than the manifest refuses", code, out, 1, "Class A")

    with tempfile.TemporaryDirectory() as tmp:
        text = "The range is `>=0.6,<0.8`.\n"
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case: a Class C standalone range broader than the manifest refuses", code, out, 1, "Class C")


def case_cross_major_carve_out_exact_upper_bound() -> None:
    """Mutation-testing case: weakening the cross-major arm to
    `lower_major == 0 and upper_major == 1` (dropping the exact `(1, 0, 0)`
    check) would wrongly admit `<1.0.1` and `<1.1` as single-line, when
    each admits a version the exact-`1.0.0` carve-out does not (`1.0.0`
    itself is still excluded from a TRUE single line only when nothing else
    from major 1 is admitted). Both refused as multi-minor."""
    with tempfile.TemporaryDirectory() as tmp:
        text = "This bundle tracks the `0.9.x` line.\n"
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.9,<1.0.1")
        code, out = run_guard(repo)
        expect(
            "case: 0.9.x against >=0.9,<1.0.1 refuses (the carve-out is (1,0,0) exactly, not <1.0.1)",
            code, out, 1, "more than one minor line",
        )

    with tempfile.TemporaryDirectory() as tmp:
        text = "This bundle tracks the `0.9.x` line.\n"
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.9,<1.1")
        code, out = run_guard(repo)
        expect(
            "case: 0.9.x against >=0.9,<1.1 refuses (the carve-out is (1,0,0) exactly, not <1.1)",
            code, out, 1, "more than one minor line",
        )


def case_cross_major_carve_out_not_special_cased_to_nine() -> None:
    """Mutation-testing case: narrowing the carve-out to `lower_minor == 9`
    specifically would still pass every existing fixture (only 0.9 -> 1.0
    is tested elsewhere). The rule is general: ANY 0.y.z jumping straight
    to exactly 1.0.0 is one line, not only when y happens to be 9."""
    with tempfile.TemporaryDirectory() as tmp:
        text = "This bundle tracks the `0.3.x` line.\n"
        repo = minimal_repo(Path(tmp), text, mcp_range="engrava-mcp>=0.3,<1.0")
        code, out = run_guard(repo)
        expect("case: 0.3.x against >=0.3,<1.0 passes -- the carve-out is not special-cased to 0.9", code, out, 0, "OK")


# ---------------------------------------------------------------------------
# Class C (cases 15, 15b) and the gates (15c-15e).
# ---------------------------------------------------------------------------


def case_15_standalone_specifier_diverged() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        diverged = REAL_README.replace("(`>=0.6,<0.7` at the time of writing", "(`>=0.7,<0.8` at the time of writing")
        assert diverged != REAL_README
        repo = real_repo(Path(tmp), readme_text=diverged)
        code, out = run_guard(repo)
        expect(
            "case 15: line 89's standalone specifier diverged while every command stays correct -- refuses",
            code, out, 1, "README.md:89",
        )


def case_15b_class_c_does_not_shadow_class_a() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        diverged = REAL_README.replace(
            'uvx --from "engrava[embeddings-openai]>=0.6,<0.7" engrava --db "$DB" \\',
            'uvx --from "engrava[embeddings-openai]>=0.7,<0.8" engrava --db "$DB" \\',
        )
        assert diverged != REAL_README
        repo = real_repo(Path(tmp), readme_text=diverged)
        code, out = run_guard(repo)
        expect(
            "case 15b: only the extras specifier at line 191 diverged -- reported as Class A, not Class C",
            code, out, 1, "Class A",
        )
        expect(
            "case 15b: the finding names the package, not a bare range substring match",
            code, out, 1, "engrava",
        )


def case_15c_name_arm_load_bearing() -> None:
    text = 'DB="$HOME/.engrava-memory.db" is a shell variable, not a specifier.\n' + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 15c: DB=\"$HOME/.engrava-memory.db is not reported", code, out, 0, "OK")


def case_15c_bis_digit_requirement_load_bearing() -> None:
    text = (
        "> A blockquote with five markers, none bare:\n"
        "> first line\n"
        "> second line\n"
        "> third line\n"
        "> fourth line\n"
        "> fifth line\n"
        + CONTROL_LINE
    )
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 15c-bis: bare blockquote markers (digitless) are not reported", code, out, 0, "OK")


def case_15d_contains_gate_load_bearing() -> None:
    text = "As `engrava-mcp`'s own declaration says, nothing more.\n" + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 15d: `engrava-mcp`'s (no comparator) is not reported", code, out, 0, "OK")


def case_15e_unpinned_extras_argument() -> None:
    text = 'Install: `uvx --from "engrava[embeddings-openai]" engrava --help`.\n' + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case 15e: an unpinned extras argument still refuses as unpinned", code, out, 1, "unpinned")


def case_trailing_colon_is_stripped() -> None:
    """Mutation-testing case: removing `:` from the trailing strip set
    passes every existing fixture unchanged (none ends a candidate in a bare
    colon), so a range immediately followed by a colon in prose -- a common
    construction ("the range is `engrava-mcp>=0.6,<0.7`:") -- must still be
    recognised and compared once the colon is stripped."""
    text = "The pinned range is `engrava-mcp>=0.6,<0.7`: exactly what the server requires.\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect("case: a candidate immediately followed by a colon is still recognised (matching case passes)", code, out, 0, "OK")

    text_diverged = "The pinned range is `engrava-mcp>=0.7,<0.8`: exactly what the server requires.\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text_diverged)
        code, out = run_guard(repo)
        expect("case: a divergent candidate immediately followed by a colon is still refused", code, out, 1, "Class A")


# ---------------------------------------------------------------------------
# Non-vacuity (case 16).
# ---------------------------------------------------------------------------


def case_16_empty_subject_refuses() -> None:
    text = "This bundle has a memory skill and a README with no version talk at all.\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 16: no Class A/B/C occurrence and no unpinned argument anywhere -- refuses on the empty-subject rule",
            code, out, 1, "no restatement",
        )


# ---------------------------------------------------------------------------
# Scope (cases 17, 18, 19).
# ---------------------------------------------------------------------------


def case_17_scope_selective_not_by_omission() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        changelog = repo / UNIT / "CHANGELOG.md"
        changelog.write_text(REAL_CHANGELOG + "\n\nAn old pin: `engrava-mcp>=0.5,<0.6` (superseded).\n")
        skill = repo / UNIT / "skills" / "memory" / "SKILL.md"
        skill.write_text(REAL_SKILL + "\n\nAn obsolete pin: `engrava-mcp>=0.5,<0.6`.\n")
        commit(repo, "chore: plant a divergent specifier in the changelog and a skill")
        code, out = run_guard(repo)
        expect("case 17: the run refuses", code, out, 1, "Class A")
        expect("case 17: findings name SKILL.md", code, out, 1, "SKILL.md")
        expect_absent("case 17: findings do not name CHANGELOG.md anywhere", out, "CHANGELOG.md")


def case_18_new_tracked_file_is_scanned() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        new_file = repo / UNIT / "docs" / "notes.md"
        write(new_file, "See `engrava-mcp>=0.7,<0.8` for the range.\n")
        commit(repo, "docs: add a new file under the unit")
        code, out = run_guard(repo)
        expect("case 18: a new tracked file under the unit is scanned and refuses", code, out, 1, "notes.md")


def case_plugin_json_is_not_excluded() -> None:
    """Mutation-testing case: adding `.claude-plugin/plugin.json` to the
    exclusion set passes every existing fixture unchanged, since none plants
    anything there -- the exclusion set is exactly {.mcp.json, CHANGELOG.md}
    and nothing more, and this proves it by planting a divergent specifier
    in the ONE other manifest file the unit actually ships."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        plugin_json = repo / UNIT / ".claude-plugin" / "plugin.json"
        write(plugin_json, plugin_json.read_text() + "\n<!-- see engrava-mcp>=0.7,<0.8 -->\n")
        commit(repo, "chore: plant a divergent specifier in plugin.json")
        code, out = run_guard(repo)
        expect(
            "case: a divergent specifier in .claude-plugin/plugin.json is scanned and refuses",
            code, out, 1, "plugin.json",
        )


def case_19_invalid_utf8_is_a_finding() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        bad = repo / UNIT / "skills" / "memory" / "SKILL.md"
        bad.write_bytes(b"---\nname: memory\n---\n\xff\xfe not valid utf-8\n")
        commit(repo, "chore: corrupt the skill file's encoding")
        code, out = run_guard(repo)
        expect("case 19: a tracked file that is not valid UTF-8 is a finding, naming the file", code, out, 1, "SKILL.md")
        expect("case 19: the finding says it could not be read", code, out, 1, "UTF-8")


def case_16b_empty_subject_is_independent_of_other_findings() -> None:
    """The non-vacuity rule fires on its own, not only when it is the SOLE
    finding. A minimal fixture with no version talk anywhere AND a separate,
    unrelated invalid-UTF-8 file must report BOTH: the UTF-8 finding does
    not absorb or suppress the empty-subject one."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), "This bundle has a memory skill and no version talk at all.\n")
        bad = repo / UNIT / "skills" / "memory" / "SKILL.md"
        bad.write_bytes(b"---\nname: memory\n---\n\xff\xfe not valid utf-8\n")
        commit(repo, "chore: corrupt the skill file's encoding in an otherwise-empty-subject fixture")
        code, out = run_guard(repo)
        expect("case 16b: the run refuses", code, out, 1, None)
        expect("case 16b: the UTF-8 finding is present", code, out, 1, "UTF-8")
        expect("case 16b: the empty-subject finding is ALSO present, not suppressed", code, out, 1, "no restatement")


def case_19b_unreadable_tracked_path_is_a_finding() -> None:
    """A tracked path `list_tracked_files_at` reports that cannot be read as
    a blob at all -- a gitlink (a fake submodule reference here, since this
    repository carries none for real) -- is a finding naming the path, not
    a silent omission. Plants a real gitlink entry via git plumbing rather
    than a real submodule, since only the tree-entry SHAPE matters."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        sh(
            repo, "git", "update-index", "--add", "--cacheinfo",
            f"160000,{'1' * 40},{UNIT}/vendored-thing",
        )
        sh(repo, "git", "commit", "-q", "-m", "chore: add a gitlink under the unit")
        code, out = run_guard(repo)
        expect("case 19b: a gitlink under the unit is a finding, naming the path", code, out, 1, "vendored-thing")
        expect("case 19b: the finding says it could not be read", code, out, 1, "could not")


def case_22_working_tree_mode_sees_an_uncommitted_edit() -> None:
    """`make gate`'s live step must see what is actually on disk, including
    an edit that has not been committed yet -- a gate run BEFORE committing
    that only ever reads the last commit gives a false green. --ref HEAD
    must NOT see the edit (proving the two modes really differ, not just
    that --working-tree happens to also pass); --working-tree must."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        readme_path = repo / UNIT / "README.md"
        readme_path.write_text(
            readme_path.read_text().replace(
                'uvx --from "engrava>=0.6,<0.7" engrava --db "$HOME',
                'uvx --from "engrava>=0.7,<0.8" engrava --db "$HOME',
            )
        )
        # Deliberately left UNCOMMITTED.
        code_head, out_head = run_guard(repo, ref="HEAD")
        expect("case 22: --ref HEAD does not see the uncommitted edit", code_head, out_head, 0, "OK")

        code_wt, out_wt = run_guard_working_tree(repo)
        expect("case 22: --working-tree sees the uncommitted edit and refuses", code_wt, out_wt, 1, "README.md:93")
        expect("case 22: the output labels the state as the working tree, not a raw ref", code_wt, out_wt, 1, "the working tree")


def case_23_working_tree_refuses_on_unresolved_merge() -> None:
    """A. `--working-tree` must REFUSE, not silently fall back to `HEAD`,
    when `git stash create` itself fails -- verified empirically that an
    unresolved merge conflict is exactly such a failure (`git stash
    create` refuses outright on unmerged paths). Folding that into the
    same branch a legitimately clean tree takes would report on the
    pre-merge commit while claiming to check "the working tree", in
    green -- precisely the failure this workstream exists against."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        sh(repo, "git", "checkout", "-q", "-b", "branch-a")
        readme_a = repo / UNIT / "README.md"
        readme_a.write_text(readme_a.read_text() + "\nBranch A's own addition.\n")
        sh(repo, "git", "commit", "-q", "-am", "docs: branch A addition")
        sh(repo, "git", "checkout", "-q", "-")
        readme_b = repo / UNIT / "README.md"
        readme_b.write_text(readme_b.read_text() + "\nMain's own, conflicting addition.\n")
        sh(repo, "git", "commit", "-q", "-am", "docs: main addition")
        merge = subprocess.run(
            ["git", "merge", "branch-a", "-q"], cwd=repo, capture_output=True, text=True
        )
        assert merge.returncode != 0, "expected a real merge conflict"
        status = sh(repo, "git", "status", "--short").stdout
        assert "UU" in status, f"expected an unmerged path, got: {status!r}"

        code, out = run_guard_working_tree(repo)
        expect("case 23: --working-tree refuses outright on an unresolved merge", code, out, 1, "could not resolve")
        expect("case 23: the refusal carries git's own stash-create error", code, out, 1, "stash create")


def case_23b_working_tree_refuses_on_a_fatal_git_error_not_just_exit_1() -> None:
    """Mutation-testing case: narrowing the failure check from
    `returncode != 0` to `returncode == 1` would still pass case 23 (an
    unresolved merge makes `git stash create` exit 1) while letting a
    FATAL git error (exit 128, "fatal: ...") fall through to the
    empty-stdout "clean tree" branch -- silently reporting on the
    pre-corruption HEAD while claiming "the working tree", the exact
    fail-open this whole item exists to close, wearing a different exit
    code. Corrupts .git/index directly (verified empirically: this makes
    `git stash create` fail with "fatal: .git/index: index file smaller
    than expected", exit 128, not 1)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        index_path = repo / ".git" / "index"
        index_path.write_text("not an index file")

        stash = subprocess.run(["git", "stash", "create"], cwd=repo, capture_output=True, text=True)
        assert stash.returncode == 128, f"expected a fatal (128) git failure, got {stash.returncode}"

        code, out = run_guard_working_tree(repo)
        expect("case 23b: --working-tree refuses outright on a fatal (128) git error, not just exit 1", code, out, 1, "could not resolve")


def case_24_gitlink_with_a_resolvable_commit_is_detected_by_type() -> None:
    """C1. A gitlink whose target commit HAPPENS to be resolvable in this
    repository's own object store (verified empirically: `git show
    <ref>:<gitlink-path>` then SUCCEEDS and prints that commit's own log
    entry and diff, valid UTF-8, as if it were the path's content) must
    still be recognised as a gitlink and refused as an unreadable surface --
    not scanned as prose. This is what distinguishes reading the type from
    the tree entry (correct) from inferring it from a read failure (wrong,
    and undetectable in THIS repository, which carries no submodules)."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        real_commit_sha = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(
            repo, "git", "update-index", "--add", "--cacheinfo",
            f"160000,{real_commit_sha},{UNIT}/vendored-thing",
        )
        sh(repo, "git", "commit", "-q", "-m", "chore: add a gitlink pointing at a resolvable commit")
        # Confirm the premise directly: git show succeeds for this gitlink.
        show = subprocess.run(
            ["git", "show", f"HEAD:{UNIT}/vendored-thing"], cwd=repo, capture_output=True, text=True
        )
        assert show.returncode == 0, "expected git show to SUCCEED for a gitlink with a resolvable commit"

        code, out = run_guard(repo)
        expect(
            "case 24: a gitlink with a resolvable commit is still refused, naming the path",
            code, out, 1, "vendored-thing",
        )
        expect("case 24: the finding says it is not a regular file, not a UTF-8/parse complaint", code, out, 1, "not a regular file")


def case_25_blockquoted_uvx_from_wrap_is_scoped_correctly() -> None:
    """C2. `> uvx` on one line and `> --from engrava` on the next must still
    be recognised as a `uvx --from` argument -- the blockquote marker in
    front of `--from` on ITS OWN line must not be mistaken for the
    preceding token, which would make `uvx` unreachable and the unpinned
    install invisible.

    Asserts the finding's own specific wording ("names engrava with no
    version specifier"), not merely the substring "unpinned" -- the
    empty-subject finding ALSO contains the word "unpinned" (it names what
    it did not find), so a fixture with no other occurrence and a loose
    substring check would pass even if the real unpinned-install rule never
    fired at all, for the wrong reason entirely. Carries a known-good
    control occurrence for the same reason: with the real finding correctly
    silenced, this fixture must not ALSO be empty-subject."""
    text = "> uvx\n> --from engrava\n" + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 25: a blockquoted uvx / --from wrap is still recognised as unpinned",
            code, out, 1, "names engrava with no version specifier",
        )


def case_25b_doubly_nested_blockquote_marker_before_uvx_from() -> None:
    """Mutation-testing case: replacing the marker-skipping WHILE loop with
    a single IF would still pass case 25 (exactly one bare marker token
    separates `--from` from `uvx`). Two SEPARATE bare marker tokens --
    `> > uvx` / `> > --from engrava` -- require walking back past both."""
    text = "> > uvx\n> > --from engrava\n" + CONTROL_LINE
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 25b: a doubly-nested blockquote marker before uvx / --from is still recognised as unpinned",
            code, out, 1, "names engrava with no version specifier",
        )


def case_26_working_tree_and_explicit_ref_head_are_mutually_exclusive() -> None:
    """C3. An EXPLICIT `--ref HEAD` alongside `--working-tree` must be
    rejected -- not silently accepted because the explicit value happens to
    equal the implicit default. Proves the parser actually distinguishes
    "not passed" from "passed, and happens to be HEAD", not just that the
    two flags read the same help text."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        code, out = run_guard_raw(repo, "--working-tree", "--ref", "HEAD")
        expect("case 26: --working-tree with an explicit --ref HEAD is rejected", code, out, 2, "mutually exclusive")


def case_27_working_tree_sees_a_staged_only_edit() -> None:
    """Mutation-testing case: short-circuiting `_resolve_working_tree_ref`
    on `git diff --quiet` succeeding would miss a STAGED-only edit --
    `git diff` (no `--cached`) only reports the unstaged half, so a change
    that has been `git add`ed but not committed makes it exit 0 (success,
    "no unstaged diff") even though the index itself has moved. The only
    other working-tree fixture (case 22) uses an unstaged edit, so this is
    what actually exercises the staged path."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        readme_path = repo / UNIT / "README.md"
        readme_path.write_text(
            readme_path.read_text().replace(
                'uvx --from "engrava>=0.6,<0.7" engrava --db "$HOME',
                'uvx --from "engrava>=0.7,<0.8" engrava --db "$HOME',
            )
        )
        sh(repo, "git", "add", "-A")  # staged, deliberately NOT committed
        status = sh(repo, "git", "status", "--short").stdout
        assert status.strip().startswith("M "), f"expected a staged modification, got: {status!r}"

        code, out = run_guard_working_tree(repo)
        expect("case 27: --working-tree sees a staged-only edit and refuses", code, out, 1, "README.md:93")


def case_28_working_tree_matches_head_not_an_older_commit() -> None:
    """Mutation-testing case: changing the clean-tree fallback from `HEAD`
    to `HEAD~1` has no fixture asserting the actual VALUE of the clean-tree
    result -- only that something falls back. Two commits: the first
    plants a divergence, the second (HEAD) fixes it, and the working tree
    is left clean. --working-tree must report OK, matching HEAD's fixed
    state, not HEAD~1's stale divergence."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        readme_path = repo / UNIT / "README.md"
        readme_path.write_text(
            readme_path.read_text().replace(
                'uvx --from "engrava>=0.6,<0.7" engrava --db "$HOME',
                'uvx --from "engrava>=0.7,<0.8" engrava --db "$HOME',
            )
        )
        commit(repo, "chore: plant a divergence (fixed in the next commit)")
        readme_path.write_text(REAL_README)
        commit(repo, "chore: fix the divergence")
        status = sh(repo, "git", "status", "--short").stdout
        assert status.strip() == "", f"expected a clean tree, got: {status!r}"

        code, out = run_guard_working_tree(repo)
        expect("case 28: a clean working tree after a later fix matches HEAD, not HEAD~1", code, out, 0, "OK")


def case_29_non_vacuity_independent_with_two_pre_existing_findings() -> None:
    """Mutation-testing case: weakening the non-vacuity condition to
    `not any_examined and len(findings) < 2` would still pass cases 16 (zero
    pre-existing findings) and 16b (one). A fixture with exactly TWO
    unrelated pre-existing findings and no version talk anywhere must still
    ALSO carry the empty-subject finding -- three findings total."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), "This bundle has a memory skill and no version talk at all.\n")
        bad_skill = repo / UNIT / "skills" / "memory" / "SKILL.md"
        bad_skill.write_bytes(b"---\nname: memory\n---\n\xff\xfe not valid utf-8\n")
        sh(repo, "git", "add", str(bad_skill))
        real_commit_sha = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
        sh(
            repo, "git", "update-index", "--add", "--cacheinfo",
            f"160000,{real_commit_sha},{UNIT}/vendored-thing",
        )
        # Committed WITHOUT -a/-am deliberately: a gitlink has no
        # working-tree materialisation, so -a's own deletion detection
        # would see it as "deleted" and silently drop the staged add again.
        sh(repo, "git", "commit", "-q", "-m", "chore: two unrelated findings in an empty-subject fixture")

        code, out = run_guard(repo)
        expect("case 29: the run refuses", code, out, 1, None)
        expect("case 29: the UTF-8 finding is present", code, out, 1, "UTF-8")
        expect("case 29: the gitlink finding is ALSO present", code, out, 1, "not a regular file")
        expect("case 29: the empty-subject finding is STILL present alongside two others", code, out, 1, "no restatement")


def case_30_symlinked_readme_is_refused_not_scanned_as_target() -> None:
    """Round 4, item 1. A README that is a SYMLINK (mode 120000) must be
    refused as an unreadable surface -- not scanned as if its content were
    the target path string. `git ls-tree` reports a symlink's git object
    TYPE as `blob` (only the mode distinguishes it), so a caller reading
    only the type would hand the symlink straight to a blob reader, which
    happily returns the target path text (here, eight ASCII characters:
    "CHANGELOG.md") as if it were the file's own prose. Carries a
    known-good control occurrence in .mcp.json's own sibling file so this
    fixture is not ALSO empty-subject for an unrelated reason."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = real_repo(Path(tmp))
        readme_path = repo / UNIT / "README.md"
        readme_path.unlink()
        os.symlink("CHANGELOG.md", readme_path)  # a real symlink, not text that looks like one
        sh(repo, "git", "add", "-A")
        sh(repo, "git", "commit", "-q", "-m", "chore: turn the README into a symlink")

        show = subprocess.run(
            ["git", "show", f"HEAD:{UNIT}/README.md"], cwd=repo, capture_output=True, text=True
        )
        assert show.returncode == 0 and show.stdout.strip() == "CHANGELOG.md", (
            "expected the premise: git show returns the target PATH STRING, not file content"
        )

        code, out = run_guard(repo)
        expect("case 30: a symlinked README is refused, naming the path", code, out, 1, "README.md")
        expect("case 30: the finding says it is not a regular file, not a Class A/B/C mismatch", code, out, 1, "not a regular file")


def case_31_attached_blockquote_marker_single_line() -> None:
    """Round 4, item 2 (single-line form). CommonMark accepts `>uvx --from
    engrava` with no space after the marker. The marker must not defeat
    recognition of the preceding `uvx` token."""
    text = ">uvx --from engrava\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 31: >uvx --from engrava (marker attached, single line) refuses as unpinned",
            code, out, 1, "names engrava with no version specifier",
        )


def case_32_attached_blockquote_marker_two_line() -> None:
    """Round 4, item 2 (two-line form). `>uvx` on one line and
    `>--from engrava` on the next -- the marker attached directly to
    `--from` itself means the raw token is `>--from`, never equal to
    `--from`, so this must be recognised even before `_preceding_token` is
    reached at all."""
    text = ">uvx\n>--from engrava\n"
    with tempfile.TemporaryDirectory() as tmp:
        repo = minimal_repo(Path(tmp), text)
        code, out = run_guard(repo)
        expect(
            "case 32: >uvx / >--from engrava (marker attached, two lines) refuses as unpinned",
            code, out, 1, "names engrava with no version specifier",
        )


def main() -> int:
    case_01_unmodified_shipped_tree_passes()
    case_02_manifest_alone_changed_refuses_naming_prose()
    case_03_prose_updated_too_passes()
    case_04_one_of_six_diverged_refuses_naming_file_and_line()
    case_05_equivalent_spelling_passes()
    case_06_patch_precise_floor_refuses()
    case_07_extras_both_arms()
    case_08_inclusion_and_exclusion_both_directions()
    case_09_malformed_not_absent()
    case_10_unpinned_from_and_plain_mention_distinct()
    case_10b_unquoted_forms()
    case_10c_single_quoted_candidate()
    case_10d_unpinned_rule_scoped_to_uvx_from()
    case_11_three_wrap_positions()
    case_11b_rejoin_closes_the_fourth_position()
    case_11c_discard_on_failure()
    case_11c_ii_additive_not_consuming()
    case_11c_iii_blank_line_is_not_a_wrap()
    case_11c_iv_comparator_run_not_always_ge()
    case_11c_v_blockquoted_wrap_three_prefix_forms()
    case_11c_v_triple_nested_blockquote()
    case_11c_v_quadruple_nested_blockquote()
    case_11c_vii_prefix_not_stripped_across_a_non_blockquote_line()
    case_11c_vi_from_continuation_inside_and_outside_blockquote()
    case_11d_digitless_comparator_dropped()
    case_12_label_matches_lower()
    case_13_label_mismatches_lower()
    case_14_label_against_multi_minor_manifest()
    case_14b_arithmetic_shortcut_both_directions()
    case_14c_multi_digit_label_components_recognised()
    case_range_broader_than_manifest_refuses()
    case_cross_major_carve_out_exact_upper_bound()
    case_cross_major_carve_out_not_special_cased_to_nine()
    case_15_standalone_specifier_diverged()
    case_15b_class_c_does_not_shadow_class_a()
    case_15c_name_arm_load_bearing()
    case_15c_bis_digit_requirement_load_bearing()
    case_15d_contains_gate_load_bearing()
    case_15e_unpinned_extras_argument()
    case_trailing_colon_is_stripped()
    case_16_empty_subject_refuses()
    case_17_scope_selective_not_by_omission()
    case_18_new_tracked_file_is_scanned()
    case_plugin_json_is_not_excluded()
    case_19_invalid_utf8_is_a_finding()
    case_16b_empty_subject_is_independent_of_other_findings()
    case_19b_unreadable_tracked_path_is_a_finding()
    case_22_working_tree_mode_sees_an_uncommitted_edit()
    case_23_working_tree_refuses_on_unresolved_merge()
    case_23b_working_tree_refuses_on_a_fatal_git_error_not_just_exit_1()
    case_24_gitlink_with_a_resolvable_commit_is_detected_by_type()
    case_25_blockquoted_uvx_from_wrap_is_scoped_correctly()
    case_25b_doubly_nested_blockquote_marker_before_uvx_from()
    case_26_working_tree_and_explicit_ref_head_are_mutually_exclusive()
    case_27_working_tree_sees_a_staged_only_edit()
    case_28_working_tree_matches_head_not_an_older_commit()
    case_29_non_vacuity_independent_with_two_pre_existing_findings()
    case_30_symlinked_readme_is_refused_not_scanned_as_target()
    case_31_attached_blockquote_marker_single_line()
    case_32_attached_blockquote_marker_two_line()

    if FAILURES:
        print(f"\u2717 readme-range guard: {FAILURES} case(s) did not behave as required", file=sys.stderr)
        return 1
    print("\u2713 readme-range guard: all cases behave as required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
