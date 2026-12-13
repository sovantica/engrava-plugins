# Contributing to engrava-plugins

Thanks for your interest. This repository holds installable bundles that wire
Engrava into agent hosts. Before proposing a change, please check
[README.md](README.md) for what belongs here: a framework adapter belongs in
`engrava-integrations`, and memory behaviour itself belongs in `engrava`.

## Setup

```bash
make install   # installs this repository's git hooks and installs commitlint
make check     # every check on your branch that needs no GitHub (CI runs these and more)
make test      # the test suites of the scripts and workflows
```

`make install` needs Node and npm on your PATH (the commit-msg hook runs
commitlint), and `make check` and `make test` need `python3` and `git`. Run
`make install` again whenever the hooks or the scripts change (after a pull, or
on another branch): `make check` fails until the installed hooks equal the
branch's.
Nothing else: this repository carries no package to build. `make gate` runs
both.

## Quality bar

`make check` must pass before you open a pull request. It is the part of CI that
needs no GitHub, run on your branch: what only GitHub can decide (the pull
request's title and body, whether it comes from a fork, the private-name check
with the real list, the release and tag workflows) is not in it, and CI runs the
host validator from a pinned version where `make check` uses whichever `claude`
you have. Among other things it checks that every tracked JSON file parses, that `README.md` still carries the
seam paragraph from `docs/seam-boundary.md` verbatim, that the commit messages
and the branch name follow the rules below, and that the Claude Code host
validator accepts the bundle when the `claude` command is installed. The seam
check exists because the boundary between this repository and its two siblings
is a standing condition, not a one-time note.

A bundle here **configures**; it does not implement. If a change adds retrieval
behaviour, storage behaviour, or a second implementation of memory, it is in the
wrong repository.

## Git hooks

`make install` copies the hooks in `.githooks/`, with every script they run
(the tracked files under `scripts/`, the test suites aside), as committed at
HEAD, into a new directory in the clone's git directory,
`.git/engrava-hooks.d/<commit>.<random>/`, points `core.hooksPath` there in the
clone's local configuration once the copy is complete, and installs commitlint
locally so the hook can run it. At every moment `core.hooksPath` names a
complete copy, and an install that stops part way leaves the previous one in
force. No copy is removed: earlier copies are small and stay in
`.git/engrava-hooks.d/`, so a push that started before a reinstall still finds
its hooks. The hooks run from that copy, never
from the working tree, so checking out an older commit, or the empty root, can
neither replace nor remove them, and a hook that cannot find what it needs
refuses. Both steps live in `scripts/install_hooks.sh`, which you can also run
directly, **from the primary checkout only**. It refuses to run from a linked
worktree, naming the primary checkout to run it from instead: `core.hooksPath`
lives in the shared `.git/config`, so every checkout runs the one installed
copy, and commitlint is installed at the primary checkout.

- **`.githooks/commit-msg`** lints the message of the commit being created,
  including the commit `git merge --squash` creates, whose message is
  hand-written and does not exist until the merge runs. It skips only a true
  merge commit, whose message git writes itself.
- `make install` sets `core.hooksPath` to an **absolute** path inside the git
  directory, not the literal string `.githooks`. A relative value is resolved
  separately by every checkout, and a path into a working tree changes with
  every checkout, so either could silently run a different copy, or no hook at
  all, with the commit still succeeding.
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
- **`.githooks/pre-push`** refuses every push that creates, moves or deletes a
  release tag, because a release tag is an install coordinate and only the
  release workflow creates one. It also scans every record of the push against a
  list of names kept outside this repository: the destination ref name, the
  message and tagger of an annotated tag, and every commit (its message, author
  and committer, every path it adds or changes, and the full content of every
  file it adds or changes). The scan reads a file as UTF-8 text. This repository
  takes no binary files: a file the scan cannot read as text, one that holds a
  NUL byte (UTF-16 and UTF-32 text does), one that is not UTF-8, an archive, a
  compressed file, a PDF or an office document, or a submodule, is refused, and
  no exemption covers it. Text that carries an encoded payload is refused the
  same way, because what it holds is not in the text the scan reads. The scan
  does not parse MIME: after joining folded header lines, and in any case, a
  file that names a MIME transfer encoding anywhere (a saved email with an
  attachment does), any data URI whatever its encoding (the scheme followed by a
  media type, a parameter or a comma; the word followed by a space, as in prose,
  is not one), or a run of 120 or more base64 characters is refused. Text that
  holds an entry of the list verbatim is refused too: an entry written as a
  regular expression need not match its own text, so a copy of the list, or an
  entry pasted into a message, could otherwise pass. Every entry that is not a
  plain literal (one with a regular-expression metacharacter) is looked for so,
  in file content with no exemption, and in every commit message, author,
  committer, path, ref, tag and pull-request title and body. A plain literal
  matches its own text, so the ordinary scan finds it anywhere, and a file line
  exempted for it stays exempted. A ref that points at a blob or a tree is
  refused, and a new ref is scanned over every commit reachable from it. Nothing
  fails open: if a helper the hook needs cannot run, the push is refused.
- **The pre-push hook takes pushes to `origin` only**, by name and to exactly
  the URL every local check reads, `origin`'s fetch URL as `git ls-remote
  --get-url origin` gives it: every local check reads `origin`'s `main`, release
  tags and lane variable through that URL, so a push to a second remote, to an
  explicit URL, or through a `pushurl` that names another URL would be judged
  against another repository. It is refused; remove such a `pushurl` (`git config
  --unset remote.origin.pushurl`) to push.
- **A staging branch is pushed under its own version.** The pre-push hook passes
  the version the destination branch names (`release/engrava-vX.Y.Z`) to the
  release-version guard, which refuses the push unless the pushed head declares
  that version, the one its commits compute.
- **Instructions that make GitHub skip workflows** are refused wherever they
  could reach the squash commit on `main`, because that commit must start the
  release workflow: `[skip ci]`, `[ci skip]`, `[no ci]`, `[skip actions]` and
  `[actions skip]`, in any case, and a `skip-checks:` trailer. The commit-msg
  hook refuses them in a new commit, reading every line of the message file as
  given (a comment line, or text below a scissors line, is kept by some cleanup
  modes, so none is set aside), the pre-push hook in every pushed commit
  message, `scripts/open_pull_request.py` in a pull request's title and body,
  and both pull-request checks in the title, the body and every commit message.
  Reword the text; there is no exemption.
- **The list file** and **the exemption files** are two different things. The
  list is the private names themselves; the `privatenames.file` git setting holds
  its path (`git config privatenames.file <path>`), it lives outside the
  repository, and only maintainers have it. The list is UTF-8 text (a UTF-8 byte
  order mark is allowed). A list saved as UTF-16 or UTF-32, with or without a
  byte order mark, one that holds a NUL byte, or one that is not valid UTF-8 is
  refused, with a message naming the problem, and so is an empty one.
- **Every clone records whether it is a maintainer's**, once, after
  `make install` (which does not set it): `git config privatenames.maintainer
  true` in a maintainer's clone, `git config privatenames.maintainer false` in a
  contributor's. Only the clone's own configuration counts: its local or
  worktree file. A value given for one command (`git -c`, or the
  `GIT_CONFIG_COUNT` variables) can record a maintainer (`true`), never a
  contributor: `false` there counts as unrecorded, so a setting left in a shell
  cannot switch the scan off. A value in your global or system configuration is
  not this clone's record and counts as unrecorded. `privatenames.file` is read
  the same way: from the clone's own file or one command's, never from your
  global or system configuration. Until it is recorded, the
  pre-push hook refuses every push and `make hooks-active` fails, each saying how
  to record it. Git reads the setting
  as a boolean, so `yes`, `on` and `1` count as true, and a value git does not
  accept as one fails the hook and `make hooks-active`. In a maintainer's clone
  an unset or unreadable list refuses the push, and `make hooks-active` fails, as
  it does when the external commit-msg leak guard is not installed and executable
  in the git directory's `hooks/` (copy the workspace's guard there and
  `chmod +x` it). A contributor's clone skips the content scan and says so; its
  work reaches `main` only through a maintainer's local squash, which scans it.
- **Exemptions** let the content scan skip one line of a shared template that is
  already public elsewhere. An entry is `<sha256 of the exact line>  <path>`, the
  digest of the line's raw bytes without its final line feed (`printf '%s'
  "$line" | sha256sum`). The scan reads entries only from the tracked file
  `.github/private-name-exemptions.txt` as the remote's `main` holds it, and
  from an untracked file `.git/info/private-name-exemptions` of your clone (the
  common git directory's `info`), which no push carries. It never reads them
  from the branch being pushed. To exempt a line before it is on `main`, a
  maintainer appends the entry to the local info file; to make it permanent, the
  entry goes into the tracked file in a pull request that a reviewer reads.
  Commit messages, names, refs, tags and pull-request text are never exempted.
- `scripts/open_pull_request.py` opens or edits a pull request through `gh`
  (`python3 scripts/open_pull_request.py create --title ... --body ...`) after
  scanning its title and body against the same list, because the squash commit
  that lands on `main` is composed from them. An `edit` must give a title or a
  body; `gh` never reads the terminal through it (its stdin is the scanned bytes
  or `/dev/null`, and its prompts are off); with no list it refuses.
- `make check` checks that `core.hooksPath` is exactly the installed copy in
  the git directory, that commitlint actually resolves from the current
  checkout, and that `commit-msg` and `pre-push` are present and executable, not
  merely that a hook file exists. It also compares every installed file, byte
  for byte, with the tracked copy at HEAD (both hooks and every script they
  run), refuses an installed file HEAD does not track, says which one differs,
  and says to run `make install`.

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

- `main` is the only permanent branch, and it is what users install: everything
  that reaches it is a release, or a change that leaves what users install
  alone. Branch from it as `<type>/<kebab-description>`, 50 characters maximum,
  enforced by CI.
- One focused change per pull request. Open an issue first if the change is
  non-trivial.
- Run `make check` locally before pushing. CI is a check, not a write loop.
- **A change to what users install** (anything under `plugins/engrava/`, or the
  marketplace manifest) is released, not merged on its own. A maintainer takes
  it into the next release, and your pull request is closed with a link to the
  release that carries it. Your commits are kept as one squash commit with your
  message.
- **A change that leaves that alone** (continuous integration, scripts and
  documentation outside the bundle) can be merged into `main` directly, once its
  checks pass. Its commits are all of the types `ci`, `docs`, `chore`, `test`,
  `build`, `refactor` or `style`, none of them says `Merge` or `chore(release)`,
  and it changes neither the bundle, nor its manifest and CHANGELOG, nor the
  marketplace manifest, nor a tracked `.gitattributes` in a way that changes the
  attributes of an installed file (those count as what users install). It must come from a branch of this repository: a pull
  request from a fork never merges. The two pull-request checkers refuse it, and
  a check on the base side ("Refuse a pull request from a fork"), which needs
  nothing from the fork, refuses it again; that check is required once the first
  release pull request has merged, because the empty base of that first pull
  request holds no workflow to run it. A required check is matched by its name,
  and a fork's own workflow could report a check of the same name, so while the
  repository is private, workflows do not run for pull requests from forks; once
  it is public, every workflow run for an outside contributor waits for the
  Owner's approval; and the Owner merges no pull request from a fork. An accepted
  outside contribution is fetched and squash-merged locally into a staging
  branch, where the local checks read it. This lane is open only while the
  repository variable `ENGRAVA_PLUGINS_NO_RELEASE_LANE_OPEN` (named for this
  repository, so no variable meant for another can stand in) is exactly `true`;
  unset, or any other value (`true ` with a trailing space, or `true` followed by a carriage
  return, included), means closed, and then every pull request into `main` is a
  release. The variable is set on the repository itself: `false` from before
  the first release pull request, and `true` once the first release has been
  installed and checked, so that a variable of the same name set for the
  organization never decides it. Any branch other than a staging branch reaches `main` only through
  this lane, so in a maintainer's clone (and one that has not recorded its role)
  the pre-push hook runs the no-release check on every push of such a branch,
  and `make check NO_RELEASE_LANE=1` runs it before you push; plain `make check`
  on such a branch says that the push will run it. The hook runs the pushed
  commit's own copy of the check, in a temporary worktree of that commit, so it
  reads the pushed tree. The check reads the variable
  through `gh`, naming the repository the `origin` remote points at (so a
  `GH_REPO` in your environment cannot select another), decides exactly as the
  workflow does, treats an unset variable as closed, and refuses when `gh` is
  missing or cannot read it. While the lane is closed, such a push is refused. A
  contributor's clone (`privatenames.maintainer` false) skips the check, as it
  skips the content scan: its pushes go to its own fork, and its work reaches
  `main` only through a maintainer's local squash, which runs every check.
- Do not create or push release tags. They are named `engrava--vX.Y.Z` and the
  release workflow creates them, one per release.

## Releases

A release is one pull request into `main`, from a branch named
`release/engrava-vX.Y.Z`, opened by a maintainer. The branch is named for the
version it releases: a staging branch whose name differs from the version the
commits compute is refused by `make release-prepare` and by the release check,
which say the name to use. Its last commit,
`chore(release): X.Y.Z`, is written by `make release-prepare`, which computes
the version from the commits since the last release (a `feat` is a minor
version, any other change to what users install is a patch, and a breaking
change is a minor version below 1.0.0 and a major one from it), writes it into
the bundle's `plugin.json`, and puts the section for that version at the top of
the bundle's `CHANGELOG.md`: a section already written by hand for that version
is kept word for word, and otherwise the notes are generated from the commits
(delete the section to have them generated again). The manifest's version must
be exactly `X.Y.Z` in ASCII digits, with no space or other character around
it, and the release changes nothing else in the manifest, its file mode
included. A change to the
attributes git applies to an installed file counts as a change to what users
install; only the tracked `.gitattributes` files are read for it, never a
personal or system attributes file or the clone's `.git/info/attributes`. A
`revert:` commit cancels the commit it names when both are in the same release,
so a change that was taken back does not appear in the notes or raise the
version. It cancels only once git's own revert merge proves it the exact
inverse of that commit; a partial or hand-resolved revert in the revert form is
refused everywhere the release is sized (`make release-prepare`, the guards,
the pre-push hook and the release check). Write a partial revert as an ordinary
commit with its own type. The required checks read the version and the
notes in that pull request like any other change. After the merge, the release
workflow creates the tag `engrava--vX.Y.Z` and the GitHub Release.

The version is sized from the newest release tag, so a clone must hold the
tags. When it holds none while `main` declares a version, the scripts ask
`origin` (`git ls-remote --tags`): if `origin` holds a release tag, they refuse
and ask you to run `git fetch --tags`; if it holds none and `main` declares
0.1.0, the first release is merged and not yet tagged, and a correction is
sized as that first release; any other version, or an `origin` that is missing
or cannot be reached, is refused. In CI every checkout fetches all tags, so
the local tags decide there.

In a clone, `make release-prepare`, the release, no-release and bump-state
checks, and the pre-push hook first compare the clone with `origin`
(`git ls-remote origin`): its `origin/main` must be the commit `origin` holds as
`main`, and its release tags must be `origin`'s both ways: every one `origin`
holds, on the same object, and none that `origin` lacks. Otherwise they refuse
and ask you to fetch first (`git fetch --tags origin`), or to delete a release
tag made by hand in the clone (only the release workflow makes one); an
`origin` that is missing or cannot be reached is refused too. Everywhere, CI
included, a release tag whose commit's manifest declares another version than
the tag's is refused, with the commands to delete the local tag and fetch the
tags again; the release workflow's tag planner checks every release tag it
reads the same way.

A daily audit checks every release tag (the manifest at the tag declares its
version, the tag is on `main`'s first-parent line, versions rise along it, and
its GitHub Release exists) and scans the head commit of `main` for private names
the way the release workflow scans each new head; a finding fails the audit.

## Public-surface hygiene

Assume every commit message, branch name, pull-request title and code comment in
this repository is world-visible, because it is. Use the repository's own GitHub
issue and pull-request numbers as durable identifiers. If a reference would only
make sense to someone with access to a private workflow, leave it out.
