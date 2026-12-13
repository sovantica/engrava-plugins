#!/usr/bin/env bash
# scripts/install_hooks.sh — wire this repository's versioned git hooks.
#
# Run via `make install` (or directly: bash scripts/install_hooks.sh) FROM
# THE PRIMARY CHECKOUT ONLY -- see the refusal below for why.
#
# Two things happen here:
#
#   1. The hooks in .githooks/, with every script they run (the tracked files
#      under scripts/, the test suites aside), are copied AS COMMITTED AT HEAD
#      into a new directory in the clone's git directory,
#      `<git-common-dir>/engrava-hooks.d/<commit>.<random>/`: the hooks at its
#      top, the scripts in its `scripts/`. Only once that copy is complete is
#      core.hooksPath set, in this clone's local configuration, to it by an
#      ABSOLUTE path (git replaces its configuration file in one rename). So
#      at every moment core.hooksPath names a complete copy: the old one until
#      the switch, the new one after it; an install that stops part way leaves
#      the old one in force. No copy is ever removed: a git command that read
#      the old value before the switch, or another install running at the same
#      time, still finds the copy it named. Earlier copies are small and stay
#      in engrava-hooks.d. No checkout touches the git directory, so checking out an older
#      commit, or the empty root, can neither replace nor remove the hooks; a
#      hook that cannot find what it needs refuses. Every worktree of this
#      repository runs the same installed copy. Run it again after the hooks or
#      the scripts change: `make check` (hooks-active) fails until the installed
#      copy equals HEAD's tracked files byte for byte. See CONTRIBUTING.md.
#
#   2. commitlint's own dependencies are installed into this repository's
#      node_modules/ (git-ignored), pinned to the same versions
#      .github/workflows/commitlint.yml uses. The hook resolves this
#      installation from every worktree via NODE_PATH -- see
#      .githooks/commit-msg -- so it only needs to exist here, at the
#      primary checkout, and not be reinstalled per worktree. Only the
#      config commitlint enforces (.commitlintrc.js, commit-scopes.json)
#      stays branch-local, by design: it is checked-out, tracked content.
#      `--no-commitlint` skips this step (the test suites use it); the
#      commit-msg hook then refuses every commit until it has run.
set -euo pipefail

# core.hooksPath lives in this repository's SHARED .git/config -- one value
# for every worktree -- and the installed copy is the one every worktree runs.
# It is installed from the primary checkout only, whose branch is what every
# checkout's hooks then are, and where commitlint lives.
#
# Detected via --git-dir vs --git-common-dir rather than by comparing
# working-tree paths: they are equal only in the primary checkout. A linked
# worktree's own --git-dir is a *different*, per-worktree admin directory
# under the shared --git-common-dir.
GIT_DIR="$(git rev-parse --path-format=absolute --git-dir)"
GIT_COMMON_DIR="$(git rev-parse --path-format=absolute --git-common-dir)"
PRIMARY_ROOT="$(dirname "$GIT_COMMON_DIR")"
# Assumes the ordinary layout where --git-common-dir is <primary_root>/.git
# (true for a normal clone/worktree set). --separate-git-dir, a submodule,
# or a bare repository break that assumption; none of those are how
# this repository is used, so this is stated rather than engineered around.

if [ "$GIT_DIR" != "$GIT_COMMON_DIR" ]; then
  cat >&2 <<EOF
install_hooks: refusing to run from a linked worktree.
core.hooksPath is shared by every worktree of this repository. Installing
from here would give all of them this worktree's branch's hooks, and
commitlint is installed at the primary checkout.
Run 'make install' from the primary checkout instead: $PRIMARY_ROOT
EOF
  exit 1
fi

TOPLEVEL="$PRIMARY_ROOT"
HOOKS_ROOT="$GIT_COMMON_DIR/engrava-hooks.d"

WITH_COMMITLINT=1
for arg in "$@"; do
  case "$arg" in
    --no-commitlint) WITH_COMMITLINT=0 ;;
    *) echo "install_hooks: unknown argument '$arg'" >&2; exit 2 ;;
  esac
done

# What is installed: every tracked file under .githooks and scripts at HEAD,
# the test suites aside -- the same set `scripts/check_hooks_active.sh` compares.
LISTING="$(git ls-tree -r HEAD -- .githooks scripts)"
# A here-string, not a pipe: under pipefail, grep -q stopping at the first match
# could fail the writer and read as "not found".
if ! grep -q $'\t.githooks/pre-push$' <<<"$LISTING"; then
  echo "install_hooks: HEAD holds no .githooks/pre-push; check out the branch whose hooks you mean to install" >&2
  exit 1
fi

# A linked engrava-hooks.d would put the copies wherever the link points, and
# mkdir -p below would follow it. Refused with the words hooks-active uses.
if [ -L "$HOOKS_ROOT" ]; then
  echo "✗ $HOOKS_ROOT is a link, and a linked directory of installed hook copies is refused." >&2
  echo "  Do not push until 'make check' passes again: the hooks may be reached through that link." >&2
  echo "  First remove the link at $HOOKS_ROOT, then run 'make install' from the primary checkout." >&2
  exit 1
fi
mkdir -p "$HOOKS_ROOT"
STAGE="$(mktemp -d "$HOOKS_ROOT/$(git rev-parse --short=12 HEAD).XXXXXX")"
# While the copy is being built nothing names it, so an install that stops here
# removes it. The handler is disarmed before core.hooksPath is written: once the
# write has been attempted, the copy may be named (and read by a push) and is
# never removed; a write that fails leaves an unused copy behind.
trap 'rm -rf -- "$STAGE"' EXIT
mkdir -p "$STAGE/scripts"
while IFS=$'\t' read -r meta path; do
  read -r mode kind object <<<"$meta"
  [ "$kind" = "blob" ] || continue
  case "$path" in
    scripts/tests/*) continue ;;
    .githooks/*) target="$STAGE/${path#.githooks/}" ;;
    scripts/*) target="$STAGE/$path" ;;
    *) continue ;;
  esac
  mkdir -p "$(dirname "$target")"
  git cat-file blob "$object" > "$target"
  case "$path" in
    .githooks/*) chmod 755 "$target" ;;
    *) if [ "$mode" = "100755" ]; then chmod 755 "$target"; else chmod 644 "$target"; fi ;;
  esac
done <<<"$LISTING"
chmod 755 "$STAGE"
# The switch: the new copy is complete, and core.hooksPath now names it.
trap - EXIT
git config --local core.hooksPath "$STAGE"
echo "Git hooks installed: core.hooksPath = $STAGE (copied from HEAD $(git rev-parse --short HEAD))"

if [ "$WITH_COMMITLINT" = 0 ]; then
  echo "install_hooks: --no-commitlint: commitlint not installed; the commit-msg hook refuses commits until it is"
  exit 0
fi

if command -v npm >/dev/null 2>&1; then
  echo ">> Installing commitlint (used by the commit-msg hook)"
  ( cd "$TOPLEVEL" && npm install --no-save @commitlint/cli@19 @commitlint/config-conventional@19 )
else
  cat >&2 <<'EOF'
install_hooks: npm not found -- commitlint will not be installed.
The commit-msg hook fails CLOSED (refuses commits) until Node/npm is
available and this script is re-run. See CONTRIBUTING.md.
EOF
fi
