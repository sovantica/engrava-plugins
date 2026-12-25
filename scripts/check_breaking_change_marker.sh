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
  "revert: in the one form the release tooling reads passes as an ordinary Conventional Commit" \
  $'revert: feat(skill): add a thing\n\nThis reverts commit 0123456789012345678901234567890123456789.' \
  0

run_case \
  "git's own revert subject is refused" \
  $'Revert "feat(skill): add a thing"\n\nThis reverts commit 0123456789012345678901234567890123456789.' \
  1 \
  "subject"

run_case \
  "a lower-case git revert subject is refused too" \
  $'revert "feat(skill): add a thing"' \
  1 \
  "subject"

run_case \
  "a Merge subject is not skipped: it fails the grammar like any free-form subject" \
  $'Merge notes from the side branch' \
  1 \
  "subject"

run_case \
  "a lower-case merge subject with a colon is refused too" \
  $'merge: notes' \
  1 \
  "type"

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

# The same refusal where CI applies it: `commitlint --from ... --to ...` over the
# commits of a branch, one of which is what `git revert` wrote.
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
(
  cd "$tmp"
  # a throwaway repository: nothing the caller configured (hooks, a list) applies to it
  export GIT_CONFIG_COUNT=0
  git init -q -b main
  git config user.email t@example.invalid; git config user.name T; git config commit.gpgsign false
  cp "$OLDPWD/.commitlintrc.js" "$OLDPWD/commit-scopes.json" .
  echo a > a.txt; git add -A; git commit -q -m "chore(repo): start"
  echo b > b.txt; git add -A; git commit -q -m "feat(skill): add a thing"
  git revert --no-edit HEAD >/dev/null 2>&1
) 
if [ -d "$tmp/.git" ]; then
  set +e
  ci_output="$(cd "$tmp" && NODE_PATH="$PRIMARY_ROOT/node_modules" "$COMMITLINT_BIN" --from HEAD~2 --to HEAD 2>&1)"
  ci_exit=$?
  set -e
  if [ "$ci_exit" = 1 ] && grep -qF "subject" <<<"$ci_output"; then
    echo "✓ a commit with git's own revert subject is refused over a commit range, as CI lints it"
  else
    echo "✗ git's own revert subject over a commit range: expected exit 1 naming the subject, got $ci_exit" >&2
    echo "$ci_output" | sed 's/^/    /' >&2
    failures=$((failures + 1))
  fi
fi

if [ "$failures" -gt 0 ]; then
  echo "✗ breaking-change-marker-consistency: $failures case(s) did not behave as required" >&2
  exit 1
fi

echo "✓ breaking-change-marker-consistency: all 11 cases behave as required"
