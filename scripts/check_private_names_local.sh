#!/usr/bin/env bash
# scripts/check_private_names_local.sh -- scan the commits of the current branch
# that the main ref lacks for private names, against the list the git setting
# `privatenames.file` names. What happens follows the role this clone records
# in its own configuration (`privatenames.maintainer`), as in the pre-push hook:
# a maintainer's clone needs the list and is scanned; a contributor's clone
# skips the scan and says so; a clone that has recorded nothing fails.
#
#   scripts/check_private_names_local.sh MAIN_REF
set -euo pipefail

MAIN_REF="${1:?usage: check_private_names_local.sh MAIN_REF}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if ! git rev-parse --verify --quiet "$MAIN_REF^{commit}" >/dev/null; then
  echo "✗ private-name scan: the base '$MAIN_REF' does not resolve to a commit" >&2
  exit 1
fi
if ! LIST="$(python3 "$HERE/scan_private_names.py" list-path)"; then
  echo "✗ private-name scan: privatenames.file cannot be read from the git configuration" >&2
  exit 1
fi

if ! ROLE="$(python3 "$HERE/scan_private_names.py" maintainer)"; then
  echo "✗ private-name scan: privatenames.maintainer is not a boolean git accepts" >&2
  exit 1
fi
if [ "$ROLE" != "true" ] && [ "$ROLE" != "false" ]; then
  echo "✗ private-name scan: this clone has not recorded whether it is a maintainer's (privatenames.maintainer, in its own configuration)" >&2
  exit 1
fi
if [ -z "$LIST" ]; then
  if [ "$ROLE" = "true" ]; then
    echo "✗ private-name scan: this is a maintainer's clone and privatenames.file is not set, so it cannot be scanned" >&2
    exit 1
  fi
  echo "- private-name scan skipped: this is a contributor's clone (privatenames.maintainer is false) with no list"
  exit 0
fi
python3 "$HERE/scan_private_names.py" commits --list "$LIST" -- "$MAIN_REF..HEAD"
