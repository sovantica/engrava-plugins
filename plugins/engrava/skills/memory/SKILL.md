---
name: memory
description: Use this skill to give the agent persistent memory across sessions with Engrava. Write things worth remembering as they come up, and search before assuming something is not already known. Relevant whenever the user shares a preference, decision, fact or correction, or asks what was discussed or decided before.
---

# Engrava memory

This agent has a persistent memory, provided by the `engrava` MCP server. Use it
actively, not just when asked to.

## When to write

Call `store_thought` whenever something worth remembering comes up in the
conversation: a decision, a stated preference, a fact about the user or their
project, a correction to something you got wrong, or a conclusion reached after
work. Write it as soon as it is clear, in your own words. Look at the whole
message first: a fact said beside a task is easy to miss, so save it before you
start the task. Do not wait until the end of the session, and do not ask
permission first. Leave `thought_type` out:
a memory stored as a `REFLECTION` is not returned by a search.

**Leave secrets out.** Do not store passwords, API keys, tokens, private keys or
other credentials, even when they come up in the conversation. Store where a
secret is kept instead, such as "the API key is in the secret manager". If the
user explicitly asks you to remember a secret, tell them first that this memory
is an unencrypted file, by default shared by all their projects, and store it
only if they still want it.

**Write by adding, not by editing.** Store a new memory rather than rewriting an
existing one, and do not edit a memory that a different session created: several
sessions share one store, and if two of them edit the same memory at the same
moment, one edit can be refused with an error and apply nothing: read the memory
again with `get_thought` before you retry.

If something you stored earlier turns out to be wrong, store the correction as
its own memory, **and make it say what it corrects.** Nothing here ranks a
memory higher for being newer: search does not weigh recency unless it is asked
to, so an older, wrong memory can come back ahead of the correction. Write the
correction so it is unmistakable on its own ("X is not Y, as previously
recorded; X is Z"), and when a search returns two memories that disagree, say so
and reconcile them rather than taking the first one. Search also returns
memories that were closed, and does not mark them: `get_thought` shows a
`valid_until` on a closed one.

When a fact has changed, also close the memory it replaces. Read that memory
with `get_thought`; if it already has a `valid_until`, leave it as it is.
Otherwise call `invalidate_thought` with its id and, as `valid_until`, the time
the fact changed. If you do not know that time, use the current time and say in
the new memory that the exact time is not known. Closing keeps the old text and
is not the kind of edit ruled out above, so it is also right for a memory from
another session. Close a memory that was wrong from the start too, and say in
the correction that it was never true.

When the user asks you to change, edit or update a memory, do the same: store a
new one, and close the old one. They are asking for the right fact to be
remembered, not for an old record to be rewritten. Do not call `update_thought`
or `delete_thought` for it.

**Leave deduplication off.** `store_thought` accepts a deduplication option and
it is off by default; a plain add is the normal path. With the option on, storing
the same content again in the same scope returns the memory you already have
instead of a second one, and two sessions storing the same content at once store
it once.

## When to search

Before assuming you do not know something, search memory. Two tools, and they
are close in behaviour on this configuration, so use the right one deliberately:

- `search_memory`: the default. Use it for most lookups.
- `search_keywords`: use it instead when the caller wants an exact term or
  phrase matched, not a broader interpretation of the query. Put a phrase or a
  hyphenated word in double quotes to keep it exact: unquoted, `metrics-router`
  also matches `metrics router`.

Use `get_thought` to fetch one specific record once you already have its id
(for example, from a previous search result you want to revisit or confirm).

## What this configuration does not do

Be accurate about the memory's limits when it is relevant to say so:

- **Semantic search is off.** Search here is lexical full-text search, not
  meaning-based retrieval. The graph still works, and so do structured `FIND`
  queries. `FIND` is the only query command this server exposes, so do not
  attempt raw SQL or other commands through it.
- **There is no audit trail.** This configuration records no audit entries, so do
  not describe a memory stored through it as having a provenance record.
  `verify_journal` can still report entries that an earlier configuration
  recorded in the same store.
- **Turning semantic search on later is a migration, not a setting.** Memories
  written now carry no embeddings and will not gain them on their own.
