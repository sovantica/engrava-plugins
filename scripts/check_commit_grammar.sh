#!/usr/bin/env bash
# scripts/check_commit_grammar.sh -- run commitlint over the commits of the
# current branch that the main ref lacks, the same lint the commit-msg hook runs
# one message at a time and CI runs over a pull request.
#
#   scripts/check_commit_grammar.sh MAIN_REF
set -euo pipefail

MAIN_REF="${1:?usage: check_commit_grammar.sh MAIN_REF}"
if ! git rev-parse --verify --quiet "$MAIN_REF^{commit}" >/dev/null; then
  echo "✗ commit grammar: the base '$MAIN_REF' does not resolve to a commit" >&2
  exit 1
fi
GIT_COMMON_DIR="$(git rev-parse --path-format=absolute --git-common-dir)"
PRIMARY_ROOT="$(dirname "$GIT_COMMON_DIR")"
COMMITLINT_BIN="$PRIMARY_ROOT/node_modules/.bin/commitlint"

if [ ! -x "$COMMITLINT_BIN" ]; then
  echo "✗ commitlint is not installed at $PRIMARY_ROOT/node_modules; run 'make install' from the primary checkout" >&2
  exit 1
fi
count="$(git rev-list --count "$MAIN_REF..HEAD")"
if [ "$count" = "0" ]; then
  echo "✓ commit grammar: no commit beyond $MAIN_REF"
  exit 0
fi
NODE_PATH="$PRIMARY_ROOT/node_modules" "$COMMITLINT_BIN" --from "$MAIN_REF" --to HEAD
echo "✓ commit grammar: $count commit(s) beyond $MAIN_REF"
