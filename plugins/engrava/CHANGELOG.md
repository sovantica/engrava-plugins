# Changelog

All notable changes to this bundle are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0]

### Added

- First release of the Engrava memory bundle: installs the `engrava-mcp` server
  on the 0.8 line through `uvx`, which installs the 0.8 engine, and adds a
  memory skill that stores and searches a per-account memory.
- The memory is one SQLite database at `${HOME}/.engrava-memory.db`, and it
  survives plugin updates and uninstalls.
- Search is lexical full-text search; turning semantic search on later is a
  migration, not a configuration change (see the README).
- A store written by the 0.6 or 0.7 engine line is upgraded the first time this
  bundle opens it, and the 0.7 line then refuses to open it, so take a snapshot
  first.
- The bundle does not set read-only mode; the server switches it on with
  `ENGRAVA_MCP_READ_ONLY=1`, and it needs an existing store at the current schema.
- The memory skill tells Claude to leave passwords, keys and other secrets out
  of memory. The README says that the store is an unencrypted file, by default
  shared by all projects, how to restrict it and how to keep a project in a
  store of its own.
- If you run your own engine configuration through `ENGRAVA_MCP_CONFIG`, read
  the engine's [upgrade notes](https://github.com/sovantica/engrava/blob/main/docs/upgrade.md).
- What changed in the server's tools is in the server's
  [changelog](https://github.com/sovantica/engrava-mcp/blob/main/CHANGELOG.md).
