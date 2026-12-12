# engrava-plugins

Installable bundles that wire [Engrava](https://github.com/sovantica/engrava), a
memory database for AI agents, into the agent hosts people already run.

> **Status: the first bundle exists, and nothing is published yet.** The Engrava
> bundle for Claude Code lives in [`plugins/engrava/`](plugins/engrava/). Read its
> README there for what it does and where it keeps your memory. It has not been
> released or announced, so treat it as unreleased rather than available.

## What belongs here, and what does not

`engrava-integrations` owns the framework-interface seam — library adapters
implementing a framework's own memory interface (LangGraph `BaseStore`, Google
ADK `BaseMemoryService`, OpenAI Agents SDK `Session`, CrewAI, LlamaIndex).
`engrava-plugins` owns the harness seam — installable bundles for agent hosts.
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

## Repository shape

| | |
|---|---|
| Unit of distribution | a bundle installed by an agent host, not a package |
| Published to | neither PyPI nor npm: this repository is not a package |
| Branching | one permanent branch, `main`; work lands through pull requests |
| Versioning | none of its own; each bundle carries its own semver in its `plugin.json` |
| License | MIT |

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first, in particular `make install`,
which installs this repository's git hooks, and `make gate`, which runs the same
static checks CI does.
