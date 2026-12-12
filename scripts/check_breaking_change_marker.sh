#!/usr/bin/env bash
# scripts/check_breaking_change_marker.sh — prove the breaking-change-marker
# biconditional in .commitlintrc.js actually refuses what it claims to.
#
# CLAUDE.md documents that a breaking change needs BOTH `!` after type/scope
# AND a `BREAKING CHANGE:` footer. Before the local
# "breaking-change-marker-consistency" plugin rule existed, commitlint
# accepted either one alone -- the rule was described, not enforced. A gate
# is only proven by demonstrated refusal, and
# .github/workflows/commitlint.yml only lints the commits a PR actually
# contains: it would never exercise the one-sided cases unless someone
# happened to write one. This runs both one-sided cases (and both compliant
# ones, and the ignored `revert:` case) through the real commitlint binary on
# every `make gate`, so a regression here fails locally before it ever
# reaches CI.
set -euo pipefail

# Same resolution as .githooks/commit-msg and the other scripts/*.sh: the
# PRIMARY checkout's node_modules, from the one shared git-dir every worktree
# points at, so this also works correctly from a linked worktree.
GIT_COMMON_DIR="$(git rev-parse --path-format=absolute --git-common-dir)"
PRIMARY_ROOT="$(dirname "$GIT_COMMON_DIR")"
COMMITLINT_BIN="$PRIMARY_ROOT/node_modules/.bin/commitlint"

if [ ! -x "$COMMITLINT_BIN" ]; then
  echo "✗ commitlint is not installed at $PRIMARY_ROOT/node_modules." >&2
  echo "  Run 'make install' from the primary checkout first." >&2
  exit 1
fi

failures=0

# Each case: a human label, the commit message, the expected exit code, and
# (for the two refusals) a substring the failure MUST name -- so a case that
# merely fails for an unrelated reason (e.g. header-max-length) does not
# read as this rule working.
run_case() {
  local label="$1" message="$2" expect_exit="$3" expect_substring="${4:-}"
  local output exit_code

  set +e
  output="$(printf '%s' "$message" | NODE_PATH="$PRIMARY_ROOT/node_modules" "$COMMITLINT_BIN" 2>&1)"
  exit_code=$?
  set -e

  if [ "$exit_code" != "$expect_exit" ]; then
    echo "✗ $label: expected exit $expect_exit, got $exit_code" >&2
    echo "$output" | sed 's/^/    /' >&2
    failures=$((failures + 1))
    return
  fi

  if [ -n "$expect_substring" ] && ! grep -qF "$expect_substring" <<<"$output"; then
    echo "✗ $label: exited $exit_code as expected, but did not name the reason" >&2
    echo "    expected to find: $expect_substring" >&2
    echo "$output" | sed 's/^/    /' >&2
    failures=$((failures + 1))
    return
  fi

  echo "✓ $label"
}

run_case \
  "'!' without a footer is refused" \
  $'fix!: breaking behavior' \
  1 \
  "requires a \`BREAKING CHANGE:\` (or \`BREAKING-CHANGE:\`) footer"

run_case \
  "footer without '!' is refused" \
  $'fix: x\n\nBREAKING CHANGE: y' \
  1 \
  "requires a \`!\` after the type/scope"

run_case \
  "'!' with a footer passes" \
  $'fix!: x\n\nBREAKING CHANGE: y' \
  0

run_case \
  "plain fix without either passes" \
  $'fix: x' \
  0

run_case \
  "revert: is skipped by 'ignores', not evaluated" \
  $'revert: something' \
  0

# Regression guard for defaultIgnores: commitlint defaults that option to
# true, which layers its OWN built-in ignore patterns on top of the
# `ignores` predicate above -- and those built-ins match "Merge branch"
# ANYWHERE in the message, not only where it starts. A header this rule
# would otherwise refuse (`!` with no footer) must still be refused when a
# `Merge branch` line is appended to the body; if `defaultIgnores` ever
# comes back, the whole message is skipped instead and this case goes to
# exit 0 with no output.
run_case \
  "a 'Merge branch' line in the body does not bypass an unrelated refusal" \
  $'fix!: correct store path\n\nMerge branch \x27maintenance\x27' \
  1 \
  "requires a \`BREAKING CHANGE:\` (or \`BREAKING-CHANGE:\`) footer"

if [ "$failures" -gt 0 ]; then
  echo "✗ breaking-change-marker-consistency: $failures case(s) did not behave as required" >&2
  exit 1
fi

echo "✓ breaking-change-marker-consistency: all 6 cases behave as required"
