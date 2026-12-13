#!/usr/bin/env bash
# scripts/check_hooks_active.sh — is core.hooksPath actually wired to THIS
# repository's own hooks, does the commit-msg hook's grammar check actually
# resolve from here, and is pre-push (the release-version guard's actual
# enforcement point) present and executable too?
#
# core.hooksPath has gone silently unset in this repository family before,
# and a hook that has quietly stopped running is worse than no hook: the
# absence of failures reads as a pass. This runs from `make gate` so a
# contributor sees it before that can happen unnoticed, rather than
# discovering it the day a bad commit message -- or an unguarded release
# tag -- goes through.
#
# Wiring is not enough, and neither is "some hook is wired". `make install`
# copies the hooks, with every script they run, into a new directory in the
# clone's git directory, `<git-common-dir>/engrava-hooks.d/<commit>.<random>`,
# points core.hooksPath there once the copy is complete, and removes no copy;
# no checkout touches that directory, so an older commit
# checked out cannot replace or remove the hooks. So this verifies: the value is
# exactly such a directory (a real directory, not a link); the installed copy
# equals the tracked files at HEAD byte for byte and holds nothing else;
# commit-msg AND pre-push are both there and executable (each checked on its
# own -- one surviving does not imply the other did); and commitlint actually
# resolves its configuration from this checkout's working directory, the same
# way the real hook does.
#
# Every step fails closed: a command this check depends on that fails stops it
# with a message, never reads as "nothing found" and so as a pass.
set -euo pipefail

fail() {
  for line in "$@"; do
    echo "$line" >&2
  done
  exit 1
}

if HOOKS_PATH="$(git config --get core.hooksPath)"; then
  :
else
  status=$?
  # 1 is git's "not set"; anything else is a configuration git cannot read.
  [ "$status" = 1 ] || fail "✗ core.hooksPath cannot be read from the git configuration (git config exited $status)."
  HOOKS_PATH=""
fi

if [ -z "$HOOKS_PATH" ]; then
  fail "✗ core.hooksPath is not set -- git hooks are NOT active. Run 'make install'."
fi

# The primary checkout's root, from the one shared git-dir every worktree of
# this repository points at (its parent, regardless of which worktree this
# script itself runs from -- see .githooks/commit-msg for the same
# resolution). Split into two commands rather than
# `dirname "$(git rev-parse ...)"` in one line: dirname happily turns a
# failed substitution's empty output into ".", which would let this check
# pass (against "./node_modules/.bin/commitlint", if that happened to
# exist) instead of failing when the rev-parse it depends on fails.
GIT_COMMON_DIR="$(git rev-parse --path-format=absolute --git-common-dir)" && [ -n "$GIT_COMMON_DIR" ] \
  || fail "✗ this clone's git directory cannot be found (git rev-parse --git-common-dir failed)."
PRIMARY_ROOT="$(dirname "$GIT_COMMON_DIR")"
# Assumes the ordinary layout where --git-common-dir is <primary_root>/.git
# (true for a normal clone/worktree set). --separate-git-dir, a submodule,
# or a bare repository break that assumption; none of those are how
# this repository is used, so this is stated rather than engineered around.
HOOKS_ROOT="$GIT_COMMON_DIR/engrava-hooks.d"

# A linked engrava-hooks.d is refused on its own, and make install refuses it
# too, with the same words: the link has to go before a new copy can be made.
if [ -L "$HOOKS_ROOT" ]; then
  fail "✗ $HOOKS_ROOT is a link, and a linked directory of installed hook copies is refused." \
    "  Do not push until 'make check' passes again: the hooks may be reached through that link." \
    "  First remove the link at $HOOKS_ROOT, then run 'make install' from the primary checkout."
fi

INSTALLED_NAME=""
case "$HOOKS_PATH" in
  "$HOOKS_ROOT"/*) INSTALLED_NAME="${HOOKS_PATH#"$HOOKS_ROOT"/}" ;;
esac
case "$INSTALLED_NAME" in
  "" | . | .. | */*) INSTALLED_NAME="" ;;
esac
if [ -z "$INSTALLED_NAME" ] || [ -L "$HOOKS_PATH" ] || [ ! -d "$HOOKS_PATH" ]; then
  fail "✗ core.hooksPath is '$HOOKS_PATH', not the installed copy in this clone's git directory," \
    "  a directory '$HOOKS_ROOT/<commit>.<random>' that make install made. Hooks run from a working" \
    "  tree can be replaced or removed by a checkout, and an unrelated hook at an unrelated path would pass" \
    "  this check while commits go unchecked. Run 'make install' from the primary checkout."
fi

# Everything the active hooks execute or import, not only the two hook files:
# the hooks run the scanner, the workflow-skip check and the release-version
# guard, which load the release library, all from the installed `scripts`. A
# changed copy of any of them would check nothing while the hook files still
# matched, so every tracked file under .githooks and scripts at HEAD (the test
# suites aside) is compared with its installed copy, and the installed
# directory may hold nothing else.
WORK="$(mktemp -d)" || fail "✗ a temporary directory for the comparison cannot be made."
trap 'rm -rf "$WORK"' EXIT
git ls-tree -r --name-only HEAD -- .githooks scripts > "$WORK/tracked" \
  || fail "✗ the files HEAD tracks under .githooks and scripts cannot be listed (git ls-tree failed)."
: > "$WORK/expected"
while IFS= read -r file; do
  case "$file" in
    scripts/tests/*) continue ;;
    .githooks/*) installed="${file#.githooks/}" ;;
    *) installed="$file" ;;
  esac
  printf '%s\n' "$installed" >> "$WORK/expected"
  if ! git show "HEAD:$file" 2>/dev/null | cmp -s - "$HOOKS_PATH/$installed"; then
    fail "✗ $HOOKS_PATH/$installed, which the active hooks execute or import, differs from the tracked $file at HEAD" \
      "  (or is missing). What was reviewed is not what runs. Run 'make install' from the primary checkout" \
      "  with this branch checked out there."
  fi
done < "$WORK/tracked"
# Each step on its own, its status checked: a listing, sort or comparison that
# fails is a failure of this check, not an empty list of extra files.
(cd "$HOOKS_PATH" && find . -mindepth 1 ! -type d) > "$WORK/found" \
  || fail "✗ the files in $HOOKS_PATH cannot be listed, so whether it holds only what HEAD tracks cannot be known."
sed 's|^\./||' "$WORK/found" > "$WORK/present.unsorted" && LC_ALL=C sort "$WORK/present.unsorted" > "$WORK/present" \
  && LC_ALL=C sort "$WORK/expected" > "$WORK/expected.sorted" \
  || fail "✗ the files in $HOOKS_PATH cannot be put in order for comparison with what HEAD tracks."
LC_ALL=C comm -23 "$WORK/present" "$WORK/expected.sorted" > "$WORK/extra" \
  || fail "✗ the files in $HOOKS_PATH cannot be compared with what HEAD tracks (comm failed), so whether it holds" \
    "  anything else cannot be known."
if [ -s "$WORK/extra" ]; then
  echo "✗ $HOOKS_PATH holds files HEAD does not track:" >&2
  sed 's/^/    /' "$WORK/extra" >&2
  fail "  A hook there runs whatever it is. Run 'make install' from the primary checkout."
fi
echo "✓ the hooks run from the installed copy in the git directory, and every file it holds equals its tracked copy at HEAD"

if [ ! -x "$HOOKS_PATH/commit-msg" ]; then
  echo "✗ core.hooksPath is set to '$HOOKS_PATH' but commit-msg there is missing" >&2
  echo "  or not executable. Re-run 'make install'." >&2
  exit 1
fi

# pre-push couples the release-version guard to the one git operation that
# actually publishes a release tag (see .githooks/pre-push's own header).
# core.hooksPath being wired at all does not imply THIS file survived --
# the same "quietly stopped running" failure mode this whole script exists
# against applies to it individually, not just to commit-msg.
if [ ! -x "$HOOKS_PATH/pre-push" ]; then
  echo "✗ core.hooksPath is set to '$HOOKS_PATH' but pre-push there is missing" >&2
  echo "  or not executable. Re-run 'make install'. Without it, nothing stops a" >&2
  echo "  push of a release tag the release-version guard would refuse." >&2
  exit 1
fi

# The hook resolves commitlint from the PRIMARY checkout's node_modules, the
# parent of the git directory the installed hooks sit in.
COMMITLINT_BIN="$PRIMARY_ROOT/node_modules/.bin/commitlint"

if [ ! -x "$COMMITLINT_BIN" ]; then
  echo "✗ commitlint is not installed at $PRIMARY_ROOT/node_modules." >&2
  echo "  The commit-msg hook will refuse every commit until 'make install'" >&2
  echo "  runs from the primary checkout: $PRIMARY_ROOT" >&2
  exit 1
fi

# Actually resolve config from THIS checkout's working directory -- the same
# thing the hook does for every commit here. --print-config exercises the
# same "extends" resolution that fails silently-from-nowhere when the
# linter's own dependencies (e.g. @commitlint/config-conventional) are not
# reachable from this directory, which is exactly the failure mode that let
# a bad commit through with a green activity check.
if ! CONFIG_OUTPUT="$(NODE_PATH="$PRIMARY_ROOT/node_modules" "$COMMITLINT_BIN" --print-config json 2>&1)"; then
  echo "✗ commitlint does not resolve its configuration from this checkout:" >&2
  echo "$CONFIG_OUTPUT" | sed 's/^/  /' >&2
  exit 1
fi

# The private-name scan of the pre-push hook and of `make check` reads its list
# from the git setting `privatenames.file`. Each clone records whether it is a
# maintainer's in `privatenames.maintainer`; `make install` does not set it, the
# person does, and a clone that has recorded nothing fails here. A maintainer's
# clone (true) must have the list set and readable, or the scan that stands
# between a private name and the remote silently does not run. A contributor's
# clone (false) runs without the list.
# Both are read through the scanner, which tells an unset setting from one git
# cannot read; `privatenames.maintainer` is read as git reads a boolean, so every
# spelling git accepts as true counts, and a value git refuses fails this check.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || fail "✗ the directory of this check cannot be found."
SCANNER="$SCRIPT_DIR/scan_private_names.py"
if ! LIST_PATH="$(python3 "$SCANNER" list-path)"; then
  echo "✗ privatenames.file cannot be read from the git configuration." >&2
  exit 1
fi
if ! MAINTAINER="$(python3 "$SCANNER" maintainer)"; then
  echo "✗ privatenames.maintainer is set to a value git does not accept as a boolean. Set it to true or false:" >&2
  echo "      git config privatenames.maintainer true" >&2
  exit 1
fi
if [ "$MAINTAINER" != "true" ] && [ "$MAINTAINER" != "false" ]; then
  echo "✗ this clone has not recorded whether it is a maintainer's (privatenames.maintainer is unset in its own" >&2
  echo "  configuration; a global or system value does not count), and the pre-push hook refuses every push until" >&2
  echo "  it does. Record it once, in this clone (no --global):" >&2
  echo "      git config privatenames.maintainer true     # a maintainer's clone; also set privatenames.file to the list" >&2
  echo "      git config privatenames.maintainer false    # a contributor's clone; the content scan is skipped" >&2
  exit 1
fi
if [ -n "$LIST_PATH" ] && [ ! -r "$LIST_PATH" ]; then
  echo "✗ privatenames.file is set, but the file it names cannot be read." >&2
  exit 1
fi
# The list must also be usable: UTF-8, valid patterns, at least one of them.
if [ -n "$LIST_PATH" ] && ! LIST_PROBLEM="$(python3 "$SCANNER" text --list "$LIST_PATH" --label "nothing" </dev/null 2>&1 >/dev/null)"; then
  echo "✗ privatenames.file names a list the scan cannot use: ${LIST_PROBLEM#private-name scan: REFUSED -- }" >&2
  exit 1
fi
if [ "$MAINTAINER" = "true" ] && [ ! -x "$GIT_COMMON_DIR/hooks/commit-msg" ]; then
  echo "✗ privatenames.maintainer is true, but the external commit-msg leak guard is not installed and executable at" >&2
  echo "  $GIT_COMMON_DIR/hooks/commit-msg. Without it a commit message is checked by commitlint alone. Install the" >&2
  echo "  workspace's guard there (copy its script to that path and chmod +x it)." >&2
  exit 1
fi
if [ -z "$LIST_PATH" ] && [ "$MAINTAINER" = "true" ]; then
  echo "✗ privatenames.maintainer is true, so this is a maintainer's clone, but privatenames.file is not set:" >&2
  echo "  its pushes must be scanned for private names. Set it to the list kept outside this repository:" >&2
  echo "      git config privatenames.file /path/to/the/list" >&2
  exit 1
fi

echo "✓ Git hooks active: core.hooksPath = $HOOKS_PATH (the installed copy in this clone's git directory)"
echo "✓ commitlint resolves from this checkout via $COMMITLINT_BIN"
if [ -n "$LIST_PATH" ]; then
  echo "✓ the private-name list is readable (privatenames.file)"
else
  echo "- this is a contributor's clone (privatenames.maintainer is false): the private-name scan is skipped, and its work reaches main only through a maintainer's local squash, which scans it"
fi
