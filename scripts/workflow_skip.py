#!/usr/bin/env python3
"""Refuse text that would make GitHub skip workflows.

GitHub runs no workflow for a push whose head commit message carries `[skip
ci]`, `[ci skip]`, `[no ci]`, `[skip actions]` or `[actions skip]`, or a
`skip-checks:` trailer. The commit that lands on `main` is a squash composed from
a pull request's title, body and commit messages, so any of them carrying such an
instruction could silence `release.yml` and its scan of the new head. This
refuses them, in any case, in a commit message (the commit-msg hook and the
pre-push scan), in a pull request's text (the wrapper that opens or edits one)
and in both lanes' pull-request checks. The rule itself is in
`scan_private_names.py`, which the pre-push scan runs.

    python3 scripts/workflow_skip.py --label LABEL [FILE]
        check FILE, or standard input, every line as given; exit 1 and name
        what was found. A commit-message file is read whole, comment lines and
        anything below a scissors line included: which of them git keeps
        depends on the cleanup mode (`--cleanup=whitespace` keeps them), so
        none is set aside.
"""

from __future__ import annotations

import argparse
import sys

from scan_private_names import skip_finding as finding, skip_instructions  # noqa: F401  (the one rule)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", required=True)
    parser.add_argument("file", nargs="?")
    args = parser.parse_args(argv[1:])
    try:
        raw = open(args.file, "rb").read() if args.file else sys.stdin.buffer.read()
    except OSError as exc:
        print(f"workflow-skip check: REFUSED -- {args.label} could not be read ({type(exc).__name__})", file=sys.stderr)
        return 1
    text = raw.decode("utf-8", "replace")
    problem = finding(args.label, text)
    if problem:
        print(f"workflow-skip check: REFUSED -- {problem}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
