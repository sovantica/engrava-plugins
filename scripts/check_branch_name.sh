#!/usr/bin/env bash
# scripts/check_branch_name.sh -- the branch name `make check` and CI hold a
# pull request's head to: `<type>/<kebab-description>` (at most 50 characters),
# or the staging branch of a release, `release/engrava-vX.Y.Z`. The shapes are
# the ones .github/workflows/branch-name-guard.yml holds, and a test keeps the
# two the same.
#
#   scripts/check_branch_name.sh [BRANCH]     (default: the current branch)
set -euo pipefail

BRANCH="${1:-$(git rev-parse --abbrev-ref HEAD)}"
KEBAB='^(feature|fix|chore|docs|style|refactor|perf|test|build|ci|revert|content)/[a-z0-9-]+$'
STAGING='^release/engrava-v[0-9]+\.[0-9]+\.[0-9]+$'

if [[ ! "$BRANCH" =~ $KEBAB && ! "$BRANCH" =~ $STAGING ]]; then
  echo "✗ branch name '$BRANCH' is neither <type>/<kebab-description> nor release/engrava-vX.Y.Z" >&2
  exit 1
fi
if [ ${#BRANCH} -gt 50 ]; then
  echo "✗ branch name '$BRANCH' is ${#BRANCH} characters; the limit is 50" >&2
  exit 1
fi
echo "✓ branch name '$BRANCH'"
