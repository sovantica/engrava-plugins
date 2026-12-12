# Contributing to engrava-plugins

Thanks for your interest. This repository holds installable bundles that wire
Engrava into agent hosts. Before proposing a change, please check
[README.md](README.md) for what belongs here: a framework adapter belongs in
`engrava-integrations`, and memory behaviour itself belongs in `engrava`.

## Setup

```bash
make install   # wires this repository's git hooks and installs commitlint
make gate      # the static checks, same ones CI runs
```

`make install` needs Node and npm on your PATH (the commit-msg hook runs
commitlint), and `make gate` needs `python3`. Nothing else: this repository
carries no package to build.

## Quality bar

`make gate` must pass before you open a pull request. It checks that every
tracked JSON file parses and that `README.md` still carries the seam paragraph
from `docs/seam-boundary.md` verbatim. The second check exists because the
boundary between this repository and its two siblings is a standing condition,
not a one-time note.

A bundle here **configures**; it does not implement. If a change adds retrieval
behaviour, storage behaviour, or a second implementation of memory, it is in the
wrong repository.

## Git hooks

`make install` points git at this repository's own `.githooks/` directory and
installs commitlint locally so the hook can run it. Both steps live in
`scripts/install_hooks.sh`, which you can also run directly, **from the primary
checkout only**. It refuses to run from a linked worktree, naming the primary
checkout to run it from instead: `core.hooksPath` lives in the shared
`.git/config`, so installing from a worktree would repoint every checkout's
hooks at that worktree's own `.githooks/`, which disappears the moment the
worktree is removed.

- **`.githooks/commit-msg`** lints the message of the commit being created,
  including the commit `git merge --squash` creates, whose message is
  hand-written and does not exist until the merge runs. It skips only a true
  merge commit, whose message git writes itself.
- `make install` sets `core.hooksPath` to an **absolute** path, not the literal
  string `.githooks`. A relative value is resolved separately by every checkout,
  so a linked worktree on a branch laid out differently would silently run a
  different copy, or no hook at all, with the commit still succeeding.
- **If commitlint cannot be resolved at all, the commit is refused**, with a
  message naming the checkout to run `make install` from. It does not warn and
  let the commit through: a hook that reports its health by existing is the
  exact failure local gates exist to remove, and a missing linter is not an
  exception to that.
- The hook chains to a locally installed hook, if present, at the standard git
  hooks path shared by every worktree, **before** the grammar check, so a
  linter problem can never cost this repository that separate layer too, and so
  wiring this hook can never silently disable one that was already protecting
  the repository.
- **`.githooks/pre-push`** couples the release-version guard
  (`scripts/check_release_version.py`) to the one git operation that actually
  publishes a release: pushing its tags. It inspects the tags a `git push`
  is about to send, and for a path-shaped (`<unit>/vX.Y.Z`) or name-shaped
  (`<name>--vX.Y.Z`) release tag it re-runs the guard against the exact commit
  that tag names, refusing the push outright if the guard would refuse the
  release. Nothing else in this repository's local or CI checks makes running
  `verify` before tagging anything more than a documented convention a
  contributor could forget; this hook is what actually enforces it, without
  cutting or moving a tag itself.
- `make gate` checks that `core.hooksPath` is set to a working absolute path,
  that commitlint actually resolves from the current checkout, and that
  `pre-push` is present and executable, not merely that a hook file exists.

**What this does not cover.** A commit created by `git rebase -i` with a
`squash` action fires no `commit-msg` hook at all, because git's own sequencer passes
`--no-verify` to the `git commit` it runs internally. On a branch that goes
through a pull request, CI's `commitlint.yml` still lints that commit as an
ordinary part of the branch. Prefer `git merge --squash` over `git rebase -i` +
`squash` on a branch that will not go through a pull request.

## Commit messages

[Conventional Commits 1.0.0](https://www.conventionalcommits.org/): `<type>(<scope>): <description>`.

- Types: `feat`, `fix`, `perf`, `docs`, `style`, `refactor`, `test`, `build`,
  `ci`, `chore`, `revert`.
- Scopes: the allowlist in [`commit-scopes.json`](commit-scopes.json). Add a
  scope there, not in `.commitlintrc.js`.
- Header: 100 characters maximum, imperative mood, no trailing period.
- Keep messages terse. The header carries the change; the diff is already in
  git.

## Branches and pull requests

- `main` is the only permanent branch. Branch from it as
  `<type>/<kebab-description>`, 50 characters maximum, enforced by CI.
- One focused change per pull request. Open an issue first if the change is
  non-trivial.
- Run `make gate` locally before pushing. CI is a check, not a write loop.

## Public-surface hygiene

Assume every commit message, branch name, pull-request title and code comment in
this repository is world-visible, because it is. Use the repository's own GitHub
issue and pull-request numbers as durable identifiers. If a reference would only
make sense to someone with access to a private workflow, leave it out.
